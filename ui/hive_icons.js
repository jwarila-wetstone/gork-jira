/* Hive iconography: the real StarCraft II: Heart of the Swarm unit, structure, and ability icons
 * (served from /static/hive/sc2_*), animated 3D unit portraits, and a few crisp vector UI glyphs.
 *
 *   HiveUI.icons.caste(kind, opts)     -> <img> HotS unit / structure icon (harness names map to castes)
 *   HiveUI.icons.casteUrl(kind)        -> static URL of that icon
 *   HiveUI.icons.portrait(kind, opts)  -> animated 3D unit portrait in a .z-portrait-box carapace frame
 *   HiveUI.icons.portraitUrl(kind)     -> static URL of that portrait GIF
 *   HiveUI.icons.glyph(name, opts)     -> HotS ability icon (inspect, kill, promote, ...) or vector UI glyph
 *   HiveUI.icons.label(kind)           -> plain-text display label; callers must escape it
 *
 * Reduced motion: CSS cannot stop a GIF, so while prefers-reduced-motion is on every animated asset
 * (portraits, cocoon, supply, creep) resolves to a static HotS PNG here, at the URL source. Callers that
 * cache markup re-render through HiveUI.motion.onChange(fn). HiveUI.motion = { reduced(), onChange(fn) }.
 *
 * opts: size (px; a bare number works too), width / height (override size), title (tooltip +
 *       accessible name; '' marks the icon decorative), class / cls (extra class tokens),
 *       x / y (position the icon inside another <svg>: renders an SVG <image> / <svg> instead of <img>).
 * Caste icons and portraits get a title from label(kind) by default; glyphs are decorative unless given one.
 * Every lookup goes through hasOwnProperty, so prototype keys ('constructor', '__proto__', ...) fall back
 * to the Larva instead of reaching Object.prototype.
 */
