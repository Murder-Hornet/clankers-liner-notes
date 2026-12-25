// The curves of the effects, and the effects themselves for playing in a browser. The numbers
// are those of effects.py, where each effect is explained; tests/test_effects.py compares them.
import { store } from "./api.js";

const lin = db => 10 ** (db / 20);

/** Whether effects change what is heard at the moment. */
export const effectsOn = () => !!(store.effects?.on && store.effects.chain.some(e => e.on) && store.player?.output?.effects);

export function biquad(kind, freq, gain, q, rate) {
  const w = 2 * Math.PI * Math.min(freq, rate * 0.49) / rate, cos = Math.cos(w), sin = Math.sin(w), a = 10 ** (gain / 40), al = sin / (2 * q);
  let b, d;
  if (kind === "lowshelf" || kind === "highshelf") {
    const s = kind === "lowshelf" ? 1 : -1, r = 2 * Math.sqrt(a) * sin / Math.SQRT2;
    b = [a * (a + 1 - s * (a - 1) * cos + r), s * 2 * a * (a - 1 - s * (a + 1) * cos), a * (a + 1 - s * (a - 1) * cos - r)];
    d = [a + 1 + s * (a - 1) * cos + r, -s * 2 * (a - 1 + s * (a + 1) * cos), a + 1 + s * (a - 1) * cos - r];
  } else if (kind === "lowcut") { b = [(1 + cos) / 2, -(1 + cos), (1 + cos) / 2]; d = [1 + al, -2 * cos, 1 - al]; }
  else if (kind === "highcut") { b = [(1 - cos) / 2, 1 - cos, (1 - cos) / 2]; d = [1 + al, -2 * cos, 1 - al]; }
  else if (kind === "notch") { b = [1, -2 * cos, 1]; d = [1 + al, -2 * cos, 1 - al]; }
  else { b = [1 + al * a, -2 * cos, 1 - al * a]; d = [1 + al / a, -2 * cos, 1 - al / a]; }
  return [...b, d[1], d[2]].map(v => v / d[0]);
}

/** [kind, freq, gain, q] of every filter in an equalizer. */
export function filtersOf(id, s) {
  if (id === "console") return [...(s.lowcut ? [["lowcut", s.lowcut, 0, 0.5412], ["lowcut", s.lowcut, 0, 1.3066]] : []),
    ["lowshelf", s.bassfreq, s.bass, 1], ["bell", s.midfreq, s.mid, 0.8], ["highshelf", 12000, s.treble, 1]];
  return s.bands.filter(b => b.on).map(b => [b.kind, b.freq, b.gain, b.q]);
}

/** Level in dB at each of the frequencies. */
export function response(filters, freqs, rate) {
  const all = filters.map(f => biquad(...f, rate));
  return freqs.map(f => {
    const w = 2 * Math.PI * f / rate, c1 = Math.cos(w), s1 = Math.sin(w), c2 = Math.cos(2 * w), s2 = Math.sin(2 * w);
    let p = 1;
    for (const [b0, b1, b2, a1, a2] of all) p *= ((b0 + b1 * c1 + b2 * c2) ** 2 + (b1 * s1 + b2 * s2) ** 2) / ((1 + a1 * c1 + a2 * c2) ** 2 + (a1 * s1 + a2 * s2) ** 2);
    return 10 * Math.log10(Math.max(p, 1e-12));
  });
}

export function tubeShape(s) {
  const g = lin(s.drive), bias = s.warmth / 100 * 0.9, edge = s.edge / 100, mix = s.mix / 100, ref = 0.25;
  const bend = u => { const soft = u / Math.sqrt(1 + u * u), hard = Math.abs(u) > 1e30 ? Math.sign(u) : u / (1 + u ** 8) ** 0.125; return soft + (hard - soft) * edge; };
  const level = 2 * ref / (bend(g * ref + bias) - bend(bias - g * ref)), rest = bend(bias);
  return x => x + mix * ((bend(g * x + bias) - rest) * level - x);
}

/** Second and third harmonic, in percent, that a tube adds to a tone with peaks of -12 dB. */
export function overtones(s) {
  const f = tubeShape(s), N = 256, y = Array.from({ length: N }, (_, i) => f(0.25 * Math.sin(2 * Math.PI * i / N)));
  const size = n => { let a = 0, b = 0; y.forEach((v, i) => { a += v * Math.cos(2 * Math.PI * n * i / N); b += v * Math.sin(2 * Math.PI * n * i / N); }); return Math.hypot(a, b); };
  return [2, 3].map(n => 100 * size(n) / size(1));
}

// -- playing in a browser ----------------------------------------------------

const KINDS = { bell: "peaking", lowshelf: "lowshelf", highshelf: "highshelf", lowcut: "highpass", highcut: "lowpass", notch: "notch" };
const LATE = 0.006; // by which every browser's compressor delays the sound
const REACH = 4;    // the tube curve covers samples up to this

