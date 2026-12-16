#!/usr/bin/env bash
# Start (or attach to) a long-lived ADSFuzz container with GPU, repo + data mounted.
#   scripts/run.sh                 # interactive shell
#   scripts/run.sh adsfuzz fuzz ...  # run a command inside
# Env: NAME (container name), AWSIM_DIR (dir with an SS2-enabled AWSIM player), DISPLAY.
set -euo pipefail
source "$(dirname "$0")/env.sh"
NAME="${NAME:-adsfuzz-$(id -un)}"
mkdir -p "$ADSFUZZ_DATA/runs"
# A host-side `systemctl daemon-reload` can silently take the GPU away from running
# containers ("Failed to initialize NVML: Unknown Error"; AWSIM then finds no Vulkan device).
# Recreate the container in that case (all files live in bind mounts, nothing is lost).
if dk ps --format '{{.Names}}' | grep -qx "$NAME" && ! dk exec "$NAME" nvidia-smi -L >/dev/null 2>&1; then
  echo "[run.sh] container $NAME lost GPU access -> recreating it" >&2
  dk rm -f "$NAME" >/dev/null
fi
if ! dk ps --format '{{.Names}}' | grep -qx "$NAME"; then
  dk rm -f "$NAME" >/dev/null 2>&1 || true
  extra=()
  # AWSIM player built by scripts/build_awsim.sh (or AWSIM_DIR) -> /opt/awsim
  AWSIM_DIR="${AWSIM_DIR:-$ADSFUZZ_DATA/awsim_build/out}"
  [ -d "$AWSIM_DIR" ] && extra+=(-v "$AWSIM_DIR:/opt/awsim:ro")
  # Autoware ML models (scripts/get_autoware_models.sh); TensorRT engines are cached next to them
  [ -d "$ADSFUZZ_DATA/autoware_data" ] && extra+=(-v "$ADSFUZZ_DATA/autoware_data:/home/aw/autoware_data")
  [ -n "${DISPLAY:-}" ] && [ -d /tmp/.X11-unix ] && extra+=(-e DISPLAY -v /tmp/.X11-unix:/tmp/.X11-unix:ro)
  adsfuzz_gpu_args
  # rootless daemon: container root is already the host user -> no UID remap (HOST_UID=0)
  if adsfuzz_rootless; then uid=0; gid=0; else uid="$(id -u)"; gid="$(id -g)"; fi
  dk run -d --name "$NAME" --label "$ADSFUZZ_LABEL" \
    --init "${GPU_ARGS[@]}" --net host --ipc host --shm-size 8g --cap-add NET_ADMIN \
    -e HOST_UID="$uid" -e HOST_GID="$gid" \
    -v "$ADSFUZZ_ROOT:/workspace" -v "$ADSFUZZ_DATA:/data" \
    "${extra[@]}" "$ADSFUZZ_IMAGE" sleep infinity >/dev/null
  [ "$GPU_MANUAL" = 1 ] && adsfuzz_gpu_setup "$NAME"
  echo "[run.sh] started container $NAME" >&2
fi
# Use the code of this checkout (mounted at /workspace), not the copy baked into the image,
# so that edits take effect without rebuilding the image.
DEV=(-e PYTHONPATH=/workspace)
if [ $# -eq 0 ]; then
  exec env DOCKER_HOST="$ADSFUZZ_DOCKER_HOST" docker exec -it "${DEV[@]}" "$NAME" /usr/local/bin/adsfuzz-entrypoint.sh bash
else
  tty=(); [ -t 0 ] && tty=(-it)
  exec env DOCKER_HOST="$ADSFUZZ_DOCKER_HOST" docker exec "${tty[@]}" "${DEV[@]}" -w /workspace "$NAME" /usr/local/bin/adsfuzz-entrypoint.sh "$@"
fi
