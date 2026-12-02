"""Build a font kit from a kit.json: subset woff2 + CSS + tokens + desktop fonts + specimen + guide."""
from __future__ import annotations

import hashlib
import html
import json
import os
import shutil
import tempfile
from datetime import date
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

from . import bank as bk
from . import fontmetrics as fm

UNI_HEBREW = "U+0590-05FF,U+FB1D-FB4F,U+20AA,U+200C-200F,U+25CC,U+2010-2011"
UNI_LATIN = ("U+0020-007E,U+00A0-00FF,U+2013-2014,U+2018-201A,U+201C-201E,U+2022,U+2026,U+2030,U+2032-2033,"
             "U+20AC,U+2122,U+2212")
STEPS = [("small", -1), ("body", 0), ("lead", 1), ("h4", 2), ("h3", 3), ("h2", 4), ("h1", 5), ("display", 6)]
FALLBACK_PATHS = {
    "Arial": ["C:/Windows/Fonts/arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf"],
    "Times New Roman": ["C:/Windows/Fonts/times.ttf", "/System/Library/Fonts/Supplemental/Times New Roman.ttf"],
}
SAMPLE = {
    "project": "שדרות הפארק",
    "headline": "לגור מול הפארק, דקה מהעיר",
    "sub": "דירות 3, 4 ו‑5 חדרים ופנטהאוזים בבניין בוטיק בן 9 קומות",
    "body": ("הפרויקט ממוקם בלב השכונה החדשה, במרחק הליכה ממוסדות החינוך, ממרכז מסחרי ומתחנת הרכבת הקלה. "
             "כל דירה תוכננה עם מרפסת שמש רחבה, חניה ומחסן, ומפרט טכני עשיר שנבחר בקפידה. "
             "מועד האכלוס המשוער: רבעון שלישי 2028."),
    "cta": "לתיאום פגישה",
    "legal": ("ההדמיות להמחשה בלבד. המחירים צמודים למדד תשומות הבנייה. המוכר רשאי לשנות את המפרט בכפוף להוראות "
              "חוק המכר (דירות). ט.ל.ח."),
    "table": [["12", "4 חדרים", "3", "112 מ\"ר", "14 מ\"ר", "₪ 2,490,000"],
              ["17", "5 חדרים", "5", "134 מ\"ר", "16 מ\"ר", "₪ 3,180,000"],
              ["31", "פנטהאוז", "9", "168 מ\"ר", "62 מ\"ר", "₪ 5,750,000"]],
    "table_head": ["דירה", "סוג", "קומה", "שטח", "מרפסת", "מחיר"],
    "labels": ["סלון 28 מ\"ר", "חדר שינה הורים", "ממ\"ד", "מרפסת שמש", "מטבח", "חדר רחצה"],
    "mixed": "Penthouse Collection | קומה 9 | 168 מ\"ר | A+ Energy",
}


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _css_family(name: str) -> str:
    return f'"{name}"'


def _fallback_metrics(name: str) -> dict | None:
    store = bk.SKILL / "assets" / "fallback-metrics.json"
    for p in FALLBACK_PATHS.get(name, []):
        if os.path.exists(p):
            return fm.measure(open(p, "rb").read())
    if store.exists():
        return json.loads(store.read_text(encoding="utf-8")).get(name)
    return None


def fallback_face(family: str, m: dict, serif: bool) -> tuple[str, str] | None:
    """A metric-adjusted local fallback so Hebrew text does not jump when the web font arrives."""
    base = "Times New Roman" if serif else "Arial"
    fb = _fallback_metrics(base)
    a, b = fm.text_avg_advance(m), fm.text_avg_advance(fb or {})
    if not a or not b:
        return None
    adj = a / b
    name = f"{family} Fallback"
    css = (f"@font-face {{\n  font-family: {_css_family(name)};\n  src: local(\"{base}\");\n"
           f"  size-adjust: {adj * 100:.2f}%;\n  ascent-override: {m['ascent'] / adj * 100:.2f}%;\n"
           f"  descent-override: {m['descent'] / adj * 100:.2f}%;\n  line-gap-override: {m['line_gap'] / adj * 100:.2f}%;\n}}\n")
    return name, css


