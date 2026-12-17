#include <metal_stdlib>
#include <SwiftUI/SwiftUI_Metal.h>
using namespace metal;

// Peep's sea at night: a deep blue water column, marine snow drifting up like stars, faint light from the surface,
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


// --- the glows: one per scene after the first, from the references (halftone dots, an eclipse orb, light bars on
// a horizon, a soft gradient square, light rising from below, lit glass tiles). Each is placed by `spot`
// (centre x, y, scale) and drawn only while its weight is above zero.

static float sdRound(float2 p, float2 b, float r) {
    float2 d = abs(p) - b + r;
    return length(max(d, 0.0)) + min(max(d.x, d.y), 0.0) - r;
}

/// A halftone field: dots on a grid that swell and brighten toward the glow's heart, blue on one side, coral on
/// the other, with a soft bloom under them.
static float3 dotsGlow(float2 q, float4 spot, float t, float3 accent) {
    float cell = 0.028;
    float2 g = q / cell;
    float2 id = floor(g) + 0.5;
    float2 c = id * cell;
    float2 rel = (c - spot.xy) / spot.z;
    float2 e = rel * float2(0.85, 1.35);
    float field = exp(-dot(e, e) * 3.2);
    field *= 0.6 + 0.4 * noise(c * 2.6 + float2(t * 0.06, -t * 0.04));
    float shimmer = 0.8 + 0.2 * sin(t * 0.9 - (c.x - c.y) * 7.0);
    float r = cell * 0.44 * smoothstep(0.04, 0.95, field);
    float d = length(g - id) * cell;
    float dotMask = smoothstep(r + cell * 0.06, max(r - cell * 0.10, 0.0), d) * step(0.001, r);
    float3 blue = float3(0.16, 0.50, 1.00);
    float3 warm = mix(float3(1.00, 0.46, 0.30), accent, 0.45);
    float3 col = mix(blue, warm, smoothstep(-0.55, 0.55, rel.x + 0.3 * rel.y));
    float2 rq = (q - spot.xy) / spot.z * float2(0.85, 1.35);
    float bloom = exp(-dot(rq, rq) * 2.6) * 0.12;
    return col * (dotMask * 1.5 * (0.25 + 0.75 * field) * shimmer + bloom);
}

/// An eclipse around a screen: a rounded rectangle just outside the screen's edge (`box`: half size, in height
/// units), with a thin rim that burns warm all round and white along the top, a halo that fades outward, and faint
/// light inside it.
static float3 eclipseRect(float2 p, float2 box, float t, float3 accent) {
    const float corner = 0.055;
    float sd = sdRound(p, box, corner);
    float y = clamp(p.y / box.y, -1.0, 1.0);
    float top = smoothstep(0.15, -1.0, y);
    float3 warm = mix(float3(1.00, 0.48, 0.22), accent, 0.35);
    float3 rimCol = mix(warm, float3(1.00, 0.93, 0.86), top);
    float ring = exp(-pow(sd / 0.006, 2.0));
    float halo = exp(-max(sd, 0.0) / 0.07) * smoothstep(-0.02, 0.004, sd);
    float wide = exp(-max(sd, 0.0) / 0.22) * smoothstep(-0.02, 0.01, sd);
    float3 inner = mix(float3(0.02, 0.05, 0.14), mix(float3(0.55, 0.45, 0.85), warm, 0.4), smoothstep(-0.2, 1.0, y));
    float inside = smoothstep(0.004, -0.004, sd);
    float breathe = 0.92 + 0.08 * sin(t * 0.55);
    return (inner * inside * 0.45 + rimCol * (ring * (0.55 + 1.2 * top) + halo * 0.55) + warm * wide * 0.10) * breathe;
}

