#!/usr/bin/env bash
# Build the ADSFuzz image (Autoware 2.1.1 + SS2 22.0.0 + bridge + Scenic).  ~10 min first time.
set -euo pipefail
source "$(dirname "$0")/env.sh"
cd "$ADSFUZZ_ROOT"
DOCKER_BUILDKIT=1 dk build --label "$ADSFUZZ_LABEL" -t "$ADSFUZZ_IMAGE" -f docker/Dockerfile "$@" .
