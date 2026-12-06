// sound.js - tiny WebAudio synth for workshop feedback sounds.
// No audio files: every sound is a few oscillators with short envelopes, so it
// works offline and starts instantly. The AudioContext is created lazily on the
// first sound (browsers only allow audio after a user gesture anyway).

const MUTE_KEY = 'armlab.muted';

export function createSound() {
  let ctx = null;
  let master = null;
  // UI sounds are off unless the user turns them on. The fault/auto-freeze alarm is a
  // safety signal: it still plays unless the user has explicitly muted ('1').
  let muted = true, explicitMute = false;
  try { const v = localStorage.getItem(MUTE_KEY); muted = v !== '0'; explicitMute = v === '1'; } catch { /* storage blocked */ }

  function audio() {
    if (!ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      ctx = new AC();
      master = ctx.createGain();
      master.gain.value = 0.35;
      master.connect(ctx.destination);
    }
    if (ctx.state === 'suspended') ctx.resume().catch(() => {});
    return ctx;
  }

  // One enveloped oscillator note. `slide` optionally glides the pitch to a new frequency.
  function tone({ freq = 880, type = 'sine', at = 0, dur = 0.12, vol = 0.6, slide = null, attack = 0.005, force = false }) {
    if (muted && !(force && !explicitMute)) return;
    const ac = audio();
    if (!ac) return;
    const t0 = ac.currentTime + at;
    const osc = ac.createOscillator();
    const g = ac.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, t0);
    if (slide) osc.frequency.exponentialRampToValueAtTime(slide, t0 + dur);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(vol, t0 + attack);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(g).connect(master);
    osc.start(t0);
    osc.stop(t0 + dur + 0.02);
  }

  const api = {
    /** Short UI tick (selections). */
    blip(high = false) {
      tone({ freq: high ? 1320 : 880, type: 'triangle', dur: 0.09, vol: 0.5 });
    },
    /** Pleasant "done" arpeggio. */
    chime() {
      [659.25, 830.6, 987.8, 1318.5].forEach((f, i) =>
        tone({ freq: f, type: 'sine', at: i * 0.07, dur: 0.35, vol: 0.4 }));
    },
    /** Dull thud for limits and freeze. `gain` < 1 makes it quieter (soft limits). */
    bonk(gain = 1) {
      tone({ freq: 220, type: 'square', dur: 0.14, vol: 0.25 * gain, slide: 90 });
      tone({ freq: 110, type: 'sine', dur: 0.18, vol: 0.6 * gain, slide: 60 });
    },
    /** Two-tone alarm for faults / auto-freeze. */
    alarm() {
      for (let i = 0; i < 3; i++) {
        tone({ freq: 880, type: 'sawtooth', at: i * 0.32, dur: 0.15, vol: 0.22, force: true });
        tone({ freq: 660, type: 'sawtooth', at: i * 0.32 + 0.16, dur: 0.15, vol: 0.22, force: true });
      }
    },
    get muted() { return muted; },
    set muted(v) {
      muted = !!v; explicitMute = muted;
      try { localStorage.setItem(MUTE_KEY, muted ? '1' : '0'); } catch { /* ignore */ }
    },
    toggleMute() { api.muted = !muted; return muted; },
  };
  return api;
}
