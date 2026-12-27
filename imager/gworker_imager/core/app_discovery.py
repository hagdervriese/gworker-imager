"""Hybrid app source discovery for gWorker Imager (Direct -> Official Arch -> AppImage).

Strictly avoids AUR, Snap, and Flatpak. Combines:
  1. Verified official direct-distributor & GitHub AppImage catalog
  2. Authoritative official Arch Linux Core/Extra lookup (local pacman on Arch,
     or cached official geo.mirror.pkgbuild.com core.db/extra.db on non-Arch hosts)
  3. Live GitHub Releases search for Linux x86_64 tarballs & AppImages
  4. Optional Antigravity CLI (`agy`) AI research with automatic live verification
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from gworker_imager.core.iso import build_ssl_context
from gworker_imager.core.packages_manifest import sanitize_package_name

ARCH_MIRROR_BASE = "https://geo.mirror.pkgbuild.com"
ARCH_SEARCH_API = "https://archlinux.org/packages/search/json/"
GITHUB_API = "https://api.github.com"

SOURCE_PRIORITY = {
    "direct": 1,
    "arch": 2,
    "appimage": 3,
}

SOURCE_LABELS = {
    "direct": "1. Direct Distributor",
    "arch": "2. Official Arch Repo",
    "appimage": "3. AppImage",
}

_BAD_ARCH_TOKENS = (
    "arm64", "aarch64", "armv7", "armv6", "armhf", "i386", "i686",
    "win32", "win64", "windows", "macos", "darwin", "osx",
    ".dmg", ".exe", ".msi", ".deb", ".rpm", ".snap", ".flatpak",
)
_LINUX_ARCHIVE_EXTS = (".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".zip")

_AGY_JSON_SCHEMA = json.dumps(
    {
        "type": "object",
        "properties": {
            "candidates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "source_kind": {"type": "string", "enum": ["direct", "arch", "appimage"]},
                        "name": {"type": "string"},
                        "arch_package": {"type": "string"},
                        "url": {"type": "string"},
                        "asset_pattern": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["source_kind", "name", "reason"],
                },
            }
        },
        "required": ["candidates"],
    },
    separators=(",", ":"),
)


@dataclass(frozen=True)
class AppCandidate:
    source_kind: str        # "direct" | "arch" | "appimage"
    title: str              # Human-readable display name
    target_manifest: str    # "apps.txt" | "packages.txt"
    install_entry: str      # Exact line for apps.txt or package name for packages.txt
    version: str = ""
    description: str = ""
    url: str = ""
    verified: bool = False
    via_agy: bool = False
    exact_match: bool = False

    @property
    def priority(self) -> int:
        return SOURCE_PRIORITY.get(self.source_kind, 99)

    @property
    def badge(self) -> str:
        return SOURCE_LABELS.get(self.source_kind, self.source_kind)


@dataclass
class DiscoveryResult:
    query: str
    candidates: list[AppCandidate] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    used_agy: bool = False


@dataclass(frozen=True)
class _CuratedEntry:
    aliases: tuple[str, ...]
    source_kind: str        # "direct" | "appimage"
    display_name: str
    source: str             # GitHub repo URL or stable direct distributor download URL
    pattern: str            # Optional asset glob for GitHub releases
    description: str
    arch_hint: str = ""     # Optional canonical Arch extra package name if different from query


# Verified official distributor downloads & official GitHub Releases compatible with appima
_CURATED_CATALOG: tuple[_CuratedEntry, ...] = (
    _CuratedEntry(
        aliases=("thunderbird", "mozilla thunderbird"),
        source_kind="direct",
        display_name="Thunderbird",
        source="https://download.mozilla.org/?product=thunderbird-latest-ssl&os=linux64&lang=en-US",
        pattern="",
        description="Official Mozilla Thunderbird Linux x86_64 tarball (portable in ~/Apps via appima).",
        arch_hint="thunderbird",
    ),
    _CuratedEntry(
        aliases=("libreoffice", "libre office"),
        source_kind="appimage",
        display_name="LibreOffice",
        source="https://appimages.libreitalia.org/LibreOffice-fresh.full-x86_64.AppImage",
        pattern="",
        description="Official LibreOffice Fresh full AppImage (Note: Arch 'libreoffice-fresh' is auto-updated via pacman).",
        arch_hint="libreoffice-fresh",
    ),
    _CuratedEntry(
        aliases=("obsidian",),
        source_kind="appimage",
        display_name="Obsidian",
        source="https://github.com/obsidianmd/obsidian-releases",
        pattern="*[0-9].AppImage",
        description="Official Obsidian x86_64 AppImage from obsidianmd/obsidian-releases (auto-tracked by appima).",
        arch_hint="obsidian",
    ),
    _CuratedEntry(
        aliases=("keepassxc", "keepass"),
        source_kind="appimage",
        display_name="KeePassXC",
        source="https://github.com/keepassxreboot/keepassxc",
        pattern="*x86_64.AppImage",
        description="Official KeePassXC x86_64 AppImage from keepassxreboot/keepassxc (auto-tracked by appima).",
        arch_hint="keepassxc",
    ),
    _CuratedEntry(
        aliases=("bitwarden",),
        source_kind="appimage",
        display_name="Bitwarden",
        source="https://github.com/bitwarden/clients",
        pattern="Bitwarden-*x86_64.AppImage",
        description="Official Bitwarden Desktop x86_64 AppImage from bitwarden/clients.",
        arch_hint="bitwarden",
    ),
    _CuratedEntry(
        aliases=("telegram", "telegram desktop"),
        source_kind="direct",
        display_name="Telegram Desktop",
        source="https://github.com/telegramdesktop/tdesktop",
        pattern="tsetup.*.tar.xz",
        description="Official Telegram Desktop Linux x86_64 portable archive from telegramdesktop/tdesktop.",
        arch_hint="telegram-desktop",
    ),
    _CuratedEntry(
        aliases=("discord",),
        source_kind="direct",
        display_name="Discord",
        source="https://discord.com/api/download?platform=linux&format=tar.gz",
        pattern="",
        description="Official Discord Linux x86_64 portable tarball directly from discord.com.",
        arch_hint="discord",
    ),
    _CuratedEntry(
        aliases=("vscode", "vs code", "visual studio code", "code"),
        source_kind="direct",
        display_name="Visual Studio Code",
        source="https://code.visualstudio.com/sha/download?build=stable&os=linux-x64",
        pattern="",
        description="Official Microsoft VS Code Linux x64 tarball directly from code.visualstudio.com.",
        arch_hint="code",
    ),
    _CuratedEntry(
        aliases=("freecad", "free cad"),
        source_kind="appimage",
        display_name="FreeCAD",
        source="https://github.com/FreeCAD/FreeCAD",
        pattern="*Linux-x86_64*.AppImage",
        description="Official FreeCAD Linux x86_64 AppImage from FreeCAD/FreeCAD.",
        arch_hint="freecad",
    ),
    _CuratedEntry(
        aliases=("orcaslicer", "orca slicer"),
        source_kind="appimage",
        display_name="OrcaSlicer",
        source="https://github.com/SoftFever/OrcaSlicer",
        pattern="*Ubuntu2404*.AppImage",
        description="Official OrcaSlicer Linux AppImage from SoftFever/OrcaSlicer.",
    ),
    _CuratedEntry(
        aliases=("prusaslicer", "prusa slicer"),
        source_kind="appimage",
        display_name="PrusaSlicer",
        source="https://github.com/prusa3d/PrusaSlicer",
        pattern="*linux-x64*.AppImage",
        description="Official PrusaSlicer Linux x64 AppImage from prusa3d/PrusaSlicer.",
        arch_hint="prusa-slicer",
    ),
    _CuratedEntry(
        aliases=("localsend", "local send"),
        source_kind="appimage",
        display_name="LocalSend",
        source="https://github.com/localsend/localsend",
        pattern="*linux-x86-64.AppImage",
        description="Official LocalSend x86_64 AppImage from localsend/localsend.",
    ),
    _CuratedEntry(
        aliases=("joplin",),
        source_kind="appimage",
        display_name="Joplin",
        source="https://github.com/laurent22/joplin",
        pattern="Joplin-*.AppImage",
        description="Official Joplin Desktop AppImage from laurent22/joplin.",
    ),
    _CuratedEntry(
        aliases=("nextcloud", "nextcloud desktop", "nextcloud client"),
        source_kind="appimage",
        display_name="Nextcloud Desktop",
        source="https://github.com/nextcloud-releases/desktop",
        pattern="*x86_64.AppImage",
        description="Official Nextcloud Desktop x86_64 AppImage from nextcloud-releases/desktop.",
        arch_hint="nextcloud-client",
    ),
    _CuratedEntry(
        aliases=("logseq",),
        source_kind="appimage",
        display_name="Logseq",
        source="https://github.com/logseq/logseq",
        pattern="*x64*.AppImage",
        description="Official Logseq Linux x64 AppImage from logseq/logseq.",
    ),
    _CuratedEntry(
        aliases=("bruno",),
        source_kind="appimage",
        display_name="Bruno",
        source="https://github.com/usebruno/bruno",
        pattern="*x86_64_linux.AppImage",
        description="Official Bruno API client x86_64 AppImage from usebruno/bruno.",
    ),
    _CuratedEntry(
        aliases=("audacity",),
        source_kind="appimage",
        display_name="Audacity",
        source="https://github.com/audacity/audacity",
        pattern="*x64.AppImage",
        description="Official Audacity Linux x64 AppImage from audacity/audacity.",
        arch_hint="audacity",
    ),
    _CuratedEntry(
        aliases=("shotcut",),
        source_kind="appimage",
        display_name="Shotcut",
        source="https://github.com/mltframework/shotcut",
        pattern="*x86_64*.AppImage",
        description="Official Shotcut Linux x86_64 AppImage from mltframework/shotcut.",
        arch_hint="shotcut",
    ),
    _CuratedEntry(
        aliases=("signal", "signal desktop"),
        source_kind="arch",
        display_name="Signal Desktop",
        source="",
        pattern="",
        description="Signal ships only .deb officially; official Arch extra 'signal-desktop' is recommended.",
        arch_hint="signal-desktop",
    ),
    _CuratedEntry(
        aliases=("zed", "zed editor"),
        source_kind="direct",
        display_name="Zed",
        source="https://github.com/zed-industries/zed",
        pattern="zed-linux-x86_64.tar.gz",
        description="Official Zed Linux x86_64 tarball from zed-industries/zed.",
        arch_hint="zed",
    ),
)


def find_agy_cli() -> Path | None:
    """Locate the Antigravity CLI (`agy`) if installed on this machine."""
    found = shutil.which("agy")
    if found:
        return Path(found)
    local_bin = Path.home() / ".local" / "bin" / "agy"
    if local_bin.is_file():
        return local_bin
    return None


def _github_headers() -> dict[str, str]:
    headers = {
        "User-Agent": "gworker-imager/0.2",
        "Accept": "application/vnd.github+json",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        appima_cfg = Path.home() / ".config" / "appima" / "config.json"
        if appima_cfg.is_file():
            try:
                token = str(json.loads(appima_cfg.read_text(encoding="utf-8")).get("github_token") or "").strip()
            except Exception:
                token = ""
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _http_get_json(url: str, timeout: int = 12, headers: dict[str, str] | None = None) -> dict | list:
    req_headers = headers or {
        "User-Agent": "gworker-imager/0.2",
        "Accept": "application/json",
    }
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout, context=build_ssl_context()) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _verify_direct_download_url(url: str, timeout: int = 10) -> tuple[bool, str]:
    """Verify an HTTPS direct archive/AppImage URL resolves cleanly without being .deb/.rpm/HTML."""
    lower = url.lower()
    if not lower.startswith("https://"):
        return False, ""
    if any(bad in lower for bad in (".deb", ".rpm", ".snap", ".flatpak", "aur.archlinux.org")):
        return False, ""
    try:
        req = urllib.request.Request(
            url,
            method="HEAD",
            headers={"User-Agent": "gworker-imager/0.2"},
        )
        with urllib.request.urlopen(req, timeout=timeout, context=build_ssl_context()) as resp:
            final_url = resp.geturl()
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype:
                return False, final_url
            return (200 <= getattr(resp, "status", 200) < 400), final_url
    except urllib.error.HTTPError as exc:
        if exc.code == 405:
            try:
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "gworker-imager/0.2", "Range": "bytes=0-0"},
                )
                with urllib.request.urlopen(req, timeout=timeout, context=build_ssl_context()) as resp:
                    final_url = resp.geturl()
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    return ("text/html" not in ctype), final_url
            except Exception:
                return False, ""
        return False, ""
    except Exception:
        return False, ""


# ==============================================================================
# Authoritative Official Arch Linux (Core / Extra ONLY) Lookup
# ==============================================================================
_ARCH_DB_CACHE: list[tuple[str, str, str, str, str]] | None = None
_ARCH_DB_LOCK = threading.Lock()


def _parse_arch_db_tar(db_path: Path, repo_name: str) -> list[tuple[str, str, str, str, str]]:
    """Parse an official Arch pacman sync .db tar.gz into (repo, name, version, desc, url)."""
    entries: list[tuple[str, str, str, str, str]] = []
    try:
        with tarfile.open(db_path, "r:*") as tf:
            for member in tf.getmembers():
                if not member.isfile() or not member.name.endswith("/desc"):
                    continue
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                raw = fh.read().decode("utf-8", errors="replace")
                section = ""
                fields: dict[str, list[str]] = {}
                for line in raw.splitlines():
                    line = line.strip()
                    if line.startswith("%") and line.endswith("%"):
                        section = line[1:-1]
                    elif section and line:
                        fields.setdefault(section, []).append(line)
                name = (fields.get("NAME") or [""])[0]
                ver = (fields.get("VERSION") or [""])[0]
                desc = (fields.get("DESC") or [""])[0]
                url = (fields.get("URL") or [""])[0]
                if name:
                    entries.append((repo_name, name, ver, desc, url))
    except Exception:
        return []
    return entries


def _ensure_arch_db_index() -> list[tuple[str, str, str, str, str]]:
    """Load official Arch core + extra package index (local pacman DB on Arch, cached mirror DB elsewhere)."""
    global _ARCH_DB_CACHE
    with _ARCH_DB_LOCK:
        if _ARCH_DB_CACHE is not None:
            return _ARCH_DB_CACHE

        entries: list[tuple[str, str, str, str, str]] = []
        local_sync = Path("/var/lib/pacman/sync")
        if (local_sync / "core.db").is_file() and (local_sync / "extra.db").is_file():
            entries.extend(_parse_arch_db_tar(local_sync / "core.db", "core"))
            entries.extend(_parse_arch_db_tar(local_sync / "extra.db", "extra"))
        else:
            cache_dir = Path.home() / ".cache" / "gworker-imager" / "arch-db"
            cache_dir.mkdir(parents=True, exist_ok=True)
            now = time.time()
            for repo in ("core", "extra"):
                db_file = cache_dir / f"{repo}.db"
                stale = (not db_file.is_file()) or ((now - db_file.stat().st_mtime) > 86400)
                if stale:
                    url = f"{ARCH_MIRROR_BASE}/{repo}/os/x86_64/{repo}.db"
                    tmp = db_file.with_suffix(".db.tmp")
                    try:
                        req = urllib.request.Request(url, headers={"User-Agent": "gworker-imager/0.2"})
                        with urllib.request.urlopen(req, timeout=20, context=build_ssl_context()) as resp, tmp.open("wb") as out:
                            shutil.copyfileobj(resp, out)
                        tmp.replace(db_file)
                    except Exception:
                        tmp.unlink(missing_ok=True)
                if db_file.is_file():
                    entries.extend(_parse_arch_db_tar(db_file, repo))

        if entries:
            _ARCH_DB_CACHE = entries
        return entries


def _make_arch_candidate(
    repo: str,
    pkgname: str,
    ver: str,
    desc: str,
    url: str,
    query_slug: str,
    *,
    via_agy: bool = False,
) -> AppCandidate:
    exact = pkgname == query_slug or pkgname in (
        f"{query_slug}-fresh",
        f"{query_slug}-desktop",
        f"{query_slug}-client",
    )
    return AppCandidate(
        source_kind="arch",
        title=f"{pkgname} (Arch {repo})",
        target_manifest="packages.txt",
        install_entry=pkgname,
        version=ver,
        description=desc or f"Official Arch Linux {repo} repository package (auto-updated via pacman).",
        url=url or f"https://archlinux.org/packages/{repo}/x86_64/{pkgname}/",
        verified=True,
        via_agy=via_agy,
        exact_match=exact,
    )


def lookup_arch_package_exact(pkgname: str) -> AppCandidate | None:
    """Verify whether a single package name exists in official Arch Core or Extra repos."""
    clean = sanitize_package_name(pkgname)
    if not clean:
        return None

    # 1. Fast path via local/mirror official core.db + extra.db index
    index = _ensure_arch_db_index()
    for repo, name, ver, desc, url in index:
        if name == clean:
            return _make_arch_candidate(repo, name, ver, desc, url, clean)

    # 2. Fallback to archlinux.org JSON API if DB index unavailable
    if not index:
        params = urllib.parse.urlencode([("name", clean), ("repo", "Core"), ("repo", "Extra")])
        try:
            data = _http_get_json(f"{ARCH_SEARCH_API}?{params}", timeout=10)
            for pkg in (data.get("results") if isinstance(data, dict) else []) or []:
                repo = str(pkg.get("repo") or "").lower()
                if repo in ("core", "extra") and str(pkg.get("pkgname") or "").lower() == clean:
                    ver = f"{pkg.get('pkgver', '')}-{pkg.get('pkgrel', '')}".strip("-")
                    return _make_arch_candidate(repo, clean, ver, str(pkg.get("pkgdesc") or ""), str(pkg.get("url") or ""), clean)
        except Exception:
            pass
    return None


def search_arch_official(query: str, max_results: int = 8, extra_hints: list[str] | None = None) -> list[AppCandidate]:
    """Search official Arch Linux Core & Extra repositories (strictly zero AUR)."""
    q = query.strip()
    if not q:
        return []
    slug = re.sub(r"[^a-z0-9._+-]+", "-", q.lower()).strip("-")
    q_lower = q.lower()
    found: dict[str, AppCandidate] = {}

    # 1. Exact checks for slug and any curated Arch hints (e.g. 'libreoffice' -> 'libreoffice-fresh')
    for hint in [slug, *(extra_hints or [])]:
        if hint:
            exact = lookup_arch_package_exact(hint)
            if exact:
                found[exact.install_entry] = exact

    # 2. Search across official core.db + extra.db index
    index = _ensure_arch_db_index()
    scored: list[tuple[int, AppCandidate]] = []
    lang_pack_re = re.compile(r"-(?:help|lang|i18n|l10n|fresh|still)-[a-z]{2,3}(?:-[a-z]{2,4})?$")
    if index:
        tokens = [t for t in re.split(r"[\s_-]+", q_lower) if t]
        wants_python = "python" in q_lower
        for repo, name, ver, desc, url in index:
            if name in found:
                continue
            if any(name.endswith(sfx) for sfx in ("-docs", "-doc", "-headers", "-devel", "-i18n", "-l10n", "-icon-theme")):
                continue
            if "-i18n-" in name or "-l10n-" in name or "-help-" in name or lang_pack_re.search(name):
                continue
            if not wants_python and name.startswith("python-"):
                continue
            desc_l = desc.lower()
            if name == slug:
                score = 0
            elif slug and (name.startswith(slug + "-") or name == slug.replace("-", "")):
                score = 1
            elif slug and slug in name:
                score = 2
            elif tokens and all(tok in name for tok in tokens):
                score = 2
            elif q_lower in desc_l:
                score = 3
            else:
                continue
            cand = _make_arch_candidate(repo, name, ver, desc, url, slug)
            scored.append((score, cand))

    scored.sort(key=lambda pair: (pair[0], len(pair[1].install_entry), pair[1].install_entry))
    out = list(found.values())
    # If we already have exact match(es), keep secondary Arch suggestions (plugins/companions) concise
    limit = min(max_results, len(out) + 4) if out else max_results
    for _score, cand in scored:
        if len(out) >= limit:
            break
        out.append(cand)
    return out


# ==============================================================================
# Curated Official Direct/AppImage Lookup + GitHub Releases Inspection
# ==============================================================================
def search_curated_catalog(query: str) -> tuple[list[AppCandidate], list[str]]:
    """Match popular apps against verified official direct-distributor & GitHub AppImage entries."""
    q_norm = re.sub(r"\s+", " ", query.strip().lower())
    q_compact = re.sub(r"[^a-z0-9]+", "", q_norm)
    if not q_compact:
        return [], []

    cands: list[AppCandidate] = []
    arch_hints: list[str] = []
    for item in _CURATED_CATALOG:
        matched = False
        for alias in item.aliases:
            a_compact = re.sub(r"[^a-z0-9]+", "", alias.lower())
            if q_norm == alias or q_compact == a_compact or (len(q_compact) >= 4 and q_compact in a_compact):
                matched = True
                break
        if not matched:
            continue

        if item.arch_hint:
            arch_hints.append(item.arch_hint)
        if not item.source:
            continue

        # If GitHub repo, try live release check for version; fall back cleanly to verified catalog entry
        if item.source.startswith("https://github.com/"):
            live = inspect_github_repo_release(item.source, display_name=item.display_name)
            matched_live = [c for c in live if c.source_kind == item.source_kind]
            if matched_live:
                for lc in matched_live:
                    cands.append(
                        AppCandidate(
                            source_kind=lc.source_kind,
                            title=lc.title,
                            target_manifest=lc.target_manifest,
                            install_entry=lc.install_entry,
                            version=lc.version,
                            description=lc.description,
                            url=lc.url,
                            verified=True,
                            exact_match=True,
                        )
                    )
                continue

        entry = f"{item.source} | {item.display_name}"
        if item.pattern:
            entry += f" | {item.pattern}"
        cands.append(
            AppCandidate(
                source_kind=item.source_kind,
                title=f"{item.display_name} ({'Direct Official Download' if item.source_kind == 'direct' else 'Official AppImage'})",
                target_manifest="apps.txt",
                install_entry=entry,
                version="latest",
                description=item.description,
                url=item.source,
                verified=True,
                exact_match=True,
            )
        )
    return cands, arch_hints


def _pick_release_assets(assets: list[dict]) -> tuple[tuple[str, str] | None, tuple[str, str] | None]:
    """Return ((direct_archive_name, glob), (appimage_name, glob)) for x86_64 Linux assets."""
    direct_pick: tuple[str, str] | None = None
    appimage_pick: tuple[str, str] | None = None

    for asset in assets:
        name = str(asset.get("name") or "")
        low = name.lower()
        if not name or low.endswith((".sha256", ".sha512", ".sig", ".asc", ".zsync", ".blockmap", ".txt", ".json")):
            continue
        if any(tok in low for tok in _BAD_ARCH_TOKENS):
            continue

        is_x64 = any(tok in low for tok in ("x86_64", "x64", "amd64", "linux64"))
        is_linux = "linux" in low or is_x64

        if low.endswith(".appimage"):
            if appimage_pick is None or is_x64:
                pattern = "*x86_64*.AppImage" if "x86_64" in low else ("*amd64*.AppImage" if "amd64" in low else "*.AppImage")
                appimage_pick = (name, pattern)
        elif any(low.endswith(ext) for ext in _LINUX_ARCHIVE_EXTS) and is_linux:
            if direct_pick is None or (is_x64 and "linux" in low):
                ext = next(e for e in _LINUX_ARCHIVE_EXTS if low.endswith(e))
                if "x86_64" in low:
                    pattern = f"*linux*x86_64*{ext}" if "linux" in low else f"*x86_64*{ext}"
                elif "amd64" in low:
                    pattern = f"*linux*amd64*{ext}" if "linux" in low else f"*amd64*{ext}"
                elif "x64" in low:
                    pattern = f"*linux*x64*{ext}" if "linux" in low else f"*x64*{ext}"
                else:
                    pattern = f"*linux*{ext}"
                direct_pick = (name, pattern)

    return direct_pick, appimage_pick


def inspect_github_repo_release(repo_url: str, display_name: str = "", via_agy: bool = False) -> list[AppCandidate]:
    """Inspect a GitHub repository's latest release for Linux x86_64 portable tarballs or AppImages."""
    m = re.match(r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git|/.*)?$", repo_url.strip())
    if not m:
        return []
    owner, repo = m.group(1), m.group(2)
    canonical_repo = f"https://github.com/{owner}/{repo}"
    try:
        rel = _http_get_json(
            f"{GITHUB_API}/repos/{owner}/{repo}/releases/latest",
            timeout=10,
            headers=_github_headers(),
        )
    except Exception:
        return []
    if not isinstance(rel, dict):
        return []
    tag = str(rel.get("tag_name") or "").strip()
    assets = rel.get("assets") or []
    if not isinstance(assets, list):
        return []

    direct_pick, appimage_pick = _pick_release_assets(assets)
    pretty_name = display_name.strip() or repo.replace("-", " ").replace("_", " ").title()
    out: list[AppCandidate] = []
    if direct_pick:
        asset_name, pattern = direct_pick
        out.append(
            AppCandidate(
                source_kind="direct",
                title=f"{pretty_name} (GitHub Direct Linux Archive)",
                target_manifest="apps.txt",
                install_entry=f"{canonical_repo} | {pretty_name} | {pattern}",
                version=tag,
                description=f"Official GitHub release asset `{asset_name}` — auto-tracked in ~/Apps by appima.",
                url=canonical_repo,
                verified=True,
                via_agy=via_agy,
            )
        )
    if appimage_pick:
        asset_name, pattern = appimage_pick
        out.append(
            AppCandidate(
                source_kind="appimage",
                title=f"{pretty_name} (Official AppImage)",
                target_manifest="apps.txt",
                install_entry=f"{canonical_repo} | {pretty_name} | {pattern}",
                version=tag,
                description=f"Official GitHub release AppImage `{asset_name}` — auto-tracked in ~/Apps by appima.",
                url=canonical_repo,
                verified=True,
                via_agy=via_agy,
            )
        )
    return out


