#!/usr/bin/env bash
# Idempotent bootstrap for the Warden VM (D-17, D-19). Safe to rerun: every step checks state
# first, and the script reports how many changes it made (0 on a fully set-up machine).
#
# Usage (as the admin user, from a checkout of the repo):
#   sudo bash deploy/setup-vm.sh
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "run with sudo" >&2
  exit 1
fi

ADMIN_USER="${SUDO_USER:-warden}"
APP_DIR=/opt/warden
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHANGES=0

log() { printf '[setup] %s\n' "$*"; }
changed() { CHANGES=$((CHANGES + 1)); log "changed: $*"; }

# Write $2 to file $1 only if the content differs. Returns 0 if the file changed.
write_if_changed() {
  local path="$1" content="$2"
  if [[ -f "${path}" ]] && [[ "$(cat "${path}")" == "${content}" ]]; then
    return 1
  fi
  printf '%s\n' "${content}" >"${path}"
  return 0
}

export DEBIAN_FRONTEND=noninteractive

# --- 1. Base packages ---------------------------------------------------------------------
PACKAGES=(ca-certificates curl gnupg ufw fail2ban unattended-upgrades jq)
missing=()
for p in "${PACKAGES[@]}"; do
  dpkg-query -W -f='${Status}' "${p}" 2>/dev/null | grep -q "install ok installed" || missing+=("${p}")
done
if ((${#missing[@]})); then
  apt-get update -q
  apt-get install -y -q "${missing[@]}"
  changed "installed ${missing[*]}"
fi

# --- 2. Docker Engine + Compose plugin (official repository) -------------------------------
if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  # shellcheck source=/dev/null
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    >/etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  changed "installed Docker Engine and Compose plugin"
fi
DAEMON_JSON='{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "5" }
}'
if write_if_changed /etc/docker/daemon.json "${DAEMON_JSON}"; then
  systemctl restart docker
  changed "docker log rotation configured"
fi
systemctl is-enabled --quiet docker || { systemctl enable --now docker; changed "docker enabled"; }
if ! id -nG "${ADMIN_USER}" | grep -qw docker; then
  usermod -aG docker "${ADMIN_USER}"
  changed "${ADMIN_USER} added to docker group (log out and back in to use it)"
fi

# --- 3. Swap: the VM has about 1 GiB RAM -----------------------------------------------------
if ! swapon --show=NAME --noheadings | grep -q '^/swapfile$'; then
  if [[ ! -f /swapfile ]]; then
    fallocate -l 2G /swapfile
    chmod 600 /swapfile
    mkswap /swapfile >/dev/null
  fi
  swapon /swapfile
  changed "2 GB swap enabled"
fi
grep -q '^/swapfile ' /etc/fstab || { echo '/swapfile none swap sw 0 0' >>/etc/fstab; changed "swap added to fstab"; }
if write_if_changed /etc/sysctl.d/99-warden-swap.conf "vm.swappiness=10"; then
  sysctl -q -p /etc/sysctl.d/99-warden-swap.conf
  changed "vm.swappiness=10"
fi

# --- 4. Firewall (second layer behind the Azure NSG) ----------------------------------------
for rule in 22/tcp 80/tcp 443/tcp 443/udp; do
  if ! ufw status | grep -qE "^${rule}[[:space:]]+ALLOW"; then
    ufw allow "${rule}" >/dev/null
    changed "ufw allow ${rule}"
  fi
done
if ! ufw status | grep -q "Status: active"; then
  ufw --force enable >/dev/null
  changed "ufw enabled"
fi

# --- 5. SSH hardening: keys only, no root, no passwords --------------------------------------
SSHD_CONF='# Managed by deploy/setup-vm.sh
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
PubkeyAuthentication yes
X11Forwarding no
MaxAuthTries 3'
if write_if_changed /etc/ssh/sshd_config.d/99-warden.conf "${SSHD_CONF}"; then
  sshd -t
  systemctl reload ssh
  changed "sshd hardened"
fi

# --- 6. fail2ban for SSH --------------------------------------------------------------------
F2B_CONF='[sshd]
enabled = true
backend = systemd
maxretry = 5
findtime = 10m
bantime = 1h'
if write_if_changed /etc/fail2ban/jail.d/warden-sshd.local "${F2B_CONF}"; then
  systemctl restart fail2ban
  changed "fail2ban sshd jail configured"
fi
systemctl is-enabled --quiet fail2ban || { systemctl enable --now fail2ban; changed "fail2ban enabled"; }

# --- 7. Unattended security upgrades, reboot (if needed) at 21:30 UTC = 03:00 IST ------------
AUTO_UPGRADES='APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";'
write_if_changed /etc/apt/apt.conf.d/20auto-upgrades "${AUTO_UPGRADES}" && changed "unattended upgrades enabled"
UU_REBOOT='Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "21:30";'
write_if_changed /etc/apt/apt.conf.d/52warden-reboot "${UU_REBOOT}" && changed "automatic security reboot at 21:30 UTC"

# --- 8. App directory and deploy script -------------------------------------------------------
if [[ ! -d "${APP_DIR}" ]]; then
  install -d -m 0750 -o "${ADMIN_USER}" -g "${ADMIN_USER}" "${APP_DIR}"
  changed "created ${APP_DIR}"
fi
# deploy.sh is root-owned so the deploy key (which runs as the admin user) cannot rewrite it.
if ! cmp -s "${SCRIPT_DIR}/deploy.sh" /usr/local/bin/warden-deploy 2>/dev/null; then
  install -m 0755 -o root -g root "${SCRIPT_DIR}/deploy.sh" /usr/local/bin/warden-deploy
  changed "installed /usr/local/bin/warden-deploy"
fi
if [[ ! -e "${APP_DIR}/deploy.sh" ]]; then
  ln -s /usr/local/bin/warden-deploy "${APP_DIR}/deploy.sh"
  changed "linked ${APP_DIR}/deploy.sh"
fi

log "done: ${CHANGES} change(s)"
