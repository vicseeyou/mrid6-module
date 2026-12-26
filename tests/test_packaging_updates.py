"""Tests for package build helpers: .BUILDINFO stripping and update manifest."""

from __future__ import annotations

from compression import zstd
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app_updater


def _load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


strip = _load("mrid6_strip_buildinfo", "packaging/strip-buildinfo.py")
manifest_tool = _load("mrid6_make_update_manifest", "packaging/make-update-manifest.py")


def make_raw_package():
    entries = {}
    entries[".BUILDINFO"] = (
        b"format = 2\nbuilddir = /build/private\n"
        b"installed = firefox-1.0-1-x86_64\n"
    )
    entries[".PKGINFO"] = (
        b"pkgname = mrid6-gpu-mode-switch\narch = x86_64\npkgver = 2026.12.20-5\n"
    )
    mtree = (
        b"#mtree\n/set type=file uid=0 gid=0 mode=644\n"
        b"./.BUILDINFO time=1798273378.0 size=80 sha256digest=" + b"0" * 64 + b"\n"
        b"./.PKGINFO time=1798273378.0 size=60 sha256digest=" + b"1" * 64 + b"\n"
        b"./usr time=1798273378.0 mode=755 type=dir\n"
    )
    entries[".MTREE"] = gzip.compress(mtree, compresslevel=9, mtime=0)
    entries["usr/"] = None
    entries["usr/bin/"] = None
    entries["usr/bin/example"] = b"payload"
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name, data in entries.items():
            info = tarfile.TarInfo(name if not name.endswith("/") else name[:-1])
            info.uid = 0
            info.gid = 0
            info.uname = "root"
            info.gname = "root"
            info.mtime = 1798273378
            if data is None:
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                info.size = 0
                archive.addfile(info)
            else:
                info.mode = 0o755 if name in (".MTREE",) else 0o644
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return raw.getvalue()


class StripBuildinfoTest(unittest.TestCase):
    def test_removes_buildinfo_and_mtree_entry_but_keeps_payload(self):
        original = make_raw_package()
        cleaned = strip.strip_buildinfo(zstd.compress(original, level=3))
        with tarfile.open(fileobj=io.BytesIO(zstd.decompress(cleaned)), mode="r:") as archive:
            members = {member.name.rstrip("/"): member for member in archive.getmembers()}
            self.assertNotIn(".BUILDINFO", members)
            self.assertIn(".PKGINFO", members)
            self.assertIn(".MTREE", members)
            self.assertIn("usr/bin/example", members)
            self.assertEqual(members["usr/bin/example"].mode, 0o644)
            self.assertEqual(members["usr/bin/example"].uid, 0)
            self.assertEqual(archive.extractfile(members["usr/bin/example"]).read(), b"payload")
            mtree = gzip.decompress(archive.extractfile(members[".MTREE"]).read())
        self.assertNotIn(b"./.BUILDINFO", mtree)
        self.assertIn(b"./.PKGINFO", mtree)
        self.assertTrue(mtree.startswith(b"#mtree\n"))

    def test_strip_is_idempotent_and_writes_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mrid6-gpu-mode-switch-2026.12.20-5-x86_64.pkg.tar.zst"
            path.write_bytes(zstd.compress(make_raw_package(), level=3))
            self.assertTrue(strip.strip_package(path))
            first = path.read_bytes()
            self.assertFalse(strip.strip_package(path))
            self.assertEqual(path.read_bytes(), first)
            with tarfile.open(path, "r:zst") as archive:
                self.assertNotIn(".BUILDINFO", archive.getnames())

    def test_rejects_non_zstd_input(self):
        with self.assertRaises(ValueError):
            strip.strip_buildinfo(b"not a package")


class UpdateManifestTest(unittest.TestCase):
    def test_generates_valid_manifest_with_size_and_sha256(self):
        content = b"pretend package body"
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / "mrid6-gpu-mode-switch-2026.12.20-5-x86_64.pkg.tar.zst"
            package.write_bytes(content)
            notes = Path(tmp) / "notes.txt"
            notes.write_text("  修复了更新检查。\n新增功能。  \n", encoding="utf-8")
            output = Path(tmp) / "updates" / "latest.json"
            manifest = manifest_tool.write_manifest(package, output, notes)
            on_disk = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["schema"], 1)
        self.assertEqual(on_disk["package"], "mrid6-gpu-mode-switch")
        self.assertEqual(on_disk["version"], "2026.12.20-5")
        self.assertEqual(on_disk["file"], package.name)
        self.assertEqual(on_disk["size"], len(content))
        self.assertEqual(on_disk["sha256"], hashlib.sha256(content).hexdigest())
        self.assertEqual(on_disk["notes"], "修复了更新检查。\n新增功能。")
        self.assertNotIn("notes_sig", on_disk)
        self.assertEqual(app_updater.validate_manifest(on_disk),
                         {key: on_disk[key] for key in
                          ("version", "file", "size", "sha256", "notes")})

    def test_rejects_mismatched_version_and_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            wrong_name = Path(tmp) / "other.pkg.tar.zst"
            wrong_name.write_bytes(b"x")
            with self.assertRaises(ValueError):
                manifest_tool.build_manifest(wrong_name, "")
            old_version = Path(tmp) / "mrid6-gpu-mode-switch-2026.12.20-4-x86_64.pkg.tar.zst"
            old_version.write_bytes(b"x")
            with self.assertRaises(ValueError):
                manifest_tool.build_manifest(old_version, "")


if __name__ == "__main__":
    unittest.main()