"""Mix a beat from its stems toward a reference: group balance, tone, dynamics, low-end mono."""
import json
import os
import re
from pathlib import Path

import numpy as np
from pedalboard import Compressor
from scipy import signal

from analyze import GROUPS, describe
from common import (BAND_CENTRES, BAND_EDGES, SR, band_db, db, load, lufs, pad_to, punch_db,
                    save, stereo_width, tonal_shape, undb)

AUDIO_EXT = (".wav", ".flac", ".aif", ".aiff", ".mp3", ".ogg", ".m4a")


def audible_span(x, floor_db=-70.0, tail_s=3.0, lead_keep_s=0.5, lead_min_s=30.0):
    """Start/end samples of the audible part: trailing silence cut to a 3 s tail; leading silence cut
    only when it is longer than 30 s — a clear export mistake (otherwise timing vs the project stays)."""
    loud = np.flatnonzero(np.max(np.abs(x), axis=0) > 10 ** (floor_db / 20))
    if not len(loud):
        return 0, x.shape[1]
    end = min(x.shape[1], int(loud[-1] + tail_s * SR))
    start = int(loud[0] - lead_keep_s * SR) if loud[0] > lead_min_s * SR else 0
    return max(0, start), end


def trim_tail(x, floor_db=-70.0, tail_s=3.0):
    """Drop the silent end of one track right after loading (all tracks start at 0, so timing is kept).
    A 3-minute beat exported as 20-minute files would otherwise take gigabytes of memory."""
    loud = np.flatnonzero(np.max(np.abs(x), axis=0) > 10 ** (floor_db / 20))
    end = int(loud[-1] + tail_s * SR) if len(loud) else 1
    return x[:, :min(x.shape[1], end)]


def name_labels(names):
    """File stems without the shared project prefix FL puts in front ("Beat 5_Kick" → "Kick").

    Without this a project called e.g. «Сведение», «Master beat» or «Current» makes every track look
    like a mixdown, and all of them get skipped."""
    stems = [Path(n).stem for n in names]
    if len(stems) < 2:
        return {n: s for n, s in zip(names, stems)}
    pre = os.path.commonprefix([s.lower() for s in stems])
    m = re.search(r".*[_\-\s.]", pre)  # cut back to the last separator inside the shared part
    cut = len(m.group(0)) if m else 0
    return {n: (s[cut:] or s) for n, s in zip(names, stems)}

# keyword -> group. Checked against the lower-cased file name (Latin + Cyrillic).
KEYWORDS = [
    ("bass", ["808", "bass", "бас", "sub", "саб", "reese"]),
    ("vocals", ["vox", "vocal", "вокал", "voice", "голос", "adlib", "эдлиб", "acapella", "акапел",
                "лидвок", "бэк"]),
    ("drums", ["kick", "kik", "бочк", "snare", "снейр", "снэр", "малый", "clap", "клэп", "клеп", "хлоп",
               "rim", "hat", "хэт", "хет", "хай", "perc", "перк", "shaker", "шейкер", "cymbal",
               "crash", "крэш", "ride", "райд", "tom", "drum", "драм", "барабан", "ударн", "loop_dr",
               "openhat", "closedhat", "hihat", "fill"]),
    ("other", ["pad", "пэд", "пад", "melod", "мелод", "lead", "лид", "key", "клав", "chord", "аккорд",
               "piano", "пиано", "фортеп", "synth", "синт", "pluck", "плак", "guitar", "гитар",
               "string", "струн", "bell", "колок", "arp", "арп", "flute", "флейт", "brass", "fx",
               "эффект", "sample", "сэмпл", "семпл", "choir", "хор", "organ", "орган"]),
]
SKIP = ["master", "мастер", "mixdown", "full_mix", "fullmix", "сведение", "premaster", "current"]
KICK = ["kick", "kik", "бочк"]


def classify(name, x):
    n = name.lower()
    tokens = set(re.split(r"[^0-9a-zа-яё]+", n))
    if any(k in n for k in SKIP):
        return None
    for g, keys in KEYWORDS:
        for k in keys:
            # short keys ("tom", "sub", "pad") only as the start of a word, longer ones anywhere
            if (len(k) <= 3 and any(tok.startswith(k) for tok in tokens)) or (len(k) > 3 and k in n):
                return g
    if "bd" in tokens or "sd" in tokens or "hh" in tokens or "oh" in tokens:
        return "drums"
    # Unknown name: guess from the sound
    b = band_db(x)
    e = undb(b) ** 2
    low = e[BAND_CENTRES < 150].sum() / (e.sum() + 1e-20)
    if low > 0.8:
        return "drums" if punch_db(x) > 14 else "bass"
    return "other"


