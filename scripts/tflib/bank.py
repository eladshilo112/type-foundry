"""The font bank: a curated catalogue (assets/font-bank.json) + measured facts (assets/font-metrics.json)
+ a per-computer cache of the open-licence font files (outside the shared library)."""
from __future__ import annotations

import json
import os
import re
import urllib.parse
from pathlib import Path

from . import fontmetrics as fm

SKILL = Path(__file__).resolve().parents[2]
BANK_FILE = SKILL / "assets" / "font-bank.json"
METRICS_FILE = SKILL / "assets" / "font-metrics.json"
GF_RAW = "https://raw.githubusercontent.com/google/fonts/main/"


def home_dir() -> Path:
    base = os.environ.get("TYPE_FOUNDRY_HOME")
    if base:
        return Path(base)
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "type-foundry"
    return Path.home() / ".cache" / "type-foundry"


def cache_dir() -> Path:
    d = home_dir() / "fonts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_bank() -> dict:
    return json.loads(BANK_FILE.read_text(encoding="utf-8"))


def load_metrics() -> dict:
    if METRICS_FILE.exists():
        return json.loads(METRICS_FILE.read_text(encoding="utf-8"))
    return {}


def open_entries(bank: dict | None = None) -> list[dict]:
    return (bank or load_bank())["open"]


def entry(fid: str) -> dict | None:
    for e in open_entries():
        if e["id"] == fid:
            return e
    return None


def norm(name: str) -> str:
    name = re.sub(r"^[A-Z]{6}\+", "", name or "")            # PDF subset prefix
    name = re.sub(r"[-_ ]?(variable|vf|web|pro|std)\b", "", name, flags=re.I)
    name = re.sub(r"[-_,]?(thin|extralight|ultralight|light|regular|medium|semibold|demibold|bold|extrabold|"
                  r"ultrabold|black|heavy|italic|oblique|roman|book|normal|\d{3})\b", "", name, flags=re.I)
    return re.sub(r"[^a-z0-9א-ת]", "", name.lower())


def font_files(fid: str) -> list[Path]:
    d = cache_dir() / fid
    return sorted(p for p in d.glob("*.ttf")) if d.exists() else []


def roman_file(fid: str) -> Path | None:
    """The upright file to use: the variable one if present, otherwise the Regular (or closest)."""
    files = [p for p in font_files(fid) if "italic" not in p.name.lower()]
    if not files:
        return None
    var = [p for p in files if "[" in p.name]
    if var:
        return sorted(var, key=lambda p: len(p.name))[0]
    for key in ("-regular", "-medium", "-book"):
        for p in files:
            if key in p.name.lower():
                return p
    return files[0]


def static_file(fid: str, weight: int) -> Path | None:
    """For static families: the file whose weight class is closest to the requested weight."""
    best = None
    for p in font_files(fid):
        if "italic" in p.name.lower() or "[" in p.name:
            continue
        try:
            w = fm.open_font(p.read_bytes())["OS/2"].usWeightClass
        except Exception:
            continue
        if best is None or abs(w - weight) < abs(best[0] - weight):
            best = (w, p)
    return best[1] if best else None


def _parse_metadata(text: str) -> dict:
    return {
        "name": (re.search(r'^name:\s*"([^"]+)"', text, re.M) or [None, None])[1],
        "designer": (re.search(r'^designer:\s*"([^"]+)"', text, re.M) or [None, None])[1],
        "license": (re.search(r'^license:\s*"([^"]+)"', text, re.M) or [None, None])[1],
        "category": re.findall(r'^category:\s*"([^"]+)"', text, re.M),
        "subsets": re.findall(r'^subsets:\s*"([^"]+)"', text, re.M),
        "files": re.findall(r'filename:\s*"([^"]+)"', text),
        "date_added": (re.search(r'^date_added:\s*"([^"]+)"', text, re.M) or [None, None])[1],
    }