def search_github_releases(query: str, max_repos: int = 4) -> tuple[list[AppCandidate], str]:
    """Search GitHub for popular matching repos shipping Linux x86_64 tarballs or AppImages."""
    q = query.strip()
    if not q:
        return [], ""
    params = urllib.parse.urlencode({"q": q, "sort": "stars", "order": "desc", "per_page": str(max_repos)})
    try:
        data = _http_get_json(
            f"{GITHUB_API}/search/repositories?{params}",
            timeout=12,
            headers=_github_headers(),
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            return [], "GitHub search API rate-limited (official Arch & curated catalog results still shown)."
        return [], f"GitHub search unavailable (HTTP {exc.code})."
    except Exception:
        return [], ""

    items = data.get("items") if isinstance(data, dict) else []
    q_slug = re.sub(r"[^a-z0-9]+", "", q.lower())
    candidates: list[AppCandidate] = []
    for item in items or []:
        html_url = str(item.get("html_url") or "")
        repo_name = str(item.get("name") or "")
        full_name = str(item.get("full_name") or "")
        repo_slug = re.sub(r"[^a-z0-9]+", "", repo_name.lower())
        if q_slug and q_slug not in repo_slug and repo_slug not in q_slug and q_slug not in full_name.lower().replace("-", ""):
            continue
        disp = repo_name.replace("-releases", "").replace("-desktop", "").replace("-", " ").strip().title()
        found = inspect_github_repo_release(html_url, display_name=disp)
        for cand in found:
            candidates.append(
                AppCandidate(
                    source_kind=cand.source_kind,
                    title=cand.title,
                    target_manifest=cand.target_manifest,
                    install_entry=cand.install_entry,
                    version=cand.version,
                    description=cand.description,
                    url=cand.url,
                    verified=cand.verified,
                    via_agy=cand.via_agy,
                    exact_match=(repo_slug == q_slug or repo_slug == f"{q_slug}releases"),
                )
            )
    return candidates, ""


# ==============================================================================
# Optional Antigravity CLI (`agy`) AI Research + Guardrail Verification
# ==============================================================================
def _parse_agy_json_output(raw_stdout: str) -> dict | None:
    """Extract the structured JSON object from `agy --output-format json` stdout."""
    text = raw_stdout.strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}\s*$", text, re.DOTALL)
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None

    if isinstance(obj, dict):
        if "candidates" in obj and isinstance(obj["candidates"], list):
            return obj
        for key in ("structured_output", "result", "response", "text", "output"):
            val = obj.get(key)
            if isinstance(val, dict) and "candidates" in val:
                return val
            if isinstance(val, str):
                inner = _parse_agy_json_output(val)
                if inner:
                    return inner
    return None