def load_stems(folder, overrides=None, log=print):
    folder = Path(folder)
    overrides = overrides or {}
    tracks = []
    files = [p for p in sorted(folder.iterdir()) if p.suffix.lower() in AUDIO_EXT]
    labels = name_labels([p.name for p in files])
    for p in files:
        x = trim_tail(load(p))
        if np.max(np.abs(x)) < 1e-5:
            log(f"  пропускаю тишину: {p.name}")
            continue
        label = labels[p.name]
        g = overrides.get(p.name) or classify(label, x)
        if g in (None, "skip"):
            log(f"  пропускаю (мастер-канал / не нужно): {p.name}")
            continue
        is_kick = g == "kick" or any(k in label.lower() for k in KICK)
        g = "drums" if g == "kick" else g
        tracks.append({"name": p.name, "group": g, "x": x, "kick": is_kick})
    if not tracks:
        raise RuntimeError("не осталось ни одной дорожки: все файлы — тишина или похожи на готовый микс "
                           f"({', '.join(p.name for p in files[:12])})")
    n = max(t["x"].shape[1] for t in tracks)
    for t in tracks:
        t["x"] = pad_to(t["x"], n)
    a, b = audible_span(sum(t["x"] for t in tracks))
    if a > 0 or b < n:  # лишняя тишина из экспорта FL (бит на 3 минуты, а файлы на 20)
        log(f"  обрезаю тишину: дорожки {n / SR / 60:.1f} мин, звук {(b - a) / SR / 60:.1f} мин")
        for t in tracks:
            t["x"] = t["x"][:, a:b]
    return tracks


def adaptive_highpass(x, max_hz):
    """Gentle zero-phase high-pass just below where the part has real energy."""
    b = band_db(x)
    keep = np.where(b > b.max() - 30)[0]
    if len(keep) == 0:
        return x, None
    fc = min(BAND_EDGES[keep[0], 0] * 0.8, max_hz)
    if fc < 30:
        return x, None
    sos = signal.butter(1, fc, btype="highpass", fs=SR, output="sos")
    return signal.sosfiltfilt(sos, x, axis=1).astype(np.float32), float(fc)


# Per-group EQ matching style: different songs have different instruments, so melodic parts get
# a broad, gentle match; drums and bass a tighter one. Boosts are capped harder than cuts.
EQ_STYLE = {
    #          smooth(bands) strength max_boost max_cut
    "drums": (3, 0.6, 4.0, 6.0),
    "bass": (3, 0.6, 4.0, 6.0),
    "other": (5, 0.5, 3.0, 5.0),
    "vocals": (5, 0.5, 3.0, 5.0),
    "master": (5, 0.5, 2.5, 3.0),
}
MAX_BALANCE_MOVE = 5.0   # dB a group may move relative to the rest of the beat in one pass
DUCK_DB = 7.0            # how much the 808/bass dips under each kick
DRUM_PARALLEL = 0.4      # parallel (New York) compression blend on the drum bus
KICK_SHAPER = False      # transient shaper on tracks marked as kick (off: no audible gain here)
USER_GAINS = {}  # её правки после прослушивания, дБ: kick / snare / hats — как фейдер в FL до сведения;
                 # drums / bass / other / vocals — сдвиг группы после выставления баланса
# эффекты (fx.py): сатурация 808 — по гармоникам рефа; «плёнка» на ударные — (драйв дБ, доля параллели);
# ревер на мелодию — только если реф заметно «мокрее»; дилэй — только по её просьбе (группы)
SAT_808 = True
SAT_808_EXTRA_DB = 0.0   # её «808 грязнее / чище»
DRUM_TAPE = (6.0, 0.3)
REVERB = True
REVERB_EXTRA_DB = 0.0    # её «мелодия влажнее / суше»
DELAY_GROUPS = []        # «дилэй на мелодию» → ["other"], «на вокал» → ["vocals"]
EXPORT_TRACKS = False  # «пришли дорожки»: каждая дорожка с той же обработкой, без мастеринга
DRUM_ROLE_BALANCE = False  # kick/snare/hats like the reference drums (off: copies a bright ref's hats)
LOCK_GROUPS = set()      # groups whose level relative to the beat must stay as the producer set it


