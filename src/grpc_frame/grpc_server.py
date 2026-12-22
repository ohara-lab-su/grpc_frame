#!/usr/bin/env python
# -*- coding: utf-8 -*-
# modified by K.NAKADA (kengo.nakada@gmail.com,kengo.nakada@mat.shimane-u.ac.jp)
"""
Kengo NAKADA
kengo.nakada@mat.shimane-u.ac.jp
kengo.nakada@gmail.com

gRPC サーバー実装（動的ディスパッチ + Event ストリーミング）

- _ControlServicer: ctrl_obj の public メソッドを動的に RPC 化
- _EventsServicer: EventBus のイベントを gRPC でストリーム配信
- create_grpc_server: 上記サービスを束ねた grpc.Server を生成

"""

import json
import logging
import socket
import threading
import traceback
from collections import deque
from contextvars import ContextVar, copy_context

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional, Sequence, Tuple

import grpc

from grpc_frame import adapter
from grpc_frame import ctrl_pb2
from grpc_frame import ctrl_pb2_grpc
from grpc_frame import dispatch_core
from grpc_frame import events_pb2
from grpc_frame import events_pb2_grpc
from grpc_frame.event_bus import EventBus


# 同じロガーを複数の機器・呼び出し元が共有しても、実行中の操作だけを転送する。
log_destination = ContextVar("grpc_frame_log_destination", default=None)


class _LogSubscription(logging.Handler):
    """制御スレッドでは通信せず、購読単位で直近のログだけを保持する。"""

    def __init__(self, target):
        super().__init__()
        self.target = target
        self.records = deque(maxlen=256)
        self.ready = threading.Condition()
        self.dropped = 0
        self.host = socket.gethostname()
        self.stopped = False

    def emit(self, record):
        if log_destination.get() != self.target or getattr(record, "forwarded", False):
            return
        try:
            data = {
                "name": record.name,
                "levelno": record.levelno,
                "levelname": record.levelname,
                "created": record.created,
                "msecs": record.msecs,
                "process": record.process,
                "origin_host": self.host,
                "pathname": record.pathname,
                "lineno": record.lineno,
                "funcName": record.funcName,
                "threadName": record.threadName,
                "msg": record.getMessage()[:16384],
            }
            with self.ready:
                if len(self.records) == self.records.maxlen:
                    self.dropped += 1
                self.records.append(data)
                self.ready.notify()
        except Exception:
            # 転送用の整形失敗で機器操作を失敗させない。
            self.handleError(record)

    def cancel(self):
        with self.ready:
            self.stopped = True
            self.ready.notify_all()

    def stream(self, context):
        if not context.add_callback(self.cancel):
            return
        context.send_initial_metadata((("frame-logs", "ready"),))
        while True:
            with self.ready:
                while not self.stopped and not self.records:
                    self.ready.wait()
                if self.stopped:
                    return
                data = self.records.popleft()
                data["dropped"] = self.dropped
                self.dropped = 0
            yield events_pb2.Event(
                payload=json.dumps(data, ensure_ascii=False).encode("utf-8"),
                ts_ns=int(data["created"] * 1e9),
                source=self.host,
            )


def _format_exception(e: BaseException) -> str:
    """例外を型名とスタックトレース込みの文字列に整形する。

    Args:
        e: 捕捉した例外である。

    Returns:
        型名・メッセージ・スタックトレースを連結した文字列である。
    """
    exc_type = type(e)
    tb = e.__traceback__
    return "".join(traceback.format_exception(exc_type, e, tb))


