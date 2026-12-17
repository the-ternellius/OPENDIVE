#include <metal_stdlib>
#include <SwiftUI/SwiftUI_Metal.h>
using namespace metal;

// Pip's sea at night: a deep blue water column, marine snow drifting up like stars, faint light from the surface,
// and one breaking wave of bioluminescent plankton made of thousands of light streaks that flow along it and spray
// off its crest. Everything is a function of the pixel, the time and a few numbers, so it costs no CPU.

static float hash21(float2 p) {
    p = fract(p * float2(123.34, 456.21));
    p += dot(p, p + 45.32);
    return fract(p.x * p.y);
}

static float4 hash42(float2 p) {
    float a = hash21(p);
    float b = hash21(p + a * 17.0 + 3.1);
    float c = hash21(p + b * 29.0 + 7.7);
    float d = hash21(p + c * 37.0 + 11.3);
    return float4(a, b, c, d);
}

static float noise(float2 p) {
    float2 i = floor(p), f = fract(p);
    float2 u = f * f * (3.0 - 2.0 * f);
    return mix(mix(hash21(i), hash21(i + float2(1, 0)), u.x),
               mix(hash21(i + float2(0, 1)), hash21(i + float2(1, 1)), u.x), u.y);
}

static float fbm(float2 p) {
    float s = 0.0, a = 0.5;
    for (int i = 0; i < 4; i++) { s += a * noise(p); p = p * 2.03 + 17.1; a *= 0.5; }
    return s;
}

/// Plankton light: mostly cold blue and cyan, warm gold and peach in the dense heart of the wave, a few white.
static float3 plankton(float h, float warm, float3 accent) {
    float3 gold = float3(1.00, 0.80, 0.52);
    float3 peach = mix(float3(1.00, 0.62, 0.50), accent, 0.35);
    float3 cyan = float3(0.50, 0.86, 1.00);
    float3 blue = float3(0.34, 0.52, 1.00);
    float3 cool = mix(blue, cyan, step(0.45, fract(h * 7.0)));
    float3 hot = mix(gold, peach, step(0.62, fract(h * 5.0)));
    float3 c = mix(cool, hot, smoothstep(0.25, 0.70, warm + (h - 0.5) * 0.6));
    return mix(c, float3(0.96, 0.98, 1.0), step(0.94, h) * 0.85);
}

/// One layer of streaks in wave coordinates: `u` runs along the wave (toward the crest), `d` across it.
static float3 streakLayer(float u, float d, float W, float s, float t, float cellU, float cellV, float speed,
                          float sharp, float seed, float density, float bright, float3 accent) {
    float row = floor(d / cellV);
    float rv = d / cellV - row;
    float rowRnd = hash21(float2(row, seed));
    float uu = u - t * speed * (0.55 + 0.9 * rowRnd);
    float vRow = (row + 0.5) * cellV / W;
    // dense and sharp on the inside of the curl, a spray that thins out on the outside
    float env = vRow < 0.0 ? exp(-vRow * vRow * 3.2) : exp(-vRow * vRow * 0.55);
    float clump = smoothstep(0.25, 0.75, noise(float2(uu * 3.0, d * 14.0 + seed)));
    env *= 0.35 + 0.9 * clump;
    float3 acc = float3(0.0);
    for (int k = -2; k <= 0; k++) {
        float col = floor(uu / cellU) + float(k);
        float4 h = hash42(float2(col, row) + seed * 13.1);
        if (h.x > density * env) continue;
        float len = cellU * (0.45 + 1.45 * h.y);
        float start = (col + h.z * 0.65) * cellU;
        float x = (uu - start) / len;  // 0 tail … 1 head
        if (x < 0.0 || x > 1.0) continue;
        float along = smoothstep(0.0, 0.3, x) * (1.0 - smoothstep(0.86, 1.0, x)) * (0.2 + 0.8 * x * x);
        float center = 0.5 + (h.w - 0.5) * 0.6;
        float dv = (rv - center) * sharp;
        float across = exp(-dv * dv);
        float b = pow(0.5 * h.y + 0.5 * h.w, 2.4) * 3.2 + 0.18;
        float warm = 0.50 + 0.55 * exp(-pow((s - 0.25) * 3.0, 2.0)) - 0.30 * clamp(abs(vRow), 0.0, 2.0) + 0.25 * (vRow < 0.0 ? 1.0 : 0.0);
        acc += plankton(fract(h.x * 13.7 + h.w * 3.1), warm, accent) * along * across * b;
    }
    return acc * bright;
}

