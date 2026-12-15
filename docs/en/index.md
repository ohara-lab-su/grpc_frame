# grpc_frame

[![en](https://img.shields.io/badge/lang-en-red.svg)](https://ohara-lab-su.github.io/grpc_frame/en/)
[![ja](https://img.shields.io/badge/lang-ja-yellow.svg)](https://ohara-lab-su.github.io/grpc_frame/ja/)

[![GitHub](https://img.shields.io/badge/GitHub-ohara--lab--su%2Fgrpc_frame-181717?logo=github)](https://github.com/ohara-lab-su/grpc_frame/)
[![GitHub Pages](https://img.shields.io/badge/GitHub%20Pages-Documentation-222222?logo=githubpages&logoColor=white)](https://ohara-lab-su.github.io/grpc_frame/en/)
[![Ohara Lab](https://img.shields.io/badge/Ohara%20Lab-Home-4B5563?logo=homeassistant&logoColor=white)](https://ohara-lab-su.github.io/index.en.html)

`grpc_frame` exposes a Python control object's public methods by name using
`Describe` and `Call`. No per-operation protobuf definition is required.

The [introduction](tutorials/grpc_intro.md) covers device calls, results and
file locations. [Operation log forwarding and stream management](tutorials/advanced.md)
demonstrates the v0.6 series in two terminals. Follow progress and errors
while a call is running or add delivery alone to an existing HTTP service.

```{toctree}
:maxdepth: 2
:caption: Guides

tutorials/grpc_intro
tutorials/advanced
```

```{toctree}
:maxdepth: 2
:caption: API Reference

api/index
```
