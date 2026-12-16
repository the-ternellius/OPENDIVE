"""The policy's action vocabulary and the bin -> pixel mapping of its mouse moves (numpy only).

Each step the decoder samples 8 sub-actions: 4 key slots (20 choices each), 2 mouse-button slots (4 each), a
horizontal mouse bin (23) and a vertical one (17). Bins become pixel deltas the way upstream's tensor_to_action does
for the 150M config ("truncated_normal"): a draw from N(0, 96) or N(0, 22) truncated to the bin's edges; the two
outer bins are +-501 and +-151 px. The deltas are relative mouse moves as recorded in the games it was trained on.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

N_KEY_SLOTS, N_KEY_CHOICES = 4, 20
N_MB_SLOTS, N_MB_CHOICES = 2, 4
N_DX, N_DY = 23, 17
N_SUB = N_KEY_SLOTS + N_MB_SLOTS + 2
SUB_HEAD = ["key"] * N_KEY_SLOTS + ["mb"] * N_MB_SLOTS + ["dx", "dy"]
SUB_SIZE = [N_KEY_CHOICES] * N_KEY_SLOTS + [N_MB_CHOICES] * N_MB_SLOTS + [N_DX, N_DY]

KEY_NAMES = ["_no_key", "Space", "1", "2", "3", "4", "a", "d", "e", "f", "q", "w", "s",
             "z", "DownArrow", "UpArrow", "LeftArrow", "RightArrow", "LeftShift", "RightShift"]  # fmt: skip
MOUSE_BUTTON_NAMES = ["_no_button", "0", "1", "2"]  # "0" left, "1" right, "2" middle
MOUSE_X_BIN_EDGES = [-500.1, -144.1, -76.1, -46.1, -29.1, -18.1, -11.1, -6.1, -3.1, -1.1, -0.1,
                     0.0, 1.0, 3.0, 6.0, 11.0, 18.0, 29.0, 46.0, 76.0, 144.0, 500.0]  # fmt: skip
MOUSE_Y_BIN_EDGES = [-150.1, -24.1, -12.1, -7.1, -4.1, -3.1, -1.1, -0.1, 0.0, 1.0, 3.0, 4.0,
                     7.0, 12.0, 24.0, 150.0]  # fmt: skip
MOUSE_X_BIN_CENTERS = [-501, -322, -110, -61, -38, -24, -15, -9, -5, -2, -1, 0, 1, 2, 5, 9, 15,
                       24, 38, 61, 110, 322, 501]  # fmt: skip
MOUSE_Y_BIN_CENTERS = [-151, -87, -18, -10, -6, -4, -2, -1, 0, 1, 2, 4, 6, 10, 18, 87, 151]
MOUSE_X_STD, MOUSE_Y_STD = 96, 22


@dataclass
class StepResult:
    keys: list[str]  # held this step, by KEY_NAMES (no "_no_key")
    mouse_buttons: list[str]  # held this step: "0" left, "1" right, "2" middle
    mouse_dx: int  # relative move, pixels
    mouse_dy: int
    indices: list[int]  # the raw sub-action indices a0..a7
    logits: list | None = field(default=None, repr=False)


def _bounds(lb: float, ub: float) -> tuple[float, float]:  # upstream obtain_lower_upper_bound
    if lb < 0 and ub < 0:
        lb += 0.1
        ub += 0.1
        ub -= 1
    elif lb < 0 and ub == 0:
        lb = 0
        ub = 0
    else:
        lb += 1
    return lb, ub


def _trunc_normal(lb: float, ub: float, std: float, rng: np.random.Generator) -> float:
    # the distribution of torch.nn.init.trunc_normal_(mean=0, std, a=lb, b=ub), by the inverse CDF
    nd = statistics.NormalDist(0.0, std)
    lo, hi = nd.cdf(lb), nd.cdf(ub)
    u = lo + (hi - lo) * rng.random()
    u = min(max(u, 1e-12), 1 - 1e-12)
    return min(max(nd.inv_cdf(u), lb), ub)


def bin_to_pixels(bin_idx: int, edges: Sequence[float], std: float, approach: str = "truncated_normal",
                  centers: Sequence[int] | None = None, rng: np.random.Generator | None = None) -> int:  # fmt: skip
    """A mouse-delta bin -> a pixel delta ("truncated_normal" as the 150M config; "mean": the bin's centre)."""
    if approach == "mean":
        assert centers is not None
        return int(centers[bin_idx])
    rng = rng or np.random.default_rng()
    n_bins = len(edges) + 1
    if bin_idx == 0:
        v = edges[0] - 1
    elif bin_idx == n_bins - 1:
        v = edges[-1] + 1
    else:
        lb, ub = _bounds(edges[bin_idx - 1], edges[bin_idx])
        v = lb if ub <= lb else _trunc_normal(lb, ub, std, rng)
    return int(round(v))


def indices_to_action(idx: Sequence[int], approach: str = "truncated_normal",
                      rng: np.random.Generator | None = None) -> StepResult:  # fmt: skip
    keys = sorted({KEY_NAMES[i] for i in idx[:N_KEY_SLOTS]} - {"_no_key"})
    mbs = sorted({MOUSE_BUTTON_NAMES[i] for i in idx[N_KEY_SLOTS:N_KEY_SLOTS + N_MB_SLOTS]} - {"_no_button"})
    dx = bin_to_pixels(idx[6], MOUSE_X_BIN_EDGES, MOUSE_X_STD, approach, MOUSE_X_BIN_CENTERS, rng)
    dy = bin_to_pixels(idx[7], MOUSE_Y_BIN_EDGES, MOUSE_Y_STD, approach, MOUSE_Y_BIN_CENTERS, rng)
    return StepResult(keys=keys, mouse_buttons=mbs, mouse_dx=dx, mouse_dy=dy, indices=list(idx))
