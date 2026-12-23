/* Hive caste iconography: inline stroke SVGs on a 24x24 grid that draw in currentColor.
 *
 *   HiveUI.icons.caste(kind, opts)  -> Zerg caste / structure icon (harness names map to castes)
 *   HiveUI.icons.glyph(name, opts)  -> utility glyph (signal, pr, log, kill, ...)
 *   HiveUI.icons.label(kind)        -> plain-text display label; callers must escape it
 *
 * opts: size (px), title (tooltip + accessible name; '' marks the icon decorative),
 *       class / cls (extra class tokens), x / y (to position the icon inside another <svg>).
 * Caste icons get a title from label(kind) by default; glyphs are decorative unless given one.
 */
(function () {
  'use strict';
  const HiveUI = (window.HiveUI = window.HiveUI || {});
  const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

  // The host page defines HiveHost before loading this script; icons are built at render time.
  const esc = s => window.HiveHost.esc(s);

  const dot = (cx, cy, r) => `<circle cx="${cx}" cy="${cy}" r="${r}" fill="currentColor" stroke="none"/>`;

  const CASTES = {
    // Brain mass split by a fissure, one almond eye.
    overmind:
      '<path d="M12 3.6c-2.1 0-3.6 1.1-4 2.6C5.7 6.4 4 8.1 4 10.3c0 .9.3 1.7.8 2.4-.5.7-.8 1.5-.8 2.4 0 2.2 1.8 3.9 4 3.9.8 1.3 2.3 2.1 4 2.1s3.2-.8 4-2.1c2.2 0 4-1.7 4-3.9 0-.9-.3-1.7-.8-2.4.5-.7.8-1.5.8-2.4 0-2.2-1.7-3.9-4-4.1-.4-1.5-1.9-2.6-4-2.6z"/>'
      + '<path d="M12 3.6v5.2M12 15.2v5.9"/>'
      + '<path d="M8.6 12c1-1.3 2.1-1.9 3.4-1.9s2.4.6 3.4 1.9c-1 1.3-2.1 1.9-3.4 1.9S9.6 13.3 8.6 12z"/>'
      + dot(12, 12, 1.1),
    // Floating carapace sac with hanging tendrils.
    overlord:
      '<path d="M5 11a7 6.5 0 0 1 14 0c0 1.7-1.2 2.9-3 3.3H8c-1.8-.4-3-1.6-3-3.3z"/>'
      + '<path d="M8 7.4c2.5-1.2 5.5-1.2 8 0"/>'
      + '<path d="M8.6 14.3c-.5 2.1.3 3.6-.7 5.7M12 14.3v6.2M15.4 14.3c.5 2.1-.3 3.6.7 5.7"/>'
      + dot(9.6, 10.4, 0.95) + dot(14.4, 10.4, 0.95),
    // Spined mound with a maw, rooted in creep.
    hatchery:
      '<path d="M2.5 20h19"/>'
      + '<path d="M4.5 20c.3-5.9 3.5-9.6 7.5-9.6s7.2 3.7 7.5 9.6"/>'
      + '<path d="M9.4 20c0-2.1 1.1-3.5 2.6-3.5s2.6 1.4 2.6 3.5"/>'
      + '<path d="M7.6 12.2 6.2 7.3M12 10.4V4.6M16.4 12.2l1.4-4.9"/>',
    // Drone (Claude): beetle harvester, pincers clasping a mineral shard.
    claude:
      '<ellipse cx="12" cy="14.6" rx="4.6" ry="5.5"/><circle cx="12" cy="7.1" r="2"/>'
      + '<path d="M12 12v8.1M10.6 5.6C8.6 5 8 3.2 9.4 1.8M13.4 5.6c2-.6 2.6-2.4 1.2-3.8"/>'
      + '<path d="M7.6 12.1 5 10.7M7.4 15H4.6M7.8 17.8l-2.6 1.6M16.4 12.1l2.6-1.4M16.6 15h2.8M16.2 17.8l2.6 1.6"/>'
      + '<path d="M12 .9l.9 1.2-.9 1.3-.9-1.3z" fill="currentColor"/>',
    // Hydralisk (Codex): cobra hood fringed with a spine crest.
    codex:
      '<path d="M12 16.2c-3.6-.9-6.6-3.5-6.6-7.6C5.4 5.8 8.3 3.8 12 3.8s6.6 2 6.6 4.8c0 4.1-3 6.7-6.6 7.6z"/>'
      + '<path d="M5.7 7 3.2 5.4M7.7 4.9 6.9 2.5M16.3 4.9l.8-2.4M18.3 7l2.5-1.6"/>'
      + '<path d="M9.3 9 11 10M14.7 9 13 10M10.5 12.7c1 .7 2 .7 3 0"/>'
      + '<path d="M12 16.2c0 2.2-2.6 2.7-2.6 5"/>',
    // Zergling (Gemini): wedge skull with swept scythe horns.
    gemini:
      '<path d="M8 9.6c1.2-1 2.5-1.5 4-1.5s2.8.5 4 1.5L12 20.5z"/>'
      + '<path d="M8.4 9.3C6.9 6.6 5 5 2.6 4.3c1.2 1.7 1.9 3.6 2.1 5.8"/>'
      + '<path d="M15.6 9.3c1.5-2.7 3.4-4.3 5.8-5-1.2 1.7-1.9 3.6-2.1 5.8"/>'
      + '<path d="M10.2 8.4 9.4 5M13.8 8.4l.8-3.4M9.7 11.4l1.5.9M14.3 11.4l-1.5.9"/>',
    // Queen: spiked crown over a tapering body with scythe arms.
    queen:
      '<path d="M6.8 9 8.2 3.8l2.2 3.4L12 2.8l1.6 4.4 2.2-3.4L17.2 9"/>'
      + '<path d="M6.8 9c1.4 1 3.1 1.5 5.2 1.5s3.8-.5 5.2-1.5"/>'
      + '<path d="M9.2 10.3c-.7 3.5-.3 6.8 1.3 10.2h3c1.6-3.4 2-6.7 1.3-10.2"/>'
      + '<path d="M9.4 13.2c-2 .2-3.6 1.2-4.6 3M14.6 13.2c2 .2 3.6 1.2 4.6 3"/>'
      + dot(12, 14, 1),
    // Defiler: segmented crawler trailing a dark-swarm cloud.
    defiler:
      '<circle cx="9.2" cy="5.6" r="1.4"/><circle cx="10.7" cy="9.3" r="1.8"/>'
      + '<circle cx="13.3" cy="13.2" r="2.2"/><circle cx="17.6" cy="17" r="2.7"/>'
      + '<path d="M19.5 18.9l1.5 1.6M18.3 19.6l.3 1.9M11.8 14.8l-1.7 2.2M13.6 15.4l.2 2.4M9 10l-1.9 1.2"/>'
      + dot(4.6, 13, 0.8) + dot(6.4, 16.4, 0.8) + dot(3.8, 18.6, 0.8) + dot(7.6, 20.2, 0.7),
    // Evolution Chamber: double bio-helix.
    evo:
      '<path d="M8 3c0 4.5 8 4.5 8 9s-8 4.5-8 9"/>'
      + '<path d="M16 3c0 4.5-8 4.5-8 9s8 4.5 8 9"/>'
      + '<path d="M9.3 5.7h5.4M8 12h8M9.3 18.3h5.4"/>',
    // Creep Tumor: spiked bulb with an eye, veins spreading into creep.
    creep:
      '<circle cx="12" cy="10.5" r="4.2"/>'
      + '<path d="M12 6.3V3.8M8.9 7.6 7.4 5.6M15.1 7.6l1.5-2"/>'
      + '<path d="M3 19.5c2.6-1.3 5.4-1.8 9-1.8s6.4.5 9 1.8"/>'
      + '<path d="M9.5 14 6.7 18.2M14.5 14l2.8 4.2M12 14.7v3"/>'
      + dot(12, 10.5, 1.4),
    // Supply Cocoon: banded egg sac.
    cocoon:
      '<path d="M12 3.5c3.1 0 5 3.7 5 8.6s-1.9 8.4-5 8.4-5-3.5-5-8.4 1.9-8.6 5-8.6z"/>'
      + '<path d="M7.4 9.2c3 1.5 6.2 1.5 9.2 0M7.2 14.2c3.1 1.6 6.5 1.6 9.6 0"/>'
      + '<path d="M12 3.5V1.8"/>',
    // Larva: humped grub (also the fallback for unknown or unassigned kinds).
    unknown:
      '<path d="M3.5 18c0-2.2 1.6-4 3.6-4 .4-2.6 2.6-4.6 5.2-4.6.6-2.4 2.8-4.2 5.3-4.2 3 0 4.9 2.5 4.9 5.6 0 3.2-1.4 7.2-4 7.2z"/>'
      + '<path d="M7 18v2M11 18v2M15 18v2M19.6 5.6 21 3.4"/>'
      + dot(19.2, 9.6, 1),
  };

  const LABELS = {
    overmind: 'Overmind',
    overlord: 'Overlord',
    hatchery: 'Hatchery',
    claude: 'Drone · Claude',
    codex: 'Hydralisk · Codex',
    gemini: 'Zergling · Gemini',
    queen: 'Queen',
    defiler: 'Defiler',
    evo: 'Evolution Chamber',
    creep: 'Creep Tumor',
    cocoon: 'Supply Cocoon',
    unknown: 'Larva',
  };

  // Role, structure, and report-kind names that map onto a caste.
  const ALIASES = {
    drone: 'claude',
    hydralisk: 'codex',
    zergling: 'gemini',
    larva: 'unknown',
    evolution: 'evo',
    evolution_chamber: 'evo',
    decision: 'evo',
    tumor: 'creep',
    creep_tumor: 'creep',
    supply: 'cocoon',
    hourly: 'overlord',
    meta_2h: 'overlord',
    queen_patrol: 'queen',
    daily_sweep: 'defiler',
  };

  const GLYPHS = {
    signal:
      dot(12, 12, 1.6)
      + '<path d="M8.5 8.5a5 5 0 0 0 0 7M15.5 8.5a5 5 0 0 1 0 7M5.6 5.6a9 9 0 0 0 0 12.8M18.4 5.6a9 9 0 0 1 0 12.8"/>',
    report:
      '<path d="M6 3.5h8.5L18 7v13.5H6z"/><path d="M14.5 3.5V7H18M9 11.5h6M9 14.5h6M9 17.5h3.5"/>',
    pr:
      '<circle cx="6" cy="6" r="2.2"/><circle cx="6" cy="18" r="2.2"/><circle cx="18" cy="18" r="2.2"/>'
      + '<path d="M6 8.2v7.6M18 15.8V9.5a3 3 0 0 0-3-3h-3.2M13.8 4.5l-2 2 2 2"/>',
    log:
      '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M7.5 9.5 10 12l-2.5 2.5M12 15h4.5"/>',
    kill:
      '<circle cx="12" cy="12" r="8.5"/><path d="M8.8 8.8l6.4 6.4M15.2 8.8l-6.4 6.4"/>',
    copy:
      '<rect x="8.5" y="8.5" width="11" height="11" rx="2"/>'
      + '<path d="M15.5 8.5V6A1.5 1.5 0 0 0 14 4.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h2.5"/>',
    promote:
      '<path d="M7 12.5l5-5 5 5M7 18l5-5 5 5"/>',
    chevron:
      '<path d="M6.5 9.5 12 15l5.5-5.5"/>',
    pulse:
      '<path d="M3 12h4l2-5 3.5 10 2.5-7 1.5 2H21"/>',
    skull:
      '<path d="M12 3.5c-4.1 0-7.5 3-7.5 7 0 2.3 1.1 4 3 5V18c0 .8.7 1.5 1.5 1.5h6c.8 0 1.5-.7 1.5-1.5v-2.5c1.9-1 3-2.7 3-5 0-4-3.4-7-7.5-7z"/>'
      + '<path d="M10.5 19.5v-2.2M13.5 19.5v-2.2M11.3 15.2 12 13.8l.7 1.4"/>'
      + dot(9.2, 11, 1.6) + dot(14.8, 11, 1.6),
    check:
      '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    inspect:
      '<circle cx="10.5" cy="10.5" r="6"/><path d="M15 15l5.5 5.5"/>' + dot(10.5, 10.5, 1.8),
    raw:
      '<path d="M8.5 4.5c-2 0-2.5 1-2.5 2.5v2.2c0 1.3-.8 2.3-2 2.8 1.2.5 2 1.5 2 2.8V17c0 1.5.5 2.5 2.5 2.5"/>'
      + '<path d="M15.5 4.5c2 0 2.5 1 2.5 2.5v2.2c0 1.3.8 2.3 2 2.8-1.2.5-2 1.5-2 2.8V17c0 1.5-.5 2.5-2.5 2.5"/>',
    topology:
      '<circle cx="5.5" cy="12" r="2.2"/><circle cx="18.5" cy="5.5" r="2.2"/><circle cx="18.5" cy="18.5" r="2.2"/>'
      + '<path d="M7.6 11.2c3.5-1 5.5-3.3 8.8-5M7.6 12.8c3.5 1 5.5 3.3 8.8 5"/>',
    close:
      '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
  };
  const DOT = dot(12, 12, 3);

  function key(v) {
    return String(v ?? '').trim().toLowerCase();
  }

  function resolve(kind) {
    const k = key(kind);
    if (has(CASTES, k)) return k;
    if (has(ALIASES, k)) return ALIASES[k];
    return 'unknown';
  }

  // Class tokens reach an attribute, so keep only [A-Za-z0-9_-].
  function tokens(...parts) {
    return parts
      .flatMap(p => String(p ?? '').split(/\s+/))
      .map(t => t.replace(/[^A-Za-z0-9_-]/g, ''))
      .filter(Boolean)
      .join(' ');
  }

  function coord(name, v) {
    if (v === undefined || v === null || v === '') return '';
    const n = Number(v);
    return Number.isFinite(n) ? ` ${name}="${n}"` : '';
  }

  function svg(body, o, cls, defSize, defTitle) {
    const n = Number(o.size);
    const size = Number.isFinite(n) && n > 0 ? n : defSize;
    const title = o.title === undefined || o.title === null ? defTitle : String(o.title);
    const a11y = title ? ` role="img"><title>${esc(title)}</title>` : ' aria-hidden="true" focusable="false">';
    return `<svg class="${tokens('z-ico', cls, o.class, o.cls)}" width="${size}" height="${size}"${coord('x', o.x)}${coord('y', o.y)}`
      + ` viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"`
      + `${a11y}${body}</svg>`;
  }

  function caste(kind, opts) {
    const k = resolve(kind);
    return svg(CASTES[k], opts || {}, `z-caste z-caste-${k}`, 16, label(kind));
  }

  function glyph(name, opts) {
    const k = key(name);
    const known = has(GLYPHS, k);
    return svg(known ? GLYPHS[k] : DOT, opts || {}, `z-glyph z-glyph-${known ? k : 'dot'}`, 14, '');
  }

  // Plain text: escape before inserting into HTML.
  function label(kind) {
    const raw = String(kind ?? '').trim();
    const k = key(raw);
    if (!k) return LABELS.unknown;
    if (has(LABELS, k)) return LABELS[k];
    if (has(ALIASES, k)) return LABELS[ALIASES[k]];
    return `${LABELS.unknown} · ${raw.slice(0, 40)}`;
  }

  HiveUI.icons = { caste, glyph, label };
})();