/// Light bars on a horizon: soft columns of colour rising from a bright line and mirrored below it, taller while
/// the user speaks.
static float3 barsGlow(float2 q, float4 spot, float t, float energy, float3 accent) {
    float2 p = (q - spot.xy) / spot.z;
    const float n = 6.0;
    const float span = 1.7;
    float x = (p.x + span * 0.5) / span * n;
    float i = floor(x);
    float fx = fract(x);
    if (i < 0.0 || i > n - 1.0) return float3(0.0);
    float edges = smoothstep(0.0, 0.035, fx) * smoothstep(1.0, 0.965, fx);
    float3 cols[6] = { float3(0.20, 0.45, 1.00), mix(float3(1.00, 0.40, 0.25), accent, 0.5), float3(1.00, 0.72, 0.30),
                       float3(0.95, 0.94, 1.00), float3(1.00, 0.60, 0.45), float3(0.35, 0.75, 1.00) };
    float3 col = cols[int(i)];
    float wobble = noise(float2(i * 3.7, t * 0.4));
    float h = 0.10 + 0.12 * wobble + 0.32 * energy * (0.55 + 0.45 * sin(t * 6.5 + i * 1.9));
    float up = p.y < 0.0 ? exp(-pow(-p.y / h, 1.7)) * 1.2 : 0.0;
    float down = p.y >= 0.0 ? exp(-pow(p.y / (h * 0.5), 1.25)) * 0.55 : 0.0;
    float line = exp(-pow(p.y / 0.005, 2.0)) * 1.6 + exp(-pow(p.y / 0.03, 2.0)) * 0.35;
    float ends = smoothstep(0.0, 0.6, x) * smoothstep(n, n - 0.6, x);
    return col * (edges * (up + down) * 0.55 + line * mix(0.6, 1.0, edges)) * ends;
}

/// A soft square of light, blue at the top, then violet, peach and a warm base, with blurred edges.
static float3 blobGlow(float2 q, float4 spot, float t, float3 accent) {
    float2 p = (q - spot.xy) / spot.z;
    float breathe = 1.0 + 0.02 * sin(t * 0.5);
    float sd = sdRound(p / breathe, float2(0.34, 0.42), 0.16);
    float body = smoothstep(0.11, -0.10, sd);
    float y = clamp(p.y / 0.42 * 0.5 + 0.5, 0.0, 1.0);
    float3 c = mix(float3(0.02, 0.04, 0.30), float3(0.05, 0.38, 0.98), smoothstep(0.0, 0.32, y));
    c = mix(c, float3(0.62, 0.52, 0.96), smoothstep(0.34, 0.60, y));
    c = mix(c, float3(1.00, 0.64, 0.48), smoothstep(0.60, 0.84, y));
    c = mix(c, mix(float3(1.00, 0.46, 0.14), accent, 0.3), smoothstep(0.84, 1.00, y));
    float side = smoothstep(0.15, 0.34, abs(p.x));
    c = mix(c, c * float3(0.85, 0.75, 1.15), side * 0.6);
    return c * body * 0.85;
}

/// Light rising from the bottom edge in soft, slowly moving columns: violet, then white where it is strongest.
static float3 riseGlow(float2 q, float4 spot, float t, float3 accent) {
    float x = (q.x - spot.x) / spot.z;
    float cols = fbm(float2(x * 2.4 + t * 0.04, t * 0.08));
    float h = (0.30 + 0.22 * cols) * spot.z * exp(-x * x * 0.9);
    float from = 0.5 - q.y;
    float k = exp(-pow(max(from, 0.0) / max(h, 0.02), 1.5));
    float3 violet = mix(float3(0.36, 0.16, 1.00), accent, 0.12);
    float3 col = mix(violet, float3(0.90, 0.86, 1.00), k * k * 0.85);
    return col * k * 0.95;
}

