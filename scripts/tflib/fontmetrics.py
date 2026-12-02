"""Facts and measurements read from a font file. Everything here is measured, not remembered."""
from __future__ import annotations

import io
import urllib.request

import numpy as np
from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

HEB_LETTERS = "אבגדהוזחטיכךלמםנןסעפףצץקרשת"
# Approximate relative letter frequencies in modern Hebrew prose. Used only to weight
# average advance width for fallback matching, so small errors do not matter.
HEB_FREQ = {
    "י": 11.1, "ה": 10.9, "ו": 10.4, "ל": 7.4, "א": 6.3, "ר": 5.6, "ת": 5.0, "ב": 4.7,
    "מ": 3.6, "ם": 2.4, "ש": 4.4, "נ": 2.2, "ן": 1.2, "כ": 2.2, "ך": 0.5, "ד": 2.6,
    "ח": 2.5, "ע": 2.3, "ק": 2.1, "פ": 1.6, "ף": 0.2, "ס": 1.5, "ז": 0.9, "ג": 1.3,
    "צ": 1.0, "ץ": 0.2, "ט": 1.2,
}
SPACE_SHARE = 0.17
UA = {"User-Agent": "type-foundry/1.0 (font inspection)"}


def fetch(url: str, timeout: int = 40) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def read_source(src: str) -> bytes:
    """Path or http(s) URL -> bytes. URLs are held in memory only (never written to disk)."""
    if src.lower().startswith(("http://", "https://")):
        return fetch(src)
    with open(src, "rb") as f:
        return f.read()


def open_font(data: bytes) -> TTFont:
    return TTFont(io.BytesIO(data), fontNumber=0)


def to_ttf_bytes(tt: TTFont) -> bytes:
    """Plain sfnt bytes (woff/woff2 unpacked) so FreeType/Pillow can rasterise."""
    flavor = tt.flavor
    tt.flavor = None
    buf = io.BytesIO()
    tt.save(buf)
    tt.flavor = flavor
    return buf.getvalue()


def instance_bytes(data: bytes, location: dict | None) -> bytes:
    """Static TTF bytes of a (possibly variable) font at an axis location."""
    tt = open_font(data)
    if "fvar" in tt and location:
        from fontTools.varLib import instancer
        axes = {a.axisTag: (a.minValue, a.maxValue) for a in tt["fvar"].axes}
        loc = {k: min(max(v, axes[k][0]), axes[k][1]) for k, v in location.items() if k in axes}
        tt = instancer.instantiateVariableFont(tt, loc, inplace=False)
    return to_ttf_bytes(tt)


def _name(tt: TTFont, nid: int):
    try:
        return tt["name"].getDebugName(nid)
    except Exception:
        return None


FSTYPE = {0: "installable", 2: "restricted (no embedding)", 4: "preview & print embedding", 8: "editable embedding"}


def facts(tt: TTFont) -> dict:
    """Identity, licence and coverage facts from the font tables."""
    out: dict = {}
    out["family"] = _name(tt, 16) or _name(tt, 1)
    out["style"] = _name(tt, 17) or _name(tt, 2)
    out["full_name"] = _name(tt, 4)
    out["postscript_name"] = _name(tt, 6)
    out["manufacturer"] = _name(tt, 8)
    out["designer"] = _name(tt, 9)
    out["copyright"] = (_name(tt, 0) or "")[:240] or None
    out["licence_text"] = (_name(tt, 13) or "")[:300] or None
    out["licence_url"] = _name(tt, 14)
    out["vendor_url"] = _name(tt, 11)
    if "OS/2" in tt:
        os2 = tt["OS/2"]
        out["vendor_id"] = (getattr(os2, "achVendID", "") or "").strip() or None
        out["weight_class"] = os2.usWeightClass
        out["width_class"] = os2.usWidthClass
        fs = os2.fsType & 0x000F
        out["embedding"] = FSTYPE.get(fs, f"fsType {os2.fsType}")
        p = os2.panose
        out["panose"] = [p.bFamilyType, p.bSerifStyle, p.bWeight, p.bProportion, p.bContrast,
                         p.bStrokeVariation, p.bArmStyle, p.bLetterForm, p.bMidline, p.bXHeight]
    if "fvar" in tt:
        out["axes"] = {a.axisTag: [a.minValue, a.defaultValue, a.maxValue] for a in tt["fvar"].axes}
    cmap = tt.getBestCmap() or {}
    out["glyph_count"] = tt["maxp"].numGlyphs if "maxp" in tt else None
    out["coverage"] = {
        "hebrew_letters": sum(1 for c in HEB_LETTERS if ord(c) in cmap),
        "hebrew_letters_of": len(HEB_LETTERS),
        "nikud": all(cp in cmap for cp in range(0x05B0, 0x05BD)),
        "sheqel": 0x20AA in cmap,
        "maqaf": 0x05BE in cmap,
        "geresh_gershayim": 0x05F3 in cmap and 0x05F4 in cmap,
        "latin": all(ord(c) in cmap for c in "AaBbQqRrxyz"),
        "digits": all(ord(c) in cmap for c in "0123456789"),
    }
    feats = set()
    for tag in ("GSUB", "GPOS"):
        if tag in tt and getattr(tt[tag].table, "FeatureList", None):
            feats |= {f.FeatureTag for f in tt[tag].table.FeatureList.FeatureRecord}
    out["features"] = sorted(feats)
    digit_adv = {tt["hmtx"][cmap[ord(c)]][0] for c in "0123456789" if ord(c) in cmap}
    out["digits_tabular_by_default"] = len(digit_adv) == 1   # every digit the same width with no feature
    out["tabular_numerals"] = "tnum" in feats or out["digits_tabular_by_default"]
    return out