(function () {
  'use strict';
  const HiveUI = (window.HiveUI = window.HiveUI || {});
  const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

  // The host page defines HiveHost before loading this script; icons are built at render time.
  const esc = s => window.HiveHost.esc(s);

  const BASE = '/static/hive/';

  // Official HotS unit / structure icons (76x76 or 62x62 on black).
  const CASTE_FILES = {
    overmind: 'sc2_hive.png',
    overlord: 'sc2_overlord.png',
    hatchery: 'sc2_hatchery.png',
    pool: 'sc2_pool.png',
    claude: 'sc2_drone.png',
    codex: 'sc2_hydralisk.png',
    gemini: 'sc2_zergling.png',
    queen: 'sc2_queen.png',
    defiler: 'sc2_viper.png',
    infestor: 'sc2_infestor.png',
    overseer: 'sc2_overseer.png',
    evo: 'sc2_evo.png',
    creep: 'sc2_creep.gif',
    supply: 'sc2_supply.gif',
    cocoon: 'sc2_cocoon.gif',
    crest: 'sc2_zerg_crest.png',
    unknown: 'sc2_cocoon.gif',
  };

  // Animated 3D in-game portraits (200x189 GIFs). Castes without one show the Larva.
  const PORTRAIT_FILES = {
    overlord: 'sc2_portrait_overlord.gif',
    claude: 'sc2_portrait_drone.gif',
    codex: 'sc2_portrait_hydralisk.gif',
    gemini: 'sc2_portrait_zergling.gif',
    queen: 'sc2_portrait_queen.gif',
    overseer: 'sc2_portrait_overseer.gif',
    defiler: 'sc2_portrait_infestor.gif',
    infestor: 'sc2_portrait_infestor.gif',
    unknown: 'sc2_portrait_larva.gif',
  };

  const LABELS = {
    overmind: 'Overmind',
    overlord: 'Overlord',
    hatchery: 'Hatchery',
    pool: 'Spawning Pool',
    claude: 'Drone · Claude',
    codex: 'Hydralisk · Codex',
    gemini: 'Zergling · Gemini',
    queen: 'Queen',
    defiler: 'Defiler',
    infestor: 'Infestor',
    overseer: 'Overseer',
    evo: 'Evolution Chamber',
    creep: 'Creep Tumor',
    supply: 'Supply',
    cocoon: 'Supply Cocoon',
    crest: 'Zerg Swarm',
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
    spawning_pool: 'pool',
    viper: 'defiler',
    zerg: 'crest',
    swarm: 'crest',
    hourly: 'overlord',
    meta_2h: 'overlord',
    queen_patrol: 'queen',
    daily_sweep: 'defiler',
  };

  // Static stand-ins while prefers-reduced-motion is on. Every animated file maps to real HotS art:
  // Overlords provide supply, Generate Creep spreads creep, and an idle slot reads as the Spawning Pool.
  const STATIC_FILES = {
    'sc2_cocoon.gif': 'sc2_pool.png',
    'sc2_supply.gif': 'sc2_overlord.png',
    'sc2_creep.gif': 'sc2_gen_creep.png',
    'sc2_portrait_overlord.gif': 'sc2_overlord.png',
    'sc2_portrait_drone.gif': 'sc2_drone.png',
    'sc2_portrait_hydralisk.gif': 'sc2_hydralisk.png',
    'sc2_portrait_zergling.gif': 'sc2_zergling.png',
    'sc2_portrait_queen.gif': 'sc2_queen.png',
    'sc2_portrait_overseer.gif': 'sc2_overseer.png',
    'sc2_portrait_infestor.gif': 'sc2_infestor.png',
    'sc2_portrait_larva.gif': 'sc2_pool.png',
  };

  // ---- prefers-reduced-motion: read at render time and re-render on change
  const motionListeners = [];
  let motionQuery;
  function motionMedia() {
    if (motionQuery !== undefined) return motionQuery;
    motionQuery = null;
    try {
      if (typeof window.matchMedia === 'function') motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)') || null;
    } catch (e) { motionQuery = null; }
    const fire = () => motionListeners.slice().forEach(fn => { try { fn(reduced()); } catch (e) { /* keep notifying */ } });
    if (motionQuery && typeof motionQuery.addEventListener === 'function') motionQuery.addEventListener('change', fire);
    else if (motionQuery && typeof motionQuery.addListener === 'function') motionQuery.addListener(fire);
    return motionQuery;
  }
  function reduced() {
    const m = motionMedia();
    return Boolean(m && m.matches);
  }
  function onMotionChange(fn) {
    if (typeof fn === 'function' && !motionListeners.includes(fn)) motionListeners.push(fn);
    motionMedia();
  }
  HiveUI.motion = { reduced, onChange: onMotionChange };

  function still(file) {
    return reduced() && has(STATIC_FILES, file) ? STATIC_FILES[file] : file;
  }

  // HotS command-card ability icons.
  const ABILITY_FILES = {
    inspect: 'sc2_overseer.png',
    kill: 'sc2_explode.png',
    skull: 'sc2_explode.png',
    promote: 'sc2_boost.png',
    check: 'sc2_transfusion.png',
    approve: 'sc2_transfusion.png',
    burrow: 'sc2_burrow.png',
    archive: 'sc2_burrow.png',
    signal: 'sc2_neural.png',
    topology: 'sc2_gen_creep.png',
    supply: 'sc2_supply.gif',
  };

  // UI glyphs with no HotS counterpart: inline stroke SVGs on a 24x24 grid that draw in currentColor.
  const dot = (cx, cy, r) => `<circle cx="${cx}" cy="${cy}" r="${r}" fill="currentColor" stroke="none"/>`;
  const GLYPHS = {
    report:
      '<path d="M6 3.5h8.5L18 7v13.5H6z"/><path d="M14.5 3.5V7H18M9 11.5h6M9 14.5h6M9 17.5h3.5"/>',
    pr:
      '<circle cx="6" cy="6" r="2.2"/><circle cx="6" cy="18" r="2.2"/><circle cx="18" cy="18" r="2.2"/>'
      + '<path d="M6 8.2v7.6M18 15.8V9.5a3 3 0 0 0-3-3h-3.2M13.8 4.5l-2 2 2 2"/>',
    log:
      '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M7.5 9.5 10 12l-2.5 2.5M12 15h4.5"/>',
    copy:
      '<rect x="8.5" y="8.5" width="11" height="11" rx="2"/>'
      + '<path d="M15.5 8.5V6A1.5 1.5 0 0 0 14 4.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h2.5"/>',
    chevron:
      '<path d="M6.5 9.5 12 15l5.5-5.5"/>',
    pulse:
      '<path d="M3 12h4l2-5 3.5 10 2.5-7 1.5 2H21"/>',
    raw:
      '<path d="M8.5 4.5c-2 0-2.5 1-2.5 2.5v2.2c0 1.3-.8 2.3-2 2.8 1.2.5 2 1.5 2 2.8V17c0 1.5.5 2.5 2.5 2.5"/>'
      + '<path d="M15.5 4.5c2 0 2.5 1 2.5 2.5v2.2c0 1.3.8 2.3 2 2.8-1.2.5-2 1.5-2 2.8V17c0 1.5-.5 2.5-2.5 2.5"/>',
    close:
      '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
  };
  const DOT = dot(12, 12, 3);

  function key(v) {
    return String(v ?? '').trim().toLowerCase();
  }

  function resolve(kind) {
    const k = key(kind);
    if (has(CASTE_FILES, k)) return k;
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

  // A bare number is shorthand for { size }.
  function options(opts) {
    if (typeof opts === 'number') return { size: opts };
    return opts && typeof opts === 'object' ? opts : {};
  }

  // Positive finite pixel sizes only; anything else (strings with quotes, NaN, 0, -3) falls back.
  function dim(v, def) {
    if (v === undefined || v === null || v === '') return def;
    const n = Number(v);
    return Number.isFinite(n) && n > 0 ? n : def;
  }

  function dims(o, def) {
    const size = dim(o.size, def);
    return { w: dim(o.width, size), h: dim(o.height, size) };
  }

  function coord(name, v) {
    if (v === undefined || v === null || v === '') return '';
    const n = Number(v);
    return Number.isFinite(n) ? ` ${name}="${n}"` : '';
  }

  function titleOf(o, defTitle) {
    return o.title === undefined || o.title === null ? defTitle : String(o.title);
  }

  function inSvg(o) {
    return o.x != null || o.y != null;
  }

  // <img> for HTML contexts. An empty title marks it decorative: no title attribute, hidden from AT.
  function img(url, o, cls, defSize, defTitle, lazy) {
    const { w, h } = dims(o, defSize);
    const title = titleOf(o, defTitle);
    const a11y = title ? ` alt="${esc(title)}" title="${esc(title)}"` : ' alt="" aria-hidden="true"';
    return `<img class="${tokens(cls, o.class, o.cls)}" src="${url}" width="${w}" height="${h}"${a11y}`
      + `${lazy ? ' loading="lazy"' : ''} decoding="async">`;
  }

  // SVG <image> for icons placed inside another <svg> with x / y.
  function svgImage(url, o, cls, defSize, defTitle) {
    const { w, h } = dims(o, defSize);
    const title = titleOf(o, defTitle);
    const head = `<image class="${tokens(cls, o.class, o.cls)}" href="${url}"${coord('x', o.x)}${coord('y', o.y)}`
      + ` width="${w}" height="${h}" preserveAspectRatio="xMidYMid slice"`;
    return title ? `${head} role="img"><title>${esc(title)}</title></image>` : `${head} aria-hidden="true"/>`;
  }

  function svg(body, o, cls, defSize, defTitle) {
    const { w, h } = dims(o, defSize);
    const title = titleOf(o, defTitle);
    const a11y = title ? ` role="img"><title>${esc(title)}</title>` : ' aria-hidden="true" focusable="false">';
    return `<svg class="${tokens(cls, o.class, o.cls)}" width="${w}" height="${h}"${coord('x', o.x)}${coord('y', o.y)}`
      + ` viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"`
      + `${a11y}${body}</svg>`;
  }

  function casteUrl(kind) {
    return BASE + still(CASTE_FILES[resolve(kind)]);
  }

  function portraitUrl(kind) {
    const k = resolve(kind);
    return BASE + still(has(PORTRAIT_FILES, k) ? PORTRAIT_FILES[k] : PORTRAIT_FILES.unknown);
  }

  function caste(kind, opts) {
    const o = options(opts);
    const k = resolve(kind);
    const cls = `z-ico z-sc2-ico z-caste z-caste-${k}`;
    return inSvg(o) ? svgImage(casteUrl(k), o, cls, 18, label(kind)) : img(casteUrl(k), o, cls, 18, label(kind), true);
  }

  // The portrait sits in a single tapered carapace ridge (drawn by CSS on the box); state classes
  // (sm / lg, working / blocked / stalled, ...) arrive through opts.class. Reduced motion swaps the GIF
  // for the caste's static HotS icon and marks the box .still so CSS drops the zoom crop.
  function portrait(kind, opts) {
    const o = options(opts);
    const k = resolve(kind);
    const url = portraitUrl(k);
    const box = tokens('z-portrait-box', o.class, o.cls, /\.png$/.test(url) ? 'still' : '');
    const face = img(url, { size: o.size, width: o.width, height: o.height, title: o.title }, 'z-portrait-img', 56, label(kind), false);
    return `<span class="${box}">${face}</span>`;
  }

  function glyph(name, opts) {
    const o = options(opts);
    const k = key(name);
    if (has(ABILITY_FILES, k)) {
      const url = BASE + still(ABILITY_FILES[k]);
      const cls = `z-ico z-sc2-ico z-glyph z-glyph-${k}`;
      return inSvg(o) ? svgImage(url, o, cls, 15, '') : img(url, o, cls, 15, '', true);
    }
    const known = has(GLYPHS, k);
    return svg(known ? GLYPHS[k] : DOT, o, `z-ico z-glyph z-glyph-${known ? k : 'dot'}`, 14, '');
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

  HiveUI.icons = { caste, casteUrl, portrait, portraitUrl, glyph, label };
})();
