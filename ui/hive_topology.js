/* Hive topology: plain global header metrics, the SC2 Heart of the Swarm unit selection grid behind the
 * team head's Supply disclosure, team vitals (Overlord heartbeat, report freshness, pause reason) for the
 * Team details disclosure, and the compact tactical Creep Topology diagram behind the Topology disclosure.
 * Exports window.HiveUI.topology = { renderHeaderCounts, renderSupplyStrip, renderSwarmMap, freshnessChip,
 *   renderTeamVitals, supplyInfo, overlordState, overlordText }.
 * Every dynamic string goes through HiveHost.esc. SVG colors use --z-* variables with hex fallbacks,
 * set through inline style because var() is not reliable inside SVG presentation attributes.
 * Unit art is the Blizzard HotS icon set under /static/hive/: HiveUI.icons.casteUrl when the icon module
 * provides it (it already swaps animated files for static PNGs under reduced motion), else the local map. */
(function () {
  'use strict';
  const HiveUI = (window.HiveUI = window.HiveUI || {});

  const MIN_W = 680;  // the diagram's minimum width; wider panels give the labels the extra room
  const MAX_UNITS = 10;
  const PITCH = 32;        // unit row pitch in the map (CSS px at actual size)
  const PITCH_COARSE = 44; // touch: every unit row is a full 44px target
  const ACTIVE = { claimed: 1, in_progress: 1 };
  const HARNESSES = { claude: 1, codex: 1, gemini: 1 };
  const STATUSES = { proposed: 1, queued: 1, claimed: 1, in_progress: 1, pr_open: 1, blocked: 1, done: 1, dropped: 1 };
  const C = {
    acid: 'var(--z-acid, #77e391)',
    amber: 'var(--z-amber, #ffb85c)',
    blood: 'var(--z-blood, #e0486a)',
    bloodFg: 'var(--z-blood-fg, #ff8293)',
    violet: 'var(--z-violet, #d2aeff)',
    faint: 'var(--z-faint, #aea2a5)',
    fg: 'var(--z-fg, #f4ede4)',
    mut: 'var(--z-mut, #cec2ba)',
    edge: 'var(--z-edge, #94828b)',
    line: 'var(--z-border, #3c333e)',
    well: 'var(--z-well, #0b090d)',
  };
  const STATE_COLOR = { working: C.acid, blocked: C.bloodFg, pr_open: C.violet, queued: C.amber, done: C.faint };
  const STATE_RANK = { working: 0, blocked: 1, pr_open: 2, queued: 3, done: 4 };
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
  // Reduced-motion stand-ins for the local fallback map (hive_icons.js handles the normal path).
  const STILL = { 'sc2_creep.gif': 'sc2_gen_creep.png', 'sc2_supply.gif': 'sc2_overlord.png', 'sc2_cocoon.gif': 'sc2_pool.png' };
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

  function coarsePointer() {
    try {
      return typeof window !== 'undefined' && !!window && typeof window.matchMedia === 'function'
        && !!window.matchMedia('(pointer: coarse)').matches;
    } catch (e) {
      return false;
    }
  }

  function reducedMotion() {
    try {
      if (HiveUI.motion && typeof HiveUI.motion.reduced === 'function') return !!HiveUI.motion.reduced();
      return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    } catch (e) {
      return false;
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
    const file = Object.prototype.hasOwnProperty.call(SC2_ICONS, k) ? SC2_ICONS[k] : SC2_ICONS.unknown;
    return SC2_BASE + (reducedMotion() && STILL[file] ? STILL[file] : file);
  }

  // Decorative HotS icon for HTML contexts (selection grid).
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

  // Supply is occupancy: claimed / in-progress / live-process tasks against the real cap (1..10).
  function supplyInfo(s) {
    const tasks = Array.isArray(s && s.tasks) ? s.tasks.filter(t => t && typeof t === 'object') : [];
    const active = rankUnits(tasks.filter(isActive)).map(u => u.t);
    const cap = Math.max(1, Math.min(MAX_UNITS, Math.round(num(s && s.max_supply)) || MAX_UNITS));
    // active_supply is the backend's count; trust it if the task list was filtered for display.
    const used = Math.max(active.length, Math.round(num(s && s.active_supply)));
    const level = used >= cap ? 'full' : used / cap >= 0.8 ? 'warn' : '';
    return { tasks, active, cap, used, level };
  }

  function openPrs(t) {
    return Array.isArray(t && t.prs) ? t.prs.filter(p => p && p.number && p.state === 'OPEN') : [];
  }

  function mergedPrs(t) {
    return Array.isArray(t && t.prs) ? t.prs.filter(p => p && p.number && p.state === 'MERGED') : [];
  }

  // Activity, not allocation (supplyInfo keeps slot occupancy). Working needs a confirmed heartbeat; a live
  // process whose heartbeat went stale is stalled; a claimed task with no heartbeat is merely in progress.
  // A PR follow-up task with no OPEN PR is a follow-up, never an open PR.
  function activityOf(t) {
    if (t.status === 'blocked') return 'blocked';
    if (isActive(t)) {
      const st = liveOf(t).state;
      return st === 'working' ? 'working' : st === 'stalled' ? 'stalled' : 'active';
    }
    if (t.status === 'pr_open') return openPrs(t).length ? 'pr_task' : 'follow_up';
    if (t.status === 'done' || t.status === 'dropped') return 'done';
    return 'queued';
  }

  // Per-activity task counts, plus open PRs counted once each by repo and number.
  function broodCounts(tasks) {
    const c = { working: 0, stalled: 0, active: 0, blocked: 0, pr_task: 0, follow_up: 0, merged_follow_up: 0, queued: 0, done: 0, prs_open: 0 };
    const open = new Set();
    tasks.forEach(t => {
      const a = activityOf(t);
      c[a] += 1;
      if (a === 'follow_up' && mergedPrs(t).length) c.merged_follow_up += 1;
      openPrs(t).forEach(p => open.add(`${p.repo || p.url || ''}#${p.number}`));
    });
    c.prs_open = open.size;
    return c;
  }

  // "1 working · 1 stalled · 1 PR open · 1 blocked · 1 larva": nonzero parts only, with honest plurals.
  function broodParts(c) {
    const plainFollow = c.follow_up - c.merged_follow_up;
    return [
      ['working', c.working, 'working', 'working'],
      ['stalled', c.stalled, 'stalled', 'stalled'],
      ['active', c.active, 'in progress', 'in progress'],
      ['pr_open', c.prs_open, 'PR open', 'PR open'],
      ['follow_up', c.merged_follow_up, 'merged follow-up', 'merged follow-ups'],
      ['follow_up', plainFollow, 'follow-up', 'follow-ups'],
      ['blocked', c.blocked, 'blocked', 'blocked'],
      ['queued', c.queued, 'larva', 'larvae'],
      ['done', c.done, 'done', 'done'],
    ].filter(([, n]) => n > 0).map(([k, n, one, many]) => [k, n, n === 1 ? one : many]);
  }

  /* ---------- header: the two plain global metrics ---------- */

  function renderHeaderCounts(sm) {
    const { esc } = host();
    const m = sm || {};
    const used = num(m.total_supply);
    const cap = num(m.max_supply);
    const gate = num(m.merge_gate_prs);
    return `<span class="count z-count" title="${esc(`Supply: ${used} of ${cap} Drone slots in use across active teams`)}">`
      + `<span class="z-count-k">Supply</span> <b>${esc(`${used}/${cap}`)}</b></span>`
      + `<span class="count z-count" title="${esc('PRs waiting at the human merge gate across all efforts')}">`
      + `<span class="z-count-k">Merge gate</span> <b>${esc(gate)}</b><span class="z-count-s"> · all efforts</span></span>`;
  }

  /* ---------- team vitals (Team details disclosure) ---------- */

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
      return `<span class="chip z-fresh warn" title="${esc(label + ': none posted yet')}">${esc(label)}: never posted</span>`;
    }
    const mins = Math.max(0, (Date.now() / 1000 - num(ts)) / 60);
    const cls = mins <= warn ? 'ok' : mins <= warn * 2 ? 'warn' : 'bad';
    const word = cls === 'ok' ? '' : cls === 'warn' ? ' · late' : ' · overdue';
    const tip = `${label}: last posted ${agoText(ts)} (expected every ${Math.round(warn)} min or sooner)`;
    return `<span class="chip z-fresh ${cls}" title="${esc(tip)}">${esc(label)}: ${esc(agoText(ts))}${word}</span>`;
  }

  function overlordState(s) {
    const ol = (s && s.overlord_live) || {};
    if (ol.state === 'working') return 'working';
    if (ol.state === 'stalled') return 'stalled';
    return num(ol.seen) ? 'idle' : 'offline';
  }

  // Short heartbeat text shared by the team head, Team details and the map's Overlord node.
  function overlordText(s) {
    const state = overlordState(s);
    const seen = num(((s && s.overlord_live) || {}).seen);
    if (state === 'stalled') return seen ? 'stalled · ' + agoText(seen) : 'stalled';
    if (state === 'idle') return 'idle · ' + agoText(seen);
    if (state === 'offline') return s && s.overlord_session ? 'no heartbeat' : 'offline';
    return seen ? 'working · ' + agoText(seen) : 'working';
  }

  // Hourly 70 min / 2h-meta 130 min thresholds (severe after 2×). report_gate skips and inactive teams pause
  // each chip independently, with the reason and the last time posted.
  function renderTeamVitals(s) {
    const { esc } = host();
    const sw = s || {};
    const rg = (sw.report_gate && typeof sw.report_gate === 'object') ? sw.report_gate : null;
    const inactiveReason = sw.status && sw.status !== 'active' ? `team ${sw.status}` : '';
    const hourlyPaused = inactiveReason || (rg && rg.skip_hourly ? (rg.reason || 'waiting on Overmind') : '');
    const metaPaused = inactiveReason || (rg && rg.skip_meta ? (rg.reason || 'waiting on Overmind') : '');
    const ol = sw.overlord_live || {};
    const olState = overlordState(sw);
    const rows = [
      ['Overlord', `<span class="z-ol-word ${esc(olState)}">${esc(overlordText(sw))}</span>${ol.doing ? ` <span class="z-kv-sub">${esc(ol.doing)}</span>` : ''}`],
      ['Reports', freshnessChip(sw.last_report_at, '1h report', 70, hourlyPaused) + ' '
        + freshnessChip(sw.last_meta_at, '2h meta', 130, metaPaused)],
      ['Status', `<span class="z-team-status ${esc(sw.status || 'unknown')}">${esc(sw.status || 'unknown')}</span>`
        + (rg && rg.waiting_on_overmind && rg.reason ? ` <span class="z-kv-sub">${esc(rg.reason)}</span>` : '')],
    ];
    return `<dl class="z-kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join('')}</dl>`;
  }

  /* ---------- supply: SC2 unit selection grid (one row, actual cap) ---------- */

  function pipSlot(t, i, cap, lvl) {
    const { esc } = host();
    if (!t) {
      return `<span class="${classes('z-pip', 'filled', 'unknown', lvl)}" title="${esc(`Supply slot ${i + 1}/${cap} in use`)}">`
        + sc2Img('cocoon', 26, 'z-pip-ico', true) + '</span>';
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
    return `<span class="${classes('z-pip', 'filled', h || 'unknown', cond, lvl)}" data-focus-origin="supply:${esc(t.id)}:inspect" data-hive-act="inspect" data-id="${esc(t.id)}" data-v="supply-slot" `
      + `role="button" tabindex="0" title="${esc(tip)}" aria-label="${esc(aria)}">`
      + sc2Img(h || 'unknown', 26, 'z-pip-ico', true) + '</span>';
  }

  function renderSupplyStrip(s) {
    const { esc } = host();
    const sw = s || {};
    const sup = supplyInfo(sw);
    let pips = '';
    for (let i = 0; i < sup.cap; i++) {
      pips += i >= sup.used
        ? `<span class="z-pip empty" title="${esc(`Empty supply slot ${i + 1}/${sup.cap}`)}"></span>`
        : pipSlot(sup.active[i], i, sup.cap, sup.level);
    }
    const note = sup.level === 'full' ? 'at cap · no new Drones can hatch' : sup.level === 'warn' ? 'nearing cap' : '';
    const supplyTip = `${sup.used} of ${sup.cap} supply slots filled` + (note ? ' — ' + note : '');
    const sep = '<span class="z-sep" aria-hidden="true"> · </span>';
    const brood = broodParts(broodCounts(sup.tasks))
      .map(([k, n, l]) => `${sep}<span class="z-brood-n ${k}"><b>${n}</b> ${esc(l)}</span>`).join('');
    return `<div class="z-supply-grid${sup.level ? ' ' + sup.level : ''}">`
      + `<span class="z-pips z-sc2-grid" role="group" aria-label="${esc('Unit selection: ' + supplyTip)}">${pips}</span>`
      + `<span class="z-supply-note"><b>${sup.used}/${sup.cap}</b> supply${note ? `${sep}<span class="z-supply-warn">${esc(note)}</span>` : ''}${brood}</span>`
      + '</div>';
  }

  /* ---------- creep topology: compact tactical diagram ---------- */

  // Spine and node geometry (viewBox units == CSS px; the SVG renders at actual size and scrolls locally).
  const OM = 40;
  const OL = 146;
  const HX = 256;
  const UX = 372;
  const S = 32;   // spine node frame
  const U = 24;   // unit frame
  const LABEL_DY = 32;

  function curve(x1, y1, x2, y2, bend) {
    const dx = (x2 - x1) * 0.5;
    return `M${f1(x1)} ${f1(y1)} C${f1(x1 + dx)} ${f1(y1 - bend)} ${f1(x2 - dx)} ${f1(y2 + bend)} ${f1(x2)} ${f1(y2)}`;
  }

  const TENDRIL_DASH = { queued: '3 4', done: '1 4' };

  function tendril(d, tag, color, strong) {
    const dash = TENDRIL_DASH[tag] ? ` stroke-dasharray="${TENDRIL_DASH[tag]}"` : '';
    return `<path class="z-tendril ${tag}" d="${d}" fill="none" stroke-width="${strong ? 1.6 : 1.2}" stroke-linecap="round"${dash} opacity="${strong ? '.9' : '.6'}" style="stroke:${color}"/>`;
  }

  // One framed HotS icon: a single 1px state rim around the unit art. No inner bevels or sockets.
  function frame(cx, cy, s, color, kind, uid) {
    const { esc } = host();
    const x = cx - s / 2;
    const y = cy - s / 2;
    return `<rect class="z-frame" x="${f1(x)}" y="${f1(y)}" width="${s}" height="${s}" rx="4" stroke-width="1" style="fill:${C.well};stroke:${color}"/>`
      + `<image class="z-sc2-img" href="${esc(sc2Url(kind))}" x="${f1(x + 1)}" y="${f1(y + 1)}" width="${s - 2}" height="${s - 2}" `
      + `preserveAspectRatio="xMidYMid slice" clip-path="url(#${uid}-clip)" aria-hidden="true"/>`;
  }

  function nodeLabels(cx, cy, name, sub, subColor) {
    const { esc } = host();
    return `<text x="${f1(cx)}" y="${f1(cy)}" text-anchor="middle" font-size="12" font-weight="600" style="fill:${C.fg}">${esc(name)}</text>`
      + (sub ? `<text x="${f1(cx)}" y="${f1(cy + 15)}" text-anchor="middle" font-size="12" style="fill:${subColor || C.mut}">${esc(sub)}</text>` : '');
  }

  function prTrouble(p) {
    const w = [];
    if (p.mergeable === 'CONFLICTING') w.push('conflict');
    if (p.checks === 'fail') w.push('checks failed');
    if (p.review === 'CHANGES_REQUESTED') w.push('changes requested');
    return w;
  }

  const ACTIVITY_WORD = { working: 'working', stalled: 'stalled', active: 'in progress', blocked: 'blocked' };

  // The part of a unit's second line that must never be trimmed: its state and complete PR identifiers.
  function unitStatusText(t, st) {
    const a = activityOf(t);
    if (ACTIVITY_WORD[a]) return ACTIVITY_WORD[a];
    if (st === 'pr_open') {
      const open = openPrs(t);
      if (open.length) {
        const bad = open.flatMap(prTrouble);
        const words = bad.filter((x, i) => bad.indexOf(x) === i);
        return open.map(p => 'PR #' + p.number).join(' · ') + ' · ' + (words.length ? words.join(' · ') : 'open');
      }
      const merged = mergedPrs(t);
      return merged.length ? `merged PR #${merged[merged.length - 1].number} · follow-up` : 'follow-up';
    }
    if (st === 'done') return t.status === 'dropped' ? 'dropped' : 'done';
    return t.status === 'proposed' ? 'proposed' : 'larva';
  }

  // Trimmable prose after the identifiers.
  function unitDetail(t, st) {
    const lv = liveOf(t);
    if (st === 'working') return lv.doing || '';
    if (st === 'blocked') return t.blocker || '';
    if (st === 'pr_open') return openPrs(t).length ? '' : (t.branch || '');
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

  // A working Drone whose heartbeat went stale reads amber everywhere: frame, tendril, text.
  function isStalled(u) {
    return u.st === 'working' && liveOf(u.t).state === 'stalled';
  }

  function unitColor(u) {
    if (isStalled(u)) return C.amber;
    if (u.st === 'pr_open') {
      const open = openPrs(u.t);
      if (!open.length) return C.mut; // follow-up only: nothing open on GitHub
      if (open.some(p => prTrouble(p).length)) return C.bloodFg;
    }
    return STATE_COLOR[u.st];
  }

  // A brood unit row: framed 24px caste art, then title and a worded state line. Hit area = one pitch.
  // Identifiers are reserved first; prose is trimmed; the caste moves to the tooltip when space is tight.
  function renderUnit(u, ux, uy, uid, W, pitch) {
    const { esc } = host();
    const t = u.t;
    const st = u.st;
    const h = harnessOf(t);
    const status = statusOf(t);
    const lv = liveOf(t);
    const color = unitColor(u);
    const cls = classes('z-node', 'unit', st, status !== st && status, h || 'unknown', lv.state === 'stalled' && 'stalled');
    const lx = ux + U / 2 + 8;
    // Measured system-font advance at actual size: ~6.4px (12.5px semibold titles), ~5.9px (12px meta).
    const titleChars = Math.max(10, Math.floor((W - 12 - lx) / 6.4));
    const metaChars = Math.max(10, Math.floor((W - 12 - lx) / 5.9));
    const casteShort = casteLabel(h || t.harness).split(' · ')[0];
    const ident = unitStatusText(t, st);
    const prose = unitDetail(t, st);
    const room = metaChars - ident.length;
    const withCaste = room >= casteShort.length + 3 + (prose ? 3 + 16 : 0) && casteShort.toLowerCase() !== ident.toLowerCase();
    const left = room - (withCaste ? casteShort.length + 3 : 0) - 3;
    const meta = [ident, withCaste ? casteShort : '', prose && left >= 8 ? clip(prose, left) : ''].filter(Boolean).join(' · ');
    const aria = `Inspect task #${t.id}: ${t.title || 'untitled'} (${ident})`;
    const titleFill = st === 'done' ? C.mut : C.fg;
    const metaFill = st === 'done' || st === 'queued' ? C.mut : color;
    return `<g class="${esc(cls)}" data-focus-origin="map:${esc(t.id)}:inspect" data-hive-act="inspect" data-id="${esc(t.id)}" role="button" tabindex="0" `
      + `aria-label="${esc(aria)}" cursor="pointer">`
      + `<title>${esc(unitTooltip(t, st))}</title>`
      + `<rect class="z-hit" x="${f1(ux - U / 2 - 4)}" y="${f1(uy - pitch / 2)}" width="${f1(W - 4 - (ux - U / 2 - 4))}" height="${pitch}" rx="4" fill="transparent"/>`
      + frame(ux, uy, U, color, h || 'unknown', uid)
      + `<text x="${f1(lx)}" y="${f1(uy - 2)}" font-size="12.5" font-weight="600" style="fill:${titleFill}">${esc(clip(`#${t.id} ${t.title || 'untitled'}`, titleChars))}</text>`
      + `<text x="${f1(lx)}" y="${f1(uy + 12)}" font-size="12" style="fill:${metaFill}">${esc(meta.length > metaChars + 24 ? clip(meta, metaChars + 24) : meta)}</text>`
      + '</g>';
  }

  function renderSwarmMap(s, opts) {
    const { esc } = host();
    const sw = s || {};
    const o = opts || {};
    const W = Math.max(MIN_W, Math.min(1600, Math.round(num(o.width)) || MIN_W));
    const maxUnits = Math.max(1, Math.min(MAX_UNITS, Math.round(num(o.maxUnits)) || MAX_UNITS));
    const sup = supplyInfo(sw);
    const ranked = rankUnits(sup.tasks);
    const units = ranked.slice(0, maxUnits);
    const hiddenUnits = ranked.slice(maxUnits);
    const n = units.length;
    const pitch = coarsePointer() ? PITCH_COARSE : PITCH;
    const span = n > 1 ? (n - 1) * pitch : 0;
    const H = Math.max(160, span + pitch + (hiddenUnits.length ? 36 : 16));
    const cy = Math.round((hiddenUnits.length ? H - 20 : H) / 2);
    const uid = 'zt-' + (String(sw.id == null ? sw.name || '' : sw.id).replace(/[^A-Za-z0-9_-]/g, '').slice(0, 24) || 'swarm');
    keepUnitFocus(uid);
    const name = String(sw.name || 'swarm');
    const ol = sw.overlord_live || {};
    const olState = overlordState(sw);
    const olColor = olState === 'working' ? C.acid : olState === 'stalled' ? C.amber : C.edge;
    const opsGates = Array.isArray(sw.open_ops_gates) ? sw.open_ops_gates.length : 0;
    const decisions = Array.isArray(sw.open_decisions) ? sw.open_decisions.length : 0;
    const signals = Array.isArray(sw.open_signals) ? sw.open_signals.length : 0;
    const counts = broodCounts(sup.tasks);

    const out = [];
    out.push(`<defs><clipPath id="${uid}-clip" clipPathUnits="objectBoundingBox"><rect width="1" height="1" rx=".12" ry=".12"/></clipPath></defs>`);

    // Spine tendrils: Overmind → Overlord → Hatchery.
    out.push(tendril(curve(OM + S / 2 + 4, cy, OL - S / 2 - 4, cy, 8), 'spine', olColor, olState === 'working'));
    out.push(tendril(curve(OL + S / 2 + 4, cy, HX - S / 2 - 4, cy, -8), 'spine', olColor, olState === 'working'));

    // Brood tendrils fan out from the Hatchery to a straight column of units.
    const top = cy - span / 2;
    units.forEach((u, i) => {
      const y = top + i * pitch;
      out.push(tendril(curve(HX + S / 2 + 4, cy, UX - U / 2 - 4, y, 0), u.st, unitColor(u), u.st === 'working' && !isStalled(u)));
    });
    if (n === 0) out.push(tendril(curve(HX + S / 2 + 4, cy, UX - U / 2 - 4, cy, 0), 'queued', C.faint, false));

    // Overmind.
    const omColor = opsGates ? C.bloodFg : decisions ? C.amber : C.edge;
    const omSub = opsGates
      ? `${opsGates} ops gate${opsGates === 1 ? '' : 's'}`
      : decisions ? `${decisions} decision${decisions === 1 ? '' : 's'}` : 'human gate';
    const omTip = ['Overmind — the human merge gate, ops authority, and design authority',
      opsGates ? `${opsGates} Manual Ops Gate${opsGates === 1 ? '' : 's'} active` : 'No active ops gates',
      decisions ? `${decisions} Evolution Chamber decision${decisions === 1 ? '' : 's'} waiting` : 'No open decisions',
      signals ? `${signals} open creep signal${signals === 1 ? '' : 's'}` : ''].filter(Boolean).join('\n');
    out.push(`<g class="z-node overmind"><title>${esc(omTip)}</title>`
      + frame(OM, cy, S, omColor, 'overmind', uid)
      + nodeLabels(OM, cy + LABEL_DY, 'Overmind', omSub, opsGates ? C.bloodFg : decisions ? C.amber : C.mut)
      + '</g>');

    // Overlord.
    const olTip = [`Overlord — ${olState}`, ol.doing ? `Doing: ${ol.doing}` : '',
      num(ol.seen) ? `Last seen ${agoText(num(ol.seen))}` : ''].filter(Boolean).join('\n');
    out.push(`<g class="z-node overlord ${olState}"><title>${esc(olTip)}</title>`
      + frame(OL, cy, S, olColor, 'overlord', uid)
      + nodeLabels(OL, cy + LABEL_DY, 'Overlord', clip(overlordText(sw), 18), olState === 'working' ? C.acid : olState === 'stalled' ? C.amber : C.mut)
      + '</g>');

    // Hatchery: the team's base. Supply lives in the tooltip and the Supply disclosure, not a badge.
    const hxTip = [`Hatchery · ${name}`, `Supply ${sup.used}/${sup.cap}${sup.level === 'full' ? ' (at cap)' : sup.level === 'warn' ? ' (nearing cap)' : ''}`,
      broodParts(counts).map(([, n, l]) => `${n} ${l}`).join(' · ') || 'no tasks'].join('\n');
    out.push(`<g class="z-node hatchery${sup.level ? ' ' + sup.level : ''}"><title>${esc(hxTip)}</title>`
      + frame(HX, cy, S, sup.level === 'full' ? C.bloodFg : sup.level === 'warn' ? C.amber : C.edge, 'hatchery', uid)
      + nodeLabels(HX, cy + LABEL_DY, 'Hatchery', clip(name, 18), C.mut)
      + '</g>');

    units.forEach((u, i) => out.push(renderUnit(u, UX, top + i * pitch, uid, W, pitch)));

    if (n === 0) {
      out.push('<g class="z-empty">'
        + `<rect x="${UX - U / 2}" y="${cy - U / 2}" width="${U}" height="${U}" rx="4" fill="none" stroke-width="1" stroke-dasharray="2 3" style="stroke:${C.edge}"/>`
        + `<text x="${UX + U / 2 + 8}" y="${cy - 2}" font-size="12.5" style="fill:${C.fg}">No brood hatched</text>`
        + `<text x="${UX + U / 2 + 8}" y="${cy + 13}" font-size="12" style="fill:${C.mut}">Queue a task to hatch a Drone.</text>`
        + '</g>');
    }

    if (hiddenUnits.length) {
      const hc = broodCounts(hiddenUnits.map(u => u.t));
      const breakdown = broodParts(hc).map(([, n, l]) => `${n} ${l}`).join(', ');
      // Done/dropped rank last, so overflow is usually finished work; say "more" when it is not.
      const label = `+${hiddenUnits.length} ${hc.done === hiddenUnits.length ? 'archived' : 'more'}`;
      out.push(`<g class="z-archived"><title>${esc(`${hiddenUnits.length} lower-priority task${hiddenUnits.length === 1 ? '' : 's'} not plotted (${breakdown}). See the Spawning Pool.`)}</title>`
        + `<text x="${UX - U / 2}" y="${H - 10}" font-size="12" style="fill:${C.mut}">${esc(label)}</text>`
        + '</g>');
    }

    const aria = `Creep topology for team ${name}: Overlord ${olState}, supply ${sup.used} of ${sup.cap}, ${sup.tasks.length} task${sup.tasks.length === 1 ? '' : 's'}`;
    const head = '<div class="z-topo-head">'
      + '<span class="z-topo-title">Creep topology</span>'
      + `<span class="z-topo-count">${n} of ${sup.tasks.length} plotted</span>`
      + (o.closeKey ? `<button type="button" class="btn sm z-topo-close" data-hive-toggle="${esc(o.closeKey)}" aria-expanded="true" aria-label="${esc(`Close topology for ${name}`)}">Close</button>` : '')
      + '</div>';
    return `<div class="z-topo-wrap" data-topo-id="${esc(uid)}">${head}`
      + `<div class="z-topo-scroll" data-topo-scroll="${esc(uid)}" data-hive-scroll="topo:${esc(uid)}">`
      + `<svg class="z-topo-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" `
      + `role="group" aria-label="${esc(aria)}">${out.join('')}</svg></div></div>`;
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

  // The Hive view rebuilds #hive when data changes. Preserve horizontal map scroll, overflow fade state,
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
    // Keyboard focus on a map unit reveals it inside the local (horizontal / vertical) scroller.
    document.addEventListener('focusin', ev => {
      const t = ev && ev.target;
      if (!t || typeof t.matches !== 'function' || !t.matches('.z-topo-svg .z-node[data-hive-act]')) return;
      if (typeof t.scrollIntoView === 'function') {
        try { t.scrollIntoView({ block: 'nearest', inline: 'nearest' }); } catch (e) { /* older engines */ }
      }
    });
    if (typeof window !== 'undefined' && window && typeof window.addEventListener === 'function') {
      window.addEventListener('resize', () => {
        if (typeof document.querySelectorAll === 'function') {
          document.querySelectorAll('.z-topo-scroll').forEach(syncTopoFade);
        }
      }, { passive: true });
    }
  }

  HiveUI.topology = {
    renderHeaderCounts, renderSupplyStrip, renderSwarmMap, freshnessChip,
    renderTeamVitals, supplyInfo, overlordState, overlordText,
  };
})();
