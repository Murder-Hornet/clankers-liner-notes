/* The optional effects, see effects.py. Samples are doubles, interleaved, 1.0 = full scale.
 * Every function keeps its memory in `st`, which belongs to the caller. Nothing here needs the
 * maths library, so that one compiled copy works on older and newer systems alike. */
#include <stdint.h>
#include <string.h>

static double root(double x) { return __builtin_sqrt(x); }
static double mag(double x) { return __builtin_fabs(x); }

static double log2_(double x) {
    union { double d; uint64_t i; } u = {x};
    int e = (int)(u.i >> 52 & 2047) - 1023;
    u.i = (u.i & 0xFFFFFFFFFFFFFULL) | 0x3FF0000000000000ULL;
    if (u.d > 1.4142135623730951) { u.d *= 0.5; e++; }
    double t = (u.d - 1) / (u.d + 1), q = t * t;
    return e + 2.8853900817779268 * t * (1 + q * (1 / 3. + q * (1 / 5. + q * (1 / 7. + q / 9))));
}

static double exp2_(double x) {
    if (x < -1000) return 0;
    int n = (int)(x + (x < 0 ? -0.5 : 0.5));
    double f = (x - n) * 0.6931471805599453;
    union { uint64_t i; double d; } u = {(uint64_t)(n + 1023) << 52};
    return u.d * (1 + f * (1 + f * (1 / 2. + f * (1 / 6. + f * (1 / 24. + f * (1 / 120. + f / 720))))));
}

static double tiny(double x) { return mag(x) < 1e-30 ? 0 : x; } /* denormal numbers are very slow */

/* `count` filters in a row; c holds b0 b1 b2 a1 a2 of each. st: count * ch * 2 */
void fx_filters(double *x, long n, int ch, const double *c, int count, double *st) {
    for (int k = 0; k < count; k++, c += 5)
        for (int j = 0; j < ch; j++, st += 2) {
            double s1 = st[0], s2 = st[1];
            for (double *p = x + j, *end = x + n * ch; p < end; p += ch) {
                double in = *p, out = c[0] * in + s1;
                s1 = c[1] * in - c[3] * out + s2;
                s2 = c[2] * in - c[4] * out;
                *p = out;
            }
            st[0] = tiny(s1);
            st[1] = tiny(s2);
        }
}

/* p: threshold dB, slope 1-1/ratio, knee dB, attack, release (per sample), boost, mix. st: 2
 * All channels get the same gain, so that the stereo image stays where it is. */
void fx_compress(double *x, long n, int ch, const double *p, double *st) {
    double held = st[0], env = st[1], knee = p[2];
    for (long i = 0; i < n; i++, x += ch) {
        double top = 1e-9;
        for (int j = 0; j < ch; j++) if (mag(x[j]) > top) top = mag(x[j]);
        double over = 6.020599913279624 * log2_(top) - p[0], want = 0;
        if (2 * over >= knee) want = p[1] * over;
        else if (2 * over > -knee) want = p[1] * (over + knee / 2) * (over + knee / 2) / (2 * knee);
        held += (want - held) * p[4];
        if (want > held) held = want;
        env += (held - env) * p[3];
        double g = 1 - p[6] + p[6] * p[5] * exp2_(-env / 6.020599913279624);
        for (int j = 0; j < ch; j++) x[j] *= g;
    }
    st[0] = tiny(held);
    st[1] = tiny(env);
}

/* The opposite of a compressor. Loudness is measured four ways: `hit` and `around` tell a drum hit
 * from what surrounds it, `now` and `usual` a loud passage from the song as a whole. Everything is
 * plain averaging, so that a browser can do exactly the same with its own building blocks.
 * p: how fast each of the four follows, contrast (ratio - 1), punch dB, range dB, mix.
 * st: 5 + ahead * ch. The sound is late by `ahead`, so that the gain is there when a hit begins. */
static double loud(double x) { return x > 1e-3 ? 6.020599913279624 * log2_(x) : -60; }

