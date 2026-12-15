"""Dexter-1 / Qwen3.5 vision tower in PyTorch with a fixed grid, for Core ML conversion.

Two layouts:
- "seq": the usual (S, C) layout with nn.Linear (what a straightforward port looks like);
- "ane": Apple's ANE-friendly (1, C, 1, S) layout: 1x1 convolutions, layer norm over the channel axis, heads split
  into separate attention matmuls, rotary and position tables as constants.

Same math as dexter_mlx.vision.VisionTower (12 pre-norm blocks, full attention with 2D rotary, GELU-tanh MLP,
learned 48x48 position table bilinearly resampled to the grid, then a 2x2 patch merger with exact GELU).
"""

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

HIDDEN, HEADS, HEAD_DIM, INTER, DEPTH, OUT, MERGE = 768, 12, 64, 3072, 12, 1024, 2
EPS = 1e-6
PATCH_VALUES = 1536


def grid_constants(height: int, width: int):
    """Position-embedding interpolation (as indices/weights) and rotary cos/sin, exactly as dexter_mlx builds them."""
    from dexter_mlx.vision import VisionShape, build_grid_tables

    shape = VisionShape(depth=DEPTH, hidden=HIDDEN, intermediate=INTER, heads=HEADS, patch=16, temporal_patch=2,
                        merge=MERGE, out_hidden=OUT, position_side=48, in_channels=3)
    t = build_grid_tables(shape, height, width)
    return (np.array(t.indices), np.array(t.weights), np.array(t.cos), np.array(t.sin))


