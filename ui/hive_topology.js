/* Hive topology: header counts, supply cocoon strip, and the creep topology SVG map.
 * Exports window.HiveUI.topology = { renderHeaderCounts, renderSupplyStrip, renderSwarmMap, freshnessChip }.
 * Every dynamic string goes through HiveHost.esc. SVG colors use --z-* variables with hex fallbacks,
 * set through inline style because var() is not reliable inside SVG presentation attributes. */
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
    acid: 'var(--z-acid, #39ff88)',
    creep: 'var(--z-creep, #9b5de5)',
    blood: 'var(--z-blood, #f43f5e)',
    violet: 'var(--z-violet, #c084fc)',
    larva: 'var(--z-larva, #f59e0b)',
    faint: 'var(--z-faint, #75698f)',
    fg: 'var(--z-fg, #efeaf8)',
    mut: 'var(--z-mut, #a99ec2)',
    bg: 'var(--z-bg, #0c0a12)',
    surface: 'var(--z-surface, #14101f)',
    surface2: 'var(--z-surface-2, #1c162b)',
    border: 'var(--z-border, #2e2444)',
  };
  const STATE_COLOR = { working: C.acid, blocked: C.blood, pr_open: C.violet, queued: C.larva, done: C.faint };
  const STATE_RANK = { working: 0, blocked: 1, pr_open: 2, queued: 3, done: 4 };
  const LEGEND = [['working', 'working'], ['blocked', 'blocked'], ['pr_open', 'PR open'], ['queued', 'larvae'], ['done', 'done']];
  const FALLBACK_LABELS = {
    claude: 'Drone · Claude', codex: 'Hydralisk · Codex', gemini: 'Zergling · Gemini',
    overlord: 'Overlord', overmind: 'Overmind', hatchery: 'Hatchery',
  };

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

  /* ---------- header counts ---------- */

  function renderHeaderCounts(sm) {
    const { esc } = host();
    const m = sm || {};
    const used = num(m.total_supply);
    const cap = num(m.max_supply) || MAX_UNITS;
    const items = [
      ['working', `${used}/${cap}`, used, 'supply', icon('cocoon', 12),
        `Supply: ${used} of ${cap} Drone slots in use across active Swarms`],
      ['you', num(m.open_decisions), num(m.open_decisions), 'evolution', icon('evo', 12),
        'Evolution Chamber design decisions waiting on the Overmind'],
      ['you', num(m.open_signals), num(m.open_signals), 'creep signals', icon('creep', 12),
        'Open creep signals (BLOCKED / DESIGN / ESCALATE) from the brood'],
      ['review', num(m.merge_gate_prs), num(m.merge_gate_prs), 'merge gate', icon('pr', 12, true),
        'PRs waiting at the human merge gate'],
      ['idle', num(m.unread_reports), num(m.unread_reports), 'unread reports', icon('report', 12, true),
        'Overlord / Queen / Defiler reports not yet acknowledged'],
    ];
    return items.map(([k, shown, n, label, ico, tip]) =>
      `<span class="count z-count ${k}${n === 0 ? ' zero' : ''}" title="${esc(tip)}">${ico}<b>${esc(shown)}</b>${esc(label)}</span>`
    ).join('');
  }

  /* ---------- supply strip ---------- */

  function freshnessChip(ts, label, warnMins) {
    const { esc } = host();
    const warn = num(warnMins) || 60;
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

  function renderSupplyStrip(s) {
    const { esc } = host();
    const sw = s || {};
    const sup = supplyInfo(sw);
    const lvl = sup.level ? ' ' + sup.level : '';
    let pips = '';
    for (let i = 0; i < sup.cap; i++) {
      if (i >= sup.used) {
        pips += `<span class="z-pip empty" title="${esc(`Empty supply cocoon · slot ${i + 1}/${sup.cap}`)}"></span>`;
        continue;
      }
      const t = sup.active[i];
      if (!t) {
        pips += `<span class="z-pip filled${lvl}" title="${esc(`Supply slot ${i + 1}/${sup.cap} in use`)}"></span>`;
        continue;
      }
      const h = harnessOf(t);
      const lv = liveOf(t);
      const tip = `#${t.id} ${t.assignee || 'unassigned'} (${t.harness || 'any'}) — ${t.title || 'untitled'}`
        + (lv.doing ? `\n${lv.state === 'stalled' ? 'stalled' : 'doing'}: ${lv.doing}` : '');
      pips += `<span class="z-pip filled${h ? ' ' + h : ''}${lvl}" title="${esc(tip)}"></span>`;
    }
    const c = broodCounts(sup.tasks);
    const supplyTip = `${sup.used} of ${sup.cap} supply cocoons filled`
      + (sup.level === 'full' ? ' — at cap, no new Drones can hatch' : sup.level === 'warn' ? ' — nearing cap' : '');
    const vitals = [
      swarmStatusChip(sw),
      overlordChip(sw),
      freshnessChip(sw.last_report_at, '1h report', 70),
      freshnessChip(sw.last_meta_at, '2h meta', 130),
      broodChip(c.working, 'working', 'ok', 'Drones claimed, in progress, or with a live process'),
      broodChip(c.pr_open, 'PR open', 'merged', 'Tasks with a PR open'),
      broodChip(c.blocked, 'blocked', 'bad', 'Blocked tasks that need the Overlord'),
      broodChip(c.queued, 'larvae', 'warn', 'Queued and proposed tasks'),
    ].join('');
    return `<span class="z-supply-strip${lvl}">`
      + `<span class="z-pips${lvl}" role="img" aria-label="${esc(supplyTip)}">${pips}</span>`
      + `<span class="supply${lvl}" title="${esc(supplyTip)}">${sup.used}/${sup.cap} supply</span>`
      + `<span class="z-vitals">${vitals}</span>`
      + '</span>';
  }

  /* ---------- creep topology map ---------- */

  function curve(x1, y1, x2, y2, bend) {
    const dx = (x2 - x1) * 0.5;
    return `M${f1(x1)} ${f1(y1)} C${f1(x1 + dx)} ${f1(y1 - bend)} ${f1(x2 - dx)} ${f1(y2 + bend)} ${f1(x2)} ${f1(y2)}`;
  }

  function hexPoints(cx, cy, r) {
    const pts = [];
    for (let i = 0; i < 6; i++) {
      const a = Math.PI / 3 * i;
      pts.push(f1(cx + r * Math.cos(a)) + ',' + f1(cy + r * Math.sin(a)));
    }
    return pts.join(' ');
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

  function halo(cx, cy, r0, r1, color) {
    return `<circle class="z-halo" cx="${f1(cx)}" cy="${f1(cy)}" r="${r0}" fill="none" stroke-width="2" style="stroke:${color}">`
      + `<animate attributeName="r" values="${r0};${r1}" dur="2.5s" repeatCount="indefinite"/>`
      + '<animate attributeName="opacity" values=".75;0" dur="2.5s" repeatCount="indefinite"/></circle>';
  }

  function nodeIcon(kind, cx, cy, size, color, fallbackR) {
    const ico = icon(kind, size);
    if (ico) {
      return `<g transform="translate(${f1(cx - size / 2)} ${f1(cy - size / 2)})" style="color:${color}">${ico}</g>`;
    }
    return `<circle cx="${f1(cx)}" cy="${f1(cy)}" r="${fallbackR}" style="fill:${color}"/>`;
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

  function renderUnit(u, ux, uy, animate) {
    const { esc } = host();
    const t = u.t;
    const st = u.st;
    const h = harnessOf(t);
    const status = statusOf(t);
    const lv = liveOf(t);
    const color = STATE_COLOR[st];
    const classes = ['z-node', 'unit', st];
    if (status && status !== st) classes.push(status);
    classes.push(h || 'unknown');
    if (lv.state === 'stalled') classes.push('stalled');
    const lx = ux + 16;
    const titleChars = Math.max(8, Math.floor((W - 10 - lx) / 6.3));
    const metaChars = Math.max(8, Math.floor((W - 10 - lx) / 5.1));
    const detail = unitDetail(t, st);
    const casteShort = casteLabel(h || t.harness).split(' · ')[0];
    const meta = [casteShort, unitStatusText(t, st), detail].filter(Boolean).join(' · ');
    const aria = `Inspect task #${t.id}: ${t.title || 'untitled'} (${unitStatusText(t, st)})`;
    let g = `<g class="${esc(classes.join(' '))}" data-hive-act="inspect" data-id="${esc(t.id)}" role="button" tabindex="0" `
      + `aria-label="${esc(aria)}" cursor="pointer"${st === 'done' ? ' opacity=".72"' : ''}>`
      + `<title>${esc(unitTooltip(t, st))}</title>`
      + `<rect class="z-hit" x="${f1(ux - 14)}" y="${f1(uy - 13)}" width="${f1(W - 6 - (ux - 14))}" height="26" rx="6" fill="transparent"/>`;
    if (st === 'working' && animate) g += halo(ux, uy, 10, 17, color);
    g += `<circle cx="${f1(ux)}" cy="${f1(uy)}" r="10" stroke-width="2" style="fill:${C.surface};stroke:${color}"/>`
      + nodeIcon(h || 'unknown', ux, uy, 13, color, 3.5);
    if (st === 'blocked') {
      g += `<circle cx="${f1(ux + 8)}" cy="${f1(uy - 8)}" r="4.5" style="fill:${C.blood}"/>`
        + `<text x="${f1(ux + 8)}" y="${f1(uy - 5.2)}" text-anchor="middle" font-size="7.5" font-weight="800" style="fill:${C.bg}">!</text>`;
    }
    g += `<text x="${f1(lx)}" y="${f1(uy - 1.5)}" font-size="10.5" style="fill:${st === 'done' ? C.mut : C.fg}">${esc(clip(`#${t.id} ${t.title || 'untitled'}`, titleChars))}</text>`
      + `<text x="${f1(lx)}" y="${f1(uy + 9.5)}" font-size="8.5" style="fill:${st === 'done' || st === 'queued' ? C.faint : color}">${esc(clip(meta, metaChars))}</text>`
      + '</g>';
    return g;
  }

  function legendHtml() {
    return LEGEND.map(([st, label]) => `<span class="z-legend ${st}">${dot(STATE_COLOR[st], 3)} ${label}</span>`).join(' ');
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
    const rowGap = n <= 5 ? 30 : 28;
    const span = n > 1 ? (n - 1) * rowGap : 0;
    const H = n === 0 ? 130 : Math.max(185, span + 70);
    const cy = n === 0 ? 54 : Math.round(H / 2) - 4;
    const uid = 'zt-' + (String(sw.id == null ? sw.name || '' : sw.id).replace(/[^A-Za-z0-9_-]/g, '').slice(0, 24) || 'swarm');
    keepUnitFocus(uid);
    const OM = 50;
    const OL = 168;
    const HX = 298;
    const name = String(sw.name || 'swarm');
    const ol = sw.overlord_live || {};
    const olState = overlordState(sw);
    const olColor = olState === 'working' ? C.acid : C.creep;
    const decisions = Array.isArray(sw.open_decisions) ? sw.open_decisions.length : 0;
    const signals = Array.isArray(sw.open_signals) ? sw.open_signals.length : 0;
    const counts = broodCounts(sup.tasks);
    const hexColor = sup.level === 'full' ? C.blood : sup.level === 'warn' ? C.larva : C.creep;

    const out = [];
    out.push(`<defs><radialGradient id="${uid}-creep" cx="50%" cy="50%" r="50%">`
      + `<stop offset="0%" style="stop-color:${C.creep};stop-opacity:.32"/>`
      + `<stop offset="55%" style="stop-color:${C.creep};stop-opacity:.10"/>`
      + `<stop offset="100%" style="stop-color:${C.creep};stop-opacity:0"/></radialGradient></defs>`);
    out.push(`<rect class="z-topo-bg" x="0" y="0" width="${W}" height="${H}" rx="10" style="fill:${C.bg}"/>`);
    const creepR = 78 + n * 13;
    out.push(`<ellipse class="z-creep" cx="${HX + 40}" cy="${cy}" rx="${f1(creepR * 1.5)}" ry="${f1(Math.min(creepR, H / 2 + 24))}" fill="url(#${uid}-creep)"/>`);
    out.push(`<ellipse class="z-creep" cx="${(OM + HX) / 2}" cy="${cy}" rx="170" ry="42" opacity=".7" fill="url(#${uid}-creep)"/>`);

    // Spine tendrils: Overmind → Overlord → Hatchery.
    const spineKind = olState === 'working' ? 'active' : 'idle';
    out.push(tendril(curve(OM + 20, cy, OL - 18, cy, 12), spineKind, 'spine', olColor, animate));
    out.push(tendril(curve(OL + 18, cy, HX - 27, cy, -12), spineKind, 'spine', olColor, animate));

    // Brood tendrils fan out from the Hatchery along a gentle arc.
    const pos = units.map((u, i) => {
      const tt = n === 1 ? 0.5 : i / (n - 1);
      return { x: 452 + 26 * (1 - Math.pow(2 * tt - 1, 2)), y: cy - span / 2 + i * rowGap };
    });
    units.forEach((u, i) => {
      const kind = u.st === 'working' ? 'active' : u.st === 'blocked' ? 'blocked' : 'idle';
      out.push(tendril(curve(HX + 27, cy, pos[i].x - 11, pos[i].y, 0), kind, u.st, STATE_COLOR[u.st], animate));
    });
    if (n === 0) {
      out.push(tendril(curve(HX + 27, cy, 424, cy, 0), 'idle', 'queued', C.faint, false));
    }

    // Overmind.
    const omTip = ['Overmind — the human merge gate and design authority',
      decisions ? `${decisions} Evolution Chamber decision${decisions === 1 ? '' : 's'} waiting` : 'No open decisions',
      signals ? `${signals} open creep signal${signals === 1 ? '' : 's'}` : ''].filter(Boolean).join('\n');
    out.push(`<g class="z-node overmind"><title>${esc(omTip)}</title>`
      + `<circle cx="${OM}" cy="${cy}" r="25" opacity=".12" style="fill:${C.violet}"/>`
      + `<circle cx="${OM}" cy="${cy}" r="19" stroke-width="1.8" style="fill:${C.surface2};stroke:${C.violet}"/>`
      + nodeIcon('overmind', OM, cy, 22, C.violet, 6)
      + nodeLabels(OM, cy + 36, 'Overmind', decisions ? `${decisions} decision${decisions === 1 ? '' : 's'}` : 'human gate', decisions ? C.larva : C.faint)
      + '</g>');

    // Overlord.
    const olSub = overlordText(sw);
    const olTip = [`Overlord (Gemini) — ${olState}`, ol.doing ? `Doing: ${ol.doing}` : '',
      num(ol.seen) ? `Last seen ${agoText(num(ol.seen))}` : ''].filter(Boolean).join('\n');
    let olG = `<g class="z-node overlord ${olState}"><title>${esc(olTip)}</title>`;
    if (olState === 'working') {
      olG += `<circle cx="${OL}" cy="${cy}" r="23" opacity=".18" style="fill:${C.acid}"/>`;
      if (animate) olG += halo(OL, cy, 17, 28, C.acid);
    }
    olG += `<circle cx="${OL}" cy="${cy}" r="17" stroke-width="2" style="fill:${C.surface2};stroke:${olColor}"/>`
      + nodeIcon('overlord', OL, cy, 20, olColor, 5)
      + nodeLabels(OL, cy + 34, 'Overlord', olSub, olState === 'working' ? C.acid : olState === 'stalled' ? C.larva : C.faint)
      + '</g>';
    out.push(olG);

    // Hatchery hub.
    const hxTip = [`Hatchery · ${name}`, `Supply ${sup.used}/${sup.cap}${sup.level === 'full' ? ' (at cap)' : sup.level === 'warn' ? ' (nearing cap)' : ''}`,
      `${counts.working} working · ${counts.blocked} blocked · ${counts.pr_open} PR open · ${counts.queued} larvae · ${counts.done} done`].join('\n');
    out.push(`<g class="z-node hatchery${sup.level ? ' ' + sup.level : ''}"><title>${esc(hxTip)}</title>`
      + `<polygon points="${hexPoints(HX, cy, 27)}" stroke-width="2" style="fill:${C.surface2};stroke:${hexColor}"/>`
      + `<polygon points="${hexPoints(HX, cy, 21)}" fill="none" stroke-width="1" opacity=".45" style="stroke:${C.creep}"/>`
      + `<text x="${HX}" y="${cy + 4}" text-anchor="middle" font-size="12" font-weight="700" style="fill:${C.fg}">${sup.used}/${sup.cap}</text>`
      + nodeLabels(HX, cy + 42, 'Hatchery', clip(name, 18), C.faint)
      + '</g>');

    // Brood unit nodes.
    units.forEach((u, i) => out.push(renderUnit(u, pos[i].x, pos[i].y, animate)));

    if (n === 0) {
      out.push('<g class="z-empty">'
        + `<circle cx="433" cy="${cy}" r="8" fill="none" stroke-width="1.3" stroke-dasharray="2 3" style="stroke:${C.larva}"/>`
        + `<text x="452" y="${cy - 2}" font-size="10.5" style="fill:${C.mut}">No brood hatched</text>`
        + `<text x="452" y="${cy + 10}" font-size="8.5" style="fill:${C.faint}">Queue a task to hatch a Drone.</text>`
        + '</g>');
    }

    if (hiddenUnits.length) {
      const hc = broodCounts(hiddenUnits.map(u => u.t));
      const breakdown = [['done', 'done'], ['queued', 'larvae'], ['pr_open', 'merge gate'], ['blocked', 'blocked'], ['working', 'working']]
        .filter(([k]) => hc[k]).map(([k, l]) => `${hc[k]} ${l}`).join(', ');
      // Done/dropped rank last, so overflow is usually finished work; say "more" when it is not.
      const label = `+${hiddenUnits.length} ${hc.done === hiddenUnits.length ? 'archived' : 'more'}`;
      const bw = 16 + label.length * 5.4;
      out.push(`<g class="z-archived"><title>${esc(`${hiddenUnits.length} lower-priority task${hiddenUnits.length === 1 ? '' : 's'} not plotted (${breakdown}). See the Spawning Pool below.`)}</title>`
        + `<rect x="${f1(HX - bw / 2)}" y="${H - 25}" width="${f1(bw)}" height="16" rx="8" stroke-width="1" style="fill:${C.surface2};stroke:${C.border}"/>`
        + `<text x="${HX}" y="${H - 14}" text-anchor="middle" font-size="9" style="fill:${C.mut}">${esc(label)}</text>`
        + '</g>');
    }

    const aria = `Creep topology for swarm ${name}: Overlord ${olState}, supply ${sup.used} of ${sup.cap}, ${sup.tasks.length} task${sup.tasks.length === 1 ? '' : 's'}`;
    const head = `<div class="z-topo-head">${icon('topology', 14, true)} <span class="z-topo-title">Creep Topology</span> `
      + `<span class="z-topo-legend">${legendHtml()}</span>`
      + (hiddenUnits.length ? ` <span class="chip">${n}/${sup.tasks.length} plotted</span>` : '')
      + '</div>';
    return `<div class="z-topo-wrap" data-topo-id="${esc(uid)}" data-hive-scroll="topo:${esc(uid)}">${head}`
      + `<svg class="z-topo-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="100%" preserveAspectRatio="xMidYMid meet" `
      + `role="group" aria-label="${esc(aria)}" font-family="${MONO}">${out.join('')}</svg></div>`;
  }

  // The Hive view rebuilds #hive every 5s. Preserve horizontal map scroll and focused unit node
  // across the synchronous DOM swap via a microtask.
  function keepUnitFocus(uid) {
    if (typeof document === 'undefined' || !document || typeof document.querySelector !== 'function') return;
    const prevWrap = uid ? document.querySelector(`.z-topo-wrap[data-topo-id="${uid}"]`) : null;
    const prevScrollLeft = prevWrap ? prevWrap.scrollLeft : 0;
    const prev = document.activeElement;
    const keepFocus = !!(prev && typeof prev.matches === 'function' && prev.matches('.z-node[data-hive-act]'));
    if (!keepFocus && !prevScrollLeft) return;
    const id = keepFocus ? String(prev.getAttribute('data-id') || '').replace(/["\\]/g, '\\$&') : '';
    const later = typeof queueMicrotask === 'function' ? queueMicrotask : fn => Promise.resolve().then(fn);
    later(() => {
      if (prevScrollLeft && uid) {
        const nextWrap = document.querySelector(`.z-topo-wrap[data-topo-id="${uid}"]`);
        if (nextWrap && nextWrap !== prevWrap) nextWrap.scrollLeft = prevScrollLeft;
      }
      if (!keepFocus || prev.isConnected) return;
      const cur = document.activeElement;
      if (cur && cur !== document.body && cur !== document.documentElement) return;
      const next = document.querySelector(`.z-node[data-hive-act][data-id="${id}"]`);
      if (next && typeof next.focus === 'function') next.focus({ preventScroll: true });
    });
  }

  // Unit nodes are role="button"; let Enter/Space open the inspector like a click does.
  if (typeof document !== 'undefined' && document && typeof document.addEventListener === 'function') {
    document.addEventListener('keydown', ev => {
      if (ev.key !== 'Enter' && ev.key !== ' ') return;
      const el = ev.target;
      if (!el || typeof el.matches !== 'function' || !el.matches('.z-node[data-hive-act]')) return;
      ev.preventDefault();
      if (ev.repeat || document.querySelector('#drawer.on')) return;
      el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    });
  }

  HiveUI.topology = { renderHeaderCounts, renderSupplyStrip, renderSwarmMap, freshnessChip };
})();
