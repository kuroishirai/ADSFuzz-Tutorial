"""Search strategies (ask/tell).  They work on any *space* exposing
``sample(rng) / mutate(x, rng) / crossover(a, b, rng)``: the parameter
``SearchSpace`` (parameter fuzzing) and the ``GenomeSpace`` (structural fuzzing).

* random  : uniform sampling (baseline; == Scenic's own sampling, VerifAI "random")
* ga      : steady-state genetic algorithm guided by the oracle fitness
            (AV-Fuzzer / scenoRITA style) + novelty bonus for new failure signatures
* mutation: AFL-like corpus fuzzing -- pick an interesting entry, mutate, keep if
            it is a new failure signature or improves the best fitness
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Individual:
    x: Any                         # params dict or genome dict
    fitness: float = float("-inf")
    signatures: tuple = ()
    origin: str = "sample"
    meta: Dict[str, Any] = field(default_factory=dict)


class Strategy:
    name = "base"

    def __init__(self, space, seed: int = 0, seeds: Optional[List[Any]] = None):
        self.space = space
        self.rng = random.Random(seed)
        self.seeds = list(seeds or [])
        self.seen_signatures: set = set()

    def ask(self, n: int) -> List[Individual]:
        raise NotImplementedError

    def tell(self, inds: List[Individual]) -> None:
        for ind in inds:
            new = set(ind.signatures) - self.seen_signatures
            ind.meta["new_signatures"] = sorted(new)
            self.seen_signatures |= set(ind.signatures)

    def _initial(self) -> Individual:
        if self.seeds:
            return Individual(self.seeds.pop(0), origin="seed")
        return Individual(self.space.sample(self.rng), origin="sample")


class RandomStrategy(Strategy):
    name = "random"

    def ask(self, n):
        return [self._initial() for _ in range(n)]


class GAStrategy(Strategy):
    name = "ga"

    def __init__(self, space, seed=0, seeds=None, pop_size=16, elite=2, tournament=3,
                 crossover_rate=0.5, novelty_bonus=3.0, restart_after=8):
        super().__init__(space, seed, seeds)
        self.pop_size, self.elite, self.k = pop_size, elite, tournament
        self.cx = crossover_rate
        self.novelty_bonus = novelty_bonus
        self.restart_after = restart_after
        self.population: List[Individual] = []
        self.best = float("-inf")
        # Stagnation is counted in generations (pop_size evaluations), not single runs.
        # The campaign asks/tells one run at a time, so counting per run made the GA
        # restart every 8 runs, before the population was ever full: it never got past
        # random sampling (25 h AWSIM run: 948 samples, 1 crossover, 0 mutations).
        self.stagnation = 0
        self._evals_no_improve = 0

    def _select(self) -> Individual:
        cands = self.rng.sample(self.population, min(self.k, len(self.population)))
        return max(cands, key=lambda i: i.fitness)

    def ask(self, n):
        out = []
        for _ in range(n):
            full = len(self.population) >= self.pop_size
            if not full or self.stagnation >= self.restart_after:
                if full and self.stagnation >= self.restart_after:
                    # keep elites, re-seed the rest (escape local optima)
                    self.population.sort(key=lambda i: i.fitness, reverse=True)
                    self.population = self.population[: self.elite]
                    self.stagnation = 0
                    self._evals_no_improve = 0
                out.append(self._initial())
                continue
            a = self._select()
            if self.rng.random() < self.cx:
                b = self._select()
                x = self.space.crossover(a.x, b.x, self.rng)
                origin = "crossover"
            else:
                x = a.x
                origin = "mutation"
            out.append(Individual(self.space.mutate(x, self.rng), origin=origin))
        return out

    def tell(self, inds):
        super().tell(inds)
        improved = False
        for ind in inds:
            if ind.meta.get("new_signatures"):
                ind.fitness += self.novelty_bonus
            if ind.fitness > self.best:
                self.best, improved = ind.fitness, True
            self.population.append(ind)
        self.population.sort(key=lambda i: i.fitness, reverse=True)
        self.population = self.population[: self.pop_size]
        if improved:
            self.stagnation, self._evals_no_improve = 0, 0
        else:
            self._evals_no_improve += len(inds)
            self.stagnation = self._evals_no_improve // self.pop_size


class MutationStrategy(Strategy):
    """AFL-style: corpus of interesting inputs, energy ~ fitness rank."""
    name = "mutation"

    def __init__(self, space, seed=0, seeds=None, init=8):
        super().__init__(space, seed, seeds)
        self.corpus: List[Individual] = []
        self.init = init
        self.best = float("-inf")

    def ask(self, n):
        out = []
        for _ in range(n):
            if len(self.corpus) < self.init:
                out.append(self._initial())
                continue
            ranked = sorted(self.corpus, key=lambda i: i.fitness, reverse=True)
            weights = [1.0 / (r + 1) for r in range(len(ranked))]
            parent = self.rng.choices(ranked, weights)[0]
            x = parent.x
            for _ in range(self.rng.choice([1, 1, 2, 3])):  # stacked mutations (havoc-lite)
                x = self.space.mutate(x, self.rng)
            out.append(Individual(x, origin="mutation"))
        return out

    def tell(self, inds):
        super().tell(inds)
        for ind in inds:
            if ind.origin != "mutation" or ind.meta.get("new_signatures") or ind.fitness > self.best:
                self.corpus.append(ind)
            self.best = max(self.best, ind.fitness)


STRATEGIES = {"random": RandomStrategy, "ga": GAStrategy, "mutation": MutationStrategy}
