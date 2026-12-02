#!/usr/bin/env python3
"""type-foundry CLI.

Run with any Python 3.10+:  python tf.py <command> ...
On first use it creates a private virtual environment (outside the shared skill
library) and re-launches itself inside it, so the skill folder never holds a venv.

Commands
  doctor                        environment + bank status
  bank-sync [ids...]            download open-licence bank fonts to the local cache and measure them
  bank-list [--role R]          bank families with measured facts
  resolve "Font Name" ...       licence status of a font name
  probe-web URL --out DIR       measure a live page in the installed Edge/Chrome (--mobile for phone)
  inspect-pdf FILE --out DIR    fonts + measured type spec + crops from a PDF
  render-pdf FILE --page N --out P.png     render a page (outlined / image-only PDFs)
  crop IMG --box x0,y0,x1,y1 --out C.png   cut a one-line text crop out of an image
  inspect-font FILE|URL         facts and metrics of one font (URLs are read in memory only)
  web-spec PROBE.json           normalise JSON returned by assets/web_probe.js (manual browser route)
  match-spec SPEC.json          match the main styles of a measured spec against the bank
  match-crop IMG --text "..."   rank bank fonts against one crop (solves weight and width)
  match-font FILE|URL           rank bank fonts against a font file by measured proportions
  forge-fit CROP --text "..."   solve forge settings that bring an open base close to a reference crop
  forge RECIPE.json             build a new family from an open base and save it to the font library
                                (--preview DIR builds without saving; --replace rebuilds an entry)
  forge-proof SLUG --crop C --text T --out P.png   reference crop above the forged family, for judging by eye
  lib-list | lib-show SLUG      the font library: forged families, their usage and provenance
  lib-sheet --out P.png         one image of every library family, for choosing by eye
  build-kit KIT.json --out DIR  build the font kit (families: bank ids, or "lib:<slug>" from the library)
  check-kit DIR                 validate a built kit
  shot-specimen DIR             screenshots of the kit specimen (desktop + phone)
  print-check FILE.pdf          print preflight: all fonts embedded, no Type 3
  selftest                      known-answer test of the whole pipeline (run after install or changes)
"""
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEPS = ["fonttools", "brotli", "pymupdf", "pillow", "numpy", "python-bidi", "skia-pathops"]
IMPORTS = "import fontTools, brotli, fitz, PIL, numpy, bidi, pathops"


def home_dir() -> Path:
    base = os.environ.get("TYPE_FOUNDRY_HOME")
    if base:
        return Path(base)
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "type-foundry"
    return Path.home() / ".cache" / "type-foundry"


def venv_python() -> Path:
    v = home_dir() / "venv"
    return v / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _deps_ok(py: str) -> bool:
    return subprocess.call([py, "-c", IMPORTS], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0


def ensure_env() -> None:
    try:
        exec(IMPORTS, {})
        return
    except ImportError:
        pass
    py = venv_python()
    if not py.exists():
        print(f"[type-foundry] creating environment at {py.parent.parent}", file=sys.stderr)
        py.parent.parent.parent.mkdir(parents=True, exist_ok=True)
        subprocess.check_call([sys.executable, "-m", "venv", str(py.parent.parent)])
    if not _deps_ok(str(py)):
        print("[type-foundry] installing: " + " ".join(DEPS), file=sys.stderr)
        subprocess.check_call([str(py), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *DEPS])
    if Path(sys.executable).resolve() == py.resolve():
        raise SystemExit("[type-foundry] dependencies still missing inside the environment; run pip manually")
    env = dict(os.environ, PYTHONUTF8="1")
    raise SystemExit(subprocess.call([str(py), str(Path(__file__).resolve()), *sys.argv[1:]], env=env))


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help", "help"):
        print(__doc__)
        return
    ensure_env()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    sys.path.insert(0, str(HERE))
    from tflib import cli
    cli.run(sys.argv[1:])


if __name__ == "__main__":
    main()
