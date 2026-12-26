# 操作ログの転送とストリームの運用

[![en](https://img.shields.io/badge/lang-en-red.svg)](https://ohara-lab-su.github.io/grpc_frame/en/tutorials/advanced.html) [![ja](https://img.shields.io/badge/lang-ja-yellow.svg)](https://ohara-lab-su.github.io/grpc_frame/ja/tutorials/advanced.html)

[![GitHub](https://img.shields.io/badge/GitHub-ohara--lab--su%2Fgrpc_frame-181717?logo=github)](https://github.com/ohara-lab-su/grpc_frame/)
[![GitHub Pages](https://img.shields.io/badge/GitHub%20Pages-Documentation-222222?logo=githubpages&logoColor=white)](https://ohara-lab-su.github.io/grpc_frame/ja/)
[![Ohara Lab](https://img.shields.io/badge/Ohara%20Lab-Home-4B5563?logo=homeassistant&logoColor=white)](https://ohara-lab-su.github.io/index.html)

## 最初の一回を追う

v0.6 系のログ転送では、機器のメソッドを呼び出す側で、処理の途中経過を読めます。
まず機器制御を gRPC で行う例を試します。HTTP で制御している場合は、
後述の `LogServer` を使うと機器の公開方法を変えずに済みます。

### サーバーで機器とロガーを共有する

次の例は実機を使いません。準備と測定にそれぞれ 0.5 秒かかる機器を想定します。
直結なら `device.measure(3)` と呼ぶクラスをそのまま公開します。
書き込み可能なディレクトリで実行してください。

```python
import time

from grpc_frame.grpc_server import create_grpc_server
from x_logger import XLogger


class Detector:
    def __init__(self, logger):
        self._logger = logger

    def measure(self, count):
        self._logger.info(f"Preparing {count} samples")
        time.sleep(0.5)
        self._logger.info("Acquiring")
        time.sleep(0.5)
        return count


logger = XLogger(
    logger_name="detector",
    log_level="info",
    log_mode="rotate",
    log_name="detector.log",
    backup_count=30,
)
device = Detector(logger)
server = create_grpc_server(ctrl_obj=device, logger=logger)
port = server.add_insecure_port("127.0.0.1:50051")
server.start()
try:
    logger.info(f"Listening on 127.0.0.1:{port}")
    server.wait_for_termination()
finally:
    server.stop(grace=5).wait()
```

### 別の端末から呼び出す

```python
from grpc_frame import DeviceProxy, SyncGrpcClient, register_device_proxy
from x_logger import XLogger

register_device_proxy("Detector", sync_client_cls=SyncGrpcClient)
logger = XLogger(log_level="info", logger_name="experiment")
detector = DeviceProxy(
    "Detector", "127.0.0.1", 50051, async_mode=False, logger=logger,
)
try:
    logger.info("Starting scan")
    result = detector.measure(3)
    logger.info(f"Result = {result}")
finally:
    detector.close()
```

サーバーの `detector.log` に `Preparing 3 samples`、`Acquiring` が残り、
クライアントにも両方が届きます。`Starting scan` と `Result = 3` はクライアントが
独自に記録したものです。起動時の `Listening` はどの呼び出しにも属しません。

同じサーバーに二つのクライアントを接続し、片方だけ `measure(4)` に変えると、
それぞれに自分の準備件数だけが表示されます。片方の `DeviceProxy` 生成時に
`forward_logs=False` を指定すると、その端末では機器の進捗表示が消えます。
呼び出しの結果とサーバーの記録は変わりません。

### 購読と操作をどう対応付けるか

1. `DeviceProxy` が生成する `GrpcClient` は、`Describe` の応答メタデータ
   `frame-logs=1` で対応を確認します。古いサーバーに通常のイベント購読があっても、
   この情報がなければログは購読しません。`GrpcClient` を直接生成した場合は
   `start_log_forwarding()` を明示的に呼びます。
2. `Events/Subscribe` に `frame-log-id` を付けます。サーバーがロガーに購読用の
   ハンドラーを登録し、`frame-logs=ready` を返してから操作に識別子を付けます。
3. `Call` と `StreamCall` の実行時に、サーバーはその識別子を実行コンテキストに設定します。
   一致する購読者のバッファに記録を渡し、送信は購読側のワーカーが行います。
   同じ Proxy から並行して実行した操作は同じ宛先です。識別子は操作番号ではありません。
4. 受信スレッドで記録を復元し、クライアントのロガーへ渡します。
   転送済みの記録には `forwarded=True` が付き、再転送を防ぎます。
   出力元のホストは `origin_host` に入ります。

機器のメソッドが失敗しても、その失敗を記録していなければ、同内容のログが自動的に届く
保証はありません。エラーの判定や復旧には機器 API の応答を使います。

## HTTP 操作のログだけを購読する

機器操作は従来の HTTP で実行します。FastAPI アプリの起動前に、機器と同じ
ロガーを使う `LogServer` を取り付けます。次の `run_http` は既存の HTTP 起動処理です。
ログ転送が不要なら、従来どおり `run_http()` だけを実行します。

```python
from grpc_frame import LogServer

logs = LogServer(host="127.0.0.1", port=50054, logger=logger)
logs.attach(app)
logs.start()
try:
    run_http()
finally:
    logs.stop()
```

各 HTTP クライアントに一つの購読を割り当てます。`http` は既存の HTTP クライアント、
`run_operation` はそのクライアントを使う機器操作です。

```python
from grpc_frame import LogClient

logs = LogClient(host="127.0.0.1", port=50054, logger=logger)
http.headers.update(logs.headers)
try:
    logs.start_log_forwarding()
    run_operation(http)
finally:
    logs.close()
```

ミドルウェアは要求の間だけ `frame-log-id` を転送先に設定します。
購読を停止すると通信は閉じます。再開時は同じヘッダーを使い、過去のログは再送しません。
サーバーの起動時など、宛先のないログはサーバー側に残ります。
識別子には認証機能がありません。平文の通信は信頼できるネットワーク内で使います。

### ese774_frame と UR の例

`ese774_frame` v0.7.0 の HTTP クライアントには、購読を任意に組み込めます。
上の例で手動設定したヘッダーや購読の寿命を、機器の登録時に一度指定できます。

1. UR の `examples/run_server.py` で配信を併設する場合、起動側が
   `LogServer.attach(server.app)` と `start()` を実行してから HTTP を開始します。
   例の設定では HTTP は 8004 番、ログは 50054 番です。`UrCtrl` を生成・解放するのは
   `FastApiServer` だけです。配信ポートの確保に失敗すると、この起動順では HTTP も開始しません。
2. UR の機器登録で `log_client_factory` に渡す生成関数は、HTTP 接続先のホストと
   設定の `GRPC_PORT` から `LogClient` を作ります。`ese774_frame` が
   `LogClient.headers` を同期・非同期の HTTP 要求とプロパティ照会に適用します。
   設定にポートがない場合や `LogClient` を読み込めない場合は HTTP 単独で動作します。
3. 例えば `turn_on_motor()` が電源投入とブレーキ解除を順に必要とする場合、
   `powerOn()` と `brakeRelease()` のログは各指令を出す直前の記録です。
   制御側が状態遷移を確認してから HTTP で結果を返します。すでに運転可能なら、
   どちらの指令も不要です。ログ件数から成功を判断することはできません。
4. クライアント側で購読を開始できなくても HTTP 操作は続けられます。
   `stop_log_forwarding()` は購読用チャネルを閉じ、再開時には同じ識別子を使います。
   終了時は同期版で `client.close()`、非同期版で `await client.close()` を呼びます。

この構成で gRPC が担当するのはログ配信だけです。`ese774_frame` 自体は配信方式を
指定しません。[HTTP 側の登録方法と購読仕様](https://ohara-lab-su.github.io/ese774_frame/ja/tutorials/ese774_intro.html)

## 配信専用で使う場合

HTTP で測定を開始し、進捗と画像を gRPC で受け取る例です。
機器の生成・解放は HTTP 側で行います。機器と配信サーバーには同じ
`logger` を渡します。ログの設定例は次節にあります。

### サーバーの設定

| gRPC で配信するもの | `create_grpc_server` の引数 |
| --- | --- |
| 操作ログ | `logger=logger` |
| 画像 | `logger=logger, stream_obj=images, forward_logs=False` |
| 操作ログと画像 | `logger=logger, stream_obj=images` |

`ctrl_obj` を省略すると、`Describe` が返す機器メソッド一覧は空になり、
`Call` は `UNIMPLEMENTED` を返します。`StreamCall` は独立して
`stream_obj` の公開メソッドを呼べるため、`images` には配信用のメソッドだけを持つ
オブジェクトを渡してください。次の例では、`images.frames()` が測定済みの画像を bytes で
順に返すとします。`frames` はアプリケーション側で定義する名前です。

```python
from grpc_frame.grpc_server import create_grpc_server

server = create_grpc_server(stream_obj=images, logger=logger)
server.add_insecure_port("127.0.0.1:50051")
server.start()
```

この例では同じホストから接続します。HTTP サービスの終了時に
`server.stop(grace=5).wait()` で配信を停止します。

### クライアントでの受信

`stream_only=True` では初期化時の `Describe` でログ転送の対応状況を確認し、
機器メソッドの登録を省きます。この問い合わせの期限は 2 秒です。
画像転送には `timeout_sec` が適用されます。ログを受け取る場合は、
HTTP 要求を送る前に購読を開始します。

```python
from grpc_frame.grpc_client import GrpcClient

client = GrpcClient("127.0.0.1", 50051, stream_only=True, logger=logger)
try:
    if not client.start_log_forwarding():
        raise RuntimeError("Operation logs unavailable")
    measure_over_http(log_id=client.log_id)
    for frame in client.stream_call("frames"):
        logger.info(f"Received image ({len(frame)} bytes)")
finally:
    client.close()
```

この例の `measure_over_http` は、`client.log_id` を要求に含めて測定完了を待つ
アプリケーション側の処理です。画像だけを受け取る場合は購読と識別子の送信を省きます。
ログだけを受け取る場合は `stream_call()` を省きます。

### HTTP 要求ごとのログの宛先

HTTP ハンドラーと gRPC サーバーを同じプロセスで動かします。
HTTP 側で要求から取り出した `log_id` を機器操作の間だけ設定します。
別の要求に宛先が引き継がれないよう、例外が発生しても元に戻します。

```python
from grpc_frame.grpc_server import log_destination

token = log_destination.set(log_id)
try:
    device.measure()
finally:
    log_destination.reset(token)
```

`device.measure()` は機器側の測定メソッドの例です。HTTP で識別子を渡す方法は
アプリケーション側で決めます。識別子は認証には使えません。

## ログの発生元と保存先

直結では、起動側が生成したロガーを制御クラスに渡します。サーバーでも同じ構成を使います。
例えば、起動側で保存フォルダを用意し、次のロガーを制御クラスと
`create_grpc_server` の両方に渡すと、サーバーの画面と日別ファイルに記録できます。

```python
from x_logger import XLogger

logger = XLogger(
    logger_name="detector",
    log_mode="rotate",
    log_name="/data/log/detector.log",
    backup_count=30,
)
```

サーバーは機器の `_logger` を優先し、ない場合はサーバーに渡したロガーを使います。
Python の Logger または `get_logger()` でそれを取得できるロガーが対象です。
`DeviceProxy` は `Describe` の応答メタデータで対応を確認し、
同じチャネルで画像とは別に `Events/Subscribe` を開きます。
クライアント側の `logger` は送信しません。受信した記録には元の時刻・レベル・
ロガー名が残り、クライアントの出力ハンドラーの設定が適用されます。

`Call` と `StreamCall` の実行中に、呼び出した Proxy に対応するログを転送します。
COM 専用スレッドには呼び出しのコンテキストを引き継ぎます。
機器が独自に起動した別スレッドの記録、起動時の記録、他の Proxy の記録は対象外です。
通信路と識別子は認証を提供しません。信頼できるネットワーク内で使ってください。

## イベントとストリーミング

ログ転送は `Events/Subscribe` を使いますが、一般のイベントトピックには流れません。
`frame-log-id` の有無でサーバーが購読先を選びます。画像などのデータには、
用途に応じて次の二つの経路を使えます。

`GrpcClient.subscribe(topic=..., once=False, source="")` は `Events/Subscribe` により `EventBus` のイベントを受信します。サーバー側の制御クラスは `_set_event_bus(bus)` を実装すればバスを受け取れます。`image_server` の `ImageStreamGrpcService` はJPEG画像をトピックへ配信し、クライアント側で復号する例です。一方、`GrpcClient.stream_call(method_name, *args, **kwargs)` は、`stream_obj=...` を設定したサーバーの `Control/StreamCall` を使います。`stream_obj` は通常の `ctrl_obj` と異なり、`Describe` による動的バインドの対象ではありません。

A&D readerの例では、`prepare_event_measurement()` が `stream_start`、`event_set_config`、`set_trigger_mode`、`event_arm` という複数のリモート操作をまとめ、`wait_event()` でイベントを待ちます。これらはA&D reader固有の便利メソッドであり、`grpc_frame` 本体のAPIではありません。

## 画像転送と購読枠


`max_workers=10` では画像・イベント・ログの合計が最大 9 本、そのうちログは最大 5 本です。
画像とログを各 1 本使う 5 台の Proxy には 11 ワーカー以上が必要です。
通常操作の並行数も考慮して決めてください。2 ワーカー以上では長時間ストリーム用の
上限を総数から 1 引いた数とし、ログは総数の半分以下で他のストリーム用に 1 枠残します。
1 ワーカーでは既存の単一ストリームを許可します。2 以下ではログ転送を開始しません。
上限を超えるストリームは `RESOURCE_EXHAUSTED` になります。
通常操作自体が長時間実行されている場合の応答時間は保証されません。

`create_grpc_server(forward_logs=False)` は、そのサーバーの全クライアントへの
操作ログ転送を無効にします。サーバー側の記録と画像配信は継続します。
`DeviceProxy` に `forward_logs=False` を渡すと、その Proxy だけが初期購読を省きます。
同期・非同期とも転送の操作は同期式です。
`start_log_forwarding()` は購読中または開始成功で `True`、未対応・枠不足などでは
`False` を返します。空きができたら再度開始できます。
`stop_log_forwarding()` はログだけを解除します。再開時の履歴再送はありません。
機器に同名の操作がある場合、そちらを優先します。転送を操作するには
`GrpcClient.stop_log_forwarding(client)` と `GrpcClient.start_log_forwarding(client)` を使います。

転送は実行中の確認用です。1 件の本文は先頭 16,384 文字、転送待ちは購読ごとに直近
256 件までです。超過時には古い記録を落とし、次の受信時に欠落数を通知します。
停止・切断直前の未受信ログは失われる場合があります。完全な記録はサーバー側で保存してください。

## 同期・非同期クライアント

`SyncGrpcClient` は同期呼び出し用です。`AsyncGrpcClient` は同期gRPC呼び出しを `loop.run_in_executor(None, ...)` で実行する方式であり、**ネイティブの `grpc.aio` 実装ではありません**。非同期クライアントで動的バインドされたメソッドは `await` が必要です。A&D readerの非同期クライアントがその使用例です。

## データ形式とセキュリティ

`adapter` はJSONによるシリアライズを優先し、タプルとbytesを専用表現で処理します。JSON化できない場合はpickleへフォールバックします。pickleの復元は任意コード実行につながるため、**信頼できる相手とだけ通信してください**。一般のPythonオブジェクトを完全に同一の状態で共有する機構ではありません。また、公開メソッドの列挙は認可機能ではないため、外部公開する場合はネットワークアクセスを制限してください。

## COM制御

`grpc_com` の `ComExecutionRunner`、`ThreadSafeCtrlProxy`、`create_com_grpc_server` は、COMの生成とメソッド実行を専用スレッドへ固定する仕組みです。gRPCワーカースレッドからCOMオブジェクトを直接操作せず、この補助モジュールを利用します。

## 型補完

動的ディスパッチだけではIDEに制御クラスの型情報が伝わりません。`make_pyi` の生成機能を利用して、元の制御クラスとクライアントクラスから `.pyi` を自動生成します。A&D readerの `make_pyi.py` は同期・非同期両方の生成例です。`.pyi` を手書きする必要はありません。

## 実装上の注意

同期・非同期クライアントとも `grpc_options` をチャネルに渡します。
機器側に同名メソッドがあると、動的に結合した機器操作が優先されます。

## Describe と RPC 呼び出し許可の違い

`dispatch_core.list_public_methods()` は `Describe` の表示対象を絞りますが、サーバー側の `Control/Call` は `getattr(self._ctrl_obj, method_name)` で直接メソッドを解決します。サーバー側では `Describe` に含まれない名前を拒否する検査がありません。`_` 接頭辞やプロパティ除外はアクセス制御ではなく、信頼できないクライアントからの呼び出しを防ぎません。サーバーを外部公開する場合はサーバー側の許可リストと認証などが別途必要です。
