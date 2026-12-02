// type-foundry: one clean single-line text sample per computed style, with page coordinates,
// so the caller can screenshot it for match-crop. Read-only. Used by `tf.py probe-web`.
(() => {
  const heb = /[֐-׿]/g;
  const best = new Map();
  const all = document.querySelectorAll('h1,h2,h3,h4,h5,h6,p,li,a,button,span,div,label,small,strong,b,td,th,figcaption');
  for (const el of all) {
    const text = Array.from(el.childNodes).filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
    if (text.length < 5 || text.length > 42) continue;
    if (el.children.length > 0) continue;                       // the crop must contain exactly this text
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none' || +cs.opacity < 0.9) continue;
    const size = parseFloat(cs.fontSize);
    const range = document.createRange(); range.selectNodeContents(el);
    const rects = Array.from(range.getClientRects()).filter((r) => r.width > 1);
    if (rects.length !== 1) continue;                           // single line only
    const r = rects[0];
    if (r.height > size * 2.2 || r.width < size * 2) continue;
    const key = [cs.fontFamily, cs.fontWeight, cs.fontSize, cs.lineHeight, cs.letterSpacing, cs.color, cs.textTransform].join('|');
    const h = (text.match(heb) || []).length;
    const score = h * 2 + text.length + (cs.textShadow === 'none' ? 6 : 0);
    const cur = best.get(key);
    if (!cur || score > cur.score) {
      best.set(key, { key, text, score, hebrew: h, x: r.left + scrollX, y: r.top + scrollY, w: r.width, h: r.height, size_px: size });
    }
  }
  return JSON.stringify(Array.from(best.values()));
})();