/** Browsers' compressors add a gain of their own that cannot be turned off. This is how much. */
export function hiddenGain(threshold, knee, ratio) {
  const t = lin(threshold), end = lin(threshold + knee), slope = 1 / ratio;
  const curve = (x, k) => x < t ? x : t + (1 - Math.exp(-k * (x - t))) / k;
  const steep = (x, k) => x < t ? 1 : (20 * Math.log10(curve(x * 1.001, k)) - 20 * Math.log10(curve(x, k))) / (20 * Math.log10(1.001));
  let low = 0.1, high = 10000, k = 5;
  for (let i = 0; i < 15; i++) { if (steep(end, k) < slope) high = k; else low = k; k = Math.sqrt(low * high); }
  const full = 1 < end ? curve(1, k) : curve(end, k) * (1 / end) ** slope;
  return (1 / full) ** 0.6;
}

const chainUp = nodes => { nodes.reduce((a, b) => (a.connect(b), b)); return { in: nodes[0], out: nodes.at(-1) }; };

function limiter(ctx) {
  const c = new DynamicsCompressorNode(ctx, { knee: 0, ratio: 20, attack: 0.001, release: 0.08 }), g = new GainNode(ctx);
  let clip = null, last = null;
  const io = chainUp([c, g]), out = new GainNode(ctx);
  return { in: io.in, out, set(ceiling) {
    if (ceiling === last) return;
    last = ceiling;
    c.threshold.value = ceiling - 0.5;
    g.gain.value = 1 / hiddenGain(ceiling - 0.5, 0, 20);
    const top = lin(ceiling), curve = Float32Array.from({ length: 4097 }, (_, i) => Math.max(-top, Math.min(top, i / 2048 - 1)));
    const now = new WaveShaperNode(ctx, { curve });
    g.connect(now).connect(out);
    if (clip) { g.disconnect(clip); clip.disconnect(); }
    clip = now;
  } };
}

const BUILD = {
  equalizer(ctx, id, s) {
    const filters = Array.from({ length: id === "console" ? 5 : s.bands.length }, () => new BiquadFilterNode(ctx)), level = new GainNode(ctx);
    return { ...chainUp([...filters, level]), set(s, soft) {
      const all = id === "console" ? filtersOf(id, s) : s.bands.map(b => b.on ? [b.kind, b.freq, b.gain, b.q] : ["bell", 1000, 0, 1]);
      while (all.length < filters.length) all.unshift(["bell", 1000, 0, 1]);
      all.forEach(([kind, freq, gain, q], i) => {
        const f = filters[i];
        if (f.type !== KINDS[kind]) f.type = KINDS[kind];
        soft(f.frequency, Math.min(freq, ctx.sampleRate * 0.49));
        soft(f.gain, gain);
        soft(f.Q, kind === "lowcut" || kind === "highcut" ? 20 * Math.log10(q) : q);
      });
      soft(level.gain, lin(s.output));
    } };
  },
  // The loudness of the music, worked out with sound nodes, turns a volume control. See fx_expand in effects.c.
  expander(ctx, id, s) {
    const input = new GainNode(ctx), late = new DelayNode(ctx, { delayTime: LATE }), volume = new GainNode(ctx, { gain: 0 }), level = new GainNode(ctx);
    const curve = (f, n = 32768) => new WaveShaperNode(ctx, { curve: Float32Array.from({ length: n + 1 }, (_, i) => f(2 * i / n - 1)) });
    const follow = ms => { const a = 1 - Math.exp(-1000 / (ms * ctx.sampleRate)); return new IIRFilterNode(ctx, { feedforward: [a], feedback: [1, a - 1] }); };
    const db = v => v > 1e-3 ? 20 * Math.log10(v) : -60, times = (gain, of) => { const g = new GainNode(ctx, { gain }); of.connect(g); return g; };
    const mono = new GainNode(ctx, { channelCount: 1, channelCountMode: "explicit" });
    input.connect(curve(Math.abs)).connect(mono);
    const loud = ms => mono.connect(follow(ms)).connect(curve(v => db(v) / 100));
    const now = mono.connect(follow(s.speed));
    // What is above its surroundings, 1 to 6 dB, becomes 0 to 1.
    const above = new GainNode(ctx), hit = curve(v => Math.min(1, Math.max(0, (v * 100 - 1) / 5)));
    loud(8).connect(above); times(-1, loud(80)).connect(above); above.connect(hit);
    // Relative to -14 dB, a common loudness; silence does not count towards what is usual.
    const more = new GainNode(ctx), usual = now.connect(curve(v => db(v) > -45 ? (db(v) + 14) / 100 : 0)).connect(follow(s.memory * 1000));
    now.connect(curve(v => (db(v) + 14) / 100)).connect(more); times(-1, usual).connect(more);
    const steep = times(0, more), range = new GainNode(ctx), punch = times(0, hit), sum = new GainNode(ctx), wet = new GainNode(ctx), dry = new ConstantSourceNode(ctx, { offset: 0 });
    steep.connect(curve(v => v)).connect(range).connect(sum); // a curve ends at 1, which keeps to the range
    punch.connect(sum);
    // Gains of up to 40 dB (100 times); the curve holds a hundredth of that.
    sum.connect(curve(v => 10 ** (v * 40 / 20) / 100)).connect(wet).connect(volume.gain);
    dry.connect(volume.gain); dry.start();
    input.connect(late).connect(volume).connect(level);
    return { in: input, out: level, stop: () => dry.stop(), set(s, soft) {
      const most = Math.max(0.01, s.range);
      soft(steep.gain, (s.ratio - 1) * 100 / most);
      soft(range.gain, s.range / 40);
      soft(punch.gain, s.punch / 40);
      soft(wet.gain, s.mix);
      soft(dry.offset, 1 - s.mix / 100);
      soft(level.gain, lin(s.output));
    } };
  },
  compressor(ctx) {
    const input = new GainNode(ctx), c = new DynamicsCompressorNode(ctx), wet = new GainNode(ctx), dry = new GainNode(ctx), late = new DelayNode(ctx, { delayTime: LATE }), end = limiter(ctx);
    input.connect(c).connect(wet).connect(end.in);
    input.connect(late).connect(dry).connect(end.in);
    return { in: input, out: end.out, set(s, soft) {
      soft(c.threshold, s.threshold); soft(c.knee, s.knee); soft(c.ratio, s.ratio);
      soft(c.attack, s.attack / 1000); soft(c.release, Math.min(1, s.release / 1000));
      soft(wet.gain, s.mix / 100 * lin(s.boost) / hiddenGain(s.threshold, s.knee, s.ratio));
      soft(dry.gain, 1 - s.mix / 100);
      end.set(s.ceiling);
    } };
  },
  tube(ctx) {
    const pre = new GainNode(ctx, { gain: 1 / REACH }), offset = new BiquadFilterNode(ctx, { type: "highpass", frequency: 8, Q: -3 });
    const body = new BiquadFilterNode(ctx, { type: "lowshelf", frequency: 150 }), top = new BiquadFilterNode(ctx, { type: "lowpass", Q: -3 }), level = new GainNode(ctx);
    chainUp([offset, body, top, level]);
    let bent = null, last = null;
    return { in: pre, out: level, set(s, soft) {
      const key = [s.drive, s.warmth, s.edge, s.mix].join();
      if (key !== last) { // a curve cannot be changed, so fade to a new one
        last = key;
        const f = tubeShape(s), n = 32768, now = new WaveShaperNode(ctx, { oversample: "4x", curve: Float32Array.from({ length: n + 1 }, (_, i) => f((2 * i / n - 1) * REACH)) });
        const fade = new GainNode(ctx, { gain: bent ? 0 : 1 }), old = bent;
        pre.connect(now).connect(fade).connect(offset);
        if (old) {
          soft(fade.gain, 1);
          soft(old.fade.gain, 0);
          setTimeout(() => { pre.disconnect(old.now); old.fade.disconnect(); }, 200);
        }
        bent = { now, fade };
      }
      soft(body.gain, s.body);
      soft(top.frequency, s.top < 19990 ? s.top : ctx.sampleRate / 2);
      soft(level.gain, lin(s.output));
    } };
  },
};

