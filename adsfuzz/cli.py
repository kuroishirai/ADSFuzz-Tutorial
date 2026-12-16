"""adsfuzz command line.

  adsfuzz run      SCENARIO [-p name=value ...] [--seed N]        one run, print verdict
  adsfuzz fuzz     --scenario S | --structural | --targets T,...  fuzzing campaign
  adsfuzz targets  [NAME ...]                                     list fuzz targets (slide mapping)
  adsfuzz sample   --targets T,... [--seed N]                     sample + show one test case
  adsfuzz replay   path/to/case.json                              re-execute a stored case
  adsfuzz space    SCENARIO                                       show the search space
  adsfuzz gen      [--seed N]                                     print a generated Scenic program
  adsfuzz report   OUT_DIR                                        summarise a campaign
  adsfuzz map-info                                                map statistics / route catalogue
  adsfuzz plot     RUN_DIR [...]                                  trajectories + speeds -> trajectory.png
  adsfuzz animate  RUN_DIR [...]                                  top-down animation -> topdown.mp4

Backend selection: ``--backend lite|ss2`` or ``--config configs/<x>.yaml``.
"""
from __future__ import annotations

import argparse
import ast
import json
import random
import sys
from dataclasses import fields
from pathlib import Path

import yaml

from .runner import BackendConfig, run_case


def _parse_kv(items):
    out = {}
    for it in items or []:
        k, v = it.split("=", 1)
        try:
            out[k] = ast.literal_eval(v)
        except (ValueError, SyntaxError):
            out[k] = v
    return out


def _load_config(path):
    if not path:
        return {}
    return yaml.safe_load(Path(path).read_text()) or {}


def _backend(args, conf) -> BackendConfig:
    b = dict(conf.get("backend", {}))
    if getattr(args, "backend", None):
        b["kind"] = args.backend
    if getattr(args, "map", None):
        b["lanelet2_map"] = args.map
    names = {f.name for f in fields(BackendConfig)}
    return BackendConfig(**{k: v for k, v in b.items() if k in names})


def cmd_run(args):
    conf = _load_config(args.config)
    case = {"id": "manual", "scenario": args.scenario, "params": _parse_kv(args.param),
            "seed": args.seed}
    backend = _backend(args, conf)
    if args.video and backend.kind == "ss2" and backend.stack.get("sensor_sim") == "awsim":
        backend.stack = {**backend.stack, "record_camera": True}
    res = run_case(case, backend, out_dir=Path(args.out) if args.out else None,
                   oracle_cfg=conf.get("oracle"))
    # changes / notes are already in the JSON ("changes", "notes"); no second copy on stderr
    print(json.dumps(res.summary(), indent=2, default=str, ensure_ascii=False))
    if args.video and args.out and res.trace is not None:
        from .animate import animate_run

        print(f"[adsfuzz] top-down video: {animate_run(args.out)}", file=sys.stderr)
        cam = Path(args.out) / "camera.mp4"
        if cam.exists():
            print(f"[adsfuzz] camera video:   {cam}", file=sys.stderr)
    return 0 if res.status == "ok" else 1


def cmd_replay(args):
    conf = _load_config(args.config)
    case = json.loads(Path(args.case).read_text())
    backend = _backend(args, conf)
    if args.video and backend.kind == "ss2" and backend.stack.get("sensor_sim") == "awsim":
        backend.stack = {**backend.stack, "record_camera": True}
    res = run_case(case, backend, out_dir=Path(args.out) if args.out else None,
                   oracle_cfg=conf.get("oracle"))
    # changes / notes are already in the JSON ("changes", "notes"); no second copy on stderr
    print(json.dumps(res.summary(), indent=2, default=str, ensure_ascii=False))
    if args.video and args.out and res.trace is not None:
        from .animate import animate_run

        print(f"[adsfuzz] top-down video: {animate_run(args.out)}", file=sys.stderr)
        cam = Path(args.out) / "camera.mp4"
        if cam.exists():
            print(f"[adsfuzz] camera video:   {cam}", file=sys.stderr)
    return 0


def cmd_fuzz(args):
    from .fuzz.campaign import Campaign, CampaignConfig

    conf = _load_config(args.config)
    c = dict(conf.get("campaign", {}))
    overrides = {"scenario": args.scenario, "strategy": args.strategy, "budget_runs": args.runs,
                 "budget_time_s": args.time, "workers": args.workers, "seed": args.seed,
                 "out_dir": args.out, "space_file": args.space}
    c.update({k: v for k, v in overrides.items() if v is not None})
    if args.structural:
        c["mode"] = "structural"
    if args.targets:
        c["targets"] = [t.strip() for t in args.targets.split(",") if t.strip()]
    c.setdefault("oracle", conf.get("oracle", {}))
    names = {f.name for f in fields(CampaignConfig)}
    cfg = CampaignConfig(**{k: v for k, v in c.items() if k in names})
    stats = Campaign(cfg, _backend(args, conf)).run()
    print(json.dumps(stats, indent=2))
    return 0