/// Glass tiles in the dark, their rims catching blue light, laid out so the shortcut's keys sit on the middle row;
/// one tile around the keys lights up at a time, as if pressed, never one under a key.
static float3 keyTiles(float2 p, float cell, float keys, float t, float3 accent) {
    float2 g = p / cell;
    float2 id = floor(g);
    float2 f = (fract(g) - 0.5) * cell;
    float sd = sdRound(f, float2(cell * 0.5 - 0.016), 0.05);
    float rim = exp(-pow(sd / 0.006, 2.0));
    float inside = smoothstep(0.004, -0.004, sd);
    float2 e = p * float2(0.75, 1.25);
    float field = exp(-dot(e, e) * 8.0);
    float first = -floor(keys * 0.5);   // the keys' columns: first … first + keys - 1, on row 0
    float step3 = floor(t * 0.45);
    float2 lit = float2(floor(hash21(float2(step3, 1.0)) * 6.0) - 3.0, floor(hash21(float2(step3, 7.0)) * 3.0) - 1.0);
    if (lit.y == 0.0 && lit.x >= first && lit.x <= first + keys - 1.0) lit.y = (hash21(float2(step3, 3.0)) < 0.5) ? -1.0 : 1.0;
    float on = (id.x == lit.x && id.y == lit.y) ? sin(3.14159 * fract(t * 0.45)) : 0.0;
    float topLight = smoothstep(cell * 0.5, -cell * 0.5, f.y + f.x * 0.5);
    float3 blue = float3(0.12, 0.38, 1.00);
    float3 col = blue * (rim * (0.30 + 0.70 * topLight) * 0.65 + inside * 0.05) * field;
    col += mix(blue, accent, 0.35) * on * (rim * 1.2 + inside * 0.35 * (0.5 + topLight)) * (0.6 + field);
    col += blue * exp(-dot(p, p) * 2.2) * 0.06;
    return col;
}

/// The light behind a demo screen, drawn as part of the screen's own view so it appears, moves and scales with it.
/// `shape`: the screen's half width and height in points, and which light (0: the eclipse, 1: the soft square).
[[ stitchable ]] half4 screenGlow(float2 p, half4 color, float2 size, float t, float4 shape, half4 accentIn) {
    float3 accent = float3(accentIn.rgb);
    float2 q = (p - size * 0.5) / 720.0;
    float3 c = shape.z < 0.5 ? eclipseRect(q, shape.xy / 720.0 + 0.022, t, accent)
                             : blobGlow(q, float4(0.0, 0.02, 1.0, 0.0), t, accent);
    c = max(c, 0.0);
    return half4(half3(c), half(clamp(max(c.r, max(c.g, c.b)), 0.0, 1.0)));  // light only: clear where it is dark
}

/// The tiles under the shortcut's keys, drawn behind the keys' row. `grid`: tile size in points and the number of keys.
[[ stitchable ]] half4 keyTilesGlow(float2 p, half4 color, float2 size, float t, float4 grid, half4 accentIn) {
    float3 accent = float3(accentIn.rgb);
    float cell = grid.x / 720.0;
    float2 q = (p - size * 0.5) / 720.0;
    if (fmod(grid.y, 2.0) > 0.5) q.x += cell * 0.5;   // an odd number of keys: one tile sits in the middle
    q.y += cell * 0.5;                                // the keys' row is centred
    float3 c = max(keyTiles(q, cell, grid.y, t, accent), 0.0);
    return half4(half3(c), half(clamp(max(c.r, max(c.g, c.b)), 0.0, 1.0)));
}

[[ stitchable ]] half4 deepSea(float2 p, half4 color, float2 size, float t, float4 cam, float4 look, float4 focus, float4 glowA, float4 glowB, float4 spot, half4 accentIn) {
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

    // --- this scene's glow (between scenes, two of them crossfade while the spot moves); the water darkens
    // under a glow so it reads as light in the deep, as in the references
    float glowSum = clamp(glowA.x + glowA.z + glowB.x + glowB.z, 0.0, 1.0);
    col *= 1.0 - 0.5 * glowSum;
    float3 g = float3(0.0);
    if (glowA.x > 0.001) g += dotsGlow(q, float4(0.0, 0.04, 1.25, 0.0), t, accent) * glowA.x;
    if (glowA.z > 0.001) g += barsGlow(q, spot, t, energy, accent) * glowA.z;
    if (glowB.x > 0.001) g += riseGlow(q, float4(0.0, 0.0, 1.0, 0.0), t, accent) * glowB.x;
    float2 gq = (q - focus.xy) / max(focus.zw, float2(0.01));
    g *= 1.0 - calm * 0.75 * exp(-dot(gq, gq) * 1.6);
    col += g;

    // --- finish: tone, vignette, grain
    col = 1.0 - exp(-col * 1.15);
    float vig = smoothstep(1.30, 0.30, length(q * float2(0.80, 1.05)));
    col *= mix(0.55, 1.0, vig);
    col += (hash21(p * 0.73 + fract(t * 7.0) * 113.0) - 0.5) * 0.028;
    return half4(half3(max(col, 0.0)), 1.0);
}
