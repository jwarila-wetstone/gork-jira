(function () {
  const HiveUI = (window.HiveUI = window.HiveUI || {});
  let active = null;

  function close() {
    if (!active) return;
    clearInterval(active.timer);
    active.controller.abort();
    active = null;
  }

  function icon(method, ...args) {
    try { return HiveUI.icons?.[method]?.(...args) || ''; } catch { return ''; }
  }

  // Reduced motion flips at runtime: re-render the open Inspector so its portrait swaps to static art.
  if (HiveUI.motion && typeof HiveUI.motion.onChange === 'function') {
    HiveUI.motion.onChange(() => { if (active && typeof active.rerender === 'function') active.rerender(); });
  }

  const PORTRAITS = {
    __proto__: null,
    claude: '/static/hive/sc2_portrait_drone.gif',
    codex: '/static/hive/sc2_portrait_hydralisk.gif',
    gemini: '/static/hive/sc2_portrait_zergling.gif',
    unknown: '/static/hive/sc2_portrait_larva.gif',
  };

  const STATIC_PORTRAITS = {
    __proto__: null,
    claude: '/static/hive/sc2_drone.png',
    codex: '/static/hive/sc2_hydralisk.png',
    gemini: '/static/hive/sc2_zergling.png',
    unknown: '/static/hive/sc2_pool.png',
  };

  function reducedMotion() {
    try {
      if (HiveUI.motion && typeof HiveUI.motion.reduced === 'function') return Boolean(HiveUI.motion.reduced());
      return Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches);
    } catch { return false; }
  }

  function liveStateOf(task) {
    const terminal = task.status === 'done' || task.status === 'dropped';
    if (terminal && !task.live?.pid_alive) return '';
    return task.live?.state || '';
  }

  function portrait(task, esc) {
    const kind = PORTRAITS[task.harness] ? task.harness : 'unknown';
    const live = liveStateOf(task);
    const state = task.status === 'blocked' ? 'blocked'
      : live === 'working' || live === 'stalled' ? live : task.status || 'idle';
    const cls = `lg ${esc(state)}`;
    if (reducedMotion()) {
      // Static caste art only: never the animated cocoon fallback.
      return `<span class="z-portrait-box ${cls} still"><img class="z-portrait-img" src="${esc(STATIC_PORTRAITS[kind])}" width="64" height="64" alt=""></span>`;
    }
    const box = icon('portrait', kind, { size: 64, class: cls, title: '' });
    if (box) return box;
    const src = icon('portraitUrl', kind) || PORTRAITS[kind];
    return `<span class="z-portrait-box ${cls}"><img class="z-portrait-img" src="${esc(src)}" width="64" height="64" alt=""></span>`;
  }

  function runtime(task) {
    if (!task.started_at) return '—';
    const running = task.live?.pid_alive || ['claimed', 'in_progress'].includes(task.status);
    const end = task.finished_at || (running ? Date.now() / 1000 : task.updated_at);
    const seconds = Math.max(0, Math.floor(end - task.started_at));
    const minutes = Math.floor(seconds / 60);
    if (minutes >= 60) return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
    return minutes ? `${minutes}m ${seconds % 60}s` : `${seconds}s`;
  }

  const STATUS_WORD = { __proto__: null, claimed: ['claimed', ''], in_progress: ['in progress', ''], blocked: ['blocked', 'bad'],
    done: ['done', 'ok'], dropped: ['dropped', ''], pr_open: ['PR follow-up', 'merged'], proposed: ['proposed', 'warn'], queued: ['queued', ''] };

  function judgeFlagMeta(j, includeStale = true) {
    if (!j || !j.verdict) return null;
    const v = String(j.verdict).toLowerCase();
    if (v === 'pending') return ['Judging', 'warn'];
    if (includeStale && j.stale) return ['Judge stale', 'warn'];
    if (v === 'pass') return ['Judge pass', 'ok'];
    if (v === 'fail') return ['Judge fail', 'bad'];
    if (v === 'inconclusive') return ['Judge inconclusive', 'warn'];
    return [v, ''];
  }

  function header(task, esc) {
    const live = liveStateOf(task);
    const [word, cls] = STATUS_WORD[task.status] || [task.status || 'unknown', ''];
    const jf = judgeFlagMeta(task.latest_judgement);
    return `${portrait(task, esc)}
      <div class="z-insp-title-wrap" style="flex:1;min-width:0;overflow-wrap:anywhere">
        <span class="title">#${esc(task.id)} ${esc(task.title)}</span>
        <div class="z-insp-state">
          <span class="z-flag ${cls}">${esc(word)}</span>
          ${jf ? `<span class="z-flag ${jf[1]}">${esc(jf[0])}</span>` : ''}
          ${task.live?.pid_alive ? '<span class="z-live-badge">Live</span>' : ''}
          ${live === 'stalled' ? '<span class="z-flag warn">stalled</span>' : live === 'working' ? '<span class="z-flag ok">working</span>' : ''}
          <span>${task.live?.pid_alive ? 'Elapsed' : 'Runtime'} <span data-runtime></span></span>
          ${task.exit_code != null ? `<span>exit ${esc(task.exit_code)}</span>` : ''}
        </div>
      </div>
      <button class="x" data-act="close" aria-label="Close inspector" title="Close (Esc)">×</button>`;
  }

  function metadata(task, host) {
    const { esc } = host;
    const label = icon('label', task.harness) || task.harness || 'Larva';
    const prChip = typeof host.prChip === 'function' ? host.prChip : () => '';
    const prs = (task.prs || []).map(p => prChip(p, { words: true })).join('');
    const who = [`<b>${esc(task.assignee || 'Unassigned')}</b>`, esc(label), task.swarm_name ? esc(task.swarm_name) : ''].filter(Boolean);
    return `${task.blocker ? `<p class="z-insp-blocker"><b>Blocker</b> · ${esc(task.blocker)}</p>` : ''}
      <div class="z-insp-row">${who.join('<span class="z-sep" aria-hidden="true"> · </span>')}</div>
      ${prs ? `<div class="z-insp-row prrow">${prs}</div>` : ''}
      ${(task.live?.pid_alive || task.status === 'proposed') ? `<div class="dacts">
        ${task.status === 'proposed' ? `<button class="btn sm z-cmd-btn" data-hive-act="promote" data-id="${esc(task.id)}">Queue</button>` : ''}
        ${task.live?.pid_alive ? `<button class="btn sm z-cmd-btn bad" data-hive-act="kill" data-id="${esc(task.id)}">
          <img class="z-ico z-sc2-ico" src="/static/hive/sc2_explode.png" width="16" height="16" alt=""> Kill</button>` : ''}
      </div>` : ''}`;
  }

  function judgeSection(task, esc) {
    const list = Array.isArray(task.judgements) ? task.judgements : [];
    if (!list.length) return '';
    const autoOpen = Boolean(task.latest_judgement && task.latest_judgement.verdict === 'fail');
    const sevCls = sev => (sev === 'blocker' ? 'bad' : sev === 'major' ? 'warn' : '');
    const cards = list.map(j => {
      const jf = judgeFlagMeta(j, false) || [j.verdict || 'pending', ''];
      const sha7 = j.head_sha ? String(j.head_sha).slice(0, 7) : '';
      const checks = j.checks && typeof j.checks === 'object' ? Object.entries(j.checks) : [];
      const findings = Array.isArray(j.findings) ? j.findings : [];
      const checkHtml = checks.length
        ? `<div class="z-judge-checks">${checks.map(([k, v]) => `<span><b>${esc(k)}</b>: ${esc(v)}</span>`).join('')}</div>`
        : '';
      const findHtml = findings.length
        ? `<ul class="z-judge-findings">${findings.map(f => {
            const s = String(f.severity || '').toLowerCase();
            const meta = [f.category, f.file].filter(Boolean).map(x => `<code>${esc(x)}</code>`).join(' ');
            const ev = f.evidence ? `<div class="txt">${esc(f.evidence)}</div>` : '';
            return `<li><span class="z-flag ${sevCls(s)}">${esc(s || 'finding')}</span>${meta ? ' ' + meta : ''} ${esc(f.detail || '')}${ev}</li>`;
          }).join('')}</ul>`
        : '';
      const evHtml = j.evidence_md ? `<pre class="z-judge-ev">${esc(j.evidence_md)}</pre>` : '';
      return `<div class="z-judge-card">
        <div class="z-judge-head">
          <b>Round ${esc(j.round || 1)}</b>
          <span class="z-flag ${jf[1]}">${esc(jf[0])}</span>
          ${sha7 ? `<code>${esc(sha7)}</code>` : ''}
          ${j.judge_agent ? `<span>${esc(j.judge_agent)}</span>` : ''}
          ${j.stale && j.verdict !== 'pending' ? '<span class="z-flag warn">HEAD moved</span>' : ''}
        </div>
        ${j.summary ? `<div class="txt">${esc(j.summary)}</div>` : ''}
        ${checkHtml}
        ${findHtml}
        ${evHtml}
      </div>`;
    }).join('');
    return `<details class="z-insp-section" data-sec="judge"${autoOpen ? ' open' : ''}><summary>Judge verdicts (${esc(list.length)})</summary>
        <div class="z-judge-list">${cards}</div></details>`;
  }

  // Full branch / worktree, session, resume command, model, brief and past result: labeled disclosures.
  function sections(task, esc) {
    const spec = task.spec || 'No brief provided.';
    const kv = (k, v) => (v ? `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>` : '');
    const label = icon('label', task.harness) || task.harness || '';
    const roleVal = task.task_kind === 'judge'
      ? ('Judge' + (task.subject_task_id ? ` · subject #${task.subject_task_id}` : ''))
      : '';
    return `${judgeSection(task, esc)}
      <details class="z-insp-section" data-sec="session"><summary>Session &amp; workspace</summary>
        <dl class="z-insp-kv">${kv('Role', roleVal)}${kv('Caste', [label, task.harness && label.indexOf(task.harness) < 0 ? task.harness : ''].filter(Boolean).join(' · '))}${kv('Model', task.model)}
          ${kv('Branch', task.branch || '—')}${kv('Worktree', task.worktree || '—')}${kv('Session', task.session_id)}</dl>
        ${task.resume ? `<div class="cmd"><code>${esc(task.resume)}</code>
          <button class="btn sm z-cmd-btn" data-hive-act="copy" data-v="${esc(task.resume)}">Copy resume</button></div>` : ''}
      </details>
      <details class="z-insp-section" data-sec="brief"><summary>Brief / spec</summary>
        <div class="txt" style="white-space:pre-wrap">${esc(spec)}</div></details>
      ${task.result_summary ? `<details class="z-insp-section" data-sec="result"><summary>Result summary</summary>
        <div class="txt" style="white-space:pre-wrap">${esc(task.result_summary)}</div></details>` : ''}`;
  }

  function isPrefixOf(title, detail) {
    const norm = v => String(v ?? '').replace(/\s+/g, ' ').trim();
    const head = norm(title).replace(/(?:…|\.\.\.)$/, '').trim();
    return head.length > 0 && norm(detail).startsWith(head);
  }

  function stream(data, tab, esc) {
    if (tab === 'raw') return `<pre class="z-raw-log" title="${esc(data.log_path)}">${esc(data.log || '')}</pre>`;
    const events = (data.events || []).map(event => {
      // A summary that only shortens the visible detail (command, message) would say the same thing twice.
      const repeat = Boolean(event.detail) && isPrefixOf(event.title, event.detail);
      return `<div class="z-ev ${esc(event.kind)}">
      <span class="z-ev-kind">${esc(event.kind)}</span>
      <div class="z-ev-text">${repeat ? '' : esc(event.title)}
        ${event.detail ? `<div class="z-ev-detail${repeat ? ' only' : ''}" style="white-space:pre-wrap;overflow-wrap:anywhere">${esc(event.detail)}</div>` : ''}
      </div></div>`;
    }).join('');
    return `<div class="z-stream">${events || '<div class="hint">No stream events yet.</div>'}</div>`;
  }

  function open(id, host) {
    const { esc } = host;
    // Mount once. The host invokes the previous drawer's cleanup on every open.
    host.openDrawerHtml(
      `<div class="dhead z-insp-head"><span class="title">Drone #${esc(id)}</span>
        <button class="x" data-act="close" aria-label="Close inspector">×</button></div>
      <div class="dbody">
        <div class="z-insp-info"></div>
        <div class="z-insp-notes"></div>
        <div class="z-insp-notice" role="status"><div class="wait"><span class="pulse"></span>Loading log…</div></div>
        <section class="z-insp-section z-insp-logsec" hidden>
          <div class="tabs z-insp-tabs" role="group" aria-label="Log format">
            <button class="tab on" data-log-tab="parsed" aria-pressed="true">Parsed</button>
            <button class="tab" data-log-tab="raw" aria-pressed="false">Raw</button>
          </div>
          <div class="z-insp-log"></div>
        </section>
      </div>`,
      { wide: true, onClose: close }
    );
    const session = { controller: new AbortController(), timer: null };
    active = session;
    const drawer = host.$('drawer');
    const body = drawer.querySelector('.dbody');
    const tabs = body.querySelector('.z-insp-tabs');
    const log = body.querySelector('.z-insp-log');
    const notice = body.querySelector('.z-insp-notice');
    let data, tab = 'parsed', loading = false;
    let lastHeader, lastMetadata, lastNotes;
    session.rerender = () => { if (active === session && data) render(data); };

    function renderLog() {
      const old = log.firstElementChild;
      const top = old?.scrollTop || 0;
      const left = old?.scrollLeft || 0;
      const follow = !old || old.scrollHeight - old.clientHeight - top <= 2;
      log.innerHTML = stream(data, tab, esc);
      const next = log.firstElementChild;
      next.scrollTop = follow ? next.scrollHeight : top;
      if (left) next.scrollLeft = left;
    }

    tabs.addEventListener('click', ev => {
      const button = ev.target.closest('[data-log-tab]');
      if (!button || !data || button.dataset.logTab === tab) return;
      tab = button.dataset.logTab;
      for (const el of tabs.querySelectorAll('button')) {
        el.classList.toggle('on', el === button);
        el.setAttribute('aria-pressed', String(el === button));
      }
      renderLog();
    });
    // A proposed task has no live poll to refresh its status after Queue.
    body.addEventListener('click', ev => {
      if (ev.target.closest('[data-hive-act="promote"]')) host.closeDrawer();
    });

    function render(next) {
      const task = next.task;
      const top = body.scrollTop;
      const atBottom = body.scrollHeight - body.clientHeight - top <= 2;
      const follow = Boolean(data && atBottom && task.live?.pid_alive);
      notice.innerHTML = '';
      // Keep the animated portrait, focused buttons and resume command mounted as the clock ticks.
      const head = header(task, esc);
      const info = metadata(task, host);
      if (head !== lastHeader) drawer.querySelector('.z-insp-head').innerHTML = head;
      if (info !== lastMetadata) body.querySelector('.z-insp-info').innerHTML = info;
      lastHeader = head;
      lastMetadata = info;
      const rt = drawer.querySelector('[data-runtime]') || body.querySelector('[data-runtime]');
      if (rt) rt.innerHTML = esc(runtime(task));
      const notesHtml = sections(task, esc);
      if (notesHtml !== lastNotes) {
        // Keep every expanded disclosure expanded across live updates.
        const notes = body.querySelector('.z-insp-notes');
        const opened = new Set(Array.from(notes.querySelectorAll('details[open]')).map(d => d.dataset && d.dataset.sec));
        notes.innerHTML = notesHtml;
        notes.querySelectorAll('details').forEach(d => { if (d.dataset && opened.has(d.dataset.sec)) d.open = true; });
        lastNotes = notesHtml;
      }
      tabs.parentElement.hidden = false;
      const changed = !data || data.log !== next.log || data.log_path !== next.log_path;
      data = next;
      if (changed) renderLog();
      body.scrollTop = follow ? body.scrollHeight : top;
    }

    async function refresh() {
      if (loading || active !== session) return;
      loading = true;
      try {
        const response = await fetch('/api/drone/log?id=' + encodeURIComponent(id), {
          cache: 'no-store', signal: session.controller.signal,
        });
        if (!response.ok) {
          const err = await response.json().catch(() => ({}));
          if (active !== session) return;
          if (response.status === 404) clearInterval(session.timer);
          throw new Error(err.error || response.statusText || ('HTTP ' + response.status));
        }
        const next = await response.json();
        if (active !== session) return;
        if (!next.task.live?.pid_alive) clearInterval(session.timer);
        else if (session.timer === null) session.timer = setInterval(refresh, 2500);
        render(next);
      } catch (e) {
        if (active === session) notice.innerHTML = `<div class="txt why">${esc(e.message)}</div>`;
      } finally {
        loading = false;
      }
    }
    return refresh();
  }

  HiveUI.inspector = { open, close };
})();
