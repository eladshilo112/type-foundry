from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import bank as bk
from . import fontmetrics as fm


def _emit(obj, out: str | None = None) -> None:
    txt = json.dumps(obj, ensure_ascii=False, indent=2, default=str)
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(txt, encoding="utf-8")
        print(f"written: {out}")
    else:
        print(txt)


def match_font(src: str, top: int = 6) -> dict:
    """Rank bank fonts against a font file by measured, scale-free metrics."""
    data = fm.read_source(src)
    facts = fm.facts(fm.open_font(data))
    loc = None
    if "axes" in facts and "wght" in facts["axes"]:
        loc = {"wght": min(max(400, facts["axes"]["wght"][0]), facts["axes"]["wght"][2])}
    target = fm.measure(data, loc)
    if not target.get("stem_ratio"):
        return {"error": "the font has no measurable Hebrew glyphs (subset or Latin only); use match-crop instead",
                "facts": facts}
    metrics = bk.load_metrics()
    out = []
    for e in bk.open_entries():
        rec = metrics.get(e["id"])
        if not rec:
            continue
        pts = sorted((int(k), v) for k, v in rec["at"].items() if v.get("stem_ratio"))
        if not pts:
            continue
        # solve the weight whose stem matches the target
        w = pts[0][0]
        if target["stem_ratio"] >= pts[-1][1]["stem_ratio"]:
            w = pts[-1][0]
        else:
            for (w0, m0), (w1, m1) in zip(pts, pts[1:]):
                if m0["stem_ratio"] <= target["stem_ratio"] <= m1["stem_ratio"]:
                    t = (target["stem_ratio"] - m0["stem_ratio"]) / max(1e-9, m1["stem_ratio"] - m0["stem_ratio"])
                    w = w0 + (w1 - w0) * t if rec.get("variable") else (w0 if t < 0.5 else w1)
                    break
        m = bk.metrics_at(e["id"], w, metrics)
        d = 0.0
        parts = {}
        for k, wt in (("stem_ratio", 3.0), ("width_ratio", 2.5), ("contrast", 2.0), ("latin_x_to_hebrew", 0.8)):
            if target.get(k) and m.get(k):
                diff = abs(m[k] - target[k]) / target[k]
                parts[k] = round(m[k] / target[k], 3)
                d += wt * diff
        out.append({"id": e["id"], "family": e["family"], "class": e.get("class"),
                    "weight": int(round(w / 10) * 10) if rec.get("variable") else int(w),
                    "distance": round(d, 4), "ratio_to_target": parts})
    out.sort(key=lambda r: r["distance"])
    return {"target": {"facts": {k: facts.get(k) for k in ("family", "style", "manufacturer", "vendor_id",
                                                           "licence_url", "embedding", "axes")},
                       "metrics": target, "resolve": bk.resolve(facts.get("family") or "", facts)},
            "candidates": out[:top],
            "how_to_read": "distance 0 = same proportions; under 0.25 is a close substitute, over 0.6 is a different "
                           "design. Confirm the top two with a specimen before deciding."}


