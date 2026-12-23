(function () {
  const HiveUI = (window.HiveUI = window.HiveUI || {});
  let activeTaskId = null;

  function close() {
    activeTaskId = null;
  }

  async function open(id, host) {
    const { esc } = host;
    activeTaskId = id;
    host.openDrawerHtml(
      `<div class="dhead"><span class="title">Drone task #${id} log</span><button class="x" data-act="close">×</button></div>`
      + `<div class="dbody"><div class="wait"><span class="pulse"></span>Loading log…</div></div>`,
      { wide: true, onClose: close }
    );
    try {
      const r = await (await fetch('/api/drone/log?id=' + id, { cache: 'no-store' })).json();
      if (activeTaskId !== id) return;
      host.openDrawerHtml(
        `<div class="dhead"><span class="title">Task #${id} · ${esc(r.title || '')}</span><button class="x" data-act="close">×</button></div>`
        + `<div class="dbody"><h4>${esc(r.log_path || '')}</h4><pre style="max-height:none">${esc(r.log || '(empty)')}</pre></div>`,
        { wide: true, onClose: close }
      );
    } catch (e) {
      if (activeTaskId !== id) return;
      host.openDrawerHtml(
        `<div class="dhead"><span class="title">Task #${id}</span><button class="x" data-act="close">×</button></div>`
        + `<div class="dbody"><div class="txt why">${esc(e.message)}</div></div>`,
        { wide: true, onClose: close }
      );
    }
  }

  HiveUI.inspector = { open, close };
})();
