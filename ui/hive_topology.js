/* Hive topology: header counts, the SC2 Heart of the Swarm 10-slot unit selection grid, and the
 * tactical-minimap Creep Topology SVG.
 * Exports window.HiveUI.topology = { renderHeaderCounts, renderSupplyStrip, renderSwarmMap, freshnessChip }.
 * Every dynamic string goes through HiveHost.esc. SVG colors use --z-* variables with hex fallbacks,
 * set through inline style because var() is not reliable inside SVG presentation attributes.
 * Unit art is the Blizzard HotS icon set under /static/hive/: HiveUI.icons.casteUrl when the icon module
 * provides it, else the local SC2_ICONS map, so real icons render with either hive_icons.js. */
(function () {
  'use strict';
  const HiveUI = (window.HiveUI = window.HiveUI || {});

  const W = 680;
  const MAX_UNITS = 10;
  const MONO = 'ui-monospace, SFMono-Regular, Menlo, monospace';
  const ACTIVE = { claimed: 1, in_progress: 1 };
  const HARNESSES = { claude: 1, codex: 1, gemini: 1 };
  const STATUSES = { proposed: 1, queued: 1, claimed: 1, in_progress: 1, pr_open: 1, blocked: 1, done: 1, dropped: 1 };
  const C = {
    acid: 'var(--z-acid, #26f54d)',
    amber: 'var(--z-amber, #ff9c2a)',
    bezel: 'var(--z-amber-dim, #c96a1c)',
    carapace: 'var(--z-carapace, #7c3e20)',
    creep: 'var(--z-creep, #a83c54)',
    blood: 'var(--z-blood, #e11d48)',
    bloodFg: 'var(--z-blood-fg, #ff5c7c)',
    violet: 'var(--z-violet, #c882ff)',
    larva: 'var(--z-larva, #ff9c2a)',
    faint: 'var(--z-faint, #8f7a64)',
    faintHi: 'var(--z-faint-hi, #a58f77)',
    fg: 'var(--z-fg, #f4eadc)',
    mut: 'var(--z-mut, #cbb7a0)',
    bg: 'var(--z-bg, #070405)',
    surface: 'var(--z-surface, #140a0c)',
    surface2: 'var(--z-surface-2, #1f0f10)',
    border: 'var(--z-border, #5a2b17)',
  };
  const WELL = '#040203'; // pitch-black SC2 socket well
  const STATE_COLOR = { working: C.acid, blocked: C.blood, pr_open: C.violet, queued: C.larva, done: C.faint };
  const STATE_RANK = { working: 0, blocked: 1, pr_open: 2, queued: 3, done: 4 };
  const LEGEND = [['working', 'working'], ['blocked', 'blocked'], ['pr_open', 'PR open'], ['queued', 'larvae'], ['done', 'done']];
  const FALLBACK_LABELS = {
    claude: 'Drone · Claude', codex: 'Hydralisk · Codex', gemini: 'Zergling · Gemini',
    overlord: 'Overlord', overmind: 'Overmind', hatchery: 'Hatchery',
  };

  const SC2_BASE = '/static/hive/';
  const SC2_ICONS = {
    overmind: 'sc2_hive.png', hive: 'sc2_hive.png', overlord: 'sc2_overlord.png', hatchery: 'sc2_hatchery.png',
    pool: 'sc2_pool.png', evo: 'sc2_evo.png', claude: 'sc2_drone.png', codex: 'sc2_hydralisk.png',
    gemini: 'sc2_zergling.png', queen: 'sc2_queen.png', defiler: 'sc2_viper.png', infestor: 'sc2_infestor.png',
    overseer: 'sc2_overseer.png', creep: 'sc2_creep.gif', supply: 'sc2_supply.gif', cocoon: 'sc2_cocoon.gif',
    crest: 'sc2_zerg_crest.png', unknown: 'sc2_cocoon.gif',
  };
  // Whatever an icon module returns, only same-origin HotS assets reach a src/href.
  const SC2_URL_RE = /^\/static\/hive\/sc2_[A-Za-z0-9_-]+\.(?:png|gif)$/;
  // Interactive targets that open the Drone Inspector: map nodes and selection-grid slots.
  const UNIT_SELS = ['.z-node[data-hive-act]', '.z-pip[data-hive-act]'];

  /* ---------- helpers ---------- */

  function localEsc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function localAgo(ts) {
    if (!ts) return '';
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 60) return 'now';
    if (s >= 86400) return Math.floor(s / 86400) + 'd';
    if (s >= 3600) return Math.floor(s / 3600) + 'h';
    return Math.floor(s / 60) + 'm';
  }

  function host() {
    const h = window.HiveHost || {};
    return {
      esc: typeof h.esc === 'function' ? h.esc : localEsc,
      ago: typeof h.ago === 'function' ? h.ago : localAgo,
    };
  }

  function num(v) {
    const n = Number(v);
    return Number.isFinite(n) ? n : 0;
  }

  function f1(n) {
    return String(Math.round(n * 10) / 10);
  }

  function classes(...parts) {
    return parts.filter(Boolean).join(' ');
  }

  // Clip on code points before escaping so entities and surrogate pairs are never cut.
  function clip(s, max) {
    const chars = Array.from(String(s == null ? '' : s).replace(/\s+/g, ' ').trim());
    return chars.length > max ? chars.slice(0, Math.max(1, max - 1)).join('') + '…' : chars.join('');
  }

  function agoText(ts) {
    const a = ts ? host().ago(ts) : '';
    if (!a) return '';
    return a === 'now' ? 'just now' : a + ' ago';
  }

  function prefersReducedMotion() {
    try {
      return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    } catch (e) {
      return false;
    }
  }

  // Inline glyph from hive_icons.js (HTML context only; the map draws SC2 art with <image>).
  function icon(kind, size, isGlyph) {
    const ic = HiveUI.icons;
    const fn = ic && (isGlyph ? ic.glyph : ic.caste);
    if (typeof fn !== 'function') return '';
    try {
      return fn(kind, { size, title: '' }) || '';
    } catch (e) {
      return '';
    }
  }

  function sc2Url(kind) {
    const k = String(kind || '').toLowerCase();
    const ic = HiveUI.icons;
    if (ic && typeof ic.casteUrl === 'function') {
      try {
        const u = ic.casteUrl(k);
        if (typeof u === 'string' && SC2_URL_RE.test(u)) return u;
      } catch (e) { /* fall back to the local map */ }
    }
    return SC2_BASE + (Object.prototype.hasOwnProperty.call(SC2_ICONS, k) ? SC2_ICONS[k] : SC2_ICONS.unknown);
  }

  // Decorative HotS icon for HTML contexts (header counts, supply pill, selection grid).
  function sc2Img(kind, size, cls, lazy) {
    const { esc } = host();
    return `<img class="${cls || 'z-ico z-sc2-ico'}" src="${esc(sc2Url(kind))}" width="${size}" height="${size}" alt="" aria-hidden="true"${lazy ? ' loading="lazy"' : ''}>`;
  }

  function casteLabel(kind) {
    const ic = HiveUI.icons;
    if (ic && typeof ic.label === 'function') {
      try {
        const l = ic.label(kind);
        if (l) return String(l);
      } catch (e) { /* fall through to local labels */ }
    }
    const k = String(kind || '').toLowerCase();
    return FALLBACK_LABELS[k] || (kind ? String(kind) : 'Larva');
  }

  function liveOf(t) {
    return (t && t.live) || {};
  }

  function harnessOf(t) {
    const h = String((t && t.harness) || '').toLowerCase();
    return HARNESSES[h] ? h : '';
  }

  function statusOf(t) {
    const st = String((t && t.status) || '');
    return STATUSES[st] ? st : '';
  }

  function isActive(t) {
    return !!(ACTIVE[t.status] || liveOf(t).pid_alive);
  }

  // A blocked task stays blocked on the map even while its process is alive: the blocker needs eyes.
  function unitState(t) {
    if (t.status === 'blocked') return 'blocked';
    if (isActive(t)) return 'working';
    if (t.status === 'pr_open') return 'pr_open';
    if (t.status === 'done' || t.status === 'dropped') return 'done';
    return 'queued';
  }

  function doneAt(t) {
    return num(t.finished_at) || num(t.updated_at) || num(liveOf(t).seen);
  }

  // Priority order: active → blocked → pr_open → queued/proposed → newest done (dropped last).
  // Within a state, match the backend and Spawning Pool order: priority ASC, id DESC.
  function rankUnits(tasks) {
    return tasks.map(t => ({ t, st: unitState(t) })).sort((a, b) => {
      if (a.st !== b.st) return STATE_RANK[a.st] - STATE_RANK[b.st];
      if (a.st === 'done') {
        const ad = a.t.status === 'dropped' ? 1 : 0;
        const bd = b.t.status === 'dropped' ? 1 : 0;
        return (ad - bd) || (doneAt(b.t) - doneAt(a.t)) || (num(b.t.id) - num(a.t.id));
      }
      return (num(a.t.priority) - num(b.t.priority)) || (num(b.t.id) - num(a.t.id));
    });
  }

  function supplyInfo(s) {
    const tasks = Array.isArray(s.tasks) ? s.tasks.filter(t => t && typeof t === 'object') : [];
    const active = rankUnits(tasks.filter(isActive)).map(u => u.t);
    const cap = Math.max(1, Math.min(MAX_UNITS, Math.round(num(s.max_supply)) || MAX_UNITS));
    // active_supply is the backend's count; trust it if the task list was filtered for display.
    const used = Math.max(active.length, Math.round(num(s.active_supply)));
    const level = used >= cap ? 'full' : used / cap >= 0.8 ? 'warn' : '';
    return { tasks, active, cap, used, level };
  }

  function broodCounts(tasks) {
    const c = { working: 0, blocked: 0, pr_open: 0, queued: 0, done: 0 };
    tasks.forEach(t => { c[unitState(t)] += 1; });
    return c;
  }

  function dot(color, r) {
    const d = (r || 3.5) * 2 + 1;
    return `<svg class="z-dot" width="${d}" height="${d}" viewBox="0 0 ${d} ${d}" aria-hidden="true" style="vertical-align:middle">`
      + `<circle cx="${d / 2}" cy="${d / 2}" r="${r || 3.5}" style="fill:${color}"/></svg>`;
  }

  // Legend swatch: a tiny beveled SC2 socket in the state color.
  function swatch(color) {
    return '<svg class="z-dot z-swatch" width="9" height="9" viewBox="0 0 9 9" aria-hidden="true" style="vertical-align:middle">'
      + `<rect x=".75" y=".75" width="7.5" height="7.5" rx="1.5" stroke-width="1.5" style="fill:${WELL};stroke:${color}"/></svg>`;
  }

  /* ---------- header counts ---------- */

  function renderHeaderCounts(sm) {
    const { esc } = host();
    const m = sm || {};
    const used = num(m.total_supply);
    const cap = num(m.max_supply) || MAX_UNITS;
    const items = [
      ['working', `${used}/${cap}`, used, 'supply', sc2Img('supply', 14),
        `Supply: ${used} of ${cap} Drone slots in use across active Swarms`],
      ['bad', num(m.open_ops_gates), num(m.open_ops_gates), 'ops gates',
        `<img class="z-ico z-sc2-ico" src="${SC2_BASE}sc2_neural.png" width="14" height="14" alt="" aria-hidden="true">`,
        'Manual Ops Gates (cluster/DB/cutover) waiting on Overmind or Overlord verification'],
      ['you', num(m.open_decisions), num(m.open_decisions), 'evolution', sc2Img('evo', 14),
        'Evolution Chamber design decisions waiting on the Overmind'],
      ['you', num(m.open_signals), num(m.open_signals), 'creep signals', sc2Img('creep', 14),
        'Open creep signals (BLOCKED / DESIGN / ESCALATE) from the brood'],
      ['review', num(m.merge_gate_prs), num(m.merge_gate_prs), 'merge gate', icon('pr', 13, true),
        'PRs waiting at the human merge gate'],
      ['idle', num(m.unread_reports), num(m.unread_reports), 'unread reports', icon('report', 13, true),
        'Overlord / Queen / Defiler reports not yet acknowledged'],
    ];
    return items.map(([k, shown, n, label, ico, tip]) =>
      `<span class="count z-count ${k}${n === 0 ? ' zero' : ''}" title="${esc(tip)}">${ico}<b>${esc(shown)}</b>${esc(label)}</span>`
    ).join('');
  }

  /* ---------- supply strip: SC2 unit selection grid ---------- */

  function freshnessChip(ts, label, warnMins, pausedReason) {
    const { esc } = host();
    const warn = num(warnMins) || 60;
    if (pausedReason) {
      const ago = ts ? agoText(ts) : '';
      const text = ago ? `${label}: paused · ${ago}` : `${label}: paused`;
      const tip = `${label}: paused (${pausedReason})${ago ? ' · last posted ' + ago : ''}`;
      return `<span class="chip z-fresh paused" title="${esc(tip)}">${esc(text)}</span>`;
    }
    if (!ts) {
      return `<span class="chip z-fresh warn" title="${esc(label + ': none posted yet')}">${gauge(0)}${esc(label)}: never</span>`;
    }
    const mins = Math.max(0, (Date.now() / 1000 - num(ts)) / 60);
    const cls = mins <= warn ? 'ok' : mins <= warn * 2 ? 'warn' : 'bad';
    const tip = `${label}: last posted ${agoText(ts)} (expected every ${Math.round(warn)} min or sooner)`;
    return `<span class="chip z-fresh ${cls}" title="${esc(tip)}">${gauge(1 - mins / warn)}${esc(label)}: ${esc(agoText(ts))}</span>`;
  }

  function gauge(frac) {
    const w = Math.round(Math.max(0, Math.min(1, frac)) * 22);
    return '<svg class="z-gauge" width="22" height="5" viewBox="0 0 22 5" aria-hidden="true" style="vertical-align:middle;margin-right:4px">'
      + '<rect width="22" height="5" rx="2.5" opacity=".22" style="fill:currentColor"/>'
      + (w ? `<rect width="${w}" height="5" rx="2.5" style="fill:currentColor"/>` : '')
      + '</svg>';
  }

  function swarmStatusChip(s) {
    const { esc } = host();
    const st = String(s.status || 'unknown');
    const cls = st === 'active' ? 'ok' : st === 'paused' ? 'warn' : '';
    return `<span class="chip z-swarm-status ${cls}" title="Swarm status">${esc(st)}</span>`;
  }

  function overlordState(s) {
    const ol = s.overlord_live || {};
    if (ol.state === 'working') return 'working';
    if (ol.state === 'stalled') return 'stalled';
    return num(ol.seen) ? 'idle' : 'offline';
  }

  // Short heartbeat text shared by the vitals chip and the map's Overlord node.
  function overlordText(s) {
    const state = overlordState(s);
    const seen = num((s.overlord_live || {}).seen);
    if (state === 'stalled') return seen ? 'stalled · ' + agoText(seen) : 'stalled';
    if (state === 'idle') return 'idle · ' + agoText(seen);
    if (state === 'offline') return s.overlord_session ? 'no heartbeat' : 'offline';
    return state;
  }

  function overlordChip(s) {
    const { esc } = host();
    const ol = s.overlord_live || {};
    const state = overlordState(s);
    const seen = agoText(num(ol.seen));
    const cls = state === 'working' ? 'ok' : state === 'stalled' ? 'warn'
      : state === 'offline' && s.status === 'active' ? 'warn' : '';
    const beat = state === 'working'
      ? '<i class="pulse" style="display:inline-block;margin:0 5px 0 1px;vertical-align:middle"></i>'
      : dot('currentColor', 3);
    const tip = ['Overlord heartbeat: ' + state, ol.doing ? 'Doing: ' + ol.doing : '', seen ? 'Last seen ' + seen : '']
      .filter(Boolean).join('\n');
    return `<span class="chip z-overlord-beat ${cls}" title="${esc(tip)}">${beat} Overlord ${esc(overlordText(s))}</span>`;
  }

  function broodChip(n, label, cls, tip) {
    const { esc } = host();
    return `<span class="chip z-brood${n ? ' ' + cls : ' zero'}" title="${esc(tip)}"><b>${n}</b> ${esc(label)}</span>`;
  }

  // One selected unit: HotS icon over the green wireframe health bar; click or Enter/Space inspects it.
  function pipSlot(t, i, cap, lvl) {
    const { esc } = host();
    const hp = '<span class="z-pip-hp"></span>';
    if (!t) {
      return `<span class="${classes('z-pip', 'filled', 'unknown', lvl)}" title="${esc(`Supply slot ${i + 1}/${cap} in use`)}">`
        + sc2Img('cocoon', 22, 'z-pip-ico', true) + hp + '</span>';
    }
    const h = harnessOf(t);
    const lv = liveOf(t);
    const cond = t.status === 'blocked' ? 'blocked' : lv.state === 'stalled' ? 'stalled' : '';
    const tip = [
      `#${t.id} ${t.assignee || 'unassigned'} (${t.harness || 'any'}) — ${t.title || 'untitled'}`,
      lv.doing ? `${lv.state === 'stalled' ? 'stalled' : 'doing'}: ${lv.doing}` : '',
      cond === 'blocked' && t.blocker ? `Blocker: ${t.blocker}` : '',
      'Click to open the Drone Inspector',
    ].filter(Boolean).join('\n');
    const aria = `Inspect task #${t.id}: ${t.title || 'untitled'}${cond ? ' (' + cond + ')' : ''}`;
    return `<span class="${classes('z-pip', 'filled', h || 'unknown', cond, lvl)}" data-hive-act="inspect" data-id="${esc(t.id)}" data-v="supply-slot" `
      + `role="button" tabindex="0" title="${esc(tip)}" aria-label="${esc(aria)}">`
      + sc2Img(h || 'unknown', 22, 'z-pip-ico', true) + hp + '</span>';
  }

  function renderSupplyStrip(s) {
    const { esc } = host();
    const sw = s || {};
    const sup = supplyInfo(sw);
    const lvl = sup.level ? ' ' + sup.level : '';
    let pips = '';
    for (let i = 0; i < sup.cap; i++) {
      pips += i >= sup.used
        ? `<span class="z-pip empty" title="${esc(`Empty supply slot ${i + 1}/${sup.cap}`)}"></span>`
        : pipSlot(sup.active[i], i, sup.cap, sup.level);
    }
    const c = broodCounts(sup.tasks);
    const supplyTip = `${sup.used} of ${sup.cap} supply slots filled`
      + (sup.level === 'full' ? ' — at cap, no new Drones can hatch' : sup.level === 'warn' ? ' — nearing cap' : '');
    const rg = (sw.report_gate && typeof sw.report_gate === 'object') ? sw.report_gate : null;
    const inactiveReason = sw.status && sw.status !== 'active' ? `swarm ${sw.status}` : '';
    const hourlyPaused = inactiveReason || (rg && rg.skip_hourly ? (rg.reason || 'waiting on Overmind') : '');
    const metaPaused = inactiveReason || (rg && rg.skip_meta ? (rg.reason || 'waiting on Overmind') : '');
    const vitals = [
      swarmStatusChip(sw),
      overlordChip(sw),
      freshnessChip(sw.last_report_at, '1h report', 70, hourlyPaused),
      freshnessChip(sw.last_meta_at, '2h meta', 130, metaPaused),
      broodChip(c.working, 'working', 'ok', 'Drones claimed, in progress, or with a live process'),
      broodChip(c.pr_open, 'PR open', 'merged', 'Tasks with a PR open'),
      broodChip(c.blocked, 'blocked', 'bad', 'Blocked tasks that need the Overlord'),
      broodChip(c.queued, 'larvae', 'warn', 'Queued and proposed tasks'),
    ].join('');
    return `<span class="z-supply-strip${lvl}">`
      + `<span class="z-pips z-sc2-grid${lvl}" role="group" aria-label="${esc('Unit selection: ' + supplyTip)}">${pips}</span>`
      + `<span class="supply${lvl}" title="${esc(supplyTip)}">${sc2Img('supply', 14)} ${sup.used}/${sup.cap} supply</span>`
      + `<span class="z-vitals">${vitals}</span>`
      + '</span>';
  }

  /* ---------- creep topology: SC2 tactical minimap ---------- */

  // Spine and node geometry (viewBox units). Brood units fan out on an arc right of UX.
  const OM = 44;
  const OL = 146;
  const HX = 262;
  const UX = 392;
  const OM_S = 34;
  const OL_S = 32;
  const HX_S = 40;
  const U_S = 22;
  const HUB = HX_S / 2 + 4; // half-size of the Hatchery's outer tactical ring
  const LABEL_DY = 35; // name baseline below each spine node's center

  function curve(x1, y1, x2, y2, bend) {
    const dx = (x2 - x1) * 0.5;
    return `M${f1(x1)} ${f1(y1)} C${f1(x1 + dx)} ${f1(y1 - bend)} ${f1(x2 - dx)} ${f1(y2 + bend)} ${f1(x2)} ${f1(y2)}`;
  }

  const TENDRIL_STYLE = {
    active: { width: 2.2, opacity: 0.95 },
    blocked: { width: 1.8, opacity: 0.85 },
    idle: { width: 1.3, opacity: 0.6 },
  };
  const TENDRIL_DASH = { queued: '3 4', done: '1 4' };

  // kind: active | blocked | idle (the .z-tendril modifier); tag: unit state or 'spine'.
  function tendril(d, kind, tag, color, animate) {
    const style = TENDRIL_STYLE[kind] || TENDRIL_STYLE.idle;
    const active = kind === 'active';
    const dash = TENDRIL_DASH[tag] ? ` stroke-dasharray="${TENDRIL_DASH[tag]}"` : '';
    let out = '';
    if (active) {
      out += `<path class="z-tendril-glow" d="${d}" fill="none" stroke-width="6" stroke-linecap="round" opacity=".16" style="stroke:${color}"/>`;
    }
    out += `<path class="z-tendril ${kind} ${tag}" d="${d}" fill="none" stroke-width="${style.width}" stroke-linecap="round"${dash} opacity="${style.opacity}" style="stroke:${color}"/>`;
    if (active && animate) {
      out += `<circle class="z-spark" r="2.3" style="fill:${color}"><animateMotion dur="2.5s" repeatCount="indefinite" path="${d}"/></circle>`;
    }
    return out;
  }

  // Pulsing glow plate behind a socket (working Overlord / Drones). Only opacity animates.
  function aura(cx, cy, s, pad, color, animate) {
    const w = s + pad * 2;
    return `<rect class="z-aura" x="${f1(cx - w / 2)}" y="${f1(cy - w / 2)}" width="${f1(w)}" height="${f1(w)}" rx="${pad + 3}" `
      + `stroke-width="1" opacity="${animate ? '.3' : '.22'}" style="fill:${color};fill-opacity:.35;stroke:${color}">`
      + (animate ? '<animate attributeName="opacity" values=".12;.5;.12" dur="2.4s" repeatCount="indefinite"/>' : '')
      + '</rect>';
  }

  // Beveled SC2 socket: pitch-black well, state-colored rim, clipped HotS icon, inner corner accents.
  function socket(cx, cy, s, color, kind, uid, sw) {
    const { esc } = host();
    const x = cx - s / 2;
    const y = cy - s / 2;
    const inset = s >= 30 ? 2 : 1.5;
    const L = Math.max(3, Math.round(s * 0.2));
    const a = x + 2;
    const b = y + 2;
    const c = x + s - 2;
    const d = y + s - 2;
    const corners = `M${f1(a)} ${f1(b + L)}V${f1(b)}H${f1(a + L)}M${f1(c - L)} ${f1(b)}H${f1(c)}V${f1(b + L)}`
      + `M${f1(c)} ${f1(d - L)}V${f1(d)}H${f1(c - L)}M${f1(a + L)} ${f1(d)}H${f1(a)}V${f1(d - L)}`;
    return `<rect class="z-sock-rim" x="${f1(x - 0.5)}" y="${f1(y - 0.5)}" width="${s + 1}" height="${s + 1}" rx="3.5" fill="none" stroke-width="1" opacity=".7" style="stroke:#000"/>`
      + `<rect class="z-sock" x="${f1(x + 0.5)}" y="${f1(y + 0.5)}" width="${s - 1}" height="${s - 1}" rx="3" stroke-width="${sw || 1.2}" style="fill:${WELL};stroke:${color}"/>`
      + `<image class="z-sc2-img" href="${esc(sc2Url(kind))}" x="${f1(x + inset)}" y="${f1(y + inset)}" width="${f1(s - inset * 2)}" height="${f1(s - inset * 2)}" `
      + `preserveAspectRatio="xMidYMid slice" clip-path="url(#${uid}-clip)" aria-hidden="true"/>`
      + `<path class="z-bevel" d="${corners}" fill="none" stroke-width="1" opacity=".9" style="stroke:${color}"/>`;
  }

  function nodeLabels(cx, cy, name, sub, subColor) {
    const { esc } = host();
    return `<text x="${f1(cx)}" y="${f1(cy)}" text-anchor="middle" font-size="10" font-weight="600" style="fill:${C.fg}">${esc(name)}</text>`
      + (sub ? `<text x="${f1(cx)}" y="${f1(cy + 11)}" text-anchor="middle" font-size="8.5" style="fill:${subColor || C.faint}">${esc(sub)}</text>` : '');
  }

  function unitStatusText(t, st) {
    const lv = liveOf(t);
    if (st === 'working') return lv.state === 'stalled' ? 'stalled' : 'working';
    if (st === 'pr_open') return 'PR open';
    return statusOf(t) || 'larva';
  }

  function unitDetail(t, st) {
    const lv = liveOf(t);
    if (st === 'working') return lv.doing || '';
    if (st === 'blocked') return t.blocker || '';
    if (st === 'pr_open') {
      const prs = Array.isArray(t.prs)
        ? t.prs.filter(p => p && p.number && p.state === 'OPEN').map(p => 'PR #' + p.number)
        : [];
      return prs.join(' ') || t.branch || '';
    }
    if (st === 'done') return agoText(doneAt(t));
    return t.assignee || '';
  }

  function unitTooltip(t, st) {
    const lv = liveOf(t);
    const h = harnessOf(t);
    return [
      `#${t.id} ${t.title || 'untitled'}`,
      `${casteLabel(h || t.harness)}${t.harness ? ' (' + t.harness + ')' : ''}${t.assignee ? ' · ' + t.assignee : ''}${t.model ? ' · ' + t.model : ''}`,
      `Status: ${t.status || 'unknown'}${lv.state ? ' · ' + lv.state : ''}${lv.pid_alive ? ' · process alive' : ''}`,
      lv.doing ? `Doing: ${lv.doing}` : '',
      t.blocker ? `Blocker: ${t.blocker}` : '',
      st === 'done' && t.result_summary ? `Result: ${clip(t.result_summary, 160)}` : '',
      'Click to open the Drone Inspector',
    ].filter(Boolean).join('\n');
  }

  // A working Drone whose heartbeat went stale reads amber everywhere: socket, bar, tendril, text.
  function isStalled(u) {
    return u.st === 'working' && liveOf(u.t).state === 'stalled';
  }

  function unitColor(u) {
    return isStalled(u) ? C.larva : STATE_COLOR[u.st];
  }

  // A brood unit row: 22x22 socket centered at (ux, uy - 1), a 22x2.5 wireframe status bar flush
  // beneath it, then title and meta text. The row's hit area is exactly one rowGap tall.
  function renderUnit(u, ux, uy, animate, uid, rowGap) {
    const { esc } = host();
    const t = u.t;
    const st = u.st;
    const h = harnessOf(t);
    const status = statusOf(t);
    const lv = liveOf(t);
    const stalled = isStalled(u);
    const color = unitColor(u);
    const cls = classes('z-node', 'unit', st, status !== st && status, h || 'unknown', lv.state === 'stalled' && 'stalled');
    const sy = uy - 1;
    const lx = ux + U_S / 2 + 6;
    const titleChars = Math.max(8, Math.floor((W - 10 - lx) / 6.3));
    const metaChars = Math.max(8, Math.floor((W - 10 - lx) / 5.1));
    const detail = unitDetail(t, st);
    const casteShort = casteLabel(h || t.harness).split(' · ')[0];
    const meta = [casteShort, unitStatusText(t, st), detail].filter(Boolean).join(' · ');
    const aria = `Inspect task #${t.id}: ${t.title || 'untitled'} (${unitStatusText(t, st)})`;
    let g = `<g class="${esc(cls)}" data-hive-act="inspect" data-id="${esc(t.id)}" role="button" tabindex="0" `
      + `aria-label="${esc(aria)}" cursor="pointer">`
      + `<title>${esc(unitTooltip(t, st))}</title>`
      + `<rect class="z-hit" x="${f1(ux - 14)}" y="${f1(uy - rowGap / 2)}" width="${f1(W - 6 - (ux - 14))}" height="${rowGap}" rx="3" fill="transparent"/>`;
    if (st === 'working') g += aura(ux, sy, U_S, 2, color, animate && !stalled);
    const sock = socket(ux, sy, U_S, color, h || 'unknown', uid)
      + `<rect class="z-hp ${st}" x="${f1(ux - U_S / 2)}" y="${f1(sy + U_S / 2)}" width="${U_S}" height="2.5" rx=".6" style="fill:${color}"/>`;
    g += st === 'done' ? `<g opacity=".72">${sock}</g>` : sock;
    if (st === 'blocked') {
      // On the socket's right rim: clear of the art's center and of the neighboring rows' bars.
      const bx = ux + U_S / 2;
      g += `<rect x="${f1(bx - 3.5)}" y="${f1(sy - 8)}" width="7" height="7" rx="1.5" stroke-width=".8" style="fill:${C.blood};stroke:${WELL}"/>`
        + `<text x="${f1(bx)}" y="${f1(sy - 2.2)}" text-anchor="middle" font-size="7" font-weight="800" style="fill:${WELL}">!</text>`;
    }
    const subFill = st === 'blocked' ? C.bloodFg : (st === 'done' || st === 'queued' ? C.faintHi : color);
    g += `<text x="${f1(lx)}" y="${f1(uy - 1.5)}" font-size="10.5" style="fill:${st === 'done' ? C.mut : C.fg}">${esc(clip(`#${t.id} ${t.title || 'untitled'}`, titleChars))}</text>`
      + `<text x="${f1(lx)}" y="${f1(uy + 9.5)}" font-size="8.5" style="fill:${subFill}">${esc(clip(meta, metaChars))}</text>`
      + '</g>';
    return g;
  }

  function legendHtml() {
    return LEGEND.map(([st, label]) => `<span class="z-legend ${st}">${swatch(STATE_COLOR[st])} ${label}</span>`).join(' ');
  }

  // Faint organic creep veins radiating from the Hatchery (deterministic, no randomness).
  function creepVeins(cx, cy, rx, ry) {
    const angles = [196, 164, 128, 232, 300, 60, 24, 336];
    return angles.map((deg, i) => {
      const rad = deg * Math.PI / 180;
      const reach = i % 2 ? 0.6 : 0.82;
      const ex = cx + Math.cos(rad) * rx * reach;
      const ey = cy + Math.sin(rad) * ry * reach;
      const sway = (i % 2 ? 1 : -1) * 9;
      const mx = (cx + ex) / 2 + Math.sin(rad) * sway;
      const my = (cy + ey) / 2 - Math.cos(rad) * sway;
      return `M${f1(cx)} ${f1(cy)}Q${f1(mx)} ${f1(my)} ${f1(ex)} ${f1(ey)}`;
    }).join('');
  }

  // Minimap chrome: edge ticks every grid cell and amber corner brackets.
  function minimapTicks(H) {
    let d = '';
    for (let x = 34; x < W - 4; x += 34) d += `M${x} 1v3M${x} ${H - 1}v-3`;
    for (let y = 34; y < H - 4; y += 34) d += `M1 ${y}h3M${W - 1} ${y}h-3`;
    return `<path class="z-topo-ticks" d="${d}" fill="none" stroke-width=".8" opacity=".45" style="stroke:${C.bezel}"/>`;
  }

  function minimapCorners(H) {
    const k = 11;
    const d = `M1.5 ${1.5 + k}V1.5H${1.5 + k}M${W - 1.5 - k} 1.5H${W - 1.5}V${1.5 + k}`
      + `M${W - 1.5} ${H - 1.5 - k}V${H - 1.5}H${W - 1.5 - k}M${1.5 + k} ${H - 1.5}H1.5V${H - 1.5 - k}`;
    return `<path class="z-topo-corners" d="${d}" fill="none" stroke-width="1.6" opacity=".85" style="stroke:${C.amber}"/>`;
  }

  function renderSwarmMap(s, opts) {
    const { esc } = host();
    const sw = s || {};
    const o = opts || {};
    const maxUnits = Math.max(1, Math.min(MAX_UNITS, Math.round(num(o.maxUnits)) || MAX_UNITS));
    const animate = o.animate !== undefined ? !!o.animate : !prefersReducedMotion();
    const sup = supplyInfo(sw);
    const ranked = rankUnits(sup.tasks);
    const units = ranked.slice(0, maxUnits);
    const hiddenUnits = ranked.slice(maxUnits);
    const n = units.length;
    const rowGap = n <= 5 ? 27 : 25;
    const span = n > 1 ? (n - 1) * rowGap : 0;
    const H = n === 0 ? 114 : Math.max(154, span + 58);
    const cy = n === 0 ? 50 : Math.round(H / 2) - 4;
    const uid = 'zt-' + (String(sw.id == null ? sw.name || '' : sw.id).replace(/[^A-Za-z0-9_-]/g, '').slice(0, 24) || 'swarm');
    keepUnitFocus(uid);
    const name = String(sw.name || 'swarm');
    const ol = sw.overlord_live || {};
    const olState = overlordState(sw);
    const olColor = olState === 'working' ? C.acid : olState === 'stalled' ? C.larva : olState === 'idle' ? C.bezel : C.carapace;
    const opsGates = Array.isArray(sw.open_ops_gates) ? sw.open_ops_gates.length : 0;
    const decisions = Array.isArray(sw.open_decisions) ? sw.open_decisions.length : 0;
    const signals = Array.isArray(sw.open_signals) ? sw.open_signals.length : 0;
    const counts = broodCounts(sup.tasks);
    const hubColor = sup.level === 'full' ? C.blood : sup.level === 'warn' ? C.larva : C.bezel;

    const out = [];
    out.push('<defs>'
      + `<radialGradient id="${uid}-creep" cx="50%" cy="50%" r="50%">`
      + `<stop offset="0%" style="stop-color:${C.creep};stop-opacity:.4"/>`
      + `<stop offset="55%" style="stop-color:${C.creep};stop-opacity:.13"/>`
      + `<stop offset="100%" style="stop-color:${C.creep};stop-opacity:0"/></radialGradient>`
      + `<pattern id="${uid}-grid" width="34" height="34" patternUnits="userSpaceOnUse">`
      + `<path d="M34 0H0V34" fill="none" stroke-width=".6" style="stroke:${C.carapace}"/></pattern>`
      + `<clipPath id="${uid}-clip" clipPathUnits="objectBoundingBox"><rect width="1" height="1" rx=".12" ry=".12"/></clipPath>`
      + '</defs>');

    // Tactical well, radar grid, frame, and creep spread.
    out.push(`<rect class="z-topo-bg" x="0" y="0" width="${W}" height="${H}" rx="6" style="fill:${C.bg}"/>`);
    out.push(`<rect class="z-topo-grid" x="0" y="0" width="${W}" height="${H}" rx="6" fill="url(#${uid}-grid)" opacity=".3"/>`);
    out.push(`<rect class="z-topo-frame" x=".5" y=".5" width="${W - 1}" height="${H - 1}" rx="6" fill="none" stroke-width="1" style="stroke:${C.carapace}"/>`);
    const creepR = 70 + n * 11;
    const creepRy = Math.min(creepR, H / 2 + 18);
    out.push(`<ellipse class="z-creep" cx="${HX + 30}" cy="${cy}" rx="${f1(creepR * 1.5)}" ry="${f1(creepRy)}" fill="url(#${uid}-creep)"/>`);
    out.push(`<ellipse class="z-creep" cx="${(OM + HX) / 2}" cy="${cy}" rx="160" ry="38" opacity=".75" fill="url(#${uid}-creep)"/>`);
    out.push(`<path class="z-creep-vein" d="${creepVeins(HX, cy, 118, Math.min(creepRy, H / 2 - 8))}" fill="none" stroke-width=".9" stroke-linecap="round" opacity=".45" style="stroke:${C.creep}"/>`);

    // Radar rings and crosshairs centered on the Hatchery, kept clear of labels and the brood column.
    out.push(`<g class="z-radar" fill="none" stroke-width=".7" opacity=".16" style="stroke:${C.amber}">`
      + `<circle cx="${HX}" cy="${cy}" r="52"/>`
      + `<circle cx="${HX}" cy="${cy}" r="92" stroke-dasharray="2 5"/>`
      + `<path d="M8 ${cy}H${UX - 26}M${HX} 4V${cy - HUB - 18}M${HX} ${cy + LABEL_DY + 16}V${H - 4}" stroke-dasharray="1 5"/>`
      + '</g>');
    out.push(minimapTicks(H));

    // Spine tendrils: Overmind → Overlord → Hatchery.
    const spineKind = olState === 'working' ? 'active' : 'idle';
    out.push(tendril(curve(OM + OM_S / 2 + 3, cy, OL - OL_S / 2 - 3, cy, 10), spineKind, 'spine', olColor, animate));
    out.push(tendril(curve(OL + OL_S / 2 + 3, cy, HX - HUB - 3, cy, -10), spineKind, 'spine', olColor, animate));

    // Brood tendrils fan out from the Hatchery along a gentle arc.
    const pos = units.map((u, i) => {
      const tt = n === 1 ? 0.5 : i / (n - 1);
      return { x: UX + 24 * (1 - Math.pow(2 * tt - 1, 2)), y: cy - span / 2 + i * rowGap };
    });
    units.forEach((u, i) => {
      const kind = u.st === 'working' && !isStalled(u) ? 'active' : u.st === 'blocked' ? 'blocked' : 'idle';
      out.push(tendril(curve(HX + HUB + 3, cy, pos[i].x - U_S / 2 - 2, pos[i].y - 1, 0), kind, u.st, unitColor(u), animate));
    });
    if (n === 0) {
      out.push(tendril(curve(HX + HUB + 3, cy, UX - 2, cy, 0), 'idle', 'queued', C.faint, false));
    }

    // Overmind.
    const omColor = opsGates ? C.blood : decisions ? C.larva : C.bezel;
    const omSub = opsGates
      ? `${opsGates} ops gate${opsGates === 1 ? '' : 's'}`
      : decisions ? `${decisions} decision${decisions === 1 ? '' : 's'}` : 'human gate';
    const omSubColor = opsGates ? C.bloodFg : decisions ? C.larva : C.faintHi;
    const omTip = ['Overmind — the human merge gate, ops authority, and design authority',
      opsGates ? `${opsGates} Manual Ops Gate${opsGates === 1 ? '' : 's'} active` : 'No active ops gates',
      decisions ? `${decisions} Evolution Chamber decision${decisions === 1 ? '' : 's'} waiting` : 'No open decisions',
      signals ? `${signals} open creep signal${signals === 1 ? '' : 's'}` : ''].filter(Boolean).join('\n');
    out.push(`<g class="z-node overmind"><title>${esc(omTip)}</title>`
      + `<rect x="${OM - OM_S / 2 - 4}" y="${cy - OM_S / 2 - 4}" width="${OM_S + 8}" height="${OM_S + 8}" rx="6" opacity="${opsGates ? '.24' : '.14'}" style="fill:${omColor}"/>`
      + socket(OM, cy, OM_S, omColor, 'overmind', uid, opsGates ? 1.8 : 1.4)
      + nodeLabels(OM, cy + LABEL_DY, 'Overmind', omSub, omSubColor)
      + '</g>');

    // Overlord.
    const olTip = [`Overlord (Gemini) — ${olState}`, ol.doing ? `Doing: ${ol.doing}` : '',
      num(ol.seen) ? `Last seen ${agoText(num(ol.seen))}` : ''].filter(Boolean).join('\n');
    out.push(`<g class="z-node overlord ${olState}"><title>${esc(olTip)}</title>`
      + (olState === 'working' ? aura(OL, cy, OL_S, 5, C.acid, animate) : '')
      + socket(OL, cy, OL_S, olColor, 'overlord', uid, 1.4)
      + nodeLabels(OL, cy + LABEL_DY, 'Overlord', overlordText(sw), olState === 'working' ? C.acid : olState === 'stalled' ? C.larva : C.faintHi)
      + '</g>');

    // Hatchery: bold beveled hub with a dark supply badge above it, clear of the artwork.
    const hxTip = [`Hatchery · ${name}`, `Supply ${sup.used}/${sup.cap}${sup.level === 'full' ? ' (at cap)' : sup.level === 'warn' ? ' (nearing cap)' : ''}`,
      `${counts.working} working · ${counts.blocked} blocked · ${counts.pr_open} PR open · ${counts.queued} larvae · ${counts.done} done`].join('\n');
    const badge = `${sup.used}/${sup.cap}`;
    const bw = 22 + badge.length * 5.8;
    const by = cy - HUB - 17;
    const hubTicks = `M${HX} ${cy - HUB - 3}v4M${HX} ${cy + HUB - 1}v4M${HX - HUB - 3} ${cy}h4M${HX + HUB - 1} ${cy}h4`;
    out.push(`<g class="z-node hatchery${sup.level ? ' ' + sup.level : ''}"><title>${esc(hxTip)}</title>`
      + `<rect class="z-hub" x="${HX - HUB}" y="${cy - HUB}" width="${HUB * 2}" height="${HUB * 2}" rx="5" stroke-width="1.5" style="fill:${C.surface2};stroke:${C.carapace}"/>`
      + `<path class="z-hub-ticks" d="${hubTicks}" fill="none" stroke-width="1.4" style="stroke:${hubColor}"/>`
      + socket(HX, cy, HX_S, hubColor, 'hatchery', uid, 2)
      + `<g class="z-hub-badge"><rect x="${f1(HX - bw / 2)}" y="${by}" width="${f1(bw)}" height="13" rx="2.5" stroke-width="1" style="fill:${WELL};stroke:${hubColor}"/>`
      + `<image href="${esc(sc2Url('supply'))}" x="${f1(HX - bw / 2 + 3)}" y="${by + 1.5}" width="10" height="10" aria-hidden="true"/>`
      + `<text x="${f1(HX - bw / 2 + 16)}" y="${by + 10}" font-size="9.5" font-weight="700" style="fill:${C.fg}">${esc(badge)}</text></g>`
      + nodeLabels(HX, cy + LABEL_DY, 'Hatchery', clip(name, 18), C.faintHi)
      + '</g>');

    // Brood unit nodes.
    units.forEach((u, i) => out.push(renderUnit(u, pos[i].x, pos[i].y, animate, uid, rowGap)));

    if (n === 0) {
      out.push('<g class="z-empty">'
        + `<rect x="${UX}" y="${cy - 11}" width="${U_S}" height="${U_S}" rx="3" fill="none" stroke-width="1.2" stroke-dasharray="2 3" style="stroke:${C.larva}"/>`
        + `<image href="${esc(sc2Url('cocoon'))}" x="${UX + 3}" y="${cy - 8}" width="16" height="16" opacity=".55" aria-hidden="true"/>`
        + `<text x="${UX + U_S + 8}" y="${cy - 2}" font-size="10.5" style="fill:${C.mut}">No brood hatched</text>`
        + `<text x="${UX + U_S + 8}" y="${cy + 10}" font-size="8.5" style="fill:${C.faintHi}">Queue a task to hatch a Drone.</text>`
        + '</g>');
    }

    if (hiddenUnits.length) {
      const hc = broodCounts(hiddenUnits.map(u => u.t));
      const breakdown = [['done', 'done'], ['queued', 'larvae'], ['pr_open', 'merge gate'], ['blocked', 'blocked'], ['working', 'working']]
        .filter(([k]) => hc[k]).map(([k, l]) => `${hc[k]} ${l}`).join(', ');
      // Done/dropped rank last, so overflow is usually finished work; say "more" when it is not.
      const label = `+${hiddenUnits.length} ${hc.done === hiddenUnits.length ? 'archived' : 'more'}`;
      const bwx = 16 + label.length * 5.4;
      out.push(`<g class="z-archived"><title>${esc(`${hiddenUnits.length} lower-priority task${hiddenUnits.length === 1 ? '' : 's'} not plotted (${breakdown}). See the Spawning Pool below.`)}</title>`
        + `<rect x="${f1(HX - bwx / 2)}" y="${H - 22}" width="${f1(bwx)}" height="15" rx="3" stroke-width="1" style="fill:${WELL};stroke:${C.border}"/>`
        + `<text x="${HX}" y="${H - 11.5}" text-anchor="middle" font-size="9" style="fill:${C.mut}">${esc(label)}</text>`
        + '</g>');
    }

    out.push(minimapCorners(H));

    const aria = `Creep topology for swarm ${name}: Overlord ${olState}, supply ${sup.used} of ${sup.cap}, ${sup.tasks.length} task${sup.tasks.length === 1 ? '' : 's'}`;
    // Generate Creep is an ability icon, not a caste, so it bypasses casteUrl (which maps unknowns to cocoon).
    const head = '<div class="z-topo-head">'
      + `<img class="z-ico z-sc2-ico" src="${SC2_BASE}sc2_gen_creep.png" width="15" height="15" alt="" aria-hidden="true"> `
      + '<span class="z-topo-title">Creep Topology</span> '
      + `<span class="z-topo-legend">${legendHtml()}</span>`
      + (hiddenUnits.length ? ` <span class="chip">${n}/${sup.tasks.length} plotted</span>` : '')
      + '</div>';
    return `<div class="z-topo-wrap" data-topo-id="${esc(uid)}">${head}`
      + `<div class="z-topo-scroll" data-topo-scroll="${esc(uid)}" data-hive-scroll="topo:${esc(uid)}">`
      + `<svg class="z-topo-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="100%" preserveAspectRatio="xMidYMid meet" `
      + `role="group" aria-label="${esc(aria)}" font-family="${MONO}">${out.join('')}</svg></div></div>`;
  }

  function unitSelector(el) {
    if (!el || typeof el.matches !== 'function') return '';
    return UNIT_SELS.find(sel => el.matches(sel)) || '';
  }

  function findTopoScroller(uid) {
    if (!uid) return null;
    return document.querySelector(`.z-topo-scroll[data-topo-scroll="${uid}"]`)
      || document.querySelector(`.z-topo-wrap[data-topo-id="${uid}"]`);
  }

  function syncTopoFade(el) {
    if (!el || !el.classList || typeof el.classList.toggle !== 'function') return;
    const moreRight = el.scrollWidth > el.clientWidth + 1 && (el.scrollLeft + el.clientWidth) < (el.scrollWidth - 1);
    el.classList.toggle('z-topo-fade-r', moreRight);
  }

  // The Hive view rebuilds #hive every 5s. Preserve horizontal map scroll, overflow fade state,
  // and the focused map node or selection slot across the synchronous DOM swap via a microtask.
  function keepUnitFocus(uid) {
    if (typeof document === 'undefined' || !document || typeof document.querySelector !== 'function') return;
    const prevWrap = findTopoScroller(uid);
    const prevScrollLeft = prevWrap ? prevWrap.scrollLeft : 0;
    const prev = document.activeElement;
    const sel = unitSelector(prev);
    if (!sel && !prevScrollLeft && !uid) return;
    const id = sel ? String(prev.getAttribute('data-id') || '').replace(/["\\]/g, '\\$&') : '';
    const later = typeof queueMicrotask === 'function' ? queueMicrotask : fn => Promise.resolve().then(fn);
    later(() => {
      const nextWrap = uid ? findTopoScroller(uid) : null;
      if (prevScrollLeft && nextWrap && nextWrap !== prevWrap) nextWrap.scrollLeft = prevScrollLeft;
      if (nextWrap) syncTopoFade(nextWrap);
      if (!sel || prev.isConnected) return;
      const cur = document.activeElement;
      if (cur && cur !== document.body && cur !== document.documentElement) return;
      const next = document.querySelector(`${sel}[data-id="${id}"]`);
      if (next && typeof next.focus === 'function') next.focus({ preventScroll: true });
    });
  }

  // Map nodes and selection slots are role="button"; Enter/Space opens the inspector like a click.
  // hive_panels.js also clicks [role=button][data-hive-act] on these keys (and SVG nodes have no
  // .click()), so stop the event here: one activation per key press, none on repeat or an open drawer.
  if (typeof document !== 'undefined' && document && typeof document.addEventListener === 'function') {
    document.addEventListener('keydown', ev => {
      if (ev.key !== 'Enter' && ev.key !== ' ') return;
      if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
      const el = ev.target;
      if (!unitSelector(el)) return;
      ev.preventDefault();
      if (typeof ev.stopImmediatePropagation === 'function') ev.stopImmediatePropagation();
      if (ev.repeat || document.querySelector('#drawer.on')) return;
      el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    });
    document.addEventListener('scroll', ev => {
      const t = ev && ev.target;
      if (t && t.classList && t.classList.contains('z-topo-scroll')) syncTopoFade(t);
    }, { capture: true, passive: true });
    if (typeof window !== 'undefined' && window && typeof window.addEventListener === 'function') {
      window.addEventListener('resize', () => {
        if (typeof document.querySelectorAll === 'function') {
          document.querySelectorAll('.z-topo-scroll').forEach(syncTopoFade);
        }
      }, { passive: true });
    }
  }

  HiveUI.topology = { renderHeaderCounts, renderSupplyStrip, renderSwarmMap, freshnessChip };
})();
