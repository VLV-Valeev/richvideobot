#!/usr/bin/env bash
set -euo pipefail

fail() { printf '%s\n' "$*" >&2; exit 1; }
usage() { printf '%s\n' 'Usage: sudo ./install.sh [--cloud] | ./install.sh --check'; }
case "${1:-}" in
  --help|-h) usage; exit 0 ;;
  ''|--cloud|--check) [[ $# -le 1 ]] || { usage >&2; exit 2; } ;;
  *) usage >&2; exit 2 ;;
esac

[[ $(uname -m) == x86_64 ]] || fail 'Unsupported architecture: x86_64 is required.'
[[ -r /etc/os-release ]] || fail 'Cannot identify this operating system.'
# shellcheck disable=SC1091
. /etc/os-release
[[ ${ID:-} == ubuntu ]] || fail 'Unsupported OS: use Ubuntu 24.04 or 26.04 LTS.'
case ${VERSION_ID:-} in
  24.04|26.04) ;;
  *) fail 'Unsupported Ubuntu release: use 24.04 or 26.04 LTS.' ;;
esac
[[ $(dpkg --print-architecture) == amd64 ]] || fail 'An amd64 Ubuntu userspace is required.'
[[ $(< /proc/1/comm) == systemd ]] || fail 'A booted systemd host is required (not a container or chroot).'
if [[ ${1:-} == --check ]]; then
    printf 'Host preflight passed: Ubuntu %s amd64 with systemd. No changes made.\n' "$VERSION_ID"
    exit 0
fi
(( EUID == 0 )) || fail 'Run via sudo from an interactive SSH terminal.'
[[ -t 0 && -t 1 && -t 2 ]] || fail 'An interactive SSH terminal is required; do not pipe input to setup.'
if systemctl is-active --quiet videobot1.service || systemctl is-enabled --quiet videobot1.service 2>/dev/null; then
    fail 'A native videobot1 service is active or enabled. Migrate it separately before installing.'
fi
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
[[ -f Dockerfile && -f run_local.py && -f src/videobot1/__main__.py ]] || fail 'Run from a complete clone.'

mode=${1:-}
name=videobot1
volume=videobot1-state
image=videobot1-public:local
label=org.videobot1.release-state
configure=configure
start=run
if [[ $mode == --cloud ]]; then configure=configure-cloud; start=run-cloud; fi

exec 9>/run/lock/videobot1-public-install.lock
flock -n 9 || fail 'Another videobot1 installer is running.'
if ! command -v docker >/dev/null; then
    apt-get update
    apt-get install -y --no-install-recommends ca-certificates docker.io docker-buildx
fi
# Deliberately target only the local, system-managed Docker daemon.
unset DOCKER_CONTEXT DOCKER_HOST DOCKER_TLS_VERIFY DOCKER_CERT_PATH
systemctl enable --now docker.service
docker_local() { docker --host unix:///var/run/docker.sock "$@"; }
docker_local info >/dev/null
if docker_local container inspect "$name" >/dev/null 2>&1; then
    fail 'Container videobot1 already exists. It was not replaced; see README for upgrades.'
fi
if ! docker_local volume inspect "$volume" >/dev/null 2>&1; then
    docker_local volume create --driver local --label "$label=1" "$volume" >/dev/null
fi
[[ $(docker_local volume inspect --format '{{.Driver}}:{{index .Labels "org.videobot1.release-state"}}' "$volume") == local:1 ]] ||
    fail 'Volume videobot1-state is not owned by this installer; refusing to mount it.'

docker_local build --pull --platform linux/amd64 --tag "$image" .
common=(--init --cap-drop ALL --security-opt no-new-privileges --read-only
        --mount "type=volume,source=$volume,target=/state")
docker_local run --rm -it --network none "${common[@]}" "$image" "$configure"
if [[ $mode != --cloud ]]; then
    docker_local run --rm --network bridge "${common[@]}" "$image" logout-cloud
fi
docker_local run --detach --name "$name" --restart unless-stopped --network bridge \
    --log-driver local --stop-timeout 20 "${common[@]}" "$image" "$start" >/dev/null
[[ $(docker_local inspect --format '{{.State.Running}}' "$name") == true ]] ||
    fail 'Container exited; inspect it with sudo docker logs videobot1.'
printf '%s\n' 'Container started. Send /start in the bot’s private Telegram chat to verify it.'
