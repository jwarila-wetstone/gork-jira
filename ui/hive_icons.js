(function () {
  const HiveUI = (window.HiveUI = window.HiveUI || {});

  const LABELS = {
    claude: 'Drone · Claude',
    codex: 'Hydralisk · Codex',
    gemini: 'Zergling · Gemini',
    overlord: 'Overlord',
    overmind: 'Overmind',
    queen: 'Queen',
    defiler: 'Defiler',
    hatchery: 'Hatchery',
    evo: 'Evolution Chamber',
    creep: 'Creep Tumor',
    cocoon: 'Supply Cocoon',
  };

  function svgWrap(body, size, cls, title) {
    const s = size || 16;
    const t = title ? `<title>${window.HiveHost.esc(title)}</title>` : '';
    return `<svg class="z-ico ${cls || ''}" width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="${title ? 'false' : 'true'}">${t}${body}</svg>`;
  }

  function caste(kind, opts) {
    const o = opts || {};
    const k = String(kind || 'unknown').toLowerCase();
    const s = o.size || 15;
    const title = o.title !== undefined ? o.title : (LABELS[k] || k);
    return svgWrap('<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3" fill="currentColor"/>', s, `z-caste-${k}`, title);
  }

  function glyph(name, opts) {
    const o = opts || {};
    const s = o.size || 14;
    return svgWrap('<circle cx="12" cy="12" r="6"/>', s, `z-glyph-${name || 'dot'}`, o.title || '');
  }

  function label(kind) {
    const k = String(kind || '').toLowerCase();
    return LABELS[k] || (kind ? String(kind) : 'Larva');
  }

  HiveUI.icons = { caste, glyph, label };
})();
