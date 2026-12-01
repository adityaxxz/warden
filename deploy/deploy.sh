#!/usr/bin/env bash
# Warden deploy entry point on the VM (D-19). Installed as /usr/local/bin/warden-deploy (root-owned)
# and linked from /opt/warden/deploy.sh. The GitHub Actions deploy key may run ONLY this script:
#   command="/opt/warden/deploy.sh",restrict ssh-ed25519 AAAA... warden-deploy
#
# Commands (from SSH_ORIGINAL_COMMAND when called via the deploy key, or as arguments locally):
#   deploy <commit-sha> [registry-user]   pull image, migrate, restart; registry token on stdin
#   status                                show running tag and container health
set -euo pipefail

APP_DIR=/opt/warden
REPO=adityaxxz/warden
REGISTRY=ghcr.io
LOG="${APP_DIR}/deploy.log"

log() { printf '%s [deploy] %s\n' "$(date -u +%FT%TZ)" "$*" | tee -a "${LOG}"; }
die() { log "ERROR: $*"; exit 1; }

# Never trust the incoming command line: split it ourselves and validate every field.
read -r -a ARGS <<<"${SSH_ORIGINAL_COMMAND:-$*}"
ACTION="${ARGS[0]:-status}"

cd "${APP_DIR}"
[[ -f .env ]] || die "${APP_DIR}/.env is missing"

case "${ACTION}" in
status)
  echo "running tag: $(grep -E '^IMAGE_TAG=' .env | cut -d= -f2- || echo none)"
  docker compose ps --format 'table {{.Service}}\t{{.Status}}'
  exit 0
  ;;
deploy) ;;
*) die "unknown action '${ACTION}'" ;;
esac

SHA="${ARGS[1]:-}"
REG_USER="${ARGS[2]:-}"
[[ "${SHA}" =~ ^[0-9a-f]{7,40}$ ]] || die "invalid commit sha"
[[ -z "${REG_USER}" || "${REG_USER}" =~ ^[A-Za-z0-9-]{1,39}$ ]] || die "invalid registry user"

exec 9>"${APP_DIR}/.deploy.lock"
flock -n 9 || die "another deploy is running"

log "deploying ${SHA}"

# Optional short-lived registry token on stdin (GitHub Actions passes its job token).
TOKEN=""
if [[ ! -t 0 ]]; then
  read -r TOKEN || true
fi
if [[ -n "${TOKEN}" ]]; then
  printf '%s' "${TOKEN}" | docker login "${REGISTRY}" -u "${REG_USER:-github-actions}" --password-stdin >/dev/null
  trap 'docker logout "${REGISTRY}" >/dev/null 2>&1 || true' EXIT
fi

# Fetch the compose file and Caddyfile from the same commit, so config travels with the code.
tmp="$(mktemp -d)"
for f in docker-compose.yml Caddyfile; do
  curl -fsSL "https://raw.githubusercontent.com/${REPO}/${SHA}/deploy/${f}" -o "${tmp}/${f}" \
    || die "could not fetch deploy/${f} at ${SHA}"
done
install -m 0644 "${tmp}/docker-compose.yml" "${APP_DIR}/docker-compose.yml"
install -d -m 0755 "${APP_DIR}/caddy"
install -m 0644 "${tmp}/Caddyfile" "${APP_DIR}/caddy/Caddyfile"
rm -f "${APP_DIR}/Caddyfile" # old single-file location
rm -rf "${tmp}"

# Record the tag to run (compose reads IMAGE_TAG from .env).
previous="$(grep -E '^IMAGE_TAG=' .env | cut -d= -f2- || true)"
if grep -qE '^IMAGE_TAG=' .env; then
  sed -i -E "s/^IMAGE_TAG=.*/IMAGE_TAG=${SHA}/" .env
else
  printf '\nIMAGE_TAG=%s\n' "${SHA}" >>.env
fi

rollback() {
  log "deploy of ${SHA} failed; restoring ${previous:-nothing}"
  if [[ -n "${previous}" ]]; then
    sed -i -E "s/^IMAGE_TAG=.*/IMAGE_TAG=${previous}/" .env
    docker compose up -d api caddy || true
  fi
  exit 1
}

docker compose --profile migrate pull --quiet api migrate || rollback
log "running migrations"
docker compose --profile migrate run --rm migrate || rollback
log "starting containers"
docker compose up -d --remove-orphans api caddy || rollback

# Wait for the container's own HEALTHCHECK to report healthy.
for _ in $(seq 1 45); do
  state="$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q api)" 2>/dev/null || echo starting)"
  [[ "${state}" == "healthy" ]] && break
  sleep 2
done
[[ "${state}" == "healthy" ]] || { docker compose logs --tail 50 api | tee -a "${LOG}"; rollback; }

# Pick up Caddyfile changes without dropping connections (no-op if unchanged).
docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile >/dev/null 2>&1 ||
  log "caddy reload failed (continuing; caddy keeps its previous config)"

docker image prune -af --filter "until=168h" >/dev/null 2>&1 || true
log "deployed ${SHA} (previous: ${previous:-none})"
