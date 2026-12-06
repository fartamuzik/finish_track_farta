"""Plain-language report: what was changed and how the result compares to the reference."""
import numpy as np

from common import REPORT_BANDS

GROUP_RU = {"drums": "Барабаны", "bass": "Бас / 808", "other": "Мелодия и остальное", "vocals": "Вокал"}


def hz(f):
    return f"{f / 1000:g} кГц" if f >= 1000 else f"{f:g} Гц"


def band_diff_lines(mine, ref, min_db=2.0):
    out = []
    for (name, _, _), a, b in zip(REPORT_BANDS, mine, ref):
        d = a - b
        if abs(d) >= min_db:
            out.append(f"{name}: {'больше' if d > 0 else 'меньше'} на {abs(d):.1f} дБ")
    return out


def metrics_row(label, d):
    return (f"| {label} | {d['lufs']:.1f} | {d['true_peak']:.1f} | {d['punch']:.1f} | "
            f"{d['width']:.1f} |")


def build_report(ref, dec, masters, mastered_desc):
    L = ["# Отчёт автосведения", ""]
    refs = ref["file"] if isinstance(ref["file"], list) else [ref["file"]]
    L.append("Референс: " + ", ".join(r.split("/")[-1] for r in refs))
    if ref.get("cutoff_hz"):
        L.append(f"Референс сжат с потерями: всё выше ~{ref['cutoff_hz'] / 1000:.1f} кГц в нём срезано "
                 f"(типично для YouTube). Эту часть я не подгоняла под него — верх в мастере взят из "
                 f"твоего бита.")
    L.append("")
    L.append("## Что изменено по группам")
    for g, d in dec["groups"].items():
        L.append(f"### {GROUP_RU.get(g, g)}")
        if "target_rel_db" in d:
            ch = d["balance_change_db"]
            word = "громче" if ch > 0 else "тише"
            L.append(f"- Относительно всего бита: было {d['rel_before']:+.1f} дБ, стало "
                     f"{d['rel_after']:+.1f} дБ (сделано {word} на {abs(ch):.1f} дБ).")
        if d.get("note"):
            L.append(f"- {d['note']}.")
        moves = d.get("eq_moves") or []
        if moves:
            L.append("- EQ: " + ", ".join(f"{v:+.1f} дБ около {hz(f)}" for v, f in moves) + ".")
        if d.get("compressor"):
            c = d["compressor"]
            L.append(f"- Компрессор: порог {c['threshold_db']} дБ, ratio {c['ratio']}:1, атака "
                     f"{c['attack_ms']:g} мс, восстановление {c['release_ms']:g} мс "
                     f"(у тебя удары торчали сильнее, чем в референсе: {d['before']['punch']:.1f} "
                     f"против {ref['stems'][g]['punch']:.1f} дБ).")
        elif g in ("drums", "bass") and g in ref["stems"] and np.isfinite(d["before"]["punch"]):
            diff = d["before"]["punch"] - ref["stems"][g]["punch"]
            if diff < -3:
                L.append(f"- Обрати внимание: удары здесь выступают на {abs(diff):.1f} дБ меньше, чем в "
                         f"референсе. Возможно, группа пережата в FL (компрессор/клиппер) или хэты и "
                         f"перкуссия слишком громкие по сравнению с бочкой и снейром.")
        if d.get("parallel_comp"):
            L.append(f"- Плотность: параллельная компрессия (сжатая копия подмешана к сухим барабанам "
                     f"на {round(d['parallel_comp']['blend'] * 100)}%): удар остаётся, тело прибавляется.")
        if d.get("capped"):
            L.append(f"- По референсу нужно было сдвинуть на {d.get('needed_change_db', 0):+.1f} дБ; за один "
                     f"проход ограничено ±{d['capped']:g} дБ.")
        if d.get("side_gain_db"):
            L.append(f"- Стерео: боковой сигнал {d['side_gain_db']:+.1f} дБ.")
        L.append("")
    hp = [t for t in dec["tracks"] if t["highpass_hz"]]
    if hp:
        L.append("Срез низа на дорожках: " + "; ".join(f"{t['name']} — ниже {t['highpass_hz']} Гц"
                                                       for t in hp) + ".")
    if dec.get("kick_duck_db"):
        L.append(f"808/бас приседает на {dec['kick_duck_db']:g} дБ на каждый удар бочки (сайдчейн), "
                 f"чтобы бочка пробивала.")
    if dec.get("mono_below_hz"):
        L.append(f"Низ ниже {dec['mono_below_hz']} Гц сведён в моно (как у референса).")
    L.append("")
    L.append("## Что было не так в исходном сведении (по сравнению с референсом)")
    lines = band_diff_lines(dec["original_mix"]["bands"], ref["mix"]["bands"])
    for g, d in dec["groups"].items():
        need = d.get("needed_change_db", d.get("balance_change_db", 0))
        if "target_rel_db" in d and abs(need) >= 1.5:
            lines.append(f"{GROUP_RU.get(g, g)}: {'тише' if need > 0 else 'громче'} "
                         f"нужного на {abs(need):.1f} дБ")
    L += [f"- {s}" for s in lines] or ["- Существенных расхождений не найдено."]
    L.append("")
    L.append("## Итоговые цифры")
    L.append("| Версия | LUFS | True peak, дБ | Удар (crest), дБ | Ширина (S/M), дБ |")
    L.append("|---|---|---|---|---|")
    L.append(metrics_row("Референс", ref["mix"]))
    L.append(metrics_row("Твой бит как был", dec["original_mix"]))
    L.append(metrics_row("После автосведения", dec["premaster"]))
    for k, d in mastered_desc.items():
        L.append(metrics_row(f"Мастер: {k}", d))
    L.append("")
    for k, d in mastered_desc.items():
        diffs = band_diff_lines(d["bands"], ref["mix"]["bands"])
        L.append(f"Тональный баланс «{k}» vs референс: " + ("; ".join(diffs) if diffs else
                                                         "в пределах ±2 дБ по всем полосам") + ".")
    L.append("")
    return "\n".join(L)
