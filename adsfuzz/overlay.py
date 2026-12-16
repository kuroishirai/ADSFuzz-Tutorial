"""Per-run overlays of ROS 2 packages (patched parameter files without touching /opt).

``build_overlay(work_dir, {pkg: {relative file: {key: value}}})`` creates, for
each package, a prefix ``work_dir/overlay/<pkg>`` that mirrors the installed
share directory with symlinks, except for the patched YAML files, and returns
the prefixes.  Putting them in front of ``AMENT_PREFIX_PATH`` makes
``$(find-pkg-share <pkg>)`` (used by Autoware's launch files) resolve to the
overlay, so only the processes of this run see the changed parameters.

Keys are dotted paths below ``ros__parameters`` (or from the top for plain
YAML such as sensor calibrations).  A unique *suffix* is enough
(``stop_margin`` instead of ``obstacle_stop.stop_planning.stop_margin``).  A
value ``("+", d)`` adds ``d`` to the current number.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml


def package_prefix(pkg: str, ament_prefix_path: Optional[str] = None) -> Optional[Path]:
    for p in (ament_prefix_path or os.environ.get("AMENT_PREFIX_PATH", "")).split(":"):
        if p and (Path(p) / "share/ament_index/resource_index/packages" / pkg).exists():
            return Path(p)
    return None


def _paths(d: Any, prefix: Tuple[str, ...] = ()):
    if isinstance(d, dict):
        for k, v in d.items():
            yield from _paths(v, prefix + (str(k),))
    else:
        yield prefix


def _resolve(doc: dict, key: str) -> Tuple[dict, str]:
    """Find the dict + leaf name for a dotted key (unique suffix match)."""
    roots = []
    if isinstance(doc, dict):
        for top, v in doc.items():
            if isinstance(v, dict) and "ros__parameters" in v:
                roots.append(v["ros__parameters"])
    if not roots:
        roots = [doc]
    want = tuple(key.split("."))
    hits = []
    for r in roots:
        for p in _paths(r):
            if p[-len(want):] == want:
                hits.append((r, p))
    if not hits:
        raise KeyError(f"{key!r} not found")
    if len({p for _, p in hits}) > 1:
        raise KeyError(f"{key!r} is ambiguous: {['.'.join(p) for _, p in hits[:4]]}")
    r, p = hits[0]
    d = r
    for k in p[:-1]:
        d = d[k]
    return d, p[-1]


def patch_yaml(text: str, patch: Dict[str, Any]) -> Tuple[str, List[str]]:
    doc = yaml.safe_load(text)
    log = []
    for key, val in patch.items():
        try:
            d, leaf = _resolve(doc, key)
        except KeyError as e:
            log.append(f"skip {e}")
            continue
        old = d[leaf]
        if isinstance(val, (list, tuple)) and len(val) == 2 and val[0] == "+":
            new = float(old) + float(val[1])
        elif isinstance(old, bool):
            new = bool(val)
        elif isinstance(old, int) and not isinstance(val, bool) and float(val).is_integer():
            new = int(val)
        else:
            new = val
        d[leaf] = new
        log.append(f"{key}: {old!r} -> {new!r}")
    return yaml.safe_dump(doc, sort_keys=False, default_flow_style=None), log


def _mirror(src: Path, dst: Path, keep_real: set) -> None:
    """Mirror directory ``src`` into ``dst``: real dirs on the way to patched files,
    symlinks for everything else."""
    dst.mkdir(parents=True, exist_ok=True)
    for entry in src.iterdir():
        target = dst / entry.name
        rel_hits = {k for k in keep_real if k == entry.name or k.startswith(entry.name + "/")}
        if entry.is_dir() and any(k.startswith(entry.name + "/") for k in rel_hits):
            _mirror(entry, target, {k[len(entry.name) + 1:] for k in rel_hits if "/" in k})
        elif entry.name in rel_hits:
            continue   # written by the caller
        elif not target.exists():
            os.symlink(entry, target)


def build_overlay(work_dir: Path, patches: Dict[str, Dict[str, Dict[str, Any]]],
                  ament_prefix_path: Optional[str] = None) -> Tuple[List[str], List[str]]:
    """Return (overlay prefixes, log lines)."""
    prefixes, log = [], []
    for pkg, files in patches.items():
        base = package_prefix(pkg, ament_prefix_path)
        if base is None:
            log.append(f"overlay: package {pkg} not found")
            continue
        share = base / "share" / pkg
        out = Path(work_dir) / "overlay" / pkg
        idx = out / "share/ament_index/resource_index/packages"
        idx.mkdir(parents=True, exist_ok=True)
        (idx / pkg).write_text("")
        _mirror(share, out / "share" / pkg, set(files))
        for rel, patch in files.items():
            src = share / rel
            if not src.exists():
                log.append(f"overlay: {pkg}/{rel} not found")
                continue
            text, lines = patch_yaml(src.read_text(), patch)
            (out / "share" / pkg / rel).write_text(text)
            log += [f"{pkg}/{rel}: {ln}" for ln in lines]
        prefixes.append(str(out))
    return prefixes, log
