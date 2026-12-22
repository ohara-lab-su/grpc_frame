# K.NAKADA (kengo.nakada@gmail.com,kengo.nakada@mat.shimane-u.ac.jp)
"""インストール済みの Python 配布版を取得する。"""

from typing import Optional

try:
    from importlib.metadata import PackageNotFoundError as _PackageNotFoundError
    from importlib.metadata import version as _distribution_version
except ImportError:
    from importlib_metadata import PackageNotFoundError as _PackageNotFoundError
    from importlib_metadata import version as _distribution_version


def version() -> Optional[str]:
    """配布版を返す。配布メタデータが見つからなければ None を返す。"""
    try:
        return _distribution_version("grpc-frame")
    except _PackageNotFoundError:
        return None


__version__ = version()
