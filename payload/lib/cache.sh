#!/usr/bin/env bash
# ==============================================================================
# gWorker Installer — Smart USB Install Cache (LABEL=GWORK_CACHE)
# ==============================================================================
# Mounts Partition 3 (ext4, LABEL=GWORK_CACHE) if present and USE_USB_CACHE=true:
#   - installrepo/pkg/   : Native Arch pacman CacheDir (supports ':' in filenames)
#   - installrepo/apps/  : Version-verified cache for Chrome, appima, Antigravity,
#                          and Android Studio
#
# Always checks upstream versions first:
#   - Exact latest version already cached -> 0 bytes downloaded (instant USB copy)
#   - Newer version released upstream     -> downloads delta, prunes old file
# ==============================================================================

[[ -n "${_GWORKER_CACHE_LOADED:-}" ]] && return 0
_GWORKER_CACHE_LOADED=1

USB_CACHE_MOUNT="/run/gworker-cache"
USB_CACHE_ACTIVE="false"
USB_PKG_CACHE=""
USB_APP_CACHE=""
USB_PKG_BIND_ACTIVE="false"

CACHED_CHROME_DEB=""
CACHED_APPIMA_PATH=""
CACHED_APPIMA_NAME=""

# Pure-Python/jq JSON helpers so cache.sh works on unmodified official Arch ISO
# (official ArchISO bundles python3 via reflector/archinstall, but not jq).
_json_chrome_ver() {
    if command -v jq >/dev/null 2>&1; then
        jq -r '.versions[0].version // empty' 2>/dev/null || true
    else
        python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("versions") or [{}])[0].get("version",""))' 2>/dev/null || true
    fi
}

