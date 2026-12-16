"""Parameter sweep: run a backtest across a grid and check for a stable plateau
(neighbours of the chosen value perform similarly) rather than one lucky value."""

from __future__ import annotations

from collections.abc import Callable, Iterable

import numpy as np


def sweep(values: Iterable, run: Callable[[object], float]) -> list[tuple[object, float]]:
    return [(v, float(run(v))) for v in values]


def is_plateau(results: list[tuple[object, float]], chosen_index: int,
               tolerance: float = 0.3) -> bool:
    """True if the chosen value's neighbours keep at least (1 − tolerance) of its score
    and stay positive."""
    scores = np.array([s for _, s in results])
    c = scores[chosen_index]
    if c <= 0:
        return False
    nb = [scores[i] for i in (chosen_index - 1, chosen_index + 1) if 0 <= i < len(scores)]
    return all(s > 0 and s >= (1 - tolerance) * c for s in nb)
