# Advanced behavior and implementation boundaries

[![en](https://img.shields.io/badge/lang-en-red.svg)](https://ohara-lab-su.github.io/grpc_frame/en/tutorials/advanced.html) [![ja](https://img.shields.io/badge/lang-ja-yellow.svg)](https://ohara-lab-su.github.io/grpc_frame/ja/tutorials/advanced.html)

[![GitHub](https://img.shields.io/badge/GitHub-ohara--lab--su%2Fgrpc_frame-181717?logo=github)](https://github.com/ohara-lab-su/grpc_frame/)
[![GitHub Pages](https://img.shields.io/badge/GitHub%20Pages-Documentation-222222?logo=githubpages&logoColor=white)](https://ohara-lab-su.github.io/grpc_frame/en/)
[![Ohara Lab](https://img.shields.io/badge/Ohara%20Lab-Home-4B5563?logo=homeassistant&logoColor=white)](https://ohara-lab-su.github.io/index.en.html)

## Events and streams

The framework has two distinct streaming mechanisms. `GrpcClient.subscribe(topic=..., once=False, source="")` uses `Events/Subscribe` and receives `EventBus` payloads. A control object may implement `_set_event_bus(bus)` to receive the server's bus; `ImageStreamGrpcService` illustrates publishing JPEG frames to a topic and the image client decodes frames locally. Separately, `GrpcClient.stream_call(method_name, *args, **kwargs)` calls `Control/StreamCall` against a server configured with `stream_obj=...`. `stream_obj` is distinct from `ctrl_obj`; it is not included in ordinary `Describe` dynamic binding.

The A&D reader sample uses `prepare_event_measurement()` to combine multiple remote calls (`stream_start`, `event_set_config`, `set_trigger_mode`, `event_arm`) and `wait_event()` to consume a single event. Those methods are application-specific conveniences, not `grpc_frame` APIs.

## Subscribe to HTTP operation logs

Use the same logger as the device and attach the log server before the
FastAPI app starts. Here `run_http` represents the existing HTTP launcher.
For HTTP alone, just call `run_http()`.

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

Assign one subscription per HTTP client. Here `http` is the existing
HTTP client and `run_operation` uses it to issue a device command.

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

The middleware sets the destination from `frame-log-id` for each request.
Pausing closes the channel. Resuming reuses the header without replay.
Records without a destination, including startup messages, stay on the server.
The ID carries no authentication. Use plaintext only on trusted networks.

## Streaming only

In this example, HTTP starts a measurement and gRPC delivers progress logs
and images. The HTTP service creates and releases the device. Pass the same
`logger` to the device and the streaming server. The next section shows
how to configure it.

### Server configuration

| Data sent over gRPC | Arguments to `create_grpc_server` |
| --- | --- |
| Operation logs | `logger=logger` |
| Images | `logger=logger, stream_obj=images, forward_logs=False` |
| Operation logs and images | `logger=logger, stream_obj=images` |

When you omit `ctrl_obj`, `Describe` returns an empty device method list
and `Call` returns `UNIMPLEMENTED`. Since `StreamCall` can still invoke
public methods on `stream_obj`, expose only the intended stream producers
on `images`. Here the application defines `images.frames()` to yield
each image from the completed measurement as bytes.

```python
from grpc_frame.grpc_server import create_grpc_server

server = create_grpc_server(stream_obj=images, logger=logger)
server.add_insecure_port("127.0.0.1:50051")
server.start()
```

This example accepts local connections. When the HTTP service shuts down,
call `server.stop(grace=5).wait()` to stop streaming.

### Receiving data on the client

With `stream_only=True`, the initial `Describe` checks log support and
the client skips device method binding. This query has a two-second
deadline. Image transfers still use `timeout_sec`. To receive logs,
subscribe before sending the HTTP request.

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

The application supplies `measure_over_http` to send `client.log_id` with
the request and wait for the measurement to finish. For images alone,
skip the subscription and omit the identifier. For logs alone, skip
`stream_call()`.

### Routing logs per HTTP request

Run the HTTP handler and gRPC server in the same process. Extract `log_id`
from the HTTP request and set it for the duration of the device operation.
Restore the previous destination even if the operation raises an exception.

```python
from grpc_frame.grpc_server import log_destination

token = log_destination.set(log_id)
try:
    device.measure()
finally:
    log_destination.reset(token)
```

Here `device.measure()` represents the device's measurement method.
The application decides how to carry the identifier over HTTP. The
identifier provides no authentication.

## Log origin and storage

Pass the application logger to the device class in both local and server
applications. Create the output directory and pass the same logger to
`create_grpc_server` for console output and daily rotation.

```python
from x_logger import XLogger

logger = XLogger(
    logger_name="detector",
    log_mode="rotate",
    log_name="/data/log/detector.log",
    backup_count=30,
)
```

The server uses the device's `_logger` when present and the server logger
otherwise. It accepts a Python Logger or a wrapper exposing it via
`get_logger()`. After checking `Describe` metadata, `DeviceProxy` opens a
separate `Events/Subscribe` stream on the same channel as image transfers.
The client logger stays local. Its handlers apply their output settings
to records carrying the original timestamp, level and logger name.

Forwarding covers the proxy's own `Call` and `StreamCall` execution context,
including the frame's dedicated COM thread. Startup messages, independent
device threads and other proxies fall outside this scope. Use a trusted
network. Routing identifiers do not authenticate clients.

## Image transfers and subscription limits

With `max_workers=10`, up to nine image, event and log streams can run,
including at most five log streams. Five proxies using one image stream and
one log stream each require at least eleven workers. Allow additional room
for concurrent calls. With two or more workers, streams can use all but one.
Logs use at most half the total and leave one stream slot for other uses.
One worker still permits a single stream. Two or fewer disable log forwarding.
Excess streams return `RESOURCE_EXHAUSTED`. Long ordinary calls may still
delay other calls.

`create_grpc_server(forward_logs=False)` disables operation log forwarding
for every client. Local logging and image transfers continue.
Passing `forward_logs=False` to `DeviceProxy` skips the initial subscription
for that proxy only.
Both client types use
synchronous forwarding controls. `start_log_forwarding()` returns `True`
when active or successfully started and `False` when unsupported or full.
Retry when capacity becomes available. `stop_log_forwarding()` cancels only
the log stream. Restarting does not replay history. Device methods win name
collisions. Use `GrpcClient.stop_log_forwarding(client)` and
`GrpcClient.start_log_forwarding(client)` in that case.

For live monitoring, each subscription queues up to 256 records and sends
the first 16,384 characters of each message. Overflow drops the oldest
entries and reports the count on the next delivery. Closing or stopping can
discard pending records. Keep the full log on the server.

## Synchronous and asynchronous clients

`SyncGrpcClient` is the synchronous interface. `AsyncGrpcClient` wraps dynamically discovered *synchronous* RPC calls using `loop.run_in_executor(None, ...)`; it is **not** a native `grpc.aio` implementation. Application methods that call asynchronous remote methods must `await` them. The A&D reader's async wrapper demonstrates this pattern.

## Data transport and safety

`adapter` attempts JSON serialization first (including tagged tuples and base64 bytes), falling back to Python pickle when JSON is unavailable. Only communicate with trusted peers: unpickling arbitrary data is unsafe. Serialization is not general object identity preservation. The framework exposes public callable methods by name; `Describe` excludes properties, but this is not a method-level authorization system. Restrict network access and do not expose arbitrary device controls to untrusted clients.

## COM-bound controls

The included `grpc_com` module provides `ComExecutionRunner`, `ThreadSafeCtrlProxy`, and `create_com_grpc_server`. COM device creation and method execution must occur on the same dedicated thread, rather than arbitrary gRPC worker threads. Use that module for thread-affine COM controls instead of passing a COM object directly to a generic worker pool.

## Type hints

Dynamic runtime binding does not automatically provide static type information. The repository's `make_pyi` tooling generates client `.pyi` stubs from a client class and the underlying control class. The A&D reader's `make_pyi.py` shows both sync and async generation. Generate stubs; do not maintain them manually.

## Observed implementation limitations

Both client types pass `grpc_options` to the channel. Dynamically bound
device methods take precedence when names collide.

## Discovery is not authorization

`dispatch_core.list_public_methods()` restricts the methods advertised by `Describe`, but the server-side `Control/Call` resolves `getattr(ctrl_obj, request.method)` directly. The supplied implementation does not verify that the requested name belongs to the advertised method table. A leading underscore and property exclusion therefore do **not** enforce access control. Untrusted clients require server-side method authorization and transport security.
