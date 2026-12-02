"""Load a live page in a real browser, run the probe, and screenshot one text sample per style.
Uses the Edge or Chrome already installed on the computer (no browser download)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from . import bank as bk


def _playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[type-foundry] installing playwright (python package only)", file=sys.stderr)
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "playwright"])
        from playwright.sync_api import sync_playwright
    return sync_playwright


def shots(kit_dir: str) -> list[str]:
    """Screenshots of a kit's specimen.html at desktop and phone width, for visual review."""
    kit = Path(kit_dir).resolve()
    out = []
    with _playwright()() as p:
        browser = None
        for ch in ("msedge", "chrome", None):
            try:
                browser = p.chromium.launch(channel=ch, headless=True) if ch else p.chromium.launch(headless=True)
                break
            except Exception:
                continue
        if browser is None:
            raise SystemExit("no usable browser; open specimen.html manually")
        for tag, vp, dsf in (("desktop", {"width": 1280, "height": 900}, 1), ("mobile", {"width": 390, "height": 844}, 2)):
            page = browser.new_context(viewport=vp, device_scale_factor=dsf, is_mobile=tag == "mobile").new_page()
            page.goto((kit / "specimen.html").as_uri())
            page.evaluate("document.fonts.ready")
            page.wait_for_timeout(400)
            loaded = page.evaluate("Array.from(document.fonts).filter(f => f.status === 'loaded').map(f => f.family + ' ' + f.weight)")
            fn = kit / f"specimen-{tag}.png"
            page.screenshot(path=str(fn), full_page=True)
            out.append(f"{fn} | web fonts loaded: {loaded}")
        browser.close()
    return out


def probe(url: str, out_dir: str, mobile: bool = False, max_crops: int = 14) -> dict:
    out = Path(out_dir)
    tag = "mobile" if mobile else "desktop"
    (out / f"crops-{tag}").mkdir(parents=True, exist_ok=True)
    js_probe = (bk.SKILL / "assets" / "web_probe.js").read_text(encoding="utf-8")
    js_samples = (bk.SKILL / "assets" / "web_samples.js").read_text(encoding="utf-8")
    with _playwright()() as p:
        browser, used, err = None, None, None
        for ch in ("msedge", "chrome", None):
            try:
                browser = p.chromium.launch(channel=ch, headless=True) if ch else p.chromium.launch(headless=True)
                used = ch or "bundled chromium"
                break
            except Exception as e:
                err = e
        if browser is None:
            raise SystemExit(f"no usable browser (Edge/Chrome/Chromium): {str(err)[:200]}\n"
                             "Fallback: open the page in any browser tool, run assets/web_probe.js, save the JSON.")
        ctx = browser.new_context(
            viewport={"width": 390, "height": 844} if mobile else {"width": 1440, "height": 900},
            device_scale_factor=3 if mobile else 2, is_mobile=mobile, has_touch=mobile, locale="he-IL")
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="networkidle", timeout=45000)
        except Exception:
            page.goto(url, wait_until="load", timeout=45000)
        page.wait_for_timeout(1200)
        # scroll through once so lazy sections and their fonts load, then return to the top
        page.evaluate("async () => { const h = document.documentElement.scrollHeight; for (let y = 0; y < h; y += 700) "
                      "{ scrollTo(0, y); await new Promise(r => setTimeout(r, 120)); } scrollTo(0, 0); "
                      "await document.fonts.ready; }")
        page.wait_for_timeout(600)
        raw = page.evaluate(js_probe)
        probe_file = out / f"probe-{tag}.json"
        probe_file.write_text(raw, encoding="utf-8")
        page.screenshot(path=str(out / f"page-{tag}.png"))
        # freeze carousels and animations so each crop shows exactly the text that was recorded
        page.add_style_tag(content="*,*::before,*::after{animation-play-state:paused!important;"
                                   "transition:none!important;scroll-behavior:auto!important}")
        page.evaluate("() => { let id = setTimeout(() => {}, 0); while (id--) { clearTimeout(id); clearInterval(id); } }")
        page.wait_for_timeout(350)
        samples = json.loads(page.evaluate(js_samples))
        data = json.loads(raw)
        chars = {s["key"]: s["chars"] * (1 + (s.get("size_px") or 0) / 24) for s in data.get("styles", [])}
        samples = sorted((s for s in samples if s["key"] in chars and s["hebrew"] >= 4),
                         key=lambda s: -chars[s["key"]])[:max_crops]
        kept = []
        for i, s in enumerate(samples):
            pad = max(2, s["size_px"] * 0.25)
            clip = {"x": max(0, s["x"] - pad), "y": max(0, s["y"] - pad),
                    "width": s["w"] + 2 * pad, "height": s["h"] + 2 * pad}
            fn = out / f"crops-{tag}" / f"style{i + 1}_{int(s['size_px'])}px.png"
            try:
                page.screenshot(path=str(fn), clip=clip, full_page=True)
                kept.append({"key": s["key"], "crop": str(fn), "crop_text": s["text"]})
            except Exception as e:
                kept.append({"key": s["key"], "error": str(e)[:100]})
        (out / f"samples-{tag}.json").write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")
        browser.close()
    return {"browser": used, "probe": str(probe_file), "samples": str(out / f"samples-{tag}.json"),
            "screenshot": str(out / f"page-{tag}.png"), "styles": len(data.get("styles", [])),
            "crops": sum(1 for k in kept if k.get("crop")), "crop_errors": sum(1 for k in kept if k.get("error"))}
