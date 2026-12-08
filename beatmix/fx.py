"""Effects beyond EQ/compression: 808 saturation and drum «tape» (amount from the reference / preset),
melody reverb (only when the reference is clearly wetter), tempo-synced delay on request.

Saturation is applied per track (so the tracks still add up to the mix when exported one by one);
reverb and delay are linear sends added after the group processing (also exact per track)."""
import numpy as np
from scipy import signal

from common import BAND_CENTRES, SR, db, lufs, undb


# ------------------------------------------------------------------ saturation
def _band_sum_db(shape, lo, hi):
    sel = (BAND_CENTRES >= lo) & (BAND_CENTRES <= hi)
    return float(10 * np.log10(np.sum(10 ** (np.asarray(shape, dtype=float)[sel] / 10)) + 1e-20))


def harmonics_db(shape):
    """How audible an 808 is on small speakers: its upper harmonics (160 Hz–1.25 kHz) against the
    fundamental (31.5–100 Hz), from a 1/3-octave tonal shape."""
    return _band_sum_db(shape, 160, 1250) - _band_sum_db(shape, 31.5, 100)


def _rms(x):
    return float(np.sqrt(np.mean(x.astype(np.float64) ** 2)) + 1e-20)


def saturate(x, drive_db, bias=0.2, mix=1.0, os=4):
    """Warm soft saturation (tanh with a little asymmetry → even and odd harmonics), oversampled,
    loudness kept. `mix` < 1 is parallel saturation (dry + driven)."""
    if drive_db <= 0 or mix <= 0:
        return x
    peak = float(np.max(np.abs(x)))
    if peak < 1e-6:
        return x
    k = undb(drive_db)
    up = signal.resample_poly(x / peak, os, 1, axis=1)
    y = np.tanh(k * up + bias) - np.tanh(bias)
    y = signal.resample_poly(y, 1, os, axis=1)[:, : x.shape[1]]
    y = signal.sosfiltfilt(signal.butter(2, 20, "highpass", fs=SR, output="sos"), y, axis=1)  # убрать постоянку
    y = y * (_rms(x) / _rms(y))
    out = (1 - mix) * x + mix * y
    return (out * (_rms(x) / _rms(out))).astype(np.float32)


def match_808(bass_bus, ref_shape, tonal_shape, max_drive=18.0, need_db=2.0):
    """Drive (dB) that brings the 808's harmonics up to the reference's; None if it already has enough."""
    have, want = harmonics_db(tonal_shape(bass_bus)), harmonics_db(ref_shape)
    info = {"harmonics_db": round(have, 1), "ref_harmonics_db": round(want, 1)}
    if not (np.isfinite(have) and np.isfinite(want)) or want - have < need_db:
        return None, info
    best = None
    for drive in np.arange(3.0, max_drive + 0.1, 3.0):
        h = harmonics_db(tonal_shape(saturate(bass_bus, drive)))
        best = (float(drive), h)
        if h >= want - 1.0:
            break
    info.update({"drive_db": best[0], "harmonics_after_db": round(best[1], 1)})
    return best[0], info


# ------------------------------------------------------------------ reverb
def decay_time(x, drop_db=15.0, hop_s=0.01, max_s=1.5):
    """Median time for notes to fall `drop_db` after their peaks — longer = wetter. None when the part
    has too few separate notes to tell (pads, drones)."""
    if x is None or x.shape[1] < SR:
        return None
    mono = x.mean(axis=0).astype(np.float64)
    hop = int(hop_s * SR)
    n = len(mono) // hop
    env = db(np.sqrt(np.mean(mono[: n * hop].reshape(n, hop) ** 2, axis=1)) + 1e-12)
    top = np.percentile(env, 99)
    peaks, _ = signal.find_peaks(env, prominence=drop_db, distance=int(0.12 / hop_s))
    times = []
    for p in peaks:
        if env[p] < top - 30:
            continue
        seg = env[p: p + int(max_s / hop_s)]
        below = np.flatnonzero(seg < env[p] - drop_db)
        if len(below):
            times.append(below[0] * hop_s)
    return float(np.median(times)) if len(times) >= 6 else None


