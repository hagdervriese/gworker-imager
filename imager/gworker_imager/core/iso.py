"""Official Arch Linux ISO verification, download, and upstream cache preparation."""

from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

OFFICIAL_ISO_URL = "https://geo.mirror.pkgbuild.com/iso/latest/archlinux-x86_64.iso"
OFFICIAL_SUMS_URL = "https://geo.mirror.pkgbuild.com/iso/latest/sha256sums.txt"

ProgressCb = Callable[[int, int, str], None]

_SYSTEM_CA_BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/ssl/cert.pem",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
    "/etc/ssl/ca-bundle.pem",
)


def build_ssl_context() -> ssl.SSLContext:
    """Create an SSLContext that locates CA certificates reliably across Linux distros & AppImages."""
    env_ca = os.environ.get("SSL_CERT_FILE", "").strip()
    if env_ca and Path(env_ca).is_file():
        return ssl.create_default_context(cafile=env_ca)
    for ca_path in _SYSTEM_CA_BUNDLES:
        if Path(ca_path).is_file():
            return ssl.create_default_context(cafile=ca_path)
    try:
        import certifi  # type: ignore[import-not-found]

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


@dataclass(frozen=True)
class IsoStatus:
    local_path: Path
    exists: bool
    size_bytes: int
    expected_sha256: str
    is_latest_verified: bool
    actual_sha256: str = ""
    error: str = ""


def check_official_iso_status(
    local_path: Path,
    progress_cb: ProgressCb | None = None,
    cancel_event: threading.Event | None = None,
    timeout: int = 10,
) -> IsoStatus:
    """Verify whether local_path exists and matches the latest official Arch ISO SHA-256."""
    if not local_path.is_file():
        return IsoStatus(
            local_path=local_path,
            exists=False,
            size_bytes=0,
            expected_sha256="",
            is_latest_verified=False,
        )

    size_bytes = local_path.stat().st_size
    if progress_cb:
        progress_cb(0, 0, "Checking latest official Arch Linux ISO checksum…")
    try:
        expected = fetch_official_iso_sha256(timeout=timeout)
    except Exception as exc:
        return IsoStatus(
            local_path=local_path,
            exists=True,
            size_bytes=size_bytes,
            expected_sha256="",
            is_latest_verified=False,
            error=str(exc),
        )

    actual = sha256_file(local_path, progress_cb=progress_cb, cancel_event=cancel_event)
    return IsoStatus(
        local_path=local_path,
        exists=True,
        size_bytes=size_bytes,
        expected_sha256=expected,
        is_latest_verified=(actual == expected),
        actual_sha256=actual,
    )


def fetch_official_iso_sha256(timeout: int = 15) -> str:
    """Fetch the official SHA-256 checksum for the latest archlinux-x86_64.iso."""
    req = urllib.request.Request(OFFICIAL_SUMS_URL, headers={"User-Agent": "gworker-imager/0.1"})
    with urllib.request.urlopen(req, timeout=timeout, context=build_ssl_context()) as resp:
        text = resp.read().decode("utf-8", errors="replace")
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and parts[1] == "archlinux-x86_64.iso":
            return parts[0].lower()
    raise RuntimeError("Could not locate archlinux-x86_64.iso in official sha256sums.txt")