def _bounds(tt: TTFont, gs, cmap, ch: str):
    g = cmap.get(ord(ch))
    if not g:
        return None
    pen = BoundsPen(gs)
    gs[g].draw(pen)
    return pen.bounds


def _ink(ttf: bytes, ch: str, em: int = 600) -> np.ndarray | None:
    font = ImageFont.truetype(io.BytesIO(ttf), em)
    img = Image.new("L", (em * 2, em * 2), 0)
    ImageDraw.Draw(img).text((em // 2, em // 3), ch, fill=255, font=font)
    a = np.asarray(img) > 127
    if not a.any():
        return None
    ys, xs = np.where(a)
    return a[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def _runs(line: np.ndarray) -> list[int]:
    if not line.any():
        return []
    d = np.diff(np.concatenate(([0], line.astype(np.int8), [0])))
    return list(np.where(d == -1)[0] - np.where(d == 1)[0])


def stroke_stats(ttf: bytes, em: int = 600) -> dict:
    """Vertical stem (from vav) and horizontal bar (from resh/dalet) as a fraction of the em."""
    out = {}
    vav = _ink(ttf, "ו", em)
    if vav is not None:
        h = vav.shape[0]
        rows = vav[int(h * 0.45):int(h * 0.85)]
        r = [max(_runs(row)) for row in rows if row.any()]
        if r:
            out["v_stem"] = float(np.median(r)) / em
    for ch in ("ר", "ד"):
        g = _ink(ttf, ch, em)
        if g is None:
            continue
        w = g.shape[1]
        cols = g[:, int(w * 0.25):int(w * 0.5)].T
        r = []
        for col in cols:
            runs = _runs(col)
            if runs:
                r.append(runs[0])
        if r:
            out["h_bar"] = float(np.median(r)) / em
            break
    return out


def measure(data: bytes, location: dict | None = None) -> dict:
    """Scale-free measurements at one axis location. Ratios are relative to Hebrew letter height."""
    ttf = instance_bytes(data, location)
    tt = open_font(ttf)
    upm = tt["head"].unitsPerEm
    cmap = tt.getBestCmap() or {}
    gs = tt.getGlyphSet()
    hmtx = tt["hmtx"]
    m: dict = {"upm": upm}

    def top(ch):
        b = _bounds(tt, gs, cmap, ch)
        return b[3] / upm if b else None

    m["he_height"] = top("ה") or top("ח")
    m["x_height"] = top("x")
    m["cap_height"] = top("H")
    m["digit_height"] = top("0")
    tot = wsum = 0.0
    for ch, f in HEB_FREQ.items():
        g = cmap.get(ord(ch))
        if g:
            wsum += hmtx[g][0] * f
            tot += f
    if tot:
        m["he_avg_advance"] = wsum / tot / upm
    lat = [hmtx[cmap[ord(c)]][0] for c in "abcdefghijklmnopqrstuvwxyz" if ord(c) in cmap]
    if lat:
        m["latin_avg_advance"] = sum(lat) / len(lat) / upm
    sp = cmap.get(0x20)
    if sp:
        m["space_advance"] = hmtx[sp][0] / upm
    hhea = tt["hhea"]
    m["ascent"], m["descent"], m["line_gap"] = hhea.ascent / upm, abs(hhea.descent) / upm, hhea.lineGap / upm
    try:
        m.update(stroke_stats(ttf))
    except Exception as e:  # rasteriser problems should not hide the table facts
        m["stroke_error"] = str(e)[:120]
    hh = m.get("he_height")
    if hh:
        if m.get("v_stem"):
            m["stem_ratio"] = m["v_stem"] / hh          # weight, scale free
        if m.get("he_avg_advance"):
            m["width_ratio"] = m["he_avg_advance"] / hh  # proportion, scale free
        if m.get("x_height"):
            m["latin_x_to_hebrew"] = m["x_height"] / hh  # how big Latin lowercase looks next to Hebrew
        if m.get("cap_height"):
            m["latin_cap_to_hebrew"] = m["cap_height"] / hh
    if m.get("v_stem") and m.get("h_bar"):
        m["contrast"] = m["h_bar"] / m["v_stem"]         # >1.3 = traditional/serif Hebrew stress
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in m.items()}


def text_avg_advance(m: dict) -> float | None:
    """Average advance of running Hebrew text including spaces, in em."""
    if not m.get("he_avg_advance"):
        return None
    return m["he_avg_advance"] * (1 - SPACE_SHARE) + m.get("space_advance", 0.25) * SPACE_SHARE
