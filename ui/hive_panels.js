/* Hive panels: the operator's three answers on arrival.
 *   Who needs me?             one cross-team queue (Needs Overmind · With Overlord · History)
 *   Which team is struggling? one persistent team roster (native buttons / native <select> on phones)
 *   What is that Drone doing? one selected team head + Spawning Pool, with Supply / Topology / Team
 *                             details disclosures closed by default
 * plus Reports (All teams / Selected team scope) and Queen telemetry in the side column.
 * Exports window.HiveUI.panels = { renderHive, renderMarkdown, clearDraft, pruneDrafts, handleClick,
 *   markOpsReviewed, activityOpen } and HiveUI.parseCommandSegments. */
(function () {
  const HiveUI = (window.HiveUI = window.HiveUI || {});

  // ---- State that must survive data refreshes (the DOM is rebuilt when the payload changes)
  const decDrafts = {};   // decision id -> textarea text the Overmind is typing
  const decView = {};     // decision id -> {height, scrollTop} of its textarea
  const toggles = {};     // disclosure key -> explicit open (true) / closed (false) choice
  let lastEl = null;
  let lastHtml = '';
  let lastHost = null;
  // Team focus lives in page memory: a deliberate roster choice wins until that team disappears;
  // otherwise the first-load pick sticks. New work never auto-switches the team.
  let chosenTeam = null;
  let autoTeam = null;
  let repScope = 'all';   // Reports scope: 'all' teams or the selected 'team'
  let queueTeam = '';     // team filter inside the expanded queue ('' = every team)

  function fallbackEsc(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  }
  function escHtml(s) {
    const host = window.HiveHost;
    return (host && typeof host.esc === 'function' ? host.esc : fallbackEsc)(s);
  }

  // ---- Markdown (XSS-safe: every byte of input is escaped before any tag is added)
  const PH = '\u0000';
  const PH_RE = /\u0000(\d+)\u0000/g;

  function emphasis(s) {
    return s
      .replace(/\*\*(?=\S)([^\n]*?\S)\*\*/g, '<b>$1</b>')
      .replace(/(^|[^*\w])\*(?=[^\s*])([^*<\n]*?[^\s*<])\*(?![*\w])/g, '$1<i>$2</i>')
      .replace(/~~(?=\S)([^~\n]*?\S)~~/g, '<del>$1</del>');
  }

  // Linear O(n) Markdown link parser avoiding quadratic regex backtracking on unmatched brackets.
  function parseLinks(s, put) {
    let out = '', i = 0;
    while (i < s.length) {
      const open = s.indexOf('[', i);
      if (open < 0) { out += s.slice(i); break; }
      out += s.slice(i, open);
      const close = s.indexOf(']', open + 1);
      if (close < 0 || s[close + 1] !== '(') { out += '['; i = open + 1; continue; }
      const label = s.slice(open + 1, close);
      if (!label || label.includes('\n')) { out += '['; i = open + 1; continue; }
      let j = close + 2, depth = 0, urlEnd = -1;
      while (j < s.length) {
        const ch = s[j];
        if (ch === '\n' || ch === '\u0000') break;
        if (ch === '(') depth++;
        else if (ch === ')') {
          if (depth === 0) { urlEnd = j; break; }
          depth--;
        }
        j++;
      }
      if (urlEnd < 0) { out += '['; i = open + 1; continue; }
      let inner = s.slice(close + 2, urlEnd).trim();
      const sp = inner.search(/\s/);
      if (sp >= 0) {
        const rest = inner.slice(sp).trim();
        if (!/^&quot;[^]*&quot;$/.test(rest)) { out += '['; i = open + 1; continue; }
        inner = inner.slice(0, sp);
      }
      if (!inner || /\s/.test(inner)) { out += '['; i = open + 1; continue; }
      out += /^https?:\/\//i.test(inner)
        ? put(`<a href="${inner}" target="_blank" rel="noopener noreferrer">${emphasis(label)}</a>`)
        : label;
      i = urlEnd + 1;
    }
    return out;
  }

  function trimUrlTail(raw) {
    let url = raw, tail = '';
    while (url.length) {
      const ch = url[url.length - 1];
      if ('.,:!?]*~_'.includes(ch)) {
        tail = ch + tail;
        url = url.slice(0, -1);
      } else if (ch === ')' && !url.includes('(')) {
        tail = ')' + tail;
        url = url.slice(0, -1);
      } else {
        break;
      }
    }
    return [url, tail];
  }

  function inline(raw) {
    const stash = [];
    const put = html => { stash.push(html); return PH + (stash.length - 1) + PH; };
    let s = escHtml(raw);
    s = s.replace(/`([^`\n]+)`/g, (m, code) => put(`<code>${code}</code>`));
    s = parseLinks(s, put);
    // Bare http(s) URLs. The text is already escaped, so stop at any entity other than &amp;.
    s = s.replace(/https?:\/\/(?:[^\s&\u0000]|&amp;)+/gi, m => {
      const [url, tail] = trimUrlTail(m);
      if (!/^https?:\/\/\S/i.test(url)) return m;
      return put(`<a href="${url}" target="_blank" rel="noopener noreferrer">${url}</a>`) + tail;
    });
    s = emphasis(s);
    for (let i = 0; i < 4 && s.includes(PH); i++) s = s.replace(PH_RE, (m, n) => stash[+n] ?? '');
    return s.replace(/\u0000/g, '');
  }

  function indentOf(line) {
    return line.match(/^[ \t]*/)[0].replace(/\t/g, '    ').length;
  }

  function mdBlocks(lines, depth) {
    let out = '';
    let para = [];
    const lists = [];   // open lists, innermost last: {type, indent}; each has an open <li>
    const flushPara = () => {
      if (para.length) { out += `<p>${para.map(inline).join('<br>')}</p>`; para = []; }
    };
    const closeLists = () => { while (lists.length) out += `</li></${lists.pop().type}>`; };
    const top = () => lists[lists.length - 1];

    let i = 0;
    while (i < lines.length) {
      const raw = lines[i];
      const line = raw.trim();

      // A backtick fence's info string can't contain backticks (```x``` on one line is inline code).
      const fence = raw.match(/^\s*(`{3,}|~{3,})(.*)$/);
      if (fence && !(fence[1][0] === '`' && fence[2].includes('`'))) {
        flushPara(); closeLists();
        const end = new RegExp('^\\s*' + (fence[1][0] === '`' ? '`' : '~') + '{' + fence[1].length + ',}\\s*$');
        const body = [];
        i++;
        while (i < lines.length && !end.test(lines[i])) body.push(lines[i++]);
        i++;
        const info = fence[2].trim().match(/^[\w+#.-]*/)[0];
        const lang = info ? ` class="lang-${escHtml(info.toLowerCase())}"` : '';
        out += `<pre><code${lang}>${escHtml(body.join('\n'))}</code></pre>`;
        continue;
      }

      if (!line) { flushPara(); i++; continue; }

      const heading = raw.match(/^\s{0,3}(#{1,6})\s+(.*)$/);
      if (heading) {
        flushPara(); closeLists();
        const tag = 'h' + (Math.min(heading[1].length, 3) + 2);
        let title = heading[2].trimEnd();
        let end = title.length;
        while (end > 0 && title[end - 1] === '#') end--;
        if (end < title.length && (end === 0 || /\s/.test(title[end - 1]))) {
          title = title.slice(0, end).trimEnd();
        }
        out += `<${tag}>${inline(title)}</${tag}>`;
        i++;
        continue;
      }

      if (/^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/.test(raw)) {
        flushPara(); closeLists();
        out += '<hr>';
        i++;
        continue;
      }

      if (/^\s{0,3}>/.test(raw)) {
        flushPara(); closeLists();
        const inner = [];
        while (i < lines.length && /^\s{0,3}>/.test(lines[i])) inner.push(lines[i++].replace(/^\s{0,3}>\s?/, ''));
        out += depth < 6
          ? `<blockquote>${mdBlocks(inner, depth + 1)}</blockquote>`
          : `<blockquote><p>${inner.map(inline).join('<br>')}</p></blockquote>`;
        continue;
      }

      const item = raw.match(/^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/);
      if (item) {
        flushPara();
        const indent = indentOf(raw);
        const type = /^\d/.test(item[2]) ? 'ol' : 'ul';
        const n = parseInt(item[2], 10);
        const start = type === 'ol' && n !== 1 ? ` start="${n}"` : '';
        while (lists.length && indent + 1 < top().indent) out += `</li></${lists.pop().type}>`;
        if (!lists.length || indent >= top().indent + 2) {
          out += `<${type}${start}><li>`;
          lists.push({type, indent});
        } else if (top().type !== type) {
          out += `</li></${lists.pop().type}><${type}${start}><li>`;
          lists.push({type, indent});
        } else {
          out += '</li><li>';
        }
        const task = item[3].match(/^\[([ xX])\]\s+(.*)$/);
        out += task ? `${task[1] === ' ' ? '☐' : '☑'} ${inline(task[2])}` : inline(item[3]);
        i++;
        continue;
      }

      // An indented line under a list item continues that item.
      if (lists.length && indentOf(raw) >= top().indent + 2) {
        out += '<br>' + inline(line);
        i++;
        continue;
      }

      closeLists();
      para.push(line);
      i++;
    }
    flushPara(); closeLists();
    return out;
  }

  function renderMarkdown(t) {
    const text = String(t ?? '').replace(/\u0000/g, '').replace(/\r\n?/g, '\n');
    return text.trim() ? mdBlocks(text.split('\n'), 0) : '';
  }

  function mdPreview(t, max) {
    const line = String(t ?? '').split(/\r?\n/).map(l => l.trim())
      .find(l => l && !/^(`{3,}|~{3,})/.test(l) && !/^([-*_])(?:\s*\1){2,}$/.test(l)) || '';
    const plain = line.replace(/^(?:#{1,6}\s+|[-*+]\s+|\d{1,9}[.)]\s+|>\s?)/, '')
      .replace(/\[([^\]\n]+)\]\([^)\s]*\)/g, '$1').replace(/[*`~]/g, '').trim();
    return plain.length > max ? plain.slice(0, max - 1) + '…' : plain;
  }

  // ---- Shared bits
  const SC2 = '/static/hive/';
  // Static caste art for Pool rows; an unknown harness reads as a quiet Larva on the Spawning Pool.
  const CASTE_STATIC = {__proto__: null, claude: 'sc2_drone.png', codex: 'sc2_hydralisk.png', gemini: 'sc2_zergling.png'};

  function image(src, size, cls) {
    return `<img class="z-ico z-sc2-ico${cls ? ' ' + cls : ''}" src="${escHtml(src)}" width="${size}" height="${size}" alt="" aria-hidden="true" decoding="async">`;
  }

  function reducedMotion() {
    try {
      if (HiveUI.motion && typeof HiveUI.motion.reduced === 'function') return Boolean(HiveUI.motion.reduced());
      return Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    } catch { return false; }
  }

  function iconKit() {
    const ic = HiveUI.icons || {};
    function get(method, ...args) {
      try { return ic[method]?.(...args) || ''; } catch { return ''; }
    }
    return {
      // One 28px static caste per Pool row: never an animated cocoon.
      caste(kind, size) {
        return image(SC2 + (CASTE_STATIC[kind] || 'sc2_pool.png'), size, 'z-caste-ico');
      },
      mark(file, size) {
        return image(SC2 + file, size, 'z-mark');
      },
      // The focused head's 48px Overlord. While a drawer is open CSS shows the still twin, so the
      // Inspector's portrait stays the only animated one on screen.
      overlord(state) {
        const still = SC2 + 'sc2_overlord.png';
        const anim = reducedMotion() ? '' : (get('portraitUrl', 'overlord') || SC2 + 'sc2_portrait_overlord.gif');
        const live = /\.gif$/.test(anim)
          ? `<img class="z-portrait-img z-anim" src="${escHtml(anim)}" width="48" height="48" alt="" decoding="async">`
            + `<img class="z-portrait-img z-still-twin" src="${escHtml(still)}" width="48" height="48" alt="" decoding="async">`
          : `<img class="z-portrait-img" src="${escHtml(still)}" width="48" height="48" alt="" decoding="async">`;
        return `<span class="z-portrait-box md ${escHtml(state)}${/\.gif$/.test(anim) ? '' : ' still'}" aria-hidden="true">${live}</span>`;
      },
      label(kind) {
        return get('label', kind) || kind || 'Larva';
      },
    };
  }

  function safeRender(fn, ...args) {
    if (typeof fn !== 'function') return '';
    try { return fn(...args) || ''; } catch (e) { console.error('Hive topology render failed', e); return ''; }
  }

  function isOpen(key, def) {
    return Object.prototype.hasOwnProperty.call(toggles, key) ? toggles[key] : def;
  }

  // A native disclosure button. The region it controls is rendered (or un-hidden) only while open.
  function toggleBtn(key, open, inner, cls, extra) {
    return `<button type="button" class="${cls}" data-hive-toggle="${escHtml(key)}" aria-expanded="${open ? 'true' : 'false'}"${extra || ''}>`
      + `<span class="z-caret" aria-hidden="true">${open ? '▾' : '▸'}</span>${inner}</button>`;
  }

  const has = (fields, q) => fields.map(v => (v === null || v === undefined ? '' : String(v))).join(' ').toLowerCase().includes(q);

  // Escape, then mark the first case-insensitive occurrence of the Filter query.
  function hl(text, q, esc) {
    const s = String(text ?? '');
    if (!q) return esc(s);
    const i = s.toLowerCase().indexOf(q);
    if (i < 0) return esc(s);
    return esc(s.slice(0, i)) + '<mark>' + esc(s.slice(i, i + q.length)) + '</mark>' + esc(s.slice(i + q.length));
  }

  const sidOf = s => String(s && (s.id ?? s.name));
  const num = v => (Number.isFinite(Number(v)) ? Number(v) : 0);
  const plural = (n, one, many) => `${n} ${n === 1 ? one : (many || one + 's')}`;

  // ---- Ownership: who must act next on each open record
  function isHumanComment(c) {
    return Boolean(c && typeof c === 'object' && (c.role === 'human'
      || (!c.role && String(c.author || '').trim().toLowerCase() === 'overmind')));
  }

  // Mirrors gj's _decision_awaiting_overmind: open, or discussing with an agent's comment last.
  function awaitingOvermind(d) {
    if (!d) return false;
    if (d.status === 'open') return true;
    if (d.status !== 'discussing') return false;
    const cs = Array.isArray(d.comments) ? d.comments : [];
    if (!cs.length) return false;
    const last = cs[cs.length - 1];
    if (!last || typeof last !== 'object') return false;
    return !isHumanComment(last);
  }

  function isOpsExecuting(g) {
    return g && g.ops_state === 'authorized' && Number(g.authorized_seq || 0) > 0
      && Number(g.verified_auth_seq || 0) === Number(g.authorized_seq || 0);
  }

  const SIG_WORD = {BLOCKED: 'Blocked', ESCALATE: 'Escalation', DESIGN: 'Design question', QUEEN_FIX: 'Queen fix', META_REDIRECT: 'Redirect'};

  // Ranks: claimed reconciliation 0, pending human ops 1, human signals 2, designs 3. Built once from the
  // top-level open lists, keyed by kind and id (never per-team copies).
  function buildQueue(data) {
    const human = [];
    const agent = [];
    const seen = new Set();
    const push = (item, isHuman) => {
      if (seen.has(item.key)) return;
      seen.add(item.key);
      (isHuman ? human : agent).push(item);
    };
    for (const g of Array.isArray(data.open_ops_gates) ? data.open_ops_gates : []) {
      if (!g || g.id == null) continue;
      const item = {key: 'ops:' + g.id, kind: 'ops', rec: g, sid: g.swarm_id == null ? '' : String(g.swarm_id), ts: num(g.created_at)};
      const exec = isOpsExecuting(g);
      if (exec && g.status === 'discussing') push({...item, rank: 0, why: 'reconcile'}, true);
      else if (exec) push({...item, why: 'executing', owner: 'Overlord'}, false);
      else if (g.ops_state === 'authorized') push({...item, why: 'authorized', owner: 'Overlord'}, false);
      else if ((g.ops_state || 'pending') === 'pending' && awaitingOvermind(g)) push({...item, rank: 1}, true);
      else push({...item, why: 'discussing', owner: 'Overlord'}, false);
    }
    for (const s of Array.isArray(data.open_signals) ? data.open_signals : []) {
      if (!s || s.id == null) continue;
      const to = String(s.to_agent || '').trim().toLowerCase();
      const item = {key: 'sig:' + s.id, kind: 'signal', rec: s, sid: s.swarm_id == null ? '' : String(s.swarm_id), ts: num(s.created_at)};
      if (to === 'overmind') push({...item, rank: 2}, true);
      else push({...item, owner: to === 'overlord' ? 'Overlord' : '', ownerRaw: s.to_agent || ''}, false);
    }
    for (const d of Array.isArray(data.open_decisions) ? data.open_decisions : []) {
      if (!d || d.id == null) continue;
      const item = {key: 'dec:' + d.id, kind: 'design', rec: d, sid: d.swarm_id == null ? '' : String(d.swarm_id), ts: num(d.created_at)};
      if (awaitingOvermind(d)) push({...item, rank: 3}, true);
      else push({...item, why: 'discussing', owner: 'Overlord'}, false);
    }
    const byAge = (a, b) => (a.ts - b.ts) || (num(a.rec.id) - num(b.rec.id));
    human.sort((a, b) => (a.rank - b.rank) || byAge(a, b));
    agent.sort(byAge);
    return {human, agent};
  }

  // ---- Teams: roster facts, strongest exception, first-load focus
  const GROUP_OF = s => (s.status === 'active' ? 'active' : s.status === 'paused' ? 'paused' : 'done');
  const byName = (a, b) => String(a.name || '').localeCompare(String(b.name || ''), undefined, {sensitivity: 'base'}) || (num(a.id) - num(b.id));

  function openPrs(t) {
    return (Array.isArray(t.prs) ? t.prs : []).filter(p => p && p.state === 'OPEN');
  }

  function teamFacts(s, queue) {
    const sid = sidOf(s);
    const tasks = Array.isArray(s.tasks) ? s.tasks : [];
    const mine = queue.human.filter(i => i.sid === sid);
    const prs = tasks.flatMap(openPrs);
    const gates = Array.isArray(s.open_ops_gates) ? s.open_ops_gates : [];
    const humanGateIds = new Set(mine.filter(i => i.kind === 'ops').map(i => String(i.rec.id)));
    const blockingGates = gates.filter(g => (g.gate_scope === 'swarm' || g.gate_scope === 'task')
      && ['pending', 'authorized'].includes(g.ops_state || 'pending'));
    const working = tasks.filter(t => (t.live || {}).state === 'working').length;
    const live = tasks.filter(t => t.status === 'claimed' || t.status === 'in_progress' || (t.live || {}).pid_alive).length;
    // Strongest exception, in priority order. A blocking gate already counted as "for you" is skipped.
    let ex = null;
    const agentGate = blockingGates.find(g => !humanGateIds.has(String(g.id)));
    if (mine.some(i => i.rank === 0)) ex = ['reconcile needed', 'bad'];
    else if (agentGate) ex = [agentGate.ops_state === 'authorized' ? 'ops running' : 'ops gate', 'bad'];
    else if (prs.some(p => p.mergeable === 'CONFLICTING')) ex = ['conflict', 'bad'];
    else if (prs.some(p => p.checks === 'fail')) ex = ['checks failed', 'bad'];
    else if (tasks.some(t => (t.live || {}).state === 'stalled')) ex = ['stalled', 'warn'];
    else if (tasks.some(t => t.status === 'blocked')) ex = ['blocked', 'bad'];
    else if (tasks.some(t => t.status !== 'done' && t.status !== 'dropped' && (t.latest_judgement || {}).verdict === 'fail')) ex = ['judge failed', 'bad'];
    else if (prs.length) ex = ['PR pending', 'review'];
    else if (!live && GROUP_OF(s) === 'active') ex = ['idle', 'idle'];
    const bestRank = mine.length ? Math.min(...mine.map(i => i.rank)) : Infinity;
    return {sid, s, group: GROUP_OF(s), humanCount: mine.length, ex, working, live, bestRank, used: num(s.active_supply), cap: num(s.max_supply) || 10};
  }

  function pickTeam(facts) {
    const active = facts.filter(f => f.group === 'active');
    if (active.length) {
      return active.slice().sort((a, b) => (a.bestRank - b.bestRank) || (b.used - a.used) || (num(a.s.id) - num(b.s.id)))[0].sid;
    }
    const paused = facts.filter(f => f.group === 'paused').sort((a, b) => byName(a.s, b.s));
    if (paused.length) return paused[0].sid;
    const done = facts.filter(f => f.group === 'done').sort((a, b) => num(b.s.updated_at) - num(a.s.updated_at));
    return done.length ? done[0].sid : null;
  }

  // Filter matching across the whole roster: team fields, then tasks and signals.
  function teamMatch(s, q) {
    const ol = s.overlord_live || {};
    const tasks = Array.isArray(s.tasks) ? s.tasks : [];
    const sigs = Array.isArray(s.open_signals) ? s.open_signals : [];
    if (!q) return {hit: true, swarmHit: true, tasks, sigs, count: 0};
    const swarmHit = has([s.name, s.goal, s.status, s.repo_root, ol.doing], q);
    const mt = swarmHit ? tasks : tasks.filter(t => has(
      ['#' + t.id, t.title, t.assignee, t.harness, t.model, t.branch, t.worktree, t.status, t.blocker, t.result_summary,
        t.live && t.live.doing, t.live && t.live.state,
        t.latest_judgement && t.latest_judgement.verdict,
        t.latest_judgement && t.latest_judgement.summary,
        ...(t.prs || []).map(p => '#' + p.number + ' ' + (p.title || ''))], q));
    const ms = swarmHit ? sigs : sigs.filter(sig => has([sig.kind, sig.body, sig.from_agent, sig.to_agent], q));
    return {hit: swarmHit || mt.length > 0 || ms.length > 0, swarmHit, tasks: mt, sigs: ms, count: mt.length + ms.length};
  }

  // ---- Roster
  function teamRow(f, ctx, host) {
    const {esc} = host;
    const sel = f.sid === ctx.viewId;
    const m = ctx.matches.get(f.sid);
    const bits = [];
    if (f.humanCount) bits.push(`<span class="z-you">${f.humanCount} for you</span>`);
    if (ctx.q) bits.push(`<span class="z-match${m && m.hit ? '' : ' none'}">${m && m.hit ? (m.swarmHit ? 'team matches' : plural(m.count, 'match', 'matches')) : 'no matches'}</span>`);
    else if (f.group !== 'active') bits.push(`<span class="z-ex idle">${plural((f.s.tasks || []).length, 'task')}</span>`);
    else if (f.ex) bits.push(`<span class="z-ex ${esc(f.ex[1])}">${esc(f.ex[0])}</span>`);
    else if (f.working) bits.push(`<span class="z-ex ok">${f.working} working</span>`);
    const cap = f.group === 'active' ? `${f.used}/${f.cap}` : esc(f.s.status || 'done');
    return `<button type="button" class="z-team-row${sel ? ' sel' : ''}${f.group !== 'active' ? ' inactive' : ''}" data-hive-team="${esc(f.sid)}"${sel ? ' aria-current="true"' : ''}>`
      + `<span class="z-team-l1"><span class="z-team-name">${hl(f.s.name, ctx.q, esc)}</span><span class="z-team-cap">${cap}</span></span>`
      + `<span class="z-team-l2">${bits.join('<span class="z-sep" aria-hidden="true"> · </span>') || '&nbsp;'}</span>`
      + '</button>';
  }

  function optionLabel(f) {
    const bits = [f.s.name, f.group === 'active' ? `${f.used}/${f.cap}` : (f.s.status || 'done')];
    if (f.humanCount) bits.push(`${f.humanCount} for you`);
    if (f.group === 'active' && f.ex) bits.push(f.ex[0]);
    return bits.join(' · ');
  }

  function rosterHtml(ctx, host, topo) {
    const {esc} = host;
    const groups = {active: [], paused: [], done: []};
    ctx.facts.forEach(f => groups[f.group].push(f));
    Object.values(groups).forEach(g => g.sort((a, b) => byName(a.s, b.s)));
    // Inactive teams that are selected, matching or carry human items stay visible while folded.
    const reveal = f => f.sid === ctx.viewId || f.humanCount > 0 || (ctx.q && ctx.matches.get(f.sid)?.hit);
    const fold = (key, label, list) => {
      if (!list.length) return '';
      const open = isOpen(`roster:${key}`, false);
      const shown = open ? list : list.filter(reveal);
      return toggleBtn(`roster:${key}`, open, `<span>${esc(label)}</span><span class="z-roster-n">${list.length}</span>`, 'z-roster-fold')
        + shown.map(f => teamRow(f, ctx, host)).join('');
    };
    const matchN = ctx.q ? ctx.facts.filter(f => ctx.matches.get(f.sid)?.hit).length : 0;
    const head = ctx.q
      ? `<span class="z-roster-n">${plural(matchN, 'team matches', 'teams match')}</span>`
      : `<span class="z-roster-n">${groups.active.length} active</span>`;
    const opts = ['active', 'paused', 'done'].filter(k => groups[k].length).map(k => `<optgroup label="${k[0].toUpperCase() + k.slice(1)}">`
      + groups[k].map(f => `<option value="${esc(f.sid)}"${f.sid === ctx.viewId ? ' selected' : ''}>${esc(optionLabel(f))}</option>`).join('')
      + '</optgroup>').join('');
    const list = ctx.facts.length
      ? groups.active.map(f => teamRow(f, ctx, host)).join('') + fold('paused', 'Paused', groups.paused) + fold('done', 'Done', groups.done)
      : '<p class="z-quiet">No teams yet.</p>';
    return `<nav class="z-roster" aria-label="Teams" data-focus-section="roster">
      <div class="z-roster-head"><h2 class="z-h" tabindex="-1" data-focus-head>Teams</h2>${head}</div>
      <div class="z-roster-metrics">${safeRender(topo.renderHeaderCounts, ctx.data.summary || {})}</div>
      ${ctx.facts.length ? `<label class="z-team-select"><span>Team</span><select data-hive-team-select="1">${opts}</select></label>` : ''}
      <div class="z-roster-list" data-hive-scroll="roster">${list}</div>
    </nav>`;
  }

  // ---- Spawning Pool
  const GROUPS = [
    {key: 'blocked', label: 'Blocked', open: true},
    {key: 'active', label: 'Active', open: true},
    {key: 'pr', label: 'PR follow-up', open: true},
    {key: 'larvae', label: 'Larvae', open: true},
    {key: 'archive', label: 'Archive', open: false},
  ];

  function bucketOf(t) {
    const lv = t.live || {};
    if (t.status === 'blocked') return 'blocked';
    if (t.status === 'claimed' || t.status === 'in_progress' || lv.pid_alive) return 'active';
    if (t.status === 'pr_open') return 'pr';
    if (t.status === 'done' || t.status === 'dropped') return 'archive';
    return 'larvae';
  }

  const prioId = (a, b) => (num(a.priority) - num(b.priority)) || (num(b.id) - num(a.id));
  const prTroubleRank = t => {
    const prs = openPrs(t);
    if (prs.some(p => p.mergeable === 'CONFLICTING')) return 0;
    if (prs.some(p => p.checks === 'fail')) return 1;
    return 2;
  };
  const SORTS = {
    active: (a, b) => (((a.live || {}).state === 'stalled' ? 0 : 1) - ((b.live || {}).state === 'stalled' ? 0 : 1)) || prioId(a, b),
    pr: (a, b) => (prTroubleRank(a) - prTroubleRank(b)) || prioId(a, b),
    blocked: prioId,
    larvae: prioId,
    archive: (a, b) => (num(b.finished_at || b.updated_at) - num(a.finished_at || a.updated_at)) || (num(b.id) - num(a.id)),
  };

  // Words, not enums: the state that needs eyes, with its colour class.
  function stateWord(t, bucket) {
    const lv = t.live || {};
    if (bucket === 'blocked') return ['blocked', 'bad'];
    if (bucket === 'active') {
      if (lv.state === 'stalled') return ['stalled', 'warn'];
      if (lv.state === 'working') return ['working', 'ok'];
      if (lv.pid_alive) return ['process alive', ''];
      return [t.status === 'claimed' ? 'claimed' : 'in progress', ''];
    }
    if (bucket === 'pr') return [(t.prs || []).length ? '' : 'PR pending', 'review'];
    if (bucket === 'larvae') return [t.status === 'proposed' ? 'proposed' : 'queued', ''];
    return [t.status === 'dropped' ? 'dropped' : 'done', ''];
  }

  function rowPrs(t) {
    const prs = (Array.isArray(t.prs) ? t.prs : []).filter(Boolean);
    const open = prs.filter(p => p.state === 'OPEN');
    const gated = prs.filter(p => p.state !== 'OPEN' && Array.isArray(p.ops_gates) && p.ops_gates.length);
    const base = open.length ? open : prs.filter(p => p.state === 'MERGED').slice(-1);
    const shown = [...base, ...gated.filter(p => !base.includes(p))];
    return {shown: shown.slice(0, 3), more: Math.max(0, prs.length - Math.min(shown.length, 3))};
  }

  // A short plain-text activity label: Markdown syntax stripped, tool/code dumps reduced to the tool name.
  // Blockers stay verbatim elsewhere; the exact live text stays in the Inspector.
  function activityLabel(raw) {
    const text = String(raw ?? '')
      .replace(/\[([^\]\n]+)\]\([^)\s]*\)?/g, '$1')
      .replace(/\*\*|__|`+|~~/g, '')
      .replace(/\s+/g, ' ').trim();
    if (!text) return '';
    const tool = /^([A-Za-z][\w.-]{0,30})\s*[:(]\s*(.*)$/.exec(text);
    if (tool && /[{}();=<>$]|=>|\bawait\b|\beval\b|\bfunction\b/.test(tool[2])) return `${tool[1]} tool call`;
    const dump = /^(json|xml|yaml|yml|html)\s*[\[{<]/i.exec(text);
    if (dump) return `${dump[1].toLowerCase()} output`;
    if (/^[\[{(<]/.test(text) || (text.match(/[{}();=<>$]/g) || []).length > 6) return 'tool call';
    return text.length > 90 ? text.slice(0, 89).trimEnd() + '…' : text;
  }

  function judgeBadge(t, esc) {
    const j = t && t.latest_judgement;
    if (!j || !j.verdict) return '';
    const v = String(j.verdict).toLowerCase();
    let label = '', cls = '';
    if (v === 'pending') { label = 'Judging'; cls = 'warn'; }
    else if (j.stale) { label = 'Judge stale'; cls = 'warn'; }
    else if (v === 'pass') { label = 'Judge pass'; cls = 'ok'; }
    else if (v === 'fail') { label = 'Judge fail'; cls = 'bad'; }
    else if (v === 'inconclusive') { label = 'Judge inconclusive'; cls = 'warn'; }
    else return '';
    const sha7 = j.head_sha ? String(j.head_sha).slice(0, 7) : '';
    const title = `Judge round ${j.round || 1}${sha7 ? ' @ ' + sha7 : ''}: ${j.summary || v}`;
    return `<span class="z-flag ${cls} z-judge-badge" title="${esc(title)}">${esc(label)}</span>`;
  }

  function droneRow(t, host, icons, ctx) {
    const {esc, ago} = host;
    const id = esc(t.id);
    const lv = t.live || {};
    const bucket = bucketOf(t);
    const [word, wcls] = stateWord(t, bucket);
    const cls = ['drone', t.status, lv.state === 'working' ? 'working' : '', lv.state === 'stalled' ? 'stalled' : '', lv.pid_alive ? 'live' : '']
      .filter(Boolean).map(esc).join(' ');
    const doing = bucket === 'blocked' ? (t.blocker || '')
      : bucket === 'active' ? activityLabel(lv.doing)
      : bucket === 'pr' && lv.pid_alive ? activityLabel(lv.doing) : '';
    const who = t.assignee || icons.label(t.harness);
    const prChip = typeof host.prChip === 'function' ? host.prChip : () => '';
    const {shown, more} = rowPrs(t);
    const gate = ctx.gateByTask.get(String(t.id));
    const jbadge = judgeBadge(t, esc);
    const links = jbadge
      + shown.map(p => prChip(p, {words: true, origin: `pool:${t.id}`})).join('')
      + (more ? `<span class="z-more-n">+${more} PR${more === 1 ? '' : 's'}</span>` : '')
      + (gate && !shown.some(p => (p.ops_gates || []).some(x => String(x.id) === String(gate.id)))
        ? `<button type="button" class="z-gate-link ${gate.ops_state === 'authorized' ? 'ok' : 'bad'}" data-focus-origin="pool:${id}:gate:${esc(gate.id)}" data-evo-open="${esc(gate.id)}" title="${esc(`Manual Ops Gate #${gate.id}: ${gate.title || ''}`)}">Gate #${esc(gate.id)}</button>` : '');
    const actsKey = `acts:${t.id}`;
    const hasActs = Boolean(t.resume || t.status === 'proposed' || lv.pid_alive);
    const actsOpen = hasActs && isOpen(actsKey, false);
    const acts = actsOpen ? `<div class="z-row-acts" role="group" aria-label="Actions for #${id}">
        ${t.resume ? `<button type="button" class="btn sm" data-hive-act="copy" data-v="${esc(t.resume)}">Copy resume</button>` : ''}
        ${t.status === 'proposed' ? `<button type="button" class="btn sm" data-hive-act="promote" data-id="${id}">Queue</button>` : ''}
        ${lv.pid_alive ? `<button type="button" class="btn sm bad z-kill" data-hive-act="kill" data-id="${id}">${image(SC2 + 'sc2_explode.png', 16)}Kill</button>` : ''}
      </div>` : '';
    const age = ago(bucket === 'active' && lv.seen ? lv.seen : (t.finished_at && bucket === 'archive' ? t.finished_at : t.updated_at));
    return `<div class="${cls}" data-task-id="${id}">
      <button type="button" class="z-row-inspect" data-focus-origin="pool:${id}:inspect" data-hive-act="inspect" data-id="${id}" title="Inspect Drone #${id}">
        <span class="z-row-ico">${icons.caste(t.harness, 28)}</span>
        <span class="z-row-main"><span class="dtitle">#${id} ${hl(t.title, ctx.q, esc)}</span>
          <span class="dsub">${esc(who)}${doing ? `<span class="z-sep" aria-hidden="true"> · </span><span class="z-doing">${esc(doing)}</span>` : ''}</span></span>
      </button>
      ${links ? `<span class="z-row-links">${links}</span>` : ''}
      <span class="z-row-state ${esc(wcls)}">${word ? `<span class="z-state-w">${esc(word)}</span>` : ''}${age ? `<span class="age">${esc(age)}</span>` : ''}</span>
      ${hasActs ? toggleBtn(actsKey, actsOpen, `<span class="z-sr">Actions for #${id}</span>`, 'z-row-more', ` title="Actions"`) : ''}
      ${acts}
    </div>`;
  }

  function poolHtml(s, m, host, icons, ctx) {
    const {esc} = host;
    const sid = sidOf(s);
    const allTasks = Array.isArray(s.tasks) ? s.tasks : [];
    const tasks = m.tasks;
    const buckets = {active: [], blocked: [], pr: [], larvae: [], archive: []};
    tasks.forEach(t => buckets[bucketOf(t)].push(t));
    Object.keys(buckets).forEach(k => buckets[k].sort(SORTS[k]));
    const current = tasks.length - buckets.archive.length;
    const groups = GROUPS.filter(g => buckets[g.key].length).map(g => {
      const key = `swarm:${sid}:${g.key}`;
      const open = isOpen(key, ctx.q ? true : g.open);
      const items = buckets[g.key];
      return `<div class="z-group z-group-${g.key}${open ? '' : ' collapsed'}">
        ${toggleBtn(key, open, `<span class="z-group-label">${esc(g.label)}</span><span class="z-group-count">${items.length}</span>`, 'z-group-head')}
        ${open ? `<div class="z-group-body dgrid" data-hive-scroll="${esc(key)}">${items.map(t => droneRow(t, host, icons, ctx)).join('')}</div>` : ''}
      </div>`;
    }).join('');
    const empty = !tasks.length
      ? `<p class="z-quiet">${allTasks.length ? 'No tasks in this team match the filter.' : 'Spawning Pool empty — no tasks yet.'}</p>`
      : !current ? '<p class="z-quiet">No current tasks.</p>' : '';
    const unread = ctx.unreadTotal;
    return `<div class="z-pool">
      <div class="z-pool-head">${icons.mark('sc2_pool.png', 22)}<h3 class="z-h">Spawning Pool</h3>
        <span class="z-pool-n">${tasks.length}${tasks.length !== allTasks.length ? ' of ' + allTasks.length : ''} task${allTasks.length === 1 ? '' : 's'}</span>
        <button type="button" class="btn sm z-act-btn" data-hive-toggle="activity" aria-expanded="false">Activity${unread ? ` (${unread} unread)` : ''}</button>
      </div>
      ${empty}${groups}
    </div>`;
  }

  // ---- Selected team: head, disclosures, Spawning Pool
  function teamHtml(s, m, host, icons, topo, ctx) {
    const {esc} = host;
    const sid = sidOf(s);
    const ol = s.overlord_live || {};
    const olState = ['working', 'stalled'].includes(ol.state) ? ol.state : num(ol.seen) ? 'idle' : 'offline';
    const olText = safeRender(topo.overlordText, s) || olState;
    const sup = (typeof topo.supplyInfo === 'function' ? safeSupply(topo, s) : null) || {used: num(s.active_supply), cap: num(s.max_supply) || 10, level: ''};
    const supplyKey = `supply:${sid}`, topoKey = `topo:${sid}`, detKey = `details:${sid}`;
    const supplyOpen = isOpen(supplyKey, false);
    const topoOpen = !supplyOpen && isOpen(topoKey, false);
    const detOpen = isOpen(detKey, false);
    const blockers = Array.isArray(s.blocked_by_ops_gates) ? s.blocked_by_ops_gates : [];
    const banner = blockers.length ? `<div class="z-swarm-ops-banner">
        <span class="z-ban-txt"><b>Team paused by ops gate${blockers.length > 1 ? 's' : ''}</b>
        ${blockers.map(b => `#${esc(b.id)} ${esc(b.title)} · ${esc(OPS_TIMING_WORD[b.ops_timing] || 'manual ops')} · ${esc(b.ops_state === 'authorized' ? 'Overlord executing' : 'needs Overmind')}`).join('; ')}</span>
        <button type="button" class="btn sm z-ops-open-btn" data-focus-origin="team:${esc(sid)}:gate:${esc(blockers[0].id)}" data-evo-open="${esc(blockers[0].id)}">Open gate #${esc(blockers[0].id)}</button>
      </div>` : '';
    const disc = (key, open, label, cls) => `<button type="button" class="z-disc ${cls}${open ? ' on' : ''}" data-hive-toggle="${esc(key)}" aria-expanded="${open}"${open ? ` aria-controls="z-${esc(key.replace(':', '-'))}"` : ''}>${label}</button>`;
    const sigs = Array.isArray(s.open_signals) ? s.open_signals : [];
    const details = detOpen ? `<div class="z-team-panel z-team-details" id="z-${esc(detKey.replace(':', '-'))}">
        ${s.goal ? `<p class="goal">${esc(s.goal)}</p>` : ''}
        ${safeRender(topo.renderTeamVitals, s)}
        ${sigs.length ? `<div class="z-team-sigs"><h4 class="z-h4">Open signals</h4>${sigs.map(sig => `<p class="z-team-sig">
            <b>${esc(SIG_WORD[sig.kind] || sig.kind)}</b> · ${esc(sig.from_agent)} → ${esc(sig.to_agent)}
            ${sig.task_id ? `· <button type="button" class="z-link" data-focus-origin="team:${esc(sid)}:sig:${esc(sig.id)}:task:${esc(sig.task_id)}" data-hive-act="inspect" data-id="${esc(sig.task_id)}">#${esc(sig.task_id)}</button>` : ''}
            · ${esc(mdPreview(sig.body, 120))}</p>`).join('')}</div>` : ''}
        ${s.overlord_resume ? `<div class="dacts"><button type="button" class="btn sm" data-hive-act="copy" data-v="${esc(s.overlord_resume)}">Copy Overlord link</button></div>` : ''}
      </div>` : '';
    return `<section class="panel z-swarm${blockers.length ? ' z-swarm-ops-blocked' : ''}" data-swarm-id="${esc(sid)}" aria-labelledby="z-team-title" data-focus-section="team">
      <div class="z-swarm-console z-team-head">
        ${icons.overlord(olState)}
        <div class="z-team-id">
          <h2 class="swarm-name z-h" id="z-team-title" tabindex="-1" data-focus-head>${hl(s.name, ctx.q, esc)}</h2>
          <div class="z-team-sub">${olState === 'working' ? '<i class="z-live-dot" aria-hidden="true"></i>' : ''}<span class="z-ol-word ${esc(olState)}">Overlord ${esc(olText)}</span>${s.status && s.status !== 'active' ? `<span class="z-sep" aria-hidden="true"> · </span><span class="z-team-status">${esc(s.status)}</span>` : ''}</div>
        </div>
        <div class="z-team-acts">
          ${disc(supplyKey, supplyOpen, `Supply <b>${sup.used}/${sup.cap}</b>`, 'supply' + (sup.level ? ' ' + sup.level : ''))}
          ${disc(topoKey, topoOpen, 'Topology', 'topo')}
          ${disc(detKey, detOpen, 'Team details', 'details')}
        </div>
      </div>
      ${banner}
      ${supplyOpen ? `<div class="z-team-panel" id="z-${esc(supplyKey.replace(':', '-'))}">${safeRender(topo.renderSupplyStrip, s)}</div>` : ''}
      ${topoOpen ? `<div class="z-team-panel z-topo" id="z-${esc(topoKey.replace(':', '-'))}">${safeRender(topo.renderSwarmMap, s, {closeKey: topoKey, width: ctx.topoWidth})}</div>` : ''}
      ${details}
      ${poolHtml(s, m, host, icons, ctx)}
    </section>`;
  }

  function safeSupply(topo, s) {
    try { return topo.supplyInfo(s); } catch { return null; }
  }

  // ---- Manual Ops Gate review baselines and the fenced command parser (shared with the drawer)
  const reviewedOpsState = Object.create(null);
  const opsBaselineDigest = Object.create(null);

  function markOpsReviewed(id, propRev, docDigest) {
    const rev = Number(propRev || 0);
    if (id != null && rev > 0) {
      const key = String(id);
      const digest = docDigest !== undefined ? String(docDigest || '') : (opsBaselineDigest[key] ?? '');
      reviewedOpsState[key] = {propRev: rev, digest};
      opsBaselineDigest[key] = digest;
    }
  }

  function stripFenceIndent(line, indent) {
    if (!indent) return line;
    let i = 0;
    while (i < indent.length && i < line.length && line[i] === indent[i]) i++;
    return line.slice(i);
  }

  function finalizeCodeLines(lines, indent) {
    const out = lines.map(l => stripFenceIndent(l, indent)).join('\n').replace(/^\n+|\n+$/g, '');
    return /\S/.test(out) ? out : '';
  }

  function parseCommandSegments(md) {
    const raw = String(md || '').replace(/\r\n?/g, '\n');
    const lines = raw.split('\n');
    const segs = [];
    let prose = [];
    let fence = null;
    let sawFence = false;
    const flushProse = () => {
      const text = prose.join('\n').trim();
      prose = [];
      if (text) segs.push({kind: 'prose', text});
    };
    for (const line of lines) {
      if (fence) {
        const closeM = line.match(/^[ \t]*(`{3,}|~{3,})[ \t]*$/);
        if (closeM && closeM[1][0] === fence.ch && closeM[1].length >= fence.len) {
          const code = finalizeCodeLines(fence.lines, fence.indent);
          if (code) segs.push({kind: 'code', lang: fence.lang, code});
          fence = null;
        } else {
          fence.lines.push(line);
        }
        continue;
      }
      const openM = line.match(/^([ \t]*(?:(?:[-+*]|\d+[.)])[ \t]+)?)(`{3,})([^`]*)$/)
        || line.match(/^([ \t]*(?:(?:[-+*]|\d+[.)])[ \t]+)?)(~{3,})(.*)$/);
      if (openM) {
        sawFence = true;
        flushProse();
        const info = (openM[3] || '').trim();
        const lang = info ? info.split(/\s+/)[0] : '';
        const indent = (openM[1] || '').replace(/[^ \t]/g, ' ');
        fence = {indent, ch: openM[2][0], len: openM[2].length, lang, lines: []};
      } else {
        prose.push(line);
      }
    }
    if (fence) {
      const code = finalizeCodeLines(fence.lines, fence.indent);
      if (code) segs.push({kind: 'code', lang: fence.lang, code});
    }
    flushProse();
    if (!sawFence && /\S/.test(raw)) {
      return [{kind: 'code', lang: '', code: raw.replace(/^\n+|\n+$/g, '')}];
    }
    return segs;
  }

  function parseCommandBlocks(md) {
    return parseCommandSegments(md).filter(s => s.kind === 'code');
  }

  HiveUI.parseCommandSegments = parseCommandSegments;

  function commandPreviewLines(code, maxLines = 4) {
    const clean = String(code || '').replace(/^\n+|\n+$/g, '');
    if (!/\S/.test(clean)) return '';
    const lines = clean.split('\n');
    const shown = lines.slice(0, maxLines).join('\n');
    return lines.length > maxLines ? `${shown}\n… (+${lines.length - maxLines} more lines)` : shown;
  }

  // ---- Queue rows: Manual Ops Gates, Evolution Chamber designs, creep signals
  const OPS_TIMING_WORD = {now: 'now', pre_merge: 'pre-merge', before_next_wave: 'before next wave', post_merge: 'post-merge', cleanup: 'cleanup'};
  const OPS_STATE_WORD = {pending: 'pending', authorized: 'authorized', completed: 'completed', skipped: 'skipped'};
  const okHeight = h => (/^\d+(?:\.\d+)?px$/.test(h || '') ? h : '');

  function opsScopeWord(g, esc) {
    if (g.gate_scope === 'swarm') return 'blocks team';
    if (g.gate_scope === 'task') return `blocks task${g.task_id ? ' #' + esc(g.task_id) : ''}`;
    return 'advisory';
  }

  // The rendered revision / digest baseline for one gate, and whether the Overmind reviewed it.
  function opsReview(g) {
    const isAuth = (g.ops_state || 'pending') === 'authorized';
    const propRev = Number(g.proposal_rev || 1);
    const decRev = Number(g.revision || 1);
    const docDig = String(g.doc_digest || '');
    const gateKey = String(g.id);
    if (opsBaselineDigest[gateKey] === undefined) {
      opsBaselineDigest[gateKey] = docDig;
    }
    const revSt = reviewedOpsState[gateKey];
    const reviewedCurrent = Boolean(revSt && revSt.propRev === propRev && revSt.digest === docDig);
    const serverDrifted = Boolean(g.doc_drifted);
    const docDrifted = Boolean(serverDrifted || (!reviewedCurrent && opsBaselineDigest[gateKey] !== docDig));
    const revChanged = Boolean(!reviewedCurrent && propRev > 1);
    const needsReview = !isAuth && (revChanged || docDrifted);
    const authDocLocked = isAuth && docDrifted;
    return {isAuth, propRev, decRev, docDig, docDrifted, revChanged, needsReview, authDocLocked};
  }

  // Safety flags stay explicit and uppercase: they are the words the Overmind must not miss.
  function opsStateFlag(g, human) {
    const st = g.ops_state || 'pending';
    if (isOpsExecuting(g)) {
      return g.status === 'discussing'
        ? '<span class="z-flag bad">RECONCILE NEEDED · CLAIM LOCKED</span>'
        : '<span class="z-flag ok">EXECUTING · CLAIMED</span>';
    }
    if (st === 'authorized') return '<span class="z-flag ok">authorized · Overlord running</span>';
    if (g.status === 'discussing') return `<span class="z-flag warn">${human ? 'Overlord replied' : 'awaiting Overlord'}</span>`;
    return '';
  }

  function decisionSummary(d) {
    if (d.summary && String(d.summary).trim()) return String(d.summary).trim();
    const raw = String(d.context_md || '').replace(/\r\n?/g, '\n').trim();
    if (!raw) return '';
    const firstPara = raw.split(/\n\s*\n/)[0] || raw;
    return firstPara.length > 220 ? firstPara.slice(0, 219).trimEnd() + '…' : firstPara;
  }

  // Provenance as quiet text links: origin, linked tasks (Inspector), PRs (GitHub) and readable docs.
  function decisionProvenanceHtml(d, host) {
    const {esc} = host;
    const lin = d.lineage || {};
    const links = [];
    if (d.swarm_name) {
      const origin = d.swarm_repo_name ? `${d.swarm_name} · ${d.swarm_repo_name}` : d.swarm_name;
      links.push(`<span class="z-prov-origin" title="${esc(d.swarm_goal || origin)}">${esc(origin)}</span>`);
    }
    const tasks = Array.isArray(lin.tasks) ? lin.tasks : [];
    if (tasks.length) {
      tasks.slice(0, 2).forEach(t => {
        const lbl = t.assignee ? `#${t.id} ${t.assignee}` : `#${t.id}`;
        links.push(`<button type="button" class="z-link" data-focus-origin="queue:${esc(d.id)}:task:${esc(t.id)}" data-hive-act="inspect" data-id="${esc(t.id)}" title="Inspect Drone #${esc(t.id)}: ${esc(t.title)}">${esc(lbl)}</button>`);
      });
    } else if (d.task_id) {
      links.push(`<button type="button" class="z-link" data-focus-origin="queue:${esc(d.id)}:task:${esc(d.task_id)}" data-hive-act="inspect" data-id="${esc(d.task_id)}" title="Inspect Drone #${esc(d.task_id)}">#${esc(d.task_id)}</button>`);
    }
    const prs = Array.isArray(lin.prs) ? lin.prs : [];
    prs.slice(0, 2).forEach(p => {
      const lbl = p.label || (p.number ? `PR #${p.number}` : 'PR');
      if (p.url) links.push(`<a class="z-link pr" href="${esc(p.url)}" target="_blank" rel="noopener noreferrer" title="${esc(p.title || lbl)}">${esc(lbl)}</a>`);
    });
    const docs = (Array.isArray(lin.docs) ? lin.docs : []).filter(x => x.readable);
    docs.slice(0, 2).forEach(doc => {
      links.push(`<button type="button" class="z-link doc" data-focus-origin="queue:${esc(d.id)}:doc:${esc(doc.idx)}" data-evo-open="${esc(d.id)}" data-doc-idx="${esc(doc.idx)}" title="Open ${esc(doc.display_path)}">${esc(doc.label)}</button>`);
    });
    return links.length ? `<p class="z-evo-prov">${links.join('<span class="z-sep" aria-hidden="true"> · </span>')}</p>` : '';
  }

  function linkedRefs(rec) {
    const lin = rec.lineage || {};
    const prs = (Array.isArray(lin.prs) ? lin.prs : []).map(p => p.number ? `PR #${p.number}` : '').filter(Boolean);
    return prs.slice(0, 2);
  }

  function qRowShell(item, opts, host, ctx) {
    const {esc} = host;
    const human = opts.human;
    const detKey = `q:${item.key}`;
    const detId = `zq-${item.key.replace(':', '-')}`;
    const detOpen = Boolean(opts.details) && isOpen(detKey, false);
    const meta = opts.meta.filter(Boolean).join('<span class="z-sep" aria-hidden="true"> · </span>');
    const extra = [opts.cls, ctx.rowCls].filter(Boolean).join(' ');
    return `<div class="dec z-dec-triage z-q-row ${esc(item.kind)}${human ? ' human' : ' agent'}${opts.crit ? ' crit' : ''}${extra ? ' ' + extra : ''}" data-dec-id="${esc(item.rec.id)}">
      ${human && opts.mark ? `<span class="z-q-mark">${opts.mark}</span>` : ''}
      <div class="z-q-main">
        <p class="z-q-l1"><span class="z-q-type">${esc(opts.type)}</span> <span class="dtitle">${opts.title}</span></p>
        <p class="z-q-l2">${meta}${opts.flags ? ` ${opts.flags}` : ''}</p>
      </div>
      <div class="z-q-acts">${opts.primary || ''}${opts.details
        ? toggleBtn(detKey, detOpen, opts.detailsLabel || 'Details', 'btn sm z-q-more', ` aria-controls="${esc(detId)}"`) : ''}</div>
      ${opts.details ? `<div class="z-q-details" id="${esc(detId)}"${detOpen ? '' : ' hidden'}>${opts.details}</div>` : ''}
    </div>`;
  }

  function opsRow(item, host, icons, ctx, human) {
    const g = item.rec;
    const {esc, ago} = host;
    const busy = typeof host.isDecisionPending === 'function' && host.isDecisionPending(g.id) ? ' disabled' : '';
    const isExec = isOpsExecuting(g);
    const summary = decisionSummary(g);
    const segs = parseCommandSegments(g.commands_md);
    const blocks = segs.filter(s => s.kind === 'code');
    const firstCodeIdx = segs.findIndex(s => s.kind === 'code');
    const leadingProse = firstCodeIdx > 0
      ? segs.slice(0, firstCodeIdx).filter(s => s.kind === 'prose').map(s => s.text).join('\n\n')
      : (firstCodeIdx < 0 ? segs.filter(s => s.kind === 'prose').map(s => s.text).join('\n\n') : '');
    const firstBlock = blocks[0] || null;
    const extraBlocks = Math.max(0, blocks.length - 1);
    const allowCardCopy = Boolean(firstBlock) && (
      !leadingProse
      || (!leadingProse.includes('\n') && leadingProse.length <= 120 && !/\b(rollback|revert|undo|fallback)\b/i.test(leadingProse))
    );
    const cmdRaw = firstBlock ? firstBlock.code : '';
    const cmdPreview = allowCardCopy ? commandPreviewLines(firstBlock.code, 4) : '';
    const {isAuth, propRev, decRev, docDig, docDrifted, revChanged, needsReview, authDocLocked} = opsReview(g);
    const revLockTip = docDrifted && !revChanged
      ? 'Linked runbook document changed on disk — open Review to check the updated runbook before acting'
      : `Runbook revised (rev ${propRev}) — open Review to check the updated runbook before acting`;
    // Quick actions keep their exact guards and data attributes; they live inside Details, never on the fold.
    const acts = isExec ? ''
      : isAuth
      ? `${authDocLocked
           ? `<button class="btn sm z-cmd-btn" data-ops-rev-locked="1" data-ops-action="complete" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" disabled title="${esc(revLockTip)}">I ran it (Done)</button>`
           : `<button class="btn sm z-cmd-btn" data-dec-act="approved" data-ops-action="complete" data-dec-quick="1" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>I ran it (Done)</button>`}
         <button class="btn sm z-cmd-btn" data-focus-origin="queue:discuss:${esc(g.id)}" data-evo-open="${esc(g.id)}" data-focus-reply="1">Revoke &amp; Discuss</button>
         <button class="btn sm z-cmd-btn bad z-skip" data-dec-act="rejected" data-ops-action="skip" data-dec-quick="1" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>Defer / Skip</button>`
      : `${needsReview
           ? `<button class="btn sm z-cmd-btn primary" data-ops-rev-locked="1" data-ops-action="authorize" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" disabled title="${esc(revLockTip)}">Authorize Overlord</button>
              <button class="btn sm z-cmd-btn" data-ops-rev-locked="1" data-ops-action="complete" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" disabled title="${esc(revLockTip)}">I ran it (Done)</button>`
           : `<button class="btn sm z-cmd-btn primary" data-dec-act="approved" data-ops-action="authorize" data-dec-quick="1" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>Authorize Overlord</button>
              <button class="btn sm z-cmd-btn" data-dec-act="approved" data-ops-action="complete" data-dec-quick="1" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>I ran it (Done)</button>`}
         <button class="btn sm z-cmd-btn" data-focus-origin="queue:discuss:${esc(g.id)}" data-evo-open="${esc(g.id)}" data-focus-reply="1">Discuss</button>
         <button class="btn sm z-cmd-btn bad z-skip" data-dec-act="rejected" data-ops-action="skip" data-dec-quick="1" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>Defer / Skip</button>`;
    const changeChip = (needsReview || authDocLocked)
      ? `<span class="z-flag warn">${docDrifted && !revChanged ? 'DOC CHANGED' : `REVISED · REV ${esc(propRev)}`}</span>`
      : '';
    const changeNote = (needsReview || authDocLocked)
      ? `<div class="z-ops-rev-note">${docDrifted && !revChanged
        ? 'Linked runbook document changed on disk. Open <b>Review</b> and check the updated runbook before authorizing or marking Done.'
        : `Runbook revised (rev ${esc(propRev)}). Open <b>Review</b> and check the full commands before authorizing or marking Done.`}</div>`
      : '';
    const authNote = isExec
      ? (g.status === 'discussing'
        ? '<div class="z-ops-auth-note">Post-execution doc drift detected after verified execution. Open <b>Inspect &amp; reconcile</b> to review preserved evidence and reconcile.</div>'
        : '<div class="z-ops-auth-note">Overlord verified the runbook and claimed execution. Quick actions are locked while running — open <b>Inspect execution</b> for details or recovery.</div>')
      : isAuth
        ? '<div class="z-ops-auth-note">Authorized for Overlord execution. The gate keeps blocking until the Overlord runs verification and calls <code>ops_gate_complete</code> (or you mark it Done).</div>'
        : '';
    const details = `${changeNote}${authNote}
      ${summary ? `<div class="z-evo-triage-sum md">${renderMarkdown(summary)}</div>` : ''}
      ${decisionProvenanceHtml(g, host)}
      ${leadingProse ? `<div class="z-ops-cmd-lead md">${renderMarkdown(leadingProse)}</div>` : ''}
      ${cmdPreview ? `<div class="z-ops-cmd-box">
        <pre><code>${esc(cmdPreview)}</code></pre>
        <button class="btn sm z-cmd-btn z-ops-copy-btn" data-hive-act="copy" data-v="${esc(cmdRaw)}" title="Copy ${extraBlocks ? 'first command block' : 'commands'}">Copy${extraBlocks ? ' #1' : ''}</button>
      </div>` : ''}
      ${!allowCardCopy && blocks.length ? `<div class="z-ops-more-blocks">Runbook combines instructions with ${blocks.length} command block${blocks.length > 1 ? 's' : ''} — open <b>Review</b> to follow the steps and copy each block in order</div>` : ''}
      ${allowCardCopy && extraBlocks ? `<div class="z-ops-more-blocks">+${extraBlocks} more command block${extraBlocks > 1 ? 's' : ''} — open <b>Review</b> to copy each one</div>` : ''}
      ${acts ? `<div class="dacts z-q-actions">${acts}</div>` : ''}`;
    const scope = opsScopeWord(g, esc);
    const reviewLabel = isExec ? (g.status === 'discussing' ? 'Inspect &amp; reconcile' : 'Inspect execution')
      : (needsReview || authDocLocked) ? 'Review update' : 'Review';
    const owner = human ? '' : (scope === 'advisory' ? 'Overlord' : `Overlord · still ${scope}`);
    return qRowShell(item, {
      human, type: 'Ops gate', crit: human && (g.gate_scope === 'swarm' || g.gate_scope === 'task' || isExec),
      mark: icons.mark('sc2_neural.png', 20),
      title: `#${esc(g.id)} ${hl(g.title, ctx.q, esc)}`,
      meta: [esc(g.swarm_name || 'No team'), esc(OPS_TIMING_WORD[g.ops_timing] || 'manual ops'),
        human ? esc(scope) : owner, ...linkedRefs(g).map(esc), `<span class="age">${esc(ago(g.created_at))}</span>`],
      flags: [opsStateFlag(g, human), changeChip].filter(Boolean).join(' '),
      primary: `<button type="button" class="btn sm z-q-review" data-focus-origin="queue:review:${esc(g.id)}" data-evo-open="${esc(g.id)}">${reviewLabel}</button>`,
      details,
    }, host, ctx);
  }

  function decisionRow(item, host, icons, ctx, human) {
    const d = item.rec;
    const {esc, ago} = host;
    const busy = typeof host.isDecisionPending === 'function' && host.isDecisionPending(d.id) ? ' disabled' : '';
    const summary = decisionSummary(d);
    const rec = d.recommendation ? mdPreview(d.recommendation, 160) : '';
    const comments = Array.isArray(d.comments) ? d.comments : [];
    const lastComment = comments.length ? comments[comments.length - 1] : null;
    const lastAuthor = lastComment ? (isHumanComment(lastComment) ? 'Overmind' : String(lastComment.author || 'agent')) : '';
    const replyPreview = lastComment
      ? (lastComment.body ? `${lastAuthor}: ${mdPreview(lastComment.body, 140)}` : '')
      : (d.overmind_reply ? `Overmind: ${mdPreview(d.overmind_reply, 140)}` : '');
    const optsCount = (HiveUI.evolution && typeof HiveUI.evolution.parseOptions === 'function')
      ? HiveUI.evolution.parseOptions(d).length
      : (Array.isArray(d.options) ? d.options.length : 0);
    const lin = d.lineage || {};
    const tasks = (Array.isArray(lin.tasks) && lin.tasks.length ? lin.tasks.map(t => t.id) : (d.task_id ? [d.task_id] : [])).slice(0, 1);
    const statusWord = d.status === 'discussing' ? (human ? 'Overlord replied' : 'awaiting Overlord') : 'open';
    const details = `${summary ? `<div class="z-evo-triage-sum md">${renderMarkdown(summary)}</div>` : ''}
      ${decisionProvenanceHtml(d, host)}
      ${replyPreview ? `<p class="z-evo-triage-reply">${esc(replyPreview)}</p>` : ''}
      ${rec ? `<p class="z-evo-triage-rec">Recommended: ${esc(rec)}</p>` : ''}
      <div class="dacts z-q-actions">
        <button class="btn sm z-cmd-btn" data-dec-act="approved" data-dec-quick="1" data-id="${esc(d.id)}" data-prop-rev="${esc(Number(d.proposal_rev || 1))}"${busy}>Quick approve</button>
        <button class="btn sm z-cmd-btn" data-focus-origin="queue:discuss:${esc(d.id)}" data-evo-open="${esc(d.id)}" data-focus-reply="1">Discuss</button>
      </div>`;
    return qRowShell(item, {
      human, type: 'Design',
      mark: icons.mark('sc2_evo.png', 20),
      title: `#${esc(d.id)} ${hl(d.title, ctx.q, esc)}`,
      meta: [esc(d.swarm_name || 'No team'), optsCount ? `${optsCount} options` : '', ...tasks.map(id => `task #${esc(id)}`),
        ...linkedRefs(d).map(esc), human ? '' : 'Overlord', esc(statusWord), `<span class="age">${esc(ago(d.created_at))}</span>`],
      primary: `<button type="button" class="btn sm z-q-review" data-focus-origin="queue:review:${esc(d.id)}" data-evo-open="${esc(d.id)}">Review</button>`,
      details,
    }, host, ctx);
  }

  function signalRow(item, host, icons, ctx, human) {
    const s = item.rec;
    const {esc, ago} = host;
    const word = SIG_WORD[s.kind] || String(s.kind || 'Signal');
    const owner = human ? 'Overmind' : (item.owner || `owner unknown${item.ownerRaw ? ' (' + item.ownerRaw + ')' : ''}`);
    const details = `<div class="md z-sig-body">${renderMarkdown(s.body)}</div>
      <p class="z-q-l2">${esc(s.from_agent || 'agent')} → ${esc(s.to_agent || 'unassigned')}${s.task_id ? ` · <button type="button" class="z-link" data-focus-origin="queue:sig:${esc(s.id)}:task:${esc(s.task_id)}" data-hive-act="inspect" data-id="${esc(s.task_id)}" title="Inspect Drone #${esc(s.task_id)}">task #${esc(s.task_id)}</button>` : ''}</p>
      <div class="dacts z-q-actions"><button class="btn sm z-cmd-btn" data-hive-act="resolve" data-id="${esc(s.id)}">Resolve</button></div>`;
    return qRowShell(item, {
      human, type: word, cls: 'sig',
      mark: icons.mark('sc2_overseer.png', 20),
      title: `${s.task_id ? `From #${esc(s.task_id)} — ` : ''}${hl(mdPreview(s.body, 110) || word, ctx.q, esc)}`,
      meta: [esc(s.swarm_name || 'No team'), `${esc(s.from_agent || 'agent')} → ${esc(owner)}`,
        `<span class="age">${esc(ago(s.created_at))}</span>`],
      details, detailsLabel: 'View',
    }, host, ctx);
  }

  function queueRow(item, host, icons, ctx, human, rowCls) {
    const c = rowCls ? {...ctx, rowCls} : ctx;
    if (item.kind === 'ops') return opsRow(item, host, icons, c, human);
    if (item.kind === 'signal') return signalRow(item, host, icons, c, human);
    return decisionRow(item, host, icons, c, human);
  }

  function resolvedOpsRow(g, host) {
    const {esc, ago} = host;
    const st = g.ops_state || (g.status === 'rejected' ? 'skipped' : 'completed');
    const note = g.ops_evidence || g.overmind_reply || '';
    const meta = [g.swarm_name, OPS_STATE_WORD[st] || st, OPS_TIMING_WORD[g.ops_timing] || '', g.task_id ? `task #${g.task_id}` : '']
      .filter(Boolean).map(esc).join(' · ');
    return `<button type="button" class="z-hist-row z-dec-resolved ${esc(st === 'completed' ? 'approved' : 'rejected')}" data-focus-origin="history:${esc(g.id)}" data-evo-open="${esc(g.id)}" title="Open ops gate #${esc(g.id)}">
      <span class="z-hist-l1"><span class="dtitle">#${esc(g.id)} ${esc(g.title)}</span><span class="age">${esc(ago(g.updated_at || g.decided_at || g.created_at))}</span></span>
      <span class="z-hist-l2">${meta}${note ? ` · ${st === 'completed' ? 'Verified' : 'Note'}: ${esc(mdPreview(note, 140))}` : ''}</span>
    </button>`;
  }

  function resolvedDecisionRow(d, host) {
    const {esc, ago} = host;
    const meta = [d.swarm_name, d.status].filter(Boolean).map(esc).join(' · ');
    return `<button type="button" class="z-hist-row z-dec-resolved ${esc(d.status)}" data-focus-origin="history:${esc(d.id)}" data-evo-open="${esc(d.id)}" title="Open decision #${esc(d.id)}">
      <span class="z-hist-l1"><span class="dtitle">#${esc(d.id)} ${esc(d.title)}</span><span class="age">${esc(ago(d.decided_at || d.created_at))}</span></span>
      <span class="z-hist-l2">${meta}${d.overmind_reply ? ` · Overmind: ${esc(mdPreview(d.overmind_reply, 140))}` : ''}</span>
    </button>`;
  }

  function historyHtml(data, host) {
    const recentOps = Array.isArray(data.recent_ops_gates) ? data.recent_ops_gates : [];
    const recentDecs = Array.isArray(data.recent_decisions) ? data.recent_decisions : [];
    if (!recentOps.length && !recentDecs.length) return '';
    const open = isOpen('queue:history', false);
    const group = (key, label, list, fn) => {
      const gOpen = isOpen(key, false);
      return `<div class="z-evo-history${gOpen ? '' : ' collapsed'}">
        ${toggleBtn(key, gOpen, `<span class="z-group-label">${escHtml(label)}</span><span class="z-group-count">${list.length}</span>`, 'z-group-head')}
        ${gOpen ? `<div class="z-group-body" data-hive-scroll="${escHtml(key)}">${list.map(x => fn(x, host)).join('')}</div>` : ''}
      </div>`;
    };
    return `<div class="z-q-history" id="zq-history"${open ? '' : ' hidden'}>
      ${recentOps.length ? group('ops-history', 'Recent ops gates', recentOps, resolvedOpsRow) : ''}
      ${recentDecs.length ? group('evo-history', 'Recent decisions', recentDecs, resolvedDecisionRow) : ''}
    </div>`;
  }

  function queueHtml(ctx, host, icons) {
    const {esc} = host;
    const {human, agent} = ctx.queue;
    const data = ctx.data;
    const hasHistory = (data.recent_ops_gates || []).length || (data.recent_decisions || []).length;
    const histOpen = isOpen('queue:history', false);
    const histBtn = hasHistory ? toggleBtn('queue:history', histOpen, 'History', 'z-q-tab', ' aria-controls="zq-history"') : '';
    const history = historyHtml(data, host);
    if (!human.length && !agent.length) {
      return `<section class="panel z-queue clear" aria-label="Overmind queue" data-focus-section="queue">
        <div class="z-q-head"><h2 class="z-h z-q-clear" tabindex="-1" data-focus-head>All clear</h2>${histBtn}</div>
        ${history}
      </section>`;
    }
    const agentOpen = isOpen('queue:agent', false);
    const allOpen = isOpen('queue:all', false);
    const warn = [];
    const execN = agent.filter(i => i.kind === 'ops' && isOpsExecuting(i.rec)).length;
    const driftN = agent.filter(i => i.kind === 'ops' && (() => { const r = opsReview(i.rec); return r.needsReview || r.authDocLocked; })()).length;
    const teamBlockN = agent.filter(i => i.kind === 'ops' && i.rec.gate_scope === 'swarm').length;
    if (execN) warn.push(`<span class="z-flag ok">${execN} claimed execution${execN > 1 ? 's' : ''}</span>`);
    if (driftN) warn.push(`<span class="z-flag warn">${driftN} runbook changed</span>`);
    if (teamBlockN) warn.push(`<span class="z-flag bad">${teamBlockN} blocks a team</span>`);
    const agentBtn = agent.length
      ? toggleBtn('queue:agent', agentOpen, `With Overlord <span class="z-q-n">${agent.length}</span>`, 'z-q-tab', ' aria-controls="zq-agent"')
      : '';
    const teams = [...new Set(human.map(i => i.sid))];
    const filterOn = allOpen && queueTeam && teams.includes(queueTeam);
    const list = filterOn ? human.filter(i => i.sid === queueTeam) : human;
    const rows = list.map((it, i) => queueRow(it, host, icons, ctx, true,
      [i >= 4 ? 'z-q-over4' : '', i >= 2 ? 'z-q-over2' : ''].filter(Boolean).join(' '))).join('');
    const critBelow = n => human.slice(n).filter(i => i.kind === 'ops').length;
    const showAll = human.length > 2
      ? `<button type="button" class="z-q-showall${human.length > 4 ? '' : ' phone-only'}" data-hive-toggle="queue:all" aria-expanded="${allOpen}">`
        + (allOpen ? 'Show fewer' : `Show all ${human.length}`
          + (critBelow(4) ? `<span class="z-crit-desk"> · ${plural(critBelow(4), 'more ops gate')} below</span>` : '')
          + (critBelow(2) ? `<span class="z-crit-phone"> · ${plural(critBelow(2), 'more ops gate')} below</span>` : ''))
        + '</button>'
      : '';
    const teamName = sid => {
      const f = ctx.facts.find(x => x.sid === sid);
      return f ? f.s.name : 'No team';
    };
    const teamFilter = allOpen && teams.length > 1
      ? `<div class="z-q-teams" role="group" aria-label="Filter the queue by team">
          <button type="button" class="z-pill" data-hive-qteam="" aria-pressed="${!filterOn}">All teams</button>
          ${teams.map(sid => `<button type="button" class="z-pill" data-hive-qteam="${esc(sid)}" aria-pressed="${filterOn && queueTeam === sid}">${esc(teamName(sid))}</button>`).join('')}
        </div>` : '';
    const breakdown = agentOpen ? [['ops', 'ops gate'], ['signal', 'signal'], ['design', 'design']]
      .map(([k, l]) => [agent.filter(i => i.kind === k).length, l]).filter(([n]) => n).map(([n, l]) => plural(n, l)).join(' · ') : '';
    return `<section class="panel z-queue" aria-label="Overmind queue" data-focus-section="queue">
      <div class="z-q-head">
        <h2 class="z-h" tabindex="-1" data-focus-head>${human.length ? `Needs Overmind <span class="z-q-n">${human.length}</span>` : 'Nothing needs you'}</h2>
        ${agentBtn}${warn.length && !agentOpen ? `<span class="z-q-warn">${warn.join(' ')}</span>` : ''}${histBtn}
      </div>
      ${teamFilter}
      ${human.length ? `<div class="z-q-list${allOpen ? ' all' : ''}">${rows}</div>` : ''}
      ${showAll}
      ${agent.length ? `<div class="z-q-agent" id="zq-agent"${agentOpen ? '' : ' hidden'}>
        <p class="z-q-sub">With Overlord${breakdown ? ` · ${breakdown}` : ''}${warn.length ? ` ${warn.join(' ')}` : ''}</p>
        ${agent.map(it => queueRow(it, host, icons, ctx, false)).join('')}
      </div>` : ''}
      ${history}
    </section>`;
  }

  // ---- Reports
  const REP_FILTERS = [['all', 'All'], ['hourly', '1h'], ['meta_2h', '2h Meta'], ['queen_patrol', 'Queen'], ['daily_sweep', 'Defiler']];
  const REP_SRC = {hourly: 'Overlord · 1h', meta_2h: 'Overlord · 2h meta', queen_patrol: 'Queen · patrol', daily_sweep: 'Defiler · sweep'};
  const REP_SHOWN = 5;
  const REP_READ_FILL = 3;

  function reportRow(r, host) {
    const {esc, ago} = host;
    const key = `rep:${r.id}`;
    const open = isOpen(key, false);
    const unread = !r.acknowledged_at;
    return `<div class="rep${unread ? ' unread' : ''}${open ? '' : ' collapsed'}" data-rep-id="${esc(r.id)}">
      <button type="button" class="rephead" data-hive-toggle="${esc(key)}" aria-expanded="${open}">
        <span class="z-rep-l1">${unread ? '<span class="z-dot" aria-hidden="true"></span><span class="z-sr">Unread: </span>' : ''}<span class="z-rep-src">${esc(REP_SRC[r.kind] || r.kind || 'Report')}</span>${r.swarm_name ? `<span class="z-rep-team">${esc(r.swarm_name)}</span>` : ''}<span class="age">${esc(ago(r.created_at))}</span></span>
        ${open ? '' : `<span class="z-rep-preview">${esc(mdPreview(r.summary_md, 160))}</span>`}
      </button>
      ${open ? `<div class="md">${renderMarkdown(r.summary_md)}</div>${unread ? `<div class="dacts"><button type="button" class="btn sm" data-hive-act="ack" data-id="${esc(r.id)}">Ack</button></div>` : ''}` : ''}
    </div>`;
  }

  function reportsPanel(ctx, host) {
    const {esc} = host;
    const data = ctx.data;
    const q = ctx.q;
    const repFilter = typeof host.getRepFilter === 'function' ? host.getRepFilter() : 'all';
    const all = Array.isArray(data.reports) ? data.reports : [];
    const viewFact = ctx.facts.find(f => f.sid === ctx.viewId);
    const teamScope = repScope === 'team' && viewFact;
    const scoped = teamScope ? all.filter(r => r.swarm_id != null && String(r.swarm_id) === String(viewFact.s.id)) : all;
    const loadedUnread = all.filter(r => !r.acknowledged_at).length;
    const summaryUnread = data.summary ? Number(data.summary.unread_reports) : NaN;
    const unreadTotal = Number.isFinite(summaryUnread) ? Math.max(summaryUnread, loadedUnread) : loadedUnread;
    const countsComplete = !(Number.isFinite(summaryUnread) && summaryUnread > loadedUnread);
    const unreadBy = {};
    scoped.forEach(r => { if (!r.acknowledged_at) unreadBy[r.kind] = (unreadBy[r.kind] || 0) + 1; });
    const scopedUnread = Object.values(unreadBy).reduce((a, b) => a + b, 0);
    const byNewest = (a, b) => (b.created_at || 0) - (a.created_at || 0) || (b.id || 0) - (a.id || 0);
    const shown = scoped
      .filter(r => repFilter === 'all' || r.kind === repFilter)
      .filter(r => !q || has([r.summary_md, r.author, r.swarm_name, r.kind], q));
    const unread = shown.filter(r => !r.acknowledged_at).sort(byNewest);
    const read = shown.filter(r => r.acknowledged_at).sort(byNewest);
    const first = unread.slice(0, REP_SHOWN);
    const fill = read.slice(0, Math.min(REP_READ_FILL, REP_SHOWN - first.length));
    const rest = [...unread.slice(REP_SHOWN), ...read.slice(fill.length)];
    const moreKey = 'rep-archive';
    const moreOpen = isOpen(moreKey, Boolean(q));

    const pills = REP_FILTERS.map(([k, l]) => {
      const n = k === 'all' ? (teamScope ? (countsComplete ? scopedUnread : 0) : unreadTotal) : (countsComplete ? (unreadBy[k] || 0) : 0);
      return `<button type="button" class="z-pill" data-rep-filter="${k}" aria-pressed="${repFilter === k}"${n ? ` title="${n} unread"` : ''}>${l}${n ? ` · ${n}` : ''}</button>`;
    }).join('');
    const body = shown.length
      ? first.map(r => reportRow(r, host)).join('') + fill.map(r => reportRow(r, host)).join('')
        + (rest.length ? `<div class="z-group z-rep-archive${moreOpen ? '' : ' collapsed'}">
            ${toggleBtn(moreKey, moreOpen, `<span class="z-group-label">More reports</span><span class="z-group-count">${rest.length}</span>`, 'z-group-head')}
            ${moreOpen ? `<div class="z-group-body" data-hive-scroll="rep-archive">${rest.map(r => reportRow(r, host)).join('')}</div>` : ''}
          </div>` : '')
      : `<p class="z-quiet">${q || repFilter !== 'all' || teamScope ? 'No matching reports' : 'No reports yet'}</p>`;
    const windowNote = !countsComplete
      ? `<p class="z-rep-note">Showing the ${loadedUnread} unread loaded of ${esc(unreadTotal)}. Ack to load older reports.</p>` : '';
    return `<section class="panel z-reports" aria-labelledby="z-rep-title" data-focus-section="reports">
      <div class="phead"><h3 class="z-h" id="z-rep-title" tabindex="-1" data-focus-head>Reports${unreadTotal ? ` <span class="z-rep-unread">· ${esc(unreadTotal)} unread</span>` : ''}</h3>
        <span class="z-rep-scope" role="group" aria-label="Report scope">
          <button type="button" class="z-pill" data-hive-scope="all" aria-pressed="${!teamScope}">All teams</button>
          <button type="button" class="z-pill" data-hive-scope="team" aria-pressed="${Boolean(teamScope)}"${viewFact ? '' : ' disabled'}>Selected team</button>
        </span>
      </div>
      ${teamScope ? `<p class="z-rep-scope-lbl">Showing ${esc(viewFact.s.name)} only · Queen and Defiler reports stay under All teams</p>` : ''}
      <div class="z-rep-filters" role="group" aria-label="Report kind">${pills}</div>
      ${windowNote}
      <div class="z-rep-list" data-hive-scroll="reports">${body}</div>
    </section>`;
  }

  // ---- Queen telemetry (global)
  const STATUS_ORDER = ['in_progress', 'claimed', 'pr_open', 'blocked', 'queued', 'proposed', 'done', 'dropped'];
  const STATUS_WORD = {in_progress: 'in progress', claimed: 'claimed', pr_open: 'PR open', blocked: 'blocked', queued: 'queued', proposed: 'proposed', done: 'done', dropped: 'dropped'};

  function telemetryPanel(ctx, host, icons) {
    const {esc, ago} = host;
    const data = ctx.data;
    const ci = (Array.isArray(data.ci_failures) ? data.ci_failures : []).slice()
      .sort((a, b) => (Number(b.failures) || 0) - (Number(a.failures) || 0) || (Number(b.latest) || 0) - (Number(a.latest) || 0));
    const statSwarms = (Array.isArray(data.swarms) ? data.swarms : []).filter(s => s && s.stats && typeof s.stats === 'object');
    if (!ci.length && !statSwarms.length) return '';
    const more = isOpen('queen:more', false);
    const ciRow = c => `<tr><th scope="row" class="z-ci-name" title="${esc(c.check_name)}">${esc(c.check_name)}</th>
      <td>${esc(Number(c.failures) || 0)}</td><td>${esc(Number(c.efforts) || 0)}</td><td class="age">${esc(ago(c.latest))}</td></tr>`;
    const table = rows => `<table class="z-ci-table"><thead><tr><th scope="col">Check</th><th scope="col">Failures</th><th scope="col">Efforts</th><th scope="col">Last seen</th></tr></thead>
      <tbody>${rows.map(ciRow).join('')}</tbody></table>`;
    const rank = k => { const i = STATUS_ORDER.indexOf(k); return i < 0 ? STATUS_ORDER.length : i; };
    const throughput = statSwarms.map(s => {
      const st = s.stats;
      const counts = st.counts_by_status && typeof st.counts_by_status === 'object' ? st.counts_by_status : {};
      const parts = Object.keys(counts).filter(k => Number(counts[k]) > 0).sort((a, b) => rank(a) - rank(b))
        .map(k => `${esc(Number(counts[k]))} ${esc(STATUS_WORD[k] || k)}`).join(' · ');
      const done24 = st.completed_24h === null || st.completed_24h === undefined ? '' : esc(Number(st.completed_24h));
      return `<tr><th scope="row">${esc(s.name)}</th><td>${done24}</td><td class="z-tp-counts">${parts}</td></tr>`;
    }).join('');
    const extra = ci.length > 3 || throughput;
    return `<section class="panel z-telemetry${more ? ' expanded' : ''}" aria-labelledby="z-queen-title" data-focus-section="queen">
      <div class="phead">${icons.mark('sc2_queen.png', 22)}<h3 class="z-h" id="z-queen-title" tabindex="-1" data-focus-head>Queen telemetry</h3><span class="z-scope-word">Global</span></div>
      <p class="z-q-sub">Recurring CI failures across efforts</p>
      ${ci.length ? table(ci.slice(0, 3)) : '<p class="z-quiet">No recurring CI failures</p>'}
      ${extra ? toggleBtn('queen:more', more, ci.length > 3 ? `All ${ci.length} checks and team throughput` : 'Team throughput', 'z-group-head z-queen-more') : ''}
      ${more ? `${ci.length > 3 ? table(ci.slice(3)) : ''}
        ${throughput ? `<table class="z-tp-table"><caption class="z-q-sub">Team throughput · done counts the last 24 hours</caption>
          <thead><tr><th scope="col">Team</th><th scope="col">Done 24h</th><th scope="col">Tasks by status</th></tr></thead><tbody>${throughput}</tbody></table>` : ''}` : ''}
    </section>`;
  }

  // ---- Refresh-safe rendering
  const FOCUS_KEYS = [
    ['focusOrigin', 'data-focus-origin'],
    ['decInput', 'data-dec-input'],
    ['decAct', 'data-dec-act'],
    ['evoOpen', 'data-evo-open'],
    ['hiveToggle', 'data-hive-toggle'],
    ['hiveTeam', 'data-hive-team'],
    ['hiveTeamSelect', 'data-hive-team-select'],
    ['hiveScope', 'data-hive-scope'],
    ['hiveQteam', 'data-hive-qteam'],
    ['repFilter', 'data-rep-filter'],
    ['hiveAct', 'data-hive-act'],
  ];

  // Controls can repeat (several "Copy resume" buttons, a Review and a Discuss per gate), so a focused
  // control is identified by its attributes plus its position among the controls that share them.
  // A candidate must be focusable right now: rendered (not display:none or hidden), enabled and not inert.
  function focusable(x) {
    if (!x) return false;
    if (typeof x.getClientRects === 'function' && !x.getClientRects().length) return false;
    if (x.disabled) return false;
    return !(typeof x.closest === 'function' && x.closest('[inert]'));
  }

  function focusSiblings(h, f) {
    return Array.from(h.querySelectorAll(`[${f.attr}]`)).filter(x => (
      x.dataset[f.prop] === f.val && x.tagName === f.tag && x.dataset.id === f.id
      && x.dataset.v === f.v && x.dataset.opsAction === f.opsAction
      && x.dataset.propRev === f.propRev && x.dataset.decRev === f.decRev
      && x.dataset.docDigest === f.docDigest) && focusable(x));
  }

  // Focus el and report whether it actually took focus.
  function focusNow(el) {
    if (!el || typeof el.focus !== 'function') return false;
    el.focus({preventScroll: true});
    return typeof document === 'undefined' || !('activeElement' in document) || document.activeElement === el
      || document.activeElement === null || document.activeElement === undefined;
  }

  function captureState(h) {
    const st = {scrollTop: h.scrollTop, scrolls: {}, focus: null};
    document.querySelectorAll('[data-dec-input]').forEach(el => {
      const id = el.dataset.decInput;
      decDrafts[id] = el.value;
      decView[id] = {height: okHeight(el.style && el.style.height), scrollTop: el.scrollTop};
    });
    h.querySelectorAll('[data-hive-scroll]').forEach(el => { st.scrolls[el.dataset.hiveScroll] = [el.scrollTop, el.scrollLeft]; });
    const ae = document.activeElement;
    if (ae && ae.dataset && h.contains(ae)) {
      for (const [prop, attr] of FOCUS_KEYS) {
        if (ae.dataset[prop] === undefined) continue;
        st.focus = {
          prop, attr, val: ae.dataset[prop], id: ae.dataset.id, v: ae.dataset.v,
          opsAction: ae.dataset.opsAction, propRev: ae.dataset.propRev, decRev: ae.dataset.decRev,
          docDigest: ae.dataset.docDigest,
          tag: ae.tagName,
        };
        st.focus.nth = Math.max(0, focusSiblings(h, st.focus).indexOf(ae));
        if (prop === 'decInput') st.focus.sel = [ae.selectionStart, ae.selectionEnd, ae.selectionDirection];
        break;
      }
      // Plain links (PR chips, provenance) carry no data identity: remember them by href and position.
      if (!st.focus && ae.tagName === 'A' && typeof ae.getAttribute === 'function' && ae.getAttribute('href')) {
        const href = ae.getAttribute('href');
        st.link = {href, nth: Math.max(0, Array.from(h.querySelectorAll('a')).filter(a => a.getAttribute('href') === href && focusable(a)).indexOf(ae))};
      }
      const sec = typeof ae.closest === 'function' ? ae.closest('[data-focus-section]') : null;
      if (sec && sec.dataset) st.section = sec.dataset.focusSection;
    }
    return st;
  }

  function restoreState(h, st) {
    const f = st.focus;
    let restored = false;
    if (f) {
      const same = focusSiblings(h, f);
      const el = same[f.nth] || same[0];
      if (el && focusNow(el)) {
        restored = true;
        if (f.sel && typeof el.setSelectionRange === 'function') el.setSelectionRange(f.sel[0], f.sel[1], f.sel[2] || 'none');
      }
    }
    if (!restored && st.link) {
      const same = Array.from(h.querySelectorAll('a')).filter(a => a.getAttribute('href') === st.link.href && focusable(a));
      const el = same[st.link.nth] || same[0];
      if (el && focusNow(el)) restored = true;
    }
    // The focused item went away (acked, resolved, filtered): land on its section heading, never a new action.
    if (!restored && st.section && typeof h.querySelector === 'function'
        && (!document.activeElement || document.activeElement === document.body || !h.contains(document.activeElement))) {
      const head = h.querySelector(`[data-focus-section="${st.section}"] [data-focus-head]`);
      if (focusable(head)) focusNow(head);
    }
    h.querySelectorAll('[data-dec-input]').forEach(el => {
      const v = decView[el.dataset.decInput];
      if (v && v.scrollTop) el.scrollTop = v.scrollTop;
    });
    h.querySelectorAll('[data-hive-scroll]').forEach(el => {
      const s = st.scrolls[el.dataset.hiveScroll];
      if (s) { el.scrollTop = s[0]; el.scrollLeft = s[1]; }
    });
    h.scrollTop = st.scrollTop;
  }

  function pruneDrafts(openDecisions, recentDecisions) {
    const openIds = new Set((openDecisions || []).map(d => String(d.id)));
    const keep = id => openIds.has(id) || Boolean(
      HiveUI.evolution && typeof HiveUI.evolution.keepActiveOpen === 'function'
      && HiveUI.evolution.keepActiveOpen(id, recentDecisions)
    );
    Object.keys(decDrafts).forEach(id => { if (!keep(id)) clearDraft(id); });
    Object.keys(decView).forEach(id => { if (!keep(id)) delete decView[id]; });
    Object.keys(reviewedOpsState).forEach(id => { if (!keep(id)) delete reviewedOpsState[id]; });
    Object.keys(opsBaselineDigest).forEach(id => { if (!keep(id)) delete opsBaselineDigest[id]; });
    if (typeof document !== 'undefined' && document && typeof document.querySelectorAll === 'function') {
      document.querySelectorAll('[data-dec-input]').forEach(el => {
        if (!keep(String(el.dataset.decInput))) el.value = '';
      });
    }
  }

  const GROUP_RANK = {active: 0, paused: 1, done: 2};

  // Width the open map may use: its current viewport, else the team panel's content box (680 minimum).
  function topoWidth(h) {
    if (!h || typeof h.querySelector !== 'function') return 0;
    const scroller = h.querySelector('.z-topo-scroll');
    if (scroller && scroller.clientWidth) return scroller.clientWidth;
    const panel = h.querySelector('.z-team-area .z-swarm');
    return panel && panel.clientWidth ? panel.clientWidth - 32 : 0;
  }

  function renderHive(hiveData, q, host) {
    if (!hiveData || !host) return;
    const h = host.$('hive');
    if (!h) return;
    lastHost = host;
    q = String(q || '').trim().toLowerCase();
    const {esc} = host;
    const icons = iconKit();
    const topo = HiveUI.topology || {};
    const st = captureState(h);
    const allOpenGates = [...(hiveData.open_decisions || []), ...(hiveData.open_ops_gates || [])];
    const allRecentGates = [...(hiveData.recent_decisions || []), ...(hiveData.recent_ops_gates || [])];
    // Forget drafts of decisions/ops gates that were resolved elsewhere (CLI, MCP, another tab).
    pruneDrafts(allOpenGates, allRecentGates);
    if (HiveUI.evolution && typeof HiveUI.evolution.pruneDrafts === 'function') {
      HiveUI.evolution.pruneDrafts(allOpenGates, allRecentGates);
    }

    const swarms = (Array.isArray(hiveData.swarms) ? hiveData.swarms : []).filter(s => s && typeof s === 'object');
    const queue = buildQueue(hiveData);
    const facts = swarms.map(s => teamFacts(s, queue));
    const byId = new Map(facts.map(f => [f.sid, f]));
    if (chosenTeam !== null && !byId.has(chosenTeam)) chosenTeam = null;
    if (autoTeam === null || !byId.has(autoTeam)) autoTeam = facts.length ? pickTeam(facts) : null;
    const matches = new Map(swarms.map(s => [sidOf(s), teamMatch(s, q)]));
    let viewId = chosenTeam !== null ? chosenTeam : autoTeam;
    if (q && (!viewId || !(matches.get(viewId) || {}).hit)) {
      // Temporarily focus the first matching team; clearing the Filter restores the chosen one.
      const first = facts.slice().sort((a, b) => (GROUP_RANK[a.group] - GROUP_RANK[b.group]) || byName(a.s, b.s))
        .find(f => (matches.get(f.sid) || {}).hit);
      if (first) viewId = first.sid;
    }
    const gateByTask = new Map();
    (Array.isArray(hiveData.open_ops_gates) ? hiveData.open_ops_gates : []).forEach(g => {
      if (g && g.task_id != null && !gateByTask.has(String(g.task_id))) gateByTask.set(String(g.task_id), g);
    });
    const loadedUnread = (Array.isArray(hiveData.reports) ? hiveData.reports : []).filter(r => r && !r.acknowledged_at).length;
    const sumUnread = hiveData.summary ? Number(hiveData.summary.unread_reports) : NaN;
    const unreadTotal = Number.isFinite(sumUnread) ? Math.max(sumUnread, loadedUnread) : loadedUnread;
    const ctx = {data: hiveData, q, queue, facts, matches, viewId, gateByTask, unreadTotal, topoWidth: topoWidth(h)};

    const view = viewId !== null ? byId.get(viewId) : null;
    let team;
    if (!swarms.length) {
      team = '<section class="panel z-swarm z-empty-team" data-focus-section="team"><p class="z-quiet" tabindex="-1" data-focus-head>No Swarms yet. Start an Overlord session and call <code>swarm_create</code> via <code>gj</code> MCP.</p></section>';
    } else if (q && !facts.some(f => (matches.get(f.sid) || {}).hit)) {
      team = `<section class="panel z-swarm z-empty-team" data-focus-section="team"><p class="z-quiet" tabindex="-1" data-focus-head>No teams, Drones or signals match “${esc(q)}”. The queue above is unfiltered.</p></section>`;
    } else {
      team = teamHtml(view.s, matches.get(viewId), host, icons, topo, ctx);
    }
    const activity = isOpen('activity', false);
    const html = `<div class="z-shell${activity ? ' act-on' : ''}">`
      + rosterHtml(ctx, host, topo)
      + `<div class="z-work">${queueHtml(ctx, host, icons)}<div class="z-team-area">${team}</div></div>`
      + `<div class="z-side" id="z-activity">`
      + '<div class="z-side-back"><button type="button" class="btn sm" data-hive-toggle="activity" aria-expanded="true">Back to Pool</button></div>'
      + reportsPanel(ctx, host) + telemetryPanel(ctx, host, icons)
      + '</div></div>';

    // Nothing changed since the last paint: leave the DOM (focus, selection, hover, scroll) untouched.
    if (h === lastEl && html === lastHtml) return;
    lastEl = h;
    lastHtml = html;
    h.innerHTML = html;
    restoreState(h, st);
  }

  function rerender(host) {
    const hst = host || lastHost;
    const data = hst && typeof hst.getHiveData === 'function' ? hst.getHiveData() : null;
    if (data) renderHive(data, typeof hst.getQuery === 'function' ? hst.getQuery() : '', hst);
  }

  function clearDraft(id, submittedRaw) {
    const key = String(id);
    if (submittedRaw === undefined || decDrafts[key] === submittedRaw) {
      delete decDrafts[key];
      delete decView[key];
    }
  }

  // Roster choice: a deliberate team wins until removed, and returns the work area to the Pool.
  function selectTeam(id) {
    chosenTeam = String(id);
    toggles.activity = false;
  }

  function handleClick(ev, host) {
    const target = ev && ev.target;
    if (!target || typeof target.closest !== 'function') return false;
    const root = host && typeof host.$ === 'function' ? host.$('hive') : null;
    const inRoot = el => !root || typeof root.contains !== 'function' || root.contains(el);
    const el = target.closest('[data-hive-toggle]');
    if (el && el.dataset) {
      const key = el.dataset.hiveToggle;
      // The header's Activity switch lives outside #hive; every other toggle must be ours.
      if (!inRoot(el) && key !== 'activity') return false;
      const next = el.getAttribute('aria-expanded') !== 'true';
      toggles[key] = next;
      // Supply and Topology are mutually exclusive disclosures of the same team.
      const m = /^(supply|topo):(.*)$/.exec(key || '');
      if (m && next) toggles[(m[1] === 'supply' ? 'topo:' : 'supply:') + m[2]] = false;
      rerender(host);
      // The Pool's switch and Back to Pool share the toggle key but never show together: hand focus across.
      // The phone header's persistent #actbtn keeps its own focus while its caption changes.
      if (key === 'activity' && inRoot(el) && root && typeof root.querySelector === 'function') {
        const target = root.querySelector(next ? '.z-side-back button' : '.z-act-btn');
        if (focusable(target)) focusNow(target);
      }
      return true;
    }
    const team = target.closest('[data-hive-team]');
    if (team && team.dataset && team.dataset.hiveTeam !== undefined && inRoot(team)) {
      selectTeam(team.dataset.hiveTeam);
      rerender(host);
      return true;
    }
    const scope = target.closest('[data-hive-scope]');
    if (scope && scope.dataset && scope.dataset.hiveScope !== undefined && inRoot(scope)) {
      repScope = scope.dataset.hiveScope === 'team' ? 'team' : 'all';
      rerender(host);
      return true;
    }
    const qt = target.closest('[data-hive-qteam]');
    if (qt && qt.dataset && qt.dataset.hiveQteam !== undefined && inRoot(qt)) {
      queueTeam = String(qt.dataset.hiveQteam || '');
      rerender(host);
      return true;
    }
    return false;
  }

  if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    // Keyboard access for the remaining non-button controls (role="button" spans and SVG nodes).
    document.addEventListener('keydown', ev => {
      if ((ev.key !== 'Enter' && ev.key !== ' ') || ev.metaKey || ev.ctrlKey || ev.altKey) return;
      const el = ev.target;
      if (!el || typeof el.matches !== 'function') return;
      if (!el.matches('#hive [role="button"][data-hive-toggle], #hive [role="button"][data-hive-act], #hive [role="button"][data-evo-open]')) return;
      ev.preventDefault();
      el.click();
    });
    // The phone team switcher is a native <select>.
    document.addEventListener('change', ev => {
      const el = ev && ev.target;
      if (!el || typeof el.matches !== 'function' || !el.matches('#hive [data-hive-team-select]')) return;
      selectTeam(el.value);
      rerender();
    });
  }
  // GIFs cannot be paused by CSS: re-render with static art the moment the motion preference changes.
  if (HiveUI.motion && typeof HiveUI.motion.onChange === 'function') {
    HiveUI.motion.onChange(() => { lastHtml = ''; rerender(); });
  }

  HiveUI.panels = {
    renderHive, renderMarkdown, clearDraft, pruneDrafts, handleClick, markOpsReviewed,
    activityOpen: () => isOpen('activity', false),
  };
})();
