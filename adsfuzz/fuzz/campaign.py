"""Fuzzing campaign: strategy <-> parallel executors <-> oracles <-> triage.

Output layout (``out_dir``)::

    campaign.json            configuration used
    results.jsonl            one line per executed test case (summary)
    failures/<sig>/          first test case per unique failure signature
        case.json result.json trace.json.gz [scenario.scenic]
    failures/index.json      signature -> {count, first_id, kinds}
    stats.json               progress counters (updated continuously)
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..runner import BackendConfig, RunResult, run_case, save_result
from .strategies import STRATEGIES, Individual


@dataclass
class CampaignConfig:
    scenario: Optional[str] = None       # parameter fuzzing target (.scenic)
    mode: str = "param"                  # param | structural
    strategy: str = "ga"
    budget_runs: int = 100
    budget_time_s: float = 0.0           # 0 = unlimited
    workers: int = 1
    seed: int = 0
    out_dir: str = "runs/campaign"
    space_file: Optional[str] = None
    strategy_args: Dict[str, Any] = field(default_factory=dict)
    oracle: Dict[str, Any] = field(default_factory=dict)
    save_all: bool = False
    vary_scenic_seed: bool = True        # also fuzz the Scenic RNG seed
    seeds_file: Optional[str] = None     # jsonl of initial params/genomes
    targets: List[str] = field(default_factory=list)   # fuzz targets (mode "targets")
    target_options: Dict[str, Dict[str, Any]] = field(default_factory=dict)


def _sig_hash(sigs) -> str:
    return hashlib.sha1("\n".join(sorted(sigs)).encode()).hexdigest()[:12]


def _keep_stack_logs(slot: int, dest: Path) -> None:
    """Copy the worker's Autoware/AWSIM text logs next to a new failure.

    Fuzz runs log to /tmp/adsfuzz_w<slot>/ (see bridge/stack.py), which the next run on
    that slot overwrites; _record runs before the slot is reused, so the logs still
    belong to this run.  Videos are skipped (large).  Only called for the ss2 backend (SS2 / AWSIM)."""
    src = Path(f"/tmp/adsfuzz_w{slot}")
    logs = sorted(src.glob("*.log")) if src.is_dir() else []
    if not logs:
        return
    dest.mkdir(parents=True, exist_ok=True)
    for f in logs:
        try:
            shutil.copy2(f, dest / f.name)
        except OSError:
            pass


def _worker(case, backend, worker_id, oracle_cfg, run_dir):
    res = run_case(case, backend, worker_id=worker_id, oracle_cfg=oracle_cfg,
                   out_dir=Path(run_dir) if run_dir else None, keep_trace=True)
    return res


class Campaign:
    def _set_aside_previous(self) -> None:
        """Reusing an --out directory: move the earlier campaign's files into old_<time>/ so the
        new results are not mixed into them (nothing is deleted)."""
        names = ["results.jsonl", "stats.json", "campaign.json", "failures", "generated"]
        found = [n for n in names if (self.out / n).exists()]
        if not found or "results.jsonl" not in found:
            return
        stamp = time.strftime("%Y%m%d-%H%M%S",
                              time.localtime((self.out / "results.jsonl").stat().st_mtime))
        dest = self.out / f"old_{stamp}"
        dest.mkdir(parents=True, exist_ok=True)
        for n in found:
            (self.out / n).rename(dest / n)
        print(f"[adsfuzz] {self.out} に前回の結果があったので {dest} に移しました", flush=True)

    def __init__(self, cfg: CampaignConfig, backend: BackendConfig):
        self.cfg, self.backend = cfg, backend
        self.out = Path(cfg.out_dir)
        self._set_aside_previous()
        (self.out / "failures").mkdir(parents=True, exist_ok=True)
        if cfg.targets:
            from .targets import CompositeSpace, make_targets

            cfg.mode = "targets"
            self.space = CompositeSpace(make_targets(cfg.targets, cfg.target_options,
                                                     scenario=cfg.scenario, space_file=cfg.space_file))
            self.target_names = list(self.space.targets)
            if not cfg.scenario and not any(t.generates_scenario for t in self.space.targets.values()):
                raise ValueError(
                    f"targets {self.target_names} only change an existing scenario: give --scenario "
                    "S.scenic, or add a scenario-generating target (ego / actors / signals)")
        elif cfg.mode == "structural":
            from .generator import GenomeSpace

            self.space = GenomeSpace()
        else:
            from .space import SearchSpace

            assert cfg.scenario, "param mode needs --scenario"
            self.space = SearchSpace.for_scenario(cfg.scenario, cfg.space_file)
        seeds = []
        if cfg.seeds_file:
            for line in Path(cfg.seeds_file).read_text().splitlines():
                if line.strip():
                    d = json.loads(line)
                    seeds.append(d.get("genome") or d.get("params") or d)
        self.strategy = STRATEGIES[cfg.strategy](self.space, seed=cfg.seed, seeds=seeds,
                                                 **cfg.strategy_args)
        self.failure_index: Dict[str, dict] = {}
        self.stats = {"runs": 0, "ok": 0, "rejected": 0, "error": 0, "failing_runs": 0,
                      "unique_failures": 0, "best_fitness": None, "kinds": {}}
        self.t0 = time.time()
        self._counter = 0
        (self.out / "campaign.json").write_text(json.dumps(
            {"campaign": asdict(cfg), "backend": asdict(backend),
             "space": getattr(self.space, "describe", lambda: "genome")()}, indent=2, default=str,
            ensure_ascii=False))

    # --------------------------------------------------------------
    def _to_case(self, ind: Individual) -> dict:
        self._counter += 1
        cid = f"{self._counter:06d}"
        seed = self.strategy.rng.randrange(2**31) if self.cfg.vary_scenic_seed else self.cfg.seed
        if self.cfg.mode == "targets":
            case = {"id": cid, "scenario": self.cfg.scenario, "targets": ind.x, "seed": seed,
                    "origin": ind.origin}
            if self.cfg.space_file:
                case["space_file"] = self.cfg.space_file
            if self.cfg.target_options:
                case["target_options"] = self.cfg.target_options
            return case
        if self.cfg.mode == "structural":
            from .generator import to_scenic

            gen_dir = self.out / "generated"
            gen_dir.mkdir(exist_ok=True)
            return {"id": cid, "scenario": str(gen_dir / f"{cid}.scenic"), "genome": ind.x,
                    "source": to_scenic(ind.x), "params": {}, "seed": seed, "origin": ind.origin}
        return {"id": cid, "scenario": self.cfg.scenario, "params": ind.x, "seed": seed,
                "origin": ind.origin}

    def _budget_left(self) -> bool:
        if self.cfg.budget_runs and self.stats["runs"] >= self.cfg.budget_runs:
            return False
        if self.cfg.budget_time_s and time.time() - self.t0 > self.cfg.budget_time_s:
            return False
        return True

    def _record(self, ind: Individual, res: RunResult, slot: Optional[int] = None) -> None:
        st = self.stats
        st["runs"] += 1
        st[res.status] = st.get(res.status, 0) + 1
        sigs = ()
        if res.verdict is not None:
            ind.fitness = res.verdict.fitness
            sigs = tuple(sorted({v.signature() for v in res.verdict.violations
                                 if v.kind != "goal_not_reached"}))
            ind.signatures = sigs
            if st["best_fitness"] is None or ind.fitness > st["best_fitness"]:
                st["best_fitness"] = ind.fitness
            for v in res.verdict.violations:
                st["kinds"][v.kind] = st["kinds"].get(v.kind, 0) + 1
        else:
            ind.fitness = -1.0  # rejected / crashed inputs are unattractive
        line = {"t": round(time.time() - self.t0, 1), "origin": ind.origin, **res.summary(),
                "x": ind.x}
        with open(self.out / "results.jsonl", "a") as f:
            f.write(json.dumps(line, default=str, ensure_ascii=False) + "\n")
        if sigs:
            st["failing_runs"] += 1
            h = _sig_hash(sigs)
            entry = self.failure_index.get(h)
            if entry is None:
                self.failure_index[h] = {"count": 1, "first_id": res.case["id"],
                                         "signatures": list(sigs),
                                         "fitness": ind.fitness, "found_at_s": line["t"],
                                         "changes": list(res.changes) + list(res.notes)}
                st["unique_failures"] = len(self.failure_index)
                save_result(res, self.out / "failures" / h)
                if slot is not None and getattr(self.backend, "kind", "") == "ss2":
                    _keep_stack_logs(slot, self.out / "failures" / h / "stack_logs")
                print(f"[adsfuzz] NEW failure {h}: {list(sigs)} (run {res.case['id']})", flush=True)
                from ..runner import short_changes, summarize_x

                chosen = summarize_x(ind.x if isinstance(ind.x, dict) else {})
                if chosen:
                    print(f"            選んだもの: {chosen}", flush=True)
                ch = list(res.changes) + list(res.notes)
                if ch:
                    print(f"            変えた値: {short_changes(ch)}", flush=True)
            else:
                entry["count"] += 1
            (self.out / "failures" / "index.json").write_text(
                json.dumps(self.failure_index, indent=2))
        elif self.cfg.save_all:
            save_result(res, self.out / "all" / res.case["id"])
        st["elapsed_s"] = round(time.time() - self.t0, 1)
        (self.out / "stats.json").write_text(json.dumps(st, indent=2))

    # --------------------------------------------------------------
    def run(self) -> dict:
        W = max(1, self.cfg.workers)
        free_slots = list(range(W))
        pending = {}
        with ProcessPoolExecutor(max_workers=W) as ex:
            while self._budget_left() or pending:
                while free_slots and self._budget_left() and \
                        self.stats["runs"] + len(pending) < (self.cfg.budget_runs or 1 << 62):
                    ind = self.strategy.ask(1)[0]
                    case = self._to_case(ind)
                    slot = free_slots.pop()
                    fut = ex.submit(_worker, case, self.backend, slot, self.cfg.oracle, None)
                    pending[fut] = (ind, slot)
                if not pending:
                    break
                done, _ = wait(list(pending), return_when=FIRST_COMPLETED)
                told = []
                for fut in done:
                    ind, slot = pending.pop(fut)
                    free_slots.append(slot)
                    try:
                        res = fut.result()
                    except Exception as e:  # noqa: BLE001
                        res = RunResult({"id": "?"}, "error", error=repr(e))
                    self._record(ind, res, slot)
                    told.append(ind)
                    s = self.stats
                    print(f"[adsfuzz] run {s['runs']:5d} {res.status:8s} "
                          f"fit={ind.fitness:6.2f} uniq={s['unique_failures']} "
                          f"best={s['best_fitness'] or 0:.2f} {res.wall_s:5.1f}s "
                          f"kinds={','.join(v.kind for v in (res.verdict.violations if res.verdict else []))}",
                          flush=True)
                self.strategy.tell(told)
        return self.stats
