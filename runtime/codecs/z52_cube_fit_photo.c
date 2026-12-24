#include "z52_cube_fit_internal.h"

/* Fast atan2f(y, x) returning [-pi, pi], max error < 0.0005 rad, zero libm */
static float cf_atan2f(float y, float x) {
    const float k_pi   = 3.14159265f;
    const float k_pi2  = 1.57079633f;
    float ax = cf_fabs(x);
    float ay = cf_fabs(y);
    if (ax < 1e-9f && ay < 1e-9f) return 0.0f;
    float a = (ax > ay) ? (ay / ax) : (ax / ay);
    float s = a * a;
    float r = ((-0.0464964749f * s + 0.15931422f) * s - 0.327622764f) * s * a + a;
    if (ay > ax) r = k_pi2 - r;
    if (x < 0.0f) r = k_pi - r;
    if (y < 0.0f) r = -r;
    return r;
}


/* ============================================================================
 * 4. Photo LUT: OKLab MIPU 2A Fitter (4 Strengths x 800 B z52_mipu_grade_t)
 *    Implements simulation-verified `oklab_compact` (within 0.01 dE00 of PC!)
 * ============================================================================ */

static const float k_skin_anchors[8][3] = {
    { 0.451f, 0.322f, 0.267f }, { 0.761f, 0.588f, 0.510f },
    { 0.839f, 0.659f, 0.525f }, { 0.910f, 0.776f, 0.698f },
    { 0.655f, 0.467f, 0.369f }, { 0.569f, 0.396f, 0.329f },
    { 0.820f, 0.686f, 0.592f }, { 0.365f, 0.251f, 0.204f },
};

/* Precomputed 32 boundary rays (cos(i*pi/16), sin(i*pi/16)) and sin(pi/16) */
static const float k_ray_cos[32] = {
     1.000000f,  0.980785f,  0.923880f,  0.831470f,  0.707107f,  0.555570f,  0.382683f,  0.195090f,
     0.000000f, -0.195090f, -0.382683f, -0.555570f, -0.707107f, -0.831470f, -0.923880f, -0.980785f,
    -1.000000f, -0.980785f, -0.923880f, -0.831470f, -0.707107f, -0.555570f, -0.382683f, -0.195090f,
     0.000000f,  0.195090f,  0.382683f,  0.555570f,  0.707107f,  0.831470f,  0.923880f,  0.980785f,
};
static const float k_ray_sin[32] = {
     0.000000f,  0.195090f,  0.382683f,  0.555570f,  0.707107f,  0.831470f,  0.923880f,  0.980785f,
     1.000000f,  0.980785f,  0.923880f,  0.831470f,  0.707107f,  0.555570f,  0.382683f,  0.195090f,
     0.000000f, -0.195090f, -0.382683f, -0.555570f, -0.707107f, -0.831470f, -0.923880f, -0.980785f,
    -1.000000f, -0.980785f, -0.923880f, -0.831470f, -0.707107f, -0.555570f, -0.382683f, -0.195090f,
};
#define CF_RAY_DET 0.19509032f

static inline float mipu_eval_rgb65(const uint16_t tbl[65], float x) {
    float pos = cf_clamp01(x) * 64.0f;
    uint32_t i = (uint32_t)pos;
    if (i >= 64u) return (float)tbl[64] * (1.0f / 4095.0f);
    float f = pos - (float)i;
    return ((float)tbl[i] + ((float)tbl[i + 1u] - (float)tbl[i]) * f) * (1.0f / 4095.0f);
}

static float mipu_inv_rgb65(const uint16_t tbl[65], float y) {
    float target = cf_clamp01(y) * 4095.0f;
    if (target <= (float)tbl[0]) return 0.0f;
    if (target >= (float)tbl[64]) return 1.0f;
    for (uint32_t i = 0u; i < 64u; i++) {
        if (target <= (float)tbl[i + 1u] || i == 63u) {
            float dy = (float)tbl[i + 1u] - (float)tbl[i];
            float t = (dy > 0.5f) ? cf_clamp01((target - (float)tbl[i]) / dy) : 0.0f;
            return ((float)i + t) * (1.0f / 64.0f);
        }
    }
    return 1.0f;
}