class _ControlServicer(
    ctrl_pb2_grpc.ControlServicer,
):
    """
    gRPC Control サービスのサーバー側実装クラス。

    このクラスは gRPC で定義された ctrl.Control サービスを実装し、
    任意の制御オブジェクト（ctrl_obj）の public メソッドを動的に RPC として公開する。

    処理概要::

        method_name = request.method
        target = getattr(self._ctrl_obj, method_name)
        args = adapter.unpack_args(request.args)
        kwargs = adapter.unpack_kwargs(request.kwargs)
        result = target(*args, **kwargs)

    役割:

    - Describe RPC:
      ctrl_obj が持つ public メソッド一覧とそのシグネチャを返す。
    - Call RPC:
      クライアントから指定されたメソッド名を getattr により解決し、
      引数・戻り値をシリアライズして実行結果を返す。

    設計上の特徴:

    - ctrl_obj の型や実装には依存しない。
    - dispatch_core による introspection にのみ依存する。
    - adapter により引数・戻り値の表現形式を統一する。

    Attributes:

        _ctrl_obj:
            実際の制御対象オブジェクト
        _logger:
            任意のロガー（未指定の場合でも動作に影響しない）
    """

    def __init__(
        self,
        *,
        ctrl_obj: Any,
        stream_obj: Optional[Any] = None,
        event_bus: Optional[EventBus] = None,
        logger: Optional[Any] = None,
        log_level: Optional[str] = None,
    ) -> None:
        """
        ControlServicer を初期化する。

        Args:
            ctrl_obj:
                RPC 経由で操作対象となる制御オブジェクト。
                public メソッドのみが RPC として公開される。
            event_bus: イベントよう(Noneならばイベントを使わない)
            logger:
                ログ出力用のオブジェクト。
                None の場合でもクラスの動作自体には影響しない。
        """
        if logger is None:
            log_level = log_level or "INFO"
            logging.basicConfig(level=log_level.upper())
            logger = logging.getLogger(__name__)

        self._logger: Optional[Any] = logger

        self._stream_slots = None
        self._logs_available = False
        self._ctrl_obj = ctrl_obj
        self._stream_obj = stream_obj
        self._event_bus = event_bus

        # ctrl 側がイベントバスを受け取れる実装を持つ場合のみ注入します。
        # ここは gRPC フレームの都合であり、ctrl の設計を強制しない
        setter = getattr(self._ctrl_obj, "_set_event_bus", None)
        if setter is not None:
            try:
                setter(self._event_bus)
            except Exception:
                # ctrl 側の実装事情で注入できないケースはあり得るため、ここでは握りつぶす
                pass

    def Describe(
        self,
        request: ctrl_pb2.Empty,
        context: grpc.ServicerContext,
    ) -> ctrl_pb2.MethodTable:
        """
        制御オブジェクトの public メソッド一覧を返す RPC。

        ctrl_obj に対して dispatch_core.list_public_methods() を適用し、
        各メソッド名とシグネチャを MethodTable として返却する。

        この RPC はクライアント側で:
        - 利用可能な RPC メソッドの列挙
        - 動的メソッドバインド
        に使用される。

        Args:
            request:
                ctrl_pb2.Empty 型のリクエスト（内容は使用しない）
            context:
                gRPC のコンテキストオブジェクト

        Returns:
            ctrl_pb2.MethodTable:
                公開メソッド名とシグネチャの一覧
        """
        log_method: str = "Describe"

        self._logger.info(
            f"[Frame:ControlServicer][{log_method}] called",
        )

        # ctrl_obj が持つ public メソッドを introspection により取得
        infos = []
        if self._ctrl_obj is not None:
            infos = dispatch_core.list_public_methods(self._ctrl_obj)

        # protobuf の MethodTable を構築
        table = ctrl_pb2.MethodTable()
        for info in infos:
            mi = table.methods.add()
            mi.name = info.name
            mi.signature = info.signature

        self._logger.info(f"[Frame:ControlServicer][{log_method}] completed")
        # 旧クライアントは追加メタデータを無視する。
        if self._logs_available:
            context.send_initial_metadata((("frame-logs", "1"),))
        return table

    def Call(
        self,
        request: ctrl_pb2.DispatchRequest,
        context: grpc.ServicerContext,
    ) -> ctrl_pb2.DispatchResponse:
        """配信専用サーバーでは機器メソッドの解決自体を行わない。"""
        if self._ctrl_obj is None:
            context.abort(grpc.StatusCode.UNIMPLEMENTED, "device control disabled")

        # request.method は ctrl_obj の public メソッド名
        method_name: str = str(request.method)

        self._logger.info(f"[Frame:ControlServicer][{method_name}] called")

        # ディスパッチするべきメソッドを見つける
        try:
            # 動的に対象メソッドを解決する（存在しなければ例外）
            target = getattr(self._ctrl_obj, method_name)
        except Exception as e:
            self._logger.error(
                f"[Frame:ControlServicer][{method_name}] getattr failed: {e}"
            )

            return ctrl_pb2.DispatchResponse(
                ok=False,
                result=b"",
                # error=str(e),
                error=_format_exception(e),
            )

        # 実際にメソッドを実行する
        try:
            # protobuf から引数を復元
            args = adapter.unpack_args(request.args)
            kwargs = adapter.unpack_kwargs(request.kwargs)

            self._logger.info(
                f"[Frame:ControlServicer][{method_name}] args={len(args)} kwargs={len(kwargs)}"
            )

            # 実メソッドを実行
            token = log_destination.set(dict(context.invocation_metadata()).get("frame-log-id"))
            try:
                result = target(*args, **kwargs)
            finally:
                log_destination.reset(token)

            # 戻り値を protobuf 用にシリアライズ
            result_bin: bytes = adapter.pack_result(result)

            self._logger.info(f"[Frame:ControlServicer][{method_name}] completed")

            return ctrl_pb2.DispatchResponse(
                ok=True,
                result=result_bin,
                error="",
            )

        except Exception as e:
            self._logger.error(f"[Frame:ControlServicer][{method_name}] failed: {e}")

            return ctrl_pb2.DispatchResponse(
                ok=False,
                result=b"",
                # error=str(e),
                error=_format_exception(e),
            )


    def StreamCall(
        self,
        request: ctrl_pb2.DispatchRequest,
        context: grpc.ServicerContext,
    ):
        """
        明示的に登録された streaming object のメソッドを server-streaming RPC として実行する。

        通常の ctrl_obj / Describe / Call とは分離し、stream_obj の public callable のみを対象とする。
        各 yield 値は既存 Call と同じ adapter.pack_result() で DispatchResponse に格納する。
        """
        method_name: str = str(request.method)
        self._logger.info(
            f"[Frame:ControlServicer][StreamCall:{method_name}] called"
        )

        if self._stream_obj is None:
            yield ctrl_pb2.DispatchResponse(
                ok=False,
                result=b"",
                error="server-streaming is not configured",
            )
            return

        if method_name.startswith("_"):
            yield ctrl_pb2.DispatchResponse(
                ok=False,
                result=b"",
                error=f"stream method is not public: {method_name}",
            )
            return

        # 枠の空きをワーカー上で待つと通常操作も処理できなくなる。
        if self._stream_slots is not None and not self._stream_slots.acquire(False):
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "stream limit reached")
        # 機器のイテレータだけに配送先を渡し、通信層のログはサーバーに残す。
        operation = copy_context()
        destination = dict(context.invocation_metadata()).get("frame-log-id")
        operation.run(log_destination.set, destination)
        try:
            target = getattr(self._stream_obj, method_name)
            if not callable(target):
                raise AttributeError(f"stream method is not callable: {method_name}")

            args = adapter.unpack_args(request.args)
            kwargs = adapter.unpack_kwargs(request.kwargs)
            iterator = iter(operation.run(target, *args, **kwargs))

            try:
                while context.is_active():
                    try:
                        result = operation.run(next, iterator)
                    except StopIteration:
                        break

                    yield ctrl_pb2.DispatchResponse(
                        ok=True,
                        result=adapter.pack_result(result),
                        error="",
                    )
            finally:
                close = getattr(iterator, "close", None)
                if callable(close):
                    operation.run(close)

            self._logger.info(
                f"[Frame:ControlServicer][StreamCall:{method_name}] completed"
            )

        except Exception as e:
            self._logger.error(
                f"[Frame:ControlServicer][StreamCall:{method_name}] failed: {e}"
            )
            yield ctrl_pb2.DispatchResponse(
                ok=False,
                result=b"",
                error=_format_exception(e),
            )
        finally:
            if self._stream_slots is not None:
                self._stream_slots.release()