def eq_curve(her_shape, ref_shape, group="other", cutoff_hz=None):
    smooth, strength, max_boost, max_cut = EQ_STYLE.get(group, EQ_STYLE["other"])
    her, ref = np.asarray(her_shape), np.asarray(ref_shape)
    valid = (ref > ref.max() - 45) & (her > her.max() - 45)
    if cutoff_hz:  # lossy reference (e.g. YouTube): its top end says nothing about the real mix
        valid &= BAND_EDGES[:, 1] < cutoff_hz * 0.9
    d = np.where(valid, ref - her, 0.0)
    k = smooth // 2
    d = np.convolve(np.pad(d, k, mode="edge"), np.ones(smooth) / smooth, mode="valid")
    w = undb(her) ** 2 * valid  # remove the loudness-weighted mean: EQ changes tone, not level
    if w.sum() > 0:
        d = d - np.sum(d * w) / w.sum()
    d = np.clip(d * strength, -max_cut, max_boost)
    d = np.where(BAND_CENTRES < 35, np.minimum(d, 1.0), d)  # never pump the sub-rumble region
    # top end: boosting it is what makes hats "shoot"; lossy references (YouTube) are also brighter
    # than they sound, so with them we only ever cut above 5 kHz
    d = np.where(BAND_CENTRES > 8000, np.minimum(d, 1.0), d)
    if cutoff_hz:
        d = np.where(BAND_CENTRES > 5000, np.minimum(d, 0.0), d)
    return np.where(valid, d, 0.0)


def apply_eq(x, curve_db, numtaps=8191):
    if np.max(np.abs(curve_db)) < 0.25:
        return x
    f = np.concatenate([[0], BAND_CENTRES, [SR / 2]])
    g = np.concatenate([[curve_db[0]], curve_db, [curve_db[-1]]])
    fine = np.linspace(0, SR / 2, 2049)
    lg = np.interp(np.log10(np.maximum(fine, 1)), np.log10(np.maximum(f, 1)), g)
    h = signal.firwin2(numtaps, fine, undb(lg), fs=SR)
    y = signal.oaconvolve(x, h[None, :], axes=1)
    d = (numtaps - 1) // 2
    return y[:, d: d + x.shape[1]].astype(np.float32)


def eq_moves(curve_db, min_db=1.5):
    """Human-readable peaks of an EQ curve: [(+3.0, 4000), ...]."""
    c = np.asarray(curve_db)
    moves = []
    for i in range(len(c)):
        left = c[i - 1] if i > 0 else 0
        right = c[i + 1] if i < len(c) - 1 else 0
        if abs(c[i]) >= min_db and ((c[i] > 0 and c[i] >= left and c[i] >= right)
                                    or (c[i] < 0 and c[i] <= left and c[i] <= right)):
            moves.append((round(float(c[i]), 1), float(BAND_CENTRES[i])))
    return moves


COMP = {"drums": (3.0, 80.0), "bass": (10.0, 120.0), "other": (10.0, 150.0), "vocals": (5.0, 100.0)}


def match_punch(x, target, group):
    """Try a few compressor settings; keep the gentlest one that lands near the target crest."""
    cur = punch_db(x)
    if not np.isfinite(cur) or not np.isfinite(target) or cur - target < 1.5:
        return x, None, cur
    sq = 0.5 * (x[0] ** 2 + x[1] ** 2)
    n = int(0.05 * SR)
    k = len(sq) // n
    frames = db(np.sqrt(sq[: k * n].reshape(k, n).mean(axis=1)))
    act = frames[frames > frames.max() - 30]
    attack, release = COMP[group]
    best = None
    for pct in (70, 50):
        thr = float(np.percentile(act, pct))
        for ratio in (1.5, 2.0, 3.0, 4.0):
            y = Compressor(threshold_db=thr, ratio=ratio, attack_ms=attack, release_ms=release)(x, SR)
            p = punch_db(y)
            score = abs(p - target) + (2.0 if p < target - 1.0 else 0) + 0.1 * ratio
            if best is None or score < best[0]:
                best = (score, y, {"threshold_db": round(thr, 1), "ratio": ratio,
                                   "attack_ms": attack, "release_ms": release}, p)
    return best[1].astype(np.float32), best[2], best[3]


