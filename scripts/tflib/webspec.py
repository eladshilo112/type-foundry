"""Normalise the output of assets/web_probe.js into the shared type spec."""
from __future__ import annotations

import json
import re

from . import bank as bk
from . import fontmetrics as fm

GENERIC = {"serif", "sans-serif", "monospace", "system-ui", "ui-sans-serif", "ui-serif", "cursive", "fantasy",
           "-apple-system", "blinkmacsystemfont", "inherit", "initial", "emoji", "math"}


def stack(s: str) -> list[str]:
    return [p.strip().strip("\"'") for p in (s or "").split(",") if p.strip()]


def _first_real(stk: list[str]) -> str | None:
    for f in stk:
        if f.lower() not in GENERIC:
            return f
    return None


def _urls(src: str) -> list[str]:
    return re.findall(r'url\(["\']?([^"\')]+)', src or "")


def build(probe_path: str, fetch_fonts: bool = False) -> dict:
    from pathlib import Path
    sample_file = Path(probe_path).with_name(Path(probe_path).name.replace("probe-", "samples-"))
    crops = {}
    if sample_file.exists() and sample_file.name != Path(probe_path).name:
        crops = {c["key"]: c for c in json.loads(sample_file.read_text(encoding="utf-8")) if c.get("crop")}
    raw = open(probe_path, encoding="utf-8").read().strip()
    data = json.loads(raw)
    if isinstance(data, str):           # tools often return the JSON string quoted once more
        data = json.loads(data)
    loaded = {(f["family"].lower()) for f in data.get("faces_loaded", []) if f.get("status") == "loaded"}
    declared = {r["family"].lower() for r in data.get("font_face_rules", [])}
    total = sum(s["chars"] for s in data.get("styles", [])) or 1
    body_size = (data.get("body") or {}).get("size_px") or 16
    main = max(data.get("styles", []), key=lambda s: s["chars"], default=None)
    if main and main.get("size_px"):
        body_size = main["size_px"]
    styles, families = [], {}
    for s in data.get("styles", []):
        stk = stack(s["family_stack"])
        first = _first_real(stk)
        # which family in the stack is a web font that actually loaded
        rendered = next((f for f in stk if f.lower() in loaded), None)
        tags = s.get("tags", {})
        top_tag = max(tags, key=tags.get) if tags else "?"
        size = s.get("size_px") or 0
        role = ("display" if size >= body_size * 2.2 else "heading" if size >= body_size * 1.25 or top_tag in
                ("h1", "h2", "h3") else "small/legal" if size <= body_size * 0.82 else
                "ui" if top_tag in ("a", "button", "label", "input") else "body")
        chars_per_line = round(s["max_width_px"] / (size * 0.5)) if size and s.get("max_width_px") else None
        st = {
            "role_guess": role, "family_first": first, "family_rendered_guess": rendered or first,
            "stack": stk, "weight": s.get("weight"), "size_px": size,
            "size_vs_body": round(size / body_size, 3) if body_size else None,
            "line_height_ratio": s.get("line_height_ratio"), "letter_spacing_em": s.get("letter_spacing_em"),
            "color": s.get("color"), "text_transform": s.get("text_transform"),
            "share_of_text": round(s["chars"] / total, 3), "tags": tags, "selector": s.get("selector"),
            "max_width_px": s.get("max_width_px"), "approx_max_chars_per_line": chars_per_line,
            "samples": s.get("samples", []),
        }
        if s.get("variation_settings") and s["variation_settings"] != "normal":
            st["variation_settings"] = s["variation_settings"]
        if s.get("feature_settings") and s["feature_settings"] != "normal":
            st["feature_settings"] = s["feature_settings"]
        if s.get("key") in crops:
            st["crop"], st["crop_text"] = crops[s["key"]]["crop"], crops[s["key"]]["crop_text"]
        styles.append(st)
        fam = st["family_rendered_guess"]
        if fam:
            f = families.setdefault(fam, {"family": fam, "weights_used": set(), "share_of_text": 0.0,
                                          "web_font_loaded": fam.lower() in loaded,
                                          "declared_in_css": fam.lower() in declared})
            f["weights_used"].add(str(s.get("weight")))
            f["share_of_text"] += s["chars"] / total
    fams = []
    for f in families.values():
        f["weights_used"] = sorted(f["weights_used"])
        f["share_of_text"] = round(f["share_of_text"], 3)
        f["resolve"] = bk.resolve(f["family"])
        srcs = []
        for r in data.get("font_face_rules", []):
            if r["family"].lower() == f["family"].lower():
                srcs += _urls(r.get("src"))
        f["files"] = sorted(set(srcs))[:8]
        if not f["web_font_loaded"] and not f["declared_in_css"]:
            f["warning"] = ("no web font with this name loaded: the browser used a system font or a later item "
                            "in the stack. Confirm with a screenshot crop and match-crop.")
        fams.append(f)
    fams.sort(key=lambda f: -f["share_of_text"])
    out = {
        "source": {"type": "web", "url": data.get("url"), "title": data.get("title"), "lang": data.get("lang"),
                   "dir": data.get("dir"), "viewport": data.get("viewport")},
        "providers": data.get("providers", []),
        "families": fams, "styles": styles,
        "font_files": data.get("font_files", []),
        "blocked_sheets": data.get("blocked_sheets", []),
        "notes": [
            "family_rendered_guess = first family in the stack that is a loaded web font; confirm visually.",
            "Cross-origin stylesheets (blocked_sheets) hide their @font-face rules; font_files still lists what loaded.",
            "Measure desktop and mobile viewports separately: sizes and line lengths differ.",
        ],
    }
    if fetch_fonts:
        seen = []
        for ff in data.get("font_files", [])[:12]:
            url = ff["url"]
            if not url.lower().startswith("http"):
                continue
            try:
                blob = fm.read_source(url)           # in memory only
                ft = fm.facts(fm.open_font(blob))
                seen.append({"url": url, **{k: ft.get(k) for k in (
                    "family", "style", "manufacturer", "designer", "vendor_id", "licence_url", "licence_text",
                    "embedding", "weight_class", "axes", "coverage")},
                             "resolve": bk.resolve(ft.get("family") or "", ft)})
            except Exception as e:
                seen.append({"url": url, "error": str(e)[:120]})
        out["font_file_facts"] = seen
        # a family the bank does not know gets its status from the file that was actually loaded
        for f in fams:
            if f["resolve"]["status"] != "unknown":
                continue
            key = bk.norm(f["family"])
            for ff in seen:
                k2 = bk.norm(ff.get("family") or "")
                if k2 and (k2 in key or key in k2) and ff.get("resolve", {}).get("status") != "unknown":
                    f["resolve"] = {**ff["resolve"], "query": f["family"], "evidence_file": ff["url"]}
                    break
    return out