class Tower(nn.Module):
    def __init__(self, weights: dict, height: int, width: int, layout: str = "ane", query_chunks: int = 1,
                 fold_rotate: bool = False, attn_mode: str = "split"):
        super().__init__()
        self.attn_mode = attn_mode
        self.layout, self.height, self.width = layout, height, width
        self.length = height * width
        self.query_chunks = query_chunks
        # query chunks as (start, end) bounds: an int n = n near-equal chunks, a negative int -c = chunks of c queries
        S0 = height * width
        size = -query_chunks if query_chunks < 0 else -(-S0 // query_chunks)
        self.bounds = [(a, min(S0, a + size)) for a in range(0, S0, size)]
        self.fold_rotate = fold_rotate
        indices, wts, cos, sin = grid_constants(height, width)
        table = weights["pos_embed.weight"].astype(np.float64)
        pos = (table[indices] * wts[..., None]).sum(axis=0)  # (S, 768)
        # the position table only depends on the grid: fold it into the patch-embedding bias, one bias per token
        pos = pos + weights["patch_embed.bias"][None].astype(np.float64)
        self.w = {}

        def param(name, value):
            t = torch.tensor(np.ascontiguousarray(value), dtype=torch.float32)
            self.register_buffer(name.replace(".", "_"), t)
            return t

        S = self.length
        if layout == "seq":
            param("patch_w", weights["patch_embed.weight"].T)  # (1536, 768)
            param("pos_bias", pos)  # (S, 768)
            param("cos", np.tile(cos, (1, 1)))  # (S, 64)
            param("sin", np.tile(sin, (1, 1)))
        else:
            param("patch_w", weights["patch_embed.weight"][:, :, None, None])  # (768, 1536, 1, 1)
            param("pos_bias", pos.T[None, :, None, :])  # (1, 768, 1, S)
            param("cos", cos.T[None, :, None, :])  # (1, 64, 1, S)
            param("sin", sin.T[None, :, None, :])
            param("cos768", np.tile(cos.T, (HEADS, 1))[None, :, None, :])  # (1, 768, 1, S)
            param("sin768", np.tile(sin.T, (HEADS, 1))[None, :, None, :])
        # rotate_half as a matrix on one head's 64 channels: out[d] = -x[d + 32] (d < 32), x[d - 32] (d >= 32)
        rot = np.zeros((HEAD_DIM, HEAD_DIM), dtype=np.float64)
        half = HEAD_DIM // 2
        for d in range(half):
            rot[d, d + half] = -1.0
            rot[d + half, d] = 1.0
        rot_full = np.kron(np.eye(HEADS), rot)  # (768, 768) block diagonal
        for i in range(DEPTH):
            p = f"blocks.{i}."
            for n in ("norm1", "norm2"):
                param(f"b{i}_{n}_w", weights[p + n + ".weight"])
                param(f"b{i}_{n}_b", weights[p + n + ".bias"])
            qkv_w, qkv_b = weights[p + "attn.qkv.weight"], weights[p + "attn.qkv.bias"]
            if fold_rotate:  # extra outputs rotate_half(q), rotate_half(k), folded into the projection
                qw, kw, vw = np.split(qkv_w.astype(np.float64), 3)
                qb, kb, vb = np.split(qkv_b.astype(np.float64), 3)
                sc = HEAD_DIM ** -0.5 if attn_mode == "batched" else 1.0
                qw, qb = qw * sc, qb * sc
                qkv_w = np.concatenate([qw, rot_full @ qw, kw, rot_full @ kw, vw])
                qkv_b = np.concatenate([qb, rot_full @ qb, kb, rot_full @ kb, vb])
            mats = {
                "qkv": (qkv_w, qkv_b),
                "proj": (weights[p + "attn.proj.weight"], weights[p + "attn.proj.bias"]),
                "fc1": (weights[p + "mlp.linear_fc1.weight"], weights[p + "mlp.linear_fc1.bias"]),
                "fc2": (weights[p + "mlp.linear_fc2.weight"], weights[p + "mlp.linear_fc2.bias"]),
            }
            for n, (wt, b) in mats.items():
                if layout == "seq":
                    param(f"b{i}_{n}_w", wt.T)
                    param(f"b{i}_{n}_b", b)
                else:
                    param(f"b{i}_{n}_w", wt[:, :, None, None])
                    param(f"b{i}_{n}_b", b)
        param("m_norm_w", weights["merger.norm.weight"])
        param("m_norm_b", weights["merger.norm.bias"])
        for n in ("fc1", "fc2"):
            wt, b = weights[f"merger.linear_{n}.weight"], weights[f"merger.linear_{n}.bias"]
            if layout == "seq":
                param(f"m_{n}_w", wt.T)
            else:
                param(f"m_{n}_w", wt[:, :, None, None])
            param(f"m_{n}_b", b)

    def buf(self, name):
        return getattr(self, name)

    # ---------- seq layout ----------
    def forward_seq(self, patches):
        x = patches @ self.patch_w + self.pos_bias
        S = self.length
        for i in range(DEPTH):
            h = F.layer_norm(x, (HIDDEN,), self.buf(f"b{i}_norm1_w"), self.buf(f"b{i}_norm1_b"), EPS)
            qkv = h @ self.buf(f"b{i}_qkv_w") + self.buf(f"b{i}_qkv_b")
            q, k, v = qkv.reshape(S, 3, HEADS, HEAD_DIM).permute(1, 2, 0, 3)  # each (H, S, D)
            q = q * self.cos + torch.cat([-q[..., 32:], q[..., :32]], dim=-1) * self.sin
            k = k * self.cos + torch.cat([-k[..., 32:], k[..., :32]], dim=-1) * self.sin
            a = torch.softmax((q @ k.transpose(1, 2)) * (HEAD_DIM ** -0.5), dim=-1)
            o = (a @ v).permute(1, 0, 2).reshape(S, HIDDEN)
            x = x + o @ self.buf(f"b{i}_proj_w") + self.buf(f"b{i}_proj_b")
            h = F.layer_norm(x, (HIDDEN,), self.buf(f"b{i}_norm2_w"), self.buf(f"b{i}_norm2_b"), EPS)
            h = F.gelu(h @ self.buf(f"b{i}_fc1_w") + self.buf(f"b{i}_fc1_b"), approximate="tanh")
            x = x + h @ self.buf(f"b{i}_fc2_w") + self.buf(f"b{i}_fc2_b")
        x = F.layer_norm(x, (HIDDEN,), self.m_norm_w, self.m_norm_b, EPS).reshape(S // 4, 4 * HIDDEN)
        x = F.gelu(x @ self.m_fc1_w + self.m_fc1_b)
        return x @ self.m_fc2_w + self.m_fc2_b

    # ---------- ANE layout ----------
    LN_PRESCALE = 1.0  # layer norm is scale invariant: LN(x) = LN(x / s) (eps aside); keeps x*x inside fp16

    @classmethod
    def ln_c(cls, x, w, b):
        """Layer norm over the channel axis of (1, C, 1, S)."""
        if cls.LN_PRESCALE != 1.0:
            x = x * (1.0 / cls.LN_PRESCALE)
        mean = x.mean(dim=1, keepdim=True)
        z = x - mean
        var = (z * z).mean(dim=1, keepdim=True)
        z = z * torch.rsqrt(var + EPS)
        return z * w.view(1, -1, 1, 1) + b.view(1, -1, 1, 1)

    @staticmethod
    def conv(x, w, b):
        return F.conv2d(x, w, b)

    def attention_batched(self, i, h):
        """Rotary on the whole (1, 768, 1, S) q and k (rotate_half folded into the projection, scale into q),
        then heads as a batch axis: 2 matmuls and 1 softmax per layer."""
        q, qr, k, kr, v = self.conv(h, self.buf(f"b{i}_qkv_w"), self.buf(f"b{i}_qkv_b")).split(HIDDEN, dim=1)
        q = q * self.cos768 + qr * self.sin768
        k = k * self.cos768 + kr * self.sin768
        S = self.length
        q = q.reshape(1, HEADS, HEAD_DIM, S)
        k = k.reshape(1, HEADS, HEAD_DIM, S)
        v = v.reshape(1, HEADS, HEAD_DIM, S)
        chunk = S // self.query_chunks
        parts = []
        for a, b in self.bounds:
            qc = q[..., a:b] if len(self.bounds) > 1 else q
            w = torch.softmax(torch.matmul(qc.transpose(2, 3), k), dim=-1)  # (1, H, Sq, Sk)
            parts.append(torch.matmul(v, w.transpose(2, 3)))  # (1, H, D, Sq)
        o = torch.cat(parts, dim=3) if len(parts) > 1 else parts[0]
        return self.conv(o.reshape(1, HIDDEN, 1, S), self.buf(f"b{i}_proj_w"), self.buf(f"b{i}_proj_b"))

    def attention_split2(self, i, h):
        q, qr, k, kr, v = self.conv(h, self.buf(f"b{i}_qkv_w"), self.buf(f"b{i}_qkv_b")).split(HIDDEN, dim=1)
        q = (q * self.cos768 + qr * self.sin768) * (HEAD_DIM ** -0.5)
        k = k * self.cos768 + kr * self.sin768
        kt = k.permute(0, 3, 2, 1)  # (1, S, 1, 768)
        qs, ks, vs = q.split(HEAD_DIM, dim=1), kt.split(HEAD_DIM, dim=3), v.split(HEAD_DIM, dim=1)
        S = self.length
        chunk = S // self.query_chunks
        outs = []
        for hd in range(HEADS):
            parts = []
            for a, b in self.bounds:
                qc = qs[hd][..., a:b] if len(self.bounds) > 1 else qs[hd]
                w = torch.softmax(torch.einsum("bchq,bkhc->bkhq", qc, ks[hd]), dim=1)
                parts.append(torch.einsum("bkhq,bchk->bchq", w, vs[hd]))
            outs.append(torch.cat(parts, dim=3) if len(parts) > 1 else parts[0])
        return self.conv(torch.cat(outs, dim=1), self.buf(f"b{i}_proj_w"), self.buf(f"b{i}_proj_b"))

    def attention(self, i, h):
        if self.attn_mode == "batched":
            return self.attention_batched(i, h)
        if self.attn_mode == "sdpa":  # the fused MIL scaled_dot_product_attention op (iOS18+)
            q, qr, k, kr, v = self.conv(h, self.buf(f"b{i}_qkv_w"), self.buf(f"b{i}_qkv_b")).split(HIDDEN, dim=1)
            q = q * self.cos768 + qr * self.sin768
            k = k * self.cos768 + kr * self.sin768
            S = self.length
            q, k, v = (t.reshape(1, HEADS, HEAD_DIM, S).transpose(2, 3) for t in (q, k, v))  # (1, H, S, D)
            o = F.scaled_dot_product_attention(q, k, v)  # (1, H, S, D)
            o = o.transpose(2, 3).reshape(1, HIDDEN, 1, S)
            return self.conv(o, self.buf(f"b{i}_proj_w"), self.buf(f"b{i}_proj_b"))
        if self.attn_mode == "split2":  # one transpose of k per layer, torch.split into heads
            return self.attention_split2(i, h)
        if self.attn_mode == "none":  # ablation: projections only, no attention scores (wrong output, for timing)
            q, k, v = self.conv(h, self.buf(f"b{i}_qkv_w"), self.buf(f"b{i}_qkv_b")).split(HIDDEN, dim=1)
            return self.conv(v + q * k, self.buf(f"b{i}_proj_w"), self.buf(f"b{i}_proj_b"))
        qkv = self.conv(h, self.buf(f"b{i}_qkv_w"), self.buf(f"b{i}_qkv_b"))
        if self.fold_rotate:
            q, qr, k, kr, v = qkv.split(HIDDEN, dim=1)
        else:
            q, k, v = qkv.split(HIDDEN, dim=1)
        scale = HEAD_DIM ** -0.5
        outs = []
        S = self.length
        chunk = S // self.query_chunks
        for hd in range(HEADS):
            sl = slice(hd * HEAD_DIM, (hd + 1) * HEAD_DIM)
            qh, kh, vh = q[:, sl], k[:, sl], v[:, sl]  # (1, 64, 1, S)
            if self.fold_rotate:
                qh = qh * self.cos + qr[:, sl] * self.sin
                kh = kh * self.cos + kr[:, sl] * self.sin
            else:
                qh = qh * self.cos + torch.cat([-qh[:, 32:], qh[:, :32]], dim=1) * self.sin
                kh = kh * self.cos + torch.cat([-kh[:, 32:], kh[:, :32]], dim=1) * self.sin
            qh = qh * scale
            parts = []
            for a, b in self.bounds:
                qc = qh[..., a:b] if len(self.bounds) > 1 else qh
                # scores laid out (1, S_k, 1, S_q): softmax over the key axis = channel axis
                w = torch.einsum("bchq,bkhc->bkhq", qc, kh.permute(0, 3, 2, 1))
                w = torch.softmax(w, dim=1)
                parts.append(torch.einsum("bkhq,bchk->bchq", w, vh))
            outs.append(torch.cat(parts, dim=3) if len(parts) > 1 else parts[0])
        o = torch.cat(outs, dim=1)
        return self.conv(o, self.buf(f"b{i}_proj_w"), self.buf(f"b{i}_proj_b"))

    def forward_ane(self, patches):
        # patches: (S, 1536) -> (1, 1536, 1, S)
        x = patches.transpose(0, 1).reshape(1, PATCH_VALUES, 1, self.length)
        x = F.conv2d(x, self.patch_w) + self.pos_bias
        for i in range(DEPTH):
            h = self.ln_c(x, self.buf(f"b{i}_norm1_w"), self.buf(f"b{i}_norm1_b"))
            x = x + self.attention(i, h)
            h = self.ln_c(x, self.buf(f"b{i}_norm2_w"), self.buf(f"b{i}_norm2_b"))
            h = F.gelu(self.conv(h, self.buf(f"b{i}_fc1_w"), self.buf(f"b{i}_fc1_b")), approximate="tanh")
            x = x + self.conv(h, self.buf(f"b{i}_fc2_w"), self.buf(f"b{i}_fc2_b"))
        x = self.ln_c(x, self.m_norm_w, self.m_norm_b)  # (1, 768, 1, S)
        # 2x2 merge: 4 consecutive tokens -> one 3072-channel token (token-major within the group)
        S4 = self.length // 4
        x = x.reshape(HIDDEN, S4, 4).permute(2, 0, 1).reshape(1, 4 * HIDDEN, 1, S4)
        x = F.gelu(self.conv(x, self.m_fc1_w, self.m_fc1_b))
        x = self.conv(x, self.m_fc2_w, self.m_fc2_b)  # (1, 1024, 1, S/4)
        return x.reshape(OUT, S4).transpose(0, 1)  # (S/4, 1024)

    def forward(self, patches):
        return self.forward_seq(patches) if self.layout == "seq" else self.forward_ane(patches)


def load_weights(path: str) -> dict:
    w = np.load(path)
    return {k: w[k] for k in w.files}
