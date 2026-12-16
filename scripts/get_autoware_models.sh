#!/usr/bin/env bash
# Download the Autoware 2.1.1 ML models (perception etc., ~1.8 GB) needed by the e2e
# simulator (AWSIM).  Same list as autoware/ansible/roles/artifacts (2.1.1), minus the
# optional diffusion_planner / VAD models.  Runs inside the container (no host deps).
set -euo pipefail
source "$(dirname "$0")/env.sh"
mkdir -p "$ADSFUZZ_DATA/autoware_data/ml_models"
dk run --rm --label "$ADSFUZZ_LABEL" -v "$ADSFUZZ_DATA/autoware_data:/data" --entrypoint bash "$ADSFUZZ_IMAGE" -c '
/opt/adsfuzz-venv/bin/pip install -q huggingface_hub && /opt/adsfuzz-venv/bin/python - <<PY
from huggingface_hub import snapshot_download
items = [("yabloc_pose_initializer","v1.0"),("bevfusion","v2.0"),("camera_streampetr","v1.0"),
         ("tensorrt_bevdet","v1.0"),("image_projection_based_fusion","v5.0"),
         ("lidar_apollo_instance_segmentation","v1.0"),("lidar_centerpoint","v4.1"),
         ("lidar_transfusion","v2.1"),("tensorrt_yolox","v1.0"),("traffic_light_classifier","v4.0"),
         ("traffic_light_fine_detector","v3.0"),("simpl_prediction","v0.1"),("ptv3","v0.1.1"),
         ("lidar_frnet","v2.0"),("calibration_status_classifier","v2.0")]
for repo, rev in items:
    snapshot_download("AutowareFoundation/" + repo, revision=rev, local_dir=f"/data/ml_models/{repo}")
    print("ok", repo, flush=True)
PY
chown -R '"$(id -u):$(id -g)"' /data'
