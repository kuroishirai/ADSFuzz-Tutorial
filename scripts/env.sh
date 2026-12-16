#!/usr/bin/env bash
# source scripts/env.sh  -- docker helpers for ADSFuzz.
# Default daemon: the user's ROOTLESS docker if it is running (images then live in the user's
# own data-root, not in the shared /var/lib/docker); otherwise the system daemon.
# Override with ADSFUZZ_DOCKER_HOST=unix:///var/run/docker.sock (or any other socket).
_rootless_sock="/run/user/$(id -u)/docker.sock"
if [ -z "${ADSFUZZ_DOCKER_HOST:-}" ]; then
  if [ -S "$_rootless_sock" ]; then ADSFUZZ_DOCKER_HOST="unix://$_rootless_sock"
  else ADSFUZZ_DOCKER_HOST="unix:///var/run/docker.sock"; fi
fi
export ADSFUZZ_DOCKER_HOST
export ADSFUZZ_LABEL="project=adsfuzz"
export ADSFUZZ_IMAGE="${ADSFUZZ_IMAGE:-adsfuzz/adsfuzz:latest}"
export ADSFUZZ_DATA="${ADSFUZZ_DATA:-/mnt/hdd8t/shirai/adsfuzz}"   # big outputs (runs, rosbags)
export ADSFUZZ_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
dk() { DOCKER_HOST="$ADSFUZZ_DOCKER_HOST" docker "$@"; }
dk-mine() { dk ps -a --filter "label=$ADSFUZZ_LABEL" "$@"; }
dk-imgs() { dk images --filter "label=$ADSFUZZ_LABEL" "$@"; }

# Rootless daemon?  Then container root == the host user, so processes run as root inside
# (files written to bind mounts belong to the host user without any UID remap).
adsfuzz_rootless() { dk info --format '{{.SecurityOptions}}' 2>/dev/null | grep -q rootless; }

# GPU arguments for `docker run`, in the array GPU_ARGS.
#  1. --device nvidia.com/gpu=all   (CDI; needs /etc/cdi/nvidia.yaml known to the daemon)
#  2. the same devices/mounts copied from /etc/cdi/nvidia.yaml by hand (a daemon started before
#     the spec existed cannot resolve CDI names until it is restarted)
#  3. --gpus all                    (system daemon with the nvidia runtime)
# GPU_MANUAL=1 in case 2: call adsfuzz_gpu_setup <container> after starting it.
adsfuzz_gpu_args() {
  GPU_ARGS=(); GPU_MANUAL=0
  local img="${1:-$ADSFUZZ_IMAGE}"
  if dk run --rm --device nvidia.com/gpu=all --entrypoint true "$img" >/dev/null 2>&1; then
    GPU_ARGS=(--device nvidia.com/gpu=all)
  elif [ -f /etc/cdi/nvidia.yaml ]; then
    mapfile -d '' -t GPU_ARGS < <(python3 "$ADSFUZZ_ROOT/scripts/cdi_args.py" args)
    GPU_MANUAL=1
  else
    GPU_ARGS=(--gpus all)
  fi
}
adsfuzz_gpu_setup() {  # symlinks + ldconfig that the CDI hooks would have done
  python3 "$ADSFUZZ_ROOT/scripts/cdi_args.py" setup | dk exec -i -u 0 "$1" bash -s
}