def sha256_file(
    path: Path,
    progress_cb: ProgressCb | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    total = path.stat().st_size
    h = hashlib.sha256()
    done = 0
    with path.open("rb") as fh:
        while True:
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Cancelled by user.")
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            done += len(chunk)
            if progress_cb:
                progress_cb(done, total, f"Verifying SHA-256 ({done // (1024*1024)} / {total // (1024*1024)} MiB)...")
    return h.hexdigest().lower()


def download_file_stream(
    url: str,
    dest: Path,
    label: str = "",
    progress_cb: ProgressCb | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    req = urllib.request.Request(url, headers={"User-Agent": "gworker-imager/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=30, context=build_ssl_context()) as resp, tmp.open("wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while True:
                if cancel_event and cancel_event.is_set():
                    raise InterruptedError("Download cancelled by user.")
                chunk = resp.read(512 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if progress_cb:
                    msg = f"Downloading {label or dest.name} ({done / (1024*1024):.1f}"
                    if total > 0:
                        msg += f" / {total / (1024*1024):.1f} MiB)"
                    else:
                        msg += " MiB)"
                    progress_cb(done, total, msg)
        tmp.replace(dest)
        return dest
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def ensure_official_arch_iso(
    dest: Path,
    progress_cb: ProgressCb | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Ensure dest contains the latest official SHA-256-verified Arch Linux ISO."""
    if progress_cb:
        progress_cb(0, 0, "Checking latest official Arch Linux ISO checksum...")
    expected = fetch_official_iso_sha256()

    if dest.is_file() and dest.stat().st_size > 100 * 1024 * 1024:
        actual = sha256_file(dest, progress_cb=progress_cb, cancel_event=cancel_event)
        if actual == expected:
            if progress_cb:
                progress_cb(1, 1, f"Official Arch ISO already up to date ({dest.name}).")
            return dest

    download_file_stream(
        OFFICIAL_ISO_URL,
        dest,
        label="archlinux-x86_64.iso",
        progress_cb=progress_cb,
        cancel_event=cancel_event,
    )
    actual = sha256_file(dest, progress_cb=progress_cb, cancel_event=cancel_event)
    if actual != expected:
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"SHA-256 mismatch for {dest.name}! Expected {expected}, got {actual}.")
    if progress_cb:
        progress_cb(1, 1, f"Verified latest official Arch ISO: {dest}")
    return dest


def resolve_upstream_app_urls(include_chrome: bool = True, enabled_apps: dict[str, bool] | None = None) -> list[tuple[str, str, str]]:
    """Resolve current (name, filename, url) tuples for host-side GWORK_CACHE pre-warming."""
    enabled = enabled_apps or {}
    items: list[tuple[str, str, str]] = []
    ssl_ctx = build_ssl_context()

    if include_chrome:
        try:
            req = urllib.request.Request(
                "https://versionhistory.googleapis.com/v1/chrome/platforms/linux/channels/stable/versions?pageSize=1",
                headers={"User-Agent": "gworker-imager/0.1"},
            )
            with urllib.request.urlopen(req, timeout=10, context=ssl_ctx) as r:
                ver = (json.loads(r.read()).get("versions") or [{}])[0].get("version", "")
            if ver:
                items.append(("Google Chrome", f"google-chrome-{ver}.deb", "https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb"))
        except Exception:
            pass

    # appima latest release
    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/hagdervriese/appima/releases/latest",
            headers={"User-Agent": "gworker-imager/0.1"},
        )
        with urllib.request.urlopen(req, timeout=10, context=ssl_ctx) as r:
            assets = json.loads(r.read()).get("assets") or []
        app_asset = next((a for a in assets if str(a.get("name", "")).endswith("x86_64.AppImage")), None)
        if app_asset:
            items.append(("appima", app_asset["name"], app_asset["browser_download_url"]))
    except Exception:
        pass

    if enabled.get("@antigravity", False):
        try:
            req = urllib.request.Request(
                "https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/releases",
                headers={"User-Agent": "gworker-imager/0.1"},
            )
            with urllib.request.urlopen(req, timeout=10, context=ssl_ctx) as r:
                first = (json.loads(r.read()) or [{}])[0]
            ver, eid = first.get("version", ""), first.get("execution_id", "")
            if ver and eid:
                url = f"https://storage.googleapis.com/antigravity-public/antigravity-hub/{ver}-{eid}/linux-x64/Antigravity.tar.gz"
                items.append(("Antigravity", f"Antigravity-{ver}.tar.gz", url))
        except Exception:
            pass

    if enabled.get("@android-studio", False):
        try:
            req = urllib.request.Request("https://developer.android.com/studio", headers={"User-Agent": "gworker-imager/0.1"})
            with urllib.request.urlopen(req, timeout=15, context=ssl_ctx) as r:
                html = r.read().decode("utf-8", errors="replace")
            m = re.search(r'https://[^"\' <>]+android-studio[^"\' <>]+linux\.tar\.gz', html)
            if m:
                url = m.group(0)
                items.append(("Android Studio", url.rsplit("/", 1)[-1], url))
        except Exception:
            pass

    if enabled.get("@lm-studio", False):
        try:
            req = urllib.request.Request(
                "https://lmstudio.ai/download/latest/linux/x64",
                method="HEAD",
                headers={"User-Agent": "gworker-imager/0.1"},
            )
            with urllib.request.urlopen(req, timeout=15, context=ssl_ctx) as r:
                final_url = r.geturl()
            if final_url.endswith(".AppImage"):
                items.append(("LM Studio", final_url.rsplit("/", 1)[-1], final_url))
        except Exception:
            pass

    return items
