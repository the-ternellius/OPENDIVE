"""Faster Dexter-1 steps on Apple Silicon (an OPENDIVE modification applied to the Dexter-1 server at load time).

Dexter-1 (Steelman Labs, Apache-2.0) re-reads its whole ~1,100-token prefix on every step: 10 text tokens, the
486 tokens of the screen frame, then the fovea crop around the cursor, the cursor history and the head tokens.
While the pointer moves over a screen that does not change, the first ~500 tokens (text + frame) are identical
from step to step, and the model is causal, so their results are identical too. This module remembers them:

- the vision tower's encoding of the frame (about 220 ms on a base M3);
- every decoder layer's state after those tokens: keys and values of the attention layers, the recurrent state
  and the convolution tail of the gated-delta layers, and the hidden states of the prefix,

and runs only the rest of the prefix. With the same frame, results match the stock path up to float rounding (the
work is split into two matrix products instead of one).

When the live stream draws the mouse cursor into the frame (OPENDIVE_CURSOR_IN_FRAME=1), only the few patches under
the cursor change during a gesture, and a frame that differs in at most CURSOR_PATCHES patches near it counts as the
same screen. Without the cursor in the frame (OPENDIVE's default) only an identical frame does; the cursor's exact place
still reaches the model through the cursor history and the fovea crop, which are always fresh. A cached frame is
dropped when the instruction changes, when the cursor has moved more than MAX_CURSOR_MOVE of the screen since it
was encoded, after MAX_REUSE steps or MAX_AGE_S seconds. Anything else that differs (a real change on screen)
recomputes everything, so a changing screen costs what it did before.

Nothing of the server is copied here: the server is fetched and run as usual, and this file only replaces
MlxBackbone.encode_prefix after import. Turn it off with OPENDIVE_DEXTER_FAST=0.

Run it in place of the `dexter-server` command, with the same arguments:
    uv tool run --python 3.13 --from <dexter server> python dexter_fast.py serve --host ... --port ... --device mlx

This file must not import anything from OPENDIVE: it runs inside the Dexter server's own environment.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("opendive.dexter_fast")

REUSABLE_SEGMENTS = ("TEXT", "FRAME")  # leading tokens that only change when the screen or the text changes
CURSOR_IN_FRAME = os.environ.get("OPENDIVE_CURSOR_IN_FRAME", "0") == "1"  # the stock capture draws the cursor
# With the cursor drawn in the frames, only the few patches under it change while the pointer moves: a frame that
# differs from the cached one in at most this many patches near the cursor counts as the same screen. OPENDIVE's
# capture leaves the cursor out (opendive/capture_child.py), so there any change near it is the screen itself (a
# checkbox that toggled, a button that went down) and the frame is encoded afresh ...
CURSOR_PATCHES = int(os.environ.get("OPENDIVE_DEXTER_CURSOR_PATCHES", "8" if CURSOR_IN_FRAME else "0"))
# ... and the frame is encoded afresh at least every this many steps, so the model never looks at an old frame,
MAX_REUSE = int(os.environ.get("OPENDIVE_DEXTER_MAX_REUSE", "6"))
MAX_AGE_S = 4.0  # ... nor at one older than this,
# ... nor at one drawn with the cursor far from where it is now (a share of the screen). OPENDIVE's capture leaves the
# cursor out of the frames (opendive/capture_child.py), so a frame does not show where the cursor was: no limit then.
MAX_CURSOR_MOVE = 0.25 if CURSOR_IN_FRAME else 10.0
CURSOR_RADIUS = 2.5  # patches around the cursor (then or now) whose changes are the drawn cursor, not the screen


def patch_position(index: int, height: int, width: int) -> tuple[int, int]:
    """(row, column) in the patch grid of the index-th patch: patches come grouped 2x2 for the merger, the groups
    row by row."""
    group, inner = divmod(index, 4)
    group_row, group_col = divmod(group, width // 2)
    return group_row * 2 + inner // 2, group_col * 2 + inner % 2


def reusable_length(segment_row, segments: dict[str, int]) -> int:
    """How many leading tokens are text or frame tokens (the part that can be reused), if the frame is among them."""
    allowed = {segments[name] for name in REUSABLE_SEGMENTS if name in segments}
    frame = segments.get("FRAME")
    count, has_frame = 0, False
    for value in segment_row:
        value = int(value)
        if value not in allowed:
            break
        has_frame = has_frame or value == frame
        count += 1
    return count if has_frame else 0


@dataclass
class PrefixCache:
    """The last prefix that was computed, with what is needed to check that a new step starts the same way."""

    frame_patches: Any = None
    frame_features: Any = None
    length: int = 0
    token_ids: Any = None
    segment: Any = None
    index: Any = None
    positions: Any = None
    hidden: Any = None
    layers: list = field(default_factory=list)
    reused: int = 0  # steps served from this entry since it was computed
    computed_at: float = 0.0
    task: Any = None  # the instruction and the cursor of the step that is running now (set by the runner wrapper)
    cursor: Any = None
    computed_task: Any = None
    computed_cursor: Any = None
    hits: int = 0
    misses: int = 0
    changed: deque = field(default_factory=lambda: deque(maxlen=256))  # patches that differed (diagnostics)

    def note_step(self, task, cursor) -> None:
        self.task, self.cursor = task, cursor

    def fresh_enough(self) -> bool:
        if self.reused >= MAX_REUSE or time.monotonic() - self.computed_at > MAX_AGE_S:
            return False
        if self.task != self.computed_task:
            return False
        if self.cursor is None or self.computed_cursor is None:
            return self.cursor is None and self.computed_cursor is None
        (x, y), (cx, cy) = self.cursor, self.computed_cursor
        scale = 1.0 if max(abs(x), abs(y), abs(cx), abs(cy)) <= 1.5 else 1500.0  # normalized or points
        return ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5 <= MAX_CURSOR_MOVE * scale

    def same_frame(self, frame) -> bool:
        """The same screen: identical, or different only in a few patches right around the cursor (the live stream
        draws the cursor into the frame). Any change away from the cursor, however small (a checkbox, a badge, a
        target that jumped), is a new screen: reusing the old frame would aim at what is no longer there."""
        import numpy as np

        patches = frame.patches
        if self.frame_patches is None or self.frame_patches.shape != patches.shape or not self.fresh_enough():
            return False
        changed = np.flatnonzero(np.any(self.frame_patches != patches, axis=1))
        self.changed.append(int(changed.size))
        if changed.size == 0:
            return True
        if changed.size > CURSOR_PATCHES:
            return False
        cursors = [c for c in (self.cursor, self.computed_cursor) if c is not None and max(abs(c[0]), abs(c[1])) <= 1.5]
        if not cursors:
            return False  # nowhere to put the cursor: only an identical frame is the same screen
        height, width = int(frame.height), int(frame.width)
        for index in changed.tolist():
            row, col = patch_position(index, height, width)
            if not any(abs(row + 0.5 - y * height) <= CURSOR_RADIUS and abs(col + 0.5 - x * width) <= CURSOR_RADIUS
                       for x, y in cursors):  # fmt: skip
                return False
        return True

    def same_prefix(self, inputs, length: int) -> bool:
        import numpy as np

        return (
            self.hidden is not None
            and length == self.length
            and self.same_frame(inputs.frame)
            and np.array_equal(self.token_ids, inputs.token_ids[:, :length])
            and np.array_equal(self.segment, inputs.segment[:, :length])
            and np.array_equal(self.index, inputs.index[:, :length])
            and np.array_equal(self.positions, inputs.positions[..., :length])
        )


def _attention(attn, x, cos, sin, cache, offset: int):
    import mlx.core as mx

    from dexter_mlx.decoder import centred_rms_norm

    shape = attn.shape
    batch, length, _ = x.shape
    projected = attn.q_proj(x).reshape(batch, length, shape.heads, 2 * shape.head_dim)
    query, gate = projected[..., : shape.head_dim], projected[..., shape.head_dim :]
    query = centred_rms_norm(query, attn.q_norm.weight, shape.eps).transpose(0, 2, 1, 3)
    key = attn.k_proj(x).reshape(batch, length, shape.kv_heads, shape.head_dim)
    key = centred_rms_norm(key, attn.k_norm.weight, shape.eps).transpose(0, 2, 1, 3)
    value = attn.v_proj(x).reshape(batch, length, shape.kv_heads, shape.head_dim).transpose(0, 2, 1, 3)
    query, key = attn.rotate(query, cos, sin), attn.rotate(key, cos, sin)
    if cache is not None:
        key = mx.concatenate([cache[0], key], axis=2)
        value = mx.concatenate([cache[1], value], axis=2)
    if offset == 0:
        mask = "causal"
    else:  # query i sits at offset + i and sees every cached key plus the new keys up to itself
        mask = mx.arange(key.shape[2])[None, :] <= (mx.arange(length)[:, None] + offset)
    out = mx.fast.scaled_dot_product_attention(query, key, value, scale=shape.head_dim**-0.5, mask=mask)
    out = out.transpose(0, 2, 1, 3).reshape(batch, length, -1)
    return attn.o_proj(out * mx.sigmoid(gate.reshape(batch, length, -1))), (key, value)


# One Metal kernel for a whole gated-delta layer step, in place of the stock path (which runs L2 normalization,
# exp and float32 casts as separate passes over q, k and v, then a kernel with one thread per state element).
# It reads q, k and v straight out of the layer's mixed projection, normalizes them and takes exp of the decay as it
# goes, keeps R rows of the state per SIMD group so the whole grid is resident on the GPU at once, and fetches step
# t + 1 while step t is computed. Same recurrence, same float32 state; results match the stock kernel to ~2e-7.
# About 2x faster per layer at 600-1100 tokens on a base M3. Turn it off with OPENDIVE_DEXTER_FUSED_DELTA=0.
FUSED_DELTA = os.environ.get("OPENDIVE_DEXTER_FUSED_DELTA", "1") != "0"
FUSED_ROWS, FUSED_GROUPS = 8, 2
FUSED_DELTA_SOURCE = """
    auto n = thread_position_in_grid.z;
    auto b_idx = n / Hv;
    auto hv_idx = n % Hv;
    auto hk_idx = hv_idx / (Hv / Hk);
    auto lane = thread_position_in_threadgroup.x;
    auto row0 = thread_position_in_grid.y * R;
    const float qscale = 1.0f / metal::precise::sqrt(float(Dk));

    auto base = mixed + b_idx * T * W;
    auto q_ = base + hk_idx * Dk + PER_LANE * lane;
    auto k_ = base + Hk * Dk + hk_idx * Dk + PER_LANE * lane;
    auto v_ = base + 2 * Hk * Dk + hv_idx * Dv + row0;
    auto ld_ = log_decay + b_idx * T * Hv + hv_idx;
    auto beta_ = beta + b_idx * T * Hv + hv_idx;
    auto y_ = y + (b_idx * T * Hv + hv_idx) * Dv + row0;

    float state[R][PER_LANE];
    for (int r = 0; r < R; ++r) {
        auto row_in = state_in + (n * Dv + row0 + r) * Dk + PER_LANE * lane;
        for (int i = 0; i < PER_LANE; ++i) state[r][i] = row_in[i];
    }
    float kk[PER_LANE], qq[PER_LANE], vv[R];
    float gate = 0.0f, bt = 0.0f, kq = 0.0f;
    #define FETCH(t, KK, QQ, VV, GATE, BT, KQ) { \\
        float ksum = 0.0f, qsum = 0.0f; \\
        for (int i = 0; i < PER_LANE; ++i) { \\
            KK[i] = static_cast<float>(k_[(t) * W + i]); \\
            QQ[i] = static_cast<float>(q_[(t) * W + i]); \\
            ksum += KK[i] * KK[i]; qsum += QQ[i] * QQ[i]; \\
        } \\
        float kn = metal::precise::rsqrt(simd_sum(ksum) + 1e-6f); \\
        float qn = metal::precise::rsqrt(simd_sum(qsum) + 1e-6f) * qscale; \\
        float dot = 0.0f; \\
        for (int i = 0; i < PER_LANE; ++i) { KK[i] *= kn; QQ[i] *= qn; dot += KK[i] * QQ[i]; } \\
        KQ = simd_sum(dot); \\
        for (int r = 0; r < R; ++r) VV[r] = static_cast<float>(v_[(t) * W + r]); \\
        GATE = metal::precise::exp(static_cast<float>(ld_[(t) * Hv])); \\
        BT = static_cast<float>(beta_[(t) * Hv]); \\
    }
    if (T > 0) FETCH(0, kk, qq, vv, gate, bt, kq);
    for (int t = 0; t < T; ++t) {
        float kn_[PER_LANE], qn_[PER_LANE], vn_[R], gn = 0.0f, bn = 0.0f, kqn = 0.0f;
        int tn = min(t + 1, (int)T - 1);
        FETCH(tn, kn_, qn_, vn_, gn, bn, kqn);
        float sk[R], sq[R];
        for (int r = 0; r < R; ++r) {
            float a = 0.0f, c = 0.0f;
            for (int i = 0; i < PER_LANE; ++i) { a += state[r][i] * kk[i]; c += state[r][i] * qq[i]; }
            sk[r] = simd_sum(a);
            sq[r] = simd_sum(c);
        }
        float out_lane = 0.0f;
        for (int r = 0; r < R; ++r) {
            float delta = (vv[r] - gate * sk[r]) * bt;
            for (int i = 0; i < PER_LANE; ++i) state[r][i] = gate * state[r][i] + kk[i] * delta;
            float o = gate * sq[r] + delta * kq;
            if (lane == r) out_lane = o;
        }
        if (lane < R) y_[t * Hv * Dv + lane] = out_lane;
        for (int i = 0; i < PER_LANE; ++i) { kk[i] = kn_[i]; qq[i] = qn_[i]; }
        for (int r = 0; r < R; ++r) vv[r] = vn_[r];
        gate = gn; bt = bn; kq = kqn;
    }
    #undef FETCH
    for (int r = 0; r < R; ++r) {
        auto row_out = state_out + (n * Dv + row0 + r) * Dk + PER_LANE * lane;
        for (int i = 0; i < PER_LANE; ++i) row_out[i] = state[r][i];
    }
