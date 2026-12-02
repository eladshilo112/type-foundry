"""Measured type spec from a PDF: which fonts are embedded, how each text style is set, and
crops of real lines for render-and-compare. Embedded font programs are read in memory only."""
from __future__ import annotations

import re
import statistics
from collections import defaultdict
from pathlib import Path

import fitz  # PyMuPDF

from . import bank as bk
from . import fontmetrics as fm

HEB = re.compile(r"[֐-׿]")


def _clean(name: str) -> str:
    return re.sub(r"^[A-Z]{6}\+", "", name or "")


def _embedded_fonts(doc, pages) -> list[dict]:
    seen, out = set(), []
    for pno in pages:
        for f in doc.get_page_fonts(pno, full=False):
            xref, ext, ftype, basefont = f[0], f[1], f[2], f[3]
            if xref in seen:
                continue
            seen.add(xref)
            rec = {"name": _clean(basefont), "pdf_name": basefont, "type": ftype, "embedded": ext not in ("n/a", ""),
                   "subset": bool(re.match(r"^[A-Z]{6}\+", basefont or "")), "first_page": pno + 1}
            if ftype == "Type3":
                rec["warning"] = "Type 3 font: glyphs are drawings; printers reject these, and names are unreliable"
            if rec["embedded"] and ext in ("ttf", "otf", "cff", "pfa", "pfb"):
                try:
                    data = doc.extract_font(xref)[3]
                    if ext in ("ttf", "otf") and data:
                        ft = fm.facts(fm.open_font(data))
                        rec["tables"] = {k: ft.get(k) for k in ("family", "manufacturer", "vendor_id", "licence_url",
                                                                 "embedding", "weight_class", "copyright") if ft.get(k)}
                except Exception as e:
                    rec["tables_error"] = str(e)[:100]
            rec["resolve"] = bk.resolve(rec["name"])
            out.append(rec)
    return out