class _EventsServicer(
    events_pb2_grpc.EventsServicer,
):
    """
    EventBus のイベントを gRPC ストリームで配信するサービス実装。

    Subscribe は EventBus の generator をそのまま gRPC の
    server-side streaming として返す。
    """

    def __init__(
        self,
        *,
        event_bus: EventBus,
        logger: Optional[Any] = None,
        log_level: Optional[str] = None,
    ) -> None:
        """
        Args:
            event_bus: EventBus インスタンス（イベント配信元）
            logger: ロガー（未指定でも動作に影響しない）
            log_level: ログレベル
        """

        if logger is None:
            log_level = log_level or "INFO"
            logging.basicConfig(level=log_level.upper())
            logger = logging.getLogger(__name__)

        self._logger: Optional[Any] = logger
        self._bus = event_bus
        self._log_sink = None
        self._log_slots = None
        self._stream_slots = None

    def Subscribe(
        self,
        request: events_pb2.SubscribeRequest,
        context: grpc.ServicerContext,
    ):
        """
        EventBus の publish を gRPC streaming として転送する。

        Args:
            request: topic / once / source を含む SubscribeRequest
            context: gRPC コンテキスト

        Yields:
            events_pb2.Event: 受信イベント
        """
        topic: str = request.topic
        once: bool = bool(request.once)
        source: str = str(request.source)

        if self._stream_slots is not None and not self._stream_slots.acquire(False):
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "stream limit reached")
        try:
            # ログは一般の topic に公開しない。購読ごとに独立した配送先を持つ。
            target = dict(context.invocation_metadata()).get("frame-log-id")
            if target:
                if self._log_sink is None or not self._log_slots.acquire(False):
                    context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "log limit reached")
                try:
                    handler = _LogSubscription(target)
                    self._log_sink.addHandler(handler)
                    try:
                        yield from handler.stream(context)
                    finally:
                        self._log_sink.removeHandler(handler)
                        handler.close()
                finally:
                    self._log_slots.release()
                return

            for item in self._bus.subscribe(
                topic=topic,
                once=once,
                source=source,
                on_cancel=context.add_callback,
            ):
                yield events_pb2.Event(
                    topic=item.topic,
                    payload=adapter.pack_result(item.payload_obj),
                    ts_ns=item.ts_ns,
                    source=item.source,
                )
        finally:
            if self._stream_slots is not None:
                self._stream_slots.release()