def search_via_agy(
    query: str,
    *,
    cancel_event: threading.Event | None = None,
    timeout_seconds: int = 45,
) -> tuple[list[AppCandidate], str]:
    """Use the local Antigravity CLI (`agy`) to research & verify direct/Arch/AppImage sources."""
    agy_bin = find_agy_cli()
    if not agy_bin:
        return [], "agy CLI not installed (optional)."

    prompt = (
        f"Find the best Linux x86_64 installation sources for the application '{query.strip()}' on Arch Linux. "
        "Follow this strict preference order: "
        "1) 'direct': direct official download from the distributor (official GitHub repo URL like https://github.com/owner/repo "
        "or stable direct Linux x86_64 .tar.gz/.tar.xz download URL — NEVER .deb or .rpm). "
        "2) 'arch': official Arch Linux 'core' or 'extra' repository package name ONLY (STRICTLY NO AUR packages). "
        "3) 'appimage': official upstream x86_64 AppImage (prefer GitHub repo URL https://github.com/owner/repo). "
        "NEVER include Snap, Flatpak, AUR, .deb, or .rpm. "
        "Return up to 3 best verified candidates as JSON matching the schema."
    )

    cmd = [
        str(agy_bin),
        "--output-format",
        "json",
        "--disable-slash-commands",
        "--effort",
        "low",
        "--print-timeout",
        f"{timeout_seconds}s",
        "--json-schema",
        _AGY_JSON_SCHEMA,
        f"-p={prompt}",
    ]

    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    except OSError as exc:
        return [], f"Could not launch agy CLI ({exc})."

    lines: list[str] = []
    auth_needed = False
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            if cancel_event and cancel_event.is_set():
                proc.terminate()
                return [], "Cancelled."
            lines.append(line)
            if "Authentication required" in line or "accounts.google.com/o/oauth2" in line:
                auth_needed = True
                proc.terminate()
                break
    finally:
        proc.stdout.close()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    if auth_needed:
        return [], "agy CLI is not signed in yet (run 'agy login' in a terminal to enable AI search)."

    parsed = _parse_agy_json_output("".join(lines))
    if not parsed:
        return [], "agy AI returned no structured candidates; showing verified built-in results."

    verified_candidates: list[AppCandidate] = []
    for item in parsed.get("candidates") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("source_kind") or "").strip().lower()
        name = str(item.get("name") or query.strip()).strip()
        reason = str(item.get("reason") or "").strip()
        url = str(item.get("url") or "").strip()
        arch_pkg = sanitize_package_name(str(item.get("arch_package") or ""))
        pattern = str(item.get("asset_pattern") or "").strip()

        combined_low = f"{kind} {url} {reason}".lower()
        if any(bad in combined_low for bad in ("aur.archlinux.org", "snapcraft", "flathub", ".snap", ".flatpak")):
            continue

        if kind == "arch" and arch_pkg:
            exact = lookup_arch_package_exact(arch_pkg)
            if exact:
                verified_candidates.append(
                    AppCandidate(
                        source_kind="arch",
                        title=exact.title,
                        target_manifest="packages.txt",
                        install_entry=exact.install_entry,
                        version=exact.version,
                        description=f"{reason} — {exact.description}" if reason else exact.description,
                        url=exact.url,
                        verified=True,
                        via_agy=True,
                        exact_match=True,
                    )
                )
        elif kind in ("direct", "appimage") and url:
            if url.startswith("https://github.com/"):
                gh_cands = inspect_github_repo_release(url, display_name=name, via_agy=True)
                for gc in gh_cands:
                    if gc.source_kind == kind or kind == "direct":
                        verified_candidates.append(
                            AppCandidate(
                                source_kind=gc.source_kind,
                                title=gc.title,
                                target_manifest="apps.txt",
                                install_entry=gc.install_entry,
                                version=gc.version,
                                description=f"{reason} ({gc.description})" if reason else gc.description,
                                url=gc.url,
                                verified=True,
                                via_agy=True,
                                exact_match=True,
                            )
                        )
            else:
                ok, final_url = _verify_direct_download_url(url)
                if ok:
                    actual_kind = "appimage" if (final_url or url).lower().endswith(".appimage") else kind
                    entry = f"{url} | {name}"
                    if pattern:
                        entry += f" | {pattern}"
                    verified_candidates.append(
                        AppCandidate(
                            source_kind=actual_kind,
                            title=f"{name} ({'Direct Official Download' if actual_kind == 'direct' else 'Official AppImage'})",
                            target_manifest="apps.txt",
                            install_entry=entry,
                            version="latest",
                            description=reason or "Direct official distributor download (installed into ~/Apps via appima).",
                            url=url,
                            verified=True,
                            via_agy=True,
                            exact_match=True,
                        )
                    )

    return verified_candidates, ""


