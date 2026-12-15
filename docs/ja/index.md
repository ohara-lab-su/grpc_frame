# grpc_frame

[![en](https://img.shields.io/badge/lang-en-red.svg)](https://ohara-lab-su.github.io/grpc_frame/en/)
[![ja](https://img.shields.io/badge/lang-ja-yellow.svg)](https://ohara-lab-su.github.io/grpc_frame/ja/)

[![GitHub](https://img.shields.io/badge/GitHub-ohara--lab--su%2Fgrpc_frame-181717?logo=github)](https://github.com/ohara-lab-su/grpc_frame/)
[![GitHub Pages](https://img.shields.io/badge/GitHub%20Pages-Documentation-222222?logo=githubpages&logoColor=white)](https://ohara-lab-su.github.io/grpc_frame/ja/)
[![Ohara Lab](https://img.shields.io/badge/Ohara%20Lab-Home-4B5563?logo=homeassistant&logoColor=white)](https://ohara-lab-su.github.io/index.html)

`grpc_frame` は、サーバーに置いた Python 制御クラスの公開メソッドを、
クライアントから同じ名前で呼べるようにします。操作ごとの RPC 定義は不要です。

[入門](tutorials/grpc_intro.md) では機器を公開し、戻り値とファイルの保存先を確認します。
[操作ログの転送とストリームの運用](tutorials/advanced.md) では、v0.6 系で導入した
ログ転送を二つの端末で試します。機器の応答を待つ間に進捗やエラーが届く仕組みと、
既存の HTTP 制御に配信だけを組み合わせる方法を説明します。

```{toctree}
:maxdepth: 2
:caption: マニュアル

tutorials/grpc_intro
tutorials/advanced
```

```{toctree}
:maxdepth: 2
:caption: APIリファレンス

api/index
```
