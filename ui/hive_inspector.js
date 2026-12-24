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

  function glyph(name) {
    return icon('glyph', name, { size: 14, title: '' });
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
    unknown: '/static/hive/sc2_cocoon.gif',
  };

  function reducedMotion() {
    try { return Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches); } catch { return false; }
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
      const src = icon('casteUrl', kind) || STATIC_PORTRAITS[kind];
      return `<span class="z-portrait-box ${cls}"><img class="z-portrait-img" src="${esc(src)}" width="64" height="64" alt=""></span>`;
    }
    const box = icon('portrait', kind, { size: 64, class: cls, title: '' });
    if (box) return box;
    const src = icon('portraitUrl', kind) || PORTRAITS[kind];
    return `<span class="z-portrait-box ${cls}"><img class="z-portrait-img" src="${esc(src)}" width="64" height="64" alt="">
      <span class="z-portrait-scanline" aria-hidden="true"></span></span>`;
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

  const STATUS_CHIP = { __proto__: null, claimed: 'ok', in_progress: 'ok', blocked: 'bad', done: 'ok', pr_open: 'merged', proposed: 'warn' };

  function header(task, esc) {
    const status = STATUS_CHIP[task.status] || '';
    const live = liveStateOf(task);
    return `${portrait(task, esc)}
      <div class="z-insp-title-wrap" style="flex:1;min-width:0;overflow-wrap:anywhere">
        <span class="title">#${esc(task.id)} ${esc(task.title)}</span>
        <div class="dacts">
          <span class="chip ${status}">${esc(task.status)}</span>
          ${task.live?.pid_alive ? '<span class="z-live-badge">LIVE</span>' : ''}
          ${live === 'stalled' ? '<span class="chip warn">stalled</span>' : ''}
        </div>
      </div>
      <button class="x" data-act="close" aria-label="Close inspector" title="Close (Esc)">×</button>`;
  }

  function metadata(task, host) {
    const { esc } = host;
    const label = icon('label', task.harness) || task.harness || 'Unassigned';
    const kv = (key, value) => `<div class="z-insp-kv"><span class="k">${esc(key)}</span>
      <span class="v">${esc(value ?? '—')}</span></div>`;
    const prs = (task.prs || []).map(host.prChip).join('');
    return `<div class="z-insp-meta">
        ${kv('Caste / Harness', [label, task.model].filter(Boolean).join(' · '))}
        ${kv('Assignee', task.assignee || 'Unassigned')}
        ${kv('Swarm', task.swarm_name)}
        <div class="z-insp-kv"><span class="k">${task.live?.pid_alive ? 'Elapsed' : 'Runtime'}</span>
          <span class="v" data-runtime></span></div>
        ${task.exit_code != null ? kv('Exit Code', task.exit_code) : ''}
        ${kv('Branch', task.branch || '—')}
        ${kv('Worktree', task.worktree || '—')}
      </div>
      ${prs ? `<div class="prrow">${glyph('pr')} ${prs}</div>` : ''}
      ${task.resume ? `<div class="cmd"><code>${esc(task.resume)}</code>
        <button class="btn sm z-cmd-btn" data-hive-act="copy" data-v="${esc(task.resume)}">${glyph('copy')} Copy resume</button></div>` : ''}
      ${(task.live?.pid_alive || task.status === 'proposed') ? `<div class="dacts">
        ${task.live?.pid_alive ? `<button class="btn sm z-cmd-btn bad" data-hive-act="kill" data-id="${esc(task.id)}">
          <img class="z-ico z-sc2-ico" src="/static/hive/sc2_explode.png" width="14" height="14" alt=""> Kill</button>` : ''}
        ${task.status === 'proposed' ? `<button class="btn sm z-cmd-btn ok" data-hive-act="promote" data-id="${esc(task.id)}">
          <img class="z-ico z-sc2-ico" src="/static/hive/sc2_boost.png" width="14" height="14" alt=""> Queue</button>` : ''}
      </div>` : ''}`;
  }

  function sections(task, esc) {
    const spec = task.spec || 'No brief provided.';
    const short = spec.length <= 400 && spec.split('\n').length <= 6;
    return `${task.blocker ? `<section class="z-insp-section"><h4>Blocker</h4>
        <div class="txt why">${esc(task.blocker)}</div></section>` : ''}
      ${task.result_summary ? `<section class="z-insp-section"><h4>Result Summary</h4>
        <div class="txt" style="white-space:pre-wrap">${esc(task.result_summary)}</div></section>` : ''}
      <details class="z-insp-section" ${short ? 'open' : ''}><summary>Brief / Spec</summary>
        <div class="txt" style="white-space:pre-wrap">${esc(spec)}</div></details>`;
  }

  function stream(data, tab, esc) {
    if (tab === 'raw') return `<pre class="z-raw-log" title="${esc(data.log_path)}">${esc(data.log || '')}</pre>`;
    const events = (data.events || []).map(event => `<div class="z-ev ${esc(event.kind)}">
      <span class="z-ev-kind">${esc(event.kind)}</span>
      <div class="z-ev-text">${esc(event.title)}
        ${event.detail ? `<div class="z-ev-detail" style="white-space:pre-wrap;overflow-wrap:anywhere">${esc(event.detail)}</div>` : ''}
      </div></div>`).join('');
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
        <section class="z-insp-section" hidden>
          <div class="tabs z-insp-tabs" role="group" aria-label="Log format">
            <button class="tab on" data-log-tab="parsed" aria-pressed="true">${glyph('log')} Parsed Stream</button>
            <button class="tab" data-log-tab="raw" aria-pressed="false">${glyph('raw')} Raw JSONL</button>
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
    let lastHeader, lastMetadata;

    function renderLog() {
      const old = log.firstElementChild;
      const top = old?.scrollTop || 0;
      const follow = !old || old.scrollHeight - old.clientHeight - top <= 2;
      log.innerHTML = stream(data, tab, esc);
      const next = log.firstElementChild;
      next.scrollTop = follow ? next.scrollHeight : top;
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
      body.querySelector('[data-runtime]').innerHTML = esc(runtime(task));
      const prev = data?.task;
      if (!prev || prev.spec !== task.spec || prev.blocker !== task.blocker || prev.result_summary !== task.result_summary) {
        const notes = body.querySelector('.z-insp-notes');
        const expanded = notes.querySelector('details')?.open;
        notes.innerHTML = sections(task, esc);
        if (expanded != null) notes.querySelector('details').open = expanded;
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
