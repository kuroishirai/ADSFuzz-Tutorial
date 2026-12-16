#!/usr/bin/env bash
# Run the test suite (lite backend) inside the container:  scripts/run.sh scripts/test.sh
# ROS puts launch_testing pytest plugins on PYTHONPATH; they are irrelevant here.
set -euo pipefail
cd "$(dirname "$0")/.."
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 /opt/adsfuzz-venv/bin/python -m pytest -q tests "$@"