def discover_app_sources(
    query: str,
    *,
    use_agy: bool = True,
    status_cb: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> DiscoveryResult:
    """Search for the best Linux sources in strict priority: Direct -> Official Arch -> AppImage."""
    clean_q = query.strip()
    result = DiscoveryResult(query=clean_q)
    if not clean_q:
        return result

    all_cands: list[AppCandidate] = []

    if status_cb:
        status_cb(f"Checking official distributor catalog for '{clean_q}'…")
    curated_cands, arch_hints = search_curated_catalog(clean_q)
    all_cands.extend(curated_cands)

    if cancel_event and cancel_event.is_set():
        return result

    if status_cb:
        status_cb(f"Searching official Arch repos (core/extra) for '{clean_q}'…")
    all_cands.extend(search_arch_official(clean_q, extra_hints=arch_hints))

    if cancel_event and cancel_event.is_set():
        return result

    # Run GitHub repo search if we don't already have a curated direct/AppImage match
    if not curated_cands:
        if status_cb:
            status_cb(f"Checking official GitHub Releases for '{clean_q}'…")
        gh_cands, gh_note = search_github_releases(clean_q)
        all_cands.extend(gh_cands)
        if gh_note:
            result.notes.append(gh_note)

    if cancel_event and cancel_event.is_set():
        return result

    if use_agy and find_agy_cli():
        result.used_agy = True
        if status_cb:
            status_cb(f"Asking agy AI for direct distributor sources for '{clean_q}'…")
        agy_cands, agy_note = search_via_agy(clean_q, cancel_event=cancel_event)
        all_cands.extend(agy_cands)
        if agy_note:
            result.notes.append(agy_note)

    # Deduplicate by (target_manifest, source_kind, normalized primary key)
    deduped: dict[tuple[str, str, str], AppCandidate] = {}
    for cand in all_cands:
        key_primary = cand.install_entry.split("|", 1)[0].strip().lower()
        dedup_key = (cand.target_manifest, cand.source_kind, key_primary)
        prev = deduped.get(dedup_key)
        if prev is None or (cand.via_agy and not prev.via_agy) or (cand.exact_match and not prev.exact_match):
            deduped[dedup_key] = cand

    result.candidates = sorted(
        deduped.values(),
        key=lambda c: (c.priority, not c.exact_match, not c.via_agy, not c.verified, c.title.lower()),
    )
    return result
