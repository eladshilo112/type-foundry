"""Known-answer test: set text in bank fonts at known weights, then check that the pipeline
(PDF inspection -> crops -> render-and-compare -> kit build -> kit check) recovers them.
Run on every computer after install and after any change to the scripts."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

import fitz

from . import bank as bk
from . import fontmetrics as fm
from . import imagecmp, kit, pdfspec

CASES = [("frank-ruhl-libre", 700, "לגור מול הפארק דקה מהעיר", 34),
         ("heebo", 500, "הפרויקט ממוקם בלב השכונה החדשה במרחק הליכה", 12),
         ("assistant", 300, "ההדמיות להמחשה בלבד המחירים צמודים למדד", 9)]


def run() -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="tf_selftest_"))
    results, ok = [], True
    try:
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        y = 110
        for fid, w, text, size in CASES:
            src = bk.roman_file(fid)
            if src is None:
                return {"ok": False, "error": f"{fid} is not cached; run tf.py bank-sync"}
            fp = tmp / f"{fid}-{w}.ttf"
            fp.write_bytes(fm.instance_bytes(src.read_bytes(), {"wght": w}))
            name = f"{fid}{w}".replace("-", "")
            page.insert_font(fontname=name, fontfile=str(fp))
            # PyMuPDF does no bidi: write the visual (reversed) order, as many real PDFs store Hebrew
            page.insert_text((60, y), text[::-1], fontname=name, fontsize=size)
            y += size * 2.4
        pdf = tmp / "known.pdf"
        doc.save(str(pdf))
        spec = pdfspec.inspect(str(pdf), str(tmp / "spec"))
        for fid, w, _text, size in CASES:
            st = next((s for s in spec["styles"] if abs(s["size_pt"] - size) < 0.2), None)
            if not st or not st.get("crop"):
                results.append({"case": fid, "pass": False, "why": "style or crop not found"})
                ok = False
                continue
            m = imagecmp.match_crop(st["crop"], st["crop_text"], None, 2)
            top = m["candidates"][0]
            good = top["id"] == fid and abs(top["weight"] - w) <= 40 and m["confidence"] == "high"
            ok &= good
            results.append({"case": f"{fid} {w}", "pass": good, "got": f"{top['id']} {top['weight']}",
                            "score": top["score"], "confidence": m["confidence"],
                            "runner_up": f"{m['candidates'][1]['id']} {m['candidates'][1]['score']}"})
        kj = tmp / "kit.json"
        kj.write_text(json.dumps({"name": "Selftest", "roles": {
            "display": {"family": "frank-ruhl-libre", "weights": [400, 700]},
            "body": {"family": "heebo", "weights": [400, 600]}}}), encoding="utf-8")
        kit.build(str(kj), str(tmp / "kit"))
        chk = kit.check(str(tmp / "kit"))
        ok &= chk["ok"]
        results.append({"case": "build-kit + check-kit", "pass": chk["ok"], "problems": chk["problems"],
                        "web_kb": chk["web_kb"]})
        pc = pdfspec.print_check(str(pdf))
        ok &= pc["ok"]
        results.append({"case": "print-check", "pass": pc["ok"]})
        # ---- forge: a known recipe must give the predicted width, keep the text colour, pass through a kit,
        # and the legal guards must refuse what they are there to refuse
        from . import forge
        prev_lib = os.environ.get("TYPE_FOUNDRY_LIBRARY")
        os.environ["TYPE_FOUNDRY_LIBRARY"] = str(tmp / "lib")
        try:
            rj = tmp / "recipe.json"
            rj.write_text(json.dumps({"name": "Selftest Narrow", "base": "heebo", "weights": [400, 800],
                                      "xscale": 0.85, "tabular_digits": True}), encoding="utf-8")
            forge.forge(str(rj))
            card = forge.lib_card("selftest-narrow")
            base = bk.metrics_at("heebo", 400)
            got = card["metrics"]["400"]
            w_ok = abs(got["width_ratio"] / (base["width_ratio"] * 0.85) - 1) < 0.03
            ink0 = base["v_stem"] + base.get("h_bar", base["v_stem"])
            ink1 = got["v_stem"] + got.get("h_bar", got["v_stem"])
            c_ok = abs(ink1 / ink0 - 1) < 0.08
            t_ok = bool(card["facts"]["digits_tabular_by_default"]) and card["licence_file"].startswith("LICENCE-")
            good = w_ok and c_ok and t_ok
            ok &= good
            results.append({"case": "forge heebo x0.85", "pass": good, "width_vs_predicted":
                            round(got["width_ratio"] / (base["width_ratio"] * 0.85), 3),
                            "ink_vs_base": round(ink1 / ink0, 3), "tabular_and_licence": t_ok})
            kj2 = tmp / "kit2.json"
            kj2.write_text(json.dumps({"name": "Selftest Lib", "roles": {
                "display": {"family": "lib:selftest-narrow", "weights": [800]},
                "body": {"family": "heebo", "weights": [400]}}}), encoding="utf-8")
            kit.build(str(kj2), str(tmp / "kit2"))
            chk2 = kit.check(str(tmp / "kit2"))
            ok &= chk2["ok"]
            results.append({"case": "kit with a library family", "pass": chk2["ok"], "problems": chk2["problems"]})
            refused = []
            for bad in ({"name": "Heebo Narrow", "base": "heebo", "weights": [400]},
                        {"name": "Shlager Sans", "base": "heebo", "weights": [400],
                         "inspired_by": {"name": "Fb Shlager", "foundry": "FontBit"}},
                        {"name": "Quiet Harbor", "base": "fb-shlager", "weights": [400]},
                        {"name": "Quiet Harbor", "base": "heebo", "weights": [400], "xscale": 0.4}):
                try:
                    forge.validate(bad)
                    refused.append(False)
                except SystemExit:
                    refused.append(True)
            ok &= all(refused)
            results.append({"case": "forge guards (stock name, reference name, non-bank base, out of range)",
                            "pass": all(refused), "refused": refused})
        finally:
            if prev_lib is None:
                os.environ.pop("TYPE_FOUNDRY_LIBRARY", None)
            else:
                os.environ["TYPE_FOUNDRY_LIBRARY"] = prev_lib
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"ok": bool(ok), "results": results}
