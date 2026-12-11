"""Comment-preserving parser, serializer, and validator for payload/gworker.conf."""

from __future__ import annotations

import re
import subprocess
import zoneinfo
from dataclasses import dataclass, fields
from pathlib import Path


@dataclass
class GWorkerConfig:
    # Identity & Localization
    HOSTNAME: str = "gworker"
    USERNAME: str = "gworker"
    PASSWORD: str = "changeme"
    ROOT_PASSWORD: str = ""
    TIMEZONE: str = "UTC"
    LOCALE: str = "en_US.UTF-8"
    EXTRA_LOCALES: str = ""
    KEYMAP: str = "us"

    # Disk & Partitioning
    TARGET_DISK: str = "auto"
    ROOT_SIZE_GB: str = "100"
    HOME_FS: str = "ext4"
    PRESERVE_HOME: str = "false"
    ENABLE_LUKS: str = "false"

    # Hardware, Mirrors & Stack
    GPU_VENDOR: str = "auto"
    MIRROR_COUNTRIES: str = "Germany,Netherlands,France"
    USE_USB_CACHE: str = "true"
    INSTALL_LOCAL_LLM: str = "false"
    INSTALL_ANTIGRAVITY_CLI: str = "true"
    INSTALL_DOCKER: str = "true"
    INSTALL_PORTAINER: str = "true"
    PORTAINER_USER: str = ""
    PORTAINER_PASSWORD: str = ""
    INSTALL_ANDROID_DEPS: str = "true"
    INSTALL_BLENDER: str = "false"
    INSTALL_BLENDER_MCP: str = "true"

    # Network
    WIFI_SSID: str = ""
    WIFI_PASSWORD: str = ""

    # Desktop & Web Apps
    KDE_THEME: str = "breeze-dark"
    KDE_LAYOUT: str = "gworker"
    INSTALL_GOOGLE_CHROME: str = "true"
    INSTALL_GEMINI_APP: str = "true"
    INSTALL_PORTAINER_APP: str = "true"

    # Remote Access & Power
    ENABLE_HEADLESS_RDP: str = "true"
    HEADLESS_AUTOLOCK: str = "true"
    DISABLE_AUTO_SUSPEND: str = "auto"
    FORCE_HEADLESS_DISPLAY: str = "false"
    HEADLESS_RESOLUTION: str = "1920x1080@60"
    RDP_PORT: str = "3389"
    SSH_AUTHORIZED_KEY: str = ""
    SSH_PASSWORD_AUTH: str = "yes"

    # LAN Share
    ENABLE_XCHANGE_SHARE: str = "true"
    XCHANGE_SHARE_MODE: str = "auth"

    # Portable Apps & Maintenance
    INSTALL_APPIMA: str = "true"
    APPIMA_REPO: str = "https://github.com/hagdervriese/appima"
    APPIMA_CHECK_INTERVAL: str = "daily"
    AUTO_UPDATE_SCHEDULE: str = "weekly"
    JANITOR_WATCHER_INTERVAL: str = "weekly"
    AUTO_REBOOT_SECONDS: str = "0"


_ASSIGN_RE = re.compile(r'^([A-Z][A-Z0-9_]*)=("([^"\\]*(?:\\.[^"\\]*)*)"|\'([^\']*)\'|([^#\s]*))')


def _unescape_double(value: str) -> str:
    return value.replace('\\"', '"').replace("\\\\", "\\")


