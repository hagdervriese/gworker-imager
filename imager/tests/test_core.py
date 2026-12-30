"""Unit tests for gworker_imager pure-Python core modules."""

from __future__ import annotations

import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gworker_imager.core.app_discovery import (
    _parse_agy_json_output,
    _pick_release_assets,
    discover_app_sources,
)
from gworker_imager.core.apps_manifest import load_apps_manifest, save_apps_manifest
from gworker_imager.core.config import (
    GWorkerConfig,
    discover_keymaps,
    discover_timezones,
    load_config,
    parse_keymap_value,
    save_config,
    validate_config,
)
from gworker_imager.core.iso import check_official_iso_status
from gworker_imager.core.packages_manifest import (
    EXTRA_SECTION_HEADER,
    load_base_packages,
    load_extra_packages,
    save_extra_packages,
)
from gworker_imager.core.paths import discover_paths
from gworker_imager.core.runner import build_make_usb_cmd, build_vm_cmd, inspect_vm_image_cache
from gworker_imager.core.usb import parse_lsblk_usb_devices, write_presets_to_mounted_stick


class TestCore(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = discover_paths()

    def test_discover_repo_root(self) -> None:
        self.assertTrue(self.paths.make_usb_script.is_file())
        self.assertTrue(self.paths.gworker_conf_example.is_file())
        self.assertTrue(self.paths.gworker_conf.is_file())

    def test_discover_seeds_conf_from_example(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "make-usb.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            (root / "payload").mkdir()
            (root / "payload" / "gworker.conf.example").write_text(
                self.paths.gworker_conf_example.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            p = discover_paths(override_root=root)
            self.assertTrue(p.gworker_conf.is_file())
            cfg = load_config(p.gworker_conf)
            self.assertEqual(cfg.USERNAME, "gworker")
            self.assertEqual(cfg.WIFI_PASSWORD, "")
            self.assertEqual(cfg.PORTAINER_PASSWORD, "")

    def test_appimage_workspace_preserves_conf_and_apps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td) / "home"
            fake_appdir = Path(td) / "appdir"
            gw = fake_appdir / "usr" / "share" / "gworker"
            (gw / "payload").mkdir(parents=True)
            (gw / "boot").mkdir(parents=True)
            (gw / "make-usb.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            (gw / "boot" / "gworker-bootstrap.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            (gw / "payload" / "gworker.conf.example").write_text(
                self.paths.gworker_conf_example.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (gw / "payload" / "apps.txt").write_text("@antigravity | Antigravity\n", encoding="utf-8")
            (gw / "payload" / "packages.txt").write_text("base\nfirefox\n", encoding="utf-8")

            with mock.patch.dict("os.environ", {"APPDIR": str(fake_appdir), "HOME": str(fake_home)}):
                p1 = discover_paths()
                # Simulate user editing gworker.conf, apps.txt, and extra packages.txt
                cfg = load_config(p1.gworker_conf)
                cfg.HOSTNAME = "persisted-box"
                cfg.TIMEZONE = "Europe/Berlin"
                save_config(cfg, p1.gworker_conf, template=p1.gworker_conf_example)
                p1.apps_txt.write_text("# custom\n@antigravity | Antigravity\n", encoding="utf-8")
                save_extra_packages(p1.packages_txt, ["thunderbird", "keepassxc"])

                # Simulate an AppImage upgrade adding a new base package 'vlc'
                (gw / "payload" / "packages.txt").write_text("base\nfirefox\nvlc\n", encoding="utf-8")

                # Re-launch AppImage -> must preserve conf, apps.txt, and merge extra packages
                p2 = discover_paths()
                reloaded = load_config(p2.gworker_conf)
                self.assertEqual(reloaded.HOSTNAME, "persisted-box")
                self.assertEqual(reloaded.TIMEZONE, "Europe/Berlin")
                self.assertIn("# custom", p2.apps_txt.read_text(encoding="utf-8"))
                self.assertIn("vlc", load_base_packages(p2.packages_txt))
                self.assertEqual(load_extra_packages(p2.packages_txt), ["thunderbird", "keepassxc"])

    def test_config_roundtrip_preserves_comments(self) -> None:
        orig_cfg = load_config(self.paths.gworker_conf_example)
        self.assertEqual(orig_cfg.HOSTNAME, "gworker")
        self.assertEqual(orig_cfg.ENABLE_XCHANGE_SHARE, "true")

        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "gworker.conf"
            dest.write_text(self.paths.gworker_conf_example.read_text(encoding="utf-8"), encoding="utf-8")
            orig_cfg.HOSTNAME = "my-rig"
            orig_cfg.RDP_PORT = "4000"
            orig_cfg.PORTAINER_PASSWORD = "super-secure-12plus"
            orig_cfg.INSTALL_BLENDER = "true"
            orig_cfg.INSTALL_BLENDER_MCP = "true"
            save_config(orig_cfg, dest)

            raw = dest.read_text(encoding="utf-8")
            self.assertIn("# gWorker Unattended Installation Configuration", raw)
            reloaded = load_config(dest)
            self.assertEqual(reloaded.HOSTNAME, "my-rig")
            self.assertEqual(reloaded.RDP_PORT, "4000")
            self.assertEqual(reloaded.PORTAINER_PASSWORD, "super-secure-12plus")
            self.assertEqual(reloaded.INSTALL_BLENDER, "true")
            self.assertEqual(reloaded.INSTALL_BLENDER_MCP, "true")

    def test_config_validation(self) -> None:
        bad = GWorkerConfig(
            HOSTNAME="bad host!",
            USERNAME="BadUser",
            PASSWORD="",
            ROOT_SIZE_GB="10",
            RDP_PORT="99999",
            PORTAINER_PASSWORD="short",
        )
        errs = validate_config(bad)
        self.assertEqual(len(errs), 6)

        good = GWorkerConfig(PORTAINER_PASSWORD="twelve-chars-ok")
        self.assertEqual(validate_config(good), [])

    def test_timezone_and_keymap_discovery(self) -> None:
        tzs = discover_timezones()
        self.assertEqual(tzs[0], "UTC")
        self.assertIn("Europe/Berlin", tzs)
        self.assertIn("America/New_York", tzs)

        kms = discover_keymaps()
        km_ids = [k for k, _lbl in kms]
        self.assertIn("us", km_ids)
        self.assertIn("de-latin1", km_ids)
        self.assertEqual(parse_keymap_value("de-latin1 — German (Standard)"), "de-latin1")
        self.assertEqual(parse_keymap_value("fr-latin9"), "fr-latin9")

    def test_usb_parser_excludes_internal_os_disks(self) -> None:
        sample = {
            "blockdevices": [
                {
                    "name": "nvme0n1",
                    "path": "/dev/nvme0n1",
                    "size": 500_000_000_000,
                    "tran": "nvme",
                    "rm": False,
                    "type": "disk",
                    "model": "Samsung 990",
                    "children": [{"name": "nvme0n1p2", "mountpoint": "/"}],
                },
                {
                    "name": "sda",
                    "path": "/dev/sda",
                    "size": 61_500_000_000,
                    "tran": "usb",
                    "rm": True,
                    "type": "disk",
                    "vendor": "SanDisk",
                    "model": "Ultra",
                    "children": [
                        {"name": "sda1", "label": "GWORK_BOOT", "size": 2_147_483_648},
                        {"name": "sda2", "label": "GWORKER", "size": 268_435_456, "mountpoint": "/run/media/hag/GWORKER"},
                        {"name": "sda3", "label": "GWORK_CACHE", "size": 59_000_000_000},
                    ],
                },
            ]
        }
        devices = parse_lsblk_usb_devices(json.dumps(sample))
        self.assertEqual(len(devices), 1)
        dev = devices[0]
        self.assertEqual(dev.path, "/dev/sda")
        self.assertTrue(dev.is_gworker_stick)
        self.assertTrue(dev.has_gwork_cache)
        self.assertEqual(dev.payload_mountpoint, "/run/media/hag/GWORKER")

    def test_apps_manifest_roundtrip(self) -> None:
        enabled, custom = load_apps_manifest(self.paths.apps_txt)
        self.assertTrue(enabled["@antigravity"])
        self.assertTrue(enabled["@android-studio"])
        self.assertTrue(enabled["@lm-studio"])
        self.assertTrue(enabled["https://github.com/hagdervriese/gworker-janitor"])
        self.assertTrue(enabled["https://github.com/hagdervriese/looky"])

        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "apps.txt"
            enabled["@lm-studio"] = False
            save_apps_manifest(dest, enabled, ["https://github.com/obsidianmd/obsidian-releases | Obsidian | *.AppImage"])
            re_enabled, re_custom = load_apps_manifest(dest)
            self.assertFalse(re_enabled["@lm-studio"])
            self.assertEqual(len(re_custom), 1)

    def test_runner_command_builders(self) -> None:
        cmd_dev = build_make_usb_cmd(
            self.paths,
            "device",
            "/dev/sda",
            iso_path=Path("/tmp/archlinux-x86_64.iso"),
            clear_cache=False,
            overwrite_config=True,
            seed_cache_from=Path("/tmp/gworker-usb.img"),
            use_pkexec=True,
        )
        self.assertEqual(cmd_dev[0], "pkexec")
        self.assertIn("--device", cmd_dev)
        self.assertIn("--yes", cmd_dev)
        self.assertIn("--seed-cache-from", cmd_dev)
        self.assertNotIn("--clear-cache", cmd_dev)

        cmd_img = build_make_usb_cmd(
            self.paths,
            "image",
            "/tmp/gworker-usb.img",
            overwrite_config=True,
            use_pkexec=True,
        )
        self.assertIn("--overwrite-config", cmd_img)

        cmd_cfg = build_make_usb_cmd(
            self.paths,
            "update-config",
            "/dev/sda",
            use_pkexec=True,
        )
        self.assertEqual(cmd_cfg[0], "pkexec")
        self.assertIn("--update-config", cmd_cfg)
        self.assertIn("/dev/sda", cmd_cfg)

        cmd_vm = build_vm_cmd(self.paths, "boot-disk")
        self.assertEqual(cmd_vm[-1], "--boot-disk")

    def test_write_presets_to_mounted_stick(self) -> None:
        from gworker_imager.core.usb import UsbDevice

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "payload"
            mnt = Path(td) / "mnt"
            src.mkdir()
            mnt.mkdir()
            (src / "gworker.conf").write_text('WIFI_SSID="MyNet"\n', encoding="utf-8")
            (src / "apps.txt").write_text("@antigravity | Antigravity\n", encoding="utf-8")
            (src / "packages.txt").write_text("base\n", encoding="utf-8")
            (mnt / "install.sh").write_text("# existing installer\n", encoding="utf-8")

            dev = UsbDevice(
                path="/dev/sda",
                model="Ultra",
                vendor="SanDisk",
                size_bytes=64_000_000_000,
                has_gwork_boot=True,
                has_gworker_payload=True,
                has_gwork_cache=True,
                cache_size_bytes=59_000_000_000,
                payload_mountpoint=str(mnt),
            )
            result = write_presets_to_mounted_stick(dev, src)
            self.assertEqual(result, mnt)
            self.assertIn('WIFI_SSID="MyNet"', (mnt / "gworker.conf").read_text(encoding="utf-8"))
            self.assertEqual((mnt / "install.sh").read_text(encoding="utf-8"), "# existing installer\n")

    def test_inspect_vm_image_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "missing.img"
            info = inspect_vm_image_cache(missing)
            self.assertFalse(info.image_exists)
            self.assertFalse(info.has_cached_data)

            # Build a synthetic GPT image with a GWORK_CACHE ext4 superblock
            img = Path(td) / "test.img"
            buf = bytearray(2 * 1024 * 1024)  # 2 MiB sparse test image
            # GPT header at LBA 1 (offset 512)
            buf[512:520] = b"EFI PART"
            struct.pack_into("<Q", buf, 512 + 72, 2)    # part_entry_lba = 2
            struct.pack_into("<I", buf, 512 + 80, 4)    # num_entries = 4
            struct.pack_into("<I", buf, 512 + 84, 128)  # entry_size = 128

            # Partition entry 3 at LBA 2 (offset 1024): GWORK_CACHE starting at LBA 2048
            ent_off = 1024
            struct.pack_into("<Q", buf, ent_off + 32, 2048)
            name_bytes = "GWORK_CACHE".encode("utf-16le")
            buf[ent_off + 56 : ent_off + 56 + len(name_bytes)] = name_bytes

            # Ext4 superblock at LBA 2048 * 512 + 1024
            sb_off = 2048 * 512 + 1024
            struct.pack_into("<I", buf, sb_off + 0, 1000)     # inodes_count
            struct.pack_into("<I", buf, sb_off + 4, 200000)   # total_blocks (4K blocks -> ~781 MiB)
            struct.pack_into("<I", buf, sb_off + 12, 150000)  # free_blocks -> 50000 used (~195 MiB)
            struct.pack_into("<I", buf, sb_off + 16, 850)     # free_inodes -> 150 used (136 cached items)
            struct.pack_into("<I", buf, sb_off + 24, 2)       # log_block_size = 2 -> 4096 bytes
            struct.pack_into("<H", buf, sb_off + 56, 0xEF53)  # ext4 magic
            img.write_bytes(buf)

            populated = inspect_vm_image_cache(img)
            self.assertTrue(populated.image_exists)
            self.assertTrue(populated.has_cache_partition)
            self.assertTrue(populated.has_cached_data)
            self.assertEqual(populated.cached_items, 136)
            self.assertGreater(populated.used_mib, 150)

            # Reset to empty GWORK_CACHE (only 14 base inodes used)
            struct.pack_into("<I", buf, sb_off + 16, 986)
            img.write_bytes(buf)
            empty = inspect_vm_image_cache(img)
            self.assertTrue(empty.has_cache_partition)
            self.assertFalse(empty.has_cached_data)
            self.assertEqual(empty.cached_items, 0)

    def test_packages_manifest_extra_section(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pkg_file = Path(td) / "packages.txt"
            pkg_file.write_text("# Base\nbase\nfirefox\n", encoding="utf-8")
            self.assertEqual(load_extra_packages(pkg_file), [])
            save_extra_packages(pkg_file, ["thunderbird", "firefox", "keepassxc", "thunderbird", "bad pkg!"])
            # Base package 'firefox' and invalid name are skipped, duplicates removed
            self.assertEqual(load_extra_packages(pkg_file), ["thunderbird", "keepassxc"])
            raw = pkg_file.read_text(encoding="utf-8")
            self.assertIn(EXTRA_SECTION_HEADER, raw)
            self.assertIn("base\nfirefox", raw)

            # Clearing extras removes the Imager section cleanly
            save_extra_packages(pkg_file, [])
            self.assertEqual(load_extra_packages(pkg_file), [])
            self.assertNotIn(EXTRA_SECTION_HEADER, pkg_file.read_text(encoding="utf-8"))

    def test_app_discovery_helpers_and_ranking(self) -> None:
        # 1. Asset picker strictly filters out .deb/.rpm/arm64/win and picks Linux x86_64
        assets = [
            {"name": "MyApp-1.0-arm64.AppImage"},
            {"name": "MyApp-1.0-x86_64.deb"},
            {"name": "MyApp-1.0-linux-x86_64.tar.gz"},
            {"name": "MyApp-1.0-x86_64.AppImage"},
            {"name": "MyApp-1.0-win64.exe"},
        ]
        direct_pick, appimage_pick = _pick_release_assets(assets)
        self.assertIsNotNone(direct_pick)
        self.assertEqual(direct_pick[0], "MyApp-1.0-linux-x86_64.tar.gz")
        self.assertIsNotNone(appimage_pick)
        self.assertEqual(appimage_pick[0], "MyApp-1.0-x86_64.AppImage")

        # 2. agy JSON unwrapping handles both direct JSON and envelope JSON
        direct_json = json.dumps({"candidates": [{"source_kind": "arch", "name": "GIMP", "arch_package": "gimp", "reason": "ok"}]})
        self.assertIsNotNone(_parse_agy_json_output(direct_json))
        envelope = json.dumps({"result": direct_json})
        self.assertEqual(_parse_agy_json_output(envelope)["candidates"][0]["arch_package"], "gimp")

        # 3. Priority ranking: Direct (1) before Official Arch (2) before AppImage (3)
        with mock.patch("gworker_imager.core.app_discovery.inspect_github_repo_release", return_value=[]), \
             mock.patch("gworker_imager.core.app_discovery.search_github_releases", return_value=([], "")), \
             mock.patch("gworker_imager.core.app_discovery.search_arch_official") as m_arch:
            from gworker_imager.core.app_discovery import AppCandidate
            m_arch.return_value = [
                AppCandidate(
                    source_kind="arch",
                    title="thunderbird (Arch extra)",
                    target_manifest="packages.txt",
                    install_entry="thunderbird",
                    version="162.0-1",
                    verified=True,
                    exact_match=True,
                )
            ]
            res = discover_app_sources("thunderbird", use_agy=False)
            self.assertGreaterEqual(len(res.candidates), 2)
            self.assertEqual(res.candidates[0].source_kind, "direct")
            self.assertEqual(res.candidates[0].target_manifest, "apps.txt")
            self.assertEqual(res.candidates[1].source_kind, "arch")
            self.assertEqual(res.candidates[1].target_manifest, "packages.txt")

    def test_check_official_iso_status(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            iso = Path(td) / "archlinux-x86_64.iso"

            # 1. Missing file does not query the network
            with mock.patch("gworker_imager.core.iso.fetch_official_iso_sha256") as m_fetch:
                st = check_official_iso_status(iso)
                m_fetch.assert_not_called()
                self.assertFalse(st.exists)
                self.assertFalse(st.is_latest_verified)

            payload = b"fake-arch-iso-content"
            iso.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()

            # 2. Matching SHA-256 -> verified latest
            with mock.patch("gworker_imager.core.iso.fetch_official_iso_sha256", return_value=digest):
                st = check_official_iso_status(iso)
                self.assertTrue(st.exists)
                self.assertTrue(st.is_latest_verified)
                self.assertEqual(st.actual_sha256, digest)
                self.assertEqual(st.error, "")

            # 3. Mismatched SHA-256 -> outdated
            with mock.patch("gworker_imager.core.iso.fetch_official_iso_sha256", return_value="0" * 64):
                st = check_official_iso_status(iso)
                self.assertTrue(st.exists)
                self.assertFalse(st.is_latest_verified)
                self.assertEqual(st.error, "")

            # 4. Network error -> graceful fallback with error message
            with mock.patch(
                "gworker_imager.core.iso.fetch_official_iso_sha256",
                side_effect=OSError("network unreachable"),
            ):
                st = check_official_iso_status(iso)
                self.assertTrue(st.exists)
                self.assertFalse(st.is_latest_verified)
                self.assertIn("network unreachable", st.error)


if __name__ == "__main__":
    unittest.main()
