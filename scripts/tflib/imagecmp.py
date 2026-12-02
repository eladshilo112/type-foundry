"""Render-and-compare: the honest way to identify a font from pixels.

Given a crop of real text and the text itself, each candidate font is rendered with the same
text and compared on three scale-free signals: ink weight, set width and letter shape.
For variable fonts the weight axis (and the width axis, when the family has one) is solved so
the candidate matches the crop."""
from __future__ import annotations

import io

import numpy as np
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont

from . import bank as bk
from . import fontmetrics as fm

REF_H = 160  # working height in px
AXIS_NAMES = {"wght": ("weight",), "wdth": ("width",)}


def _trim(a: np.ndarray) -> np.ndarray:
    ys, xs = np.where(a)
    return a[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def _otsu(g: np.ndarray) -> float:
    hist = np.bincount(g.ravel(), minlength=256).astype(float)
    total = g.size
    sum_all = float(np.dot(np.arange(256), hist))
    wb = sb = 0.0
    best, thr = -1.0, 127
    for t in range(256):
        wb += hist[t]
        if wb == 0 or wb == total:
            continue
        sb += t * hist[t]
        mb, mf = sb / wb, (sum_all - sb) / (total - wb)
        var = wb * (total - wb) * (mb - mf) ** 2
        if var > best:
            best, thr = var, t
    return thr


def _main_band(ink: np.ndarray) -> np.ndarray:
    """Keep the one line of text: drop slivers of neighbouring lines that touch the top or bottom
    edge (tight line-heights make them bleed into a crop)."""
    rows = ink.any(axis=1)
    h = len(rows)
    gap = max(2, int(h * 0.03))
    segs, start, last = [], None, None
    for y in range(h):
        if rows[y]:
            if start is None:
                start = y
            elif y - last > gap:
                segs.append((start, last))
                start = y
            last = y
    if start is not None:
        segs.append((start, last))
    if len(segs) <= 1:
        return ink
    tallest = max(segs, key=lambda s: s[1] - s[0])
    keep = [s for s in segs if s == tallest or not (s[0] <= 1 or s[1] >= h - 2)]
    out = np.zeros_like(ink)
    for a, b in keep:
        out[a:b + 1] = ink[a:b + 1]
    return out


def load_ink(path: str) -> np.ndarray:
    """Binary ink mask of a one-line text crop on any background colour, at the working height."""
    img = Image.open(path).convert("RGB")
    if img.height < 60:                                   # small crops: upscale before thresholding
        k = int(np.ceil(120 / img.height))
        img = img.resize((img.width * k, img.height * k), Image.LANCZOS)
    a = np.asarray(img).astype(np.int32)
    border = np.concatenate([a[0], a[-1], a[:, 0], a[:, -1]])
    bg = np.median(border, axis=0)
    dist = np.sqrt(((a - bg) ** 2).sum(axis=2))
    g = np.clip(dist / max(dist.max(), 1) * 255, 0, 255).astype(np.uint8)
    ink = g > _otsu(g)
    if ink.mean() > 0.5:
        ink = ~ink
    if not ink.any():
        raise ValueError("no ink found in crop")
    ink = _main_band(ink)
    return _scale_h(_trim(ink), REF_H)


def _scale_h(a: np.ndarray, h: int) -> np.ndarray:
    w = max(1, round(a.shape[1] * h / a.shape[0]))
    im = Image.fromarray((a * 255).astype(np.uint8)).resize((w, h), Image.LANCZOS)
    return np.asarray(im) > 127


def _resize(a: np.ndarray, w: int, h: int) -> np.ndarray:
    im = Image.fromarray((a * 255).astype(np.uint8)).resize((w, h), Image.LANCZOS)
    return np.asarray(im) > 127


def render(font: ImageFont.FreeTypeFont, visual_text: str) -> np.ndarray | None:
    px = font.size
    w = int(px * (len(visual_text) + 4) * 1.2)
    img = Image.new("L", (w, px * 3), 0)
    ImageDraw.Draw(img).text((px, px), visual_text, fill=255, font=font)
    a = np.asarray(img) > 127
    if not a.any():
        return None
    return _scale_h(_trim(a), REF_H)


def stroke(a: np.ndarray) -> float:
    """Median horizontal ink run / height."""
    runs = []
    for row in a[::2]:
        if not row.any():
            continue
        d = np.diff(np.concatenate(([0], row.astype(np.int8), [0])))
        runs.extend(np.where(d == -1)[0] - np.where(d == 1)[0])
    return float(np.median(runs)) / a.shape[0] if runs else 0.0


def density(a: np.ndarray) -> float:
    """Share of the text box covered by ink: scale free and continuous, so it resolves weight
    better than run lengths (which quantise at a few pixels, badly so for high-contrast serifs)."""
    return float(a.mean())


def _iou(a: np.ndarray, b: np.ndarray) -> float:
    u = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum()) / u if u else 0.0