def _frames_db(x, win_s=0.05):
    sq = 0.5 * (x[0] ** 2 + x[1] ** 2)
    n = int(win_s * SR)
    k = len(sq) // n
    fr = db(np.sqrt(sq[: k * n].reshape(k, n).mean(axis=1)))
    return fr[fr > fr.max() - 30]


def parallel_density(x, amount=DRUM_PARALLEL):
    """New York compression: blend a hard-squashed copy under the dry drums -> body without
    losing the transients."""
    thr = float(np.percentile(_frames_db(x), 50)) - 4
    wet = Compressor(threshold_db=thr, ratio=6.0, attack_ms=2.0, release_ms=90.0)(x, SR)
    wet = wet * undb(lufs(x) - lufs(wet))
    return (x + amount * wet).astype(np.float32), {"threshold_db": round(thr, 1), "ratio": 6.0,
                                                    "blend": amount}


def kick_duck(bass, kick, depth_db=DUCK_DB, release_ms=110.0):
    """Sidechain: dip the bass/808 for a moment on every kick so the kick keeps its punch."""
    sos = signal.butter(2, 150, btype="lowpass", fs=SR, output="sos")
    env = np.abs(signal.sosfilt(sos, kick.mean(axis=0)))
    block = 32
    nb = len(env) // block
    e = env[: nb * block].reshape(nb, block).max(axis=1)
    ref = np.percentile(e[e > 0], 99) if np.any(e > 0) else 1.0
    e = np.clip(e / (ref + 1e-12), 0, 1)
    rel = np.exp(-1.0 / (release_ms * SR / 1000 / block))
    out = np.empty_like(e)
    v = 0.0
    for i, cur in enumerate(e):
        v = cur if cur > v else rel * v + (1 - rel) * cur
        out[i] = v
    g = undb(-depth_db * out)
    gain = np.interp(np.arange(bass.shape[1]), np.arange(nb) * block + block / 2, g)
    return (bass * gain[None, :]).astype(np.float32)


def transient_shape(x, attack_db=3.0, sustain_db=-2.0):
    """Kick transient shaper: lift the click/attack, tuck the boomy tail."""
    m = np.abs(x).max(axis=0)
    block = 16
    nb = len(m) // block
    e = m[: nb * block].reshape(nb, block).max(axis=1)

    def follow(att_ms, rel_ms):
        a = np.exp(-1.0 / max(att_ms * SR / 1000 / block, 1e-3))
        r = np.exp(-1.0 / (rel_ms * SR / 1000 / block))
        out = np.empty_like(e)
        v = 0.0
        for i, cur in enumerate(e):
            c = a if cur > v else r
            v = c * v + (1 - c) * cur
            out[i] = v
        return out
    fast, slow = follow(0.5, 60.0), follow(15.0, 60.0)
    ratio = np.clip((fast - slow) / (fast + 1e-9), 0, 1)        # 1 on the hit, 0 in the tail
    g_db = attack_db * ratio + sustain_db * (1 - ratio) * (fast > 1e-4)
    g = np.interp(np.arange(x.shape[1]), np.arange(nb) * block + block / 2, undb(g_db))
    return (x * g[None, :]).astype(np.float32)


def _band_rel(shape, rel, lo, hi):
    """Level of a band of a reference stem relative to the reference mix loudness (dB)."""
    sel = (BAND_CENTRES >= lo) & (BAND_CENTRES <= hi)
    return float(10 * np.log10(np.sum(undb(np.asarray(shape)[sel] + rel + 23) ** 2)))


DRUM_ROLES = {"kick": (40, 100), "snare": (160, 315), "hats": (6300, 12500)}


def drum_roles(tracks):
    roles = {}
    for t in tracks:
        if t["group"] != "drums":
            continue
        if t["kick"]:
            r = "kick"
        else:
            b = undb(band_db(t["x"])) ** 2
            centroid = float(np.sum(BAND_CENTRES * b) / (b.sum() + 1e-20))
            r = "hats" if centroid > 3500 else "snare"
        t["role"] = r
        roles.setdefault(r, []).append(t)
    return roles