/** All effects between `input` and `output`. Without a configuration sound passes through. */
export class Rack {
  constructor(ctx) {
    this.ctx = ctx;
    this.input = new GainNode(ctx);
    this.output = new GainNode(ctx);
    this.path = null;
    this.set(null);
  }

  set(config) {
    const { ctx } = this, chain = config?.on ? config.chain.filter(e => e.on) : [];
    const shape = JSON.stringify(chain.map(e => [e.id, e.set.bands?.length, e.id === "expander" && [e.set.speed, e.set.memory]]));
    const soft = (param, value) => { param.cancelScheduledValues(ctx.currentTime); param.setTargetAtTime(value, ctx.currentTime, 0.015); };
    if (this.path?.shape === shape) return this.path.stages.forEach((s, i) => s.set(chain[i].set, soft));
    const hard = (param, value) => { param.value = value; };
    const stages = chain.map(e => { const s = (BUILD[e.id] || BUILD.equalizer)(ctx, e.id, e.set); s.set(e.set, hard); return s; });
    const fade = new GainNode(ctx, { gain: this.path ? 0 : 1 }), old = this.path, last = chain.length ? [limiter(ctx)] : [];
    last[0]?.set(0);
    let from = this.input;
    for (const s of [...stages, ...last]) { from.connect(s.in); from = s.out; }
    from.connect(fade).connect(this.output);
    this.path = { shape, stages, fade, first: stages[0]?.in || fade };
    if (!old) return;
    // Let new effects settle in unheard for a moment, then change over.
    const at = ctx.currentTime + 0.05;
    fade.gain.setValueAtTime(0, at); fade.gain.linearRampToValueAtTime(1, at + 0.03);
    old.fade.gain.setValueAtTime(1, at); old.fade.gain.linearRampToValueAtTime(0, at + 0.03);
    setTimeout(() => { this.input.disconnect(old.first); old.fade.disconnect(); old.stages.forEach(s => s.stop?.()); }, 300);
  }
}
