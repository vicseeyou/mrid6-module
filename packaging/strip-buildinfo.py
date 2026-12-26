#!/usr/bin/python3
"""Remove the build machine's installed-package list (.BUILDINFO) from a package.

makepkg records every package installed on the build machine in .BUILDINFO,
which would leak the maintainer's local environment when the package is
published.  This script drops that member, updates .MTREE accordingly and
recompresses the package in place.  It is idempotent: packages without
.BUILDINFO are left untouched.
"""

from __future__ import annotations

from compression import zstd
import gzip
import io
import os
from pathlib import Path
import sys
import tarfile
import tempfile

_COPY_ATTRIBUTES = (
    "mode", "uid", "gid", "mtime", "type", "linkname",
    "uname", "gname", "devmajor", "devminor",
)


def _clean_mtree(content):
    text = gzip.decompress(content)
    lines = []
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip(b"\r\n")
        if stripped == b"./.BUILDINFO" or stripped.startswith(b"./.BUILDINFO "):
            continue
        lines.append(line)
    return gzip.compress(b"".join(lines), compresslevel=9, mtime=0)


def strip_buildinfo(data):
    """Return package bytes without .BUILDINFO, or the original bytes if absent."""
    try:
        raw = zstd.decompress(data)
    except zstd.ZstdError as exc:
        raise ValueError("软件包不是有效的 zstd 压缩文件。") from exc
    source = tarfile.open(fileobj=io.BytesIO(raw), mode="r:")
    with source:
        members = source.getmembers()
        if not any(member.name == ".BUILDINFO" for member in members):
            return data
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w", format=tarfile.PAX_FORMAT) as target:
            for member in members:
                if member.name == ".BUILDINFO":
                    continue
                info = tarfile.TarInfo(member.name)
                for attribute in _COPY_ATTRIBUTES:
                    setattr(info, attribute, getattr(member, attribute))
                info.pax_headers = dict(member.pax_headers)
                if member.isfile():
                    extracted = source.extractfile(member)
                    if extracted is None:
                        raise ValueError("无法读取包内文件：" + member.name)
                    content = extracted.read()
                    if member.name == ".MTREE":
                        content = _clean_mtree(content)
                    info.size = len(content)
                    target.addfile(info, io.BytesIO(content))
                else:
                    info.size = 0
                    target.addfile(info)
    return zstd.compress(output.getvalue(), level=19)


def strip_package(path):
    """Strip the package at path in place and return True if it changed."""
    path = Path(path)
    original = path.read_bytes()
    cleaned = strip_buildinfo(original)
    if cleaned == original:
        return False
    handle, temporary = tempfile.mkstemp(prefix=".strip-", dir=str(path.parent))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(cleaned)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise
    return True


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("用法：strip-buildinfo.py 软件包.pkg.tar.zst", file=sys.stderr)
        return 2
    path = Path(args[0])
    try:
        changed = strip_package(path)
    except (OSError, ValueError, tarfile.TarError, EOFError, zstd.ZstdError) as exc:
        print(f"清理软件包失败：{exc}", file=sys.stderr)
        return 1
    print(("已移除 .BUILDINFO 并更新 .MTREE：" if changed else "软件包不含 .BUILDINFO：")
          + str(path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())