def balance_drum_roles(tracks, ref_drums, mix_L, limit=4.0):
    """Inside the drum bus: set kick vs snare/clap vs hats like the reference drums."""
    roles = drum_roles(tracks)
    if len(roles) < 2 or not ref_drums:
        return {}
    drums_bus = sum(t["x"] for ts in roles.values() for t in ts)
    her_drums = lufs(drums_bus) - mix_L
    ref_drums_rel = ref_drums["rel"]
    moves = {}
    for r, ts in roles.items():
        lo, hi = DRUM_ROLES[r]
        bus = sum(t["x"] for t in ts)
        b = band_db(bus)
        sel = (BAND_CENTRES >= lo) & (BAND_CENTRES <= hi)
        her_band = float(10 * np.log10(np.sum(undb(b[sel]) ** 2))) - mix_L
        ref_band = _band_rel(ref_drums["shape"], ref_drums_rel, lo, hi)
        moves[r] = (ref_band - ref_drums_rel) - (her_band - her_drums)
    mean = np.mean(list(moves.values()))
    out = {}
    for r, mv in moves.items():
        g = float(np.clip(mv - mean, -limit, limit))
        for t in roles[r]:
            t["x"] = t["x"] * undb(g)
        out[r] = round(g, 1)
    return out


def set_width(x, side_gain_db):
    m = 0.5 * (x[0] + x[1])
    s = 0.5 * (x[0] - x[1]) * undb(side_gain_db)
    return np.vstack([m + s, m - s]).astype(np.float32)


def mono_low(x, fc=120.0):
    m = 0.5 * (x[0] + x[1])
    s = 0.5 * (x[0] - x[1])
    sos = signal.butter(2, fc, btype="highpass", fs=SR, output="sos")
    s = signal.sosfiltfilt(sos, s)
    return np.vstack([m + s, m - s]).astype(np.float32)


def _envelope(x, block):
    e = np.mean(x.astype(np.float64) ** 2, axis=0)
    nb = int(np.ceil(len(e) / block))
    e = np.pad(e, (0, nb * block - len(e)))
    return e.reshape(nb, block).mean(axis=1)


def export_tracks(tracks, buses, linear, norm, span, mono, out, log=print, sends=None, wet_buses=None):
    """Each track with the same processing as in the mix, no mastering; the tracks add up to premaster.wav.

    Linear steps of the group (EQ, stereo width, mono lows) are applied to every track exactly; the rest
    (bus compression, parallel compression, 808 ducking, levels) acts on the whole group as a gain that
    changes in time — that gain is measured on the group and applied to each of its tracks."""
    out.mkdir(parents=True, exist_ok=True)
    a, b = span
    block = int(0.005 * SR)

    def lin(x, g):
        p = linear.get(g, {})
        if "eq" in p:
            x = apply_eq(x, p["eq"])
        if "width" in p:
            x = set_width(x, p["width"])
        return x

    report = {}
    for g in buses:
        ts = [t for t in tracks if t["group"] == g]
        if not ts:
            continue
        lin_bus = sum(lin(t["x"], g) for t in ts)[:, a:b]
        y_bus = buses[g] * norm
        if mono:
            lin_bus, y_bus = mono_low(lin_bus), mono_low(y_bus)
        e_in, e_out = _envelope(lin_bus, block), _envelope(y_bus, block)
        floor = 1e-12 + 1e-6 * float(e_in.max())
        gain = np.sqrt((e_out + floor * 1e-2) / (e_in + floor))
        gain = np.interp(np.arange(lin_bus.shape[1]), np.arange(len(gain)) * block + block / 2, gain)
        target = y_bus
        if sends and g in sends:  # ревер / дилэй — линейные посылы: тот же посыл с каждой дорожки
            target = wet_buses[g] * norm
            if mono:
                target = mono_low(target)
        total = np.zeros_like(target)
        for t in ts:
            y = lin(t["x"], g)[:, a:b]
            y = (y * gain[None, :]).astype(np.float32)
            if sends and g in sends:
                y = (y + sum(f(y) for f in sends[g])).astype(np.float32)
            if mono:
                y = mono_low(y)
            total += y
            save(out / (t["name"].rsplit(".", 1)[0] + ".wav"), y)
        err = float(db(np.sqrt(np.mean((total - target) ** 2)) + 1e-12) - db(np.sqrt(np.mean(target ** 2)) + 1e-12))
        report[g] = {"tracks": len(ts), "error_db": round(err, 1)}
    log("  дорожки по отдельности: " + ", ".join(f"{g} {v['tracks']} шт. (расхождение {v['error_db']} дБ)"
                                                 for g, v in report.items()))
    return report