static void mipu_forward_rgb(
    float r, float g, float b,
    const int16_t cmat[9], const uint16_t rgb65[3][65], const int16_t cpxs[6][32],
    float *or_, float *og, float *ob) {
    float lr = cf_srgb_eotf(r), lg = cf_srgb_eotf(g), lb = cf_srgb_eotf(b);
    float mr = cf_clamp01(((float)cmat[0]*lr + (float)cmat[1]*lg + (float)cmat[2]*lb) * (1.0f / 1024.0f));
    float mg = cf_clamp01(((float)cmat[3]*lr + (float)cmat[4]*lg + (float)cmat[5]*lb) * (1.0f / 1024.0f));
    float mb = cf_clamp01(((float)cmat[6]*lr + (float)cmat[7]*lg + (float)cmat[8]*lb) * (1.0f / 1024.0f));
    float gr = mipu_eval_rgb65(rgb65[0], cf_srgb_oetf(mr));
    float gg = mipu_eval_rgb65(rgb65[1], cf_srgb_oetf(mg));
    float gb = mipu_eval_rgb65(rgb65[2], cf_srgb_oetf(mb));
    float y, cb, cr;
    cf_rgb_to_ycbcr(gr, gg, gb, &y, &cb, &cr);
    float u = cb - 128.0f, v = cr - 128.0f;
    float ang = cf_atan2f(v, u);
    if (ang < 0.0f) ang += 6.2831853f;
    uint32_t sec = ((uint32_t)(ang * (16.0f / 3.14159265f))) & 31u;
    float nu = ((float)cpxs[0][sec] * u + (float)cpxs[1][sec] * v) * (1.0f / 256.0f);
    float nv = ((float)cpxs[2][sec] * u + (float)cpxs[3][sec] * v) * (1.0f / 256.0f);
    float dy = ((float)cpxs[4][sec] * u + (float)cpxs[5][sec] * v) * (1.0f / 256.0f);
    cf_ycbcr_to_rgb(y + dy, 128.0f + nu, 128.0f + nv, or_, og, ob);
}

typedef struct mipu_sample {
    float r, g, b, w;
    float yt, ut, vt;
} mipu_sample_t;

typedef struct mipu_eval_pt {
    float r, g, b, w;
    cf_oklab_t ref_ok;
} mipu_eval_pt_t;

static void mipu_fit_continuous_cpxs(
    const int16_t cm[9], const uint16_t curves[3][65],
    const mipu_sample_t *samps, uint32_t ns,
    int16_t out_cpxs[6][32]) {
    float diag[32], edge[32], rhs[3][32];
    for (uint32_t i = 0u; i < 32u; i++) {
        diag[i] = 80.0f; edge[i] = 0.0f;
        rhs[0][i] = 0.0f; rhs[1][i] = 0.0f; rhs[2][i] = 0.0f;
    }
    for (uint32_t k = 0u; k < ns; k++) {
        const mipu_sample_t *s = &samps[k];
        float lr = cf_srgb_eotf(s->r), lg = cf_srgb_eotf(s->g), lb = cf_srgb_eotf(s->b);
        float mr = cf_clamp01(((float)cm[0]*lr + (float)cm[1]*lg + (float)cm[2]*lb) * (1.0f / 1024.0f));
        float mg = cf_clamp01(((float)cm[3]*lr + (float)cm[4]*lg + (float)cm[5]*lb) * (1.0f / 1024.0f));
        float mb = cf_clamp01(((float)cm[6]*lr + (float)cm[7]*lg + (float)cm[8]*lb) * (1.0f / 1024.0f));
        float gr = mipu_eval_rgb65(curves[0], cf_srgb_oetf(mr));
        float gg = mipu_eval_rgb65(curves[1], cf_srgb_oetf(mg));
        float gb = mipu_eval_rgb65(curves[2], cf_srgb_oetf(mb));
        float y, cb, cr;
        cf_rgb_to_ycbcr(gr, gg, gb, &y, &cb, &cr);
        float u = cb - 128.0f, v = cr - 128.0f;
        float ang = cf_atan2f(v, u);
        if (ang < 0.0f) ang += 6.2831853f;
        uint32_t i = ((uint32_t)(ang * (16.0f / 3.14159265f))) & 31u;
        uint32_t j = (i + 1u) & 31u;
        float x = k_ray_cos[i], z = k_ray_sin[i];
        float xx = k_ray_cos[j], zz = k_ray_sin[j];
        float a = (u * zz - v * xx) * (1.0f / CF_RAY_DET);
        float b = (v * x - u * z) * (1.0f / CF_RAY_DET);
        float weight = s->w * 64.0f / (24.0f + cf_sqrtf(u * u + v * v));
        diag[i] += weight * a * a;
        diag[j] += weight * b * b;
        edge[i] += weight * a * b;
        float err[3] = { s->ut - u, s->vt - v, s->yt - y };
        for (int ch = 0; ch < 3; ch++) {
            rhs[ch][i] += weight * a * err[ch];
            rhs[ch][j] += weight * b * err[ch];
        }
    }

    for (int ch = 0; ch < 3; ch++) {
        float nodes[32];
        for (uint32_t i = 0u; i < 32u; i++) nodes[i] = 0.0f;
        for (int sw = 0; sw < 12; sw++) {
            for (uint32_t i = 0u; i < 32u; i++) {
                uint32_t j = (i + 1u) & 31u;
                uint32_t im1 = (i - 1u) & 31u;
                uint32_t im2 = (i - 2u) & 31u;
                uint32_t ip2 = (i + 2u) & 31u;
                float smooth = 4.0f * (nodes[im1] + nodes[j]) - nodes[im2] - nodes[ip2];
                nodes[i] = (rhs[ch][i] - edge[im1] * nodes[im1] - edge[i] * nodes[j] + 180.0f * smooth)
                           / (diag[i] + 1080.0f);
            }
        }
        int32_t lim = (ch == 2) ? 512 : 1024;
        for (uint32_t i = 0u; i < 32u; i++) {
            uint32_t j = (i + 1u) & 31u;
            float du = (nodes[i] * k_ray_sin[j] - nodes[j] * k_ray_sin[i]) * (1.0f / CF_RAY_DET);
            float dv = (nodes[j] * k_ray_cos[i] - nodes[i] * k_ray_cos[j]) * (1.0f / CF_RAY_DET);
            int32_t q0 = cf_iround(256.0f * (du + ((ch == 0) ? 1.0f : 0.0f)));
            int32_t q1 = cf_iround(256.0f * (dv + ((ch == 1) ? 1.0f : 0.0f)));
            if (q0 < -lim) q0 = -lim; if (q0 > lim) q0 = lim;
            if (q1 < -lim) q1 = -lim; if (q1 > lim) q1 = lim;
            out_cpxs[ch * 2][i]     = (int16_t)q0;
            out_cpxs[ch * 2 + 1][i] = (int16_t)q1;
        }
    }
}

