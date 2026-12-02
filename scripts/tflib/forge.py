"""forge: derive a NEW font family from an open-licence base and keep it in the font library.

What "inspired by a reference" means here, and the only thing this module does:
the skeleton (letter shapes) always comes from an open-licence family in the bank; the reference
contributes numbers that were measured from how it looks on the page (weight, width, spacing,
proportions). No outline of a commercial or third-party font is ever read into a forged font.

A recipe is a small JSON file; the same recipe always produces the same fonts.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import shutil
import unicodedata
from datetime import date
from pathlib import Path

import pathops
from fontTools import subset as ftsubset
from fontTools.misc.roundTools import otRound
from fontTools.misc.transform import Transform
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer
from pathops import LineCap, LineJoin, PathOp

from . import bank as bk
from . import fontmetrics as fm

UNI_HEBREW = "U+0590-05FF,U+FB1D-FB4F,U+20AA,U+200C-200F,U+25CC,U+2010-2011"
UNI_LATIN = ("U+0020-007E,U+00A0-00FF,U+2013-2014,U+2018-201A,U+201C-201E,U+2022,U+2026,U+2030,U+2032-2033,"
             "U+20AC,U+2122,U+2212")
WEIGHT_NAMES = {100: "Thin", 200: "ExtraLight", 300: "Light", 400: "Regular", 500: "Medium", 600: "SemiBold",
                700: "Bold", 800: "ExtraBold", 900: "Black"}
logging.getLogger("fontTools.subset").setLevel(logging.ERROR)
OPEN_LICENCES = ("OFL-1.1", "Apache-2.0", "UFL-1.0")
# per 1000 units of em; outside these ranges a synthetic change stops looking drawn and starts looking broken
LIMITS = {"xscale": (0.72, 1.30), "embolden": (-40, 70), "soften": (0, 60), "tracking": (-20, 150),
          "latin_scale": (0.80, 1.10), "digit_scale": (0.80, 1.10), "outline_width": (12, 90)}
LATIN_LETTERS = set(range(0x41, 0x5B)) | set(range(0x61, 0x7B)) | set(range(0xC0, 0x100)) - {0xD7, 0xF7}
DIGITS = set(range(0x30, 0x3A))
RECIPE_KEYS = {"name", "slug", "base", "weights", "axes", "xscale", "embolden", "soften", "effect", "outline_width",
               "tracking", "latin_scale", "digit_scale", "tabular_digits", "compensate", "inspired_by", "usage", "proof"}
# words that describe a style rather than name a typeface; they never make a name too close on their own
GENERIC_WORDS = {"sans", "serif", "hebrew", "font", "fonts", "type", "studio", "display", "text", "pro", "new", "one",
                 "mono", "condensed", "narrow", "wide", "round", "rounded", "soft", "light", "bold", "black", "medium",
                 "regular", "book", "heavy", "thin", "slab", "script", "hand", "variable", "libre", "plus", "neue",
                 "next", "grotesk", "code", "outline", "hollow", "stencil", "compact", "stout", "tall", "design",
                 "foundry"}


def _near(a: str, b: str) -> bool:
    """True when two words differ by at most one letter (insert, delete, substitute or swap)."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    if len(a) > len(b):
        a, b = b, a
    return any(b[:i] + b[i + 1:] == a for i in range(len(b)))


