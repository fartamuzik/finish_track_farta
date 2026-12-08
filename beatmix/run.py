"""Beat auto-mix + master against references.

Settings come from a preset in presets.json (for now the only one is «КБ Биты», approved by ear on
06.12.2026). Always true, whatever the preset: the top end is never boosted (only cut above 5 kHz
with a lossy/YouTube reference), mastering = gentle tonal nudge + glue + soft clipper + true-peak
limiter. Any flag given on the command line overrides the preset.

Usage:
  python run.py --stems STEMS_DIR --ref REF.wav --out OUT_DIR [--preset "КБ Биты"]
  python run.py --stems STEMS_DIR --library REF_LIBRARY [--genre trap] [--top-refs 3] --out OUT_DIR
Options:
  --preset NAME           settings preset from presets.json (default: «КБ Биты»)
  --groups groups.json    your own track → group map (otherwise detected automatically)
  --keep drums --keep other   which groups keep your levels
  --full-match            let every group move to the reference balance
  --target-lufs -12 --loud 1.5   loudness of the two masters
  --matchering            also render a Matchering master
  --max-move 3 --duck-db 7 --drum-parallel 0.4   fine-tuning
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from analyze import analyze_reference, describe, merge_references  # noqa: E402
import automix as am  # noqa: E402
from common import load, save  # noqa: E402
from master import master, master_own  # noqa: E402
from report import build_report  # noqa: E402

PRESETS_FILE = Path(__file__).resolve().parent / "presets.json"
DEFAULT_PRESET = "КБ Биты"
FALLBACK = {"keep": [], "max_move": am.MAX_BALANCE_MOVE, "duck_db": am.DUCK_DB,
            "drum_parallel": am.DRUM_PARALLEL, "target_lufs": -12.0, "loud": 1.5,
            "full_match": False, "eq_strength": 1.0,
            "sat_808": True, "drum_tape": [0.0, 0.0], "reverb": True}


def all_presets():
    return json.load(open(PRESETS_FILE, encoding="utf-8")) if PRESETS_FILE.exists() else {}


def resolve_preset(name):
    """Preset by exact name, case-insensitively, or by alias (kb, perebiv…) → (name, settings)."""
    presets = all_presets()
    key = (name or DEFAULT_PRESET).strip().lower()
    for n, p in presets.items():
        if key == n.lower() or key in [a.lower() for a in p.get("aliases", [])]:
            return n, {**FALLBACK, **p}
    raise SystemExit(f"Нет пресета «{name}». Есть: {', '.join(presets) or '—'}")


def lufs_name(v):
    return f"{v:g}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stems", required=True)
    ap.add_argument("--ref", action="append", default=[])
    ap.add_argument("--library")
    ap.add_argument("--genre")
    ap.add_argument("--top-refs", type=int, default=3)
    ap.add_argument("--ref-stems", action="append", default=[])
    ap.add_argument("--out", required=True)
    ap.add_argument("--groups")
    ap.add_argument("--preset", default=DEFAULT_PRESET)
    ap.add_argument("--keep", action="append", choices=["drums", "bass", "other", "vocals"])
    ap.add_argument("--full-match", action="store_true")
    ap.add_argument("--target-lufs", help="number, or 'ref' = loudness of the reference")
    ap.add_argument("--loud", type=float, help="the second master is this many dB louder (0 = one master)")
    ap.add_argument("--quieter", type=float, default=1.5)
    ap.add_argument("--matchering", action="store_true")
    ap.add_argument("--max-move", type=float, help="max dB a group (e.g. the 808) may move per pass")
    ap.add_argument("--duck-db", type=float, help="808 dip under the kick, dB")
    ap.add_argument("--drum-parallel", type=float, help="parallel compression blend on drums (0 = off)")
    ap.add_argument("--export-tracks", action="store_true",
                    help="ещё и каждая дорожка с той же обработкой, без мастеринга → out/tracks/")
    ap.add_argument("--sat808", type=float, default=0.0, help="808 грязнее (+дБ драйва) / чище (−)")
    ap.add_argument("--tape", type=float, default=0.0, help="ударные грязнее (+доля «плёнки», напр. 0.15) / чище (−)")
    ap.add_argument("--wet", type=float, default=0.0, help="мелодия влажнее (+дБ ревера) / суше (−; −60 = без ревера)")
    ap.add_argument("--delay", action="append", default=[], choices=["other", "vocals"],
                    help="дилэй в такт на мелодию (other) / вокал (vocals)")
    ap.add_argument("--no-fx", action="store_true", help="без сатурации, ревера и дилэя")
    ap.add_argument("--gain", action="append", default=[], metavar="PART=DB",
                    help="её правка после прослушивания: kick/snare/hats/drums/bass/other/vocals, напр. snare=-2")
    a = ap.parse_args()
    a.preset, preset = resolve_preset(a.preset)
    for k in ("keep", "max_move", "duck_db", "drum_parallel", "target_lufs", "loud"):
        if getattr(a, k) is None:
            setattr(a, k, preset[k])
    a.full_match = a.full_match or bool(preset["full_match"])
    if preset["eq_strength"] != 1.0:
        f = float(preset["eq_strength"])
        am.EQ_STYLE = {g: (s, min(1.0, st * f) if g != "master" else st, b, c)
                       for g, (s, st, b, c) in am.EQ_STYLE.items()}
    print(f"Пресет: «{a.preset}»")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    # 0) what is each track? (a reference lying in the stems folder is not a track)
    in_stems = [Path(r).name for r in a.ref if Path(r).resolve().parent == Path(a.stems).resolve()]
    if a.groups:
        overrides = json.load(open(a.groups))
        overrides.update({n: "skip" for n in in_stems})
    else:
        from groups_auto import auto_groups
        print("0/4 Определяю дорожки")
        overrides = auto_groups(a.stems, out, skip=in_stems)
        for k, v in overrides.items():
            print(f"  {k} → {v}")
        print(f"  (если что-то не так — поправь {out / 'groups_auto.json'} и запусти с --groups)")

    cache = None
    if not a.ref:
        if not a.library:
            ap.error("нужен --ref или --library")
        from find_ref import index, search
        print("  подбираю референсы из библиотеки")
        index(a.library)
        beat = sum(t["x"] for t in am.load_stems(a.stems, overrides, log=lambda *_: None))
        save(out / "_beat_for_search.wav", beat * (0.5 / max(1e-9, abs(beat).max())))
        found = search(a.library, out / "_beat_for_search.wav", a.top_refs, a.genre)
        for r in found["results"]:
            print(f"  {r['path']} (балл {r['score']:.2f})")
        a.ref = [str(Path(a.library) / r["path"]) for r in found["results"]]
        cache = Path(a.library) / "_stems"

    print("1/4 Анализ референсов")
    infos = []
    for i, r in enumerate(a.ref):
        rs = a.ref_stems[i] if i < len(a.ref_stems) else None
        infos.append(analyze_reference(r, out, rs, cache_dir=cache))
    ref = merge_references(infos)
    with open(out / "reference_analysis.json", "w") as f:
        json.dump(ref, f, ensure_ascii=False, indent=1, default=float)

    print("2/4 Автосведение")
    am.LOCK_GROUPS = set() if a.full_match else set(a.keep)
    am.MAX_BALANCE_MOVE, am.DUCK_DB, am.DRUM_PARALLEL = a.max_move, a.duck_db, a.drum_parallel
    gains = dict(preset.get("gains", {}))
    for gpart in a.gain:
        k, v = gpart.split("=")
        gains[k.strip()] = gains.get(k.strip(), 0.0) + float(v)
    am.USER_GAINS = {k: v for k, v in gains.items() if v}
    am.EXPORT_TRACKS = a.export_tracks
    tape = list(preset.get("drum_tape") or [0.0, 0.0])
    if a.tape:
        tape = [tape[0] or 6.0, round(max(0.0, min(1.0, tape[1] + a.tape)), 2)]
    am.SAT_808 = bool(preset.get("sat_808", True)) and not a.no_fx
    am.SAT_808_EXTRA_DB = 0.0 if a.no_fx else a.sat808
    am.DRUM_TAPE = (0.0, 0.0) if a.no_fx else tuple(tape)
    am.REVERB = bool(preset.get("reverb", True)) and not a.no_fx
    am.REVERB_EXTRA_DB = 0.0 if a.no_fx else a.wet
    am.DELAY_GROUPS = [] if a.no_fx else a.delay
    fx_said = [f"808 {a.sat808:+g} дБ сатурации" if a.sat808 else "", f"плёнка на ударных {tape[1]:.0%}" if tape[1] else "",
               f"ревер {a.wet:+g} дБ" if a.wet else "", "дилэй на " + "/".join(a.delay) if a.delay else ""]
    if any(fx_said):
        print("  эффекты: " + ", ".join(f for f in fx_said if f))
    if am.USER_GAINS:
        print("  правки: " + ", ".join(f"{k} {v:+g} дБ" for k, v in am.USER_GAINS.items()))
    _, dec = am.automix(a.stems, ref, out, overrides)

    print("3/4 Мастеринг")
    pre = load(out / "premaster.wav")
    m, desc = {}, {}
    base = round(ref["mix"]["lufs"], 1) if str(a.target_lufs).lower() == "ref" else float(a.target_lufs)
    targets = [base] + ([round(base + float(a.loud), 1)] if float(a.loud) else [])
    for target in targets:
        y, info = master_own(pre, ref, target, ref.get("cutoff_hz"))
        tag = f"{lufs_name(target)} LUFS"
        save(out / f"master {tag}.wav", y)
        m[tag] = info
        desc[tag] = describe(y)
    if a.matchering:
        mm = master(out / "premaster.wav", a.ref[0], out, ref["mix"]["lufs"], a.quieter,
                    cutoff_hz=ref.get("cutoff_hz"))
        desc["Matchering"] = describe(load(mm["matchering"]))
    with open(out / "master_decisions.json", "w") as f:
        json.dump(m, f, ensure_ascii=False, indent=1, default=float)

    print("4/4 Отчёт")
    rep = build_report(ref, dec, m, desc)
    rep = rep.replace("# Отчёт автосведения\n", f"# Отчёт автосведения\n\nПресет: «{a.preset}»\n", 1)
    (out / "report.md").write_text(rep, encoding="utf-8")
    print(rep)
    print(f"Готово за {time.time() - t0:.0f} с → {out}")


if __name__ == "__main__":
    main()