def sync(ids: list[str] | None = None, force: bool = False, log=print) -> dict:
    """Download bank fonts from the google/fonts repository and measure them.
    Every fact written to font-metrics.json comes from the downloaded files themselves."""
    bank = load_bank()
    metrics = load_metrics()
    report = {"ok": [], "failed": []}
    for e in open_entries(bank):
        fid = e["id"]
        if ids and fid not in ids:
            continue
        gf = e.get("gf_dir")
        if not gf:
            continue
        d = cache_dir() / fid
        d.mkdir(parents=True, exist_ok=True)
        try:
            meta_txt = fm.fetch(GF_RAW + gf + "/METADATA.pb").decode("utf-8")
            meta = _parse_metadata(meta_txt)
            (d / "METADATA.pb").write_text(meta_txt, encoding="utf-8")
            for lic in ("OFL.txt", "LICENSE.txt", "UFL.txt"):
                if (d / lic).exists() and not force:
                    break
                try:
                    (d / lic).write_bytes(fm.fetch(GF_RAW + gf + "/" + lic))
                    break
                except Exception:
                    continue
            for fn in meta["files"]:
                if "italic" in fn.lower():
                    continue
                target = d / fn
                if target.exists() and not force:
                    continue
                target.write_bytes(fm.fetch(GF_RAW + gf + "/" + urllib.parse.quote(fn)))
                _slim(target, log)
            rec = measure_family(fid)
            rec["gf"] = {k: meta[k] for k in ("name", "designer", "license", "category", "subsets", "date_added")}
            rec["licence_file"] = next((l for l in ("OFL.txt", "LICENSE.txt", "UFL.txt") if (d / l).exists()), None)
            if rec["facts"]["coverage"]["hebrew_letters"] < 27:
                raise RuntimeError(f"Hebrew coverage incomplete: {rec['facts']['coverage']['hebrew_letters']}/27")
            metrics[fid] = rec
            report["ok"].append(fid)
            log(f"ok   {fid:28s} {rec['weights']}")
        except Exception as ex:
            report["failed"].append({"id": fid, "error": str(ex)[:200]})
            log(f"FAIL {fid:28s} {str(ex)[:120]}")
    METRICS_FILE.write_text(json.dumps(metrics, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    return report


SLIM_OVER = 1_500_000
SLIM_UNICODES = ("U+0020-007E,U+00A0-00FF,U+0590-05FF,U+FB1D-FB4F,U+2010-2014,U+2018-201E,U+2022,U+2026,U+2030,"
                 "U+2032-2033,U+20AA,U+20AC,U+2122,U+2212,U+200C-200F,U+25CC")


def _slim(path: Path, log=print) -> None:
    """Pan-script families weigh megabytes and make every measurement slow. Keep only Hebrew and Latin
    (all axes and layout features stay); the licence allows subsetting and the family keeps its name
    in the cache only, never in a shipped kit without the usual checks."""
    if path.stat().st_size <= SLIM_OVER:
        return
    from fontTools import subset
    before = path.stat().st_size
    tmp = path.with_suffix(".slim.ttf")
    subset.main([str(path), f"--unicodes={SLIM_UNICODES}", "--layout-features=*", "--name-IDs=*",
                 "--name-languages=*", "--notdef-outline", "--glyph-names", f"--output-file={tmp}"])
    tmp.replace(path)
    log(f"     slimmed {path.name}: {before // 1024} KB -> {path.stat().st_size // 1024} KB (Hebrew + Latin only)")


def measure_family(fid: str) -> dict:
    rf = roman_file(fid)
    if rf is None:
        raise RuntimeError("no font file in cache")
    data = rf.read_bytes()
    tt = fm.open_font(data)
    facts = fm.facts(tt)
    rec: dict = {"file": rf.name, "facts": facts, "at": {}}
    if "fvar" in tt and "wght" in facts.get("axes", {}):
        lo, df, hi = facts["axes"]["wght"]
        rec["variable"] = True
        rec["weights"] = [int(lo), int(hi)]
        for w in sorted({int(lo), 400 if lo <= 400 <= hi else int(df), 700 if lo <= 700 <= hi else int(hi), int(hi)}):
            rec["at"][str(w)] = fm.measure(data, {"wght": w})
    else:
        rec["variable"] = False
        ws = []
        for p in font_files(fid):
            if "italic" in p.name.lower():
                continue
            pd = p.read_bytes()
            w = fm.open_font(pd)["OS/2"].usWeightClass
            ws.append(w)
            rec["at"][str(w)] = fm.measure(pd)
        rec["weights"] = sorted(set(ws))
    return rec


def metrics_at(fid: str, weight: float, metrics: dict | None = None) -> dict | None:
    """Measured metrics at a weight, linearly interpolated between measured weights."""
    rec = (metrics or load_metrics()).get(fid)
    if not rec or not rec.get("at"):
        return None
    pts = sorted((int(k), v) for k, v in rec["at"].items())
    if weight <= pts[0][0]:
        return pts[0][1]
    if weight >= pts[-1][0]:
        return pts[-1][1]
    for (w0, m0), (w1, m1) in zip(pts, pts[1:]):
        if w0 <= weight <= w1:
            t = (weight - w0) / (w1 - w0)
            out = {}
            for k in m0:
                if isinstance(m0.get(k), (int, float)) and isinstance(m1.get(k), (int, float)):
                    out[k] = round(m0[k] + (m1[k] - m0[k]) * t, 4)
            return out
    return pts[-1][1]


OPEN_MARKS = ("open font license", "openfontlicense", "scripts.sil.org/ofl", "sil.org", "apache license",
              "apache.org/licenses", "ubuntu font licence")


def classify_from_facts(ft: dict) -> dict | None:
    """Licence status from what the font file says about itself (name table), for fonts the bank
    does not know. A file that names a foundry or an EULA and no open licence is commercial."""
    blob = " ".join(str(ft.get(k) or "") for k in ("licence_text", "licence_url", "copyright")).lower()
    fam = ft.get("family") or "?"
    if any(m in blob for m in OPEN_MARKS):
        return {"query": fam, "status": "open-not-in-bank", "family": fam, "licence_url": ft.get("licence_url"),
                "note": "the file declares an open licence but the family is not in the bank. If it has Hebrew, "
                        "add it (references/tools-and-models.md, 'Adding a font to the bank')."}
    if ft.get("manufacturer") or ft.get("licence_url") or ft.get("licence_text") or ft.get("vendor_url"):
        return {"query": fam, "status": "needs-licence", "family": fam,
                "foundry": ft.get("manufacturer") or ft.get("designer") or ft.get("vendor_id"),
                "url": ft.get("licence_url") or ft.get("vendor_url"),
                "basis": "the font file's own name table (foundry / licence fields)",
                "licence_text": (ft.get("licence_text") or "")[:160] or None, "substitutes": [],
                "next": "read the foundry's terms before use; run match-spec to rank legal substitutes"}
    return None


def resolve(name: str, facts: dict | None = None) -> dict:
    """Licence status of a font name found in a reference. `facts` = fontmetrics.facts() of the
    actual file, when one was read: it upgrades an unknown name to a real answer."""
    r = _resolve_name(name)
    if r["status"] == "unknown" and facts:
        return classify_from_facts(facts) or r
    return r


def _resolve_name(name: str) -> dict:
    bank = load_bank()
    key = norm(name)
    for e in bank["open"]:
        if key in {norm(e["family"]), norm(e["id"]), *(norm(a) for a in e.get("aliases", []))}:
            return {"query": name, "status": "usable", "id": e["id"], "family": e["family"],
                    "licence": e.get("licence", "OFL-1.1"), "note": "open licence, in the bank"}
    for e in bank.get("commercial", []):
        if key in {norm(e["family"]), *(norm(a) for a in e.get("aliases", []))} or \
                any(key.startswith(norm(a)) and len(norm(a)) >= 4 for a in [e["family"], *e.get("aliases", [])]):
            return {"query": name, "status": "needs-licence", "family": e["family"], "foundry": e.get("foundry"),
                    "url": e.get("url"), "substitutes": e.get("substitutes", []), "note": e.get("note")}
    for e in bank.get("system", []):
        if key in {norm(e["family"]), *(norm(a) for a in e.get("aliases", []))}:
            return {"query": name, "status": "system-font", "family": e["family"], "note": e.get("note"),
                    "substitutes": e.get("substitutes", [])}
    for e in bank.get("vendor_patterns", []):
        if re.search(e["pattern"], key):
            return {"query": name, "status": "needs-licence", "family": name, "foundry": e["foundry"], "url": e.get("url"),
                    "basis": e.get("basis"), "note": e.get("note"), "substitutes": [],
                    "next": "run match-crop on a crop of this font to rank legal substitutes"}
    if key in {norm(n) for n in bank.get("latin_only_open", [])}:
        return {"query": name, "status": "usable-latin-only", "family": name,
                "note": "open licence but no Hebrew glyphs: Hebrew text falls through to the next font in the stack. "
                        "Pair it with a bank family for Hebrew, or replace it with a bank family that has its own Latin."}
    return {"query": name, "status": "unknown",
            "note": "not in the bank; identify the foundry (inspect-font on the file/URL) before using it"}