def run(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(prog="tf.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor")
    p = sub.add_parser("bank-sync"); p.add_argument("ids", nargs="*"); p.add_argument("--force", action="store_true")
    p = sub.add_parser("bank-list"); p.add_argument("--role"); p.add_argument("--class", dest="cls")
    p = sub.add_parser("resolve"); p.add_argument("names", nargs="+")
    p = sub.add_parser("inspect-pdf"); p.add_argument("file"); p.add_argument("--out", required=True)
    p.add_argument("--max-pages", type=int, default=12)
    p = sub.add_parser("render-pdf"); p.add_argument("file"); p.add_argument("--page", type=int, default=1)
    p.add_argument("--out", required=True); p.add_argument("--dpi", type=int, default=200)
    p = sub.add_parser("print-check"); p.add_argument("file")
    p = sub.add_parser("crop"); p.add_argument("image"); p.add_argument("--box", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("inspect-font"); p.add_argument("src"); p.add_argument("--wght", type=float)
    p = sub.add_parser("web-spec"); p.add_argument("probe"); p.add_argument("--fetch-fonts", action="store_true")
    p.add_argument("--out")
    p = sub.add_parser("probe-web"); p.add_argument("url"); p.add_argument("--out", required=True)
    p.add_argument("--mobile", action="store_true"); p.add_argument("--no-fetch-fonts", action="store_true")
    p = sub.add_parser("match-spec"); p.add_argument("spec"); p.add_argument("--max", type=int, default=6)
    p.add_argument("--top", type=int, default=4)
    p = sub.add_parser("match-crop"); p.add_argument("image"); p.add_argument("--text", required=True)
    p.add_argument("--ids", nargs="*"); p.add_argument("--top", type=int, default=6); p.add_argument("--out")
    p = sub.add_parser("match-font"); p.add_argument("src"); p.add_argument("--top", type=int, default=6)
    p = sub.add_parser("build-kit"); p.add_argument("kit"); p.add_argument("--out")
    p = sub.add_parser("check-kit"); p.add_argument("dir")
    sub.add_parser("selftest")
    p = sub.add_parser("forge-fit"); p.add_argument("image"); p.add_argument("--text", required=True)
    p.add_argument("--bases", nargs="*"); p.add_argument("--top", type=int, default=3); p.add_argument("--name")
    p.add_argument("--out")
    p = sub.add_parser("forge"); p.add_argument("recipe"); p.add_argument("--preview")
    p.add_argument("--replace", action="store_true")
    sub.add_parser("lib-list")
    p = sub.add_parser("lib-show"); p.add_argument("slug")
    p = sub.add_parser("forge-proof"); p.add_argument("slug"); p.add_argument("--crop", required=True)
    p.add_argument("--text", required=True); p.add_argument("--out", required=True)
    p = sub.add_parser("lib-sheet"); p.add_argument("--out", required=True); p.add_argument("--text")
    p = sub.add_parser("shot-specimen"); p.add_argument("dir")
    a = ap.parse_args(argv)

    if a.cmd == "doctor":
        bank = bk.load_bank()
        metrics = bk.load_metrics()
        cached = [e["id"] for e in bank["open"] if bk.roman_file(e["id"])]
        _emit({"python": sys.executable, "skill": str(bk.SKILL), "cache": str(bk.cache_dir()),
               "bank_open_families": len(bank["open"]), "measured": len(metrics), "cached_on_this_computer": len(cached),
               "commercial_reference_entries": len(bank.get("commercial", [])),
               "action": None if len(cached) >= len(metrics) and metrics else "run: tf.py bank-sync"})
    elif a.cmd == "bank-sync":
        rep = bk.sync(a.ids or None, force=a.force)
        try:   # store fallback metrics so kits can be built on computers without these system fonts
            from .kit import FALLBACK_PATHS
            import os
            fb = {}
            for name, paths in FALLBACK_PATHS.items():
                for pth in paths:
                    if os.path.exists(pth):
                        fb[name] = fm.measure(open(pth, "rb").read())
                        break
            if fb:
                (bk.SKILL / "assets" / "fallback-metrics.json").write_text(json.dumps(fb, indent=1), encoding="utf-8")
        except Exception as e:
            print("fallback metrics skipped:", e)
        print(json.dumps({"ok": len(rep["ok"]), "failed": rep["failed"]}, ensure_ascii=False, indent=2))
    elif a.cmd == "bank-list":
        metrics = bk.load_metrics()
        rows = []
        for e in bk.open_entries():
            if a.role and a.role not in e.get("roles", []):
                continue
            if a.cls and a.cls not in e.get("class", ""):
                continue
            rec = metrics.get(e["id"], {})
            m = bk.metrics_at(e["id"], 400, metrics) or {}
            rows.append({"id": e["id"], "family": e["family"], "class": e.get("class"), "roles": e.get("roles"),
                         "weights": rec.get("weights"), "variable": rec.get("variable"),
                         "contrast": m.get("contrast"), "width_ratio": m.get("width_ratio"),
                         "latin_x_to_hebrew": m.get("latin_x_to_hebrew"),
                         "nikud": rec.get("facts", {}).get("coverage", {}).get("nikud"),
                         "tabular": rec.get("facts", {}).get("tabular_numerals"), "voice": e.get("voice")})
        _emit(rows)
    elif a.cmd == "resolve":
        _emit([bk.resolve(n) for n in a.names])
    elif a.cmd == "inspect-pdf":
        from . import pdfspec
        spec = pdfspec.inspect(a.file, a.out, a.max_pages)
        _emit(spec, str(Path(a.out) / "type-spec.json"))
        print(json.dumps({"fonts": [(f["name"], f["resolve"]["status"]) for f in spec["fonts"]],
                          "styles": len(spec["styles"]), "page_notes": spec["page_notes"][:5]}, ensure_ascii=False))
    elif a.cmd == "render-pdf":
        from . import pdfspec
        print(pdfspec.render_page(a.file, a.page, a.out, a.dpi))
    elif a.cmd == "print-check":
        from . import pdfspec
        _emit(pdfspec.print_check(a.file))
    elif a.cmd == "crop":
        from PIL import Image
        x0, y0, x1, y1 = (int(float(v)) for v in a.box.split(","))
        Image.open(a.image).crop((x0, y0, x1, y1)).save(a.out)
        print(f"written: {a.out}")
    elif a.cmd == "inspect-font":
        data = fm.read_source(a.src)
        facts = fm.facts(fm.open_font(data))
        loc = {"wght": a.wght} if a.wght else None
        _emit({"facts": facts, "metrics": fm.measure(data, loc), "resolve": bk.resolve(facts.get("family") or "", facts)})
    elif a.cmd == "web-spec":
        from . import webspec
        _emit(webspec.build(a.probe, a.fetch_fonts), a.out)
    elif a.cmd == "probe-web":
        from . import webprobe, webspec
        res = webprobe.probe(a.url, a.out, a.mobile)
        spec_file = str(Path(a.out) / ("type-spec-mobile.json" if a.mobile else "type-spec.json"))
        spec = webspec.build(res["probe"], not a.no_fetch_fonts)
        _emit(spec, spec_file)
        print(json.dumps({**res, "families": [(f["family"], f["share_of_text"], f["resolve"]["status"])
                                               for f in spec["families"][:8]]}, ensure_ascii=False, indent=1))
    elif a.cmd == "match-spec":
        from . import imagecmp
        spec = json.loads(Path(a.spec).read_text(encoding="utf-8"))
        todo = [s for s in spec["styles"] if s.get("crop") and s.get("crop_text")]
        todo.sort(key=lambda s: -(s.get("share_of_text", 0) + (0.3 if s.get("role_guess") in ("display", "heading") else 0)))
        seen, summary = set(), []
        for s in todo:
            sig = (s.get("font") or s.get("family_rendered_guess"), str(s.get("weight")), s.get("role_guess"))
            if sig in seen or len(seen) >= a.max:
                continue
            seen.add(sig)
            try:
                r = imagecmp.match_crop(s["crop"], s["crop_text"], None, a.top)
                s["match"] = {"confidence": r["confidence"], "candidates": r["candidates"],
                              **({"crop_warning": r["crop_warning"]} if r.get("crop_warning") else {})}
                summary.append({"style": sig[0], "declared_weight": s.get("weight"), "role": s.get("role_guess"),
                                "size": s.get("size_px") or s.get("size_pt"), "text": s["crop_text"][:40],
                                "confidence": r["confidence"],
                                **({"crop_warning": r["crop_warning"]} if r.get("crop_warning") else {}),
                                "top": [(k["id"], k.get("weight"), k.get("score")) for k in r["candidates"][:3]]})
            except Exception as e:
                s["match"] = {"error": str(e)[:160]}
                summary.append({"style": sig[0], "error": str(e)[:160]})
        Path(a.spec).write_text(json.dumps(spec, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        _emit(summary)
    elif a.cmd == "match-crop":
        from . import imagecmp
        _emit(imagecmp.match_crop(a.image, a.text, a.ids, a.top), a.out)
    elif a.cmd == "match-font":
        _emit(match_font(a.src, a.top))
    elif a.cmd == "build-kit":
        from . import kit
        res = kit.build(a.kit, a.out)
        print(json.dumps({k: res[k] for k in ("kit", "families", "warnings", "web_bytes_total")}, ensure_ascii=False, indent=2))
    elif a.cmd == "forge-fit":
        from . import forge
        res = forge.fit(a.image, a.text, a.bases, a.top, a.name)
        if a.out and res["results"]:
            Path(a.out).parent.mkdir(parents=True, exist_ok=True)
            Path(a.out).write_text(json.dumps(res["results"][0]["recipe"], ensure_ascii=False, indent=2), encoding="utf-8")
            res["recipe_written"] = a.out
        _emit(res)
    elif a.cmd == "forge":
        from . import forge
        _emit(forge.forge(a.recipe, a.preview, a.replace))
    elif a.cmd == "lib-list":
        from . import forge
        _emit(forge.lib_list())
    elif a.cmd == "lib-show":
        from . import forge
        _emit(forge.lib_card(a.slug))
    elif a.cmd == "forge-proof":
        from . import forge
        _emit(forge.proof_image(a.slug, a.crop, a.text, a.out))
    elif a.cmd == "lib-sheet":
        from . import forge
        print(forge.lib_sheet(a.out, a.text))
    elif a.cmd == "selftest":
        from . import selftest
        res = selftest.run()
        _emit(res)
        if not res["ok"]:
            raise SystemExit(1)
    elif a.cmd == "shot-specimen":
        from . import webprobe
        print("\n".join(webprobe.shots(a.dir)))
    elif a.cmd == "check-kit":
        from . import kit
        res = kit.check(a.dir)
        _emit(res)
        if not res["ok"]:
            raise SystemExit(1)
