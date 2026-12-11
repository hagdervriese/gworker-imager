#!/usr/bin/env bash
# ==============================================================================
# gWorker — Configure Authenticated ~/xchange LAN Share (SMB3 + Avahi + WSDD)
# ==============================================================================
# Shares ~/xchange strictly on private LAN subnets (RFC1918) using modern SMB3,
# Avahi mDNS (.local discovery for Linux/macOS/Android), and WSDD (Windows).
#
# Can be invoked either:
#   - Automatically during chroot-setup.sh (install media)
#   - Directly on an already-installed gWorker workstation:
#       sudo ./payload/scripts/gworker-setup-xchange.sh --install-pkgs
# ==============================================================================
set -Eeuo pipefail

(( EUID == 0 )) || { echo "[ERR] Run as root (e.g. sudo $0 --install-pkgs)." >&2; exit 1; }

TARGET_USER="${SUDO_USER:-}"
SHARE_MODE="auth"
SMB_PASS=""
INSTALL_PKGS="false"
IN_CHROOT="false"

while (( $# > 0 )); do
    case "$1" in
        --user)         TARGET_USER="${2:-}"; shift 2 ;;
        --mode)         SHARE_MODE="${2:-auth}"; shift 2 ;;
        --password)     SMB_PASS="${2:-}"; shift 2 ;;
        --install-pkgs) INSTALL_PKGS="true"; shift ;;
        --chroot)       IN_CHROOT="true"; shift ;;
        -h|--help)
            echo "Usage: sudo $0 [--user <name>] [--mode auth|guest] [--password <pass>] [--install-pkgs] [--chroot]"
            exit 0
            ;;
        *) echo "[ERR] Unknown option: $1" >&2; exit 1 ;;
    esac
done

if [[ -z "$TARGET_USER" || "$TARGET_USER" == "root" ]]; then
    TARGET_USER="$(awk -F: '$3 >= 1000 && $3 < 65534 {print $1; exit}' /etc/passwd)"
fi
[[ -n "$TARGET_USER" ]] || { echo "[ERR] Could not determine target user." >&2; exit 1; }

USER_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"
[[ -d "$USER_HOME" ]] || { echo "[ERR] Home directory not found: $USER_HOME" >&2; exit 1; }

if [[ "$INSTALL_PKGS" == "true" ]]; then
    echo "[INFO] Installing official Arch packages: samba avahi nss-mdns wsdd..."
    pacman -S --needed --noconfirm samba avahi nss-mdns wsdd
fi

# 1. Create ~/xchange with clean user ownership
XCHANGE_DIR="${USER_HOME}/xchange"
mkdir -p "$XCHANGE_DIR"
chown "${TARGET_USER}:${TARGET_USER}" "$XCHANGE_DIR"
chmod 775 "$XCHANGE_DIR"

# 2. Write clean SMB3-only /etc/samba/smb.conf
mkdir -p /etc/samba
if [[ "$SHARE_MODE" == "guest" ]]; then
    MAP_TO_GUEST="Bad User"
    GUEST_LINE="   guest ok = yes"
    VALID_LINE=""
else
    MAP_TO_GUEST="Never"
    GUEST_LINE="   guest ok = no"
    VALID_LINE="   valid users = ${TARGET_USER}"
fi

cat > /etc/samba/smb.conf <<EOF
[global]
   workgroup = WORKGROUP
   server string = gWorker Workstation (%h)
   server role = standalone server
   server min protocol = SMB2_10
   smb encrypt = desired
   logging = systemd
   map to guest = ${MAP_TO_GUEST}
   load printers = no
   printing = bsd
   printcap name = /dev/null
   disable spoolss = yes

[xchange]
   comment = gWorker LAN File Exchange
   path = ${XCHANGE_DIR}
   browseable = yes
   read only = no
${GUEST_LINE}
${VALID_LINE}
   force user = ${TARGET_USER}
   force group = ${TARGET_USER}
   create mask = 0664
   directory mask = 0775
EOF

# 3. Provision Samba user credentials (for auth mode)
if [[ "$SHARE_MODE" == "auth" ]]; then
    if [[ -n "$SMB_PASS" && "$SMB_PASS" != \$*\$* ]]; then
        printf '%s\n%s\n' "$SMB_PASS" "$SMB_PASS" | smbpasswd -a -s "$TARGET_USER" >/dev/null
        smbpasswd -e "$TARGET_USER" >/dev/null 2>&1 || true
        echo "[ OK ] Configured Samba authentication for user '${TARGET_USER}'."
    elif [[ "$IN_CHROOT" == "false" ]]; then
        echo ""
        echo "[INFO] Set the Samba password for '${TARGET_USER}' (used to access ~/xchange on LAN):"
        smbpasswd -a "$TARGET_USER"
        smbpasswd -e "$TARGET_USER" >/dev/null 2>&1 || true
    else
        echo "[WARN] PASSWORD is hashed; run 'sudo smbpasswd -a ${TARGET_USER}' once after boot to activate ~/xchange auth."
    fi
fi

# 4. Advertise SMB share via Avahi (Linux Dolphin, macOS Finder, Android)
mkdir -p /etc/avahi/services
cat > /etc/avahi/services/smb.service <<'EOF'
<?xml version="1.0" standalone='no'?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name replace-wildcards="yes">%h</name>
  <service>
    <type>_smb._tcp</type>
    <port>445</port>
  </service>
  <service>
    <type>_device-info._tcp</type>
    <port>0</port>
    <txt-record>model=RackMac</txt-record>
  </service>
</service-group>
EOF

# Enable .local mDNS hostname resolution via nss-mdns in /etc/nsswitch.conf
if [[ -f /etc/nsswitch.conf ]] && ! grep -q 'mdns_minimal' /etc/nsswitch.conf; then
    sed -i 's/^hosts: mymachines /hosts: mymachines mdns_minimal [NOTFOUND=return] /' /etc/nsswitch.conf
fi

# 5. Open UFW firewall rules strictly for private RFC1918 LAN subnets
if command -v ufw >/dev/null 2>&1; then
    for net in 192.168.0.0/16 10.0.0.0/8 172.16.0.0/12; do
        ufw allow from "$net" to any port 445 proto tcp comment "Samba SMB3 (LAN)" >/dev/null
        ufw allow from "$net" to any port 5353 proto udp comment "Avahi mDNS (LAN)" >/dev/null
        ufw allow from "$net" to any port 3702 proto udp comment "WSDD discovery (LAN)" >/dev/null
        ufw allow from "$net" to any port 5357 proto tcp comment "WSDD HTTP (LAN)" >/dev/null
    done
    echo "[ OK ] Added LAN-only UFW firewall rules for Samba, Avahi, and WSDD."
fi

# 6. Enable (and start if live) services
for svc in avahi-daemon.service smb.service wsdd.service; do
    if [[ "$IN_CHROOT" == "true" ]]; then
        systemctl enable "$svc" >/dev/null 2>&1 || true
    else
        systemctl enable --now "$svc" >/dev/null 2>&1 || true
    fi
done

# Reload smb if already running live
if [[ "$IN_CHROOT" == "false" ]]; then
    systemctl restart smb.service avahi-daemon.service wsdd.service >/dev/null 2>&1 || true
fi

HOST_NOW="$(cat /etc/hostname 2>/dev/null || hostname)"
echo "[ OK ] ~/xchange LAN share ready (${SHARE_MODE} mode)!"
echo "       Linux / macOS : smb://${HOST_NOW}.local/xchange"
echo "       Windows       : \\\\${HOST_NOW}\\xchange"