def _set_names(tt: TTFont, family: str, style: str) -> None:
    ps = (family + "-" + style).replace(" ", "")
    for rec in list(tt["name"].names):
        if rec.nameID in (1, 16):
            rec.string = family if rec.nameID == 16 or style in ("Regular", "Bold") else f"{family} {style}"
        elif rec.nameID in (2, 17):
            rec.string = style
        elif rec.nameID == 4:
            rec.string = f"{family} {style}"
        elif rec.nameID == 6:
            rec.string = ps
        elif rec.nameID == 3:
            rec.string = f"type-foundry:{ps}"


WEIGHT_NAMES = {100: "Thin", 200: "ExtraLight", 300: "Light", 400: "Regular", 500: "Medium", 600: "SemiBold",
                700: "Bold", 800: "ExtraBold", 900: "Black"}


def _style_name(w: int) -> str:
    return WEIGHT_NAMES.get(w, f"W{w}")


def build(kit_path: str, out_dir: str | None = None) -> dict:
    kit = json.loads(Path(kit_path).read_text(encoding="utf-8"))
    out = Path(out_dir or kit.get("out") or Path(kit_path).with_suffix("").as_posix() + "-kit").resolve()
    for sub in ("web/fonts", "desktop", "licences"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    metrics = bk.load_metrics()
    sample = {**SAMPLE, **kit.get("sample", {})}
    warnings: list[str] = []
    manifest: list[dict] = []
    fams: dict[str, dict] = {}
    for role, r in kit["roles"].items():
        f = fams.setdefault(r["family"], {"weights": set(), "roles": [], "axes": {}})
        f["weights"] |= set(int(w) for w in r["weights"])
        for k, v in r.get("axes", {}).items():      # e.g. {"wdth": 80}; one setting per family per kit
            if f["axes"].setdefault(k, v) != v:
                raise SystemExit(f"{r['family']}: roles ask for different {k} values; use one per family")
        f["roles"].append(role)

    num = kit["roles"].get("numeric")
    if num and num["family"].startswith("lib:"):
        from . import forge as fg
        num_tab = fg.lib_card(num["family"][4:])["facts"].get("tabular_numerals")
    else:
        num_tab = bool(num) and metrics.get(num["family"], {}).get("facts", {}).get("tabular_numerals")
    if num and not num_tab:
        warnings.append(f"numeric role uses '{num['family']}', which has no tabular numerals: digits in price "
                        f"columns will not align. Pick a family with tabular digits (tf.py bank-list --role numeric).")
    css_faces, css_fallbacks, fam_css = [], [], {}
    tmp = Path(tempfile.mkdtemp(prefix="tfkit_"))
    try:
        for fid, f in fams.items():
            if fid.startswith("lib:"):          # a forged family from the font library: files are ready-made
                from . import forge as fg
                card = fg.lib_card(fid[4:])
                src, safe = fg.library_dir() / fid[4:], "lib-" + fid[4:]
                want, have = sorted(f["weights"]), card["weights"]
                bad = [w for w in want if w not in have]
                if bad:
                    raise SystemExit(f"{card['name']}: weights {bad} are not in the library entry (it has {have}). "
                                     f"Add them to its recipe and run: tf.py forge <recipe> --replace")
                if f["axes"]:
                    raise SystemExit(f"{card['name']}: a library family has its width fixed in the recipe; remove 'axes'")
                lic_name = f"{safe}-{card['licence_file'].replace('LICENCE-', '')}"
                shutil.copy(src / card["licence_file"], out / "licences" / lic_name)
                shutil.copy(src / "card.json", out / "licences" / f"{safe}-provenance.json")
                for w in want:
                    for use, sub in (("desktop/print", "desktop"), ("web", "web/fonts")):
                        fl = next(x for x in card["files"] if x["use"] == use and x["weight"] == w)
                        dst = out / sub / Path(fl["file"]).name
                        shutil.copy(src / fl["file"], dst)
                        manifest.append({"file": str(dst.relative_to(out)).replace("\\", "/"), "family": card["name"],
                                         "weight": w if use != "web" else str(w), "use": use, "sha256": _sha(dst),
                                         "bytes": dst.stat().st_size})
                        if use == "web":
                            css_faces.append(
                                f"@font-face {{\n  font-family: {_css_family(card['name'])};\n"
                                f"  src: url(\"fonts/{dst.name}\") format(\"woff2\");\n  font-weight: {w};\n"
                                f"  font-style: normal;\n  font-display: swap;\n}}\n")
                serif = "serif" in (card.get("class") or "")
                m = card["metrics"][str(400 if 400 in have else want[0])]
                fb = fallback_face(card["name"], m, serif)
                generic = "serif" if serif else "sans-serif"
                if fb:
                    css_fallbacks.append(fb[1])
                    fam_css[fid] = f"{_css_family(card['name'])}, {_css_family(fb[0])}, {generic}"
                else:
                    fam_css[fid] = f"{_css_family(card['name'])}, {'Times New Roman' if serif else 'Arial'}, {generic}"
                off = [r for r in f["roles"] if r not in card["usage"]["roles"]
                       and not (r == "heading" and "display" in card["usage"]["roles"])]
                if off:
                    warnings.append(f"{card['name']}: used for {off}, but its library card recommends "
                                    f"{card['usage']['roles']} only.")
                f.update(css_name=card["name"], range=(min(have), max(have)),
                         licence_record={"path": f"licences/{lic_name}", "sha256": _sha(src / card["licence_file"])},
                         entry={"family": card["name"], "licence": card["licence"], "class": card.get("class")},
                         rec={"licence_file": card["licence_file"]},
                         lic_path=f"licences/{lic_name}",
                         provenance=f"נגזר מ {card['base']['family']}; תעודת מקור: licences/{safe}-provenance.json")
                continue
            e = bk.entry(fid)
            rec = metrics.get(fid)
            if not e or not rec:
                raise SystemExit(f"'{fid}' is not in the bank or not synced. Run: tf.py bank-sync {fid}")
            if e.get("licence", "OFL-1.1") not in ("OFL-1.1", "Apache-2.0", "UFL-1.0"):
                raise SystemExit(f"'{fid}' has licence {e.get('licence')}: the kit builder only ships open-licence fonts")
            cache = bk.cache_dir() / fid
            lic = rec.get("licence_file")
            rfn = False
            if lic and (cache / lic).exists():
                shutil.copy(cache / lic, out / "licences" / f"{fid}-{lic}")
                f["licence_record"] = {"path": f"licences/{fid}-{lic}", "sha256": _sha(cache / lic)}
                import re as _re
                head = (cache / lic).read_text(encoding="utf-8", errors="ignore")[:700].split("This Font Software")[0]
                reserved = _re.findall(r"Reserved Font Names?\s+[\"'“‘]?([^\"'”’.,\n(]+)", head, flags=_re.I)
                # a modified file must be renamed only when its name uses a reserved word
                rfn = any(w.strip().lower() in e["family"].lower() for w in reserved if w.strip())
            if f["axes"]:
                rfn = True      # a non-default width is a modified design: never ship it under the stock name
            if not (lic and (cache / lic).exists()):
                warnings.append(f"{fid}: licence file missing in cache; re-run bank-sync --force")
            family = e["family"]
            desktop_family = f"{kit['name']} {family}" if rfn else family
            if rfn:
                warnings.append(f"{family}: this kit ships a modified cut (reserved name or non-default axis "
                                f"{f['axes'] or ''}), so the files are named '{desktop_family}' to avoid clashing "
                                f"with the stock family.")
            css_name = desktop_family
            want = sorted(f["weights"])
            lo, hi = rec["weights"][0], rec["weights"][-1]
            serif = e.get("class", "").startswith(("serif", "slab")) or "serif" in e.get("class", "")
            if rec.get("variable"):
                bad = [w for w in want if not lo <= w <= hi]
                if bad:
                    raise SystemExit(f"{family}: weights {bad} are outside its axis range {lo}-{hi}")
                src = bk.roman_file(fid)
                tt = TTFont(str(src))
                pin = {a.axisTag: min(max(f["axes"].get(a.axisTag, a.defaultValue), a.minValue), a.maxValue)
                       for a in tt["fvar"].axes if a.axisTag != "wght"}
                unknown = set(f["axes"]) - set(pin)
                if unknown:
                    warnings.append(f"{family}: has no {sorted(unknown)} axis; setting ignored")
                wmin, wmax = min(want), max(want)
                if wmin == wmax:
                    web = instancer.instantiateVariableFont(tt, {**pin, "wght": wmin}, inplace=False)
                    wdesc = str(wmin)
                else:
                    web = instancer.instantiateVariableFont(tt, {**pin, "wght": (wmin, wmax)}, inplace=False)
                    wdesc = f"{wmin} {wmax}"
                if rfn:
                    _set_names(web, css_name, "Regular")
                webttf = tmp / f"{fid}-web.ttf"
                web.save(str(webttf))
                jobs = [(webttf, wdesc, f"{fid}-{wdesc.replace(' ', '_')}.woff2")]
                for w in want:              # exact static instances for desktop tools and print
                    inst = instancer.instantiateVariableFont(TTFont(str(src)), {**pin, "wght": w}, inplace=False)
                    _set_names(inst, desktop_family, _style_name(w))
                    inst["OS/2"].usWeightClass = w
                    p = out / "desktop" / f"{desktop_family.replace(' ', '')}-{_style_name(w)}.ttf"
                    inst.save(str(p))
                    manifest.append({"file": str(p.relative_to(out)).replace("\\", "/"), "family": desktop_family,
                                     "weight": w, "use": "desktop/print", "sha256": _sha(p), "bytes": p.stat().st_size})
            else:
                jobs = []
                for w in want:
                    p = bk.static_file(fid, w)
                    real = fm.open_font(p.read_bytes())["OS/2"].usWeightClass
                    if real != w:
                        warnings.append(f"{family}: weight {w} does not exist (static family: {rec['weights']}); "
                                        f"using {real}. Never fake bold in CSS or in a design tool.")
                    jobs.append((p, str(real), f"{fid}-{real}.woff2"))
                    d = out / "desktop" / p.name
                    shutil.copy(p, d)
                    manifest.append({"file": str(d.relative_to(out)).replace("\\", "/"), "family": family,
                                     "weight": real, "use": "desktop/print", "sha256": _sha(d), "bytes": d.stat().st_size})
            seen = set()
            for srcp, wdesc, name in jobs:
                if name in seen:
                    continue
                seen.add(name)
                dst = out / "web" / "fonts" / name
                subset.main([str(srcp), f"--unicodes={UNI_HEBREW},{UNI_LATIN}", "--layout-features=*",
                             "--flavor=woff2", "--no-hinting", f"--output-file={dst}"])
                manifest.append({"file": f"web/fonts/{name}", "family": css_name, "weight": wdesc, "use": "web",
                                 "sha256": _sha(dst), "bytes": dst.stat().st_size})
                css_faces.append(
                    f"@font-face {{\n  font-family: {_css_family(css_name)};\n  src: url(\"fonts/{name}\") format(\"woff2\");\n"
                    f"  font-weight: {wdesc};\n  font-style: normal;\n  font-display: swap;\n}}\n")
            m = bk.metrics_at(fid, 400 if lo <= 400 <= hi else want[0], metrics)
            fb = fallback_face(css_name, m, serif) if m else None
            generic = "serif" if serif else "sans-serif"
            if fb:
                css_fallbacks.append(fb[1])
                fam_css[fid] = f"{_css_family(css_name)}, {_css_family(fb[0])}, {generic}"
            else:
                fam_css[fid] = f"{_css_family(css_name)}, {'Times New Roman' if serif else 'Arial'}, {generic}"
                warnings.append(f"{family}: no fallback metrics available; plain fallback used")
            f.update(css_name=css_name, entry=e, rec=rec, range=(lo, hi))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- tokens
    sc = {"base_px": 18, "ratio": 1.25, "mobile_base_px": 16, "mobile_ratio": 1.2, **kit.get("scale", {})}
    sizes = {n: round(sc["base_px"] * sc["ratio"] ** k * 2) / 2 for n, k in STEPS}
    msizes = {n: round(sc["mobile_base_px"] * sc["mobile_ratio"] ** k * 2) / 2 for n, k in STEPS}
    roles = {}
    for role, r in kit["roles"].items():
        roles[role] = {"family": fam_css[r["family"]], "family_id": r["family"],
                       "weights": sorted(int(w) for w in r["weights"]),
                       "line_height": r.get("line_height", 1.15 if role in ("display", "heading") else 1.6),
                       "tracking_em": r.get("tracking_em", 0), "features": r.get("features", [])}
    tokens = {"name": kit["name"], "built": date.today().isoformat(), "direction": "rtl", "roles": roles,
              "scale": sc, "size_px": sizes, "size_px_mobile": msizes, "print_pt": kit.get("print_pt", {}),
              "reference": kit.get("reference")}
    (out / "tokens.json").write_text(json.dumps(tokens, ensure_ascii=False, indent=2), encoding="utf-8")

    v = [":root {"]
    for role, t in roles.items():
        v.append(f"  --font-{role}: {t['family']};")
        v.append(f"  --lh-{role}: {t['line_height']};")
        v.append(f"  --tracking-{role}: {t['tracking_em']}em;")
        for i, w in enumerate(t["weights"]):
            v.append(f"  --fw-{role}{'' if i == 0 else '-strong' if i == len(t['weights']) - 1 else f'-{i}'}: {w};")
    for n, s in sizes.items():
        v.append(f"  --fs-{n}: {s / 16:.4g}rem; /* {s}px */")
    v.append("}")
    v.append("@media (max-width: 640px) {\n  :root {")
    for n, s in msizes.items():
        v.append(f"    --fs-{n}: {s / 16:.4g}rem; /* {s}px */")
    v.append("  }\n}")
    (out / "web" / "tokens.css").write_text("\n".join(v) + "\n", encoding="utf-8")
    (out / "web" / "fonts.css").write_text(
        "/* type-foundry kit: " + kit["name"] + " */\n" + "".join(css_faces) + "".join(css_fallbacks), encoding="utf-8")
    tw = "// merge into tailwind.config theme.extend\nmodule.exports = {\n  fontFamily: {\n" + "".join(
        f"    {json.dumps(role)}: [{', '.join(json.dumps(p.strip().strip(chr(34))) for p in t['family'].split(','))}],\n"
        for role, t in roles.items()) + "  },\n};\n"
    (out / "web" / "tailwind.fonts.js").write_text(tw, encoding="utf-8")
    preload = [m["file"] for m in manifest if m["use"] == "web"][:2]

    _specimen(out, kit, roles, sizes, fams, sample)
    _guide(out, kit, roles, sizes, msizes, fams, manifest, warnings, preload)
    result = {"kit": str(out), "licence_manifest_version": 1,
              "families": {fid: {"licence_file": f.get("licence_record"),
                                 "css_name": f["css_name"], "weights": sorted(f["weights"]),
                                                  "roles": f["roles"]} for fid, f in fams.items()},
              "files": manifest, "warnings": warnings, "preload_hint": preload,
              "web_bytes_total": sum(m["bytes"] for m in manifest if m["use"] == "web")}
    (out / "manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.copy(kit_path, out / "kit.json")
    return result


def _specimen(out, kit, roles, sizes, fams, sample) -> None:
    def role(*names):
        for n in names:
            if n in roles:
                return n
        return next(iter(roles))
    d, b, nmr, lab = role("display", "heading"), role("body"), role("numeric", "body"), role("label", "body")
    esc = html.escape
    rows = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in r) + "</tr>" for r in sample["table"])
    head = "".join(f"<th>{esc(c)}</th>" for c in sample["table_head"])
    weights = ""
    for fid, f in fams.items():
        for w in sorted(f["weights"]):
            weights += (f'<p class="w" style="font-family:{esc(roles[f["roles"][0]]["family"])};font-weight:{w}">'
                        f'<span class="tag">{esc(f["entry"]["family"])} {w}</span>אבגדהוזחטיכלמנסעפצקרשת ךםןףץ 0123456789 ₪ %</p>')
    ref = kit.get("reference")
    ref_html = f'<p class="tag">רפרנס: {esc(str(ref))}</p>' if ref else ""
    page = f"""<!doctype html>
<html lang="he" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(kit['name'])} | דף דוגמה טיפוגרפי</title>
<link rel="stylesheet" href="web/fonts.css"><link rel="stylesheet" href="web/tokens.css">
<style>
*{{box-sizing:border-box}} body{{margin:0;background:#f6f4ef;color:#1d1d1b;font-family:var(--font-{b});font-size:var(--fs-body);line-height:var(--lh-{b});font-weight:var(--fw-{b})}}
main{{max-width:1080px;margin:0 auto;padding:48px 28px 96px}} section{{padding:36px 0;border-top:1px solid #d9d4c7}}
.tag{{font:500 12px/1.4 Arial,sans-serif;color:#8a8372;letter-spacing:.02em;display:block;margin-bottom:6px;direction:rtl}}
.project{{font-family:var(--font-{lab});font-size:var(--fs-small);letter-spacing:var(--tracking-{lab});color:#8a6d3b;margin:0 0 10px}}
h1{{font-family:var(--font-{d});font-size:var(--fs-display);line-height:var(--lh-{d});letter-spacing:var(--tracking-{d});font-weight:var(--fw-{d}-strong,var(--fw-{d}));margin:0 0 14px;text-wrap:balance}}
h2{{font-family:var(--font-{d});font-size:var(--fs-h2);line-height:1.2;font-weight:var(--fw-{d});margin:0 0 12px}}
.sub{{font-size:var(--fs-lead);line-height:1.45;max-width:34em;margin:0 0 22px}}
.body{{max-width:62ch;margin:0 0 18px;text-wrap:pretty}}
.cta{{display:inline-block;background:#1d1d1b;color:#fff;padding:14px 30px;border-radius:2px;font-weight:var(--fw-{b}-strong,600);font-size:var(--fs-body)}}
table{{border-collapse:collapse;width:100%;font-family:var(--font-{nmr});font-variant-numeric:tabular-nums lining-nums}}
th,td{{text-align:right;padding:12px 10px;border-bottom:1px solid #d9d4c7}} th{{font-size:var(--fs-small);font-weight:var(--fw-{b}-strong,600);color:#6b6558}}
td:last-child{{font-weight:var(--fw-{nmr}-strong,var(--fw-{nmr}));white-space:nowrap}}
.labels{{display:flex;flex-wrap:wrap;gap:10px 26px;font-family:var(--font-{lab});font-size:var(--fs-small)}}
.legal{{font-size:12px;line-height:1.5;color:#6b6558;max-width:80ch}}
.w{{font-size:26px;line-height:1.5;margin:0 0 12px}} .scale p{{margin:0 0 8px;font-family:var(--font-{d});font-weight:var(--fw-{d});line-height:1.2}}
.tablewrap{{overflow-x:auto}} td,th{{white-space:nowrap}}
.dark{{background:#1d1d1b;color:#f6f4ef;padding:32px 28px;margin-top:10px}} .dark h2{{color:#e8d9b5}}
</style></head><body><main>
<span class="tag">type-foundry | {esc(kit['name'])} | דף דוגמה. לבחון ב‑100% ובטלפון.</span>{ref_html}
<p class="project">{esc(sample['project'])}</p>
<h1>{esc(sample['headline'])}</h1>
<p class="sub">{esc(sample['sub'])}</p>
<p class="body">{esc(sample['body'])}</p>
<span class="cta">{esc(sample['cta'])}</span>
<section><span class="tag">מספרים ומחירים (ספרות טבלאיות)</span><div class="tablewrap"><table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div></section>
<section><span class="tag">תוויות תכנית</span><div class="labels">{''.join(f'<span>{esc(l)}</span>' for l in sample['labels'])}</div>
<p style="margin-top:18px">{esc(sample['mixed'])}</p></section>
<section class="scale"><span class="tag">סולם גדלים</span>{''.join(f'<p style="font-size:var(--fs-{n})"><span class="tag">{n} {s}px</span>{esc(sample["headline"])}</p>' for n, s in reversed(list(sizes.items())))}</section>
<section><span class="tag">משקלים בערכה</span>{weights}</section>
<section><span class="tag">על רקע כהה</span><div class="dark"><h2>{esc(sample['headline'])}</h2><p class="body">{esc(sample['body'])}</p></div></section>
<section><span class="tag">אותיות קטנות</span><p class="legal">{esc(sample['legal'])}</p></section>
</main></body></html>"""
    (out / "specimen.html").write_text(page, encoding="utf-8")


