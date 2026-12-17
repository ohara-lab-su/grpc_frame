# チュートリアル：ローカル制御クラスから透過型プロキシへ

[![en](https://img.shields.io/badge/lang-en-red.svg)](https://ohara-lab-su.github.io/grpc_frame/en/tutorials/grpc_intro.html) [![ja](https://img.shields.io/badge/lang-ja-yellow.svg)](https://ohara-lab-su.github.io/grpc_frame/ja/tutorials/grpc_intro.html)

## インストールと確認

サーバーとクライアントを実行するそれぞれの Python 環境でインストールします。v0.5.21 以降は PyPI のソース配布（sdist）から、インストール先で `ctrl.proto` と `events.proto` の Python モジュールを生成します。

```sh
python -m pip install --upgrade --no-binary=grpc-frame --no-cache-dir --verbose grpc-frame
python -c "from grpc_frame.grpc_server import create_grpc_server"
```

この指定では、`pip` が `grpc-frame` のソース配布を選び、キャッシュ済みのビルド結果を使わずに生成します。出力の `[proto] BUILD` で処理中のファイルと出力先、`[proto] OK` または `[proto] FAILED` で結果を確認できます。同じ版を入れ直して生成するには `--force-reinstall` を追加します。2行目はサーバーモジュールを読み込めるか確認します。

### 既存の gRPC 環境を使う場合

v0.6.4 の依存条件は次のとおりです。`grpcio-tools` はソースからのビルド時に
Python モジュールを生成します。通常の隔離ビルドでは、実行環境に導入済みの
`grpcio-tools` は更新されません。

| Python | ビルド用 `grpcio-tools` | 実行時 `grpcio` | 実行時 `protobuf` |
| --- | --- | --- | --- |
| 3.7–3.11 | `==1.54.3` | `>=1.54.3` | `>=4.21.12,<8` |
| 3.12–3.14 | `==1.78.0` | `>=1.78.0` | `>=6.31.1,<8` |
| 3.15 以降 | `==1.86.0` | `>=1.86.0` | `>=7.37.0,<8` |

例えば Python 3.11 で `grpcio-tools 1.54.3` を使い続ける場合、このツールは
`protobuf>=4.21.6,<5.0dev` を要求します。次の例では上のインストールコマンドに代えて、
両方の条件を満たす版を指定します。すでに新しい版が入っている場合はダウングレードに
なるため、同じ環境を使う他のパッケージの制約も確認してください。

```sh
python -m pip install "grpc-frame==0.6.4" "grpcio==1.54.3" "protobuf==4.21.12"
python -m pip check
```

`pip check` で依存関係の競合を確認し、上記の import でサーバーモジュールを
読み込めることも確認します。

## 1. 設計思想と呼び出し経路

`grpc_frame` の基本は、**サーバー側に存在するPython制御クラスの公開メソッドをクライアントから透過的に呼び出す**ことです。サーバーの `dispatch_core.list_public_methods()` は `dir()` と `inspect.getattr_static()` を使い、`@property` を評価せず、先頭が `_` のメソッドやプロパティを `Describe` の対象から除外します。クライアントは `Describe` でメソッド名とシグネチャを取得し、`setattr` でRPCディスパッチャを動的に生成します。実行時には `adapter` が引数を変換し、`Call` RPCを介してサーバーの元の制御オブジェクトのメソッドを呼び出します。

```text
クライアント → 動的メソッド → adapter → gRPC Call
  → サーバーディスパッチ → 元の制御クラス → 戻り値 → クライアント
```

v0.6.0 からは、`DeviceProxy` が対応するサーバーに接続すると、機器が処理中に出す
ログも呼び出し元で受け取れます。以下の最小例は `SyncGrpcClient` を直接継承した
クライアントで、操作と戻り値の経路を確認します。自動購読を含む例は
[操作ログの転送](advanced.md) を参照してください。

メモリやファイルシステムは共有されません。通信には `grpc.insecure_channel` を
使用するため、信頼できるネットワーク内で運用するか、通信保護を別途設計してください。

## 2. 最小構成

```text
example/
  simple_ctrl.py
  server_grpc/
    __init__.py
    server.py
    client.py
  client.py
```

`simple_ctrl.py` は通信機能を持たない制御クラス、`server_grpc/server.py` はサーバーの起動、`server_grpc/client.py` はアプリケーション用のクライアントクラス、`client.py` は使用例です。実行可能なソース一式はリポジトリの `example/` に収録しています。接続先は各ファイル先頭の `HOST`、`PORT` を変更します。

## 3. 制御クラスとサーバー

`SimpleCtrl` は `set_value()`、`get_value()`、`status()`、`save_on_server()` を提供します。実機制御クラスも同様に、gRPCを意識せずローカルの機器制御ロジックを実装します。サーバーは `create_grpc_server(ctrl_obj=SimpleCtrl())` で生成し、`add_insecure_port()`、`start()`、`wait_for_termination()` で起動・維持します。旧チュートリアルにあった内部クラス `_ControlServicer` の直接利用や、サーバー起動後のサービス登録は不要です。

## 4. クライアントと自動ディスパッチ

`SimpleClient(SyncGrpcClient)` の `super().__init__()` はサーバーへ接続して `Describe` を実行し、公開メソッドをクライアントのインスタンスにバインドします。`client.set_value(12.5)`、`client.get_value()`、`client.status()` は通常のPythonメソッドのように記述できますが、処理本体はサーバーで実行されます。単純なRPCだけならクライアント専用サブクラスは必須ではありません。ただし、クライアント固有の処理、引数の変換、利便メソッド、上書き処理はサブクラスにまとめるのが適切です。

## 5. ファイル保存の実行場所

RPCで `save_on_server("data.txt")` を呼ぶと、**サーバー側**のファイルシステムに保存されます。クライアント側に保存したい場合は、`get_value()` などでデータを取得し、クライアント側の `Path.write_text()` 等で保存します。例題の `SimpleClient.save_on_client()` がその処理です。

ここで注意が必要です。現行の `_bind_remote_methods()` は `setattr(self, name, dispatcher)` により**インスタンス属性**を作るため、同名のサブクラスメソッドを普通に定義しただけでは上書きされます。そこで `SimpleClient.__init__()` は `super().__init__()` **の後で** `self.save_on_server = self._save_on_client_override` を設定し直しています。元のRPC呼び出しは `self._raw_save_on_server()` に残っています。これは現在の実装に基づく重要な仕様です。

## 6. 実行方法

`example/` を作業ディレクトリとして、サーバーを `python -m server_grpc.server` で起動し、別の端末から `python client.py` を実行します。`12.5` と状態辞書が表示され、`client_value.txt` と `also_client_value.txt` はクライアント、`server_value.txt` はサーバーに保存されます。同一ホストではファイルシステムが共通なので、保存先の違いを確認するときは別ホストまたは別作業ディレクトリを使用してください。終了時は `client.close()` で通信リソースを解放します。