static void mipu_precomp_neutral(
    const int16_t cm[9], uint16_t rgb65[3][65], const int16_t cpxs[6][32],
    const float neut[65][3]) {
    for (int it = 0; it < 6; it++) {
        for (uint32_t k = 0u; k < 65u; k++) {
            float t = (float)k * (1.0f / 64.0f);
            float hr, hg, hb;
            mipu_forward_rgb(t, t, t, cm, rgb65, cpxs, &hr, &hg, &hb);
            float tr[3] = { neut[k][0] - hr, neut[k][1] - hg, neut[k][2] - hb };
            for (int ch = 0; ch < 3; ch++) {
                int32_t v = (int32_t)rgb65[ch][k] + cf_iround(0.65f * tr[ch] * 4095.0f);
                if (v < 0) v = 0; if (v > 4095) v = 4095;
                rgb65[ch][k] = (uint16_t)v;
            }
        }
    }
}

static void cf_eval_mixed(const uint8_t *rgb17, float s_mix, float r, float g, float b, float *or_, float *og, float *ob) {
    float tr, tg, tb;
    z52_cf_eval_rgb17(rgb17, r, g, b, &tr, &tg, &tb);
    if (s_mix >= 0.999f) { *or_ = tr; *og = tg; *ob = tb; return; }
    *or_ = cf_clamp01(r + s_mix * (tr - r));
    *og  = cf_clamp01(g + s_mix * (tg - g));
    *ob  = cf_clamp01(b + s_mix * (tb - b));
}

static uint32_t mipu_build_eval_pts(const uint8_t *rgb17, float s_mix, mipu_eval_pt_t *epts) {
    uint32_t ne = 0u;
    uint32_t rng = 0x26011337u;
    for (uint32_t i = 0u; i < 128u; i++) {
        rng = rng * 1664525u + 1013904223u; float r = (float)(rng >> 16u) * (1.0f / 65535.0f);
        rng = rng * 1664525u + 1013904223u; float g = (float)(rng >> 16u) * (1.0f / 65535.0f);
        rng = rng * 1664525u + 1013904223u; float b = (float)(rng >> 16u) * (1.0f / 65535.0f);
        float tr, tg, tb;
        cf_eval_mixed(rgb17, s_mix, r, g, b, &tr, &tg, &tb);
        epts[ne].r = r; epts[ne].g = g; epts[ne].b = b; epts[ne].w = 1.0f;
        epts[ne].ref_ok = cf_srgb_to_oklab(tr, tg, tb);
        ne++;
    }
    for (uint32_t sk = 0u; sk < 8u; sk++) {
        float r = k_skin_anchors[sk][0], g = k_skin_anchors[sk][1], b = k_skin_anchors[sk][2];
        float tr, tg, tb;
        cf_eval_mixed(rgb17, s_mix, r, g, b, &tr, &tg, &tb);
        epts[ne].r = r; epts[ne].g = g; epts[ne].b = b; epts[ne].w = 4.0f;
        epts[ne].ref_ok = cf_srgb_to_oklab(tr, tg, tb);
        ne++;
    }
    return ne;
}