void fx_expand(double *x, long n, int ch, const double *p, int ahead, double *st) {
    double hit = st[0], around = st[1], now = st[2], usual = st[3], *late = st + 5;
    long at = (long)st[4];
    for (long i = 0; i < n; i++, x += ch) {
        double sum = 0;
        for (int j = 0; j < ch; j++) sum += mag(x[j]);
        sum /= ch;
        hit += (sum - hit) * p[0];
        around += (sum - around) * p[1];
        now += (sum - now) * p[2];
        double level = loud(now), lift = (loud(hit) - loud(around) - 1) / 5;
        /* `usual` is kept relative to -14 dB, a common loudness; silence does not count */
        usual += ((level > -45 ? level + 14 : 0) - usual) * p[3];
        double more = p[4] * (level + 14 - usual);
        lift = lift < 0 ? 0 : lift > 1 ? 1 : lift;
        more = more > p[6] ? p[6] : more < -p[6] ? -p[6] : more;
        double g = 1 - p[7] + p[7] * exp2_((more + lift * p[5]) / 6.020599913279624);
        for (int j = 0; j < ch; j++) {
            double in = x[j];
            x[j] = late[at * ch + j] * g;
            late[at * ch + j] = in;
        }
        at = at + 1 == ahead ? 0 : at + 1;
    }
    st[0] = tiny(hit);
    st[1] = tiny(around);
    st[2] = tiny(now);
    st[3] = tiny(usual);
    st[4] = at;
}

/* Nothing gets past `ceiling`. It looks `ahead` samples ahead, by which the sound is late.
 * st: 3 + ahead * ch (sound) + ahead + 1 (gains asked for) + ahead (gains to average) */
void fx_limit(double *x, long n, int ch, double ceiling, double release, int ahead, double *st) {
    long at = (long)st[0], ask = (long)st[1];
    double slow = 1 - st[2]; /* stored as distance from 1, so that zeros are a fresh start */
    double *late = st + 3, *asked = late + (long)ahead * ch, *mean = asked + ahead + 1, sum = 0;
    for (int i = 0; i < ahead; i++) sum += mean[i];
    for (long i = 0; i < n; i++, x += ch) {
        double top = 0;
        for (int j = 0; j < ch; j++) if (mag(x[j]) > top) top = mag(x[j]);
        asked[ask] = top > ceiling ? 1 - ceiling / top : 0;
        ask = ask == ahead ? 0 : ask + 1;
        double most = 0;
        for (int k = 0; k <= ahead; k++) most = asked[k] > most ? asked[k] : most;
        slow += (1 - slow) * release;
        if (1 - most < slow) slow = 1 - most;
        sum += 1 - slow - mean[at];
        mean[at] = 1 - slow;
        double g = 1 - sum / ahead;
        for (int j = 0; j < ch; j++) {
            double in = x[j], out = late[at * ch + j] * g;
            late[at * ch + j] = in;
            x[j] = out > ceiling ? ceiling : out < -ceiling ? -ceiling : out; /* rounding only */
        }
        at = at + 1 == ahead ? 0 : at + 1;
    }
    st[0] = at;
    st[1] = ask;
    st[2] = tiny(1 - slow);
}

static double bend(double u, double edge) {
    double q = u * u, h = q * q * q * q;
    double soft = u / root(1 + q), hard = q > 1e30 ? (u > 0 ? 1 : -1) : u / root(root(root(1 + h)));
    return soft + (hard - soft) * edge;
}

/* The curve of a tube: p: drive, bias, edge, mix, level. For the tests and the UI's drawing. */
double fx_shape(double x, const double *p) {
    return x + p[3] * ((bend(p[0] * x + p[1], p[2]) - bend(p[1], p[2])) * p[4] - x);
}

/* Bends the wave at `os` times the sample rate, so that the overtones it makes do not fold back
 * into the music. h: os * taps filter values. st: ch * (taps + os * taps) */
void fx_tube(double *x, long n, int ch, const double *p, int os, int taps, const double *h, double *st) {
    int all = os * taps;
    for (int j = 0; j < ch; j++) {
        double *in = st + (long)j * (taps + all), *up = in + taps;
        for (long i = 0; i < n; i++) {
            double *s = x + i * ch + j;
            if (os == 1) { *s = fx_shape(*s, p); continue; }
            memmove(in + 1, in, (taps - 1) * sizeof *in);
            in[0] = *s;
            memmove(up + os, up, (all - os) * sizeof *up);
            for (int k = 0; k < os; k++) {
                double y = 0;
                for (int t = 0; t < taps; t++) y += h[t * os + k] * in[t];
                up[os - 1 - k] = fx_shape(y * os, p);
            }
            double y = 0;
            for (int t = 0; t < all; t++) y += h[t] * up[t];
            *s = y;
        }
    }
}
