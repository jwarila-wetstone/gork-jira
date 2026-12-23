(function () {
  const HiveUI = (window.HiveUI = window.HiveUI || {});
  const decDrafts = {};

  function renderMarkdown(t) {
    return window.HiveHost.md(t || '');
  }

  function pruneDrafts(openDecisions) {
    const openIds = new Set((openDecisions || []).map(d => String(d.id)));
    Object.keys(decDrafts).forEach(id => { if (!openIds.has(id)) delete decDrafts[id]; });
    document.querySelectorAll('[data-dec-input]').forEach(el => {
      if (!openIds.has(String(el.dataset.decInput))) el.value = '';
    });
  }

  function renderHive(hiveData, q, host) {
    const { $, esc, ago, prChip } = host;
    const topo = HiveUI.topology || {};
    const h = $('hive');

    const activeEl = document.activeElement;
    const focusDec = activeEl && activeEl.dataset && activeEl.dataset.decInput ? activeEl.dataset.decInput : null;
    const selStart = focusDec ? activeEl.selectionStart : 0;
    const selEnd = focusDec ? activeEl.selectionEnd : 0;
    document.querySelectorAll('[data-dec-input]').forEach(el => { decDrafts[el.dataset.decInput] = el.value; });
    pruneDrafts(hiveData.open_decisions);

    const scrollTop = h.scrollTop;
    const repFilter = host.getRepFilter();

    const evoHtml = hiveData.open_decisions.length ? `<section class="panel evo">
      <div class="phead"><h3>Evolution Chamber · Design Discourse</h3><span class="chip warn">${hiveData.open_decisions.length} open</span></div>
      ${hiveData.open_decisions.map(d => {
        const busy = host.isDecisionPending && host.isDecisionPending(d.id) ? ' disabled' : '';
        return `<div class="dec">
        <div class="drow"><span class="dtitle">#${d.id} ${esc(d.title)}</span><span class="chip">${esc(d.swarm_name)}</span><span class="chip warn">${esc(d.status)}</span><span class="age">${ago(d.created_at)}</span></div>
        <div class="md" style="margin-top:6px">${renderMarkdown(d.context_md)}</div>
        ${d.options_md ? `<div class="md" style="margin-top:6px"><h3>Options</h3>${renderMarkdown(d.options_md)}</div>` : ''}
        ${d.recommendation ? `<div class="md" style="margin-top:6px"><b>Recommendation:</b> ${renderMarkdown(d.recommendation)}</div>` : ''}
        ${d.overmind_reply ? `<div class="md" style="margin-top:6px;padding:6px 9px;border-left:2px solid var(--rev);background:var(--revsoft);border-radius:4px"><b>Overmind:</b> ${renderMarkdown(d.overmind_reply)}</div>` : ''}
        <textarea data-dec-input="${d.id}" placeholder="Overmind feedback, conditions, or direction… (⌘/Ctrl+Enter to send as Discuss)">${esc(decDrafts[d.id] ?? '')}</textarea>
        <div class="dacts">
          <button class="btn sm ok" data-dec-act="approved" data-id="${d.id}"${busy}>Approve</button>
          <button class="btn sm" data-dec-act="discussing" data-id="${d.id}"${busy}>Discuss</button>
          <button class="btn sm" data-dec-act="revised" data-id="${d.id}"${busy}>Revise</button>
          <button class="btn sm bad" data-dec-act="rejected" data-id="${d.id}"${busy}>Reject</button>
        </div>
      </div>`;
      }).join('')}
    </section>` : '';

    const swarms = hiveData.swarms.filter(s => !q || JSON.stringify(s).toLowerCase().includes(q));
    const swarmsHtml = swarms.length ? swarms.map(s => {
      const ol = s.overlord_live || {};
      const drones = s.tasks.map(t => {
        const lv = t.live || {};
        const cls = lv.state === 'working' ? 'working' : t.status;
        const doing = lv.state === 'working' ? (lv.doing || 'Working…') : (t.blocker || t.result_summary || '');
        return `<div class="drone ${esc(cls)}" data-task-id="${t.id}">
          <div class="drow">
            <i class="ag ${esc(t.harness)}" title="${esc(t.harness || 'unassigned')}"></i>
            <span class="dtitle">#${t.id} ${esc(t.title)}</span>
            <span class="chip">${esc(t.harness || 'any')}${t.assignee ? ' · ' + esc(t.assignee) : ''}</span>
            <span class="chip ${t.status === 'blocked' ? 'bad' : t.status === 'done' ? 'ok' : t.status === 'pr_open' ? 'merged' : ''}">${esc(t.status)}</span>
            <span class="age">${ago(t.updated_at)}</span>
          </div>
          ${doing ? `<div class="dsub">${lv.state === 'working' ? '<i class="pulse" style="margin-top:0"></i>' : ''}<span>${esc(doing)}</span></div>` : ''}
          <div class="dacts">
            ${t.branch ? `<span class="where">${esc(t.branch)}</span>` : ''}
            ${(t.prs || []).map(prChip).join('')}
            ${t.log_path ? `<button class="btn sm" data-hive-act="log" data-id="${t.id}">Log</button>` : ''}
            ${t.resume ? `<button class="btn sm" data-hive-act="copy" data-v="${esc(t.resume)}">Copy resume</button>` : ''}
            ${t.status === 'proposed' ? `<button class="btn sm ok" data-hive-act="promote" data-id="${t.id}">Queue</button>` : ''}
            ${lv.pid_alive ? `<button class="btn sm bad" data-hive-act="kill" data-id="${t.id}">Kill</button>` : ''}
          </div>
        </div>`;
      }).join('');
      const sigs = s.open_signals.map(sig => `<div class="sig ${esc(sig.kind)}">
        <div class="drow"><b>[${esc(sig.kind)}]</b><span>${esc(sig.from_agent)} → ${esc(sig.to_agent)}</span><span class="age">${ago(sig.created_at)}</span>
        <button class="btn sm" style="margin-left:auto" data-hive-act="resolve" data-id="${sig.id}">Resolve</button></div>
        <div style="margin-top:3px">${esc(sig.body)}</div>
      </div>`).join('');
      const supplyStrip = topo.renderSupplyStrip ? topo.renderSupplyStrip(s) : '';
      const swarmMap = topo.renderSwarmMap ? topo.renderSwarmMap(s) : '';
      return `<section class="panel">
        <div class="swarm-head">
          <i class="ag gemini" title="Overlord (Neon)"></i>
          <span class="swarm-name">${esc(s.name)}</span>
          ${supplyStrip}
          ${s.overlord_resume ? `<button class="btn sm" style="margin-left:auto" data-hive-act="copy" data-v="${esc(s.overlord_resume)}">Overlord link</button>` : ''}
        </div>
        ${s.goal ? `<div class="goal">${esc(s.goal)}</div>` : ''}
        ${ol.doing ? `<div class="dsub" style="margin-bottom:6px">${ol.state === 'working' ? '<i class="pulse" style="margin-top:0"></i>' : ''}<span>Overlord: ${esc(ol.doing)}</span></div>` : ''}
        ${swarmMap}
        ${sigs}
        <div class="dgrid">${drones || '<div class="hint">Spawning Pool empty</div>'}</div>
      </section>`;
    }).join('') : `<section class="panel"><div class="hint">No Swarms yet. Start an Overlord session and call <code>swarm_create</code> via <code>gj</code> MCP.</div></section>`;

    const reps = hiveData.reports.filter(r => repFilter === 'all' || r.kind === repFilter)
      .filter(r => !q || (r.summary_md + ' ' + r.author + ' ' + r.swarm_name + ' ' + r.kind).toLowerCase().includes(q));
    const repsHtml = `<section class="panel">
      <div class="phead"><h3>Reports</h3>
        <span style="display:flex;gap:4px;margin-left:auto">
          ${[['all', 'All'], ['hourly', '1h'], ['meta_2h', '2h'], ['queen_patrol', 'Queen'], ['daily_sweep', 'Defiler']].map(
            ([k, l]) => `<button class="btn sm ${repFilter === k ? 'ok' : ''}" data-rep-filter="${k}">${l}</button>`
          ).join('')}
        </span>
      </div>
      ${reps.length ? reps.map(r => `<div class="rep ${r.acknowledged_at ? '' : 'unread'}">
        <div class="rephead">
          <span class="chip ${r.kind === 'meta_2h' ? 'merged' : r.kind === 'queen_patrol' ? 'warn' : ''}">${esc(r.kind)}</span>
          <b>${esc(r.author)}</b>${r.swarm_name ? `<span class="chip">${esc(r.swarm_name)}</span>` : ''}
          <span class="age">${ago(r.created_at)}</span>
          ${r.acknowledged_at ? '' : `<button class="btn sm" style="margin-left:auto" data-hive-act="ack" data-id="${r.id}">Ack</button>`}
        </div>
        <div class="md">${renderMarkdown(r.summary_md)}</div>
      </div>`).join('') : '<div class="hint">No reports yet</div>'}
    </section>`;

    const ciHtml = hiveData.ci_failures.length ? `<section class="panel">
      <div class="phead"><h3>Queen Telemetry · Recurring CI Failures</h3></div>
      ${hiveData.ci_failures.map(c => `<div class="row" style="cursor:default"><span class="t">${esc(c.check_name)}</span>
        <span class="chip bad">${c.failures}× (${c.efforts} efforts)</span><span class="age">${ago(c.latest)}</span></div>`).join('')}
    </section>` : '';

    h.innerHTML = `<div class="hcol">${evoHtml}${swarmsHtml}</div><div class="hcol">${repsHtml}${ciHtml}</div>`;
    h.scrollTop = scrollTop;
    if (focusDec) {
      const el = h.querySelector(`[data-dec-input="${focusDec}"]`);
      if (el) { el.focus(); el.setSelectionRange(selStart, selEnd); }
    }
  }

  function clearDraft(id) {
    delete decDrafts[id];
  }

  function handleClick() {
    return false;
  }

  HiveUI.panels = { renderHive, renderMarkdown, clearDraft, pruneDrafts, handleClick };
})();
