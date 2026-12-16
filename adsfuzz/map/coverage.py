"""Which ego routes the point cloud map covers.

The Shinjuku point cloud (``pointcloud_map.pcd``) covers only part of the
lanelet map.  Where it has no points, Autoware's LiDAR localization (NDT) cannot
match: localization initialisation fails or the score drops and Autoware keeps
entering MRM.  With AWSIM (real NDT) the ego should therefore only use routes
that the point cloud covers.  SS2 + simple sensors fake localization, so there
every route works.

The result is cached next to the user's cache dir, keyed by the map files."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
from typing import List, Optional


def _cache_file(lanelet_path: str, pcd_path: str) -> Path:
    h = hashlib.sha1()
    for p in (lanelet_path, pcd_path):
        st = os.stat(p)
        h.update(f"{os.path.abspath(p)}:{st.st_size}:{int(st.st_mtime)}".encode())
    d = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "adsfuzz"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"pcd_coverage_{h.hexdigest()[:12]}.json"


def route_coverage(lanelet_path: Optional[str] = None, step: float = 5.0, radius: float = 10.0,
                   min_points: int = 250) -> List[float]:
    """Fraction of each ego route (sampled every ``step`` m) with at least
    ``min_points`` map points within ``radius`` m."""
    import numpy as np
    from scipy.spatial import cKDTree

    from ..scenic_ss2 import mapapi
    from .mutate import _pcd_dtype, _route_pose

    lanelet_path = lanelet_path or mapapi.default_map_path()
    pcd_path = os.path.join(os.path.dirname(lanelet_path), "pointcloud_map.pcd")
    if not os.path.exists(pcd_path):
        return []
    cf = _cache_file(lanelet_path, pcd_path)
    if cf.exists():
        return json.loads(cf.read_text())["coverage"]

    with open(pcd_path, "rb") as f:
        raw = f.read()
    end = raw.index(b"DATA binary\n") + len(b"DATA binary\n")
    lines = raw[:end].decode().splitlines()
    header = {ln.split()[0]: ln.split()[1:] for ln in lines if ln and not ln.startswith("#")}
    pts = np.frombuffer(raw[end:], dtype=_pcd_dtype(header))
    tree = cKDTree(np.stack([pts["x"], pts["y"]], 1))

    mapapi.set_map(lanelet_path)
    cov = []
    for r in mapapi.ego_routes():
        poly = list(r.poly)
        length = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(poly, poly[1:]))
        ss = [i * step for i in range(int(length // step) + 1)]
        ok = sum(1 for s in ss if len(tree.query_ball_point(_route_pose(poly, s)[:2], radius)) >= min_points)
        cov.append(round(ok / max(1, len(ss)), 3))
    cf.write_text(json.dumps({"lanelet": lanelet_path, "pcd": pcd_path, "coverage": cov}))
    return cov


def covered_routes(min_cov: float = 0.95, lanelet_path: Optional[str] = None) -> List[int]:
    """Indices of ego routes that the point cloud covers (all if there is no point cloud)."""
    from ..scenic_ss2 import mapapi

    cov = route_coverage(lanelet_path)
    if not cov:
        return list(range(len(mapapi.ego_routes())))
    return [i for i, c in enumerate(cov) if c >= min_cov]