static float mipu_score_oklab(
    const mipu_eval_pt_t *pts, uint32_t npts,
    const int16_t cm[9], const uint16_t curves[3][65], const int16_t cpxs[6][32]) {
    float tot = 0.0f;
    for (uint32_t i = 0u; i < npts; i++) {
        float gr, gg, gb;
        mipu_forward_rgb(pts[i].r, pts[i].g, pts[i].b, cm, curves, cpxs, &gr, &gg, &gb);
        tot += pts[i].w * cf_oklab_dist(pts[i].ref_ok, cf_srgb_to_oklab(gr, gg, gb));
    }
    return tot;
}

typedef struct {
    float          neut[65][3];
    mipu_sample_t  interior[224];
    mipu_eval_pt_t epts[136];
} mipu_fit_work_t;

_Static_assert(sizeof(mipu_fit_work_t) <= Z52_CUBE_FIT_WORK_SIZE,
               "mipu_fit_work_t exceeds 16 KiB fitting workspace");

static void mipu_fit_one_strength(const uint8_t *rgb17, float s_mix, z52_mipu_grade_t *out_grade) {
    mipu_fit_work_t *wk = (mipu_fit_work_t *)(uintptr_t)Z52_CUBE_FIT_WORK_VA;
    float (*neut)[3] = wk->neut;
    uint16_t rgb65[3][65], avg_curve[65];
    for (uint32_t k = 0u; k < 65u; k++) {
        float t = (float)k * (1.0f / 64.0f);
        cf_eval_mixed(rgb17, s_mix, t, t, t, &neut[k][0], &neut[k][1], &neut[k][2]);
        for (int ch = 0; ch < 3; ch++) {
            int32_t v = cf_iround(neut[k][ch] * 4095.0f);
            rgb65[ch][k] = (uint16_t)((v < 0) ? 0 : ((v > 4095) ? 4095 : v));
        }
        avg_curve[k] = (uint16_t)((rgb65[0][k] + rgb65[1][k] + rgb65[2][k] + 1u) / 3u);
    }

    /* Monochrome detection */
    static const float k_sat_probes[6][3] = {
        {0.85f,0.15f,0.15f}, {0.15f,0.85f,0.15f}, {0.15f,0.15f,0.85f},
        {0.85f,0.85f,0.15f}, {0.15f,0.85f,0.85f}, {0.85f,0.15f,0.85f},
    };
    float max_chr = 0.0f;
    for (int i = 0; i < 6; i++) {
        float or_, og, ob, oy, ocb, ocr, ny, ncb, ncr;
        cf_eval_mixed(rgb17, s_mix, k_sat_probes[i][0], k_sat_probes[i][1], k_sat_probes[i][2], &or_, &og, &ob);
        cf_rgb_to_ycbcr(or_, og, ob, &oy, &ocb, &ocr);
        float nt = cf_clamp01(oy * (1.0f / 255.0f));
        cf_rgb_to_ycbcr(mipu_eval_rgb65(rgb65[0], nt), mipu_eval_rgb65(rgb65[1], nt), mipu_eval_rgb65(rgb65[2], nt),
                        &ny, &ncb, &ncr);
        float dc = cf_fabs(ocb - ncb); if (dc > max_chr) max_chr = dc;
        dc = cf_fabs(ocr - ncr);       if (dc > max_chr) max_chr = dc;
    }
    int is_mono = (max_chr <= 5.0f) ? 1 : 0;

    int16_t cmat[9] = { 1024, 0, 0, 0, 1024, 0, 0, 0, 1024 };
    int16_t cpxs[6][32];
    for (uint32_t i = 0u; i < 32u; i++) {
        cpxs[0][i] = 256; cpxs[1][i] = 0;
        cpxs[2][i] = 0;   cpxs[3][i] = 256;
        cpxs[4][i] = 0;   cpxs[5][i] = 0;
    }

    if (is_mono) {
        cmat[0] = 306; cmat[1] = 601; cmat[2] = 117;
        cmat[3] = 306; cmat[4] = 601; cmat[5] = 117;
        cmat[6] = 306; cmat[7] = 601; cmat[8] = 117;

        /* Optimize nonnegative Q10 RGB channel mixer weights (row-sum = 1024) */
        mipu_eval_pt_t *epts = wk->epts;
        uint32_t ne = mipu_build_eval_pts(rgb17, s_mix, epts);
        float best_loss = mipu_score_oklab(epts, ne, cmat, rgb65, cpxs);
        static const int16_t k_msteps[6] = { 128, 64, 32, 16, 8, 4 };
        static const uint8_t k_pairs[3][2] = { {0u, 1u}, {1u, 2u}, {0u, 2u} };
        for (int si = 0; si < 6; si++) {
            int16_t step = k_msteps[si];
            for (int rep = 0; rep < 2; rep++) {
                int moved = 0;
                for (int pi = 0; pi < 3; pi++) {
                    uint8_t a = k_pairs[pi][0], b = k_pairs[pi][1];
                    for (int sg = 1; sg >= -1; sg -= 2) {
                        int32_t wa = (int32_t)cmat[a] + sg * (int32_t)step;
                        int32_t wb = (int32_t)cmat[b] - sg * (int32_t)step;
                        if (wa < 0 || wb < 0) continue;
                        int16_t cand[9];
                        for (int r = 0; r < 3; r++) {
                            cand[r * 3 + 0] = cmat[0];
                            cand[r * 3 + 1] = cmat[1];
                            cand[r * 3 + 2] = cmat[2];
                            cand[r * 3 + a] = (int16_t)wa;
                            cand[r * 3 + b] = (int16_t)wb;
                        }
                        float loss = mipu_score_oklab(epts, ne, cand, rgb65, cpxs);
                        if (loss + 1e-5f < best_loss) {
                            best_loss = loss;
                            for (int i = 0; i < 9; i++) cmat[i] = cand[i];
                            moved = 1;
                            break;
                        }
                    }
                }
                if (!moved) break;
            }
        }
    } else {
        /* 1. Initial M1 via 5^3 + 8 skin anchors weighted LS */
        float AtA[3][3] = { {0.20f, 0, 0}, {0, 0.20f, 0}, {0, 0, 0.20f} };
        float Atb[3][3] = { {0.20f, 0, 0}, {0, 0.20f, 0}, {0, 0, 0.20f} };
        for (uint32_t idx = 0u; idx < 133u; idx++) {
            float r, g, b, w;
            if (idx < 125u) {
                r = (float)(idx / 25u) * 0.25f;
                g = (float)((idx / 5u) % 5u) * 0.25f;
                b = (float)(idx % 5u) * 0.25f;
                w = 1.0f;
            } else {
                uint32_t sk = idx - 125u;
                r = k_skin_anchors[sk][0]; g = k_skin_anchors[sk][1]; b = k_skin_anchors[sk][2];
                w = 2.5f;
            }
            float tr, tg, tb;
            cf_eval_mixed(rgb17, s_mix, r, g, b, &tr, &tg, &tb);
            float ty = 0.299f * tr + 0.587f * tg + 0.114f * tb;
            if (ty <= 0.03f || ty >= 0.97f) continue;
            float nt = mipu_inv_rgb65(avg_curve, ty);
            float nr = mipu_eval_rgb65(rgb65[0], nt);
            float ng = mipu_eval_rgb65(rgb65[1], nt);
            float nb = mipu_eval_rgb65(rgb65[2], nt);
            float na = (nr + ng + nb) * (1.0f / 3.0f);
            float dr = cf_clamp01(tr - (nr - na));
            float dg = cf_clamp01(tg - (ng - na));
            float db = cf_clamp01(tb - (nb - na));
            float xr[3] = { cf_srgb_eotf(r), cf_srgb_eotf(g), cf_srgb_eotf(b) };
            float yr[3] = {
                cf_srgb_eotf(mipu_inv_rgb65(avg_curve, dr)),
                cf_srgb_eotf(mipu_inv_rgb65(avg_curve, dg)),
                cf_srgb_eotf(mipu_inv_rgb65(avg_curve, db)),
            };
            for (int i = 0; i < 3; i++)
                for (int j = 0; j < 3; j++) {
                    AtA[i][j] += w * xr[i] * xr[j];
                    Atb[j][i] += w * xr[i] * yr[j];
                }
        }
        for (int row = 0; row < 3; row++) {
            float sol[3];
            if (!z52_cf_solve3x3(AtA, Atb[row], sol)) continue;
            int32_t q[3];
            for (int j = 0; j < 3; j++) {
                q[j] = cf_iround(sol[j] * 1024.0f);
                if (q[j] < -4096) q[j] = -4096;
                if (q[j] >  4096) q[j] =  4096;
            }
            q[row] += 1024 - (q[0] + q[1] + q[2]);
            if (q[row] < -4096) q[row] = -4096;
            if (q[row] >  4096) q[row] =  4096;
            cmat[row * 3 + 0] = (int16_t)q[0];
            cmat[row * 3 + 1] = (int16_t)q[1];
            cmat[row * 3 + 2] = (int16_t)q[2];
        }

        /* 2. Build 6^3 + 8 skin interior samples (224 samples) in Z52_CUBE_FIT_WORK_VA */
        mipu_sample_t *interior = wk->interior;
        uint32_t ni = 0u;
        for (uint32_t ir = 0u; ir < 6u; ir++) {
            for (uint32_t ig = 0u; ig < 6u; ig++) {
                for (uint32_t ib = 0u; ib < 6u; ib++) {
                    float r = ((float)ir + 0.48f) * (1.0f / 6.0f);
                    float g = ((float)ig + 0.48f) * (1.0f / 6.0f);
                    float b = ((float)ib + 0.48f) * (1.0f / 6.0f);
                    float tr, tg, tb, yt, cb, cr;
                    cf_eval_mixed(rgb17, s_mix, r, g, b, &tr, &tg, &tb);
                    cf_rgb_to_ycbcr(tr, tg, tb, &yt, &cb, &cr);
                    mipu_sample_t *s = &interior[ni++];
                    s->r = r; s->g = g; s->b = b; s->w = 1.0f;
                    s->yt = yt; s->ut = cb - 128.0f; s->vt = cr - 128.0f;
                }
            }
        }
        for (uint32_t sk = 0u; sk < 8u; sk++) {
            float r = k_skin_anchors[sk][0], g = k_skin_anchors[sk][1], b = k_skin_anchors[sk][2];
            float tr, tg, tb, yt, cb, cr;
            cf_eval_mixed(rgb17, s_mix, r, g, b, &tr, &tg, &tb);
            cf_rgb_to_ycbcr(tr, tg, tb, &yt, &cb, &cr);
            mipu_sample_t *s = &interior[ni++];
            s->r = r; s->g = g; s->b = b; s->w = 3.5f;
            s->yt = yt; s->ut = cb - 128.0f; s->vt = cr - 128.0f;
        }

        /* 3. Build 136 OKLab evaluation points (128 LCG + 8 skin anchors) in Z52_CUBE_FIT_WORK_VA */
        mipu_eval_pt_t *epts = wk->epts;
        uint32_t ne = mipu_build_eval_pts(rgb17, s_mix, epts);

        /* 4. Fit continuous CPXS + neutral precomp for initial M1 */
        uint16_t best_rgb65[3][65];
        int16_t  best_cmat[9], best_cpxs[6][32];
        for (int i = 0; i < 9; i++) best_cmat[i] = cmat[i];
        for (int ch = 0; ch < 3; ch++)
            for (int k = 0; k < 65; k++) best_rgb65[ch][k] = rgb65[ch][k];
        mipu_fit_continuous_cpxs(best_cmat, best_rgb65, interior, ni, best_cpxs);
        mipu_precomp_neutral(best_cmat, best_rgb65, best_cpxs, neut);
        float best_loss = mipu_score_oklab(epts, ne, best_cmat, best_rgb65, best_cpxs);

        /* Screen M1 attenuation factors 0.0 and 0.5 */
        int16_t cand_cm[9], cand_cx[6][32];
        uint16_t cand_rgb65[3][65];
        static const float k_factors[2] = { 0.0f, 0.5f };
        for (int fi = 0; fi < 2; fi++) {
            float fac = k_factors[fi];
            for (int i = 0; i < 9; i++) cand_cm[i] = (int16_t)cf_iround((float)cmat[i] * fac);
            for (int row = 0; row < 3; row++) {
                int32_t s = cand_cm[row*3] + cand_cm[row*3+1] + cand_cm[row*3+2];
                cand_cm[row * 4] = (int16_t)(cand_cm[row * 4] + (1024 - s));
            }
            for (int ch = 0; ch < 3; ch++)
                for (int k = 0; k < 65; k++) cand_rgb65[ch][k] = rgb65[ch][k];
            mipu_fit_continuous_cpxs(cand_cm, cand_rgb65, interior, ni, cand_cx);
            mipu_precomp_neutral(cand_cm, cand_rgb65, cand_cx, neut);
            float loss = mipu_score_oklab(epts, ne, cand_cm, cand_rgb65, cand_cx);
            if (loss < best_loss) {
                best_loss = loss;
                for (int i = 0; i < 9; i++) best_cmat[i] = cand_cm[i];
                for (int ch = 0; ch < 3; ch++)
                    for (int k = 0; k < 65; k++) best_rgb65[ch][k] = cand_rgb65[ch][k];
                for (int r = 0; r < 6; r++)
                    for (int k = 0; k < 32; k++) best_cpxs[r][k] = cand_cx[r][k];
            }
        }

        /* 5. OKLab M1 coordinate descent (refitting continuous CPXS + neutral precomp on each move) */
        static const int16_t k_steps[3] = { 32, 12, 4 };
        static const uint8_t k_off_idx[6] = { 1u, 2u, 3u, 5u, 6u, 7u };
        for (int si = 0; si < 3; si++) {
            int16_t step = k_steps[si];
            for (int oi = 0; oi < 6; oi++) {
                uint8_t idx = k_off_idx[oi];
                uint8_t diag = (uint8_t)((idx / 3u) * 4u);
                for (int sg = 1; sg >= -1; sg -= 2) {
                    int32_t noff = (int32_t)best_cmat[idx] + sg * (int32_t)step;
                    int32_t ndia = (int32_t)best_cmat[diag] - sg * (int32_t)step;
                    if (noff < -2048 || noff > 2048 || ndia < -3072 || ndia > 3072) continue;
                    for (int i = 0; i < 9; i++) cand_cm[i] = best_cmat[i];
                    cand_cm[idx] = (int16_t)noff;
                    cand_cm[diag] = (int16_t)ndia;
                    for (int ch = 0; ch < 3; ch++)
                        for (int k = 0; k < 65; k++) cand_rgb65[ch][k] = rgb65[ch][k];
                    mipu_fit_continuous_cpxs(cand_cm, cand_rgb65, interior, ni, cand_cx);
                    mipu_precomp_neutral(cand_cm, cand_rgb65, cand_cx, neut);
                    float loss = mipu_score_oklab(epts, ne, cand_cm, cand_rgb65, cand_cx);
                    if (loss < best_loss - 1e-5f) {
                        best_loss = loss;
                        for (int i = 0; i < 9; i++) best_cmat[i] = cand_cm[i];
                        for (int ch = 0; ch < 3; ch++)
                            for (int k = 0; k < 65; k++) best_rgb65[ch][k] = cand_rgb65[ch][k];
                        for (int r = 0; r < 6; r++)
                            for (int k = 0; k < 32; k++) best_cpxs[r][k] = cand_cx[r][k];
                        break;
                    }
                }
            }
        }

        for (int i = 0; i < 9; i++) cmat[i] = best_cmat[i];
        for (int ch = 0; ch < 3; ch++)
            for (int k = 0; k < 65; k++) rgb65[ch][k] = best_rgb65[ch][k];
        for (int r = 0; r < 6; r++)
            for (int k = 0; k < 32; k++) cpxs[r][k] = best_cpxs[r][k];
    }

    /* Pack exact 800-byte z52_mipu_grade_t */
    for (int i = 0; i < 9; i++) out_grade->cmat[i] = cmat[i];
    out_grade->_pad0 = 0u;
    for (int ch = 0; ch < 3; ch++)
        for (int k = 0; k < 65; k++) out_grade->rgb65[ch][k] = rgb65[ch][k];
    out_grade->_pad1 = 0u;
    for (int r = 0; r < 6; r++)
        for (int k = 0; k < 32; k++) out_grade->cpxs[r][k] = cpxs[r][k];
    out_grade->flags = Z52_MIPU_GRADE_VALID | (is_mono ? Z52_MIPU_GRADE_MONO : 0u);
}