def cmd_targets(args):
    from .fuzz.targets import GROUPS, TARGETS

    names = args.names or list(TARGETS)
    for n in names:
        T = TARGETS[n]
        print(f"{n:12s} {T.title}")
        print(f"{'':12s} slides: {T.slides}   backends: {', '.join(T.backends)}")
        if args.verbose:
            kw = {"scenario": args.scenario} if n == "params" else {}
            try:
                d = T(**kw).describe()
                print(yaml.safe_dump({k: v for k, v in d.items() if k not in ("name", "title", "slides", "backends")},
                                     sort_keys=False, allow_unicode=True))
            except Exception as e:  # noqa: BLE001
                print(f"{'':12s} ({e})")
    print("\ngroups: " + "; ".join(f"{g} = {','.join(v)}" for g, v in GROUPS.items()))
    return 0


def cmd_sample(args):
    from .fuzz.targets import CompositeSpace, build_plan, make_targets

    names = [t.strip() for t in args.targets.split(",") if t.strip()]
    sp = CompositeSpace(make_targets(names, scenario=args.scenario))
    x = sp.sample(random.Random(args.seed))
    case = {"id": "sample", "scenario": args.scenario, "targets": x, "seed": args.seed}
    print(json.dumps(case, indent=1, default=str))
    plan = build_plan(case, args.backend or "ss2", sensor_sim=args.sensor_sim)
    print("# --- run plan ---")
    print(json.dumps({"seed": plan.seed, "scenic_params": plan.scenic_params, "runtime": plan.runtime,
                      "stack": plan.stack, "overlay": plan.overlay, "lite_ads": plan.lite_ads,
                      "notes": plan.notes}, indent=1, default=str))
    if plan.source and args.show_scenic:
        print("# --- generated Scenic ---")
        print(plan.source)
    return 0


def cmd_space(args):
    from .fuzz.space import SearchSpace

    sp = SearchSpace.for_scenario(args.scenario, args.space)
    print(yaml.safe_dump({"params": {s["name"]: {k: v for k, v in s.items() if k != "name" and v not in (None, [])}
                                     for s in sp.describe()}, "fixed": sp.fixed}, sort_keys=False))
    return 0


def cmd_gen(args):
    from .fuzz.generator import GenomeSpace, to_scenic

    g = GenomeSpace().sample(random.Random(args.seed))
    print(to_scenic(g))
    return 0


def cmd_report(args):
    out = Path(args.out_dir)
    stats = json.loads((out / "stats.json").read_text())
    idx = json.loads((out / "failures" / "index.json").read_text()) if (out / "failures" / "index.json").exists() else {}
    print(json.dumps(stats, indent=2))
    if args.all and (out / "results.jsonl").exists():
        from .runner import short_changes, summarize_x

        print(f"\n{'run':6s} {'status':8s} {'fit':>6s}  violations / changed values")
        for line in (out / "results.jsonl").read_text().splitlines():
            r = json.loads(line)
            kinds = ",".join(sorted({v["kind"] for v in r.get("violations", [])})) or "-"
            print(f"{r.get('id', ''):6s} {r.get('status', ''):8s} {r.get('fitness', 0):6.2f}  {kinds}")
            ch = r.get("changes", []) + r.get("notes", [])
            chosen = summarize_x(r.get("x") or {})
            if chosen:
                print(f"{'':24s}{chosen}")
            if args.verbose:
                for c in ch:
                    print(f"{'':24s}{c}")
            elif ch:
                print(f"{'':24s}{short_changes(ch)}")
    print(f"\n{'signature hash':14s} {'count':>5s} {'found@s':>8s}  violations")
    for h, e in sorted(idx.items(), key=lambda kv: kv[1]["found_at_s"]):
        print(f"{h:14s} {e['count']:5d} {e['found_at_s']:8.1f}  {'; '.join(e['signatures'])}")
        changes = e.get("changes")
        if changes is None:   # campaigns from before the "changes" field: read the saved result
            r = out / "failures" / h / "result.json"
            d = json.loads(r.read_text()) if r.exists() else {}
            changes = d.get("changes", []) + d.get("notes", [])
        if args.verbose:
            for c in changes:
                print(f"{'':30s}  {c}")
        elif changes:
            from .runner import short_changes

            print(f"{'':30s}  {short_changes(changes)}")
    return 0


