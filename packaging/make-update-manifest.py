#!/usr/bin/python3
"""Generate the public updates/latest.json manifest for a built package."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app_updater  # noqa: E402

FILENAME_RE = re.compile(
    r"^mrid6-gpu-mode-switch-(\d{4}\.\d{2}\.\d{2}-\d+)-x86_64\.pkg\.tar\.zst$"
)
DEFAULT_NOTES = ROOT / "updates" / "notes.txt"


def build_manifest(package_path, notes="", *, app_version=None):
    package_path = Path(package_path)
    match = FILENAME_RE.fullmatch(package_path.name)
    if not match:
        raise ValueError("软件包文件名不符合 mrid6-gpu-mode-switch-<版本>-x86_64.pkg.tar.zst")
    version = match.group(1)
    expected = app_updater.APP_VERSION if app_version is None else app_version
    if version != expected:
        raise ValueError(
            f"软件包版本 {version} 与应用内版本号 {expected} 不一致；"
            "请同步更新 PKGBUILD、app_updater.py 和 update-application.py。"
        )
    data = package_path.read_bytes()
    manifest = {
        "schema": 1,
        "package": app_updater.PACKAGE_NAME,
        "version": version,
        "file": package_path.name,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "notes": (notes or "").strip(),
    }
    app_updater.validate_manifest(manifest)
    return manifest


def write_manifest(package_path, output_path, notes_file=None):
    notes_path = Path(notes_file) if notes_file else DEFAULT_NOTES
    notes = notes_path.read_text(encoding="utf-8") if notes_path.exists() else ""
    manifest = build_manifest(package_path, notes)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (2, 3):
        print("用法：make-update-manifest.py 软件包.pkg.tar.zst 输出latest.json [说明.txt]",
              file=sys.stderr)
        return 2
    try:
        manifest = write_manifest(args[0], args[1], args[2] if len(args) == 3 else None)
    except (OSError, ValueError, app_updater.UpdateError) as exc:
        print(f"生成更新清单失败：{exc}", file=sys.stderr)
        return 1
    print(f"已生成更新清单：版本 {manifest['version']}，"
          f"大小 {manifest['size']} 字节，SHA256 {manifest['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())