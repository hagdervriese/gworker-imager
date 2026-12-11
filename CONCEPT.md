# gWorker — Custom Arch Linux Workstation Specification

> [!NOTE]
> **gWorker** is a minimalist, universal x86\_64 Arch Linux workstation distribution tailored for **Gemini, Android Studio, Antigravity, and local/remote LLM workflows**. It is designed for headless remote operation (Remmina RDP + SSH), zero-bloat KDE Plasma 6 usability, and clean separation between a pure Arch base OS and vendor-direct portable applications in `~/Apps`.

---

## 1. Core Design Philosophy

| Pillar | Principle |
| :--- | :--- |
| **Always Fresh Base** | The bootable USB contains *only* a minimal Arch bootstrapper. All OS packages are downloaded fresh from official Arch `core` and `extra` repositories at install time (`linux-lts` kernel). |
| **Pure OS + Direct Vendor Apps** | Keep the OS strictly on official Arch repositories (avoiding AUR fragility wherever possible). User-facing tools like **Android Studio**, **Antigravity**, and other sideloaded apps live transparently in `~/Apps`, fetched directly from upstream distributors and managed by **`appima`**. |
| **Universal Hardware** | No single-machine lock-in. CPU microcode and GPU stacks (AMD, NVIDIA, Intel) are auto-detected at install time. |
| **Pragmatic Data Safety** | Separate `/` (Btrfs + Snapper rollback snapshots) and `/home` (user data & `~/Apps`) with an optional reinstall mode that preserves `/home`. |
| **Headless-First Remote Access** | Press the power button with no monitor powered on and connect directly via **Remmina (RDP)** or **SSH**. |
| **Zero-Friction Automation** | One editable config file on a writable USB partition, one wipe confirmation on boot, and 100% unattended execution thereafter. |

---

## 2. Bootable USB Architecture

Instead of rebuilding a read-only ISO whenever a setting changes, the gWorker USB uses a **two-partition layout** (created via a build script or flashable `.img`):

```text
gWorker USB Drive
├── Partition 1: GWORK_BOOT (Read-only minimal Arch live bootstrapper)
│   └── Minimal kernel, networking, pacstrap, arch-chroot + auto-launch systemd unit
│
└── Partition 2: GWORKER (Writable FAT32/exFAT — editable from Linux, Windows, or macOS)
    ├── gworker.conf          # All user & install settings
    ├── install.sh            # Main unattended installer (editable without rebuilding boot image)
    ├── packages.txt          # Official Arch repo packages pulled fresh via pacstrap
    ├── apps.txt              # Upstream AppImages & portable tarballs to install via appima
    ├── wallpaper.*           # Optional custom wallpaper (e.g. wallpaper.jpg / wallpaper.png)
    ├── offline-apps/         # Optional local fallback for offline AppImages/archives
    └── logs/                 # Persistent install logs written during installation
```

- **Partition 1** is built once and rarely needs updating (only when future hardware requires a newer boot kernel).
- **Partition 2** lets you tweak credentials, packages, themes, or installer logic simply by plugging the USB into any computer and editing plain text files.

---

## 3. Unattended Installation Flow

```mermaid
flowchart LR
    A["Boot gWorker USB"] --> B["Mount GWORKER Partition & Load gworker.conf"]
    B --> C["Network & Mirror Pre-Flight (Ethernet / Wi-Fi)"]
    C --> D["Show Summary & Single Wipe Confirmation"]
    D --> E["Partition & Format Disk (Preserve /home optional)"]
    E --> F["pacstrap Fresh Arch Core + Extra + Auto GPU/CPU"]
    F --> G["Configure System, KDE Plasma 6 & KRDP"]
    G --> H["Install appima & Upstream ~/Apps"]
    H --> I["Reboot Ready for Remmina / SSH"]
```

1. **Auto-Launch:** Booting from USB starts `install.sh` automatically on TTY1 and tees all output to `GWORKER/logs/`.
2. **Pre-Flight Checks (before touching disks):**
   - Loads `gworker.conf`.
   - Connects via Ethernet automatically (or optional `WIFI_SSID` / `WIFI_PASSWORD` via `iwctl`).
   - Verifies internet connectivity and Arch mirror reachability (`reflector`).
   - Detects the target disk (`TARGET_DISK="auto"` picks the sole non-USB internal drive; stops safely if ambiguous).
   - Auto-detects CPU (`amd-ucode` / `intel-ucode`) and GPU (`lspci`).
3. **Single User Confirmation:**
   - Displays target disk model/size, partition mode (`PRESERVE_HOME`), username, locale, keymap, timezone, and detected GPU profile.
   - Prompts once:
     > `WARNING: All data on /dev/nvme0n1 (Model, Size) will be WIPED. Continue? [y/N]`
