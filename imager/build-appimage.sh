#!/usr/bin/env bash
# ==============================================================================
# gWorker Imager — Standalone Linux x86_64 AppImage Builder
# ==============================================================================
# Packages gworker-imager + PySide6 + the full gWorker payload/ & make-usb.sh
# into a single self-contained AppImage:
#   out/gworker-imager-<version>-x86_64.AppImage (+ SHA256SUMS)
# ==============================================================================
set -Eeuo pipefail

IMAGER_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd -- "${IMAGER_DIR}/.." && pwd)"
BUILD_DIR="${REPO_DIR}/build/imager-appimage"
OUT_DIR="${REPO_DIR}/out"
VERSION="$(awk -F'"' '/^__version__/ {print $2; exit}' "${IMAGER_DIR}/gworker_imager/__init__.py")"

mkdir -p "$BUILD_DIR" "$OUT_DIR"

# 1. Prepare clean build venv with PySide6 + PyInstaller + certifi (fallback CA bundle)
VENV_DIR="${BUILD_DIR}/venv"
if [[ ! -x "${VENV_DIR}/bin/pyinstaller" ]] || ! "${VENV_DIR}/bin/python" -c "import certifi" >/dev/null 2>&1; then
    echo "[INFO] Creating/updating build environment with PySide6 + PyInstaller + certifi..."
    if command -v uv >/dev/null 2>&1; then
        [[ -x "${VENV_DIR}/bin/python" ]] || uv venv "$VENV_DIR"
        uv pip install --python "${VENV_DIR}/bin/python" PySide6 pyinstaller certifi
    else
        [[ -x "${VENV_DIR}/bin/python" ]] || python3 -m venv "$VENV_DIR"
        "${VENV_DIR}/bin/pip" install --upgrade pip PySide6 pyinstaller certifi
    fi
fi

# 2. Freeze gworker-imager + PySide6 via PyInstaller (--onedir for fast AppImage startup)
echo "[INFO] Freezing gworker-imager v${VERSION}..."
rm -rf "${BUILD_DIR}/dist" "${BUILD_DIR}/spec-work" "${BUILD_DIR}/AppDir"
PYTHONPATH="${IMAGER_DIR}" "${VENV_DIR}/bin/pyinstaller" \
    --noconfirm \
    --onedir \
    --name gworker-imager \
    --collect-data certifi \
    --hidden-import certifi \
    --distpath "${BUILD_DIR}/dist" \
    --workpath "${BUILD_DIR}/spec-work" \
    --specpath "${BUILD_DIR}" \
    "${IMAGER_DIR}/gworker_imager/__main__.py"

# 3. Assemble AppDir (includes gWorker payload/, make-usb.sh, test-vm.sh & bootstrap!)
APPDIR="${BUILD_DIR}/AppDir"
mkdir -p "${APPDIR}/usr/bin" "${APPDIR}/usr/share/gworker/boot"

cp -a "${BUILD_DIR}/dist/gworker-imager/." "${APPDIR}/usr/bin/"

# Bundle gWorker scripts & sanitized payload inside AppDir (NEVER bundle local personal gworker.conf or logs!)
cp -a "${REPO_DIR}/payload" "${APPDIR}/usr/share/gworker/payload"
rm -f "${APPDIR}/usr/share/gworker/payload/gworker.conf"
rm -rf "${APPDIR}/usr/share/gworker/payload/logs"
mkdir -p "${APPDIR}/usr/share/gworker/payload/logs"

cp "${REPO_DIR}/make-usb.sh" "${APPDIR}/usr/share/gworker/make-usb.sh"
cp "${REPO_DIR}/test-vm.sh" "${APPDIR}/usr/share/gworker/test-vm.sh"
cp "${REPO_DIR}/boot/gworker-bootstrap.sh" "${APPDIR}/usr/share/gworker/boot/gworker-bootstrap.sh"
chmod +x "${APPDIR}/usr/share/gworker/make-usb.sh" \
         "${APPDIR}/usr/share/gworker/test-vm.sh" \
         "${APPDIR}/usr/share/gworker/boot/gworker-bootstrap.sh"

cp "${IMAGER_DIR}/gworker-imager.svg" "${APPDIR}/gworker-imager.svg"
# Render a 256x256 PNG icon using bundled PySide6 so .DirIcon satisfies AppImage spec
QT_QPA_PLATFORM=offscreen "${VENV_DIR}/bin/python" - "${IMAGER_DIR}/gworker-imager.svg" "${APPDIR}/gworker-imager.png" <<'PY'
import sys
from PySide6.QtGui import QGuiApplication, QIcon

app = QGuiApplication([])
pm = QIcon(sys.argv[1]).pixmap(256, 256)
assert not pm.isNull(), "Failed to render SVG icon to PNG"
assert pm.save(sys.argv[2], "PNG"), "Failed to save PNG icon"
PY
ln -sf gworker-imager.png "${APPDIR}/.DirIcon"

cat > "${APPDIR}/gworker-imager.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=gWorker Imager
GenericName=Setup & Test Installation Media
Comment=Setup & Test gWorker Installation Media
Exec=gworker-imager
Icon=gworker-imager
Categories=System;
Terminal=false
StartupWMClass=gworker-imager
EOF

cat > "${APPDIR}/AppRun" <<'EOF'
#!/usr/bin/env bash
SELF_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export APPDIR="${SELF_DIR}"
if [[ -z "${SSL_CERT_FILE:-}" ]]; then
    for ca in \
        /etc/ssl/certs/ca-certificates.crt \
        /etc/ssl/cert.pem \
        /etc/pki/tls/certs/ca-bundle.crt \
        /etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem \
        /etc/ssl/ca-bundle.pem; do
        if [[ -f "$ca" ]]; then
            export SSL_CERT_FILE="$ca"
            break
        fi
    done
fi
exec "${SELF_DIR}/usr/bin/gworker-imager" "$@"
EOF
chmod +x "${APPDIR}/AppRun"

# 4. Obtain appimagetool (local or fetched cleanly into build/)
APPIMAGETOOL="$(command -v appimagetool || true)"
if [[ -z "$APPIMAGETOOL" ]]; then
    APPIMAGETOOL="${BUILD_DIR}/appimagetool-x86_64.AppImage"
    if [[ ! -x "$APPIMAGETOOL" ]]; then
        echo "[INFO] Downloading official appimagetool-x86_64.AppImage..."
        curl -fL "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage" \
            -o "$APPIMAGETOOL"
        chmod +x "$APPIMAGETOOL"
    fi
fi

OUT_APPIMAGE="${OUT_DIR}/gworker-imager-${VERSION}-x86_64.AppImage"
echo "[INFO] Packing ${OUT_APPIMAGE}..."
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN="${APPIMAGE_EXTRACT_AND_RUN:-1}" "$APPIMAGETOOL" --no-appstream "$APPDIR" "$OUT_APPIMAGE"

(cd "$OUT_DIR" && sha256sum "$(basename "$OUT_APPIMAGE")" > "gworker-imager-SHA256SUMS")
echo "[ OK ] Built standalone AppImage: ${OUT_APPIMAGE}"
echo "       SHA-256: $(cat "${OUT_DIR}/gworker-imager-SHA256SUMS")"
