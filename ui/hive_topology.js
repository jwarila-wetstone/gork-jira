(function () {
  const HiveUI = (window.HiveUI = window.HiveUI || {});

  function freshnessChip(ts, label, warnMins) {
    const { esc, ago } = window.HiveHost;
    if (!ts) return `<span class="chip warn">${esc(label)}: never</span>`;
    const mins = Math.max(0, (Date.now() / 1000 - ts) / 60);
    const cls = mins > warnMins ? 'warn' : 'ok';
    return `<span class="chip ${cls}">${esc(label)}: ${ago(ts)} ago</span>`;
  }

  function renderHeaderCounts(sm) {
    const { esc } = window.HiveHost;
    return [
      ['working', `${sm.total_supply}/${sm.max_supply || 10}`, 'supply'],
      ['you', sm.open_decisions, 'evolution'],
      ['you', sm.open_signals, 'signals'],
      ['review', sm.merge_gate_prs, 'merge gate'],
      ['idle', sm.unread_reports, 'unread reports'],
    ].map(([k, n, l]) => `<span class="count ${k} ${(n === 0 || n === '0/10') ? 'zero' : ''}"><b>${esc(n)}</b>${l}</span>`).join('');
  }

  function renderSupplyStrip(s) {
    const { esc } = window.HiveHost;
    const full = s.active_supply >= s.max_supply;
    return `<span class="supply ${full ? 'full' : ''}">${s.active_supply}/${s.max_supply} supply</span>`
      + `<span class="chip">${esc(s.status)}</span>`
      + freshnessChip(s.last_report_at, '1h report', 70)
      + freshnessChip(s.last_meta_at, '2h meta', 130);
  }

  function renderSwarmMap() {
    return '';
  }

  HiveUI.topology = { renderHeaderCounts, renderSupplyStrip, renderSwarmMap, freshnessChip };
})();