def compare(ref: np.ndarray, cand: np.ndarray) -> dict:
    h, w = ref.shape
    shape = _iou(ref, _resize(cand, w, h))          # letterforms with width normalised
    width_ratio = cand.shape[1] / w                   # >1: candidate sets wider than the reference
    sr, sc = density(ref), density(cand)
    stroke_ratio = sc / sr if sr else 1.0             # ink density ratio: continuous weight signal
    pen_w = min(1.0, abs(np.log(width_ratio)) * 3.0)
    pen_s = min(1.0, abs(np.log(stroke_ratio)) * 2.5)
    score = 0.55 * shape + 0.2 * (1 - pen_w) + 0.25 * (1 - pen_s)
    return {"score": round(score, 4), "shape": round(shape, 4),
            "width_ratio": round(width_ratio, 3), "stroke_ratio": round(stroke_ratio, 3)}


def _orders(text: str) -> list[str]:
    """Visual-order candidates: logical text through bidi, and text that is already visual (PDFs)."""
    out = []
    for t in (get_display(text), text):
        if t not in out:
            out.append(t)
    return out


def _font_at(data: bytes, loc: dict | None, px: int = 220) -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(io.BytesIO(data), px)
    if loc:
        try:
            vals = []
            for a in f.get_variation_axes():
                name = a.get("name")
                name = (name.decode() if isinstance(name, bytes) else str(name)).lower()
                v = a["default"]
                for tag, names in AXIS_NAMES.items():
                    if tag in loc and name in names:
                        v = loc[tag]
                vals.append(v)
            f.set_variation_by_axes(vals)
        except Exception:
            f = ImageFont.truetype(io.BytesIO(fm.instance_bytes(data, loc)), px)
    return f


def best_for_family(ref: np.ndarray, text: str, fid: str, metrics: dict) -> dict | None:
    rec = metrics.get(fid)
    if not rec:
        return None
    target = density(ref)
    results = []
    if rec.get("variable"):
        path = bk.roman_file(fid)
        if not path:
            return None
        data = path.read_bytes()
        axes = rec["facts"].get("axes", {})
        order = None

        def run(loc):
            nonlocal order
            f = _font_at(data, loc)
            cands = [(render(f, t), t) for t in (_orders(text) if order is None else [order])]
            scored = [(compare(ref, c), c, t) for c, t in cands if c is not None]
            if not scored:
                return None, None
            cmp_, c, order = max(scored, key=lambda s: s[0]["shape"])
            return cmp_, c

        def solve_weight(extra):
            lo, hi = rec["weights"]
            for _ in range(7):                  # bisection on the weight axis until the ink matches
                mid = (lo + hi) / 2
                cmp_, c = run({**extra, "wght": mid})
                if cmp_ is None:
                    return
                results.append(({**extra, "wght": mid}, cmp_))
                if density(c) < target:
                    lo = mid
                else:
                    hi = mid
            for w in rec["weights"]:            # the axis ends, in case the crop is beyond the range
                cmp_, _ = run({**extra, "wght": w})
                if cmp_:
                    results.append(({**extra, "wght": w}, cmp_))

        solve_weight({})
        if "wdth" in axes and results:
            best_loc, best_cmp = max(results, key=lambda r: r[1]["score"])
            if abs(best_cmp["width_ratio"] - 1) > 0.03:
                lo, _, hi = axes["wdth"]
                for _ in range(6):              # then the width axis until the set width matches
                    mid = (lo + hi) / 2
                    cmp_, _c = run({"wght": best_loc["wght"], "wdth": mid})
                    if cmp_ is None:
                        break
                    results.append(({"wght": best_loc["wght"], "wdth": mid}, cmp_))
                    if cmp_["width_ratio"] < 1:
                        lo = mid
                    else:
                        hi = mid
                wd = max(results, key=lambda r: r[1]["score"])[0].get("wdth")
                if wd:
                    solve_weight({"wdth": wd})  # weight again at the solved width
    else:
        for w in rec["weights"]:
            path = bk.static_file(fid, w)
            if not path:
                continue
            f = ImageFont.truetype(io.BytesIO(path.read_bytes()), 220)
            scored = [compare(ref, c) for c in (render(f, t) for t in _orders(text)) if c is not None]
            if scored:
                results.append(({"wght": w}, max(scored, key=lambda s: s["shape"])))
    if not results:
        return None
    loc, cmp_ = max(results, key=lambda r: r[1]["score"])
    out = {"id": fid, "weight": int(round(loc["wght"] / 10.0) * 10) if rec.get("variable") else int(loc["wght"]),
           "variable": bool(rec.get("variable")), **cmp_}
    if loc.get("wdth"):
        out["wdth"] = round(loc["wdth"], 1)
    return out