def _escape_double(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def load_config(path: Path) -> GWorkerConfig:
    """Load gworker.conf into a GWorkerConfig instance."""
    cfg = GWorkerConfig()
    if not path.is_file():
        return cfg

    valid_keys = {f.name for f in fields(GWorkerConfig)}
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = _ASSIGN_RE.match(line)
        if not m:
            continue
        key = m.group(1)
        if key not in valid_keys:
            continue
        if m.group(3) is not None:
            val = _unescape_double(m.group(3))
        elif m.group(4) is not None:
            val = m.group(4)
        else:
            val = m.group(5) or ""
        setattr(cfg, key, val)
    return cfg


def save_config(cfg: GWorkerConfig, dest: Path, template: Path | None = None) -> None:
    """Write GWorkerConfig to dest while preserving comments and ordering."""
    source_path = dest if dest.is_file() else template
    existing_lines = (
        source_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if source_path and source_path.is_file()
        else []
    )

    values = {f.name: str(getattr(cfg, f.name)) for f in fields(GWorkerConfig)}
    written: set[str] = set()
    out_lines: list[str] = []

    key_line_re = re.compile(r'^([A-Z][A-Z0-9_]*)=([^#]*?)(\s*#.*)?$')
    for raw_line in existing_lines:
        stripped = raw_line.strip()
        if stripped and not stripped.startswith("#"):
            m = key_line_re.match(raw_line)
            if m and m.group(1) in values:
                key = m.group(1)
                comment = m.group(3) or ""
                out_lines.append(f'{key}="{_escape_double(values[key])}"{comment}')
                written.add(key)
                continue
        out_lines.append(raw_line)

    missing = [k for k in values if k not in written]
    if missing:
        if out_lines and out_lines[-1].strip():
            out_lines.append("")
        out_lines.append("# --- Added by gWorker Imager ---")
        for key in missing:
            out_lines.append(f'{key}="{_escape_double(values[key])}"')

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(out_lines) + "\n", encoding="utf-8")


def validate_config(cfg: GWorkerConfig) -> list[str]:
    """Return a list of human-readable validation errors (empty if valid)."""
    errors: list[str] = []
    if not re.match(r"^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$", cfg.HOSTNAME):
        errors.append(f"Invalid HOSTNAME: '{cfg.HOSTNAME}'")
    if not re.match(r"^[a-z_][a-z0-9_-]{0,31}$", cfg.USERNAME):
        errors.append(f"Invalid USERNAME: '{cfg.USERNAME}' (use lowercase letters/digits/-/_)")
    if not cfg.PASSWORD:
        errors.append("User PASSWORD must not be empty.")
    try:
        root_gb = int(cfg.ROOT_SIZE_GB)
        if root_gb < 20:
            errors.append("ROOT_SIZE_GB must be at least 20 GiB.")
    except ValueError:
        errors.append(f"ROOT_SIZE_GB must be an integer (got '{cfg.ROOT_SIZE_GB}').")
    try:
        port = int(cfg.RDP_PORT)
        if not (1 <= port <= 65535):
            errors.append("RDP_PORT must be between 1 and 65535.")
    except ValueError:
        errors.append(f"RDP_PORT must be a number (got '{cfg.RDP_PORT}').")
    if cfg.INSTALL_PORTAINER == "true" and cfg.PORTAINER_PASSWORD:
        if len(cfg.PORTAINER_PASSWORD) < 12:
            errors.append(
                f"PORTAINER_PASSWORD must be at least 12 characters (currently {len(cfg.PORTAINER_PASSWORD)})."
            )
    if cfg.HOME_FS not in ("ext4", "btrfs"):
        errors.append("HOME_FS must be 'ext4' or 'btrfs'.")
    return errors


def hash_password_sha512(plaintext: str) -> str:
    """Hash a plaintext password to SHA-512 ($6$...) via openssl without exposing it in argv."""
    if not plaintext:
        return ""
    if plaintext.startswith("$6$"):
        return plaintext
    proc = subprocess.run(
        ["openssl", "passwd", "-6", "-stdin"],
        input=plaintext + "\n",
        text=True,
        capture_output=True,
        check=True,
    )
    return proc.stdout.strip()


def discover_ssh_pubkeys() -> list[tuple[str, str]]:
    """Return list of (filename, key_content) for public SSH keys in ~/.ssh/."""
    ssh_dir = Path.home() / ".ssh"
    if not ssh_dir.is_dir():
        return []
    found: list[tuple[str, str]] = []
    preferred = ["id_ed25519.pub", "id_ecdsa.pub", "id_rsa.pub"]
    ordered = [ssh_dir / name for name in preferred if (ssh_dir / name).is_file()]
    for p in sorted(ssh_dir.glob("*.pub")):
        if p not in ordered:
            ordered.append(p)
    for p in ordered:
        try:
            content = p.read_text(encoding="utf-8").strip().splitlines()[0].strip()
            if content.startswith("ssh-"):
                found.append((p.name, content))
        except (OSError, IndexError):
            continue
    return found