def create_grpc_server(
    *,
    ctrl_obj: Optional[Any] = None,
    stream_obj: Optional[Any] = None,
    forward_logs: bool = True,
    max_workers: int = 10,
    event_bus: Optional[EventBus] = None,
    logger: Optional[Any] = None,
    log_level: Optional[str] = None,
    grpc_options: Optional[Sequence[Tuple[str, Any]]] = None,
) -> grpc.Server:
    """
    Control + Events の両サービスを載せた gRPC server を生成する。

    Args:
        ctrl_obj: 省略すると配信専用。機器操作は公開しない。
        forward_logs: 操作ログの購読を許可する。ローカル保存には影響しない。
        stream_obj: Control/StreamCall のディスパッチ対象。None の場合は streaming 無効。
        max_workers: 同時実行ワーカー数。2 以上では通常操作用に 1 枠残す。
            ログ転送には画像用の余力を含めて 3 以上必要。
        event_bus: EventBus（None の場合は内部生成）
        logger: 制御実体と共有するロガー。保存先とローテーションは起動側で設定する。
        log_level: ログレベル
        grpc_options: grpc.server に渡す option 群。
            大きな画像 bytes を扱う場合は
            grpc.max_send_message_length などを指定する。

    Returns:
        grpc.Server: gRPC サーバーインスタンス
    """
    if logger is None:
        log_level = log_level or "INFO"
        logging.basicConfig(level=log_level.upper())
        logger = logging.getLogger(__name__)

    # EventBus が未指定なら内部で生成する
    if event_bus is None:
        # Event がない時(default EventBus作成)
        event_bus = EventBus()

    # gRPC サーバー本体（ThreadPoolExecutor）
    if grpc_options is None:
        grpc_options = tuple()

    server = grpc.server(
        ThreadPoolExecutor(
            max_workers=max_workers,
        ),
        options=tuple(grpc_options),
    )

    ctrl_servicer = _ControlServicer(
        ctrl_obj=ctrl_obj,
        stream_obj=stream_obj,
        event_bus=event_bus,
        logger=logger,
        log_level=log_level,
    )

    # gRPC サーバー本体（ThreadPoolExecutor）
    ctrl_pb2_grpc.add_ControlServicer_to_server(
        ctrl_servicer,
        server,
    )

    events_servicer = _EventsServicer(
        event_bus=event_bus,
        logger=logger,
        log_level=log_level,
    )

    # 既存の単一ワーカー構成では従来の画像転送を維持し、ログ購読は増やさない。
    stream_limit = max(1, max_workers - 1)
    slots = threading.BoundedSemaphore(stream_limit)
    ctrl_servicer._stream_slots = slots
    events_servicer._stream_slots = slots
    log_limit = min(max_workers // 2, stream_limit - 1)
    # 通信専用の子ロガーが渡されても、機器本体の出力先を購読する。
    sink = getattr(ctrl_obj, "__dict__", {}).get("_logger")
    if sink is None:
        sink = logger
    if hasattr(sink, "get_logger"):
        sink = sink.get_logger()
    if forward_logs and log_limit > 0 and isinstance(sink, logging.Logger):
        ctrl_servicer._logs_available = True
        events_servicer._log_sink = sink
        events_servicer._log_slots = threading.BoundedSemaphore(log_limit)

    # Events サービスを登録
    events_pb2_grpc.add_EventsServicer_to_server(
        events_servicer,
        server,
    )

    return server


class LogServer:
    """同じプロセスの HTTP 操作ログを、呼び出した購読者に配信する。"""

    def __init__(self, *, host: str, port: int, logger: Any):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Log port must be an integer between 1 and 65535")
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        self._address = f"{host}:{port}"
        self._logger = logger
        self._server = None

    def attach(self, app) -> None:
        """FastAPI の起動前に、要求ごとのログ宛先を設定する。"""

        @app.middleware("http")
        async def route_logs(request, call_next):
            token = log_destination.set(request.headers.get("frame-log-id"))
            try:
                return await call_next(request)
            finally:
                log_destination.reset(token)

    def start(self) -> None:
        """ログ専用ポートを確保する。競合時は HTTP 起動前に失敗を返す。"""
        if self._server is not None:
            return
        server = create_grpc_server(
            logger=self._logger,
            grpc_options=(("grpc.so_reuseport", 0),),
        )
        try:
            if not server.add_insecure_port(self._address):
                raise RuntimeError(f"Cannot bind log server at {self._address}")
            server.start()
        except Exception as exc:
            server.stop(0).wait()
            self._logger.error(f"Log server startup failed at {self._address}: {exc}")
            raise
        self._server = server
        self._logger.info(f"gRPC log server listening on {self._address}")

    def stop(self) -> None:
        """購読を終了し、待受ポートを解放する。"""
        if self._server is not None:
            self._server.stop(0).wait()
            self._server = None
            self._logger.info("gRPC log server stopped")
