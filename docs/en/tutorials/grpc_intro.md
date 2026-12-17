# Tutorial: from local control to remote proxy

[![en](https://img.shields.io/badge/lang-en-red.svg)](https://ohara-lab-su.github.io/grpc_frame/en/tutorials/grpc_intro.html) [![ja](https://img.shields.io/badge/lang-ja-yellow.svg)](https://ohara-lab-su.github.io/grpc_frame/ja/tutorials/grpc_intro.html)

## Install and verify

Install in each Python environment that runs the server or client. Starting with v0.5.21, `pip` uses the PyPI source distribution (sdist) to generate Python modules from `ctrl.proto` and `events.proto` on the target computer.

```sh
python -m pip install --upgrade --no-binary=grpc-frame --no-cache-dir --verbose grpc-frame
python -c "from grpc_frame.grpc_server import create_grpc_server"
```

These options select the source distribution for `grpc-frame` and bypass the build cache. Look for `[proto] BUILD` to see the file being processed and the output directory, and `[proto] OK` or `[proto] FAILED` for the result. Add `--force-reinstall` to rebuild a version that is already installed. The second command checks that the server module can be imported.

### Using an existing gRPC environment

The following requirements apply to v0.6.4. The build uses `grpcio-tools`
to generate Python modules from the source distribution. An isolated build
leaves any copy of `grpcio-tools` in your runtime environment unchanged.

| Python | Build `grpcio-tools` | Runtime `grpcio` | Runtime `protobuf` |
| --- | --- | --- | --- |
| 3.7–3.11 | `==1.54.3` | `>=1.54.3` | `>=4.21.12,<8` |
| 3.12–3.14 | `==1.78.0` | `>=1.78.0` | `>=6.31.1,<8` |
| 3.15+ | `==1.86.0` | `>=1.86.0` | `>=7.37.0,<8` |

For example, on Python 3.11, an existing installation of `grpcio-tools 1.54.3`
requires `protobuf>=4.21.6,<5.0dev`. To keep that tool, use the following
command in place of the installation command above. It selects versions that
satisfy both packages. Check the requirements of other packages first, since
these pins will downgrade newer installations.

```sh
python -m pip install "grpc-frame==0.6.4" "grpcio==1.54.3" "protobuf==4.21.12"
python -m pip check
```

Use `pip check` to identify dependency conflicts. Run the import command above
to verify that Python can load the server module.

## 1. Design and execution path

`grpc_frame` exposes the public callable methods of a **server-side Python control object**, not its entire object state. The server's `dispatch_core.list_public_methods()` uses `dir()` and `inspect.getattr_static()` to avoid evaluating properties; methods beginning with `_` and `@property` values are not included in `Describe`. The client obtains names and signatures with `Describe` and installs callable dispatchers dynamically with `setattr`. Calls serialize positional/keyword arguments using `adapter`, invoke `/ctrl.Control/Call`, and deserialize the returned value. The server resolves the method on the original control object and executes it there.

```text
client code → dynamically bound method → adapter → gRPC Call
  → server dispatcher → original control object → result → client
```

Since v0.6.0, `DeviceProxy` also receives progress and errors from supporting
servers. The minimal example below uses a direct `SyncGrpcClient` subclass
to show calls and results. See [operation log forwarding](advanced.md)
for an example with automatic subscription.

Memory and file systems remain separate. The transport uses
`grpc.insecure_channel`. Deploy on trusted networks or add transport
protection.

## 2. Minimal project layout

```text
example/
  simple_ctrl.py             # hardware/control logic; no grpc_frame import
  server_grpc/
    __init__.py
    server.py                # create_grpc_server(ctrl_obj=...)
    client.py                # application-facing SyncGrpcClient subclass
  client.py                  # calling application
```

The complete runnable files are supplied in the repository's `example/` directory. Install the package and run the server first, then the client. Both programs use `HOST = "127.0.0.1"` and `PORT = 50051` in their source; change those values for remote hosts.

## 3. Local control class

`simple_ctrl.py` defines `SimpleCtrl.set_value()`, `get_value()`, `status()` and `save_on_server()`. The class has no knowledge of gRPC. A real instrument driver follows the same pattern: its public callable methods are discoverable, while internal state remains on the server.

## 4. Server

`server_grpc/server.py` constructs the control object and passes it to `create_grpc_server(ctrl_obj=SimpleCtrl())`. The returned gRPC server is bound with `add_insecure_port()`, started, and kept running using `wait_for_termination()`. Unlike the older draft tutorial, do not manually instantiate the private `_ControlServicer` or register it after `server.start()`.

## 5. Client and automatic dispatch

`server_grpc/client.py` defines `SimpleClient(SyncGrpcClient)`. Its constructor calls `super().__init__()`, which connects, requests `Describe`, and binds each discovered remote method. The application can then call `client.set_value(12.5)`, `client.get_value()`, or `client.status()` as if invoking methods on the local control class. The method bodies actually execute on the server.

A dedicated client subclass is optional for plain RPC, but is the appropriate place for client-only operations, argument adaptation, convenience APIs, and explicit overrides.

## 6. Where does a file get written?

A remotely dispatched `save_on_server("data.txt")` executes `SimpleCtrl.save_on_server` on the **server filesystem**. To save on the client instead, call a remote getter and write the result locally, as in `SimpleClient.save_on_client()`.

The example also demonstrates overriding a *remote method name*. `_bind_remote_methods()` creates an **instance attribute** using `setattr(self, name, dispatcher)`. A normal subclass method of the same name would therefore be shadowed. `SimpleClient.__init__()` deliberately reassigns `self.save_on_server = self._save_on_client_override` **after** `super().__init__()`. The original RPC dispatcher is still accessible as `self._raw_save_on_server(...)`. This detail is essential when implementing client-side behavior with the current framework implementation.

## 7. Run and verify

From the `example/` directory, run `python -m server_grpc.server`, then in another terminal `python client.py`. The output should include the value `12.5`, a status dictionary, and three paths. The client saves `client_value.txt` and `also_client_value.txt`; the original remote method saves `server_value.txt` on the server. Always call `client.close()` when finished.
