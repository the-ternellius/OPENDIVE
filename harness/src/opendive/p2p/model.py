"""The Open Pixel2Play (P2P) 150M policy on Apple Silicon: a clean-room inference port (torch).

torch + safetensors + numpy only; runs in the policy's own process (server.py), never in the harness.
Re-implements the online (KV-cached) inference path of upstream `PolicyCausalTransformer.online_forward` +
`ActionDecoder.autogressive_sample` (+ `tensor_to_action`, in vocab.py), with module names that match the
upstream Lightning state_dict so weights load strictly. The upstream code was read, never run.

Checked against a line-by-line re-typing of the upstream math (conv tokenizer against torchvision exactly; trunk and
decoder to ~1e-4 in logits in fp32 over 230 frames, after the ring buffer wraps; bf16 on MPS keeps 99.8% of the
argmax sub-actions). Not checked against upstream's own outputs on CUDA, nor on real game frames.

Per 20 Hz frame t the trunk sees 12 tokens:
    [text, img, thinking, action_out, a0..a7]          (token kinds 0..11)
Upstream runs the trunk twice per frame on all 12 tokens (pass 1 with zero action
embeddings to read action_out, pass 2 with the sampled action embeddings to fill the KV
cache). Because of the attention mask (text/img/thinking/action_out never see the
current step's action tokens, and nobody ever sees an older action_out token) this is
exactly equivalent to:
    pass 1: tokens 0..3 only  -> action_out hidden state -> action decoder samples a0..a7
    pass 2: tokens 4..11 only -> write their K/V into the cache
which is what `tokens_mode="min"` does (`"full"` reproduces the upstream 12+12 work).
`pipeline=True` goes one step further: frame t's 8 action tokens are processed in the same
trunk pass as frame t+1's 4 observation tokens (one 12-token pass per frame, also exact).

KV cache: a preallocated ring buffer of 200 (pipeline: 201) steps x 12 slots per layer,
plus an additive attention mask (SDPA) instead of FlexAttention. Keys are stored already
rotated with absolute RoPE positions (12*t + kind), as upstream does; RoPE angles are
computed in float64 on the CPU each frame so positions never need resetting.

Usage:
    m = load_policy("model.safetensors")
    r = P2PRunner(m, "mps", torch.bfloat16, pipeline=True, compile=True)
    r.set_instruction(None)                 # or a 768-d EmbeddingGemma vector
    act = r.step(frame_192x192_rgb)         # every 50 ms -> act.keys / mouse_buttons / mouse_dx / mouse_dy
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List, Optional, Sequence

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from opendive.p2p.vocab import (  # noqa: F401 - re-exported: the action side of the policy
    KEY_NAMES,
    MOUSE_BUTTON_NAMES,
    N_DX,
    N_DY,
    N_KEY_CHOICES,
    N_KEY_SLOTS,
    N_MB_CHOICES,
    N_MB_SLOTS,
    N_SUB,
    SUB_HEAD,
    SUB_SIZE,
    StepResult,
    bin_to_pixels,
    indices_to_action,
)

# ----------------------------------------------------------------------------- config
# From config/policy_model/150M.yaml + checkpoint model_config.yaml + action_mapping.py
D = 1024                      # trunk / decoder width
N_LAYERS = 10
N_HEADS = 16
HEAD_DIM = 64
FFN_HIDDEN = 2736             # PackedSwiGLUFFN(1024, 4*1024, multiple_of=8)
N_CTX_STEPS = 200             # n_seq_timesteps == attention_history_len
STEP = 12                     # tokens per step
K_TEXT, K_IMG, K_THINK, K_AOUT = 0, 1, 2, 3
TEXT_DIM = 768                # EmbeddingGemma-300M hidden size
DEC_LAYERS = 3
DEC_HEADS = 8
DEC_HEAD_DIM = 128
DEC_SEQ = N_SUB + 1           # 9 (a^0 start token + 8)
ROPE_BASE = 10_000
NORM_EPS = 1e-5
IMG_HW = 192

# EfficientNet-B0 stages 1..5 (torchvision config): expand, kernel, stride, cin, cout, n
EFFNET_STAGES = [
    (1, 3, 1, 32, 16, 1),
    (6, 3, 2, 16, 24, 2),
    (6, 5, 2, 24, 40, 2),
    (6, 3, 2, 40, 80, 3),
    (6, 5, 1, 80, 112, 3),
]


# ===================================================================== modules
# Names mirror the upstream state_dict (Stage3LabelledBCLightning) so load is strict.

class RMSNormF32(nn.Module):
    def __init__(self, dim: int, eps: float = NORM_EPS):
        super().__init__()
        self.eps = eps
        self.scale = nn.Parameter(torch.ones(dim))

    def forward(self, x):  # upstream math: fp32 normalise, cast back, times fp32 scale
        xf = x.float()
        return (xf * torch.rsqrt(xf.pow(2).mean(-1, keepdim=True) + self.eps)).to(x.dtype) * self.scale


class ConvBNAct(nn.Sequential):
    def __init__(self, cin, cout, k, stride=1, groups=1, act=True):
        layers = [nn.Conv2d(cin, cout, k, stride, (k - 1) // 2, groups=groups, bias=False),
                  nn.BatchNorm2d(cout, eps=1e-5)]
        if act:
            layers.append(nn.SiLU())
        super().__init__(*layers)


class SqueezeExcitation(nn.Module):
    def __init__(self, c, s):
        super().__init__()
        self.fc1 = nn.Conv2d(c, s, 1)
        self.fc2 = nn.Conv2d(s, c, 1)

    def forward(self, x):
        s = x.mean((2, 3), keepdim=True)
        return x * torch.sigmoid(self.fc2(F.silu(self.fc1(s))))


class MBConv(nn.Module):
    def __init__(self, cin, cout, expand, k, stride):
        super().__init__()
        hid = cin * expand
        layers = []
        if expand != 1:
            layers.append(ConvBNAct(cin, hid, 1))
        layers += [ConvBNAct(hid, hid, k, stride, groups=hid),
                   SqueezeExcitation(hid, max(1, cin // 4)),
                   ConvBNAct(hid, cout, 1, act=False)]
        self.block = nn.Sequential(*layers)
        self.use_res = stride == 1 and cin == cout

    def forward(self, x):
        y = self.block(x)
        return y + x if self.use_res else y   # StochasticDepth is identity in eval


class ConvTokenizer(nn.Module):
    """EfficientNet-B0 features[0:6] (112x12x12 at 192x192) -> Linear(16128,1024) -> LayerNorm."""

    def __init__(self):
        super().__init__()
        stages = [ConvBNAct(3, 32, 3, 2)]
        for e, k, s, cin, cout, n in EFFNET_STAGES:
            stages.append(nn.Sequential(*[MBConv(cin if i == 0 else cout, cout, e, k, s if i == 0 else 1)
                                          for i in range(n)]))
        self.efficientnet_preprocess = nn.Sequential(*stages)
        self.mlp = nn.Sequential(nn.Linear(112 * 12 * 12, D), nn.LayerNorm(D))

    def forward(self, x):  # x: (B,3,192,192) in [0,1]
        f = self.efficientnet_preprocess(x)
        y = self.mlp[0](f.reshape(f.shape[0], -1))
        return F.layer_norm(y.float(), (D,), self.mlp[1].weight.float(), self.mlp[1].bias.float(),
                            self.mlp[1].eps)


class SelfAttention(nn.Module):
    def __init__(self, dim, n_heads, n_sinks=0):
        super().__init__()
        self.k_norm = RMSNormF32(dim)
        self.q_norm = RMSNormF32(dim)
        self.c_attn = nn.Linear(dim, 3 * dim, bias=False)
        self.c_proj = nn.Linear(dim, dim, bias=False)
        if n_sinks:
            hd = dim // n_heads
            self.k_sinks = nn.Parameter(torch.zeros(1, n_heads, n_sinks, hd, dtype=torch.bfloat16))
            self.v_sinks = nn.Parameter(torch.zeros(1, n_heads, n_sinks, hd, dtype=torch.bfloat16))


class PackedSwiGLUFFN(nn.Module):
    def __init__(self, dim, hidden):
        super().__init__()
        self.w13 = nn.Linear(dim, 2 * hidden, bias=False)
        self.w2 = nn.Linear(hidden, dim, bias=False)


class TransformerLayer(nn.Module):
    def __init__(self, dim, n_heads, n_sinks=0):
        super().__init__()
        self.self_attention = SelfAttention(dim, n_heads, n_sinks)
        self.ffn = PackedSwiGLUFFN(dim, FFN_HIDDEN)
        self.self_attention_norm = RMSNormF32(dim)
        self.ffn_norm = RMSNormF32(dim)


class Trunk(nn.Module):
    def __init__(self):
        super().__init__()
        self.transformer_layers = nn.ModuleList([TransformerLayer(D, N_HEADS) for _ in range(N_LAYERS)])


class ActionDecoder(nn.Module):
    def __init__(self):
        super().__init__()
        self.pos_tokens = nn.Parameter(torch.zeros(DEC_SEQ, D, dtype=torch.bfloat16))
        self.input_proj = nn.Linear(D, D)
        # upstream ActionDecoder.construct_self_attention leaves n_kv_sink_tokens at its default (1)
        self.transformer_layers = nn.ModuleList([TransformerLayer(D, DEC_HEADS, n_sinks=1)
                                                 for _ in range(DEC_LAYERS)])


class BCTransformer(nn.Module):
    def __init__(self):
        super().__init__()
        bf = dict(dtype=torch.bfloat16)
        self.img_pos_tokens = nn.Parameter(torch.zeros(1, 1, D, **bf))
        self.action_pos_tokens = nn.Parameter(torch.zeros(1, N_SUB, D, **bf))
        self.text_pos_tokens = nn.Parameter(torch.zeros(1, 1, D, **bf))
        self.text_embedding_for_no_text_input = nn.Parameter(torch.zeros(1, 1, D, **bf))
        self.thinking_pos_tokens = nn.Parameter(torch.zeros(1, 1, D, **bf))
        self.action_out_token = nn.Parameter(torch.zeros(1, 1, D, **bf))
        self.text_embed_mlp = nn.Linear(TEXT_DIM, D, bias=False)
        self._transformer = Trunk()
        self.action_decoder = ActionDecoder()


class P2PPolicy(nn.Module):
    def __init__(self):
        super().__init__()
        self.image_tokenizer = ConvTokenizer()
        self.bc_transformer = BCTransformer()
        bf = dict(dtype=torch.bfloat16)
        self.key_action_embedding = nn.Embedding(N_KEY_CHOICES, D, **bf)
        self.keyboard_out_logits = nn.Linear(D, N_KEY_CHOICES)
        self.mouse_button_embedding = nn.Embedding(N_MB_CHOICES, D, **bf)
        self.mouse_button_out_logits = nn.Linear(D, N_MB_CHOICES)
        self.mouse_delta_x_embedding = nn.Embedding(N_DX, D, **bf)
        self.mouse_delta_x_out_logits = nn.Linear(D, N_DX)
        self.mouse_delta_y_embedding = nn.Embedding(N_DY, D, **bf)
        self.mouse_delta_y_out_logits = nn.Linear(D, N_DY)


def load_policy(path: str = "model.safetensors", verbose: bool = False) -> P2PPolicy:
    """Load weights strictly (raises on any missing / unexpected key). Returns a CPU module
    with the checkpoint's own dtypes (fp32, plus bf16 for the params upstream declares bf16)."""
    from safetensors.torch import load_file
    sd = load_file(path)
    sd = {k: v for k, v in sd.items() if not k.endswith("num_batches_tracked")}
    with torch.device("meta"):
        m = P2PPolicy()
    missing, unexpected = m.load_state_dict(sd, strict=False, assign=True)
    # BatchNorm num_batches_tracked buffers are unused in eval; give them a value.
    for mod in m.modules():
        if isinstance(mod, nn.BatchNorm2d):
            mod.num_batches_tracked = torch.tensor(0)
    if verbose:
        print(f"[load] {len(sd)} tensors, missing={list(missing)}, unexpected={list(unexpected)}")
    if missing or unexpected:
        raise RuntimeError(f"state_dict mismatch: missing={missing} unexpected={unexpected}")
    return m.eval()


