// type-foundry web probe. Run inside the loaded page (browser javascript tool, DevTools console,
// or playwright page.evaluate). Read-only: it changes nothing on the page and sends nothing anywhere.
// Returns a JSON string; save it to a file and run:  python tf.py web-spec probe.json
(() => {
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && cs.visibility !== 'hidden' && cs.display !== 'none' && +cs.opacity > 0.05;
  };
  const ownText = (el) => Array.from(el.childNodes).filter((n) => n.nodeType === 3)
    .map((n) => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
  const px = (v) => (v && v.endsWith('px') ? parseFloat(v) : null);
  const groups = new Map();
  const all = document.querySelectorAll('h1,h2,h3,h4,h5,h6,p,li,a,button,span,div,label,input,textarea,small,strong,b,em,blockquote,td,th,figcaption');
  let scanned = 0;
  for (const el of all) {
    if (scanned > 6000) break;
    const text = el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' ? (el.placeholder || el.value || '') : ownText(el);
    if (text.length < 2 || !visible(el)) continue;
    scanned++;
    const cs = getComputedStyle(el);
    const size = px(cs.fontSize);
    const lh = px(cs.lineHeight);
    const ls = px(cs.letterSpacing);
    const key = [cs.fontFamily, cs.fontWeight, cs.fontSize, cs.lineHeight, cs.letterSpacing, cs.color, cs.textTransform].join('|');
    let g = groups.get(key);
    if (!g) {
      g = {
        key,
        family_stack: cs.fontFamily, weight: +cs.fontWeight || cs.fontWeight, size_px: size,
        line_height_ratio: lh && size ? +(lh / size).toFixed(3) : null,
        letter_spacing_em: ls != null && size ? +(ls / size).toFixed(4) : 0,
        color: cs.color, text_transform: cs.textTransform, font_stretch: cs.fontStretch,
        variation_settings: cs.fontVariationSettings, feature_settings: cs.fontFeatureSettings,
        direction: cs.direction, tags: {}, chars: 0, count: 0, samples: [], max_width_px: 0, selector: null,
      };
      groups.set(key, g);
    }
    g.count++; g.chars += text.length;
    g.tags[el.tagName.toLowerCase()] = (g.tags[el.tagName.toLowerCase()] || 0) + 1;
    const w = el.getBoundingClientRect().width;
    if (w > g.max_width_px) g.max_width_px = Math.round(w);
    if (g.samples.length < 3 && text.length >= 4) g.samples.push(text.slice(0, 90));
    if (!g.selector && text.length >= 6) {
      g.selector = el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') +
        (typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '');
    }
  }
  const styles = Array.from(groups.values()).sort((a, b) => b.chars - a.chars).slice(0, 40);

  const faces = [];
  try {
    document.fonts.forEach((f) => faces.push({
      family: f.family.replace(/["']/g, ''), weight: f.weight, style: f.style, stretch: f.stretch,
      status: f.status, unicode_range: (f.unicodeRange || '').slice(0, 120),
    }));
  } catch (e) { /* older browsers */ }

  const rules = []; const blocked_sheets = []; const sheet_hrefs = [];
  for (const sh of Array.from(document.styleSheets)) {
    if (sh.href) sheet_hrefs.push(sh.href);
    let cssRules;
    try { cssRules = sh.cssRules; } catch (e) { if (sh.href) blocked_sheets.push(sh.href); continue; }
    const walk = (list) => {
      for (const r of Array.from(list || [])) {
        if (r.type === 5 || (r.constructor && r.constructor.name === 'CSSFontFaceRule')) {
          const s = r.style;
          rules.push({
            family: (s.getPropertyValue('font-family') || '').replace(/["']/g, '').trim(),
            weight: s.getPropertyValue('font-weight'), style: s.getPropertyValue('font-style'),
            display: s.getPropertyValue('font-display'), unicode_range: (s.getPropertyValue('unicode-range') || '').slice(0, 120),
            src: (s.getPropertyValue('src') || '').slice(0, 600), sheet: sh.href || 'inline',
            size_adjust: s.getPropertyValue('size-adjust') || null,
          });
        } else if (r.cssRules) { walk(r.cssRules); }
      }
    };
    walk(cssRules);
  }
  const font_files = performance.getEntriesByType('resource')
    .filter((r) => /\.(woff2?|ttf|otf|eot)(\?|#|$)/i.test(r.name) || r.initiatorType === 'font')
    .map((r) => ({ url: r.name, bytes: r.transferSize || r.encodedBodySize || null }));
  const hosts = (sheet_hrefs.concat(font_files.map((f) => f.url))).join(' ');
  const providers = [];
  if (/fonts\.googleapis\.com|fonts\.gstatic\.com/.test(hosts)) providers.push('google-fonts-cdn');
  if (/use\.typekit\.net|p\.typekit\.net/.test(hosts)) providers.push('adobe-fonts');
  if (/fontsource|cdn\.jsdelivr\.net\/fontsource/.test(hosts)) providers.push('fontsource');
  if (/fast\.fonts\.net|cloud\.typography\.com/.test(hosts)) providers.push('monotype/hoefler-cloud');

  const body = getComputedStyle(document.body);
  return JSON.stringify({
    url: location.href, title: document.title, lang: document.documentElement.lang, dir: document.documentElement.dir || body.direction,
    viewport: { w: innerWidth, h: innerHeight, dpr: devicePixelRatio },
    body: { family_stack: body.fontFamily, size_px: px(body.fontSize), color: body.color, background: body.backgroundColor },
    styles, faces_loaded: faces, font_face_rules: rules.slice(0, 80), font_files, providers, blocked_sheets,
  });
})();
