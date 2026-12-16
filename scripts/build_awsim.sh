#!/usr/bin/env bash
# Build AWSIM v2.1.2 WITH the scenario_simulator_v2 connection scene, inside the GameCI
# Unity container (no Unity install on the host).  Output: $AWSIM_WORK/out/AWSIM-Demo/
#
# Unity license (Personal/Student, free) -- put these in ~/.config/adsfuzz/unity.env (chmod 600):
#   UNITY_EMAIL=...      UNITY_PASSWORD=...      (UNITY_SERIAL=...  only for paid Plus/Pro)
# Unity 6 Personal/Student licenses are account "entitlements": logging in is enough, and
# passing the Personal .ulf serial actually fails with "Code 20110 serial invalid".
# Then, in YOUR OWN terminal (so the password never appears anywhere else):
#   scripts/build_awsim.sh
set -euo pipefail
source "$(dirname "$0")/env.sh"

WORK="${AWSIM_WORK:-$ADSFUZZ_DATA/awsim_build}"
UNITY_IMAGE="${UNITY_IMAGE:-unityci/editor:ubuntu-6000.3.29f1-linux-il2cpp-4}"
AWSIM_TAG="${AWSIM_TAG:-v2.1.2}"
ADSFUZZ_SCRIPTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${UNITY_ENV_FILE:-$HOME/.config/adsfuzz/unity.env}"

if [ -f "$ENV_FILE" ]; then
  # shellcheck disable=SC1090
  set -a; source "$ENV_FILE"; set +a
fi
ULF_FILE="${UNITY_ULF:-$HOME/.config/adsfuzz/Unity_lic.ulf}"
ULF_MOUNT=()
if [ -f "$ULF_FILE" ]; then
  echo "[build_awsim] using license file $ULF_FILE"
  ULF_MOUNT=(-v "$ULF_FILE:/license/Unity_lic.ulf:ro")
fi
# The real serial lives (base64) in the .ulf's DeveloperData; SerialMasked ends in XXXX.
if [ -f "$ULF_FILE" ] && { [ -z "${UNITY_SERIAL:-}" ] || [[ "${UNITY_SERIAL}" == *XXXX ]]; }; then
  UNITY_SERIAL="$(grep -o 'DeveloperData Value="[^"]*"' "$ULF_FILE" | sed -E 's/.*Value="([^"]+)"/\1/' \
    | base64 -d 2>/dev/null | tr -d '\000-\037' | grep -oE '[A-Z0-9]{2}(-[A-Z0-9]{4}){5}' || true)"
  export UNITY_SERIAL
fi
for v in UNITY_EMAIL UNITY_PASSWORD; do
  if [ -z "${!v:-}" ]; then
    echo "[build_awsim] $v is not set (put it in $ENV_FILE, see docs/AWSIM.md)" >&2
    exit 1
  fi
done

mkdir -p "$WORK/logs" "$WORK/out"
cd "$WORK"

# 1) sources + Shinjuku 3D assets (CC BY-NC 4.0: research / non-commercial use only)
[ -d src ] || git clone -q --depth 1 -b "$AWSIM_TAG" https://github.com/autowarefoundation/AWSIM.git src
[ -f Shinjuku.unitypackage ] || curl -fL -o Shinjuku.unitypackage \
  https://github.com/autowarefoundation/AWSIM/releases/download/v2.0.0/Shinjuku.unitypackage

# 2) patches (idempotent)
#  a) build the SS2-connection scene instead of the stand-alone demo scene (HDRP player)
sed -i 's#ScenePath = "Assets/Awsim/Scenes/AutowareSimulationDemo.unity"#ScenePath = "Assets/Awsim/Scenes/IntegrateScenarioSimulatorDemo.unity"#' \
  src/Assets/Awsim/Scripts/Editor/Common/AwsimBuild.cs
#  b) let the ZeroMQ address be overridden per instance (parallel workers): AWSIM_SS2_ADDRESS
CLIENT=src/Assets/Awsim/Scripts/Usecase/ScenarioSimulatorConnection/ScenarioSimulatorClient.cs
if ! grep -q AWSIM_SS2_ADDRESS "$CLIENT"; then
  sed -i 's#responseSocket.Bind(_serverResponseAddress);#var adsfuzzAddr = System.Environment.GetEnvironmentVariable("AWSIM_SS2_ADDRESS"); if (!string.IsNullOrEmpty(adsfuzzAddr)) _serverResponseAddress = adsfuzzAddr; Debug.Log("[ZMQ] address: " + _serverResponseAddress); responseSocket.Bind(_serverResponseAddress);#' "$CLIENT"