void z52_cube_fit_mipu_grades(const uint8_t *rgb17, z52_mipu_grade_t out_grades[4]) {
    static const float k_strengths[4] = { 0.25f, 0.50f, 0.75f, 1.00f };
    for (uint32_t i = 0u; i < 4u; i++) {
        mipu_fit_one_strength(rgb17, k_strengths[i], &out_grades[i]);
    }
}


/* ============================================================================
 * Photo Managed Library I/O: .ZPL (3,264 B = 64 B header + 4 x 800 B grades)
 * ============================================================================ */

void z52_zpl_slot_path(uint32_t slot, char *out, uint32_t cap) {
    char num[8];
    z52_strlcpy(out, "Z52\\LIB\\PHOTO\\S", cap);
    z52_fmt_u32(num, sizeof(num), slot, 2u);
    z52_strlcat(out, num, cap);
    z52_strlcat(out, ".ZPL", cap);
}



int32_t z52_zpl_import_cube(
    const z52_fs_dir_item_t *item,
    char                     src_drive,
    uint32_t                 slot,
    z52_zpl_header_t        *out_hdr,
    z52_mipu_grade_t         out_grades[4]) {
    if (!item || slot < 1u || slot > 16u) return Z52_CUBE_ERR_ARG;

    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)Z52_LUT_SCRATCH_LOCK_VA;
    if (__atomic_exchange_n(lock, 1u, __ATOMIC_ACQUIRE) != 0u) return Z52_CUBE_ERR_BUSY;

    uint8_t *rgb17 = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    char title[64];
    uint16_t cube_sz = 0u;
    int32_t rc = z52_cf_stream_parse_cube("IMPORT\\PHOTO", item, src_drive, rgb17, title, sizeof(title), &cube_sz);
    if (rc != Z52_CUBE_OK) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return rc;
    }

    /* First 64 KiB hold the sixteen live grades. Stage one file in the
     * second half of the photo pool under the existing scratch lock. */
    uint8_t *file_buf = (uint8_t *)(uintptr_t)(Z52_LUT_PHOTO_POOL_VA + 16u * 4096u);
    z52_zpl_header_t *hdr = (z52_zpl_header_t *)file_buf;
    uint8_t *gbytes = file_buf + Z52_ZPL_HDR_SIZE;
    for (uint32_t i = 0u; i < Z52_ZPL_HDR_SIZE; i++) file_buf[i] = 0u;
    z52_cube_fit_mipu_grades(rgb17, (z52_mipu_grade_t *)gbytes);
    hdr->magic         = Z52_ZPL_MAGIC;
    hdr->version       = Z52_ZPL_VERSION;
    hdr->grade_count   = Z52_ZPL_GRADE_COUNT;
    hdr->base_profile  = Z52_ZLUT_BASE_NEUTRAL;
    hdr->payload_crc32 = z52_cf_crc32(gbytes, Z52_ZPL_PAYLOAD_SIZE);
    hdr->cube_size     = cube_sz;
    z52_cf_choose_name(title, item->name, hdr->name, sizeof(hdr->name), hdr->short_name, sizeof(hdr->short_name));

    char dst_path[48];
    z52_zpl_slot_path(slot, dst_path, sizeof(dst_path));
    (void)z52_fs_mkdir_p("Z52\\LIB\\PHOTO", src_drive);
    int32_t wrc = z52_fs_replace_file(dst_path, file_buf, Z52_ZPL_FILE_SIZE, src_drive);

    if (wrc == Z52_FS_OK) {
        if (!out_grades) out_grades = (z52_mipu_grade_t *)(uintptr_t)(
            Z52_LUT_PHOTO_POOL_VA + (uint64_t)(slot - 1u) * 4096u);
        z52_cf_copy_bytes(out_grades, gbytes, Z52_ZPL_PAYLOAD_SIZE);
        if (out_hdr) z52_cf_copy_bytes(out_hdr, hdr, sizeof(*hdr));
    }
    __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
    return (wrc == Z52_FS_OK) ? Z52_CUBE_OK : Z52_CUBE_ERR_WRITE;
}