_json_appima_release() {
    # Outputs 3 tab-separated fields: appimage_url, appimage_name, sha256sums_url
    if command -v jq >/dev/null 2>&1; then
        jq -r '[
            ([.assets[] | select(.name | test("x86_64\\.AppImage$")) | .browser_download_url][0] // ""),
            ([.assets[] | select(.name | test("x86_64\\.AppImage$")) | .name][0] // ""),
            ([.assets[] | select(.name == "SHA256SUMS") | .browser_download_url][0] // "")
        ] | @tsv' 2>/dev/null || true
    else
        python3 -c '
import json, sys
d = json.load(sys.stdin)
assets = d.get("assets") or []
app = next((a for a in assets if str(a.get("name","")).endswith("x86_64.AppImage")), {})
sums = next((a for a in assets if a.get("name") == "SHA256SUMS"), {})
print(f"{app.get(\"browser_download_url\",\"\")}\t{app.get(\"name\",\"\")}\t{sums.get(\"browser_download_url\",\"\")}")
' 2>/dev/null || true
    fi
}

_json_antigravity_latest() {
    # Outputs 2 tab-separated fields: version, execution_id
    if command -v jq >/dev/null 2>&1; then
        jq -r '[.[0].version // "", .[0].execution_id // ""] | @tsv' 2>/dev/null || true
    else
        python3 -c '
import json, sys
d = json.load(sys.stdin)
first = d[0] if isinstance(d, list) and d else {}
print(f"{first.get(\"version\",\"\")}\t{first.get(\"execution_id\",\"\")}")
' 2>/dev/null || true
    fi
}

init_usb_cache() {
    [[ "${USE_USB_CACHE:-true}" == "true" ]] || {
        info "USB install cache disabled in gworker.conf (USE_USB_CACHE=false)."
        return 0
    }

    local cache_dev
    cache_dev="$(blkid -L GWORK_CACHE 2>/dev/null || true)"
    if [[ -z "$cache_dev" || ! -b "$cache_dev" ]]; then
        info "No GWORK_CACHE partition detected; downloading packages directly from internet."
        return 0
    fi

    mkdir -p "$USB_CACHE_MOUNT"
    if ! mountpoint -q "$USB_CACHE_MOUNT"; then
        if ! mount -o rw,noatime "$cache_dev" "$USB_CACHE_MOUNT"; then
            warn "Could not mount GWORK_CACHE (${cache_dev}); falling back to direct downloads."
            return 0
        fi
    fi

    USB_PKG_CACHE="${USB_CACHE_MOUNT}/installrepo/pkg"
    USB_APP_CACHE="${USB_CACHE_MOUNT}/installrepo/apps"
    mkdir -p "$USB_PKG_CACHE" "$USB_APP_CACHE"

    local avail_mb pkg_count
    avail_mb="$(df -BM --output=avail "$USB_CACHE_MOUNT" | tail -n1 | tr -dc '0-9')"
    pkg_count="$(find "$USB_PKG_CACHE" -maxdepth 1 -type f -name '*.pkg.tar.*' 2>/dev/null | wc -l)"

    if (( avail_mb < 512 && pkg_count == 0 )); then
        warn "GWORK_CACHE has only ${avail_mb} MiB free; skipping USB cache."
        umount "$USB_CACHE_MOUNT" 2>/dev/null || true
        return 0
    fi

    USB_CACHE_ACTIVE="true"
    ok "Smart USB cache active: ${cache_dev} (${avail_mb} MiB free, ${pkg_count} cached Arch pkgs)"
}

# Bind-mounts USB pkg cache onto live host's /var/cache/pacman/pkg so `pacstrap -c`
# checks cached packages first and writes newly downloaded packages directly to USB.
enable_pacman_usb_cache() {
    [[ "$USB_CACHE_ACTIVE" == "true" ]] || return 0
    mkdir -p /var/cache/pacman/pkg
    if ! mountpoint -q /var/cache/pacman/pkg; then
        mount --bind "$USB_PKG_CACHE" /var/cache/pacman/pkg
        USB_PKG_BIND_ACTIVE="true"
        info "Bound Arch pacman cache -> ${USB_PKG_CACHE}"
    fi
}

# Prune superseded older Arch package versions from GWORK_CACHE (keep newest 1)
prune_pacman_usb_cache() {
    [[ "$USB_CACHE_ACTIVE" == "true" ]] || return 0
    info "Pruning superseded Arch package versions from GWORK_CACHE (keeping latest)..."

    # Pure shell/awk pruner (no python needed in minimal live ArchISO):
    # Groups <pkgname>-<pkgver>-<pkgrel>-<arch>.pkg.tar.<ext> by <pkgname>
    # and removes older copies by mtime so only the newest cached version stays.
    local old_file removed=0
    while IFS= read -r old_file; do
        [[ -n "$old_file" && -f "$old_file" ]] || continue
        rm -f "$old_file" "${old_file}.sig"
        removed=$(( removed + 1 ))
    done < <(
        find "$USB_PKG_CACHE" -maxdepth 1 -type f \
            \( -name '*.pkg.tar.zst' -o -name '*.pkg.tar.xz' -o -name '*.pkg.tar.gz' \) \
            -printf '%T@\t%f\t%p\n' 2>/dev/null \
        | sort -nr -k1,1 \
        | awk -F'\t' '{
            fname = $2
            # Strip -<pkgver>-<pkgrel>-<arch>.pkg.tar.<ext>
            sub(/-[^-]+-[^-]+-(x86_64|any)\.pkg\.tar\.(zst|xz|gz)$/, "", fname)
            if (seen[fname]++) print $3
        }'
    )

    (( removed > 0 )) && ok "Pruned ${removed} superseded Arch package(s) from USB cache." || true
}

cleanup_usb_cache() {
    if [[ "$USB_PKG_BIND_ACTIVE" == "true" ]]; then
        sync
        umount /var/cache/pacman/pkg 2>/dev/null || umount -l /var/cache/pacman/pkg 2>/dev/null || true
        USB_PKG_BIND_ACTIVE="false"
    fi
    if mountpoint -q "$USB_CACHE_MOUNT" 2>/dev/null; then
        sync
        umount "$USB_CACHE_MOUNT" 2>/dev/null || umount -l "$USB_CACHE_MOUNT" 2>/dev/null || true
    fi
}

# Pre-fetch & cache vendor-direct apps into GWORK_CACHE/installrepo/apps/ (and
# stage them into $STAGE_DIR/cached-apps/ so chroot & Boot #1 install locally!)
sync_and_stage_cached_apps() {
    local stage_dir="$1"
    local apps_manifest="$2"

    [[ "$USB_CACHE_ACTIVE" == "true" ]] || return 0

    section "Smart USB App Cache (Checking Upstream Versions)"
    mkdir -p "${stage_dir}/cached-apps/appima" "${stage_dir}/cached-apps/apps"
    local staged_list="${stage_dir}/cached-apps/staged-apps.txt"
    : > "$staged_list"

    # --- 1. Google Chrome (.deb) ----------------------------------------------
    if [[ "${INSTALL_GOOGLE_CHROME:-true}" == "true" ]]; then
        local chrome_ver=""
        chrome_ver="$(curl -fsSL --connect-timeout 5 --max-time 10 \
            "https://versionhistory.googleapis.com/v1/chrome/platforms/linux/channels/stable/versions?pageSize=1" \
            | _json_chrome_ver)"
        if [[ -n "$chrome_ver" ]]; then
            local chrome_cache="${USB_APP_CACHE}/google-chrome-${chrome_ver}.deb"
            if [[ -s "$chrome_cache" ]]; then
                ok "Cache HIT: Google Chrome ${chrome_ver}"
            else
                info "Cache MISS: Downloading Google Chrome ${chrome_ver}..."
                local tmp_deb="${chrome_cache}.tmp"
                if curl -fL --progress-bar "https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb" -o "$tmp_deb"; then
                    mv -f "$tmp_deb" "$chrome_cache"
                    find "$USB_APP_CACHE" -maxdepth 1 -type f -name 'google-chrome-*.deb' ! -name "$(basename "$chrome_cache")" -delete 2>/dev/null || true
                    ok "Cached Google Chrome ${chrome_ver}"
                else
                    rm -f "$tmp_deb"
                    warn "Failed to cache Google Chrome; chroot will retry directly."
                fi
            fi
            if [[ -s "$chrome_cache" ]]; then
                cp "$chrome_cache" "${stage_dir}/cached-apps/google-chrome.deb"
                CACHED_CHROME_DEB="/root/gworker-stage/cached-apps/google-chrome.deb"
            fi
        fi
    fi

    # --- 2. appima (GitHub Release + SHA256SUMS) ------------------------------
    if [[ "${INSTALL_APPIMA:-true}" == "true" ]]; then
        local repo_slug="${APPIMA_REPO#https://github.com/}"
        repo_slug="${repo_slug%.git}"
        repo_slug="${repo_slug%/}"

        local rel_json appima_url appima_name sums_url
        rel_json="$(curl -fsSL --connect-timeout 5 --max-time 15 "https://api.github.com/repos/${repo_slug}/releases/latest" || true)"
        if [[ -n "$rel_json" ]]; then
            IFS=$'\t' read -r appima_url appima_name sums_url <<< "$(printf '%s' "$rel_json" | _json_appima_release)"

            if [[ -n "$appima_url" && "$appima_url" != "null" && -n "$appima_name" ]]; then
                local appima_cache="${USB_APP_CACHE}/${appima_name}"
                local sums_cache="${USB_APP_CACHE}/${appima_name}.sha256"
                local need_dl="true"

                if [[ -n "$sums_url" && "$sums_url" != "null" ]]; then
                    curl -fsSL "$sums_url" -o "$sums_cache" 2>/dev/null || true
                fi

                if [[ -s "$appima_cache" ]]; then
                    if [[ -s "$sums_cache" ]]; then
                        if (cd "$USB_APP_CACHE" && grep " ${appima_name}$" "$sums_cache" | sha256sum -c - >/dev/null 2>&1); then
                            need_dl="false"
                            ok "Cache HIT (SHA-256 verified): ${appima_name}"
                        fi
                    else
                        need_dl="false"
                        ok "Cache HIT: ${appima_name}"
                    fi
                fi

                if [[ "$need_dl" == "true" ]]; then
                    info "Cache MISS: Downloading ${appima_name}..."
                    local tmp_app="${appima_cache}.tmp"
                    if curl -fL --progress-bar "$appima_url" -o "$tmp_app"; then
                        mv -f "$tmp_app" "$appima_cache"
                        if [[ -s "$sums_cache" ]]; then
                            if ! (cd "$USB_APP_CACHE" && grep " ${appima_name}$" "$sums_cache" | sha256sum -c - >/dev/null 2>&1); then
                                warn "SHA-256 mismatch for ${appima_name}; discarding cached file."
                                rm -f "$appima_cache"
                            fi
                        fi
                        if [[ -s "$appima_cache" ]]; then
                            find "$USB_APP_CACHE" -maxdepth 1 -type f -name 'appima-*.AppImage*' ! -name "${appima_name}*" -delete 2>/dev/null || true
                            ok "Cached ${appima_name}"
                        fi
                    else
                        rm -f "$tmp_app"
                        warn "Failed to download ${appima_name}; first-boot will retry."
                    fi
                fi

                if [[ -s "$appima_cache" ]]; then
                    cp "$appima_cache" "${stage_dir}/cached-apps/appima/${appima_name}"
                    chmod +x "${stage_dir}/cached-apps/appima/${appima_name}"
                    CACHED_APPIMA_NAME="$appima_name"
                fi
            fi
        fi
    fi

    # --- 3. Declared apps.txt (@antigravity & @android-studio) ----------------
    [[ -f "$apps_manifest" ]] || return 0

    local raw_line line src disp_name pattern
    while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
        line="${raw_line%%#*}"
        line="${line//$'\r'/}"
        line="$(printf '%s' "$line" | xargs)"
        [[ -z "$line" ]] && continue

        IFS='|' read -r src disp_name pattern <<< "$line"
        src="$(printf '%s' "${src:-}" | xargs)"
        disp_name="$(printf '%s' "${disp_name:-}" | xargs)"

        if [[ "$src" == "@antigravity" ]]; then
            local ag_json ag_ver ag_exec ag_url ag_remote_len ag_local_len
            ag_json="$(curl -fsSL --connect-timeout 5 --max-time 15 \
                "https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/releases" 2>/dev/null || true)"
            IFS=$'\t' read -r ag_ver ag_exec <<< "$(printf '%s' "$ag_json" | _json_antigravity_latest)"
            [[ -n "$ag_ver" && -n "$ag_exec" ]] || continue

            ag_url="https://storage.googleapis.com/antigravity-public/antigravity-hub/${ag_ver}-${ag_exec}/linux-x64/Antigravity.tar.gz"
            local ag_file="Antigravity-${ag_ver}.tar.gz"
            local ag_cache="${USB_APP_CACHE}/${ag_file}"
            ag_remote_len="$(curl -fsSI -L --connect-timeout 5 --max-time 10 "$ag_url" \
                | awk 'tolower($1)=="content-length:" {gsub(/\r/,"",$2); len=$2} END {print len+0}')"

            local ag_need="true"
            if [[ -s "$ag_cache" ]]; then
                ag_local_len="$(stat -c%s "$ag_cache" 2>/dev/null || echo 0)"
                if (( ag_remote_len > 0 && ag_local_len == ag_remote_len )); then
                    ag_need="false"
                    ok "Cache HIT (size verified): ${ag_file}"
                elif (( ag_remote_len == 0 && ag_local_len > 50000000 )); then
                    ag_need="false"
                    ok "Cache HIT: ${ag_file}"
                fi
            fi

            if [[ "$ag_need" == "true" ]]; then
                info "Cache MISS: Downloading ${ag_file}..."
                local tmp_ag="${ag_cache}.tmp"
                if curl -fL --progress-bar "$ag_url" -o "$tmp_ag"; then
                    ag_local_len="$(stat -c%s "$tmp_ag" 2>/dev/null || echo 0)"
                    if (( ag_remote_len == 0 || ag_local_len == ag_remote_len )); then
                        mv -f "$tmp_ag" "$ag_cache"
                        find "$USB_APP_CACHE" -maxdepth 1 -type f -name 'Antigravity-*.tar.gz' ! -name "$ag_file" -delete 2>/dev/null || true
                        ok "Cached ${ag_file}"
                    else
                        rm -f "$tmp_ag"
                        warn "Download size mismatch for ${ag_file}; first-boot will retry."
                    fi
                else
                    rm -f "$tmp_ag"
                    warn "Failed to download ${ag_file}; first-boot will retry."
                fi
            fi

            if [[ -s "$ag_cache" ]]; then
                cp "$ag_cache" "${stage_dir}/cached-apps/apps/${ag_file}"
                printf '@antigravity|/var/lib/gworker/cached-apps/apps/%s|%s\n' "$ag_file" "${disp_name:-Antigravity}" >> "$staged_list"
            fi

        elif [[ "$src" == "@android-studio" ]]; then
            local as_url as_file as_remote_len as_local_len
            as_url="$(curl -fsSL --connect-timeout 5 --max-time 15 "https://developer.android.com/studio" \
                | grep -Eo 'https://[^"'\'' <>]+android-studio[^"'\'' <>]+linux\.tar\.gz' \
                | head -n1 || true)"
            [[ -n "$as_url" ]] || continue

            as_file="$(basename "$as_url")"
            local as_cache="${USB_APP_CACHE}/${as_file}"
            as_remote_len="$(curl -fsSI -L --connect-timeout 5 --max-time 10 "$as_url" \
                | awk 'tolower($1)=="content-length:" {gsub(/\r/,"",$2); len=$2} END {print len+0}')"

            local as_need="true"
            if [[ -s "$as_cache" ]]; then
                as_local_len="$(stat -c%s "$as_cache" 2>/dev/null || echo 0)"
                if (( as_remote_len > 0 && as_local_len == as_remote_len )); then
                    as_need="false"
                    ok "Cache HIT (size verified): ${as_file}"
                elif (( as_remote_len == 0 && as_local_len > 100000000 )); then
                    as_need="false"
                    ok "Cache HIT: ${as_file}"
                fi
            fi

            if [[ "$as_need" == "true" ]]; then
                info "Cache MISS: Downloading ${as_file} (~1.6 GB, cached for future installs)..."
                local tmp_as="${as_cache}.tmp"
                if curl -fL --progress-bar "$as_url" -o "$tmp_as"; then
                    as_local_len="$(stat -c%s "$tmp_as" 2>/dev/null || echo 0)"
                    if (( as_remote_len == 0 || as_local_len == as_remote_len )); then
                        mv -f "$tmp_as" "$as_cache"
                        find "$USB_APP_CACHE" -maxdepth 1 -type f -name 'android-studio-*-linux.tar.gz' ! -name "$as_file" -delete 2>/dev/null || true
                        ok "Cached ${as_file}"
                    else
                        rm -f "$tmp_as"
                        warn "Download size mismatch for ${as_file}; first-boot will retry."
                    fi
                else
                    rm -f "$tmp_as"
                    warn "Failed to download ${as_file}; first-boot will retry."
                fi
            fi

            if [[ -s "$as_cache" ]]; then
                cp "$as_cache" "${stage_dir}/cached-apps/apps/${as_file}"
                printf '@android-studio|/var/lib/gworker/cached-apps/apps/%s|%s\n' "$as_file" "${disp_name:-Android Studio}" >> "$staged_list"
            fi

        elif [[ "$src" == "@lm-studio" ]]; then
            local lms_url lms_file lms_remote_len lms_local_len
            lms_url="$(curl -fsSI -L --connect-timeout 5 --max-time 15 -o /dev/null -w '%{url_effective}' \
                "https://lmstudio.ai/download/latest/linux/x64" 2>/dev/null || true)"
            [[ -n "$lms_url" && "$lms_url" == *.AppImage ]] || continue

            lms_file="$(basename "$lms_url")"
            local lms_cache="${USB_APP_CACHE}/${lms_file}"
            lms_remote_len="$(curl -fsSI -L --connect-timeout 5 --max-time 10 "$lms_url" \
                | awk 'tolower($1)=="content-length:" {gsub(/\r/,"",$2); len=$2} END {print len+0}')"

            local lms_need="true"
            if [[ -s "$lms_cache" ]]; then
                lms_local_len="$(stat -c%s "$lms_cache" 2>/dev/null || echo 0)"
                if (( lms_remote_len > 0 && lms_local_len == lms_remote_len )); then
                    lms_need="false"
                    ok "Cache HIT (size verified): ${lms_file}"
                elif (( lms_remote_len == 0 && lms_local_len > 100000000 )); then
                    lms_need="false"
                    ok "Cache HIT: ${lms_file}"
                fi
            fi

            if [[ "$lms_need" == "true" ]]; then
                info "Cache MISS: Downloading ${lms_file} (~1.0 GB, cached for future installs)..."
                local tmp_lms="${lms_cache}.tmp"
                if curl -fL --progress-bar "$lms_url" -o "$tmp_lms"; then
                    lms_local_len="$(stat -c%s "$tmp_lms" 2>/dev/null || echo 0)"
                    if (( lms_remote_len == 0 || lms_local_len == lms_remote_len )); then
                        mv -f "$tmp_lms" "$lms_cache"
                        find "$USB_APP_CACHE" -maxdepth 1 -type f -name 'LM-Studio-*.AppImage' ! -name "$lms_file" -delete 2>/dev/null || true
                        ok "Cached ${lms_file}"
                    else
                        rm -f "$tmp_lms"
                        warn "Download size mismatch for ${lms_file}; first-boot will retry."
                    fi
                else
                    rm -f "$tmp_lms"
                    warn "Failed to download ${lms_file}; first-boot will retry."
                fi
            fi

            if [[ -s "$lms_cache" ]]; then
                cp "$lms_cache" "${stage_dir}/cached-apps/apps/${lms_file}"
                chmod +x "${stage_dir}/cached-apps/apps/${lms_file}"
                printf '@lm-studio|/var/lib/gworker/cached-apps/apps/%s|%s\n' "$lms_file" "${disp_name:-LM Studio}" >> "$staged_list"
            fi
        fi
    done < "$apps_manifest"
}