def library_dir() -> Path:
    d = Path(os.environ.get("TYPE_FOUNDRY_LIBRARY") or (bk.SKILL / "library"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _unicodes(spec: str) -> list[int]:
    out = []
    for part in spec.split(","):
        part = part.strip().upper().replace("U+", "")
        if "-" in part:
            a, b = part.split("-")
            out.extend(range(int(a, 16), int(b, 16) + 1))
        elif part:
            out.append(int(part, 16))
    return out


ALL_UNICODES = _unicodes(UNI_HEBREW + "," + UNI_LATIN)


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


# ---------------------------------------------------------------- legal guards

def _reserved_names(fid: str) -> list[str]:
    rec = bk.load_metrics().get(fid, {})
    lic = rec.get("licence_file")
    p = bk.cache_dir() / fid / lic if lic else None
    if not p or not p.exists():
        return []
    head = p.read_text(encoding="utf-8", errors="ignore")[:700].split("This Font Software")[0]
    return [w.strip() for w in re.findall(r"Reserved Font Names?\s+[\"'“‘]?([^\"'”’.,\n(]+)", head, flags=re.I)
            if w.strip()]


def check_name(name: str, base: str, inspired: dict | None = None) -> list[str]:
    """Why a family name may not be used. Empty list = allowed. A forged font never carries the name of
    an existing typeface, of a foundry, of its own base (OFL reserved names), or of the reference."""
    problems = []
    key = bk.norm(name)
    if len(key) < 4 or not re.fullmatch(r"[A-Za-z][A-Za-z0-9 ]{3,30}", name):
        return ["use 4 to 31 Latin letters, digits and spaces, starting with a letter"]
    bank = bk.load_bank()
    taken: dict[str, str] = {}
    for e in bank["open"]:
        for n in (e["family"], *e.get("aliases", [])):
            taken[bk.norm(n)] = f"open family {e['family']}"
    for e in bank.get("commercial", []):
        for n in (e["family"], *e.get("aliases", [])):
            taken[bk.norm(n)] = f"commercial family {e['family']} ({e.get('foundry')})"
    for e in bank.get("system", []):
        for n in (e["family"], *e.get("aliases", [])):
            taken[bk.norm(n)] = f"system font {e['family']}"
    known = bk.SKILL / "assets" / "known-font-names.txt"
    if known.exists():
        for n in known.read_text(encoding="utf-8").splitlines():
            if n.strip():
                taken.setdefault(bk.norm(n), f"existing typeface {n.strip()}")
    words = [w.lower() for w in re.findall(r"[A-Za-z]+", name)]
    distinctive = [w for w in words if w not in GENERIC_WORDS]
    for k, why in taken.items():
        if len(k) >= 4 and (k == key or (len(k) >= 5 and k in key)):
            problems.append(f"'{name}' contains the name of {why}")
            break
        if len(k) >= 4 and k in distinctive:          # "Alef Plus", "Heebo Display": a typeface name as a word
            problems.append(f"'{name}' uses the word '{k}', which is the name of {why}")
            break
    for e in bank.get("vendor_patterns", []):
        if re.search(e["pattern"], key):
            problems.append(f"'{name}' looks like a {e['foundry']} font name")
    for w in _reserved_names(base):
        if bk.norm(w) and bk.norm(w) in key:
            problems.append(f"'{w}' is a Reserved Font Name of the base family (OFL): a modified font may not use it")
    # the reference, and every commercial family and foundry the bank knows: no word one letter away
    ref_words: set[str] = set()
    for field in ("name", "foundry"):
        for tok in re.findall(r"[A-Za-z]{3,}", str((inspired or {}).get(field) or "")):
            ref_words.add(tok.lower())
    for e in bank.get("commercial", []):
        for n in (e["family"], e.get("foundry") or "", *e.get("aliases", [])):
            ref_words |= {t.lower() for t in re.findall(r"[A-Za-z]{3,}", n)}
    for e in bank.get("vendor_patterns", []):
        ref_words |= {t.lower() for t in re.findall(r"[A-Za-z]{3,}", e.get("foundry") or "")}
    ref_words -= GENERIC_WORDS

    def close(w: str, r: str) -> bool:
        if len(r) <= 3:          # short names (RAG): exact, or one inserted letter (Raag); not any 3-letter word
            return w == r or (len(w) == len(r) + 1 and _near(w, r))
        return _near(w, r) or r in w

    for w in distinctive:
        hit = next((r for r in sorted(ref_words) if close(w, r)), None)
        if hit:
            problems.append(f"'{name}' is too close to '{hit}' (the reference, a commercial family or a foundry); "
                            f"pick an unrelated name")
            break
    return problems


def validate(recipe: dict) -> dict:
    """Normalised recipe, or SystemExit with every problem at once."""
    r = dict(recipe)
    errs = []
    unknown = sorted(set(r) - RECIPE_KEYS)
    if unknown:
        errs.append(f"unknown recipe keys {unknown}; allowed: {sorted(RECIPE_KEYS)}. A licence is never a recipe "
                    f"setting: a forged family always carries its base's licence.")
    e = bk.entry(r.get("base", ""))
    rec = bk.load_metrics().get(r.get("base", ""))
    if not e or not rec:
        errs.append(f"base '{r.get('base')}' is not a synced bank family. A forged font can only be built on an "
                    f"open-licence family from the bank (tf.py bank-list). Fonts taken from a site or a PDF are "
                    f"measured, never used as a base.")
    elif e.get("licence", "OFL-1.1") not in OPEN_LICENCES:
        errs.append(f"base '{r['base']}' has licence {e.get('licence')}: only open-licence bases can be modified")
    if not r.get("name"):
        errs.append("recipe needs a 'name' (an original family name)")
    elif e:
        errs += check_name(r["name"], r["base"], r.get("inspired_by"))
    for k, (lo, hi) in LIMITS.items():
        v = r.get(k)
        if v is None:
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            errs.append(f"{k}={r.get(k)!r} is not a number")
            continue
        if not lo <= v <= hi:
            errs.append(f"{k}={v} is outside the usable range {lo}..{hi}")
    if r.get("effect") not in (None, "outline"):
        errs.append("effect must be null or 'outline'")
    w = r.get("weights") or {}
    clean: dict[str, float] = {}
    try:
        if isinstance(w, list):
            w = {str(int(x)): float(x) for x in w}
        for k, v in w.items():
            lab, dw = int(k), float(v)
            if lab not in WEIGHT_NAMES:
                errs.append(f"weight label {k} must be one of {sorted(WEIGHT_NAMES)}: it becomes the CSS font-weight")
            if rec and not float(rec["weights"][0]) - 60 <= dw <= float(rec["weights"][-1]) + 60:
                errs.append(f"design weight {v} for label {k} is outside the base's range "
                            f"{rec['weights'][0]}..{rec['weights'][-1]}")
            clean[str(lab)] = dw
    except (TypeError, ValueError, AttributeError):
        errs.append(f"weights {w!r}: use a list like [400, 700] or a map like {{\"500\": 525, \"700\": 725}}")
    if not clean and not any(x.startswith("weights") for x in errs):
        errs.append("recipe needs 'weights': a list like [400, 700], or a map of label -> base design weight like "
                    "{\"500\": 525, \"700\": 725}")
    r["weights"] = clean
    if rec and r.get("axes") is not None:
        axes = rec["facts"].get("axes", {})
        if not isinstance(r["axes"], dict):
            errs.append("axes must be a map such as {\"wdth\": 80}")
        else:
            for t, v in r["axes"].items():
                if t == "wght":
                    errs.append("set weight in 'weights', not in 'axes'")
                elif t not in axes:
                    errs.append(f"base '{r['base']}' has no '{t}' axis (it has {sorted(axes) or 'none'})")
                else:
                    try:
                        if not axes[t][0] <= float(v) <= axes[t][2]:
                            errs.append(f"axis {t}={v} is outside the base's range {axes[t][0]}..{axes[t][2]}")
                    except (TypeError, ValueError):
                        errs.append(f"axis {t}={v!r} is not a number")
    if errs:
        raise SystemExit("forge: recipe rejected\n- " + "\n- ".join(errs))
    return r


# ---------------------------------------------------------------- geometry

def _op(a: pathops.Path, b: pathops.Path, kind) -> pathops.Path:
    return pathops.op(a, b, kind, fix_winding=True, clockwise=True)


def _stroked(p: pathops.Path, width: float, round_join: bool) -> pathops.Path:
    s = pathops.Path(p)
    s.stroke(width, LineCap.BUTT_CAP, LineJoin.ROUND_JOIN if round_join else LineJoin.MITER_JOIN, 4.0)
    s.convertConicsToQuads()
    return s


def _offset(p: pathops.Path, d: float, round_join: bool = False) -> pathops.Path:
    """Grow (d>0) or shrink (d<0) a shape by d units on every side."""
    if abs(d) < 0.5:
        return p
    return _op(p, _stroked(p, 2 * abs(d), round_join), PathOp.UNION if d > 0 else PathOp.DIFFERENCE)


def _shape(p: pathops.Path, delta: float, soften: float, effect: str | None, outline_w: float) -> pathops.Path:
    p = pathops.simplify(p, fix_winding=True, clockwise=True)
    if delta:
        p = _offset(p, delta)
    if soften:                      # opening: shrink, then grow with round joins -> rounded outer corners
        p = _offset(_offset(p, -soften, True), soften, True)
    if effect == "outline":
        p = pathops.simplify(_stroked(p, outline_w, False), fix_winding=True, clockwise=True)
    p.convertConicsToQuads()
    return p


def _walk_x(o, sx: float, seen: set) -> None:
    if o is None or isinstance(o, (int, float, str, bytes)) or id(o) in seen:
        return
    seen.add(id(o))
    if isinstance(o, (list, tuple)):
        for x in o:
            _walk_x(x, sx, seen)
    elif isinstance(o, dict):
        for x in o.values():
            _walk_x(x, sx, seen)
    elif hasattr(o, "__dict__"):
        for k, v in list(vars(o).items()):
            if k in ("XPlacement", "XAdvance", "XCoordinate") and isinstance(v, (int, float)):
                setattr(o, k, otRound(v * sx))
            else:
                _walk_x(v, sx, seen)


def _scale_layout_x(tt: TTFont, sx: float) -> None:
    """Kerning and mark anchors follow the horizontal scale."""
    if "GPOS" in tt:
        tt["GPOS"].table.ensureDecompiled(recurse=True)
        _walk_x(tt["GPOS"].table, sx, set())
    if "kern" in tt:
        for t in tt["kern"].kernTables:
            if hasattr(t, "kernTable"):
                t.kernTable = {k: otRound(v * sx) for k, v in t.kernTable.items()}


# ---------------------------------------------------------------- one instance

def _strokes(fid: str, w: float, metrics: dict) -> tuple[float, float]:
    """(vertical stem, horizontal bar) in em at a weight. Hebrew carries its weight in the horizontals."""
    m = bk.metrics_at(fid, w, metrics) or {}
    v = m.get("v_stem") or 0.0
    return v, (m.get("h_bar") or v)


def _solve_source_weight(fid: str, label_w: float, xscale: float, rec: dict, metrics: dict) -> tuple[float, float]:
    """A horizontal scale changes the vertical stems and leaves the horizontal bars alone. Pick the
    master weight at which the two together carry the same ink as the wanted weight, so the colour of
    the text is kept instead of over-correcting one stroke. Returns (source weight, offset in em that
    is still missing on each side when the axis ends before the answer)."""
    v, h = _strokes(fid, label_w, metrics)
    if not v or abs(xscale - 1) < 0.005:
        return label_w, 0.0
    lo, hi = float(rec["weights"][0]), float(rec["weights"][-1])
    target = v + h

    def got(w):
        vv, hh = _strokes(fid, w, metrics)
        return vv * xscale + hh

    a, b = lo, hi
    for _ in range(24):
        mid = (a + b) / 2
        if got(mid) < target:
            a = mid
        else:
            b = mid
    src = (a + b) / 2
    return src, (target - got(src)) / 4       # an offset of d adds 2d to each of the two strokes


def build_instance(recipe: dict, label: str, unicodes: list[int] | None = None, names: bool = True) -> tuple[bytes, dict]:
    """Static TTF bytes of one weight of a recipe, plus a report of what was done."""
    fid = recipe["base"]
    metrics = bk.load_metrics()
    rec = metrics[fid]
    e = bk.entry(fid)
    design_w = float(recipe["weights"][label])
    xs = float(recipe.get("xscale") or 1.0)
    compensate = recipe.get("compensate", True)
    report: dict = {"label": int(label), "design_weight": round(design_w, 1), "steps": []}

    lo, hi = float(rec["weights"][0]), float(rec["weights"][-1])
    residual = 0.0
    if rec.get("variable"):
        src_w = min(max(design_w, lo), hi)
        if compensate and xs != 1.0:
            src_w, residual = _solve_source_weight(fid, src_w, xs, rec, metrics)
        tt = TTFont(str(bk.roman_file(fid)))
    else:
        p = bk.static_file(fid, int(round(design_w)))
        tt = TTFont(str(p))
        src_w = float(tt["OS/2"].usWeightClass)
        if compensate and xs != 1.0:
            residual = _strokes(fid, src_w, metrics)[0] * (1 - xs) / 4
    upm = tt["head"].unitsPerEm
    if "glyf" not in tt:
        raise SystemExit(f"{fid}: forge needs TrueType outlines (glyf); this base has none")
    k = upm / 1000.0

    opts = ftsubset.Options()
    opts.layout_features = ["*"]
    opts.name_IDs = ["*"]
    opts.name_languages = ["*"]
    opts.notdef_outline = True
    opts.hinting = False
    opts.glyph_names = True
    opts.legacy_kern = True
    sub = ftsubset.Subsetter(opts)
    sub.populate(unicodes=unicodes or ALL_UNICODES)
    sub.subset(tt)
    if "fvar" in tt:
        axes = {a.axisTag: (a.minValue, a.defaultValue, a.maxValue) for a in tt["fvar"].axes}
        loc = {t: d for t, (_, d, _) in axes.items()}
        for t, v in (recipe.get("axes") or {}).items():
            if t in axes:
                loc[t] = min(max(float(v), axes[t][0]), axes[t][2])
            else:
                report.setdefault("warnings", []).append(f"base has no '{t}' axis; ignored")
        loc["wght"] = min(max(src_w, axes["wght"][0]), axes["wght"][2]) if "wght" in axes else loc.get("wght")
        tt = instancer.instantiateVariableFont(tt, {t: v for t, v in loc.items() if v is not None}, inplace=False)
        report["steps"].append("instance at " + ", ".join(f"{t} {round(v, 1)}" for t, v in loc.items() if v is not None))
    else:
        report["steps"].append(f"static master {int(src_w)}")

    delta = float(recipe.get("embolden") or 0) * k + (residual * upm if compensate else 0)
    soften = float(recipe.get("soften") or 0) * k
    track = float(recipe.get("tracking") or 0) * k
    effect = recipe.get("effect")
    ow = float(recipe.get("outline_width") or 36) * k
    ls = float(recipe.get("latin_scale") or 1.0)
    ds = float(recipe.get("digit_scale") or 1.0)
    m_src = bk.metrics_at(fid, src_w, metrics) or {}
    stem_u = (m_src.get("v_stem") or 0.08) * upm * xs
    thin_u = min(stem_u, (m_src.get("h_bar") or m_src.get("v_stem") or 0.08) * upm)
    if soften and soften > 0.42 * thin_u:
        report.setdefault("warnings", []).append(
            f"soften reduced from {round(soften / k)} to {round(0.42 * thin_u / k)}: the thinnest strokes of "
            f"this base at this weight would disappear")
        soften = 0.42 * thin_u
    if effect == "outline" and ow > 0.8 * thin_u:
        ow = 0.8 * thin_u
        report.setdefault("warnings", []).append("outline width reduced so that counters stay open")
    he_h = (m_src.get("he_height") or 0.6) * upm
    ky = he_h / (he_h + 2 * delta) if abs(delta) >= 2 else 1.0     # keep the letter height when weight is added

    cmap = tt.getBestCmap() or {}
    by_glyph: dict[str, set[int]] = {}
    for cp, g in cmap.items():
        by_glyph.setdefault(g, set()).add(cp)
    gs = tt.getGlyphSet()
    glyf, hmtx = tt["glyf"], tt["hmtx"]
    order = tt.getGlyphOrder()
    new, failed = {}, []
    needs_geometry = any(abs(v) > 1e-6 for v in (xs - 1, delta, soften, ls - 1, ds - 1)) or effect
    for g in order:
        adv, _ = hmtx[g]
        cps = by_glyph.get(g, set())
        s = ls if cps & LATIN_LETTERS else ds if cps & DIGITS else 1.0
        is_mark = adv == 0 or any(unicodedata.category(chr(c)) == "Mn" for c in cps)
        d = delta + (stem_u * (1 - s) / 2 if s < 1 and compensate else 0)
        shift = 0.0 if is_mark else d + track / 2
        new_adv = adv if is_mark else max(0, otRound(adv * xs * s + 2 * d + track))
        if not needs_geometry and not track:
            new[g] = (None, adv)
            continue
        path = pathops.Path()
        t = Transform(xs * s, 0, 0, ky * s, shift, d if ky != 1.0 else 0)
        try:
            gs[g].draw(TransformPen(path.getPen(glyphSet=gs), t))
        except Exception:
            failed.append(g)
            new[g] = (None, new_adv)
            continue
        if not list(path.segments):
            new[g] = (None, new_adv)
            continue
        try:
            out = _shape(path, d, soften, effect, ow) if (d or soften or effect) else \
                pathops.simplify(path, fix_winding=True, clockwise=True)
        except pathops.PathOpsError:
            failed.append(g)
            out = path
            out.convertConicsToQuads()
        pen = TTGlyphPen(None)
        out.draw(Cu2QuPen(pen, max_err=max(0.5, upm / 1000), reverse_direction=False))
        new[g] = (pen.glyph(), new_adv)
    for g, (glyph, adv) in new.items():
        if glyph is not None:
            glyf[g] = glyph
            glyph.recalcBounds(glyf)
            hmtx[g] = (adv, getattr(glyph, "xMin", 0) if glyph.numberOfContours else 0)
        elif adv != hmtx[g][0]:
            hmtx[g] = (adv, hmtx[g][1])
    if failed:
        report.setdefault("warnings", []).append(f"{len(failed)} glyphs kept without the outline change: {failed[:8]}")
    if abs(xs - 1) > 1e-6:
        _scale_layout_x(tt, xs)
        report["steps"].append(f"width x{round(xs, 3)}" + (f", text colour kept from master weight {round(src_w)}"
                                                           if compensate else ""))
    if abs(delta) >= 0.5:
        report["steps"].append(f"outline offset {round(delta / k, 1)} per 1000")
    if soften:
        report["steps"].append(f"corners rounded, radius {round(soften / k, 1)} per 1000")
    if effect:
        report["steps"].append(f"{effect}, line {round(ow / k, 1)} per 1000")
    if track:
        report["steps"].append(f"spacing {round(track / k, 1)} per 1000 on every letter")
    if ls != 1.0 or ds != 1.0:
        report["steps"].append(f"Latin x{ls}, digits x{ds} (stems restored)")

    if recipe.get("tabular_digits"):
        digs = [cmap[c] for c in sorted(DIGITS) if c in cmap]
        if digs:
            wmax = max(hmtx[g][0] for g in digs)
            changed = 0
            for g in digs:
                a, lsb = hmtx[g]
                if a != wmax:
                    dx = (wmax - a) // 2
                    gl = glyf[g]
                    if gl.numberOfContours > 0:
                        gl.coordinates.translate((dx, 0))
                        gl.recalcBounds(glyf)
                        lsb = gl.xMin
                    hmtx[g] = (wmax, lsb)
                    changed += 1
            if changed:
                report["steps"].append(f"digits set to one width ({wmax} units) for price columns")

    for tag in ("fpgm", "prep", "cvt ", "hdmx", "VDMX", "LTSH", "DSIG", "STAT"):
        if tag in tt:
            del tt[tag]
    os2 = tt["OS/2"]
    os2.usWeightClass = int(label)
    eff = xs * ((recipe.get("axes") or {}).get("wdth", 100) / 100.0)
    os2.usWidthClass = 3 if eff < 0.80 else 4 if eff < 0.93 else 5 if eff <= 1.07 else 6 if eff <= 1.2 else 7
    os2.fsType = 0
    os2.achVendID = "NONE"
    if names:
        _set_names(tt, recipe, int(label), e, report)
    buf = io.BytesIO()
    tt.save(buf)
    report["source_weight"] = round(src_w, 1)
    return buf.getvalue(), report


def _set_names(tt: TTFont, recipe: dict, w: int, base_entry: dict, report: dict) -> None:
    name = tt["name"]
    family = recipe["name"]
    style = WEIGHT_NAMES.get(w, f"W{w}")
    old = {i: name.getDebugName(i) for i in (0, 5, 7, 8, 9, 11, 12, 13, 14)}
    changes = "; ".join(report["steps"])
    insp = recipe.get("inspired_by") or {}
    desc = (f"{family} is a modified version of {base_entry['family']} ({old[5] or 'version unknown'}), made with "
            f"type-foundry on {date.today().isoformat()}. Changes: {changes}. ")
    if insp:
        desc += ("Weight, width and spacing were tuned after measuring how a reference looks on the page"
                 + (f" ({insp.get('source')})" if insp.get("source") else "")
                 + "; no outline of any other typeface was used.")
    name.names = []
    linked = w in (400, 700)
    ps = re.sub(r"[^A-Za-z0-9]", "", family) + "-" + style
    rows = {0: ((old[0] or "").rstrip(". ") + f". Modified version '{family}' {date.today().year}.").lstrip(". "),
            1: family if linked else f"{family} {style}",
            2: ("Bold" if w == 700 else "Regular"),
            3: f"type-foundry:{ps}:{date.today().isoformat()}",
            4: f"{family} {style}", 5: f"Version 1.000;type-foundry;base {old[5] or '?'}", 6: ps,
            8: old[8], 9: old[9], 10: desc, 11: old[11], 12: old[12], 13: old[13], 14: old[14],
            16: None if linked else family, 17: None if linked else style}
    for nid, s in rows.items():
        if s:
            name.setName(str(s), nid, 3, 1, 0x409)
    os2 = tt["OS/2"]
    os2.fsSelection = (os2.fsSelection & ~0x61) | (0x20 if w == 700 else 0x40)
    tt["head"].macStyle = 1 if w == 700 else 0
    tt["head"].fontRevision = 1.0


# ---------------------------------------------------------------- family -> library

def _specimen_png(files: dict[str, bytes], title: str, out: Path, sample: str | None = None) -> None:
    from bidi.algorithm import get_display
    from PIL import Image, ImageDraw, ImageFont
    rows = []
    for label, data in sorted(files.items(), key=lambda kv: int(kv[0])):
        rows.append((label, ImageFont.truetype(io.BytesIO(data), 92), sample or "לגור מול הפארק, דקה מהעיר"))
        rows.append((label, ImageFont.truetype(io.BytesIO(data), 40), "אבגדהוזחטיכלמנסעפצקרשת ךםןףץ  ₪ 2,490,000  112 מ\"ר"))
        rows.append((label, ImageFont.truetype(io.BytesIO(data), 40), "Penthouse Collection 0123456789 A+"))
    W, pad = 1500, 46
    H = pad * 2 + 54 + sum(int(f.size * 1.5) for _, f, _ in rows) + 16 * len(files)
    img = Image.new("RGB", (W, H), "#f6f4ef")
    d = ImageDraw.Draw(img)
    try:
        small = ImageFont.truetype("arial.ttf", 20)
    except Exception:
        small = ImageFont.load_default()
    d.text((pad, pad - 10), title, fill="#8a8372", font=small)
    y = pad + 44
    for i, (label, f, text) in enumerate(rows):
        vis = get_display(text)
        w = d.textlength(vis, font=f)
        if i % 3 == 0:
            d.text((pad, y + 6), label, fill="#8a6d3b", font=small)
        d.text((W - pad - w, y), vis, fill="#1d1d1b", font=f)
        y += int(f.size * 1.5) + (16 if i % 3 == 2 else 0)
    img.save(out)


def _usage(recipe: dict, facts: dict, m: dict, labels: list[int]) -> dict:
    """Usage guidance. Measured parts are facts; sizes are EDITORIAL starting points (see references)."""
    xs = float(recipe.get("xscale") or 1) * ((recipe.get("axes") or {}).get("wdth", 100) / 100.0)
    heavy = max(labels) >= 700
    display_only = bool(recipe.get("effect")) or xs < 0.86 or xs > 1.15 or min(labels) >= 600 \
        or float(recipe.get("soften") or 0) >= 25
    u = dict(recipe.get("usage") or {})
    u.setdefault("roles", ["display"] if display_only else ["display", "body", "label"])
    if facts.get("tabular_numerals") and "numeric" not in u["roles"] and not recipe.get("effect"):
        u["roles"].append("numeric")
    mins = {"web_px": 16, "print_pt": 8.5}
    if recipe.get("effect") == "outline":
        mins = {"web_px": 48, "print_pt": 30}
    elif xs < 0.86:
        mins = {"web_px": 24 if heavy else 28, "print_pt": 14}
    elif display_only:
        mins = {"web_px": 22, "print_pt": 12}
    u["min_size_editorial"] = mins
    u["line_height"] = {"display": 1.08 if xs < 0.9 else 1.15, "body": None if display_only else 1.6}
    u["tracking_em"] = {"display": 0, "small_caps_or_labels": 0.02}
    u["rules"] = ["no faux bold or italic: use only the weights listed here",
                  "no negative letter spacing in Hebrew",
                  "one forged display family per piece, paired with one quiet text family"]
    if display_only:
        u["rules"].append("headlines, prices and short lines only; never running text")
    if not facts.get("tabular_numerals"):
        u["rules"].append("digits are not one width: do not use for aligned price columns")
    return u


def forge(recipe_path: str, preview_dir: str | None = None, replace: bool = False) -> dict:
    """Build every weight of a recipe. Without preview_dir the family is saved to the library."""
    recipe = validate(json.loads(Path(recipe_path).read_text(encoding="utf-8")))
    slug = recipe.get("slug") or slugify(recipe["name"])
    out = Path(preview_dir).resolve() if preview_dir else library_dir() / slug
    if not preview_dir and out.exists() and not replace:
        raise SystemExit(f"library already has '{slug}'. Choose another name, or pass --replace to rebuild it.")
    fid = recipe["base"]
    e = bk.entry(fid)
    rec = bk.load_metrics()[fid]
    for sub in ("desktop", "web"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    files, reports, mlist, manifest = {}, [], {}, []
    fam_ps = re.sub(r"[^A-Za-z0-9]", "", recipe["name"])
    for label in sorted(recipe["weights"], key=int):
        data, rep = build_instance(recipe, label)
        files[label] = data
        reports.append(rep)
        style = WEIGHT_NAMES.get(int(label), f"W{label}")
        p = out / "desktop" / f"{fam_ps}-{style}.ttf"
        p.write_bytes(data)
        tt = fm.open_font(data)
        tt.flavor = "woff2"
        wp = out / "web" / f"{slug}-{label}.woff2"
        tt.save(str(wp))
        mlist[label] = fm.measure(data)
        for f, use in ((p, "desktop/print"), (wp, "web")):
            manifest.append({"file": str(f.relative_to(out)).replace("\\", "/"), "weight": int(label), "use": use,
                             "bytes": f.stat().st_size, "sha256": hashlib.sha256(f.read_bytes()).hexdigest()})
    facts = fm.facts(fm.open_font(files[sorted(files, key=int)[0]]))
    lic = rec.get("licence_file")
    if lic and (bk.cache_dir() / fid / lic).exists():
        shutil.copy(bk.cache_dir() / fid / lic, out / f"LICENCE-{lic}")
    else:
        raise SystemExit(f"{fid}: licence file missing in the cache (tf.py bank-sync {fid} --force); "
                         f"a forged font is not saved without the licence of its base")
    base_file = bk.roman_file(fid) if rec.get("variable") else bk.static_file(fid, 400)
    labels = [int(x) for x in files]
    card = {
        "slug": slug, "name": recipe["name"], "built": date.today().isoformat(), "licence": e.get("licence", "OFL-1.1"),
        "licence_file": f"LICENCE-{lic}", "class": e.get("class"),
        "base": {"id": fid, "family": e["family"], "file": base_file.name if base_file else None,
                 "sha256": hashlib.sha256(base_file.read_bytes()).hexdigest() if base_file else None,
                 "source": "github.com/google/fonts/" + e.get("gf_dir", "")},
        "weights": sorted(labels), "changes": {r["label"]: r["steps"] for r in reports},
        "warnings": sorted({w for r in reports for w in r.get("warnings", [])}),
        "inspired_by": recipe.get("inspired_by"),
        "provenance_statement": "Letter shapes come only from the open-licence base named above. The reference "
                                "contributed measurements of weight, width and spacing, not outlines.",
        "facts": {k: facts.get(k) for k in ("coverage", "features", "tabular_numerals", "digits_tabular_by_default",
                                           "glyph_count")},
        "metrics": mlist, "usage": _usage(recipe, facts, mlist[str(min(labels))], labels),
        "voice": (recipe.get("usage") or {}).get("voice"), "best_for": (recipe.get("usage") or {}).get("best_for"),
        "files": manifest, "proof": recipe.get("proof"),
    }
    need = "אבגדהוזחטיכלמנסעפצקרשתךםןףץ0123456789₪.,:;!?%\"'()-"
    cm = fm.open_font(files[str(min(labels))]).getBestCmap()
    miss = [c for c in need if ord(c) not in cm]
    if miss:
        card["warnings"].append("missing characters: " + "".join(miss))
    (out / "card.json").write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "recipe.json").write_text(json.dumps(recipe, ensure_ascii=False, indent=2), encoding="utf-8")
    _specimen_png(files, f"{recipe['name']}  |  base: {e['family']}  |  type-foundry forge", out / "specimen.png",
                  (recipe.get("usage") or {}).get("sample"))
    if not preview_dir:
        _reindex()
    return {"saved_to": str(out), "library": not preview_dir, "name": recipe["name"], "slug": slug,
            "weights": sorted(labels), "changes": card["changes"], "warnings": card["warnings"],
            "specimen": str(out / "specimen.png"), "roles": card["usage"]["roles"],
            "use_in_kit": f"\"family\": \"lib:{slug}\""}


def _reindex() -> list[dict]:
    rows = []
    for c in sorted(library_dir().glob("*/card.json")):
        k = json.loads(c.read_text(encoding="utf-8"))
        rows.append({"slug": k["slug"], "name": k["name"], "base": k["base"]["family"], "class": k.get("class"),
                     "weights": k["weights"], "roles": k["usage"]["roles"], "voice": k.get("voice"),
                     "best_for": k.get("best_for"), "tabular": k["facts"].get("tabular_numerals"),
                     "inspired_by": (k.get("inspired_by") or {}).get("name"), "built": k["built"]})
    (library_dir() / "index.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return rows


def lib_list() -> list[dict]:
    return _reindex()


def lib_card(slug: str) -> dict:
    p = library_dir() / slug / "card.json"
    if not p.exists():
        raise SystemExit(f"library has no '{slug}'. See: tf.py lib-list")
    return json.loads(p.read_text(encoding="utf-8"))


def lib_sheet(out: str, sample: str | None = None) -> str:
    """One image showing every family in the library, for choosing by eye."""
    from bidi.algorithm import get_display
    from PIL import Image, ImageDraw, ImageFont
    rows = []
    for k in _reindex():
        card = lib_card(k["slug"])
        w = max(card["weights"])
        f = next(x for x in card["files"] if x["use"] == "desktop/print" and x["weight"] == w)
        rows.append((f"{k['name']} {w}   |   base {k['base']}   |   lib:{k['slug']}",
                     library_dir() / k["slug"] / f["file"]))
    if not rows:
        raise SystemExit("library is empty")
    W, pad, rh = 1500, 44, 150
    img = Image.new("RGB", (W, pad * 2 + rh * len(rows)), "#f6f4ef")
    d = ImageDraw.Draw(img)
    try:
        small = ImageFont.truetype("arial.ttf", 19)
    except Exception:
        small = ImageFont.load_default()
    text = get_display(sample or "דירות 4 חדרים מול הפארק  ₪ 2,490,000")
    for i, (label, path) in enumerate(rows):
        y = pad + i * rh
        f = ImageFont.truetype(str(path), 72)
        if d.textlength(text, font=f) > W - 2 * pad:           # wide families: shrink to fit the row
            f = ImageFont.truetype(str(path), int(72 * (W - 2 * pad) / d.textlength(text, font=f)))
        d.text((pad, y), label, fill="#8a8372", font=small)
        d.text((W - pad - d.textlength(text, font=f), y + 30), text, fill="#1d1d1b", font=f)
        d.line((pad, y + rh - 8, W - pad, y + rh - 8), fill="#d9d4c7")
    img.save(out)
    return out


def proof_image(slug: str, crop: str, text: str, out: str) -> dict:
    """The reference crop, then its letters and every weight of a library family drawn as plain black
    shapes at one common letter height, with the same words. Like for like, so stroke weight and width
    can be judged by eye; the scores are only a guide."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    from . import imagecmp as ic
    card = lib_card(slug)
    ref_ink = ic.load_ink(crop)

    def as_img(mask):
        return Image.fromarray(np.where(mask, 17, 255).astype("uint8")).convert("RGB")

    ctx = Image.open(crop).convert("RGB")
    ctx = ctx.resize((max(1, int(ctx.width * 110 / ctx.height)), 110), Image.LANCZOS)
    rows, scores = [("reference, as rendered on the page", ctx), ("reference, letters only", as_img(ref_ink))], {}
    for w in card["weights"]:
        f = next(x for x in card["files"] if x["use"] == "desktop/print" and x["weight"] == w)
        data = (library_dir() / slug / f["file"]).read_bytes()
        font = ImageFont.truetype(io.BytesIO(data), 220)
        best = None
        for t in ic._orders(text):
            m = ic.render(font, t)
            if m is not None:
                c = ic.compare(ref_ink, m)
                if best is None or c["shape"] > best[0]["shape"]:
                    best = (c, m)
        if not best:
            continue
        scores[w] = best[0]
        rows.append((f"{card['name']} {w}    score {best[0]['score']}   shape {best[0]['shape']}   "
                     f"width x{best[0]['width_ratio']}   ink x{best[0]['stroke_ratio']}", as_img(best[1])))
    try:
        small = ImageFont.truetype("arial.ttf", 20)
    except Exception:
        small = ImageFont.load_default()
    W = max(im.width for _, im in rows) + 80
    H = 30 + sum(im.height + 56 for _, im in rows)
    img = Image.new("RGB", (W, H), "#ffffff")
    d = ImageDraw.Draw(img)
    y = 20
    for label, im in rows:
        d.text((40, y), label, fill="#8a8372", font=small)
        img.paste(im, (W - 40 - im.width, y + 30))
        y += im.height + 56
    img.save(out)
    return {"image": out, "scores": scores, "base": card["base"]["family"]}


# ---------------------------------------------------------------- fit a recipe to a reference crop

def fit(crop: str, text: str, bases: list[str] | None = None, top: int = 3, name: str | None = None) -> dict:
    """Solve the forge settings that make an open base look like the reference crop: the weight and
    the width (a width axis when the base has one, otherwise a compensated horizontal scale)."""
    from . import imagecmp as ic
    ref = ic.load_ink(crop)
    metrics = bk.load_metrics()
    first = ic.match_crop(crop, text, bases, max(top, 6))
    chars = sorted({ord(c) for c in text} | {0x20})
    results = []
    for cand in [c for c in first["candidates"] if c.get("score")][:top]:
        fid = cand["id"]
        rec = metrics[fid]
        base_recipe = {"name": "Fit Preview", "base": fid, "compensate": True}
        if cand.get("wdth"):
            base_recipe["axes"] = {"wdth": cand["wdth"]}
        wr = cand["width_ratio"]
        xs = 1.0 if abs(wr - 1) <= 0.03 else min(max(1 / wr, LIMITS["xscale"][0]), LIMITS["xscale"][1])
        best = None
        variable = bool(rec.get("variable"))

        def trial(x, w=None, emb=0.0):
            r = {**base_recipe, "xscale": round(x, 4), "embolden": round(emb, 1),
                 "weights": {"400": w if w is not None else cand["weight"]}}
            data, _ = build_instance(r, "400", chars, names=False)
            s = ic.score_font_bytes(ref, text, data)
            return r, s

        def consider(r, s):
            nonlocal best
            if s and (best is None or s["score"] > best[1]["score"]):
                best = (r, s)

        for round_ in range(2):
            if variable:
                lo, hi = float(rec["weights"][0]), float(rec["weights"][-1])
                for _ in range(6):
                    mid = (lo + hi) / 2
                    r, s = trial(xs, mid)
                    if not s:
                        break
                    consider(r, s)
                    if s["stroke_ratio"] < 1:
                        lo = mid
                    else:
                        hi = mid
            else:
                lo, hi = LIMITS["embolden"]
                for _ in range(6):
                    mid = (lo + hi) / 2
                    r, s = trial(xs, None, mid)
                    if not s:
                        break
                    consider(r, s)
                    if s["stroke_ratio"] < 1:
                        lo = mid
                    else:
                        hi = mid
            if not best or abs(best[1]["width_ratio"] - 1) <= 0.02:
                break
            xs = min(max(xs / best[1]["width_ratio"], LIMITS["xscale"][0]), LIMITS["xscale"][1])
        if not best:
            continue
        r, s = best
        w = float(r["weights"]["400"])
        label = str(int(min(max(round(w / 100) * 100, 100), 900)))
        recipe = {"name": name or "NAME ME", "base": fid, "weights": {label: round(w)},
                  **({"axes": r["axes"]} if r.get("axes") else {}),
                  **({"xscale": r["xscale"]} if abs(r["xscale"] - 1) > 0.005 else {}),
                  **({"embolden": r["embolden"]} if abs(r.get("embolden", 0)) >= 1 else {}),
                  "tabular_digits": True,
                  "proof": {"crop": str(crop), "text": text, "stock_base_score": cand["score"],
                            "stock_base_weight": cand["weight"], "forged_score": s["score"], "forged": s}}
        results.append({"base": fid, "family": cand["family"], "stock": {k: cand.get(k) for k in
                        ("weight", "wdth", "score", "shape", "width_ratio", "stroke_ratio")},
                        "forged": s, "gain": round(s["score"] - cand["score"], 4), "recipe": recipe})
    results.sort(key=lambda x: -x["forged"]["score"])
    conf = "low"
    if results:
        b = results[0]["forged"]
        conf = "close" if b["score"] >= 0.85 and b["shape"] >= 0.8 else \
            "same genre" if b["score"] >= 0.68 and b["shape"] >= 0.5 else "low"
    return {"crop": crop, "text": text, "closeness": conf,
            **({"crop_warning": first["crop_warning"]} if first.get("crop_warning") else {}),
            "results": results,
            "how_to_read": "Each result is an open base tuned to the reference. 'gain' is how much closer the tuned "
                           "font is than the stock base. shape below about 0.6 means the letter design itself is "
                           "different: tuning cannot fix that, so pick another base, accept the difference, or "
                           "license the original. Add more weights to the recipe (a text weight, a lighter cut) "
                           "before forging, and give it an original name."}