/// Soft out-of-focus dots of plankton drifting near the wave.
static float3 bokehLayer(float u, float d, float W, float t, float cell, float speed, float seed, float3 accent) {
    float2 g = float2(u - t * speed, d) / cell;
    float2 id = floor(g);
    float2 f = fract(g);
    float4 h = hash42(id + seed);
    float v = (id.y + 0.5) * cell / W;
    float env = exp(-v * v * 0.35);
    if (h.x > 0.35 * env) return float3(0.0);
    float2 c = float2(0.25 + 0.5 * h.y, 0.25 + 0.5 * h.z);
    float r = 0.10 + 0.22 * h.w;
    float dist = length(f - c);
    float disc = smoothstep(r, r * 0.55, dist);
    float ring = smoothstep(r, r * 0.86, dist) - smoothstep(r * 0.86, r * 0.6, dist);
    float tw = 0.6 + 0.4 * sin(t * (0.6 + h.y) + h.z * 40.0);
    return plankton(h.y, 0.55 - 0.2 * abs(v), accent) * (disc * 0.16 + ring * 0.10) * tw * (0.35 + h.w);
}

[[ stitchable ]] half4 deepSea(float2 p, half4 color, float2 size, float t, float4 cam, float4 look, float4 focus, half4 accentIn) {
    float3 accent = float3(accentIn.rgb);
    float wave = look.x;      // how much of the wave shows, 0…1
    float energy = look.y;    // the user's voice, 0…1
    float calm = look.z;      // how much the wave quiets down under the words (the focus ellipse)
    float glow = look.w;      // the wave's overall brightness

    float2 q = (p - size * 0.5) / size.y;  // height units, centre origin, y down

    // --- the water column
    float depth = smoothstep(-0.65, 0.75, q.y);
    float3 col = mix(float3(0.045, 0.125, 0.235), float3(0.012, 0.040, 0.095), depth);
    float clouds = fbm(q * 1.6 + float2(t * 0.010, -t * 0.006));
    col += float3(0.02, 0.07, 0.14) * smoothstep(0.35, 0.85, clouds) * (1.0 - depth * 0.6);
    // light from the surface, far above, in slow shafts
    float ray = noise(float2((q.x + q.y * 0.35) * 7.0 + t * 0.05, t * 0.03));
    ray = pow(ray, 3.0) * smoothstep(0.55, -0.55, q.y);
    col += float3(0.10, 0.22, 0.36) * ray * 0.32;
    col += float3(0.05, 0.14, 0.26) * smoothstep(0.9, -0.6, q.y) * 0.35 * exp(-q.x * q.x * 1.4);

    // --- marine snow, two depths, drifting up and twinkling
    for (int layer = 0; layer < 2; layer++) {
        float scale = layer == 0 ? 46.0 : 24.0;
        float2 sp = (q + float2(cam.x * 0.08 * (1.0 + layer), t * (0.004 + 0.004 * layer))) * scale;
        float2 id = floor(sp);
        float4 h = hash42(id + float(layer) * 91.0);
        if (h.x < 0.22) {
            float2 c = float2(0.2 + 0.6 * h.y, 0.2 + 0.6 * h.z);
            float dist = length(fract(sp) - c);
            float r = (layer == 0 ? 0.045 : 0.06) + 0.05 * h.w;
            float tw = 0.45 + 0.55 * sin(t * (0.8 + 1.7 * h.y) + h.w * 30.0);
            float star = smoothstep(r, 0.0, dist) * (0.25 + 0.75 * tw);
            col += mix(float3(0.55, 0.75, 1.0), float3(1.0, 0.9, 0.75), step(0.8, h.w)) * star * (layer == 0 ? 0.35 : 0.55);
        }
    }

    // --- the wave, in its own frame: the camera moves, turns and zooms it
    float cr = cos(cam.w), sr = sin(cam.w);
    float2 w = (q - cam.xy) / max(cam.z, 0.05);
    w = float2(cr * w.x + sr * w.y, -sr * w.x + cr * w.y);
    // a logarithmic spiral: wide tail at the lower right, rising on the left, curling over into its crest
    const float theta0 = 0.35;
    const float turn = 5.5;       // radians from tail to crest
    const float R0 = 0.9;
    const float k = 0.249;
    float phi = atan2(w.y, w.x);
    float delta = phi - theta0;
    delta = delta - 6.2831853 * floor(delta / 6.2831853);  // 0 … 2π
    float rho = length(w);
    float3 light = float3(0.0);
    if (delta > turn + 0.45) delta -= 6.2831853;  // past the crest's gap: the tail, running on beyond its start
    if (wave > 0.001) {
        float s = clamp(delta / turn, 0.0, 1.0);
        float R = R0 * exp(-k * delta);
        // the wave breathes and swells with the voice
        R *= 1.0 + 0.015 * sin(t * 0.5 + delta * 2.0) + 0.04 * energy * sin(t * 6.0 - delta * 5.0);
        float d = rho - R;
        float W = mix(0.24, 0.05, smoothstep(0.12, 1.0, s)) * (0.75 + 0.25 * smoothstep(0.0, 0.12, s));
        float u = R0 / k * (1.0 - exp(-k * delta));
        float v = d / W;
        float alongEnv = smoothstep(turn + 0.45 - 6.2831853, 0.3, delta) * (1.0 - smoothstep(turn + 0.1, turn + 0.45, delta))
            * (0.55 + 0.45 * smoothstep(0.0, 0.2, s)) * (1.0 - smoothstep(0.86, 1.06, s)) * (1.0 + 0.6 * exp(-pow((s - 0.28) * 4.0, 2.0)));
        float speed = 0.06;
        // the heart of the wave: a soft volume of light under the streaks
        float body = exp(-v * v * (v < 0.0 ? 2.2 : 0.9));
        float3 bodyCol = mix(float3(0.10, 0.28, 0.75), mix(float3(1.0, 0.70, 0.50), accent, 0.3), smoothstep(0.45, 0.0, s) * 0.55);
        light += bodyCol * body * 0.34 * (1.0 + energy * 1.5);
        light += float3(0.25, 0.45, 0.9) * exp(-v * v * 0.25) * 0.07;  // the wide halo
        // streaks: fine and sharp, then wider and softer
        light += streakLayer(u, d, W, s, t, 0.070, 0.0030, speed * 1.2, 2.4, 1.0, 0.95, 1.15, accent);
        light += streakLayer(u, d, W, s, t, 0.120, 0.0065, speed * 0.9, 1.8, 7.0, 0.80, 0.75, accent);
        light += streakLayer(u, d, W, s, t, 0.200, 0.0160, speed * 0.6, 1.3, 19.0, 0.60, 0.40, accent);
        light += bokehLayer(u, d, W, t, 0.035, speed * 0.5, 3.0, accent);
        // a pulse that runs along the wave when the user speaks
        float pulse = exp(-pow(fract(u * 0.6 - t * 0.35) - 0.5, 2.0) * 60.0) * energy;
        light *= 1.0 + pulse * 2.5;
        // the crest breaks up into spray
        light *= alongEnv;
        light *= wave * glow;
        // under the words the sea is calm: the wave's light softens in an ellipse around them
        float2 fq = (q - focus.xy) / max(focus.zw, float2(0.01));
        light *= 1.0 - calm * exp(-dot(fq, fq) * 1.6);
    }
    col += light;

    // --- finish: tone, vignette, grain
    col = 1.0 - exp(-col * 1.15);
    float vig = smoothstep(1.30, 0.30, length(q * float2(0.80, 1.05)));
    col *= mix(0.55, 1.0, vig);
    col += (hash21(p * 0.73 + fract(t * 7.0) * 113.0) - 0.5) * 0.028;
    return half4(half3(max(col, 0.0)), 1.0);
}
