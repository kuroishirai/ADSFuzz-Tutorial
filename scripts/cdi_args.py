#!/usr/bin/env python3
"""Turn /etc/cdi/nvidia.yaml into plain `docker run` arguments (see adsfuzz_gpu_args in env.sh).

    cdi_args.py args    # NUL-separated: --device X ... -v host:ctr:ro ... -e K=V ...
    cdi_args.py setup   # shell script (run as root in the container): symlinks + ldconfig
"""
import sys

import yaml

SPEC = "/etc/cdi/nvidia.yaml"
s = yaml.safe_load(open(SPEC))
edits = [s.get("containerEdits", {})]
edits += [d["containerEdits"] for d in s["devices"] if d["name"] == "all"]

if sys.argv[1] == "args":
    out = []
    for e in edits:
        for n in e.get("deviceNodes", []):
            out += ["--device", n["path"]]
        for m in e.get("mounts", []):
            out += ["-v", f"{m['hostPath']}:{m['containerPath']}:ro"]
        for kv in e.get("env", []):
            if not kv.startswith("NVIDIA_VISIBLE_DEVICES"):
                out += ["-e", kv]
    sys.stdout.write("\0".join(out) + "\0")
else:
    print("set -e")
    for e in edits:
        for h in e.get("hooks", []):
            a = h["args"]
            if a[1] == "create-symlinks":
                for i, x in enumerate(a):
                    if x == "--link":
                        target, link = a[i + 1].split("::")
                        print(f"mkdir -p \"$(dirname '{link}')\"; ln -sfn '{target}' '{link}'")
    print("ldconfig")