# ===================================================================== fast inference
def _rope_theta(dim: int) -> torch.Tensor:
    # Exactly upstream's fp32 theta (torchtune RotaryPositionalEmbeddings.rope_init).
    return 1.0 / (ROPE_BASE ** (torch.arange(0, dim, 2)[: dim // 2].float() / dim))


def rope_cos_sin(positions: np.ndarray, dim: int):
    """cos/sin (len(pos), dim/2) in fp32; angle = pos * theta computed in float64."""
    theta = _rope_theta(dim).double().numpy()
    ang = np.asarray(positions, dtype=np.float64)[:, None] * theta[None, :]
    return np.cos(ang).astype(np.float32), np.sin(ang).astype(np.float32)


def apply_rope(x, cos, sin):
    """torchtune-style interleaved RoPE. x (..., T, H, hd); cos/sin (T, 1, hd/2) fp32."""
    xf = x.float().unflatten(-1, (-1, 2))
    x0, x1 = xf[..., 0], xf[..., 1]
    out = torch.stack((x0 * cos - x1 * sin, x1 * cos + x0 * sin), dim=-1).flatten(-2)
    return out.to(x.dtype)


def rms(x, scale, eps=NORM_EPS):
    """RMSNormF32: fp32 math, result in fp32 (scale is fp32)."""
    xf = x.float()
    return xf * torch.rsqrt(xf.pow(2).mean(-1, keepdim=True) + eps) * scale


@dataclass
class _Layer:
    attn_scale: torch.Tensor   # (D,) fp32 self_attention_norm
    ffn_scale: torch.Tensor    # (D,) fp32 ffn_norm
    qk_scale: torch.Tensor     # (2, D) fp32 [q_norm, k_norm]
    w_qkv: torch.Tensor
    w_o: torch.Tensor
    w13: torch.Tensor
    w2: torch.Tensor


def _fuse_conv_bn(conv: nn.Conv2d, bn: nn.BatchNorm2d):
    s = bn.weight.float() / torch.sqrt(bn.running_var.float() + bn.eps)
    w = conv.weight.float() * s[:, None, None, None]
    b = bn.bias.float() - bn.running_mean.float() * s
    return w, b


class FusedEffNet:
    """EfficientNet-B0 features[0:6] with BatchNorm folded into the convs (eval mode)."""

    def __init__(self, tok: ConvTokenizer, device, dtype, channels_last=False):
        self.dtype, self.cl = dtype, channels_last
        mf = torch.channels_last if channels_last else torch.contiguous_format

        def cv(seq):  # ConvBNAct -> (w, b, stride, pad, groups, act)
            conv, bn = seq[0], seq[1]
            w, b = _fuse_conv_bn(conv, bn)
            return (w.to(device, dtype).contiguous(memory_format=mf), b.to(device, dtype),
                    conv.stride, conv.padding, conv.groups, len(seq) == 3)

        fe = tok.efficientnet_preprocess
        self.stem = cv(fe[0])
        self.blocks = []
        for stage in fe[1:]:
            for mb in stage:
                blk = list(mb.block)
                ops = [cv(blk[0])] if len(blk) == 4 else []
                ops.append(cv(blk[-3]))
                se = blk[-2]
                se_w = tuple(t.to(device, dtype) for t in (se.fc1.weight.flatten(1), se.fc1.bias,
                                                         se.fc2.weight.flatten(1), se.fc2.bias))
                self.blocks.append((ops, se_w, cv(blk[-1]), mb.use_res))
        self.w_lin = tok.mlp[0].weight.to(device, dtype)
        self.b_lin = tok.mlp[0].bias.to(device, dtype)
        self.ln_w = tok.mlp[1].weight.to(device, torch.float32)
        self.ln_b = tok.mlp[1].bias.to(device, torch.float32)

    @staticmethod
    def _conv(x, p):
        w, b, stride, pad, groups, act = p
        y = F.conv2d(x, w, b, stride, pad, 1, groups)
        return F.silu(y) if act else y

    def __call__(self, x):  # (1,3,192,192) in [0,1], self.dtype
        if self.cl:
            x = x.contiguous(memory_format=torch.channels_last)
        x = self._conv(x, self.stem)
        for ops, (w1, b1, w2, b2), proj, res in self.blocks:
            y = x
            for p in ops:
                y = self._conv(y, p)
            s = y.mean((2, 3))                                       # (1, C)
            s = torch.sigmoid(F.linear(F.silu(F.linear(s, w1, b1)), w2, b2))
            y = y * s[:, :, None, None]
            y = self._conv(y, proj)
            x = y + x if res else y
        f = x.reshape(1, -1)                                         # NCHW flatten order
        y = F.linear(f, self.w_lin, self.b_lin)
        return F.layer_norm(y.float(), (D,), self.ln_w, self.ln_b, 1e-5)   # (1, D) fp32


def _layer_pre(x, attn_scale, w_qkv, qk_scale, cos, sin):
    """Trunk layer up to attention: RMSNorm -> c_attn -> joint q/k RMSNorm -> RoPE.
    x (T, D) fp32 residual; returns q, k, v as (T, H, hd) in the weight dtype."""
    T = x.shape[0]
    dt = w_qkv.dtype
    qkv = F.linear(rms(x, attn_scale).to(dt), w_qkv)                                  # (T, 3D)
    qk = rms(qkv[:, :2 * D].unflatten(-1, (2, D)), qk_scale).to(dt)                  # (T, 2, D)
    qk = apply_rope(qk.reshape(T, 2 * N_HEADS, HEAD_DIM), cos, sin)                  # (T, 2H, hd)
    return qk[:, :N_HEADS], qk[:, N_HEADS:], qkv[:, 2 * D:].reshape(T, N_HEADS, HEAD_DIM)


def _layer_post(x, y, w_o, ffn_scale, w13, w2):
    """Trunk layer after attention: c_proj + residual, RMSNorm -> SwiGLU FFN + residual (fp32)."""
    dt = w_o.dtype
    x = x + F.linear(y[0].transpose(0, 1).reshape(x.shape[0], D), w_o).float()
    a, g = F.linear(rms(x, ffn_scale).to(dt), w13).chunk(2, dim=-1)
    return x + F.linear(F.silu(a) * g, w2).float()


@dataclass
class Timing:
    conv: List[float] = field(default_factory=list)
    pass1: List[float] = field(default_factory=list)
    decoder: List[float] = field(default_factory=list)
    pass2: List[float] = field(default_factory=list)
    total: List[float] = field(default_factory=list)


def _sync(dev):
    if dev.type == "mps":
        torch.mps.synchronize()


class P2PRunner:
    """Stateful single-stream runner (one game, batch 1).

    dtype: torch.float32 (pure fp32) or torch.bfloat16 (mirrors upstream bf16-mixed autocast:
           bf16 weights / matmuls, fp32 norms, fp32 trunk residual stream, bf16 KV cache).
    tokens_mode: "min" (pass 1 = 4 tokens, pass 2 = 8 tokens; exact) or "full" (12 + 12 tokens,
           upstream's amount of work; for comparison only).
    trim_last_layer: skip last-trunk-layer work whose outputs are never read (exact).
    pipeline: run frame t's pass 2 (its 8 action tokens) inside frame t+1's pass 1, i.e. one
           12-token trunk pass per frame instead of two. Same rolling-window math (ring of 201
           steps so step t-200 can be masked while step t+1 is written). Exact.
    compile: torch.compile the trunk pass and the decoder (MPS inductor backend).
    flex_quirk: reproduce upstream's FlexAttention decode-mask block skipping (see
           flex_decode_block_skip). Default False = training-time (dense mask) semantics.
    """

    def __init__(self, model: P2PPolicy, device="mps", dtype=torch.bfloat16, tokens_mode="min",
                 trim_last_layer=True, pipeline=False, compile=False, channels_last=False,
                 temperature=1.0, seed=None, flex_quirk=False):
        self.dev = torch.device(device)
        self.dt = dtype
        self.tokens_mode = tokens_mode
        self.trim = trim_last_layer
        self.pipeline = pipeline
        self.temperature = float(temperature)
        assert not (pipeline and tokens_mode != "min"), "pipeline implies tokens_mode='min'"
        dev, dt = self.dev, dtype
        bt = model.bc_transformer
        if seed is not None:
            torch.manual_seed(seed)

        def lay(L):
            sa = L.self_attention
            return _Layer(
                attn_scale=L.self_attention_norm.scale.detach().to(dev, torch.float32),
                ffn_scale=L.ffn_norm.scale.detach().to(dev, torch.float32),
                qk_scale=torch.stack([sa.q_norm.scale, sa.k_norm.scale]).detach().to(dev, torch.float32),
                w_qkv=sa.c_attn.weight.detach().to(dev, dt), w_o=sa.c_proj.weight.detach().to(dev, dt),
                w13=L.ffn.w13.weight.detach().to(dev, dt), w2=L.ffn.w2.weight.detach().to(dev, dt))

        with torch.no_grad():
            self.conv = FusedEffNet(model.image_tokenizer, dev, dt, channels_last)
            self.layers = [lay(L) for L in bt._transformer.transformer_layers]
            self.dec_layers = [lay(L) for L in bt.action_decoder.transformer_layers]
            # Params that upstream stores in bf16 stay bf16 in bf16 mode (autocast leaves them alone).
            self.img_pos = bt.img_pos_tokens.detach().reshape(1, D).to(dev, dt)
            self.act_pos = bt.action_pos_tokens.detach().reshape(N_SUB, D).to(dev, dt)
            self.text_pos = bt.text_pos_tokens.detach().reshape(1, D).to(dev, dt)
            self.no_text = bt.text_embedding_for_no_text_input.detach().reshape(1, D).to(dev, dt)
            self.think = bt.thinking_pos_tokens.detach().reshape(1, D).to(dev, dt)
            self.aout = bt.action_out_token.detach().reshape(1, D).to(dev, dt)
            self.w_text = bt.text_embed_mlp.weight.detach().to(dev, dt)
            ad = bt.action_decoder
            self.dec_pos = ad.pos_tokens.detach().to(dev, dt)
            self.w_in = ad.input_proj.weight.detach().to(dev, dt)
            self.b_in = ad.input_proj.bias.detach().to(dev, dt)
            heads = {"key": (model.keyboard_out_logits, model.key_action_embedding),
                     "mb": (model.mouse_button_out_logits, model.mouse_button_embedding),
                     "dx": (model.mouse_delta_x_out_logits, model.mouse_delta_x_embedding),
                     "dy": (model.mouse_delta_y_out_logits, model.mouse_delta_y_embedding)}
            self.heads = {k: (lin.weight.detach().to(dev, dt), lin.bias.detach().to(dev, dt),
                              emb.weight.detach().to(dev, dt)) for k, (lin, emb) in heads.items()}

            # ---- trunk KV ring buffer (R steps x 12 slots) + mask state
            self.R = N_CTX_STEPS + 1 if pipeline else N_CTX_STEPS
            S = self.R * STEP
            self.S = S
            self.kc = torch.zeros(N_LAYERS, N_HEADS, S, HEAD_DIM, device=dev, dtype=dt)
            self.vc = torch.zeros_like(self.kc)
            kind = torch.arange(S) % STEP
            self.slot_block = (torch.arange(S) // STEP).to(dev)
            # allowed[q_kind, kv_kind] inside the *current* step (upstream _img_policy_causal_mask)
            qk = torch.arange(STEP)
            q_img = (qk < K_AOUT)[:, None]; q_ao = (qk == K_AOUT)[:, None]; q_act = (qk > K_AOUT)[:, None]
            kv_img = (qk < K_AOUT)[None, :]; kv_ao = (qk == K_AOUT)[None, :]
            cur = (q_img & kv_img) | (q_ao & (kv_img | kv_ao)) | (q_act & ~kv_ao)     # (12, 12)
            neg = torch.tensor(float("-inf"))
            self.cur_pattern = torch.where(cur, 0.0, neg)[:, kind].to(dev, dt)        # (12, S) tiled
            self.hist_ok = torch.where(qk != K_AOUT, 0.0, neg).to(dev, dt)             # (12,) older steps
            self.base = torch.full((S,), float("-inf"), device=dev, dtype=dt)          # per-slot history mask
            self.quirk = {}
            if flex_quirk:   # masks are in upstream cache coordinates (== our slots while t < 200)
                self.quirk = {t: F.pad(m, (0, S - m.shape[1])) for t, m in flex_decode_block_skip(dev, dt).items()}
            # ---- decoder KV: slot 0 = sink, slots 1..8 = positions 0..7
            self.dk = torch.zeros(DEC_LAYERS, DEC_HEADS, 1 + N_SUB, DEC_HEAD_DIM, device=dev, dtype=dt)
            self.dv = torch.zeros_like(self.dk)
            for i, L in enumerate(bt.action_decoder.transformer_layers):
                self.dk[i, :, 0] = L.self_attention.k_sinks.detach()[0, :, 0].to(dev, dt)
                self.dv[i, :, 0] = L.self_attention.v_sinks.detach()[0, :, 0].to(dev, dt)
            c, s = rope_cos_sin(np.arange(DEC_SEQ), DEC_HEAD_DIM)
            self.dec_cos = torch.from_numpy(c)[:, None, :].to(dev)                     # (9,1,64)
            self.dec_sin = torch.from_numpy(s)[:, None, :].to(dev)
        self.trunk_fn, self.decode_fn = self._trunk, self._decode
        self._pre, self._post = _layer_pre, _layer_post
        if compile:
            # Compiling the whole trunk pass is slow on MPS: the in-place KV-cache writes get
            # functionalised into full-cache copies. So only the per-layer math before / after
            # attention is compiled (one graph shared by all layers, weights are arguments);
            # cache writes and SDPA stay eager. The decoder (tiny cache) is compiled whole.
            torch._dynamo.config.cache_size_limit = max(torch._dynamo.config.cache_size_limit, 64)
            self._pre = torch.compile(_layer_pre, fullgraph=True, dynamic=False)
            self._post = torch.compile(_layer_post, fullgraph=True, dynamic=False)
            self.decode_fn = torch.compile(self._decode, fullgraph=True, dynamic=False)
        self.set_instruction(None)
        self.reset()

    # ------------------------------------------------------------------ public API
    def reset(self):
        self.t = 0
        self._pending = None
        self.base.fill_(float("-inf"))

    @torch.no_grad()
    def set_instruction(self, text_embedding: Optional[torch.Tensor]):
        """Hook for a text instruction.

        text_embedding: None (no instruction) or a 768-d EmbeddingGemma-300M sentence vector
        computed exactly like upstream GemmaTextTokenizer: AutoModel last_hidden_state of
        google/embeddinggemma-300M, tokenised with padding="max_length", max_length=128,
        truncation, then attention-mask mean pooling (no Dense/Normalize heads, no prompt prefix).
        An all-zero vector means "no instruction" (the learned no-text embedding is used).
        Upstream feeds the same text token at every step, so changing it mid-episode only
        affects new steps (old steps keep their cached K/V).
        """
        if text_embedding is None or not torch.as_tensor(text_embedding).any():
            row = self.no_text
        else:
            e = torch.as_tensor(text_embedding).reshape(1, TEXT_DIM).to(self.dev, self.dt)
            row = F.linear(e, self.w_text).to(self.no_text.dtype)
        self.text_row = (row + self.text_pos).float()                                 # (1, D)
        self.const_think_aout = torch.cat([self.think, self.aout]).float()            # (2, D)

    @torch.no_grad()
    def step(self, frame, timing: Optional[Timing] = None, force: Optional[Sequence[int]] = None,
             return_logits=False, defer_pass2=False) -> StepResult:
        """One 20 Hz step. frame: uint8 RGB (192,192,3) numpy/torch (or (3,192,192) torch).

        force: optional 8 sub-action indices to teacher-force instead of sampling (for checks).
        defer_pass2: (non-pipeline mode) return as soon as the action is known; pass 2 runs at
            the start of the next step() or in flush(). Same math, lower latency-to-action.
        """
        dev = self.dev
        if self._pending is not None and not self.pipeline:
            self._pass2(*self._pending)
            self._pending = None
        sync = timing is not None
        t = self.t
        t0 = time.perf_counter()
        fr = torch.as_tensor(np.asarray(frame) if not torch.is_tensor(frame) else frame)
        if fr.shape[-1] == 3:
            fr = fr.permute(2, 0, 1)
        assert fr.shape == (3, IMG_HW, IMG_HW) and fr.dtype == torch.uint8, fr.shape
        merged = self.pipeline and self._pending is not None
        # ---- per-frame host inputs: RoPE angles + cache slots for this pass's tokens
        if merged:
            pos = np.concatenate([STEP * (t - 1) + np.arange(K_AOUT + 1, STEP), STEP * t + np.arange(K_AOUT + 1)])
            blocks = np.concatenate([np.full(N_SUB, (t - 1) % self.R), np.full(K_AOUT + 1, t % self.R)])
        else:
            pos = STEP * t + np.arange(STEP)
            blocks = np.full(STEP, t % self.R)
        c, s = rope_cos_sin(pos, HEAD_DIM)
        cs = torch.from_numpy(np.stack([c, s]))[:, :, None, :].to(dev)               # (2,12,1,32)
        slots = torch.from_numpy(blocks * STEP + pos % STEP).to(dev)                  # (12,)
        x = fr.to(dev, non_blocking=True)[None].to(self.dt) / 255.0
        img = self.conv(x)                                                           # (1, D) fp32
        if sync: _sync(dev); t1 = time.perf_counter()

        bO = t % self.R
        if merged:   # step t-1 (obs written last pass, actions written in this pass) becomes history
            bA = (t - 1) % self.R
            self.base[bA * STEP:(bA + 1) * STEP] = self.hist_ok
        x_obs = torch.cat([self.text_row, (img + self.img_pos.float()), self.const_think_aout])  # (4, D)
        maskO = torch.where(self.slot_block == bO, self.cur_pattern[:K_AOUT + 1], self.base)
        if t >= N_CTX_STEPS and self.R > N_CTX_STEPS:      # step t-200 is outside the window
            maskO = maskO.masked_fill(self.slot_block == (t - N_CTX_STEPS) % self.R, float("-inf"))
        if merged:
            emb_prev = self._pending
            maskA = torch.where(self.slot_block == bA, self.cur_pattern[K_AOUT + 1:], self.base)
            maskA = maskA.masked_fill(self.slot_block == bO, float("-inf"))   # future step t / step t-201
            if (t - 1) in self.quirk:
                maskA = maskA + self.quirk[t - 1][K_AOUT + 1:]
            xin = torch.cat([(emb_prev + self.act_pos).float(), x_obs])
            h = self.trunk_fn(xin, cs[0], cs[1], slots, torch.cat([maskA, maskO]), STEP - 1)
        elif self.tokens_mode == "min":
            h = self.trunk_fn(x_obs, cs[0, K_TEXT:K_AOUT + 1], cs[1, K_TEXT:K_AOUT + 1],
                              slots[:K_AOUT + 1], maskO, K_AOUT)
        else:
            xin = torch.cat([x_obs, torch.zeros(N_SUB, D, device=dev)])
            mask = torch.where(self.slot_block == bO, self.cur_pattern, self.base)
            h = self.trunk_fn(xin, cs[0], cs[1], slots, mask, K_AOUT)
        if sync: _sync(dev); t2 = time.perf_counter()

        fidx = None if force is None else torch.tensor([int(a) for a in force], device=dev)
        idx, emb, logits = self.decode_fn(h, fidx, return_logits)
        if sync: _sync(dev); t3 = time.perf_counter()

        if self.pipeline:
            self._pending = emb
        else:
            args = (emb, cs, slots, x_obs, t)
            if defer_pass2:
                self._pending = args
            else:
                self._pass2(*args)
        self.t += 1
        idx_l = idx.tolist()                                                          # the one sync
        t4 = time.perf_counter()
        if sync:
            timing.conv.append(t1 - t0); timing.pass1.append(t2 - t1)
            timing.decoder.append(t3 - t2); timing.pass2.append(t4 - t3); timing.total.append(t4 - t0)
        res = indices_to_action(idx_l)
        if return_logits:
            res.logits = [lg[:n].cpu() for lg, n in zip(logits, SUB_SIZE)]
        return res

    def flush(self):
        """Non-pipeline mode: run a deferred pass 2 now (e.g. right after acting)."""
        if self._pending is not None and not self.pipeline:
            with torch.no_grad():
                self._pass2(*self._pending)
            self._pending = None

    # ------------------------------------------------------------------ internals
    def _pass2(self, emb, cs, slots, x_obs, t):
        b = t % self.R
        x2 = (emb + self.act_pos).float()                                             # (8, D)
        q2 = slice(K_AOUT + 1, STEP) if self.tokens_mode == "min" else slice(0, STEP)
        mask2 = torch.where(self.slot_block == b, self.cur_pattern[q2], self.base)
        if t in self.quirk:   # reproduce upstream FlexAttention decode-mask block skipping
            mask2 = mask2 + self.quirk[t][q2]
        if self.tokens_mode == "min":
            self.trunk_fn(x2, cs[0, q2], cs[1, q2], slots[q2], mask2, None)
        else:   # upstream-like: recompute all 12 tokens (rows 0..3 give the same K/V as pass 1)
            self.trunk_fn(torch.cat([x_obs, x2]), cs[0], cs[1], slots, mask2, None)
        # these slots become history for later steps (action_out slot stays masked forever)
        self.base[b * STEP:(b + 1) * STEP] = self.hist_ok

    def _trunk(self, x, cos, sin, slots, mask, out_row: Optional[int]):
        """x: (T, D) fp32 residual for T new tokens written at cache `slots` (LongTensor (T,)).
        Returns the final hidden state of row `out_row` (1, D) fp32, or None."""
        n = len(self.layers)
        for l, L in enumerate(self.layers):
            q, k, v = self._pre(x, L.attn_scale, L.w_qkv, L.qk_scale, cos, sin)       # (T,H,hd) each
            self.kc[l].index_copy_(1, slots, k.transpose(0, 1))
            self.vc[l].index_copy_(1, slots, v.transpose(0, 1))
            m = mask
            if l == n - 1 and self.trim:
                if out_row is None:
                    return None                                    # pass 2: only K/V needed
                q, m, x = q[out_row:out_row + 1], mask[out_row:out_row + 1], x[out_row:out_row + 1]
            y = F.scaled_dot_product_attention(q.transpose(0, 1)[None], self.kc[l][None], self.vc[l][None],
                                               attn_mask=m)                            # (1,H,Tq,hd)
            x = self._post(x, y, L.w_o, L.ffn_scale, L.w13, L.w2)
        if out_row is None:
            return None
        return x[out_row:out_row + 1] if x.shape[0] > 1 else x

    def _decode(self, h, force: Optional[torch.Tensor], return_logits: bool):
        """Autoregressive 8-step action decoder (upstream ActionDecoder.autogressive_sample).
        The 9th decoder forward upstream runs is skipped: its output is never used."""
        dt = self.dt
        x = (F.linear(h.to(dt), self.w_in, self.b_in) + self.dec_pos[0:1]).to(dt)    # (1, D)
        if force is None:
            u = torch.rand(N_SUB, max(SUB_SIZE), device=h.device)
            g = -torch.log(-torch.log(u))                                            # Gumbel noise
        idx_list, emb_list, logits = [], [], []
        for i in range(N_SUB):
            x = self._dec_token(x, i)
            w, bias, table = self.heads[SUB_HEAD[i]]
            lg = F.linear(x, w, bias).float()[0]                                      # (n_i,)
            if return_logits:
                logits.append(F.pad(lg, (0, max(SUB_SIZE) - SUB_SIZE[i]), value=float("-inf")))
            if force is None:
                sc = lg / self.temperature if self.temperature != 1.0 else lg
                a = torch.argmax(sc + g[i, :SUB_SIZE[i]]).reshape(1)
            else:
                a = force[i:i + 1]
            e = F.embedding(a, table)                                                 # (1, D)
            idx_list.append(a)
            emb_list.append(e)
            if i + 1 < N_SUB:
                x = (e + self.dec_pos[i + 1:i + 2]).to(dt)
        return torch.cat(idx_list), torch.cat(emb_list), logits

    def _dec_token(self, x, i: int):
        dt = self.dt
        cos, sin = self.dec_cos[i:i + 1], self.dec_sin[i:i + 1]
        for l, L in enumerate(self.dec_layers):
            h = rms(x, L.attn_scale).to(dt)
            qkv = F.linear(h, L.w_qkv)
            qk = rms(qkv[:, :2 * D].unflatten(-1, (2, D)), L.qk_scale).to(dt)
            qk = apply_rope(qk.reshape(1, 2 * DEC_HEADS, DEC_HEAD_DIM), cos, sin)
            q, k = qk[:, :DEC_HEADS], qk[:, DEC_HEADS:]
            v = qkv[:, 2 * D:].reshape(1, DEC_HEADS, DEC_HEAD_DIM)
            self.dk[l, :, 1 + i] = k[0]
            self.dv[l, :, 1 + i] = v[0]
            y = F.scaled_dot_product_attention(q.transpose(0, 1)[None], self.dk[l, :, :2 + i][None],
                                               self.dv[l, :, :2 + i][None])
            y = y[0].transpose(0, 1).reshape(1, D)
            x = x + F.linear(y, L.w_o).to(dt)
            a, g = F.linear(rms(x, L.ffn_scale).to(dt), L.w13).chunk(2, dim=-1)
            x = x + F.linear(F.silu(a) * g, L.w2).to(dt)
        return x


def flex_decode_block_skip(dev, dt, block=128):
    """Upstream online inference uses FlexAttention with block_mask[:, :, offset // 128] and a
    shifted mask_mod (transformer.get_decode_mask). Flex only visits KV blocks that are non-empty
    for that *one* 128-row block of the training mask, so while the cache is still growing
    (t < 200) and a step straddles a 128 boundary such that no query in the row block needs the
    next KV block (12t % 128 == 124, i.e. t = 21, 53, 85, 117, 149, 181) the current step's action
    tokens cannot see each other in pass 2. Returns {t: additive (12, S) mask} reproducing that.
    (Checked against torch's compiled flex_attention on MPS when the port was written.)"""
    S = N_CTX_STEPS * STEP
    q = torch.arange(S)[:, None]
    kv = torch.arange(S)[None, :]
    qk, kk = q % STEP, kv % STEP
    qs, ks = q // STEP, kv // STEP
    m = (((ks < qs) & (kk != K_AOUT)) | ((qk < K_AOUT) & (kk < K_AOUT) & (ks == qs))
         | ((qk == K_AOUT) & (kk <= K_AOUT) & (ks == qs)) | ((qk > K_AOUT) & (kk != K_AOUT) & (ks == qs)))
    nb = S // block + (S % block > 0)
    mb = torch.nn.functional.pad(m, (0, nb * block - S, 0, nb * block - S)).reshape(nb, block, nb, block)
    nonempty, full = mb.any(3).any(1), mb.all(3).all(1)
    out = {}
    for t in range(N_CTX_STEPS):
        off = STEP * t
        r = off // block
        blk = torch.arange(S) // block
        keep = nonempty[r, blk] | full[r, blk]
        dense = m[off:off + STEP]                      # rows for this step's 12 queries
        eff = (dense & keep[None]) | full[r, blk][None]
        if not torch.equal(eff, dense):
            out[t] = torch.where(eff == dense, 0.0, float("-inf")).to(dev, dt)
    return out