def _reverb_wet(x, room):
    from pedalboard import Reverb
    send = signal.sosfiltfilt(signal.butter(2, 250, "highpass", fs=SR, output="sos"), x, axis=1)
    pre = int(0.02 * SR)
    send = np.pad(send, ((0, 0), (pre, 0)))[:, : x.shape[1]].astype(np.float32)
    wet = Reverb(room_size=room, damping=0.5, wet_level=1.0, dry_level=0.0, width=1.0)(send, SR)
    wet = signal.sosfiltfilt(signal.butter(2, 8000, "lowpass", fs=SR, output="sos"), wet, axis=1)
    return wet.astype(np.float32)


def match_reverb(dry, ref_decay, extra_db=0.0):
    """Reverb send for the melody. The «wetness» measure also reacts to how long the instruments ring
    by themselves, so it only decides WHETHER to add space and roughly how much: a subtle send
    (−22…−14 dB to the dry group), never a wash. `extra_db` is her «влажнее / суше» on top
    (−30 or less = no reverb at all)."""
    have = decay_time(dry)
    info = {"decay_s": have, "ref_decay_s": ref_decay}
    if extra_db <= -30:
        return None, info
    wetter = ref_decay is not None and have is not None and ref_decay > max(have * 1.3, have + 0.08)
    if wetter:
        base = float(np.clip(-22.0 + 20.0 * (ref_decay - have), -22.0, -14.0))
        room = float(np.clip(0.35 + ref_decay * 0.6, 0.35, 0.85))
    elif extra_db > 0:  # по рефу не нужно, но она просит «влажнее» — немного пространства
        base, room = -22.0, 0.6
    else:
        return None, info
    wet_db = float(min(-8.0, base + extra_db))
    info.update({"room": round(room, 2), "wet_db": round(wet_db, 1)})
    return {"room": room, "wet_db": wet_db}, info


def apply_reverb(x, params, ref_level_x=None):
    """Add the reverb return; level is relative to `ref_level_x` (the group's dry sum) so that every
    track of the group gets the same send level."""
    wet = _reverb_wet(x, params["room"])
    base = x if ref_level_x is None else ref_level_x
    if "_gain" not in params:
        params["_gain"] = undb(db(_rms(base)) - db(_rms(_reverb_wet(base, params["room"]))) + params["wet_db"])
    return (x + wet * params["_gain"]).astype(np.float32)


# ------------------------------------------------------------------ delay
def tempo(x):
    import librosa
    mono = librosa.resample(x.mean(axis=0)[: 90 * SR].astype(np.float32), orig_sr=SR, target_sr=22050)
    env = librosa.onset.onset_strength(y=mono, sr=22050)
    t, _ = librosa.beat.beat_track(onset_envelope=env, sr=22050)
    bpm = float(np.atleast_1d(t)[0])
    while bpm < 70:
        bpm *= 2
    while bpm > 180:
        bpm /= 2
    return bpm


def delay(x, bpm, wet_db=-14.0, beats=0.75, feedback=0.35, repeats=6):
    """Ping-pong delay in time with the beat (dotted 1/8 by default), filtered so it stays behind the dry."""
    d = int(round(60.0 / bpm * beats * SR))
    send = signal.sosfiltfilt(signal.butter(2, [300, 6000], "bandpass", fs=SR, output="sos"), x, axis=1)
    mono = send.mean(axis=0)
    out = np.zeros_like(x, dtype=np.float32)
    g = undb(wet_db)
    for i in range(1, repeats + 1):
        s = i * d
        if s >= x.shape[1]:
            break
        side = (i - 1) % 2  # то влево, то вправо
        out[side, s:] += (g * feedback ** (i - 1) * mono[: x.shape[1] - s]).astype(np.float32)
    return (x + out).astype(np.float32)