def inspect(path: str, out_dir: str | None = None, max_pages: int = 12, crops: int = 8) -> dict:
    doc = fitz.open(path)
    n = doc.page_count
    pages = list(range(min(n, max_pages)))
    out = Path(out_dir) if out_dir else None
    if out:
        (out / "crops").mkdir(parents=True, exist_ok=True)
    groups: dict = defaultdict(lambda: {"chars": 0, "hebrew_chars": 0, "lines": [], "leading": [], "pages": set()})
    page_notes = []
    total_chars = 0
    for pno in pages:
        page = doc[pno]
        d = page.get_text("dict")
        text_chars = 0
        last_y: dict = {}
        for b in d.get("blocks", []):
            if b.get("type") != 0:
                continue
            for ln in b.get("lines", []):
                spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
                if not spans:
                    continue
                main = max(spans, key=lambda s: len(s["text"]))
                key = (_clean(main["font"]), round(main["size"], 1), "#%06x" % main.get("color", 0))
                text = "".join(s["text"] for s in spans).strip()
                g = groups[key]
                g["chars"] += len(text)
                g["hebrew_chars"] += len(HEB.findall(text))
                g["pages"].add(pno + 1)
                g["flags"] = main.get("flags", 0)
                horizontal = abs(ln.get("dir", (1, 0))[1]) < 0.01
                if horizontal:
                    g["lines"].append({"page": pno, "bbox": ln["bbox"], "text": text})
                    y = main["origin"][1]
                    if key in last_y and 0.6 * main["size"] < y - last_y[key] < main["size"] * 3:
                        g["leading"].append((y - last_y[key]) / main["size"])
                    last_y[key] = y
                text_chars += len(text)
        total_chars += text_chars
        if text_chars == 0:
            kind = "image-only" if page.get_images() and not page.get_drawings() else \
                   "outlined-or-vector" if page.get_drawings() else "empty"
            page_notes.append({"page": pno + 1, "note": f"no live text ({kind}): use render-pdf + crop + match-crop"})

    styles = []
    for (font, size, color), g in groups.items():
        lead = round(statistics.median(g["leading"]), 3) if len(g["leading"]) >= 2 else None
        widths = [(l["bbox"][2] - l["bbox"][0]) for l in g["lines"]]
        long_lines = [l for l in g["lines"] if len(l["text"]) >= 25]
        cpl = round(statistics.median(len(l["text"]) for l in long_lines)) if len(long_lines) >= 3 else None
        styles.append({
            "font": font, "size_pt": size, "color": color,
            "share_of_text": round(g["chars"] / total_chars, 3) if total_chars else 0,
            "chars": g["chars"], "hebrew_share": round(g["hebrew_chars"] / g["chars"], 2) if g["chars"] else 0,
            "line_height_ratio": lead, "chars_per_line": cpl,
            "max_line_width_pt": round(max(widths), 1) if widths else None,
            "pages": sorted(g["pages"])[:10],
            "sample": max(g["lines"], key=lambda l: len(l["text"]))["text"][:90] if g["lines"] else None,
            "_lines": g["lines"],
        })
    styles.sort(key=lambda s: -s["size_pt"])

    # role guess: body = most text; display = largest style with real words; small = below body
    body = max(styles, key=lambda s: s["chars"]) if styles else None
    for s in styles:
        if s is body:
            s["role_guess"] = "body"
        elif body and s["size_pt"] >= body["size_pt"] * 1.9:
            s["role_guess"] = "display"
        elif body and s["size_pt"] >= body["size_pt"] * 1.15:
            s["role_guess"] = "heading"
        elif body and s["size_pt"] <= body["size_pt"] * 0.85:
            s["role_guess"] = "small/legal"
        else:
            s["role_guess"] = "body-variant"
    if body:
        for s in styles:
            s["size_vs_body"] = round(s["size_pt"] / body["size_pt"], 3)

    # crops: the most informative line of the most important styles
    if out:
        ranked = sorted(styles, key=lambda s: -(s["chars"] * (1 + s["size_pt"] / 20)))[:crops]
        for i, s in enumerate(ranked):
            cands = [l for l in s["_lines"] if 6 <= len(l["text"]) <= 40 and len(HEB.findall(l["text"])) >= 4]
            cands = cands or [l for l in s["_lines"] if 4 <= len(l["text"]) <= 60]
            if not cands:
                continue
            ln = max(cands, key=lambda l: len(HEB.findall(l["text"])) * 2 + len(l["text"]))
            r = fitz.Rect(ln["bbox"])
            r = fitz.Rect(r.x0 - 2, r.y0 - 1, r.x1 + 2, r.y1 + 1)
            zoom = min(24.0, max(2.0, 150.0 / max(s["size_pt"], 1)))
            pix = doc[ln["page"]].get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=r, alpha=False)
            fn = out / "crops" / f"style{i + 1}_{int(s['size_pt'])}pt.png"
            pix.save(str(fn))
            s["crop"] = str(fn)
            s["crop_text"] = ln["text"]
    for s in styles:
        s.pop("_lines", None)

    return {
        "source": {"type": "pdf", "path": str(path), "pages": n, "pages_read": len(pages),
                   "producer": doc.metadata.get("producer"), "creator": doc.metadata.get("creator")},
        "fonts": _embedded_fonts(doc, pages),
        "styles": styles,
        "page_notes": page_notes,
        "notes": [
            "size_pt is the size on the PDF page; a brochure exported at another scale keeps the ratios, not the points.",
            "PDF bold/italic flags are unreliable; judge weight with match-crop on the crop of each style.",
            "Letter-spacing is not stored per style in a PDF: read it from match-crop's width_ratio.",
        ],
    }


def render_page(path: str, page: int, out: str, dpi: int = 200) -> str:
    doc = fitz.open(path)
    pix = doc[page - 1].get_pixmap(dpi=dpi, alpha=False)
    pix.save(out)
    return f"{out} ({pix.width}x{pix.height}px at {dpi}dpi)"


def print_check(path: str) -> dict:
    """Preflight of a finished PDF: every font embedded, no Type 3, list of families."""
    doc = fitz.open(path)
    fonts = _embedded_fonts(doc, range(doc.page_count))
    problems = [f"{f['name']}: not embedded" for f in fonts if not f["embedded"]]
    problems += [f"{f['name']}: Type 3" for f in fonts if f["type"] == "Type3"]
    return {"path": path, "pages": doc.page_count, "families": sorted({f["name"] for f in fonts}),
            "all_embedded": not any(not f["embedded"] for f in fonts), "problems": problems,
            "ok": not problems}
