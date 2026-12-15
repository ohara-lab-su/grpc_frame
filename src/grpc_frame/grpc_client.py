#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Kengo NAKADA
kengo.nakada@mat.shimane-u.ac.jp
kengo.nakada@gmail.com

gRPC クライアント実装（動的メソッドバインド）

- Describe RPC でサーバー側メソッド一覧を取得
- 各メソッドを Python メソッドとして動的にバインド
- Call RPC で実行し、adapter で引数/戻り値を変換
- Events/Subscribe によりイベントをストリーム受信
"""

from __future__ import annotations
from typing import Any, Dict, List, Optional, Union, Tuple, Callable, Sequence
import asyncio
import json
import logging
import threading
import uuid

import grpc

import grpc_frame.adapter as adapter

# proto 追加で追加する
import grpc_frame.ctrl_pb2 as ctrl_pb2
import grpc_frame.events_pb2 as events_pb2


class GrpcClient:
    """
    gRPC Control サービスに対する汎用クライアントクラス。

    このクラスは ctrl.Control サービスに接続し、
    サーバー側で公開されている制御メソッドを Describe RPC により取得し、
    各メソッドを Python メソッドとして動的にバインドする。

    クライアントは Describe を読んで動的に
    setattr(self, name, dispatcher)する

        1. 起動時に Describe を呼び、
        2. 返ってきた methods 全部を self.<method名> に動的に生やす
        （さらに _raw_<method名> にも退避）。

    「 API を gRPC 化する」だけなら ctrl_obj に public メソッドを増やすだけ
    proto 変更なしでクライアント側にも反映

    設計上の特徴:
    - gRPC の low-level API（unary_unary）を直接使用する
    - protobuf の Stub クラスには依存しない
    - サーバー側のメソッド追加・削除に対してクライアント側のコード変更を不要とする
    - adapter を用いて引数・戻り値の表現形式を統一する

    Attributes:
        _channel:
            gRPC サーバーとの通信に使用する Channel
        _rpc_describe:
            ctrl.Control/Describe RPC 呼び出し関数
        _rpc_call:
            ctrl.Control/Call RPC 呼び出し関数
        _method_table:
            サーバー側メソッド名とシグネチャの対応表
        _logger:
            クライアント動作記録用ロガー
        _timeout_sec:
            RPC 呼び出し時のタイムアウト秒数
    """

    def __init__(
        self,
        server_ip: str,
        server_port: int,
        timeout_sec: Optional[float] = None,
        logger: Optional[Any] = None,
        log_level: str = None,
        grpc_options: Optional[Sequence[Tuple[str, Any]]] = None,
        *,
        stream_only: bool = False,
        log_id: Optional[str] = None,
    ) -> None:
        """
        GrpcClient を初期化する。

        指定されたサーバーアドレスに対して gRPC Channel を生成し、
        Describe RPC を用いてサーバー側の公開メソッド一覧を取得する。
        取得した各メソッドは動的に Python メソッドとして self にバインドされる。

        Args:
            server_ip:
                gRPC サーバーの IP アドレス
            server_port:
                gRPC サーバーのポート番号
            logger:
                ログ出力用オブジェクト。
                None の場合は標準 logging を使用する。
            log_level:
                logger 未指定時に使用するログレベル
            timeout_sec:
                RPC 呼び出し時のタイムアウト秒数。
                None の場合は gRPC のデフォルト挙動に従う。
            log_id: HTTP 購読を再開するときに引き継ぐ識別子。
            stream_only: 配信専用。機器メソッドを結合せず、HTTP 連携用の log_id を提供する。
            grpc_options:
                grpc.insecure_channel に渡す option 群。
                大きな画像 bytes を扱う場合は
                grpc.max_receive_message_length などを指定する。
        """
        if logger is None:
            log_level = log_level or "INFO"
            logging.basicConfig(level=log_level.upper())
            logger = logging.getLogger(__name__)

        self._logger: Optional[Any] = logger
        self._timeout_sec: Optional[float] = timeout_sec
        self._log_lock = threading.Lock()
        self._log_id = log_id
        if self._log_id is None:
            self._log_id = uuid.uuid4().hex
        self._log_call = None
        self._log_metadata = ()
        self._log_supported = False
        self._log_closed = False

        addr: str = f"{server_ip}:{server_port}"

        self._logger.info(f"[Frame:GrpcClient] connect to {addr}")

        # 非 TLS の gRPC チャネルを生成
        if grpc_options is None:
            grpc_options = tuple()

        self._grpc_options = tuple(grpc_options)

        self._channel: grpc.Channel = grpc.insecure_channel(
            addr,
            options=self._grpc_options,
        )

        # Describe RPC（メソッド一覧取得）を low-level API で定義
        self._rpc_describe = self._channel.unary_unary(
            "/ctrl.Control/Describe",
            request_serializer=ctrl_pb2.Empty.SerializeToString,
            response_deserializer=ctrl_pb2.MethodTable.FromString,
        )

        # Call RPC（汎用メソッド呼び出し）を low-level API で定義
        self._rpc_call = self._channel.unary_unary(
            "/ctrl.Control/Call",
            request_serializer=ctrl_pb2.DispatchRequest.SerializeToString,
            response_deserializer=ctrl_pb2.DispatchResponse.FromString,
        )

        # StreamCall RPC（汎用 server-streaming 呼び出し）
        self._rpc_stream_call = self._channel.unary_stream(
            "/ctrl.Control/StreamCall",
            request_serializer=ctrl_pb2.DispatchRequest.SerializeToString,
            response_deserializer=ctrl_pb2.DispatchResponse.FromString,
        )

        # Event
        self._rpc_subscribe = self._channel.unary_stream(
            "/frame.Events/Subscribe",
            request_serializer=events_pb2.SubscribeRequest.SerializeToString,
            response_deserializer=events_pb2.Event.FromString,
        )

        # サーバー側メソッド名とシグネチャの対応表
        self._method_table: Dict[str, str] = {}

        # 接続失敗時にはチャネルを残さない。配信専用では機器 API を結合しない。
        try:
            # 外部の購読者は待受停止中も HTTP を使えるよう、Describe で直接確認する。
            if log_id is None and not self.wait_for_ready(timeout_sec=2.0):
                raise RuntimeError(f"gRPC server not ready: {addr}")
            if stream_only:
                self.log_id = self._log_id
            self._bind_remote_methods(stream_only=stream_only)
        except Exception:
            self._channel.close()
            raise

    def wait_for_ready(self, timeout_sec: float = 2.0) -> bool:
        try:
            grpc.channel_ready_future(self._channel).result(timeout=timeout_sec)
            return True
        except Exception:
            return False

    def is_connected(self) -> bool:
        """
        gRPC サーバーとの接続可否を確認する。

        Describe RPC を実行できるかどうかをもって、
        サーバーが到達可能かつ応答可能であるかを判定する。

        Returns:
            bool:
                Describe RPC が成功した場合 True、
                例外が発生した場合 False
        """
        try:
            # self._logger.debug("[GrpcClient] check connection")

            # Describe RPC が成功するかで接続可否を判定
            _ = self._rpc_describe(
                ctrl_pb2.Empty(),
                timeout=self._timeout_sec,
            )
            return True

        except Exception:
            return False

    def _bind_remote_methods(self, *, stream_only: bool = False) -> None:
        """
        サーバー側の公開メソッドを取得し、動的にバインドする。

        Describe RPC を用いてサーバー側の MethodTable を取得し、
        各メソッドについて dispatcher 関数を生成して self に属性として追加する。

        この処理により、
        クライアント側からは通常の Python メソッド呼び出しとして
        RPC を透過的に利用できるようになる。
        """
        self._logger.info("[Frame:GrpcClient] Describe request")

        # 配信専用では機能確認だけに短い期限を設定し、画像転送の期限は変えない。
        timeout = self._timeout_sec
        if stream_only:
            timeout = 2.0
        table, rpc = self._rpc_describe.with_call(
            ctrl_pb2.Empty(),
            timeout=timeout,
        )

        # 旧サーバーにも Subscribe があるので、対応表明がある場合だけ購読する。
        self._log_supported = dict(rpc.initial_metadata()).get("frame-logs") == "1"

        if stream_only:
            return

        # 各メソッドについて dispatcher を生成し self に動的追加
        for m in table.methods:
            name: str = str(m.name)
            sig: str = str(m.signature)

            # メソッド名とシグネチャを内部表に保存
            self._method_table[name] = sig

            self._logger.info(f"[Frame:GrpcClient] bind method: {name} {sig}")

            # method_name 固定の dispatcher 関数を生成
            dispatcher = self._make_dispatcher(method_name=name)

            # 公開API
            setattr(self, name, dispatcher)

            # 元の dispatcher を必ず退避
            setattr(self, f"_raw_{name}", dispatcher)

        self._logger.info("[Frame:GrpcClient] method binding completed")

    def _make_dispatcher(
        self,
        *,
        method_name: str,
    ) -> Callable[..., Any]:
        """
        指定されたメソッド名に対応する RPC 呼び出し関数を生成する。

        生成される関数は以下の処理を行う:
        - Python の ``*args`` / ``**kwargs`` を adapter によりシリアライズ
        - ctrl.Control/Call RPC を実行
        - 戻り値をデシリアライズして返却
        - サーバー側エラー時は RuntimeError を送出

        Args:
            method_name:
                サーバー側で公開されているメソッド名

        Returns:
            Callable[..., Any]:
                RPC 呼び出しを行う関数
        """

        # サーバー側 1 メソッドに対応するローカル関数を生成
        def _method(
            *args: Any,
            **kwargs: Any,
        ) -> Any:
            """"""
            is_silent: bool = bool(getattr(_method, "_frame_silent", False))

            # 呼び出すfunction でこの表示の有無を変更する
            if not is_silent:
                self._logger.info(
                    f"[Frame:GrpcClient][{method_name}] call"
                )

            # Python 引数を protobuf 送信用にシリアライズ
            args_bin: bytes = adapter.pack_args(tuple(args))
            kwargs_bin: bytes = adapter.pack_kwargs(kwargs)

            # RPC リクエストを構築 (DispatchRequest を構築)
            req = ctrl_pb2.DispatchRequest(
                method=method_name,
                args=args_bin,
                kwargs=kwargs_bin,
            )

            # Call RPC を実行
            resp = self._rpc_call(
                req,
                timeout=self._timeout_sec,
                metadata=self._log_metadata,
            )

            ok: bool = bool(resp.ok)
            if ok:
                if not is_silent:
                    self._logger.info(f"[Frame:GrpcClient][{method_name}] completed")
                # 戻り値をデシリアライズして返却 (pytonオブジェクトに復元)
                return adapter.unpack_result(resp.result)

            err: str = str(resp.error)
            if not is_silent:
                self._logger.info(f"[Frame:GrpcClient][{method_name}] failed: {err}")
            raise RuntimeError(err)

        # 動的に生成した関数名を RPC メソッド名に合わせる
        _method.__name__ = method_name
        return _method

    def stream_call(
        self,
        method_name: str,
        *args: Any,
        **kwargs: Any,
    ):
        """
        server-streaming として明示公開されたメソッドを呼び出す。

        Describe/Call による通常の動的メソッドバインドとは独立した低レベル API。
        各レスポンスは既存 Call と同じ adapter.unpack_result() で復元する。
        """
        args_bin: bytes = adapter.pack_args(tuple(args))
        kwargs_bin: bytes = adapter.pack_kwargs(kwargs)

        req = ctrl_pb2.DispatchRequest(
            method=str(method_name),
            args=args_bin,
            kwargs=kwargs_bin,
        )

        call = self._rpc_stream_call(
            req,
            timeout=self._timeout_sec,
            metadata=self._log_metadata,
        )
        try:
            for resp in call:
                if bool(resp.ok):
                    yield adapter.unpack_result(resp.result)
                    continue
                raise RuntimeError(str(resp.error))
        finally:
            cancel = getattr(call, "cancel", None)
            if callable(cancel):
                cancel()

    def start_log_forwarding(self) -> bool:
        """この Proxy の操作ログだけを購読する。未対応・枠不足では False。"""
        with self._log_lock:
            if self._log_closed or not self._log_supported:
                return False
            if self._log_call is not None and self._log_call.is_active():
                return True

            # 初回の機器操作より前にサーバーの購読登録を確認する。
            self._log_metadata = ()
            metadata = (("frame-log-id", self._log_id),)
            call = self._rpc_subscribe(
                events_pb2.SubscribeRequest(),
                metadata=metadata,
            )
            ready = threading.Event()
            worker = threading.Thread(
                target=GrpcClient._receive_logs,
                args=(call, self._logger, ready),
                daemon=True,
            )
            worker.start()
            if not ready.wait(2.0) or not call.is_active():
                call.cancel()
                self._logger.warning("Server log forwarding unavailable")
                return False
            self._log_call = call
            self._log_metadata = metadata
            return True

    @staticmethod
    def _receive_logs(call, logger, ready):
        """元の時刻と発生元を保持し、クライアント既存の出力先へ配送する。"""
        try:
            if dict(call.initial_metadata()).get("frame-logs") != "ready":
                return
            ready.set()
            sink = logger
            if hasattr(logger, "get_logger"):
                sink = logger.get_logger()
            for event in call:
                data = json.loads(event.payload)
                dropped = data.pop("dropped")
                if dropped:
                    logger.warning(f"Skipped {dropped} server log records")
                data["forwarded"] = True
                if isinstance(sink, logging.Logger):
                    sink.handle(logging.makeLogRecord(data))
                else:
                    name = data["levelname"].lower()
                    output = getattr(logger, name, logger.info)
                    output(data["msg"])
        except grpc.RpcError as exc:
            if ready.is_set() and exc.code() != grpc.StatusCode.CANCELLED:
                logger.warning(f"Server log stream ended: {exc.code()}")
        except Exception as exc:
            logger.warning(f"Server log forwarding failed: {exc}")
        finally:
            call.cancel()
            ready.set()

    def stop_log_forwarding(self) -> None:
        """ログだけを停止し、画像転送と機器接続は維持する。"""
        with self._log_lock:
            self._log_metadata = ()
            if self._log_call is not None:
                self._log_call.cancel()
                self._log_call = None

    def close(self) -> None:
        """
        gRPC Channel をクローズする。

        クライアント終了時に呼び出されることを想定しており、
        通信リソースを明示的に解放する。
        """
        self._log_closed = True
        GrpcClient.stop_log_forwarding(self)
        self._logger.info("[Frame:GrpcClient] close channel")
        try:
            self._channel.close()
        except Exception:
            pass

    # def subscribe(self, *, topic: str) -> Any:
    #     req = events_pb2.SubscribeRequest(topic=str(topic))
    #     resp_iter = self._rpc_subscribe(req, timeout=None)

    #     for ev in resp_iter:
    #         yield adapter._try_json_loads(bytes(ev.payload))

    def subscribe(
        self,
        *,
        topic: str,
        once: bool = False,
        source: str = "",
    ):
        """
        Events/Subscribe RPC の薄いラッパー。

        Args:
            topic: 購読トピック名
            once: 1件だけ受け取って終了するなら True
            source: イベントの発生元フィルタ

        Yields:
            payload: adapter で復元されたイベント payload
        """
        # サブスクライブ要求を構築
        req = events_pb2.SubscribeRequest(
            topic=str(topic),
            once=bool(once),
            source=str(source),
        )
        # server-side streaming を開始
        resp_iter = self._rpc_subscribe(req, timeout=None)

        try:
            for ev in resp_iter:
                # payload を復元して返す
                yield adapter.unpack_result(ev.payload)
                if once:
                    break
        finally:
            resp_iter.cancel()


class SyncGrpcClient(GrpcClient):
    def __init__(
        self,
        server_ip: str,
        server_port: int,
        timeout_sec: Optional[float] = None,
        logger: Optional[Any] = None,
        log_level: str = None,
        grpc_options: Optional[Sequence[Tuple[str, Any]]] = None,
    ) -> None:
        super().__init__(
            server_ip=server_ip,
            server_port=server_port,
            timeout_sec=timeout_sec,
            logger=logger,
            log_level=log_level,
            grpc_options=grpc_options,
        )


class AsyncGrpcClient(GrpcClient):
    def __init__(
        self,
        server_ip: str,
        server_port: int,
        timeout_sec: Optional[float] = None,
        logger: Optional[Any] = None,
        log_level: str = None,
        grpc_options: Optional[Sequence[Tuple[str, Any]]] = None,
    ) -> None:
        super().__init__(
            server_ip=server_ip,
            server_port=server_port,
            timeout_sec=timeout_sec,
            logger=logger,
            log_level=log_level,
            grpc_options=grpc_options,
        )
        self._wrap_async_methods()

    def _wrap_async_methods(self) -> None:
        # Describe で取得したメソッド群を async 化
        for name in list(self._method_table.keys()):
            raw = getattr(self, f"_raw_{name}", None) or getattr(self, name)
            async_method = self._make_async_method(
                name=name,
                raw_method=raw,
            )
            setattr(self, name, async_method)

    async def _run_in_thread(
        self,
        raw_method: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Any:
        def _call():
            return raw_method(*args, **kwargs)

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, _call)

    def _make_async_method(
        self,
        *,
        name: str,
        raw_method: Callable[..., Any],
    ):
        async def _method(
            *args: Any,
            **kwargs: Any,
        ) -> Any:
            return await self._run_in_thread(
                raw_method,
                args,
                kwargs,
            )

        _method.__name__ = name
        return _method


class LogClient:
    """HTTP クライアントごとに識別子を固定し、購読中だけ通信する。"""

    def __init__(self, *, host: str, port: int, logger: Any):
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        self._host = host
        self._port = port
        self._logger = logger
        self.headers = {"frame-log-id": uuid.uuid4().hex}
        self._client = None
        self._closed = False

    def start_log_forwarding(self) -> bool:
        """購読を開始する。転送先が停止中でも HTTP の利用は継続できる。"""
        if self._closed:
            return False
        try:
            if self._client is None:
                self._client = GrpcClient(
                    self._host,
                    self._port,
                    logger=self._logger,
                    stream_only=True,
                    log_id=self.headers["frame-log-id"],
                )
            if self._client.start_log_forwarding():
                return True
        except (grpc.RpcError, RuntimeError) as exc:
            self._logger.warning(f"Log forwarding unavailable: {exc}")
        self.stop_log_forwarding()
        return False

    def stop_log_forwarding(self) -> None:
        """購読を解除する。再開時も同じ HTTP ヘッダーを使用する。"""
        if self._client is not None:
            self._client.close()
            self._client = None

    def close(self) -> None:
        """所有元の HTTP クライアントの終了に合わせて購読を終了する。"""
        self._closed = True
        self.stop_log_forwarding()
