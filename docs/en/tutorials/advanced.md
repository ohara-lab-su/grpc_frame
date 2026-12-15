# Advanced behavior and implementation boundaries

[![en](https://img.shields.io/badge/lang-en-red.svg)](https://ohara-lab-su.github.io/grpc_frame/en/tutorials/advanced.html) [![ja](https://img.shields.io/badge/lang-ja-yellow.svg)](https://ohara-lab-su.github.io/grpc_frame/ja/tutorials/advanced.html)

## Events and streams

The framework has two distinct streaming mechanisms. `GrpcClient.subscribe(topic=..., once=False, source="")` uses `Events/Subscribe` and receives `EventBus` payloads. A control object may implement `_set_event_bus(bus)` to receive the server's bus; `ImageStreamGrpcService` illustrates publishing JPEG frames to a topic and the image client decodes frames locally. Separately, `GrpcClient.stream_call(method_name, *args, **kwargs)` calls `Control/StreamCall` against a server configured with `stream_obj=...`. `stream_obj` is distinct from `ctrl_obj`; it is not included in ordinary `Describe` dynamic binding.

The A&D reader sample uses `prepare_event_measurement()` to combine multiple remote calls (`stream_start`, `event_set_config`, `set_trigger_mode`, `event_arm`) and `wait_event()` to consume a single event. Those methods are application-specific conveniences, not `grpc_frame` APIs.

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

Set `forward_logs=False` to skip subscription. Both client types use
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
