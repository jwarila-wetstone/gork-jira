(function () {
  const HiveUI = (window.HiveUI = window.HiveUI || {});

  // ---- State that must survive the 5-second refresh (the DOM is rebuilt each time)
  const decDrafts = {};   // decision id -> textarea text the Overmind is typing
  const decView = {};     // decision id -> {height, scrollTop} of its textarea
  const toggles = {};     // collapsible key -> explicit open (true) / closed (false) choice
  let lastEl = null;
  let lastHtml = '';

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
    const plain = line.replace(/^(?:#{1,6}\s+|[-*+]\s+|\d{1,9}[.)]\s+|>\s?)/, '').replace(/[*`~]/g, '').trim();
    return plain.length > max ? plain.slice(0, max - 1) + '…' : plain;
  }

  // ---- Shared bits
  // Older icon bundles only expose SVGs. Keep the same art when the URL helpers are absent.
  const CASTE_URLS = {
    __proto__: null,
    claude: '/static/hive/sc2_drone.png',
    codex: '/static/hive/sc2_hydralisk.png',
    gemini: '/static/hive/sc2_zergling.png',
    unknown: '/static/hive/sc2_cocoon.gif',
    crest: '/static/hive/sc2_zerg_crest.png',
    pool: '/static/hive/sc2_pool.png',
    creep: '/static/hive/sc2_creep.gif',
    evo: '/static/hive/sc2_evo.png',
    overseer: '/static/hive/sc2_overseer.png',
    overlord: '/static/hive/sc2_overlord.png',
    queen: '/static/hive/sc2_queen.png',
    defiler: '/static/hive/sc2_viper.png',
  };

  function image(src, size = 14) {
    return `<img class="z-ico z-sc2-ico" src="${escHtml(src)}" width="${size}" height="${size}" alt="" aria-hidden="true" decoding="async">`;
  }

  function iconKit() {
    const ic = HiveUI.icons || {};
    function get(method, ...args) {
      try { return ic[method]?.(...args) || ''; } catch { return ''; }
    }
    return {
      caste(kind, size) {
        const key = CASTE_URLS[kind] ? kind : 'unknown';
        return image(get('casteUrl', key) || CASTE_URLS[key], size);
      },
      overlord(state) {
        const cls = `sm ${state}`;
        let reduced = false;
        try { reduced = Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches); } catch { reduced = false; }
        if (reduced) {
          const src = get('casteUrl', 'overlord') || CASTE_URLS.overlord;
          return `<span class="z-portrait-box ${cls}"><img class="z-portrait-img" src="${escHtml(src)}" width="54" height="54" alt=""></span>`;
        }
        const portrait = get('portrait', 'overlord', {size: 54, class: cls, title: ''});
        if (portrait) return portrait;
        const src = get('portraitUrl', 'overlord') || '/static/hive/sc2_portrait_overlord.gif';
        return `<span class="z-portrait-box ${cls}"><img class="z-portrait-img" src="${escHtml(src)}" width="54" height="54" alt="">
          <span class="z-portrait-scanline" aria-hidden="true"></span></span>`;
      },
      glyph(name) {
        return get('glyph', name, {size: 14, title: ''});
      },
      label(kind) {
        return get('label', kind) || kind || 'Larva';
      },
    };
  }

  function safeRender(fn, s) {
    if (typeof fn !== 'function') return '';
    try { return fn(s) || ''; } catch (e) { console.error('Hive topology render failed', e); return ''; }
  }

  function isOpen(key, def) {
    return Object.prototype.hasOwnProperty.call(toggles, key) ? toggles[key] : def;
  }

  function toggleHead(key, open, inner, cls) {
    return `<div class="${cls}" data-hive-toggle="${escHtml(key)}" role="button" tabindex="0" aria-expanded="${open ? 'true' : 'false'}">`
      + `<span class="z-caret" aria-hidden="true">${open ? '▾' : '▸'}</span>${inner}</div>`;
  }

  const has = (fields, q) => fields.map(v => (v === null || v === undefined ? '' : String(v))).join(' ').toLowerCase().includes(q);

  // ---- Spawning Pool
  const GROUPS = [
    {key: 'active', label: 'Active Brood', open: true, always: true, empty: 'No live Drones'},
    {key: 'blocked', label: 'Blocked · Needs Overlord', open: true},
    {key: 'pr', label: 'Merge Gate · PRs Open', open: true},
    {key: 'larvae', label: 'Larvae · Queued & Proposed', open: true},
    {key: 'archive', label: 'Completed & Dropped Archive', open: false},
  ];

  function bucketOf(t) {
    const lv = t.live || {};
    if (t.status === 'blocked') return 'blocked';
    if (t.status === 'claimed' || t.status === 'in_progress' || lv.pid_alive) return 'active';
    if (t.status === 'pr_open') return 'pr';
    if (t.status === 'done' || t.status === 'dropped') return 'archive';
    return 'larvae';
  }

  const STATUS_CHIP = {claimed: 'ok', in_progress: 'ok', blocked: 'bad', done: 'ok', pr_open: 'merged', proposed: 'warn'};

  function droneCard(t, host, icons) {
    const {esc, ago, prChip} = host;
    const id = esc(t.id);
    const inspect = `data-hive-act="inspect" data-id="${id}" role="button" tabindex="0" title="Inspect Drone #${id}"`;
    const lv = t.live || {};
    const working = lv.state === 'working';
    const stalled = lv.state === 'stalled';
    const state = t.status === 'blocked' ? 'blocked' : stalled ? 'stalled' : working ? 'working' : t.status;
    const casteKey = CASTE_URLS[t.harness] ? t.harness : 'unknown';
    const cls = ['drone', t.status, working ? 'working' : '', stalled ? 'stalled' : '', lv.pid_alive ? 'live' : '']
      .filter(Boolean).map(esc).join(' ');
    const doing = state === 'working' ? (lv.doing || 'Working…') : (t.blocker || t.result_summary || ((working || lv.pid_alive) ? lv.doing : '') || '');
    const pulse = !stalled && (working || lv.pid_alive)
      ? `<i class="pulse z-live-pulse" style="margin-top:0" title="${working ? 'Working' : 'Process alive'}"></i>` : '';
    return `<div class="${cls}" data-task-id="${id}">
      <div class="z-drone-layout">
        <span class="z-unit-tile ${esc(state)}" ${inspect} aria-label="Inspect Drone #${id}">
          ${icons.caste(t.harness, 34)}
          <span class="z-hp-bar"><span class="z-hp-fill"></span></span>
        </span>
        <div class="z-drone-main">
          <div class="drow">
            <span class="dtitle" ${inspect}>#${id} ${esc(t.title)}</span>
            <span class="chip z-caste-label z-caste-${esc(casteKey)}">${esc(icons.label(t.harness))}</span>
            ${t.model ? `<span class="chip z-model">${esc(t.model)}</span>` : ''}
            ${t.assignee ? `<span class="chip">${esc(t.assignee)}</span>` : ''}
            <span class="chip ${STATUS_CHIP[t.status] || ''}">${esc(t.status)}</span>
            ${pulse}${stalled ? '<span class="chip warn">stalled</span>' : ''}
            <span class="age">${ago(t.updated_at)}</span>
          </div>
          ${doing ? `<div class="dsub"><span>${esc(doing)}</span></div>` : ''}
          <div class="dacts">
            ${t.branch ? `<span class="chip where" title="${esc(t.branch)}">${esc(t.branch)}</span>` : ''}
            ${(t.prs || []).map(prChip).join('')}
            <button class="btn sm z-cmd-btn" data-hive-act="inspect" data-id="${id}">${icons.caste('overseer')} Inspect</button>
            ${t.resume ? `<button class="btn sm z-cmd-btn" data-hive-act="copy" data-v="${esc(t.resume)}">${icons.glyph('copy')} Copy resume</button>` : ''}
            ${t.status === 'proposed' ? `<button class="btn sm z-cmd-btn ok" data-hive-act="promote" data-id="${id}">${image('/static/hive/sc2_boost.png')} Queue</button>` : ''}
            ${lv.pid_alive ? `<button class="btn sm z-cmd-btn bad" data-hive-act="kill" data-id="${id}">${image('/static/hive/sc2_explode.png')} Kill</button>` : ''}
          </div>
        </div>
      </div>
    </div>`;
  }

  const SIG_SEVERITY = {BLOCKED: 'high', ESCALATE: 'high', DESIGN: 'med', QUEEN_FIX: 'med', META_REDIRECT: 'low'};

  function signalHtml(sig, host, icons) {
    const {esc, ago} = host;
    const sev = SIG_SEVERITY[sig.kind] || 'low';
    const icon = sev === 'high' ? image('/static/hive/sc2_neural.png') : icons.caste('creep');
    return `<div class="sig ${esc(sig.kind)} z-sev-${sev}">
      <div class="drow">${icon}<b>[${esc(sig.kind)}]</b><span>${esc(sig.from_agent)} → ${esc(sig.to_agent)}</span>
        ${sig.task_id ? `<span class="chip" data-hive-act="inspect" data-id="${esc(sig.task_id)}" role="button" tabindex="0" title="Inspect Drone #${esc(sig.task_id)}">#${esc(sig.task_id)}</span>` : ''}
        <span class="age">${ago(sig.created_at)}</span>
        <button class="btn sm z-cmd-btn" style="margin-left:auto" data-hive-act="resolve" data-id="${esc(sig.id)}">${icons.glyph('check')} Resolve</button></div>
      <div class="md z-sig-body" style="margin-top:3px">${renderMarkdown(sig.body)}</div>
    </div>`;
  }

  function swarmHtml(s, q, host, icons, topo) {
    const {esc} = host;
    const ol = s.overlord_live || {};
    const olState = ['working', 'stalled'].includes(ol.state) ? ol.state : ol.seen ? 'idle' : 'offline';
    const allTasks = s.tasks || [];
    const allSigs = s.open_signals || [];
    const swarmHit = !q || has([s.name, s.goal, s.status, s.repo_root, ol.doing], q);
    const tasks = swarmHit ? allTasks : allTasks.filter(t => has(
      ['#' + t.id, t.title, t.assignee, t.harness, t.model, t.branch, t.worktree, t.status, t.blocker, t.result_summary,
        t.live && t.live.doing, t.live && t.live.state,
        ...(t.prs || []).map(p => '#' + p.number + ' ' + (p.title || ''))], q));
    const sigs = swarmHit ? allSigs : allSigs.filter(sig => has([sig.kind, sig.body, sig.from_agent, sig.to_agent], q));
    if (!swarmHit && !tasks.length && !sigs.length) return '';

    const buckets = {active: [], blocked: [], pr: [], larvae: [], archive: []};
    tasks.forEach(t => buckets[bucketOf(t)].push(t));
    buckets.archive.sort((a, b) => (b.finished_at || b.updated_at || 0) - (a.finished_at || a.updated_at || 0));
    const sid = s.id ?? s.name;

    const pool = !tasks.length ? `<div class="hint">${allTasks.length ? 'No matching tasks' : 'Spawning Pool empty'}</div>` : GROUPS
      .filter(g => g.always || buckets[g.key].length)
      .map(g => {
        const key = `swarm:${sid}:${g.key}`;
        const open = isOpen(key, q ? true : g.open);
        const items = buckets[g.key];
        const body = !open ? '' : items.length ? items.map(t => droneCard(t, host, icons)).join('')
          : `<div class="hint">${q ? 'No matches' : esc(g.empty || 'None')}</div>`;
        return `<div class="z-group z-group-${g.key}${open ? '' : ' collapsed'}">
          ${toggleHead(key, open, `<span class="z-group-label">${esc(g.label)}</span><span class="z-group-count">${items.length}</span>`, 'z-group-head')}
          ${open ? `<div class="z-group-body dgrid" data-hive-scroll="${esc(key)}">${body}</div>` : ''}
        </div>`;
      }).join('');

    const blockers = Array.isArray(s.blocked_by_ops_gates) ? s.blocked_by_ops_gates : [];
    const opsBanner = blockers.length
      ? `<div class="z-swarm-ops-banner" role="alert">
          ${image('/static/hive/sc2_neural.png', 16)}
          <div class="z-swarm-ops-banner-txt">
            <b>Swarm paused by Manual Ops Gate${blockers.length > 1 ? 's' : ''}</b>
            <span>${blockers.map(b => `#${esc(b.id)} ${esc(b.title)} (${esc(b.ops_state === 'authorized' ? 'Overlord executing' : 'needs Overmind')})`).join(' · ')}</span>
          </div>
          <button class="btn sm z-cmd-btn z-ops-open-btn" data-evo-open="${esc(blockers[0].id)}">Open Gate #${esc(blockers[0].id)}</button>
        </div>` : '';

    return `<section class="panel z-swarm${blockers.length ? ' z-swarm-ops-blocked' : ''}" data-swarm-id="${esc(sid)}">
      <div class="z-swarm-console">
        <div class="z-swarm-top">
          ${icons.overlord(olState)}
          <div class="z-swarm-console-body">
            <div class="swarm-head">
              ${icons.caste('crest', 20)}
              <span class="swarm-name">${esc(s.name)}</span>
              ${blockers.length ? `<span class="chip bad">OPS PAUSED</span>` : ''}
              ${s.overlord_resume ? `<button class="btn sm z-cmd-btn z-ol-link" data-hive-act="copy" data-v="${esc(s.overlord_resume)}">${icons.glyph('copy')} Overlord link</button>` : ''}
            </div>
            ${safeRender(topo.renderSupplyStrip, s)}
          </div>
        </div>
        ${s.goal ? `<div class="goal">${esc(s.goal)}</div>` : ''}
        ${ol.doing ? `<div class="dsub">${olState === 'working' ? '<i class="pulse" style="margin-top:0"></i>' : ''}<span>Overlord: ${esc(ol.doing)}</span></div>` : ''}
      </div>
      ${opsBanner}
      ${safeRender(topo.renderSwarmMap, s)}
      ${sigs.length ? `<div class="z-signals">
        <div class="phead">${image('/static/hive/sc2_neural.png', 18)}<h3>Creep Signals</h3><span class="z-group-count">${sigs.length}</span></div>
        ${sigs.map(sig => signalHtml(sig, host, icons)).join('')}
      </div>` : ''}
      <div class="z-pool">
        <div class="phead" style="margin:10px 0 4px">${icons.caste('pool', 20)}<h3>Spawning Pool</h3><span class="chip">${tasks.length}${tasks.length !== allTasks.length ? ' of ' + allTasks.length : ''} tasks</span></div>
        ${pool}
      </div>
    </section>`;
  }

  // ---- Manual Ops Gates (pinned above Evolution Chamber)
  const OPS_TIMING_LABEL = {
    now: 'NOW',
    pre_merge: 'PRE-MERGE',
    before_next_wave: 'BEFORE NEXT WAVE',
    post_merge: 'POST-MERGE',
    cleanup: 'CLEANUP',
  };
  const OPS_STATE_CHIP = {pending: 'bad', authorized: 'ok', completed: 'ok', skipped: 'merged'};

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

  function opsScopeBadge(g, esc) {
    if (g.gate_scope === 'swarm') return '<span class="chip bad">BLOCKS SWARM</span>';
    if (g.gate_scope === 'task') {
      return `<span class="chip warn">BLOCKS TASK${g.task_id ? ' #' + esc(g.task_id) : ''}</span>`;
    }
    return '<span class="chip">ADVISORY</span>';
  }

  function isOpsExecuting(g) {
    return g && g.ops_state === 'authorized' && Number(g.authorized_seq || 0) > 0
      && Number(g.verified_auth_seq || 0) === Number(g.authorized_seq || 0);
  }

  function opsStateBadge(g, esc) {
    const st = g.ops_state || 'pending';
    if (isOpsExecuting(g)) {
      return g.status === 'discussing'
        ? '<span class="chip warn">RECONCILE NEEDED · CLAIM LOCKED</span>'
        : '<span class="chip ok"><i class="pulse z-live-pulse" style="margin-top:0"></i> EXECUTING · CLAIMED</span>';
    }
    if (st === 'authorized') return '<span class="chip ok"><i class="pulse z-live-pulse" style="margin-top:0"></i> AUTHORIZED · OVERLORD RUNNING</span>';
    if (g.status === 'discussing') return '<span class="chip warn">DISCUSSING</span>';
    if (st === 'pending') return '<span class="chip bad">NEEDS OVERMIND</span>';
    return `<span class="chip ${OPS_STATE_CHIP[st] || ''}">${esc(st.toUpperCase())}</span>`;
  }

  function opsCardHtml(g, host, icons) {
    const {esc, ago} = host;
    const busy = typeof host.isDecisionPending === 'function' && host.isDecisionPending(g.id) ? ' disabled' : '';
    const st = g.ops_state || 'pending';
    const isAuth = st === 'authorized';
    const isExec = isOpsExecuting(g);
    const timingLbl = OPS_TIMING_LABEL[g.ops_timing] || 'MANUAL OPS';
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
    const revLockTip = docDrifted && !revChanged
      ? 'Linked runbook document changed on disk — click Inspect Updated Runbook to review before acting'
      : `Runbook revised (rev ${propRev}) — click Inspect Updated Runbook to review before acting`;
    const acts = isExec
      ? `<button class="btn sm z-cmd-btn z-evo-review-btn" data-evo-open="${esc(g.id)}">${icons.caste('overseer')} ${g.status === 'discussing' ? 'Inspect &amp; Reconcile' : 'Inspect Execution'}</button>`
      : isAuth
      ? `<button class="btn sm z-cmd-btn z-evo-review-btn" data-evo-open="${esc(g.id)}">${icons.caste('overseer')} ${authDocLocked ? 'Inspect Updated Runbook' : 'Inspect Runbook'}</button>
         ${authDocLocked
           ? `<button class="btn sm z-cmd-btn ok" data-ops-rev-locked="1" data-ops-action="complete" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" disabled title="${esc(revLockTip)}">${image('/static/hive/sc2_transfusion.png')} I ran it (Done)</button>`
           : `<button class="btn sm z-cmd-btn ok" data-dec-act="approved" data-ops-action="complete" data-dec-quick="1" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>${image('/static/hive/sc2_transfusion.png')} I ran it (Done)</button>`}
         <button class="btn sm z-cmd-btn" data-evo-open="${esc(g.id)}" data-focus-reply="1">${image('/static/hive/sc2_neural.png')} Revoke &amp; Discuss</button>
         <button class="btn sm z-cmd-btn bad" data-dec-act="rejected" data-ops-action="skip" data-dec-quick="1" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>${image('/static/hive/sc2_explode.png')} Skip</button>`
      : `<button class="btn sm z-cmd-btn z-evo-review-btn" data-evo-open="${esc(g.id)}">${icons.caste('overseer')} ${needsReview ? 'Inspect Updated Runbook' : 'Inspect Runbook'}</button>
         ${needsReview
           ? `<button class="btn sm z-cmd-btn ok" data-ops-rev-locked="1" data-ops-action="authorize" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" disabled title="${esc(revLockTip)}">${image('/static/hive/sc2_boost.png')} Authorize Overlord</button>
              <button class="btn sm z-cmd-btn ok" data-ops-rev-locked="1" data-ops-action="complete" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" disabled title="${esc(revLockTip)}">${image('/static/hive/sc2_transfusion.png')} I ran it (Done)</button>`
           : `<button class="btn sm z-cmd-btn ok" data-dec-act="approved" data-ops-action="authorize" data-dec-quick="1" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>${image('/static/hive/sc2_boost.png')} Authorize Overlord</button>
              <button class="btn sm z-cmd-btn ok" data-dec-act="approved" data-ops-action="complete" data-dec-quick="1" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>${image('/static/hive/sc2_transfusion.png')} I ran it (Done)</button>`}
         <button class="btn sm z-cmd-btn" data-evo-open="${esc(g.id)}" data-focus-reply="1">${image('/static/hive/sc2_neural.png')} Discuss</button>
         <button class="btn sm z-cmd-btn bad" data-dec-act="rejected" data-ops-action="skip" data-dec-quick="1" data-id="${esc(g.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>${image('/static/hive/sc2_explode.png')} Skip</button>`;
    const changeChip = (needsReview || authDocLocked)
      ? `<span class="chip warn">${docDrifted && !revChanged ? 'DOC CHANGED' : `REVISED · REV ${esc(propRev)}`}</span>`
      : '';
    const changeNote = (needsReview || authDocLocked)
      ? `<div class="z-ops-rev-note">${docDrifted && !revChanged
        ? 'Linked runbook document changed on disk. Click <b>Inspect Updated Runbook</b> to review before authorizing or marking Done.'
        : `Runbook revised (rev ${esc(propRev)}). Click <b>Inspect Updated Runbook</b> to review the full commands before authorizing or marking Done.`}</div>`
      : '';
    return `<div class="dec z-dec-triage z-ops-card${isAuth ? ' authorized' : ' pending'}" data-dec-id="${esc(g.id)}">
      <div class="drow">${image('/static/hive/sc2_neural.png', 16)}
        <span class="dtitle z-evo-open-link" data-evo-open="${esc(g.id)}" role="button" tabindex="0">#${esc(g.id)} ${esc(g.title)}</span>
        <span class="chip ${g.ops_timing === 'cleanup' ? 'warn' : 'bad'}">${esc(timingLbl)}</span>
        ${opsScopeBadge(g, esc)}
        ${opsStateBadge(g, esc)}
        ${changeChip}
        <span class="age">${ago(g.created_at)}</span>
      </div>
      ${decisionProvenanceHtml(g, host)}
      ${summary ? `<div class="z-evo-triage-sum md">${renderMarkdown(summary)}</div>` : ''}
      ${isExec
        ? (g.status === 'discussing'
          ? '<div class="z-ops-auth-note">Post-execution doc drift detected after verified execution. Click <b>Inspect &amp; Reconcile</b> to review preserved evidence and reconcile.</div>'
          : '<div class="z-ops-auth-note">Overlord verified the runbook and claimed execution. Quick actions are locked while running — click <b>Inspect Execution</b> for details or recovery.</div>')
        : isAuth
          ? '<div class="z-ops-auth-note">Authorized for Overlord execution. Gate remains blocking until Overlord runs verification and calls <code>ops_gate_complete</code> (or you mark it Done).</div>'
          : ''}
      ${changeNote}
      ${leadingProse ? `<div class="z-ops-cmd-lead md">${renderMarkdown(leadingProse)}</div>` : ''}
      ${cmdPreview ? `<div class="z-ops-cmd-box">
        <pre><code>${esc(cmdPreview)}</code></pre>
        <button class="btn sm z-cmd-btn z-ops-copy-btn" data-hive-act="copy" data-v="${esc(cmdRaw)}" title="Copy ${extraBlocks ? 'first command block' : 'commands'}">${icons.glyph('copy')} Copy${extraBlocks ? ' #1' : ''}</button>
      </div>` : ''}
      ${!allowCardCopy && blocks.length ? `<div class="z-ops-more-blocks">Runbook combines instructions with ${blocks.length} command block${blocks.length > 1 ? 's' : ''} — click <b>Inspect Runbook</b> to review steps and copy in order</div>` : ''}
      ${allowCardCopy && extraBlocks ? `<div class="z-ops-more-blocks">+${extraBlocks} more command block${extraBlocks > 1 ? 's' : ''} — click <b>Inspect Runbook</b> to copy individually</div>` : ''}
      <div class="dacts">${acts}</div>
    </div>`;
  }

  function resolvedOpsHtml(g, host) {
    const {esc, ago} = host;
    const st = g.ops_state || (g.status === 'rejected' ? 'skipped' : 'completed');
    const note = g.ops_evidence || g.overmind_reply || '';
    return `<div class="dec z-dec-resolved ${esc(st === 'completed' ? 'approved' : 'rejected')}" data-evo-open="${esc(g.id)}" role="button" tabindex="0" title="Open ops gate #${esc(g.id)}">
      <div class="drow"><span class="dtitle">#${esc(g.id)} ${esc(g.title)}</span>
        ${g.swarm_name ? `<span class="chip">${esc(g.swarm_name)}</span>` : ''}
        <span class="chip ${OPS_STATE_CHIP[st] || ''}">${esc(st)}</span>
        <span class="age">${ago(g.updated_at || g.decided_at || g.created_at)}</span></div>
      ${note ? `<div class="md" style="margin-top:4px"><b>${st === 'completed' ? 'Verified' : 'Note'}</b>: ${esc(mdPreview(note, 160))}</div>` : ''}
    </div>`;
  }

  function opsPanel(hiveData, host, icons) {
    const open = Array.isArray(hiveData.open_ops_gates) ? hiveData.open_ops_gates : [];
    const recent = Array.isArray(hiveData.recent_ops_gates) ? hiveData.recent_ops_gates : [];
    if (!open.length && !recent.length) return '';
    const pendingCount = open.filter(g => (g.ops_state || 'pending') === 'pending').length;
    const authCount = open.filter(g => g.ops_state === 'authorized').length;
    const histOpen = isOpen('ops-history', false);
    const history = recent.length ? `<div class="z-evo-history${histOpen ? '' : ' collapsed'}">
        ${toggleHead('ops-history', histOpen, `<span class="z-group-label">Recent Ops Gates</span><span class="z-group-count">${recent.length}</span>`, 'z-group-head')}
        ${histOpen ? `<div class="z-group-body" data-hive-scroll="ops-history">${recent.map(g => resolvedOpsHtml(g, host)).join('')}</div>` : ''}
      </div>` : '';
    return `<section class="panel z-ops${open.length ? ' active' : ''}" aria-label="Manual Ops Gates">
      <div class="phead">${image('/static/hive/sc2_neural.png', 20)}<h3>Manual Ops Gates · Human / Cluster Intervention</h3>
        ${pendingCount ? `<span class="chip bad">${pendingCount} needs Overmind</span>` : ''}
        ${authCount ? `<span class="chip ok">${authCount} running</span>` : ''}
        ${!open.length ? '<span class="chip">0 open</span>' : ''}
      </div>
      ${open.length ? open.map(g => opsCardHtml(g, host, icons)).join('') : '<div class="hint">No manual cluster/DB operations awaiting action</div>'}
      ${history}
    </section>`;
  }

  // ---- Evolution Chamber (compact triage card on #hive; full review opens in HiveUI.evolution drawer)
  const DEC_CHIP = {open: 'warn', discussing: 'warn', approved: 'ok', rejected: 'bad', revised: 'merged'};
  const okHeight = h => (/^\d+(?:\.\d+)?px$/.test(h || '') ? h : '');

  function decisionSummary(d) {
    if (d.summary && String(d.summary).trim()) return String(d.summary).trim();
    const raw = String(d.context_md || '').replace(/\r\n?/g, '\n').trim();
    if (!raw) return '';
    const firstPara = raw.split(/\n\s*\n/)[0] || raw;
    return firstPara.length > 220 ? firstPara.slice(0, 219).trimEnd() + '…' : firstPara;
  }

  function decisionProvenanceHtml(d, host) {
    const {esc} = host;
    const lin = d.lineage || {};
    const chips = [];
    if (d.swarm_name) {
      const origin = d.swarm_repo_name ? `${d.swarm_name} · ${d.swarm_repo_name}` : d.swarm_name;
      chips.push(`<span class="chip z-evo-chip-origin" title="${esc(d.swarm_goal || origin)}">${esc(origin)}</span>`);
    }
    const tasks = Array.isArray(lin.tasks) ? lin.tasks : [];
    if (tasks.length) {
      tasks.slice(0, 2).forEach(t => {
        const lbl = t.assignee ? `#${t.id} ${t.assignee}` : `#${t.id}`;
        chips.push(`<span class="chip z-evo-chip-task" data-hive-act="inspect" data-id="${esc(t.id)}" role="button" tabindex="0" title="Inspect Drone #${esc(t.id)}: ${esc(t.title)}">${esc(lbl)}</span>`);
      });
    } else if (d.task_id) {
      chips.push(`<span class="chip z-evo-chip-task" data-hive-act="inspect" data-id="${esc(d.task_id)}" role="button" tabindex="0" title="Inspect Drone #${esc(d.task_id)}">#${esc(d.task_id)}</span>`);
    }
    const prs = Array.isArray(lin.prs) ? lin.prs : [];
    prs.slice(0, 2).forEach(p => {
      const lbl = p.label || (p.number ? `PR #${p.number}` : 'PR');
      if (p.url) chips.push(`<a class="chip z-evo-chip-pr" href="${esc(p.url)}" target="_blank" rel="noopener noreferrer" title="${esc(p.title || lbl)}">${esc(lbl)}</a>`);
    });
    const docs = (Array.isArray(lin.docs) ? lin.docs : []).filter(x => x.readable);
    docs.slice(0, 2).forEach(doc => {
      chips.push(`<button class="chip z-evo-chip-doc" data-evo-open="${esc(d.id)}" data-doc-idx="${esc(doc.idx)}" title="Open ${esc(doc.display_path)}">${esc(doc.label)}</button>`);
    });
    return chips.length ? `<div class="z-evo-prov">${chips.join('')}</div>` : '';
  }

  function decisionHtml(d, host, icons) {
    const {esc, ago} = host;
    const busy = typeof host.isDecisionPending === 'function' && host.isDecisionPending(d.id) ? ' disabled' : '';
    const summary = decisionSummary(d);
    const rec = d.recommendation ? mdPreview(d.recommendation, 130) : '';
    const comments = Array.isArray(d.comments) ? d.comments : [];
    const lastComment = comments.length ? comments[comments.length - 1] : null;
    const lastAuthor = lastComment
      ? ((lastComment.role === 'human' || (!lastComment.role && String(lastComment.author || '').toLowerCase() === 'overmind'))
        ? 'Overmind' : String(lastComment.author || 'agent'))
      : '';
    const replyPreview = lastComment
      ? (lastComment.body ? `${lastAuthor}: ${mdPreview(lastComment.body, 110)}` : '')
      : (d.overmind_reply ? `Overmind: ${mdPreview(d.overmind_reply, 110)}` : '');
    const optsCount = (HiveUI.evolution && typeof HiveUI.evolution.parseOptions === 'function')
      ? HiveUI.evolution.parseOptions(d).length
      : (Array.isArray(d.options) ? d.options.length : 0);
    return `<div class="dec z-dec-triage" data-dec-id="${esc(d.id)}">
      <div class="drow">${icons.caste('evo', 16)}
        <span class="dtitle z-evo-open-link" data-evo-open="${esc(d.id)}" role="button" tabindex="0">#${esc(d.id)} ${esc(d.title)}</span>
        ${optsCount ? `<span class="chip">${optsCount} options</span>` : ''}
        <span class="chip ${DEC_CHIP[d.status] || 'warn'}">${esc(d.status)}</span>
        <span class="age">${ago(d.created_at)}</span>
      </div>
      ${decisionProvenanceHtml(d, host)}
      ${summary ? `<div class="z-evo-triage-sum md">${renderMarkdown(summary)}</div>` : ''}
      ${rec ? `<div class="z-evo-triage-rec"><b>Recommended:</b> ${esc(rec)}</div>` : ''}
      ${replyPreview ? `<div class="z-evo-triage-reply">${esc(replyPreview)}</div>` : ''}
      <div class="dacts">
        <button class="btn sm z-cmd-btn z-evo-review-btn" data-evo-open="${esc(d.id)}">${icons.caste('evo')} Review &amp; Decide</button>
        <button class="btn sm z-cmd-btn ok" data-dec-act="approved" data-dec-quick="1" data-id="${esc(d.id)}" data-prop-rev="${esc(Number(d.proposal_rev || 1))}"${busy}>${image('/static/hive/sc2_transfusion.png')} Quick Approve</button>
        <button class="btn sm z-cmd-btn" data-evo-open="${esc(d.id)}" data-focus-reply="1">${image('/static/hive/sc2_neural.png')} Discuss</button>
      </div>
    </div>`;
  }

  function resolvedDecisionHtml(d, host) {
    const {esc, ago} = host;
    return `<div class="dec z-dec-resolved ${esc(d.status)}" data-evo-open="${esc(d.id)}" role="button" tabindex="0" title="Open decision #${esc(d.id)}">
      <div class="drow"><span class="dtitle">#${esc(d.id)} ${esc(d.title)}</span>
        ${d.swarm_name ? `<span class="chip">${esc(d.swarm_name)}</span>` : ''}
        <span class="chip ${DEC_CHIP[d.status] || ''}">${esc(d.status)}</span><span class="age">${ago(d.decided_at || d.created_at)}</span></div>
      ${d.overmind_reply ? `<div class="md" style="margin-top:4px"><b>Overmind</b>${renderMarkdown(d.overmind_reply)}</div>` : ''}
    </div>`;
  }

  function evoPanel(hiveData, host, icons) {
    const open = hiveData.open_decisions || [];
    const recent = Array.isArray(hiveData.recent_decisions) ? hiveData.recent_decisions : [];
    if (!open.length && !recent.length) return '';
    const histOpen = isOpen('evo-history', false);
    const history = recent.length ? `<div class="z-evo-history${histOpen ? '' : ' collapsed'}">
        ${toggleHead('evo-history', histOpen, `<span class="z-group-label">Recent Decisions</span><span class="z-group-count">${recent.length}</span>`, 'z-group-head')}
        ${histOpen ? `<div class="z-group-body" data-hive-scroll="evo-history">${recent.map(d => resolvedDecisionHtml(d, host)).join('')}</div>` : ''}
      </div>` : '';
    return `<section class="panel evo">
      <div class="phead">${icons.caste('evo', 22)}<h3>Evolution Chamber · Design Discourse</h3>
        <span class="chip ${open.length ? 'warn' : ''}">${open.length} open</span></div>
      ${open.length ? open.map(d => decisionHtml(d, host, icons)).join('') : '<div class="hint">No decisions awaiting the Overmind</div>'}
      ${history}
    </section>`;
  }

  // ---- Reports
  const REP_FILTERS = [['all', 'All'], ['hourly', '1h'], ['meta_2h', '2h Meta'], ['queen_patrol', 'Queen'], ['daily_sweep', 'Defiler']];
  const REP_CASTE = {hourly: ['overlord', 'Overlord'], meta_2h: ['overlord', 'Overlord'], queen_patrol: ['queen', 'Queen'], daily_sweep: ['defiler', 'Defiler']};
  const REP_KIND = {hourly: '1h', meta_2h: '2h meta', queen_patrol: 'patrol', daily_sweep: 'sweep'};
  const REP_EXPANDED_READ = 3;

  function reportHtml(r, host, icons, archived) {
    const {esc, ago} = host;
    const [ck, cl] = REP_CASTE[r.kind] || ['unknown', 'Hive'];
    const meta = `<span class="z-caste-badge ${esc(r.kind)}" title="${esc(r.kind)}">${icons.caste(ck, 14)}<span>${esc(cl)} · ${esc(REP_KIND[r.kind] || r.kind)}</span></span>`
      + `<b>${esc(r.author)}</b>${r.swarm_name ? `<span class="chip">${esc(r.swarm_name)}</span>` : ''}<span class="age">${ago(r.created_at)}</span>`;
    if (archived) {
      const key = `rep:${r.id}`;
      const open = isOpen(key, false);
      return `<div class="rep${open ? '' : ' collapsed'}" data-rep-id="${esc(r.id)}">
        ${toggleHead(key, open, meta, 'rephead')}
        ${open ? `<div class="md">${renderMarkdown(r.summary_md)}</div>` : `<div class="dsub z-rep-preview">${esc(mdPreview(r.summary_md, 140))}</div>`}
      </div>`;
    }
    return `<div class="rep${r.acknowledged_at ? '' : ' unread'}" data-rep-id="${esc(r.id)}">
      <div class="rephead">${meta}${r.acknowledged_at ? '' : `<button class="btn sm z-cmd-btn" style="margin-left:auto" data-hive-act="ack" data-id="${esc(r.id)}">${icons.glyph('check')} Ack</button>`}</div>
      <div class="md">${renderMarkdown(r.summary_md)}</div>
    </div>`;
  }

  function reportsPanel(hiveData, q, host, icons) {
    const {esc} = host;
    const repFilter = typeof host.getRepFilter === 'function' ? host.getRepFilter() : 'all';
    const all = hiveData.reports || [];
    const unreadBy = {};
    all.forEach(r => { if (!r.acknowledged_at) unreadBy[r.kind] = (unreadBy[r.kind] || 0) + 1; });
    const loadedUnread = Object.values(unreadBy).reduce((a, b) => a + b, 0);
    const summaryUnread = hiveData.summary ? Number(hiveData.summary.unread_reports) : NaN;
    const unreadTotal = Number.isFinite(summaryUnread) ? Math.max(summaryUnread, loadedUnread) : loadedUnread;
    const byNewest = (a, b) => (b.created_at || 0) - (a.created_at || 0) || (b.id || 0) - (a.id || 0);
    const shown = all
      .filter(r => repFilter === 'all' || r.kind === repFilter)
      .filter(r => !q || has([r.summary_md, r.author, r.swarm_name, r.kind], q));
    const unread = shown.filter(r => !r.acknowledged_at).sort(byNewest);
    const read = shown.filter(r => r.acknowledged_at).sort(byNewest);
    const fresh = read.slice(0, REP_EXPANDED_READ);
    const older = read.slice(REP_EXPANDED_READ);
    const archOpen = isOpen('rep-archive', !!q);

    const countsComplete = !(Number.isFinite(summaryUnread) && summaryUnread > loadedUnread);
    const pills = REP_FILTERS.map(([k, l]) => {
      const n = k === 'all' ? unreadTotal : (countsComplete ? (unreadBy[k] || 0) : 0);
      return `<button class="btn sm ${repFilter === k ? 'ok' : ''}" data-rep-filter="${k}" aria-pressed="${repFilter === k}"${n ? ` title="${n} unread"` : ''}>${l}${n ? ` · ${n}` : ''}</button>`;
    }).join('');

    const body = shown.length ? [
      ...unread.map(r => reportHtml(r, host, icons, false)),
      ...fresh.map(r => reportHtml(r, host, icons, false)),
      older.length ? `<div class="z-group z-rep-archive${archOpen ? '' : ' collapsed'}" style="margin-top:8px">
          ${toggleHead('rep-archive', archOpen, `<span class="z-group-label">Older acknowledged reports</span><span class="z-group-count">${older.length}</span>`, 'z-group-head')}
          ${archOpen ? `<div class="z-group-body" data-hive-scroll="rep-archive">${older.map(r => reportHtml(r, host, icons, true)).join('')}</div>` : ''}
        </div>` : '',
    ].join('') : `<div class="hint">${q || repFilter !== 'all' ? 'No matching reports' : 'No reports yet'}</div>`;

    return `<section class="panel z-reports">
      <div class="phead">${icons.caste('overlord', 18)}<h3>Reports</h3>${unreadTotal ? `<span class="chip warn">${esc(unreadTotal)} unread</span>` : ''}
        <span class="z-rep-filters">${pills}</span>
      </div>
      <div class="z-rep-list" data-hive-scroll="reports">${body}</div>
    </section>`;
  }

  // ---- Queen Telemetry
  const STATUS_ORDER = ['in_progress', 'claimed', 'pr_open', 'blocked', 'queued', 'proposed', 'done', 'dropped'];

  function telemetryPanel(hiveData, host, icons) {
    const {esc, ago} = host;
    const ci = hiveData.ci_failures || [];
    const statSwarms = (hiveData.swarms || []).filter(s => s && s.stats && typeof s.stats === 'object');
    if (!ci.length && !statSwarms.length) return '';

    const max = Math.max(1, ...ci.map(c => Number(c.failures) || 0));
    const bars = ci.length ? ci.map(c => {
      const n = Number(c.failures) || 0;
      const efforts = Number(c.efforts) || 0;
      const pct = n ? Math.max(3, Math.round((n / max) * 100)) : 0;
      return `<div class="z-ci-bar-row" title="${esc(c.check_name)}: ${n} failures across ${efforts} efforts">
        <span class="z-ci-bar-label">${esc(c.check_name)}</span>
        <span class="z-ci-bar-track"><span class="z-ci-bar-fill" style="width:${pct}%"></span></span>
        <span class="z-ci-bar-count">${n}× · ${efforts} eff</span><span class="age">${ago(c.latest)}</span>
      </div>`;
    }).join('') : '<div class="hint">No recurring CI failures</div>';

    const rank = k => { const i = STATUS_ORDER.indexOf(k); return i < 0 ? STATUS_ORDER.length : i; };
    const throughput = statSwarms.map(s => {
      const st = s.stats;
      const counts = st.counts_by_status && typeof st.counts_by_status === 'object' ? st.counts_by_status : {};
      const chips = Object.keys(counts)
        .filter(k => Number(counts[k]) > 0)
        .sort((a, b) => rank(a) - rank(b))
        .map(k => `<span class="chip ${STATUS_CHIP[k] || ''}">${esc(Number(counts[k]))} ${esc(k)}</span>`).join('');
      const done24 = st.completed_24h === null || st.completed_24h === undefined ? NaN : Number(st.completed_24h);
      return `<div class="drow z-throughput-row"><b>${esc(s.name)}</b>
        ${Number.isFinite(done24) ? `<span class="chip ok">${done24} done · 24h</span>` : ''}${chips}</div>`;
    }).join('');

    return `<section class="panel z-telemetry">
      <div class="phead">${icons.caste('queen', 22)}<h3>Queen Telemetry</h3></div>
      <div class="z-ci-bars"><div class="dsub" style="margin-bottom:4px">Recurring CI failures</div>${bars}</div>
      ${throughput ? `<div class="z-throughput" style="margin-top:10px"><div class="dsub" style="margin-bottom:4px">Swarm throughput</div>${throughput}</div>` : ''}
    </section>`;
  }

  // ---- Refresh-safe rendering
  const FOCUS_KEYS = [
    ['decInput', 'data-dec-input'],
    ['decAct', 'data-dec-act'],
    ['evoOpen', 'data-evo-open'],
    ['hiveToggle', 'data-hive-toggle'],
    ['repFilter', 'data-rep-filter'],
    ['hiveAct', 'data-hive-act'],
  ];

  // Controls can repeat (several "Copy resume" buttons, an inspect title and button per task), so a focused
  // control is identified by its attributes plus its position among the controls that share them.
  function focusSiblings(h, f) {
    return Array.from(h.querySelectorAll(`[${f.attr}]`)).filter(x => (
      x.dataset[f.prop] === f.val && x.tagName === f.tag && x.dataset.id === f.id
      && x.dataset.v === f.v && x.dataset.opsAction === f.opsAction
      && x.dataset.propRev === f.propRev && x.dataset.decRev === f.decRev
      && x.dataset.docDigest === f.docDigest));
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
    }
    return st;
  }

  function restoreState(h, st) {
    const f = st.focus;
    if (f) {
      const same = focusSiblings(h, f);
      const el = same[f.nth] || same[0];
      if (el) {
        el.focus({preventScroll: true});
        if (f.sel && typeof el.setSelectionRange === 'function') el.setSelectionRange(f.sel[0], f.sel[1], f.sel[2] || 'none');
      }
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

  function renderHive(hiveData, q, host) {
    if (!hiveData || !host) return;
    const h = host.$('hive');
    if (!h) return;
    q = String(q || '').trim().toLowerCase();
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

    const swarms =(hiveData.swarms || []).map(s => swarmHtml(s, q, host, icons, topo)).join('');
    const swarmsHtml = swarms || ((hiveData.swarms || []).length
      ? '<section class="panel z-swarm"><div class="hint">No Swarms, Drones, or signals match the search</div></section>'
      : '<section class="panel z-swarm"><div class="hint">No Swarms yet. Start an Overlord session and call <code>swarm_create</code> via <code>gj</code> MCP.</div></section>');

    const html = `<div class="hcol z-main">${opsPanel(hiveData, host, icons)}${evoPanel(hiveData, host, icons)}${swarmsHtml}</div>`
      + `<div class="hcol z-side">${reportsPanel(hiveData, q, host, icons)}${telemetryPanel(hiveData, host, icons)}</div>`;

    // Nothing changed since the last paint: leave the DOM (focus, selection, hover, scroll) untouched.
    if (h === lastEl && html === lastHtml) return;
    lastEl = h;
    lastHtml = html;
    h.innerHTML = html;
    restoreState(h, st);
  }

  function clearDraft(id, submittedRaw) {
    const key = String(id);
    if (submittedRaw === undefined || decDrafts[key] === submittedRaw) {
      delete decDrafts[key];
      delete decView[key];
    }
  }

  function handleClick(ev, host) {
    const el = ev && ev.target && typeof ev.target.closest === 'function' ? ev.target.closest('[data-hive-toggle]') : null;
    if (!el) return false;
    const root = host && typeof host.$ === 'function' ? host.$('hive') : null;
    if (root && !root.contains(el)) return false;
    toggles[el.dataset.hiveToggle] = el.getAttribute('aria-expanded') !== 'true';
    const data = host && typeof host.getHiveData === 'function' ? host.getHiveData() : null;
    if (data) renderHive(data, typeof host.getQuery === 'function' ? host.getQuery() : '', host);
    return true;
  }

  // Keyboard access for the non-button controls (toggle headers, clickable titles/chips).
  if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('keydown', ev => {
      if ((ev.key !== 'Enter' && ev.key !== ' ') || ev.metaKey || ev.ctrlKey || ev.altKey) return;
      const el = ev.target;
      if (!el || typeof el.matches !== 'function') return;
      if (!el.matches('#hive [role="button"][data-hive-toggle], #hive [role="button"][data-hive-act], #hive [role="button"][data-evo-open]')) return;
      ev.preventDefault();
      el.click();
    });
  }

  HiveUI.panels = { renderHive, renderMarkdown, clearDraft, pruneDrafts, handleClick, markOpsReviewed };
})();