4. **100% Unattended Execution:**
   - Runs start-to-finish without further prompts and finishes with a clear completion banner (`Done — remove USB and reboot`).

---

## 4. Configuration File (`gworker.conf`)

Editable directly on the `GWORKER` USB partition from any OS:

```ini
# Identity & Localization
HOSTNAME="gworker"
USERNAME="hag"
PASSWORD="changeme"                # Plaintext or SHA-512 hash
TIMEZONE="Europe/Berlin"
LOCALE="en_US.UTF-8"
KEYMAP="de-latin1"

# Disk & Partitioning
TARGET_DISK="auto"                 # "auto" or explicit path like "/dev/nvme0n1"
ROOT_SIZE_GB="100"                 # Size of / (Btrfs + Snapper)
HOME_FS="ext4"                     # "ext4" (default) or "btrfs"
PRESERVE_HOME="false"              # Set "true" to reinstall OS (/, /boot) without wiping /home
ENABLE_LUKS="false"                # Kept "false" for headless boot; optional for laptops

# Hardware & Network
GPU_VENDOR="auto"                  # "auto", "amd", "nvidia", or "intel"
INSTALL_LOCAL_LLM="true"           # Install GPU-matched local LLM runtime (Ollama / ROCm / CUDA)
INSTALL_DOCKER="true"              # Install Docker + Compose + Buildx
INSTALL_PORTAINER="true"           # Deploy Portainer CE web UI container on first boot
WIFI_SSID=""                       # Optional; leave empty for Ethernet
WIFI_PASSWORD=""

# Desktop & Localization
KDE_THEME="breeze-dark"            # "breeze-dark" or "breeze-light" (official stock Plasma 6)

# Remote Access (Headless RDP + SSH)
RDP_USER=""                        # Defaults to USERNAME if blank
RDP_PASSWORD=""                    # Defaults to PASSWORD if blank
HEADLESS_RESOLUTION="1920x1080@60" # Virtual/forced display mode when monitor is off
SSH_AUTHORIZED_KEY=""              # Optional SSH public key for passwordless login
```

---

## 5. Disk Layout & System Resilience

Designed around pragmatic separation between OS and user data, without full-disk encryption friction on a headless workstation:

| Partition | Mount | Size | Filesystem | Role |
| :--- | :--- | :--- | :--- | :--- |
| **1** | `/boot` | `1 GB` | FAT32 | UEFI bootloader (**GRUB** + `grub-btrfs`) & `linux-lts` |
| **2** | `/` | `100 GB` *(configurable)* | **Btrfs** (+ Snapper) | Arch base OS, KDE Plasma 6, dev runtimes + automatic pre-update bootable snapshots |
| **3** | `/home` | Remainder | **ext4** *(or Btrfs)* | User files, `~/Apps`, Android SDKs, LLM models, projects, KDE user configs |

- **No LUKS by default:** Prevents the headless workstation from stalling at a pre-boot keyboard passphrase prompt before networking and RDP start.
- **Snapper + `grub-btrfs` rollbacks on `/`:** `snapper`, `snap-pac`, and `grub-btrfs` (all from official Arch `extra` repos) automatically create pre/post `pacman` snapshots and expose them directly in the GRUB boot menu for instant recovery.
- **Reinstall-safe `/home`:** Setting `PRESERVE_HOME="true"` wipes only `/boot` and `/`, re-mounting your existing `/home` intact.

---

## 6. Universal Hardware & GPU Detection

During installation, `install.sh` detects the host hardware automatically (unless overridden via `GPU_VENDOR`):

- **CPU:** Installs `amd-ucode` or `intel-ucode` automatically + `linux-firmware` and `linux-lts`.
- **GPU Profiles:**
  - **AMD:** `mesa`, `vulkan-radeon`, `libva-mesa-driver`, plus optional ROCm / `ollama-rocm` for local LLM acceleration.
  - **NVIDIA:** `nvidia-open-dkms` (or proprietary fallback for older cards), `nvidia-utils`, Wayland DRM modesetting enabled, plus optional CUDA / `ollama-cuda`.
  - **Intel:** `mesa`, `vulkan-intel`, `intel-media-driver`.
- **Virtualization:** Enables KVM/QEMU (`qemu-full` / `libvirt` / `kvm` group membership) so the Android Emulator runs at native hardware speed regardless of host machine.

---

## 7. Desktop Environment: Lean KDE Plasma 6 (Wayland)

Minimal, modern, and free of `kde-applications` bloat:

- **Core Desktop & WM:** `plasma-desktop`, `kwin`, `sddm`, `sddm-kcm`, `xdg-desktop-portal-kde`, `kscreen`, `kwallet-pam`
- **System Controls:** `plasma-nm` (NetworkManager), `plasma-pa` + `pipewire` / `wireplumber`, `bluedevil`, `powerdevil`
- **Essential Utilities:** `dolphin`, `konsole`, `kate`, `spectacle`, `ark`, `gwenview`
- **Remote Desktop:** `krdp`

### Clean Stock Breeze (Futureproof)
- Uses official stock **KDE Breeze** (`KDE_THEME="breeze-dark"` or `"breeze-light"` in `gworker.conf`), applied cleanly on first login via `plasma-apply-lookandfeel` — avoiding config drift across rolling Plasma upgrades.
- If a `wallpaper.jpg` / `wallpaper.png` file is placed on the `GWORKER` USB partition, it is copied and applied automatically on first login.
- Any manual tweaks you make in System Settings live in `/home/$USERNAME/.config` and automatically survive future OS reinstalls when `PRESERVE_HOME="true"`.

---

## 8. Headless Boot & Remote Access (Remmina RDP + SSH)

Built specifically for starting the workstation with the monitor powered off and logging in straight from **Remmina**:

1. **SDDM Auto-Login + Immediate Lock:**
   - SDDM automatically starts your **Plasma 6 (Wayland)** session on boot so `krdp` initializes without local interaction.
   - A login hook immediately executes `loginctl lock-session` so the physical console remains locked.
2. **Pre-Configured `krdp` Server:**
   - `krdp` is enabled automatically for your user and provisioned with `RDP_USER` / `RDP_PASSWORD` from `gworker.conf` (port `3389` allowed in firewall).
3. **Monitor-Off Display Readiness:**
   - Configures a virtual/forced DRM display output at `HEADLESS_RESOLUTION` so KWin always initializes a full Wayland desktop canvas even when no monitor is powered on.
4. **OpenSSH Backup Channel:**
   - `sshd` enabled on boot with optional key-based auth (`SSH_AUTHORIZED_KEY`) for headless administration, tunneling, or recovery.

---

## 9. `~/Apps`, `appima`, and Upstream Workstation Stack

### Portable App Layer (`appima`)
- **Prerequisites installed from Arch repos:** `fuse2`, `squashfs-tools`, `libnotify`.
- **Self-integrating install of [`appima`](https://github.com/hagdervriese/appima):**
  1. Queries GitHub Releases (`hagdervriese/appima/releases/latest`) for the newest `appima-*-x86_64.AppImage` and `SHA256SUMS`.
  2. Verifies the SHA-256 checksum automatically.
  3. Runs `integrate-self` for the target user, placing `appima` inside `~/Apps`, registering its KDE launcher entry, and enabling background self-update checks.

### Direct-from-Distributor Apps in `~/Apps` (`apps.txt`)
Instead of relying on repackaged AUR builds, portable user apps are fetched directly from upstream sources and managed by `appima` inside `~/Apps`:

> [!TIP]
> Neither **Android Studio** nor **Antigravity** currently distributes an official `.AppImage`—both ship official Linux **portable `.tar.gz` archives** directly from the vendor. Because `appima` natively supports **both `.AppImage` files and portable tarballs** (including Electron apps and JetBrains/Android Studio `product-info.json`), it manages them straight from the distributor with identical KDE launcher integration and rollback support.

- **Android Studio** → Official upstream archive via `appima` in `~/Apps` *(paired with Arch repo system deps: OpenJDK, `android-tools` (`adb`/`fastboot`), `android-udev`, KVM/QEMU)*.
- **Antigravity** → Official upstream package via `appima` in `~/Apps`.
- **Extensible:** Any additional `.AppImage` or portable archive URL (or GitHub repo) added to `GWORKER/apps.txt` is installed and integrated by `appima` automatically.

### Developer, Container & AI Runtime Base (Official Arch Repos)
- **Languages & Tooling:** `git`, `base-devel`, Python (`python`, `uv`), Node.js (`nodejs`, `npm`) for Gemini CLI & web/agent tooling
- **Containers (Docker + Portainer CE):**
  - Installs `docker`, `docker-compose`, and `docker-buildx` from official Arch `extra`, enables `docker.service`, and adds `$USERNAME` to the `docker` group.
  - When `INSTALL_PORTAINER="true"`, a one-shot first-boot service pulls and starts `portainer/portainer-ce:lts` (`--restart=always`, persistent `portainer_data` volume, web UI on port `9443` HTTPS / `9000` HTTP) once the network and Docker daemon are online.
- **Local LLMs (optional toggle):** GPU-matched Ollama (`ollama-rocm` / `ollama-cuda` / `ollama`) and/or `llama.cpp`
