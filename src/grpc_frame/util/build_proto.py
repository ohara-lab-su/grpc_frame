#!/usr/bin/env python
# modified by K.NAKADA (kengo.nakada@gmail.com,kengo.nakada@mat.shimane-u.ac.jp)
"""
{ctrl,events}.proto を gRPC (Python) 用コードにビルドするスクリプト
Kengo NAKADA
kengo.nakada@mat.shimane-u.ac.jp
kengo.nakada@gmail.com
"""

import os
import sys
from importlib import resources
from pathlib import Path
from typing import Optional

#############
# grpc_tools.protoc は内部で pkg_resources.resource_filename() を使う。
# setuptools 80.9.0 では pkg_resources は存在するが、非推奨警告が出る。
# setuptools 82.0.1 では pkg_resources が存在しないため(2026.04.30の最新)
# from grpc_tools import protoc の時点で ModuleNotFoundError になる。
# grpc_tools.protoc が必要としているのは resource_filename() なので、
# pkg_resources が無い場合だけ、同名モジュールにその関数だけを用意する。
import types
try:
    import pkg_resources
except ModuleNotFoundError:
    pkg_resources = types.ModuleType("pkg_resources")

    def resource_filename(package: str, resource: str) -> str:
        return str(resources.files(package).joinpath(resource))

    pkg_resources.resource_filename = resource_filename
    sys.modules["pkg_resources"] = pkg_resources
#############

def build_proto(
    *,
    proto_name: str,
    proto_dir: Optional[str] = None,
    out_dir: Optional[str] = None,
    frame_package: str = "grpc_frame",
) -> None:
    """
    フレーム内 proto を gRPC Python 用にビルドする

    proto_name:
        "ctrl", "events", "joypad" など（拡張子なし）
    proto_dir:
        proto のあるディレクトリ（Noneなら grpc_frame パッケージ直下）
    out_dir:
        出力先（Noneなら grpc_frame パッケージ直下）
    frame_package:
        生成物が属する Python パッケージ名（通常 "grpc_frame"）
    """
    util_dir = os.path.dirname(os.path.abspath(__file__))
    frame_dir = os.path.dirname(util_dir)

    if proto_dir is None:
        proto_dir = frame_dir
    if out_dir is None:
        out_dir = frame_dir

    proto_file = Path(proto_dir, f"{proto_name}.proto")
    output_dir = Path(out_dir)
    print(f"[proto] BUILD {proto_file.absolute()} -> {output_dir.absolute()}", flush=True)
    print(f"[proto] Python: {sys.executable}", flush=True)

    try:
        if not proto_file.is_file():
            raise FileNotFoundError(proto_file)

        from grpc_tools import protoc

        cmd = [
            "grpc_tools.protoc",
            f"-I{proto_dir}",
            f"--python_out={out_dir}",
            f"--grpc_python_out={out_dir}",
            str(proto_file),
        ]
        print(f"[proto] RUN {cmd}", flush=True)
        result = protoc.main(cmd)
        if result != 0:
            raise RuntimeError(f"protoc exited with status {result}")

        pb2_py = output_dir / f"{proto_name}_pb2.py"
        if not pb2_py.is_file():
            raise FileNotFoundError(pb2_py)

        # --- *_pb2_grpc.py の import をフル修飾に直す ---
        grpc_py = output_dir / f"{proto_name}_pb2_grpc.py"
        print(f"[proto] Updating imports in {grpc_py.absolute()}", flush=True)
        generated_code = grpc_py.read_text(encoding="utf-8")
        old = f"import {proto_name}_pb2 as {proto_name}__pb2"
        new = f"from {frame_package} import {proto_name}_pb2 as {proto_name}__pb2"
        if old not in generated_code:
            raise RuntimeError(f"unexpected import line in {grpc_py}")
        grpc_py.write_text(generated_code.replace(old, new), encoding="utf-8")
    except Exception as error:
        print(
            f"[proto] FAILED {proto_file.name}: {type(error).__name__}: {error}",
            file=sys.stderr,
            flush=True,
        )
        raise

    for line in generated_code.splitlines():
        if line.startswith("GRPC_GENERATED_VERSION = "):
            minimum = line.partition("=")[2].strip().strip("'\"")
            print(f"[proto] Generated stub requires grpcio >= {minimum}", flush=True)
            break
    print(f"[proto] OK {proto_file.name}", flush=True)
    print(f"[proto] Generated {pb2_py.absolute()}", flush=True)
    print(f"[proto] Generated {grpc_py.absolute()}", flush=True)


if __name__ == "__main__":
    build_proto(
        proto_name="ctrl",
    )

    build_proto(
        proto_name="events",
    )


# def main():
#     here = os.path.dirname(os.path.abspath(__file__))
#     # proto_file = os.path.join(here, "joypad.proto")
#     proto_file = os.path.join(here, "ctrl.proto")
#
#     # 出力先は同ディレクトリ
#     out_dir = here
#
#     cmd = [
#         "grpc_tools.protoc",
#         f"-I{here}",
#         f"--python_out={out_dir}",
#         f"--grpc_python_out={out_dir}",
#         proto_file,
#     ]
#
#     print("Running protoc:")
#     print(" ".join(cmd))
#
#     # protoc を python 経由で呼ぶ
#     result = protoc.main(cmd)
#
#     if result != 0:
#         print(f"protoc failed with code {result}")
#         sys.exit(result)
#     else:
#         # 生成後に joypad_pb2_grpc.py の import を絶対インポートに書き換える
#         grpc_path = os.path.join(out_dir, "joypad_pb2_grpc.py")
#
#         try:
#             with open(grpc_path, "r", encoding="utf-8") as f:
#                 text = f.read()
#         except FileNotFoundError:
#             print(f"Error: {grpc_path} が見つかりません")
#             sys.exit(1)
#
#         # protoc が生成する標準の行を絶対インポートに置き換え
#         old = "import joypad_pb2 as joypad__pb2"
#         new = "from cobotta2.server_grpc import joypad_pb2 as joypad__pb2"
#
#         if old in text:
#             text = text.replace(old, new)
#             with open(grpc_path, "w", encoding="utf-8") as f:
#                 f.write(text)
#         else:
#             # 想定と違う生成結果になっている場合のデバッグ用メッセージ
#             print(f"Warning: '{old}' が {grpc_path} 内に見つかりませんでした")
#
#         print("protoc build complete:")
#         print("  joypad_pb2.py")
#         print("  joypad_pb2_grpc.py")
#
#
# if __name__ == "__main__":
#     main()
#