def _guide(out, kit, roles, sizes, msizes, fams, manifest, warnings, preload) -> None:
    L = [f"# מדריך טיפוגרפי: {kit['name']}", "",
         f"נבנה ב {date.today().isoformat()} על ידי type-foundry. מקור האמת לערכים הוא `tokens.json`.", ""]
    if kit.get("reference"):
        L += [f"רפרנס שנמדד: {kit['reference']}", ""]
    if kit.get("rationale"):
        L += ["## למה הגופנים האלה", "", kit["rationale"], ""]
    L += ["## משפחות ורישוי", "", "| משפחה | תפקידים | משקלים | רישיון | קובץ רישיון |", "|---|---|---|---|---|"]
    for fid, f in fams.items():
        lic = f["rec"].get("licence_file") or "חסר"
        L.append(f"| {f['css_name']} | {', '.join(f['roles'])} | {', '.join(str(w) for w in sorted(f['weights']))} | "
                 f"{f['entry'].get('licence', 'OFL-1.1')} | {f.get('lic_path') or f'licences/{fid}-{lic}'} |")
    prov = [f"- {f['css_name']}: {f['provenance']}" for f in fams.values() if f.get("provenance")]
    if prov:
        L += ["", "גופנים מספריית type-foundry (נוצרו על בסיס גופן ברישיון פתוח, בלי שימוש בקווי מתאר של גופן אחר):", ""] + prov
    L += ["", "## תפקידים", "", "| תפקיד | משפחה | משקלים | גובה שורה | ריווח אותיות |", "|---|---|---|---|---|"]
    for role, t in roles.items():
        L.append(f"| {role} | {fams[t['family_id']]['css_name']} | {', '.join(map(str, t['weights']))} | "
                 f"{t['line_height']} | {t['tracking_em']}em |")
    L += ["", "## סולם גדלים (מסך)", "", "| שלב | דסקטופ px | מובייל px |", "|---|---|---|"]
    for n in sizes:
        L.append(f"| {n} | {sizes[n]} | {msizes[n]} |")
    if kit.get("print_pt"):
        L += ["", "## גדלים לדפוס (נקודות)", "", "| שימוש | pt |", "|---|---|"]
        L += [f"| {k} | {v} |" for k, v in kit["print_pt"].items()]
    L += ["", "## איך משתמשים", "",
          "- אתר ודף נחיתה: להעתיק את התיקייה `web/`, לקשר `fonts.css` ו `tokens.css`, ולהשתמש רק במשתנים "
          "(`var(--font-display)` וכו'). אין לטעון גופן מ CDN חיצוני במקביל.",
          f"- טעינה מוקדמת: `<link rel=\"preload\" as=\"font\" type=\"font/woff2\" crossorigin href=\"{preload[0] if preload else 'web/fonts/...'}\">` "
          "לגופן של הכותרת הראשית בלבד.",
          "- חוברת, תכנית צבועה, מצגת, קנבה, וורד: להתקין או להעלות את הקבצים מתיקיית `desktop/`. אלה המשקלים "
          "המדויקים של הערכה, ואין להדגיש או להטות באופן מלאכותי.",
          "- PDF לדפוס: לאחר הייצוא להריץ `tf.py print-check <file.pdf>` ולוודא שכל הגופנים מוטמעים ואין Type 3.",
          "- מספרים בטבלאות מחירים: `font-variant-numeric: tabular-nums lining-nums` (או הפיצ'ר tnum בכלי העיצוב).",
          "", "## כללים שלא שוברים", "",
          "- עברית בלי ריווח אותיות שלילי, בלי כתב נטוי מלאכותי ובלי הדגשה מלאכותית.",
          "- לכל היותר שתי משפחות בחומר אחד; היררכיה נבנית מגודל, משקל, צבע ורווח.",
          "- יישור לימין, בלי יישור לשני הצדדים ובלי מיקוף.",
          "- מחיר, שטח ומספר דירה נקראים בטלפון בלי זום: לא פחות מ 16px במסך. השלב small בסולם מיועד "
          "לכיתוב משני ולאותיות קטנות בלבד.",
          "- קובץ woff2 שמשקלו רשום כטווח (למשל 300 700) הוא גופן משתנה שמכסה כל משקל בתוך הטווח.", ""]
    if warnings:
        L += ["## אזהרות מהבנייה", ""] + [f"- {w}" for w in warnings] + [""]
    L += ["## קבצים", "", "| קובץ | שימוש | משקל | גודל | sha256 |", "|---|---|---|---|---|"]
    for m in manifest:
        L.append(f"| {m['file']} | {m['use']} | {m['weight']} | {m['bytes'] // 1024} KB | {m['sha256'][:16]} |")
    (out / "TYPE-GUIDE.md").write_text("\n".join(L) + "\n", encoding="utf-8")


