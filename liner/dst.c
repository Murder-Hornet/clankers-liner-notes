/* Direct Stream Transfer: the lossless compression used on SACDs (ISO/IEC 14496-3, subpart 10).
 *
 *   int dst_decode(const uint8_t *in, int size, uint8_t *out, int channels)
 *
 * Decodes one frame (1/75 s of DSD64) to 4704 * channels interleaved bytes, first bit
 * highest: the very bits that were on the disc. Returns 0, or -1 for a damaged frame.
 * The input is untrusted, so every index and length is checked.
 */
#include <stdint.h>
#include <string.h>

#define BITS 37632 /* per channel and frame */
#define MAXCH 6
#define MAXEL (2 * MAXCH)

typedef struct { const uint8_t *p; int64_t at, end; } Reader;
typedef struct { int elements, length[MAXEL], coeff[MAXEL][128]; } Table;

static inline unsigned bit(Reader *r) {
    unsigned v = r->at < r->end ? (r->p[r->at >> 3] >> (7 - (r->at & 7))) & 1 : 0;
    r->at++;
    return v;
}
static inline unsigned bits(Reader *r, int n) {
    unsigned v = 0;
    while (n--) v = v << 1 | bit(r);
    return v;
}
static int log2i(unsigned v) { int n = 0; while (v >>= 1) n++; return n; }

static int read_map(Reader *r, Table *t, int *map, int channels) {
    t->elements = 1;
    memset(map, 0, sizeof(int) * MAXCH);
    if (bit(r)) return 0; /* every channel shares the first */
    for (int ch = 1; ch < channels; ch++) {
        map[ch] = bits(r, log2i(t->elements) + 1);
        if (map[ch] > t->elements) return -1;
        if (map[ch] == t->elements && ++t->elements >= MAXEL) return -1;
    }
    return 0;
}

static int read_table(Reader *r, Table *t, const int pred[3][3], int length_bits, int coeff_bits, int is_signed) {
    const int lo = is_signed ? -(1 << (coeff_bits - 1)) : 1, hi = lo + (1 << coeff_bits) - 1;
    for (int i = 0; i < t->elements; i++) {
        int *c = t->coeff[i], n = t->length[i] = bits(r, length_bits) + 1;
        int method = 0, plain = n, coded = bit(r);
        if (coded) {
            method = bits(r, 2);
            if (method == 3) return -1;
            plain = method + 1;
            if (plain > n) return -1;
        }
        for (int j = 0; j < plain; j++) {
            int v = bits(r, coeff_bits);
            c[j] = is_signed ? (v > hi ? v - (1 << coeff_bits) : v) : v + 1;
        }
        if (!coded) continue;
        int k = bits(r, 3);
        for (int j = plain; j < n; j++) {
            int x = 0, v = 0;
            for (int m = 0; m <= method; m++) x += pred[method][m] * c[j - m - 1];
            while (!bit(r)) if (++v > 1024) return -1;
            v = v << k | bits(r, k);
            if (v && bit(r)) v = -v;
            v += x >= 0 ? -((x + 4) / 8) : (-x + 3) / 8;
            if (v < lo || v > hi) return -1;
            c[j] = v;
        }
    }
    return 0;
}

typedef struct { unsigned a, c; } Coder;

static inline unsigned decode_bit(Coder *k, Reader *r, unsigned p) {
    unsigned q = (k->a >> 8 | (k->a >> 7 & 1)) * p, rest = k->a - q, e = k->c < rest;
    if (e) k->a = rest; else { k->a = q; k->c -= rest; }
    while (k->a < 2048) { k->a <<= 1; k->c = k->c << 1 | bit(r); }
    return e;
}

int dst_decode(const uint8_t *in, int size, uint8_t *out, int channels) {
    static const int fpred[3][3] = {{-8}, {-16, 8}, {-9, -5, 6}};
    static const int ppred[3][3] = {{-8}, {-16, 8}, {-24, 24, -8}};
    if (size < 1 || channels < 1 || channels > MAXCH) return -1;
    Reader r = {in, 0, (int64_t)size * 8};
    memset(out, 0, (size_t)BITS / 8 * channels);
    if (!bit(&r)) { /* stored as it is */
        if (bits(&r, 7) & 63 || size - 1 < BITS / 8 * channels) return -1;
        memcpy(out, in + 1, (size_t)BITS / 8 * channels);
        return 0;
    }
    if (bits(&r, 3) != 7) return -1; /* several segments per frame: allowed, but never used */

    Table f, p;
    int fmap[MAXCH], pmap[MAXCH], half[MAXCH], same = bit(&r);
    if (read_map(&r, &f, fmap, channels)) return -1;
    if (same) { p.elements = f.elements; memcpy(pmap, fmap, sizeof pmap); }
    else if (read_map(&r, &p, pmap, channels)) return -1;
    for (int ch = 0; ch < channels; ch++) half[ch] = bit(&r);
    if (read_table(&r, &f, fpred, 7, 9, 1) || read_table(&r, &p, ppred, 6, 7, 0) || bit(&r)) return -1;

    /* What each possible byte of history adds to the prediction. */
    int32_t filter[MAXEL][16][256];
    for (int i = 0; i < f.elements; i++)
        for (int j = 0; j < 16; j++)
            for (int k = 0; k < 256; k++) {
                int v = 0;
                for (int l = 0; l < 8 && j * 8 + l < f.length[i]; l++)
                    v += (k >> l & 1 ? 1 : -1) * f.coeff[i][j * 8 + l];
                filter[i][j][k] = v;
            }

    uint64_t past[MAXCH][2]; /* the last 128 bits, newest lowest */
    memset(past, 0xAA, sizeof past);
    Coder k = {4095, bits(&r, 12)};
    unsigned x = f.coeff[0][0] & 127, first = 0;
    for (int i = 0; i < 7; i++) first = first << 1 | (x >> i & 1);
    decode_bit(&k, &r, first + 1);

    for (int i = 0; i < BITS; i++)
        for (int ch = 0; ch < channels; ch++) {
            const int32_t (*t)[256] = (const int32_t (*)[256])filter[fmap[ch]];
            uint64_t a = past[ch][0], b = past[ch][1];
            int predict = 0;
            for (int j = 0; j < 8; j++) predict += t[j][a >> (8 * j) & 255] + t[j + 8][b >> (8 * j) & 255];
            unsigned prob = 128;
            if (!half[ch] || i >= f.length[fmap[ch]]) {
                int at = (predict < 0 ? -predict : predict) >> 3, last = p.length[pmap[ch]] - 1;
                prob = p.coeff[pmap[ch]][at < last ? at : last];
            }
            unsigned v = decode_bit(&k, &r, prob) ^ (predict < 0);
            out[(i >> 3) * channels + ch] |= v << (7 - (i & 7));
            past[ch][1] = b << 1 | a >> 63;
            past[ch][0] = a << 1 | v;
        }
    return 0;
}