_TZ_PREFIXES = (
    "Africa/",
    "America/",
    "Antarctica/",
    "Arctic/",
    "Asia/",
    "Atlantic/",
    "Australia/",
    "Europe/",
    "Indian/",
    "Pacific/",
)

_FALLBACK_TIMEZONES = [
    "UTC",
    "America/Chicago",
    "America/Denver",
    "America/Los_Angeles",
    "America/New_York",
    "America/Sao_Paulo",
    "America/Toronto",
    "Asia/Dubai",
    "Asia/Kolkata",
    "Asia/Seoul",
    "Asia/Shanghai",
    "Asia/Singapore",
    "Asia/Tokyo",
    "Australia/Melbourne",
    "Australia/Sydney",
    "Europe/Amsterdam",
    "Europe/Athens",
    "Europe/Berlin",
    "Europe/Brussels",
    "Europe/Budapest",
    "Europe/Copenhagen",
    "Europe/Dublin",
    "Europe/Helsinki",
    "Europe/Lisbon",
    "Europe/London",
    "Europe/Madrid",
    "Europe/Oslo",
    "Europe/Paris",
    "Europe/Prague",
    "Europe/Rome",
    "Europe/Stockholm",
    "Europe/Vienna",
    "Europe/Warsaw",
    "Europe/Zurich",
    "Pacific/Auckland",
]

COMMON_KEYMAPS: list[tuple[str, str]] = [
    ("us", "English (US)"),
    ("uk", "English (UK)"),
    ("de-latin1", "German (Standard)"),
    ("de-latin1-nodeadkeys", "German (No Dead Keys)"),
    ("de_CH-latin1", "German (Switzerland)"),
    ("fr-latin9", "French (AZERTY)"),
    ("fr_CH-latin1", "French (Switzerland)"),
    ("es", "Spanish"),
    ("it", "Italian"),
    ("nl", "Dutch"),
    ("be-latin1", "Belgian"),
    ("pt-latin1", "Portuguese"),
    ("br-abnt2", "Portuguese (Brazil)"),
    ("sv-latin1", "Swedish"),
    ("no", "Norwegian"),
    ("dk", "Danish"),
    ("fi", "Finnish"),
    ("pl", "Polish"),
    ("cz", "Czech"),
    ("hu", "Hungarian"),
    ("trq", "Turkish (Q)"),
    ("ru", "Russian"),
    ("jp106", "Japanese (106)"),
    ("dvorak", "English (Dvorak)"),
    ("colemak", "English (Colemak)"),
]


def discover_timezones() -> list[str]:
    """Return canonical IANA timezones (UTC first), with a built-in fallback."""
    try:
        raw = zoneinfo.available_timezones()
    except Exception:
        raw = set()
    zones = sorted(tz for tz in raw if tz.startswith(_TZ_PREFIXES))
    if not zones:
        return list(_FALLBACK_TIMEZONES)
    return ["UTC", *zones]


def discover_keymaps(kbd_dir: Path = Path("/usr/share/kbd/keymaps")) -> list[tuple[str, str]]:
    """Return (keymap_id, display_label) pairs: popular Arch keymaps first, plus host keymaps."""
    result: list[tuple[str, str]] = [(km, f"{km} — {label}") for km, label in COMMON_KEYMAPS]
    seen = {km for km, _ in COMMON_KEYMAPS}
    if kbd_dir.is_dir():
        extras: set[str] = set()
        for p in kbd_dir.rglob("*.map*"):
            if "include" in p.parts:
                continue
            name = p.name
            if name.endswith(".map.gz"):
                km = name[:-7]
            elif name.endswith(".map"):
                km = name[:-4]
            else:
                continue
            if km and km not in seen:
                extras.add(km)
        for km in sorted(extras):
            result.append((km, km))
    return result


def parse_keymap_value(text: str) -> str:
    """Extract the raw Arch KEYMAP identifier from a dropdown label or manual input."""
    return text.split(" — ", 1)[0].strip()
