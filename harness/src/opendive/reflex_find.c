/* The reflex's search for a flat (one-color) target, in C: the same arithmetic as opendive.reflex.match_coarse's
 * flat branch, without its ~20 numpy calls. The reflex searches once per frame, ~8 ms apart, and the core it runs on
 * has gone idle in between: there numpy's per-call overhead made the search 1.2-1.7 ms instead of 0.27 ms.
 *
 * Built on first use by opendive.reflex (cc -O3 -shared) into ~/Library/Caches/OPENDIVE; without a compiler the
 * reflex keeps the numpy search.
 */
#include <math.h>
#include <stdint.h>

/* origin: the first sampled BGRA pixel; row_stride, col_stride: bytes between sampled rows and columns.
 * ih x iw sampled pixels; (r, g, b): the target's color; th x tw: the target's box in sampled pixels.
 * work: at least (ih + 1) * (iw + 1) + (ih - th + 1) * (iw - tw + 1) doubles.
 * out: best row, best column, best rmse, second-best rmse away from the best (INFINITY when there is none).
 * Returns 0, or -1 when the region is smaller than the box. */
int opendive_find_flat(const uint8_t *origin, long row_stride, long col_stride, int ih, int iw, double r, double g,
                       double b, int th, int tw, double *work, double *out) {
    if (ih < th || iw < tw || th <= 0 || tw <= 0) return -1;
    const int stride = iw + 1;
    double *integral = work; /* (ih + 1) x (iw + 1), first row and column zero */
    for (int j = 0; j <= iw; j++) integral[j] = 0.0;
    for (int i = 0; i < ih; i++) {
        const uint8_t *row = origin + (long)i * row_stride;
        double *above = integral + (long)i * stride, *here = integral + (long)(i + 1) * stride;
        double run = 0.0;
        here[0] = 0.0;
        for (int j = 0; j < iw; j++) {
            const uint8_t *p = row + (long)j * col_stride; /* B, G, R, A */
            double dr = p[2] - r, dg = p[1] - g, db = p[0] - b;
            run += dr * dr + dg * dg + db * db;
            here[j + 1] = above[j + 1] + run;
        }
    }
    const int oh = ih - th + 1, ow = iw - tw + 1;
    double *rmse = integral + (long)(ih + 1) * stride;
    const double scale = 1.0 / (double)(th * tw * 3);
    int best_i = 0, best_j = 0;
    double best = INFINITY;
    for (int i = 0; i < oh; i++) {
        const double *top = integral + (long)i * stride, *bottom = integral + (long)(i + th) * stride;
        for (int j = 0; j < ow; j++) {
            double ssd = bottom[j + tw] - top[j + tw] - bottom[j] + top[j];
            double value = sqrt((ssd > 0.0 ? ssd : 0.0) * scale);
            rmse[(long)i * ow + j] = value;
            if (value < best) best = value, best_i = i, best_j = j;
        }
    }
    double second = INFINITY;
    for (int i = 0; i < oh; i++) {
        int near_row = i >= best_i - th && i <= best_i + th;
        for (int j = 0; j < ow; j++) {
            if (near_row && j >= best_j - tw && j <= best_j + tw) continue;
            double value = rmse[(long)i * ow + j];
            if (value < second) second = value;
        }
    }
    out[0] = best_i, out[1] = best_j, out[2] = best, out[3] = second;
    return 0;
}