def cmd_plot(args):
    from .plot import plot_run

    dirs = [d for d in args.run_dirs if (Path(d) / "trace.json.gz").exists()]
    for d in dirs:
        print(plot_run(d, args.out if len(dirs) == 1 else None))
    if not dirs:
        print("no run directory with trace.json.gz given", file=sys.stderr)
        return 1
    return 0


def cmd_animate(args):
    from .animate import animate_run

    for d in args.run_dirs:
        if (Path(d) / "trace.json.gz").exists():
            print(animate_run(d, args.out if len(args.run_dirs) == 1 else None, speedup=args.speedup))
    return 0


def cmd_map_info(args):
    from .scenic_ss2 import mapapi

    if args.map:
        mapapi.set_map(args.map)
    m = mapapi.get_map()
    print(json.dumps(m.describe(), indent=2))
    rs = mapapi.ego_routes()
    for kind in ("crossing", "crosswalk", "adjacent"):
        print(f"routes with {kind}: {len(mapapi.routes_with(kind))}/{len(rs)}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="adsfuzz", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--config", help="YAML config (backend/campaign/oracle sections)")
        p.add_argument("--backend", choices=["lite", "ss2"])
        p.add_argument("--map", help="lanelet2_map.osm (default: $ADSFUZZ_LANELET2_MAP)")

    p = sub.add_parser("run"); common(p)
    p.add_argument("scenario"); p.add_argument("-p", "--param", action="append")
    p.add_argument("--seed", type=int, default=0); p.add_argument("--out")
    p.add_argument("--video", action="store_true",
                   help="also write topdown.mp4 (and camera.mp4 with AWSIM) into --out")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("replay"); common(p)
    p.add_argument("case"); p.add_argument("--out")
    p.add_argument("--video", action="store_true",
                   help="also write topdown.mp4 (and camera.mp4 with AWSIM) into --out")
    p.set_defaults(fn=cmd_replay)

    p = sub.add_parser("fuzz"); common(p)
    p.add_argument("--scenario"); p.add_argument("--structural", action="store_true")
    p.add_argument("--targets", help="comma-separated fuzz targets / groups (see `adsfuzz targets`)")
    p.add_argument("--strategy", choices=["random", "ga", "mutation"])
    p.add_argument("--runs", type=int); p.add_argument("--time", type=float)
    p.add_argument("--workers", type=int); p.add_argument("--seed", type=int)
    p.add_argument("--space"); p.add_argument("--out")
    p.set_defaults(fn=cmd_fuzz)

    p = sub.add_parser("targets"); p.add_argument("names", nargs="*")
    p.add_argument("-v", "--verbose", action="store_true"); p.add_argument("--scenario")
    p.set_defaults(fn=cmd_targets)
    p = sub.add_parser("sample"); p.add_argument("--targets", required=True)
    p.add_argument("--scenario"); p.add_argument("--seed", type=int, default=0)
    p.add_argument("--backend", choices=["lite", "ss2"]); p.add_argument("--sensor-sim", default="simple")
    p.add_argument("--show-scenic", action="store_true"); p.set_defaults(fn=cmd_sample)
    p = sub.add_parser("space"); p.add_argument("scenario"); p.add_argument("--space")
    p.set_defaults(fn=cmd_space)
    p = sub.add_parser("gen"); p.add_argument("--seed", type=int, default=0); p.set_defaults(fn=cmd_gen)
    p = sub.add_parser("report"); p.add_argument("out_dir")
    p.add_argument("-v", "--verbose", action="store_true", help="list every changed value")
    p.add_argument("-a", "--all", action="store_true", help="also list every run, not only the failures")
    p.set_defaults(fn=cmd_report)
    p = sub.add_parser("map-info"); p.add_argument("--map"); p.set_defaults(fn=cmd_map_info)
    p = sub.add_parser("plot"); p.add_argument("run_dirs", nargs="+"); p.add_argument("--out")
    p.set_defaults(fn=cmd_plot)
    p = sub.add_parser("animate"); p.add_argument("run_dirs", nargs="+"); p.add_argument("--out")
    p.add_argument("--speedup", type=float, default=1.0, help="playback speed (2 = twice as fast)")
    p.set_defaults(fn=cmd_animate)

    args = ap.parse_args(argv)
    sys.exit(args.fn(args))


if __name__ == "__main__":
    main()