def automix(stems_dir, ref, out_dir, overrides=None, log=print):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tracks = load_stems(stems_dir, overrides, log)
    log("  дорожки по группам: " + "; ".join(f"{t['name']} → {t['group']}" for t in tracks))
    applied = {}
    if any(r in USER_GAINS for r in DRUM_ROLES):  # как будто фейдер этой партии в FL сдвинули до экспорта
        for r, ts in drum_roles(tracks).items():
            if USER_GAINS.get(r):
                for t in ts:
                    t["x"] = t["x"] * undb(USER_GAINS[r])
                    t["user_gain_db"] = USER_GAINS[r]
                applied[r] = {"db": USER_GAINS[r], "tracks": [t["name"] for t in ts]}
                log(f"  правка {r} {USER_GAINS[r]:+g} дБ: " + ", ".join(t["name"] for t in ts))

    orig = {g: sum(t["x"] for t in tracks if t["group"] == g) for g in GROUPS
            if any(t["group"] == g for t in tracks)}
    orig_mix = sum(orig.values())
    L_orig_mix = lufs(orig_mix)
    orig_rel = {g: lufs(v) - L_orig_mix for g, v in orig.items()}

    # её правки (снейр тише и т.п.) не должны «съедаться» дальше: эквалайзер по референсу и баланс групп
    # считаются по биту БЕЗ правки, а применяются к биту с правкой
    def untweaked(ts):
        return sum(t["x"] * undb(-t.get("user_gain_db", 0.0)) for t in ts)
    orig_an = {g: untweaked([t for t in tracks if t["group"] == g]) for g in orig}
    L_an = lufs(sum(orig_an.values()))
    rel_an = {g: lufs(v) - L_an for g, v in orig_an.items()}

    decisions = {"tracks": [], "groups": {}}
    # 1) per-track clean-up: high-pass everything except bass and kick
    for t in tracks:
        hp = None
        if t["group"] == "drums" and not t["kick"]:
            t["x"], hp = adaptive_highpass(t["x"], 300)
        elif t["group"] in ("other", "vocals"):
            t["x"], hp = adaptive_highpass(t["x"], 120)
        decisions["tracks"].append({"name": t["name"], "group": t["group"],
                                    "highpass_hz": round(hp) if hp else None})

    # saturation, per track (so the tracks still add up when exported one by one)
    from fx import match_808, saturate
    bass_ts = [t for t in tracks if t["group"] == "bass"]
    rs_bass = ref["stems"].get("bass", {})
    if bass_ts and SAT_808:
        drive, info = (match_808(sum(t["x"] for t in bass_ts), rs_bass["shape"], tonal_shape)
                       if rs_bass.get("present") else (None, {}))
        if SAT_808_EXTRA_DB:
            drive = max(0.0, (drive or (6.0 if SAT_808_EXTRA_DB > 0 else 0.0)) + SAT_808_EXTRA_DB)
            info["extra_db"] = SAT_808_EXTRA_DB
        if drive:
            for t in bass_ts:
                t["x"] = saturate(t["x"], drive)
            info["drive_db"] = drive
            log(f"  808: сатурация {drive:g} дБ (гармоники {info.get('harmonics_db')} → "
                f"{info.get('harmonics_after_db', '?')}, у рефа {info.get('ref_harmonics_db')})")
        decisions["saturation_808"] = info
    if DRUM_TAPE and DRUM_TAPE[0] > 0 and DRUM_TAPE[1] > 0:
        for t in tracks:
            if t["group"] == "drums":
                t["x"] = saturate(t["x"], DRUM_TAPE[0], mix=DRUM_TAPE[1])
        decisions["drum_tape"] = {"drive_db": DRUM_TAPE[0], "mix": DRUM_TAPE[1]}
        log(f"  ударные: «плёнка» {DRUM_TAPE[0]:g} дБ, {DRUM_TAPE[1]:.0%} параллельно")

    # drums: punchier kick, then kick / snare / hats balanced among themselves like the reference
    for t in tracks:
        if t["kick"] and KICK_SHAPER:
            t["x"] = transient_shape(t["x"])
            decisions["kick_transient"] = True
    if DRUM_ROLE_BALANCE and ref["stems"].get("drums", {}).get("present"):
        decisions["drum_roles_db"] = balance_drum_roles(tracks, ref["stems"]["drums"], L_orig_mix)

    buses = {g: sum(t["x"] for t in tracks if t["group"] == g) for g in orig}
    an_buses = {g: untweaked([t for t in tracks if t["group"] == g]) for g in orig}
    rs = ref["stems"]
    linear = {}  # линейная часть обработки группы (эквалайзер, ширина) — для выгрузки по дорожкам
    for g, x in buses.items():
        d = {"before": describe(x)}
        r = rs.get(g)
        if r and r.get("present"):
            curve = eq_curve(tonal_shape(an_buses[g]), r["shape"], g, cutoff_hz=ref.get("cutoff_hz"))
            linear[g] = {"eq": curve}
            x = apply_eq(x, curve)
            d["eq_db"] = [round(float(v), 2) for v in curve]
            d["eq_moves"] = eq_moves(curve)
            x, comp, p_after = match_punch(x, r["punch"], g)
            d["compressor"] = comp
            if g == "drums" and DRUM_PARALLEL > 0:
                x, d["parallel_comp"] = parallel_density(x, DRUM_PARALLEL)
            if g == "other":
                wdiff = r["width"] - stereo_width(x)
                if np.isfinite(wdiff) and abs(wdiff) > 3 and stereo_width(x) > -25:
                    sg = float(np.clip(wdiff * 0.5, -6, 4))
                    x = set_width(x, sg)
                    linear[g]["width"] = sg
                    d["side_gain_db"] = round(sg, 1)
            if g in LOCK_GROUPS:
                d["locked"] = True
            else:
                d["target_rel_db"] = round(r["rel"], 1)
        buses[g] = x
        decisions["groups"][g] = d

    # Levels. Targets are the reference's group-to-group ratios. Locked groups (and parts the
    # reference doesn't have) stay where the producer put them and act as the anchor.
    targets = {g: rs[g]["rel"] for g in buses
               if g not in LOCK_GROUPS and rs.get(g, {}).get("present")}
    anchors = [g for g in buses if g in LOCK_GROUPS and rs.get(g, {}).get("present")]
    if anchors:
        offset = float(np.mean([rel_an[g] - rs[g]["rel"] for g in anchors]))
    elif targets:
        # no anchor: keep the beat's overall level, i.e. average move of the targeted groups is 0
        offset = float(np.mean([rel_an[g] - targets[g] for g in targets]))
    else:
        offset = 0.0
    for g, d in decisions["groups"].items():
        if g in targets:
            final = L_an + targets[g] + offset
        else:
            final = lufs(orig[g])
            d["note"] = ("громкость оставлена как у тебя (по твоему выбору)" if d.get("locked") else
                         "в референсе нет этой партии — громкость оставлена как у тебя")
        d["gain_db"] = float(final - lufs(buses[g]))
        buses[g] = buses[g] * undb(d["gain_db"])

    # big balance jumps in one pass are risky (and a separated reference is only an estimate)
    for it in range(3):
        L_now = lufs(sum(buses.values()))
        for g in buses:
            if g in LOCK_GROUPS:
                continue
            moved = lufs(buses[g]) - L_now - rel_an[g]
            if it == 0:
                decisions["groups"][g]["needed_change_db"] = round(float(moved), 1)
            if abs(moved) > MAX_BALANCE_MOVE + 0.2:
                fix = np.sign(moved) * MAX_BALANCE_MOVE - moved
                buses[g] = buses[g] * undb(fix)
                decisions["groups"][g]["capped"] = MAX_BALANCE_MOVE

    for g in buses:  # её правки по группам — поверх баланса по референсу
        if USER_GAINS.get(g):
            buses[g] = buses[g] * undb(USER_GAINS[g])
            applied[g] = {"db": USER_GAINS[g]}
            log(f"  правка {g} {USER_GAINS[g]:+g} дБ")
    if USER_GAINS:
        decisions["user_gains"] = applied
        for r in set(USER_GAINS) - set(applied):
            log(f"  правка {r}: такой партии не нашла — пропускаю")

    kick = [t["x"] for t in tracks if t["kick"]]
    if kick and "bass" in buses and DUCK_DB > 0:
        buses["bass"] = kick_duck(buses["bass"], sum(kick), depth_db=DUCK_DB)
        decisions["kick_duck_db"] = DUCK_DB

    # sends: reverb on the melody (as wet as the reference), delay on request — linear, so exact per track
    from fx import apply_reverb, delay as fx_delay, match_reverb, tempo
    dry_buses, sends = {}, {}
    if "other" in buses and (REVERB or REVERB_EXTRA_DB > 0) and REVERB_EXTRA_DB > -30:
        params, info = match_reverb(buses["other"], rs.get("other", {}).get("decay"), REVERB_EXTRA_DB)
        decisions["reverb"] = info
        if params:
            dry = buses["other"]
            apply_reverb(dry, params, dry)  # считает уровень посыла от всей группы
            sends.setdefault("other", []).append(lambda x, p=params: apply_reverb(x, p) - x)
            log(f"  мелодия: ревер (комната {params['room']:.2f}, {params['wet_db']:+.0f} дБ; затухание "
                f"{info.get('decay_s')} с → как у рефа {info.get('ref_decay_s')} с)")
    groups_delay = [g for g in DELAY_GROUPS if g in buses]
    if groups_delay:
        bpm = tempo(sum(buses.values()))
        decisions["delay"] = {"groups": groups_delay, "bpm": round(bpm, 1)}
        for g in groups_delay:
            sends.setdefault(g, []).append(lambda x, b=bpm: fx_delay(x, b) - x)
        log(f"  дилэй на {', '.join(groups_delay)} — в такт, {bpm:.0f} BPM")
    for g, fxs in sends.items():
        dry_buses[g] = buses[g]
        buses[g] = buses[g] + sum(f(buses[g]) for f in fxs)

    mix = sum(buses.values())
    if ref["mix"]["width_low"] < -15 and stereo_width(mix, SR, 20, 120) > -20:
        mix = mono_low(mix)
        decisions["mono_below_hz"] = 120
    peak = np.max(np.abs(mix))
    norm = undb(-6) / peak
    mix = mix * norm
    # тишина в конце (а иногда и в начале) из экспорта FL — бит на 3 минуты не должен стать 20-минутным файлом
    a, b = audible_span(mix)
    if a > 0 or b < mix.shape[1]:
        if mix.shape[1] - (b - a) > 10 * SR:
            log(f"  обрезаю тишину: было {mix.shape[1] / SR / 60:.1f} мин, стало {(b - a) / SR / 60:.1f} мин")
        mix = mix[:, a:b]
        buses = {g: x[:, a:b] for g, x in buses.items()}
        dry_buses = {g: x[:, a:b] for g, x in dry_buses.items()}
    decisions["length_s"] = round(mix.shape[1] / SR, 1)
    save(out_dir / "premaster.wav", mix)
    stem_dir = out_dir / "processed_groups"
    stem_dir.mkdir(exist_ok=True)
    L_mix = lufs(mix)
    for g, x in buses.items():
        x = x * norm
        save(stem_dir / f"{g}.wav", x)
        d = decisions["groups"][g]
        d["after"] = describe(x)
        d["rel_before"] = round(orig_rel[g], 1)
        d["rel_after"] = round(lufs(x) - L_mix, 1)
        d["balance_change_db"] = round(d["rel_after"] - d["rel_before"], 1)
    if EXPORT_TRACKS:
        decisions["tracks_export"] = export_tracks(tracks, {**buses, **dry_buses}, linear, norm, (a, b),
                                                   "mono_below_hz" in decisions, out_dir / "tracks", log,
                                                   sends, {g: buses[g] for g in dry_buses})
    decisions["premaster"] = describe(mix)
    decisions["original_mix"] = describe(orig_mix * (undb(-6) / np.max(np.abs(orig_mix))))
    with open(out_dir / "mix_decisions.json", "w") as f:
        json.dump(decisions, f, ensure_ascii=False, indent=1, default=float)
    return mix, decisions