def score_font_bytes(ref: np.ndarray, text: str, data: bytes, px: int = 220) -> dict | None:
    """Compare any font file (bytes) with a reference ink mask, using the crop's own words."""
    f = ImageFont.truetype(io.BytesIO(data), px)
    scored = [compare(ref, c) for c in (render(f, t) for t in _orders(text)) if c is not None]
    return max(scored, key=lambda s: s["shape"]) if scored else None


def match_crop(crop: str, text: str, ids: list[str] | None = None, top: int = 6) -> dict:
    ref = load_ink(crop)
    metrics = bk.load_metrics()
    out = []
    for e in bk.open_entries():
        if ids and e["id"] not in ids:
            continue
        try:
            r = best_for_family(ref, text, e["id"], metrics)
        except Exception as ex:
            r = None
            out.append({"id": e["id"], "score": 0, "error": str(ex)[:100]})
        if r:
            r["family"] = e["family"]
            r["class"] = e.get("class")
            # tracking that makes the candidate set as wide as the reference, in em of the font size
            m = bk.metrics_at(e["id"], r["weight"], metrics) or {}
            adv = fm.text_avg_advance(m)
            if adv and not r.get("wdth"):
                r["tracking_em_to_match"] = round(adv * (1 / r["width_ratio"] - 1), 4)
            out.append(r)
    out.sort(key=lambda r: -r.get("score", 0))
    conf = "high" if out and out[0]["score"] >= 0.85 and out[0]["shape"] >= 0.8 else \
           "medium" if out and out[0]["score"] >= 0.68 and out[0]["shape"] >= 0.5 else "low"
    res_warn = None
    wr = sorted(r["width_ratio"] for r in out if r.get("width_ratio") and not r.get("wdth"))
    if wr:
        med = wr[len(wr) // 2]
        if med > 1.45 or med < 0.68:
            conf = "low"
            res_warn = (f"every font sets this text about {med:.2f}x the width of the crop: the crop probably does "
                        "not contain exactly this text (carousel slide changed, two lines, or cut off). Re-crop.")
    return {"crop": crop, "text": text, "reference_density": round(density(ref), 4),
            "confidence": conf, **({"crop_warning": res_warn} if res_warn else {}), "candidates": out[:top],
            "how_to_read": "shape = letterform overlap (1 is identical); width_ratio >1 means the candidate sets "
                           "wider than the reference; stroke_ratio >1 means heavier (ink density). high = almost "
                           "certainly this very font (the reference uses an open font). medium = a usable "
                           "substitute of the same genre; compare the top three on a specimen. low = the bank has "
                           "nothing close (script or display face, or a bad crop): look at the crop before "
                           "trusting anything. Weight is good to about +-30 units."}