"""
_fused_kernel = None


def fused_delta_fits(key_heads: int, key_dim: int, value_heads: int, value_dim: int) -> bool:
    """The fused kernel's layout assumptions: 32 lanes split the key dimension, R state rows per SIMD group."""
    return (FUSED_DELTA and key_dim % 32 == 0 and value_dim % FUSED_ROWS == 0
            and value_heads % key_heads == 0 and FUSED_ROWS <= 32)  # fmt: skip


def fused_gated_delta(mixed, log_decay, beta, state, key_heads: int, key_dim: int, value_heads: int, value_dim: int):
    """The gated-delta recurrence over (B, T, 2*Hk*Dk + Hv*Dv) `mixed` (q, k, v side by side, after conv and SiLU).
    Returns (y as float32 (B, T, Hv, Dv), new state (B, Hv, Dv, Dk)), like dexter_mlx's gated_delta_rule."""
    import mlx.core as mx

    global _fused_kernel
    if _fused_kernel is None:
        _fused_kernel = mx.fast.metal_kernel(
            name="opendive_gated_delta_fused",
            input_names=["mixed", "log_decay", "beta", "state_in", "T"],
            output_names=["y", "state_out"],
            source=FUSED_DELTA_SOURCE,
        )
    batch, length, width = mixed.shape
    return _fused_kernel(
        inputs=[mixed, log_decay.astype(mx.float32), beta.astype(mx.float32), state.astype(mx.float32), length],
        template=[("Hk", key_heads), ("Hv", value_heads), ("Dk", key_dim), ("Dv", value_dim),
                  ("PER_LANE", key_dim // 32), ("R", FUSED_ROWS), ("W", width)],  # fmt: skip
        grid=(32, value_dim // FUSED_ROWS, batch * value_heads),
        threadgroup=(32, FUSED_GROUPS, 1),
        output_shapes=[(batch, length, value_heads, value_dim), state.shape],
        output_dtypes=[mx.float32, mx.float32],
    )


def _gated_delta(net, x, cache):
    import mlx.core as mx
    import mlx.nn as nn

    from dexter_mlx.gated_delta import gated_delta_rule

    shape = net.shape
    batch, length, _ = x.shape
    mixed = net.in_proj_qkv(x)
    if cache is None:
        tail = mx.zeros((batch, shape.conv_kernel - 1, mixed.shape[-1]), dtype=mixed.dtype)
        state = mx.zeros((batch, shape.linear_value_heads, shape.linear_value_dim, shape.linear_key_dim))
    else:
        state, tail = cache
    padded = mx.concatenate([tail.astype(mixed.dtype), mixed], axis=1)
    new_tail = padded[:, padded.shape[1] - (shape.conv_kernel - 1) :]
    mixed = nn.silu(mx.conv1d(padded, net.conv_weight.astype(mixed.dtype), groups=mixed.shape[-1]))
    beta = mx.sigmoid(net.in_proj_b(x).astype(mx.float32))
    softplus = nn.softplus(net.in_proj_a(x).astype(mx.float32) + net.dt_bias.astype(mx.float32))
    log_decay = -mx.exp(net.A_log.astype(mx.float32)) * softplus
    heads = (shape.linear_key_heads, shape.linear_key_dim, shape.linear_value_heads, shape.linear_value_dim)
    if fused_delta_fits(*heads):
        out, new_state = fused_gated_delta(mixed, log_decay, beta, state, *heads)
        z = net.in_proj_z(x).reshape(batch, length, shape.linear_value_heads, shape.linear_value_dim)
        out = net.norm(out.astype(x.dtype), z).reshape(batch, length, net.value_width)
        return net.out_proj(out), (new_state, new_tail)
    query = mixed[..., : net.key_width].reshape(batch, length, shape.linear_key_heads, shape.linear_key_dim)
    key = mixed[..., net.key_width : 2 * net.key_width].reshape(
        batch, length, shape.linear_key_heads, shape.linear_key_dim
    )
    value = mixed[..., 2 * net.key_width :].reshape(batch, length, shape.linear_value_heads, shape.linear_value_dim)
    out, new_state = gated_delta_rule(query, key, value, log_decay, beta, state)
    z = net.in_proj_z(x).reshape(batch, length, shape.linear_value_heads, shape.linear_value_dim)
    out = net.norm(out.astype(x.dtype), z).reshape(batch, length, net.value_width)
    return net.out_proj(out), (new_state, new_tail)


def run_layers(language, embeds, cos, sin, caches, offset: int):
    """The stock TextDecoder forward for the tokens at [offset, offset + n), continuing from per-layer caches."""
    from dexter_mlx.config import FULL_ATTENTION
    from dexter_mlx.decoder import centred_rms_norm

    eps = language.shape.eps
    hidden, new_caches = embeds, []
    for layer, cache in zip(language.layers, caches):
        normed = centred_rms_norm(hidden, layer.input_layernorm.weight, eps)
        if layer.layer_type == FULL_ATTENTION:
            out, cache = _attention(layer.self_attn, normed, cos, sin, cache, offset)
        else:
            out, cache = _gated_delta(layer.linear_attn, normed, cache)
        mixed = hidden + out
        hidden = mixed + layer.mlp(centred_rms_norm(mixed, layer.post_attention_layernorm.weight, eps))
        new_caches.append(cache)
    return centred_rms_norm(hidden, language.norm.weight, eps), new_caches


# The frame encoder on the Apple Neural Engine (scripts/setup-ane.sh converts it for this display's frame grid):
# ~87 ms instead of ~200 ms on a base M3, and the GPU stays free. Loaded in the background; MLX until it is ready,
# and for any grid without a model. OPENDIVE_DEXTER_ANE=0 turns it off.
ANE = os.environ.get("OPENDIVE_DEXTER_ANE", "1") != "0"
ANE_DIR = os.path.join(os.path.expanduser("~"), ".opendive", "ane")
ANE_HIDDEN = 1024
FULL_SCREEN_GRID = os.environ.get("OPENDIVE_DEXTER_SCREEN_GRID", "36x54")  # the grid of a whole 1512x982 display


class AneFrames:
    def __init__(self, folder: str = ANE_DIR, enabled: bool = ANE) -> None:
        import threading

        self.models: dict = {}  # (height, width) -> (handle, tokens)
        self.lib = None
        self.lock = threading.Lock()  # one prediction at a time
        dylib = os.path.join(folder, "libane_bridge.dylib")
        if enabled and os.path.exists(dylib):
            threading.Thread(target=self._load, args=(folder, dylib), name="ane-load", daemon=True).start()

    def _load(self, folder: str, dylib: str) -> None:
        import ctypes
        import glob
        import re

        try:
            lib = ctypes.CDLL(dylib)  # CDLL releases the GIL during calls: MLX keeps running in other threads
            lib.ane_load.restype = ctypes.c_void_p
            lib.ane_load.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
            lib.ane_predict.restype = ctypes.c_int
            lib.ane_predict.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_long, ctypes.c_long,
                                        ctypes.c_char_p, ctypes.c_void_p, ctypes.c_long, ctypes.c_long, ctypes.c_char_p,
                                        ctypes.c_int]  # fmt: skip
            self.lib = lib  # each grid is used as soon as its model is loaded: a model loaded for the first time
            # compiles for ~45 s, and the full-screen grid waited behind three new ones for minutes
            paths = glob.glob(os.path.join(folder, "frame_*x*.mlmodelc"))
            paths.sort(key=lambda p: not p.endswith(f"frame_{FULL_SCREEN_GRID}.mlmodelc"))  # the display's grid first
            for path in paths:
                match = re.search(r"frame_(\d+)x(\d+)\.mlmodelc$", path)
                if not match:
                    continue
                height, width = int(match.group(1)), int(match.group(2))
                error = ctypes.create_string_buffer(512)
                started = time.monotonic()
                handle = lib.ane_load(path.encode(), 3, error, len(error))  # 3: CPU and Neural Engine
                if not handle:
                    log.warning("Neural Engine model %s not loaded: %s", path, error.value.decode())
                    continue
                self.models[(height, width)] = (handle, height * width // 4)
                log.info("frame encoder for grid %dx%d on the Neural Engine, ready in %.1f s", height, width,
                         time.monotonic() - started)  # fmt: skip
        except Exception:  # noqa: BLE001 - the Neural Engine is an extra, never a reason to fail
            log.warning("the Neural Engine bridge did not load", exc_info=True)

    def encode(self, image, dtype):
        """The frame's tokens (tokens, 1024) as an mx.array, or None when there is no model for its grid."""
        lib = self.lib
        entry = self.models.get((image.height, image.width))
        if lib is None or entry is None:
            return None
        import ctypes

        import mlx.core as mx
        import numpy as np

        handle, tokens = entry
        try:
            import torch

            patches = torch.from_numpy(np.ascontiguousarray(image.patches)).to(torch.float16).numpy()
        except ImportError:
            patches = np.ascontiguousarray(image.patches, dtype=np.float16)
        out = np.empty((tokens, ANE_HIDDEN), dtype=np.float16)
        error = ctypes.create_string_buffer(512)
        with self.lock:
            status = lib.ane_predict(handle, b"patches", patches.ctypes.data, patches.shape[0], patches.shape[1],
                                     b"tokens", out.ctypes.data, tokens, ANE_HIDDEN, error, len(error))  # fmt: skip
        if status:
            log.warning("Neural Engine encode failed (%d): %s; using MLX", status, error.value.decode())
            return None
        return mx.array(out).astype(dtype)


def make_encode_prefix(backbone, cache: PrefixCache | None = None, ane: AneFrames | None = None):
    """A replacement for MlxBackbone.encode_prefix that reuses the unchanged leading tokens."""
    import mlx.core as mx
    import numpy as np

    from dexter_mlx.backbone import PrefixOutputs, gather_slots
    from dexter_mlx.decoder import text_rotary_tables

    cache = cache if cache is not None else PrefixCache()
    vision = backbone.visual
    compiled_vision: dict = {}

    def encode_image(image):
        dtype = backbone.embed_tokens.weight.dtype
        if ane is not None:
            encoded = ane.encode(image, dtype)
            if encoded is not None:
                return encoded
        key = (image.patches.shape, image.height, image.width)
        if key not in compiled_vision:
            height, width = image.height, image.width
            compiled_vision[key] = mx.compile(lambda patches: vision(patches, height, width))
        return compiled_vision[key](mx.array(image.patches).astype(dtype))

    def encode_prefix(inputs):
        started = time.monotonic()
        hits_before = cache.hits
        out = _encode_prefix(inputs)
        if PROFILE:
            log.info("step %s in %.0f ms", "hit" if cache.hits > hits_before else "miss",
                     (time.monotonic() - started) * 1000)  # fmt: skip
        return out

    def _encode_prefix(inputs):
        dtype = backbone.embed_tokens.weight.dtype
        segments = inputs.segments
        sources = {
            segments["TEXT"]: backbone.embed_tokens(mx.array(inputs.token_ids)),
            segments["STATE"]: backbone.state_proj(mx.array(inputs.projection_state).astype(dtype)),
        }
        if inputs.fovea is not None:
            sources[segments["FOVEA"]] = encode_image(inputs.fovea)[None]
        sources[segments["HEAD"]] = backbone.head_tokens.weight[None]
        reuse = reusable_length(inputs.segment[0], segments) if inputs.segment.shape[0] == 1 else 0
        total = inputs.segment.shape[1]
        hit = 0 < reuse < total and cache.same_prefix(inputs, reuse)
        frame = cache.frame_features if hit else encode_image(inputs.frame)[None]
        sources[segments["FRAME"]] = frame
        embeds = gather_slots(inputs, sources)
        language = backbone.language
        cos, sin = text_rotary_tables(language.shape, inputs.positions)
        if hit:
            cache.hits += 1
            cache.reused += 1
            head = cache.hidden
            tail, _ = run_layers(language, embeds[:, reuse:], cos[:, reuse:], sin[:, reuse:], cache.layers, reuse)
            hidden = mx.concatenate([head, tail], axis=1)
        elif 0 < reuse < total:
            cache.misses += 1
            head, layers = run_layers(language, embeds[:, :reuse], cos[:, :reuse], sin[:, :reuse],
                                      [None] * len(language.layers), 0)  # fmt: skip
            tail, _ = run_layers(language, embeds[:, reuse:], cos[:, reuse:], sin[:, reuse:], layers, reuse)
            hidden = mx.concatenate([head, tail], axis=1)
            mx.eval(head, layers, frame)
            cache.frame_patches = np.array(inputs.frame.patches, copy=True)
            cache.frame_features = frame
            cache.length = reuse
            cache.token_ids = np.array(inputs.token_ids[:, :reuse], copy=True)
            cache.segment = np.array(inputs.segment[:, :reuse], copy=True)
            cache.index = np.array(inputs.index[:, :reuse], copy=True)
            cache.positions = np.array(inputs.positions[..., :reuse], copy=True)
            cache.hidden, cache.layers = head, layers
            cache.reused = 0
            cache.computed_at = time.monotonic()
            cache.computed_task, cache.computed_cursor = cache.task, cache.cursor
        else:  # nothing to reuse (a batch, or a layout without a leading frame): the stock decoder
            cache.misses += 1
            hidden = language(embeds, inputs.positions)
        mx.eval(embeds, hidden)
        return PrefixOutputs(embeds=np.asarray(embeds.astype(mx.float32)), hidden=np.asarray(hidden.astype(mx.float32)))

    encode_prefix.cache = cache
    return encode_prefix


# MLX keeps freed GPU buffers in a cache for reuse, and by default lets it grow without a bound worth having on a
# 16 GB Mac: within 40 minutes of clicks and new frame sizes the server held 7.8 GB of GPU memory (8.4 GB in all), the
# Mac swapped 12 GB, and the window server and every app slowed down (a click test went from 29 to 42 ms). Freed
# buffers beyond this are given back.
CACHE_LIMIT_MB = int(os.environ.get("OPENDIVE_DEXTER_CACHE_MB", "512"))
MEMORY_LOG_EVERY = 200  # steps between two memory lines in the server's log


def limit_memory() -> None:
    import mlx.core as mx

    mx.set_cache_limit(CACHE_LIMIT_MB << 20)
    log.info("MLX buffer cache limited to %d MB", CACHE_LIMIT_MB)


def memory_line() -> str:
    import mlx.core as mx

    mb = 1 << 20
    return (f"MLX memory: active {mx.get_active_memory() // mb} MB, cached {mx.get_cache_memory() // mb} MB, "
            f"peak {mx.get_peak_memory() // mb} MB")  # fmt: skip


def speed_up(runner) -> PrefixCache:
    """Apply the fast path to a loaded MlxRunner: reuse in encode_prefix, and tell it which step is running."""
    try:
        limit_memory()
    except Exception:  # noqa: BLE001 - an older MLX: run without the limit
        log.warning("could not limit the MLX buffer cache", exc_info=True)
    encode_prefix = make_encode_prefix(runner.backbone, ane=AneFrames())
    runner.backbone.encode_prefix = encode_prefix
    cache = encode_prefix.cache
    original_run = runner.run

    steps = {"n": 0}

    def run(fire):
        states = getattr(fire, "states", None)
        cursor = tuple(states[-1][:2]) if states else None
        cache.note_step(getattr(fire, "task", None), cursor)
        steps["n"] += 1
        if steps["n"] % MEMORY_LOG_EVERY == 1:
            try:
                log.info("%s (after %d steps)", memory_line(), steps["n"])
            except Exception:  # noqa: BLE001
                pass
        return original_run(fire)

    runner.run = run
    return cache


# The model's input size. Dexter-1 was trained with a 224 px fovea rendered at 672 px (441 tokens) and 60 cursor
# states; a 128 px fovea rendered at 192 px (36 tokens) and 8 states (the setting neolite/faster-dexter found) cut a
# step on a base M3 from ~630 to ~70 ms with as many hits on a real screenshot. The same weights, only a smaller
# input: OPENDIVE_DEXTER_FOVEA=trained (or e.g. 224:672) and OPENDIVE_DEXTER_HISTORY=60 restore the trained input.
FOVEA = os.environ.get("OPENDIVE_DEXTER_FOVEA", "128:192")
HISTORY = os.environ.get("OPENDIVE_DEXTER_HISTORY", "8")
PROFILE = os.environ.get("OPENDIVE_DEXTER_PROFILE", "0") == "1"  # log every step: cache hit or miss, and its time
FRAME_PIXELS = os.environ.get("OPENDIVE_DEXTER_FRAME_PIXELS", "")  # the frame's pixel budget (trained: 518400)
INPUT_DIR = os.path.join(os.path.expanduser("~"), ".cache", "opendive", "dexter-input")


def input_overrides(fovea: str = FOVEA, history: str = HISTORY, frame_pixels: str = FRAME_PIXELS) -> dict:
    """Config values that replace the trained input size ({} keeps it)."""
    out: dict = {}
    if fovea and fovea.lower() not in ("trained", "off", "0"):
        crop, _, render = fovea.partition(":")
        out["fovea_crop_px"], out["fovea_render_px"] = int(crop), int(render or crop)
        if out["fovea_render_px"] % 32:
            raise ValueError(f"the fovea render size must be a multiple of 32, not {out['fovea_render_px']}")
    if history and history.lower() not in ("trained", "off", "0"):
        out["n_history_cursor_states"] = int(history)
    if frame_pixels and frame_pixels.lower() not in ("trained", "off", "0"):
        out["max_image_pixels"] = int(frame_pixels)
    return out


def with_input(model_dir, overrides: dict):
    """The model folder with its config's input sizes replaced: links to the same weights, a new config.json."""
    import json
    from pathlib import Path

    model_dir = Path(model_dir)
    if not overrides:
        return model_dir
    tag = "_".join(f"{k}{v}" for k, v in sorted(overrides.items()))
    out = Path(INPUT_DIR) / tag
    pretrained = model_dir / "pretrained_model"
    config = json.loads((pretrained / "config.json").read_text())
    config.update(overrides)
    (out / "pretrained_model").mkdir(parents=True, exist_ok=True)
    for item in model_dir.iterdir():
        link = out / item.name
        if item.name != "pretrained_model" and not link.exists():
            link.symlink_to(item.resolve())
    for item in pretrained.iterdir():
        link = out / "pretrained_model" / item.name
        if item.name != "config.json" and not link.exists():
            link.symlink_to(item.resolve())
    (out / "pretrained_model" / "config.json").write_text(json.dumps(config))
    return out


def install() -> bool:
    """Patch the Dexter-1 MLX backend in this process. Returns False when turned off or not applicable."""
    if os.environ.get("OPENDIVE_DEXTER_FAST", "1") == "0":
        log.info("OPENDIVE_DEXTER_FAST=0: the stock Dexter-1 MLX path")
        return False
    try:
        from dexter_server import mlx_runner
    except ImportError:
        return False
    original_load = mlx_runner.MlxRunner.load.__func__

    def load(cls, model_dir, *args, **kwargs):
        overrides = input_overrides()
        if overrides:
            log.info("OPENDIVE input size: %s (the trained input with OPENDIVE_DEXTER_FOVEA=trained "
                     "OPENDIVE_DEXTER_HISTORY=trained)", overrides)  # fmt: skip
        runner = original_load(cls, with_input(model_dir, overrides), *args, **kwargs)
        speed_up(runner)
        log.info("OPENDIVE fast path on: the unchanged frame and text tokens are reused between steps")
        return runner

    mlx_runner.MlxRunner.load = classmethod(load)
    return True


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    install()
    from dexter_server.server import main as serve

    sys.argv[0] = "dexter-server"
    serve()


if __name__ == "__main__":
    main()
