"""Consistency checks for the bundled plasma-nm hotspot patch packaging."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging" / "plasma-nm"
PATCH = PACKAGING / "0001-hotspot-use-upstream-channel.patch"
PKGBUILD = PACKAGING / "PKGBUILD"
BUNDLED_LIB = PACKAGING / "libplasmanm_internal.so"
LAUNCHER = ROOT / "mrid6-plasmashell-launcher.sh"
DROPIN = PACKAGING / "plasma-plasmashell.service.d" / "mrid6-plasma-nm.conf"
PATCH_SHA = "7576cb30830dba1e12b4ee85497611eeb6d87c46e2cdaaa4323f2edc0166df0b"
LIB_SHA = "d28502e5ba3f11382021fc031cf059a6514066258f16f116bc2b16b4fa1c9932"
TARBALL_SHA = "74111ea898fa1fc5f72c895f22a261d1c8c2a4990ba6b4991be7458258570ced"


class PlasmaNmPatchTest(unittest.TestCase):
    def test_patch_targets_only_hotspot_handler_and_keeps_ap_channel_selection(self):
        patch = PATCH.read_text(encoding="utf-8")
        self.assertIn("--- a/libs/handler.cpp", patch)
        self.assertIn("+++ b/libs/handler.cpp", patch)
        touched = re.findall(r"^\+\+\+ b/(\S+)$", patch, re.M)
        self.assertEqual(touched, ["libs/handler.cpp"])
        added = "\n".join(line[1:] for line in patch.splitlines()
                          if line.startswith("+") and not line.startswith("+++"))
        for token in (
            "sharesWirelessRadio",
            "hotspotChannelForFrequency",
            "activeAccessPoint()",
            "setBand(channel.band)",
            "setChannel(channel.channel)",
            'candidate->interfaceName() == QLatin1String("ap0")',
        ):
            self.assertIn(token, added)
        self.assertIn("co_return;", added)

    def test_pkgbuild_hashes_are_pinned_and_bundled_library_matches(self):
        pkgbuild = PKGBUILD.read_text(encoding="utf-8")
        match = re.search(r"sha256sums=\('([0-9a-f]{64})'\s+'([0-9a-f]{64})'\)", pkgbuild)
        self.assertIsNotNone(match, "PKGBUILD must pin both source checksums")
        self.assertEqual(match.groups(), (TARBALL_SHA, PATCH_SHA))
        self.assertEqual(hashlib.sha256(PATCH.read_bytes()).hexdigest(), PATCH_SHA)
        self.assertEqual(hashlib.sha256(BUNDLED_LIB.read_bytes()).hexdigest(), LIB_SHA)
        self.assertEqual(LAUNCHER.read_text(encoding="utf-8").count(LIB_SHA), 1)

    def test_main_package_contains_private_lib_and_plasma_dropin(self):
        pkgbuild = (ROOT / "packaging" / "mrid6-gpu-mode-switch" / "PKGBUILD").read_text(
            encoding="utf-8"
        )
        for token in (
            "mrid6-plasmashell-launcher.sh",
            "packaging/plasma-nm/libplasmanm_internal.so",
            "plasma-plasmashell.service.d/mrid6-plasma-nm.conf",
        ):
            self.assertIn(token, pkgbuild)
        dropin = DROPIN.read_text(encoding="utf-8")
        self.assertIn("ExecStart=\n", dropin)
        self.assertIn(
            "ExecStart=/usr/lib/mrid6-gpu-mode-switch/mrid6-plasmashell-launcher",
            dropin,
        )
        self.assertTrue(LAUNCHER.stat().st_mode & 0o111)
        self.assertIn(
            "mrid6-plasmashell-launcher.sh",
            (ROOT / "packaging" / "build-packages.sh").read_text(encoding="utf-8"),
        )

    def test_build_scripts_refresh_bundle_without_standalone_dist_package(self):
        build_bundle = (ROOT / "packaging" / "build-plasma-nm.sh").read_text(encoding="utf-8")
        self.assertIn("makepkg -f --nodeps --noconfirm", build_bundle)
        self.assertIn("bsdtar -xf", build_bundle)
        self.assertIn("usr/lib/libplasmanm_internal.so", build_bundle)
        self.assertIn("PLASMA_NM_TARBALL", build_bundle)
        self.assertIn("plasma-nm-6.8.4.tar.xz", build_bundle)
        self.assertNotIn("dist/plasma-nm", build_bundle)
        build_main = (ROOT / "packaging" / "build-packages.sh").read_text(encoding="utf-8")
        self.assertIn("mrid6-gpu-mode-switch-*.pkg.tar.*", build_main)
        self.assertNotIn("plasma-nm-6.8.4-*.pkg.tar.*", build_main)


class LauncherTest(unittest.TestCase):
    """Exercise the launcher in a fake filesystem without touching real Plasma."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.libdir = self.root / "plasma-nm"
        self.libdir.mkdir()
        self.lib = self.libdir / "libplasmanm_internal.so"
        self.lib.write_bytes(b"fake patched library\n")
        self.lib_sha = hashlib.sha256(self.lib.read_bytes()).hexdigest()
        self.launcher = self.root / "mrid6-plasmashell-launcher"
        text = LAUNCHER.read_text(encoding="utf-8")
        text = text.replace(
            "d28502e5ba3f11382021fc031cf059a6514066258f16f116bc2b16b4fa1c9932",
            self.lib_sha,
        )
        text = text.replace("/usr/bin/pacman", str(self.bin / "pacman"))
        text = text.replace("/usr/bin/sha256sum", str(self.bin / "sha256sum"))
        text = text.replace("/usr/bin/awk", str(self.bin / "awk"))
        text = text.replace("/usr/bin/plasmashell", str(self.bin / "plasmashell"))
        self.launcher.write_text(text, encoding="utf-8")
        self.launcher.chmod(0o755)
        self.make_stub("pacman", '#!/bin/sh\nif [ "$2" = "plasma-workspace" ]; then echo "plasma-workspace ${FAKE_WORKSPACE_VERSION:-$FAKE_VERSION}"; else echo "plasma-nm $FAKE_VERSION"; fi\n')
        self.make_stub("plasmashell", '#!/bin/sh\necho "LIB=$LD_LIBRARY_PATH"\nprintf "ARG=%s\\n" "$@"\n')
        (self.bin / "sha256sum").symlink_to("/usr/bin/sha256sum")
        (self.bin / "awk").symlink_to("/usr/bin/awk")

    def make_stub(self, name, content):
        path = self.bin / name
        path.write_text(content, encoding="utf-8")
        path.chmod(stat.S_IRWXU)

    def run_launcher(self, version, env=None, workspace_version=None):
        run_env = dict(os.environ)
        run_env["PATH"] = f"{self.bin}:{run_env.get('PATH', '/usr/bin:/bin')}"
        run_env["FAKE_VERSION"] = version
        if workspace_version is not None:
            run_env["FAKE_WORKSPACE_VERSION"] = workspace_version
        run_env.pop("LD_LIBRARY_PATH", None)
        if env:
            run_env.update(env)
        result = subprocess.run(
            [str(self.launcher), "--no-respawn", "--test-arg"],
            capture_output=True, text=True, env=run_env, check=True,
        )
        return result.stdout

    def test_compatible_version_loads_private_library_and_preserves_existing_path(self):
        out = self.run_launcher("6.8.4-1.1", {"LD_LIBRARY_PATH": "/existing"})
        self.assertIn(f"LIB={self.libdir}:/existing", out)
        self.assertIn("ARG=--no-respawn\nARG=--test-arg", out)

    def test_compatible_pkgrel_also_loads_private_library(self):
        out = self.run_launcher("6.8.4-2.1")
        self.assertIn(f"LIB={self.libdir}", out)

    def test_newer_package_falls_back_to_system_library(self):
        out = self.run_launcher("6.8.5-1.1")
        self.assertIn("LIB=\n", out)
        self.assertNotIn(str(self.libdir), out)

    def test_mismatched_plasma_workspace_falls_back_to_system_library(self):
        out = self.run_launcher("6.8.4-1.1", workspace_version="6.8.5-1.1")
        self.assertIn("LIB=\n", out)
        self.assertNotIn(str(self.libdir), out)

    def test_missing_or_corrupt_private_library_falls_back_safely(self):
        self.lib.write_bytes(b"corrupt\n")
        out = self.run_launcher("6.8.4-1.1")
        self.assertIn("LIB=\n", out)
        self.lib.unlink()
        out = self.run_launcher("6.8.4-1.1")
        self.assertIn("LIB=\n", out)


if __name__ == "__main__":
    unittest.main()
