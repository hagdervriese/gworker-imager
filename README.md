# gWorker

**gWorker** is a minimalist, universal x86\_64 **Arch Linux** workstation installer and **5-step Qt 6 media creator (`gWorker Imager`)** tailored for **Gemini, Antigravity, Android Studio, local LLMs (LM Studio / Ollama), OpenCode, Docker + Portainer CE, optional Blender + MCP**, `~/xchange` LAN sharing, and **headless Remmina RDP** workflows.

> **Disclaimer:** gWorker is an independent community project that boots the unmodified official Arch Linux ISO and installs packages from official Arch repositories. It is not affiliated with or endorsed by Arch Linux.

See [CONCEPT.md](CONCEPT.md) for the deeper design specification.

---

## Highlights

- **Zero-Docker Official Arch Boot ISO:** Downloads and SHA-256 verifies the latest official `archlinux-x86_64.iso` straight from official Arch mirrors and injects a lightweight bootstrapper (`boot/gworker-bootstrap.sh`) via ArchISO's native `script=` hook — no Docker or `mkarchiso` required.
- **Pure Official Arch Base + Direct-from-Vendor `~/Apps`:** Installs a lean KDE Plasma 6 Wayland workstation strictly from official Arch `core`/`extra` repos (`linux-lts` kernel, zero AUR), paired with [`appima`](https://github.com/hagdervriese/appima) to manage portable upstream apps in `~/Apps` (Antigravity, Android Studio, LM Studio, [`gworker-janitor`](https://github.com/hagdervriese/gworker-janitor), plus custom URLs/AppImages).
- **Editable 3-Partition UEFI USB (with Persistent Smart Cache):**
  - **Partition 1 (`GWORK_BOOT`, 2.0 GiB FAT32 ESP):** Official Arch live ISO + `gworker-bootstrap.sh`.
  - **Partition 2 (`GWORKER`, 256 MiB FAT32):** Editable `gworker.conf`, `install.sh`, `packages.txt`, `apps.txt`, optional `wallpaper.*`, `offline-apps/`, and install `logs/`.
  - **Partition 3 (`GWORK_CACHE`, remainder ext4):** Persistent `installrepo/` cache (`pkg/` for Arch packages + `apps/` for Chrome, `appima`, Antigravity, Android Studio, LM Studio). Always checks upstream versions first, reuses up-to-date cached files at USB speed, prunes stale versions, and is **preserved automatically** on upgrades unless `--clear-cache` is explicitly passed.
- **Guided 5-Step `gWorker Imager` (Qt 6 + Standalone AppImage):**
  1. **Boot Stick OS** — Auto-verifies local Arch ISO against official `sha256sums.txt` on startup (greys out download when already current) + optional **Load Config from Stick…**.
  2. **Presets New OS** — Identity, SHA-512 password hashing, SSH key import, disk/persistence, Wi-Fi, headless KRDP, and `~/xchange` LAN share.
  3. **Additional Apps** — KDE Breeze theme/layout, GPU profile, optional Arch stack (Docker, Portainer CE auto-init, Android/KVM, Ollama, **Blender + community MCP for Blender**), `apps.txt`, extra official Arch packages, and a built-in **Add App Wizard** (ranks verified sources: *1. Direct Distributor → 2. Official Arch `core`/`extra` (no AUR) → 3. AppImage*, with optional `agy` AI research and zero Snap/Flatpak).
  4. **VM Testing** — Self-contained local QEMU/KVM UEFI preview (`out/gworker-usb.img` with `GWORK_CACHE`).
  5. **Setup Media** — Removable USB picker (internal OS disks hidden), full 3-partition write vs. 2-second payload-only update, and automatic **VM-to-USB `GWORK_CACHE` pre-filling** so testing once in a VM speeds up your real-hardware install.
- **Single-Prompt Unattended Bare-Metal Install:** Automatically loads your configured `KEYMAP` & `LOCALE` into the live console before prompting → review summary → **one wipe confirmation** → 100% hands-off install.
- **Universal Hardware & Disk Safety:** Auto-detects CPU microcode (`amd-ucode` / `intel-ucode`) and GPU drivers (`AMD`, `NVIDIA`, `Intel`), sets up `/boot` (1 GiB FAT32) + `/` (Btrfs + Snapper + `grub-btrfs` bootable rollbacks) + `/home` (`ext4` or `btrfs`), and supports `PRESERVE_HOME="true"` for OS-only reinstalls.
- **Headless Plasma 6 Wayland + Remmina RDP + `~/xchange`:** SDDM auto-login + console auto-lock + desktop no-sleep policy (laptops keep normal sleep) + KRDP (PAM auth) + OpenSSH + private-LAN SMB3/Avahi/WSDD `~/xchange` share.

---

## Quick Start

### Option 1: Launch `gWorker Imager` (Recommended)

Run directly from a cloned repo (uses system `PySide6` if installed, or bootstraps an isolated `uv`/venv automatically):

```bash
git clone https://github.com/hagdervriese/gworker-imager.git
cd gworker-imager
./run-imager.sh
```

Or download a standalone **`gworker-imager-<version>-x86_64.AppImage`** from [GitHub Releases](../../releases) (bundles `PySide6` and all gWorker scripts/payloads; no repo clone required).

To build the standalone AppImage locally:

```bash
./imager/build-appimage.sh
# Output: out/gworker-imager-<version>-x86_64.AppImage (+ SHA256SUMS)
```

### Option 2: CLI Workflow (Without GUI)

1. **Create your local config** (ignored by git so your passwords and Wi-Fi stay private):
   ```bash
   cp payload/gworker.conf.example payload/gworker.conf
   $EDITOR payload/gworker.conf
   ```
   *(Tip: hash your login password with `openssl passwd -6` instead of storing plaintext on USB.)*

2. **Build a local 10 GiB sparse VM test image and test in QEMU/KVM (optional):**
   ```bash
   sudo ./make-usb.sh --image out/gworker-usb.img --overwrite-config
   ./test-vm.sh --reset-disk   # Run full unattended install in QEMU UEFI VM
   ./test-vm.sh --boot-disk    # Boot the installed virtual disk
   ```
   While the VM is running:
   - **SSH:** `ssh -p 2222 <username>@127.0.0.1`
   - **Remmina RDP:** `127.0.0.1:3390`
   - **Portainer CE:** `http://127.0.0.1:9001` / `https://127.0.0.1:9444`

3. **Write a bootable 3-partition USB stick** (optionally pre-filling `GWORK_CACHE` from your VM test image):
   ```bash
   lsblk -o NAME,SIZE,TRAN,MODEL
   sudo ./make-usb.sh --device /dev/sdX --overwrite-config --seed-cache-from out/gworker-usb.img
   ```

4. **Quick-update scripts/config on an existing stick later (2 seconds, keeps Boot & Cache):**
   ```bash
   sudo ./make-usb.sh --update-payload /dev/sdX --overwrite-config
   ```

---

## Connecting & Maintaining After Installation

- **Remmina (RDP):** Connect to `<gworker-ip>:3389` using your Linux `USERNAME` and `PASSWORD` (KRDP PAM auth).
  - *Note:* If your GPU/Remmina shows a black screen on a locked Wayland session, set `HEADLESS_AUTOLOCK="false"` in `gworker.conf` (or remove `/etc/xdg/autostart/gworker-autolock.desktop` via SSH).
- **SSH:** `ssh <username>@<gworker-ip>`
- **LAN File Exchange (`~/xchange`):** Connect via SMB (`smb://<gworker-ip>/xchange`) from Linux/Windows/macOS on your private LAN.
- **Portainer CE:** Open the **Portainer** desktop app or `http://localhost:9000` (set `PORTAINER_PASSWORD` ≥ 12 chars in `gworker.conf` for hands-off Boot #1 initialization).
- **Optional Blender + MCP:** Enable `INSTALL_BLENDER="true"` (and `INSTALL_BLENDER_MCP="true"`) to install Blender + `libdecor`, install & enable the community `mcp-for-blender` addon, disable `Continuous Grab` for smooth KRDP viewport orbiting, and register `"blender"` in `~/.gemini/config/mcp_config.json`.
- **Unified System Updater (`gworker-update`):** Run `sudo gworker-update` anytime (or via `gworker-update.timer`, default `weekly`) to update Arch (Snapper-protected), Google Chrome, Portainer CE, and `appima` apps.
- **Troubleshooting Logs:**
  - Live installer: `GWORKER/logs/` on the USB stick
  - System first-boot (Portainer & Snapper): `/var/log/gworker-firstboot-root.log`
  - User first-boot (KDE, KRDP, `appima`, `agy`, Blender MCP): `~/.local/state/gworker/firstboot-user.log`

---

## Repository Structure

```text
gworker/
├── run-imager.sh                      # Launches gWorker Imager (system PySide6 or auto uv venv)
├── make-usb.sh                        # 3-partition UEFI USB & VM image builder (official Arch ISO)
├── test-vm.sh                         # Local QEMU/KVM UEFI preview harness
├── CONCEPT.md                         # Architecture & design specification
├── LICENSE                            # GNU GPL-3.0-or-later
├── boot/
│   └── gworker-bootstrap.sh           # Live ArchISO hook: loads KEYMAP, mounts GWORKER, runs install.sh
├── imager/
│   ├── build-appimage.sh              # Standalone Linux x86_64 AppImage packager
│   ├── gworker-imager.svg             # Application icon
│   ├── pyproject.toml
│   ├── gworker_imager/
│   │   ├── core/                      # Pure-Python stdlib core (config, iso, usb, runner, paths, apps)
│   │   └── gui/                       # 5-step Qt 6 (PySide6) wizard + Wayland desktop icon integration
│   └── tests/                         # Unit tests (unittest)
└── payload/                           # Writable Partition 2 (GWORKER) installer payload
    ├── gworker.conf.example           # Sanitized public config template (copy to gworker.conf)
    ├── packages.txt                   # Official Arch core/extra base packages
    ├── apps.txt                       # Upstream portable apps managed by appima
    ├── wallpaper.png                  # Optional 1920x1080 desktop & lock screen wallpaper
    ├── install.sh                     # Phase 1 unattended live installer
    ├── chroot-setup.sh                # Phase 2 arch-chroot system configurator
    ├── lib/                           # Modular installer libs (common, network, hardware, disk, cache)
    ├── scripts/                       # First-boot provisioners, updater, xchange setup, autolock
    └── offline-apps/                  # Optional local AppImages / tarballs
```

---

## Running Tests

```bash
# Validate all shell scripts
find . -name '*.sh' -exec bash -n {} +

# Run gWorker Imager pure-Python unit tests
PYTHONPATH=imager python3 -m unittest discover -s imager/tests -v
```

---

## License

Licensed under the **GNU General Public License v3.0 or later** — see [LICENSE](LICENSE).