def _check_family_licences(out: Path, manifest: dict) -> list[str]:
    problems = []
    families = manifest.get("families") or {}
    if not families:
        return ["no family inventory; rebuild the kit to verify licences"]
    version = manifest.get("licence_manifest_version")
    if version not in (None, 1):
        return [f"unsupported licence manifest version: {version}"]
    licence_dir = (out / "licences").resolve()
    if not licence_dir.is_relative_to(out) or not licence_dir.is_dir():
        return ["missing licence directory in kit"]
    for fid, family in families.items():
        if version is None:
            # Older builds recorded the exact path in the generated guide.
            guide_path = out / "TYPE-GUIDE.md"
            guide = guide_path.read_text(encoding="utf-8") if guide_path.is_file() else ""
            rows = [line.strip("|").split("|") for line in guide.splitlines() if line.startswith("|")]
            paths = [r[4].strip() for r in rows if len(r) == 5 and r[0].strip() == family["css_name"]]
            prefix = fid.replace("lib:", "lib-", 1)
            if len(paths) != 1 or not paths[0].startswith(f"licences/{prefix}-"):
                problems.append(f"{fid}: no unambiguous licence reference in legacy kit; rebuild")
                continue
            record = {"path": paths[0]}
        else:
            record = family.get("licence_file") or {}
        path = (out / record.get("path", "")).resolve()
        if path.parent != licence_dir or not path.is_file() or not path.stat().st_size:
            problems.append(f"{fid}: missing licence file")
        elif version == 1 and _sha(path) != record.get("sha256"):
            problems.append(f"{fid}: licence file hash changed")
    return problems


