#!/usr/bin/env bash
# ==============================================================================
# gWorker — First-Boot System Provisioner (runs once as root after boot)
# ==============================================================================
set -Eeuo pipefail

LOG_FILE="/var/log/gworker-firstboot-root.log"
exec >>"$LOG_FILE" 2>&1

PORTAINER_INIT_FILE="/var/lib/gworker/.portainer-init.json"
cleanup_secrets() {
    rm -f "$PORTAINER_INIT_FILE" 2>/dev/null || true
}
trap cleanup_secrets EXIT

echo "[$(date -Is)] Starting gWorker system first-boot provisioning..."

# shellcheck source=/dev/null
source /var/lib/gworker/runtime.env

# 1. Deploy Portainer CE web UI container (if Docker + Portainer enabled)
if [[ "${GWORKER_INSTALL_DOCKER}" == "true" && "${GWORKER_INSTALL_PORTAINER}" == "true" ]]; then
    echo "[$(date -Is)] Waiting for Docker daemon..."
    for _ in $(seq 1 30); do
        docker info >/dev/null 2>&1 && break
        sleep 1
    done

    if docker info >/dev/null 2>&1; then
        if ! docker container inspect portainer >/dev/null 2>&1; then
            echo "[$(date -Is)] Deploying Portainer CE (portainer/portainer-ce:lts)..."
            docker volume create portainer_data >/dev/null
            docker run -d \
                -p 127.0.0.1:9000:9000 \
                -p 9443:9443 \
                --name portainer \
                --restart=always \
                -v /var/run/docker.sock:/var/run/docker.sock \
                -v portainer_data:/data \
                portainer/portainer-ce:lts \
                --no-setup-token
            echo "[$(date -Is)] Portainer CE running on http://localhost:9000 (and https://<host>:9443)."
        else
            echo "[$(date -Is)] Portainer container already exists; skipping deploy."
        fi

        # Auto-initialize Portainer admin account if PORTAINER_PASSWORD was configured
        if [[ -s "$PORTAINER_INIT_FILE" ]]; then
            echo "[$(date -Is)] Waiting for Portainer HTTP API on 127.0.0.1:9000..."
            for _ in $(seq 1 30); do
                curl -fsSL http://127.0.0.1:9000/api/status >/dev/null 2>&1 && break
                sleep 1
            done

            HTTP_CODE="$(curl -sS -o /tmp/portainer-init-resp.json -w '%{http_code}' \
                -X POST "http://127.0.0.1:9000/api/users/admin/init" \
                -H "Content-Type: application/json" \
                --data-binary "@${PORTAINER_INIT_FILE}" || echo "000")"
            rm -f "$PORTAINER_INIT_FILE"

            if [[ "$HTTP_CODE" == "200" || "$HTTP_CODE" == "201" ]]; then
                echo "[$(date -Is)] Portainer admin account initialized automatically (HTTP ${HTTP_CODE})."
            else
                echo "[$(date -Is)] WARNING: Portainer auto-init returned HTTP ${HTTP_CODE} (may already be initialized)."
            fi
            rm -f /tmp/portainer-init-resp.json
        fi
    else
        echo "[$(date -Is)] WARNING: Docker daemon not ready; skipping Portainer deployment."
    fi
fi

# 2. Create clean baseline Snapper snapshot & update GRUB snapshot entries
if command -v snapper >/dev/null 2>&1; then
    echo "[$(date -Is)] Creating initial Snapper baseline snapshot..."
    snapper -c root create --description "gWorker initial clean install" || true
    if command -v grub-mkconfig >/dev/null 2>&1; then
        grub-mkconfig -o /boot/grub/grub.cfg || true
    fi
fi

touch /var/lib/gworker/.firstboot-root-done
systemctl disable gworker-firstboot-root.service >/dev/null 2>&1 || true
echo "[$(date -Is)] gWorker system first-boot complete."