fi
#  c) skip traffic lights that exist in the Lanelet2 map but not in the 3D scene. Upstream
#     throws KeyNotFoundException and aborts the whole update, leaving the remaining lights
#     dark (camera-based recognition then reports UNKNOWN and Autoware stops forever).
if ! grep -q "adsfuzz: skip unknown traffic light" "$CLIENT"; then
  sed -i 's#            trafficLights\[state.Id\].SetBulbData(bulb);#            if (!trafficLights.ContainsKey(state.Id)) continue;  // adsfuzz: skip unknown traffic light\n            trafficLights[state.Id].SetBulbData(bulb);#' "$CLIENT"
fi
grep -q "adsfuzz: skip unknown traffic light" "$CLIENT"
#  d) ego sensor rates in the SS2 scene: IMU 30 -> 100 Hz, vehicle velocity report 30 -> 60 Hz.
#     Autoware's EKF runs at 50 Hz; with 30 Hz twist input every few EKF cycles have no twist
#     measurement, ekf_localizer reports WARN, and Autoware flickers in and out of MRM.
EGO_PREFAB="src/Assets/Awsim/Scenes/IntegrateScenarioSimulatorDemo/Lexus RX450h 2015.prefab"
sed -i 's/^  _outputHz: 30$/  _outputHz: 100/; s/^  _publishHz: 30$/  _publishHz: 60/' "$EGO_PREFAB"
grep -q "^  _outputHz: 100$" "$EGO_PREFAB" && grep -q "^  _publishHz: 60$" "$EGO_PREFAB"
#  e) adsfuzz "environment" fuzz target: sun / fog / exposure from ADSFUZZ_* env vars
cp "$ADSFUZZ_SCRIPTS/awsim_patches/AdsfuzzEnvironment.cs" src/Assets/Awsim/Scripts/Common/
grep -q IntegrateScenarioSimulatorDemo.unity src/Assets/Awsim/Scripts/Editor/Common/AwsimBuild.cs
grep -q AWSIM_SS2_ADDRESS "$CLIENT"

# 3) activate -> import Shinjuku -> build (HDRP) -> return license, all inside the container
adsfuzz_gpu_args "$UNITY_IMAGE"
dk run --rm --label "$ADSFUZZ_LABEL" "${GPU_ARGS[@]}" \
  -e UNITY_EMAIL -e UNITY_PASSWORD -e UNITY_SERIAL "${ULF_MOUNT[@]}" \
  -v "$WORK:/work" -w /work/src "$UNITY_IMAGE" bash -c '
set -euo pipefail
U=/usr/bin/unity-editor   # GameCI wrapper: xvfb + EINTR fix around /opt/unity/Editor/Unity
command -v zip >/dev/null || (apt-get update -qq && apt-get install -y -qq zip >/dev/null)
echo "[build_awsim] activating Unity license"
RETURN_LICENSE=1
if [ -n "${UNITY_SERIAL:-}" ] && [[ "$UNITY_SERIAL" != *XXXX ]]; then
  # Personal/Student: real serial (decoded from the .ulf DeveloperData) + account login
  $U -nographics -quit -logFile /work/logs/activate.log \
     -serial "$UNITY_SERIAL" -username "$UNITY_EMAIL" -password "$UNITY_PASSWORD" || true
elif [ -f /license/Unity_lic.ulf ]; then
  # fallback: the .ulf issued by Unity Hub (machine-bound; may be rejected in a container)
  mkdir -p /root/.local/share/unity3d/Unity
  cp /license/Unity_lic.ulf /root/.local/share/unity3d/Unity/Unity_lic.ulf
  $U -nographics -quit -logFile /work/logs/activate.log -manualLicenseFile /license/Unity_lic.ulf || true
  RETURN_LICENSE=0
else
  $U -nographics -quit -logFile /work/logs/activate.log \
     -username "$UNITY_EMAIL" -password "$UNITY_PASSWORD" || true
fi
if grep -qE "No valid Unity Editor license|activation has failed|serial invalid" /work/logs/activate.log; then
  grep -iE "licens|error" /work/logs/activate.log | tail -20; exit 1
fi
if [ "$RETURN_LICENSE" = 1 ]; then
  trap "echo \"[build_awsim] returning license\"; $U -nographics -quit -logFile /work/logs/return.log -returnlicense -username \"\$UNITY_EMAIL\" -password \"\$UNITY_PASSWORD\" || true" EXIT
fi
if [ -z "$(find Assets/Awsim/Externals -mindepth 1 -not -name .gitkeep -print -quit 2>/dev/null)" ]; then
  echo "[build_awsim] importing Shinjuku.unitypackage (takes a while)"
  $U -nographics -quit -projectPath /work/src -logFile /work/logs/import.log \
     -importPackage /work/Shinjuku.unitypackage
fi
echo "[build_awsim] building HDRP player with the SS2 connection scene"
UNITY_EDITOR=$U BUILD_DIR=/work/out bash scripts/build.sh hdrp
chown -R '"$(id -u):$(id -g)"' /work/out /work/logs /work/src
'
echo "[build_awsim] done: $WORK/out/AWSIM-Demo/AWSIM-Demo.x86_64"