def check(kit_dir: str) -> dict:
    out = Path(kit_dir).resolve()
    problems, info = [], []
    man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    css = (out / "web" / "fonts.css").read_text(encoding="utf-8")
    need = "אבגדהוזחטיכלמנסעפצקרשתךםןףץ0123456789₪.,:;!?%\"'()-–"
    for m in man["files"]:
        p = out / m["file"]
        if not p.exists():
            problems.append(f"missing file {m['file']}")
            continue
        if hashlib.sha256(p.read_bytes()).hexdigest() != m["sha256"]:
            problems.append(f"hash changed: {m['file']}")
        tt = TTFont(str(p))
        cmap = tt.getBestCmap()
        miss = [c for c in need if ord(c) not in cmap]
        if miss:
            problems.append(f"{m['file']}: missing glyphs {''.join(miss)}")
        if m["use"] == "web":
            if f"fonts/{p.name}" not in css:
                problems.append(f"{p.name} is not referenced in fonts.css")
            if p.stat().st_size > 150_000:
                info.append(f"{p.name} is {p.stat().st_size // 1024} KB: consider fewer weights")
    if "font-display: swap" not in css:
        problems.append("fonts.css has no font-display")
    problems.extend(_check_family_licences(out, man))
    for f in ("tokens.json", "specimen.html", "TYPE-GUIDE.md", "web/tokens.css"):
        if not (out / f).exists():
            problems.append(f"missing {f}")
    return {"kit": str(out), "ok": not problems, "problems": problems, "info": info,
            "web_kb": man.get("web_bytes_total", 0) // 1024, "warnings_from_build": man.get("warnings", [])}