int32_t z52_zpl_load_slot(uint32_t slot, z52_zpl_header_t *out_hdr, z52_mipu_grade_t out_grades[4]) {
    if (slot < 1u || slot > 16u) return Z52_CUBE_ERR_ARG;
    char path[48];
    z52_zpl_slot_path(slot, path, sizeof(path));

    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)Z52_LUT_SCRATCH_LOCK_VA;
    if (__atomic_exchange_n(lock, 1u, __ATOMIC_ACQUIRE) != 0u) return Z52_CUBE_ERR_BUSY;

    uint8_t *buf = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    uint32_t rd = 0u;
    int32_t rc = z52_fs_read_file(path, buf, Z52_ZPL_FILE_SIZE, &rd, NULL);
    if (rc != Z52_FS_OK || rd != Z52_ZPL_FILE_SIZE) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_CUBE_ERR_OPEN;
    }
    const z52_zpl_header_t *h = (const z52_zpl_header_t *)buf;
    if (h->magic != Z52_ZPL_MAGIC || h->version != Z52_ZPL_VERSION ||
        h->grade_count != Z52_ZPL_GRADE_COUNT) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_CUBE_ERR_FORMAT;
    }
    const uint8_t *pay = buf + Z52_ZPL_HDR_SIZE;
    if (z52_cf_crc32(pay, Z52_ZPL_PAYLOAD_SIZE) != h->payload_crc32) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_CUBE_ERR_CRC;
    }
    if (out_grades) {
        uint8_t *dst = (uint8_t *)out_grades;
        for (uint32_t i = 0u; i < Z52_ZPL_PAYLOAD_SIZE; i++) dst[i] = pay[i];
    }
    if (out_hdr) {
        z52_cf_copy_bytes(out_hdr, h, sizeof(*h));
        out_hdr->name[Z52_CUBE_NAME_MAX - 1u] = '\0';
        out_hdr->short_name[Z52_CUBE_SHORT_MAX - 1u] = '\0';
    }
    __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
    return Z52_CUBE_OK;
}

int32_t z52_zpl_delete_slot(uint32_t slot) {
    if (slot < 1u || slot > 16u) return Z52_CUBE_ERR_ARG;
    char path[48];
    z52_zpl_slot_path(slot, path, sizeof(path));
    return (z52_fs_unlink(path, 0) == Z52_FS_OK) ? Z52_CUBE_OK : Z52_CUBE_ERR_WRITE;
}
