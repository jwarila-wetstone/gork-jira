(function () {
  const HiveUI = (window.HiveUI = window.HiveUI || {});
  let activeToken = 0;
  let seq = 0;

  function close() {
    activeToken = 0;
  }

  async function open(id, host) {
    const { esc } = host;
    const token = ++seq;
    host.openDrawerHtml(
      `<div class="dhead"><span class="title">Drone task #${id} log</span><button class="x" data-act="close">×</button></div>`
      + `<div class="dbody"><div class="wait"><span class="pulse"></span>Loading log…</div></div>`,
      { wide: true, onClose: close }
    );
    activeToken = token;
    try {
      const resp = await fetch('/api/drone/log?id=' + id, { cache: 'no-store' });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.error || resp.statusText || ('HTTP ' + resp.status));
      }
      const r = await resp.json();
      if (activeToken !== token) return;
      host.openDrawerHtml(
        `<div class="dhead"><span class="title">Task #${id} · ${esc(r.title || '')}</span><button class="x" data-act="close">×</button></div>`
        + `<div class="dbody"><h4>${esc(r.log_path || '')}</h4><pre style="max-height:none">${esc(r.log || '(empty)')}</pre></div>`,
        { wide: true, onClose: close }
      );
      activeToken = token;
    } catch (e) {
      if (activeToken !== token) return;
      host.openDrawerHtml(
        `<div class="dhead"><span class="title">Task #${id}</span><button class="x" data-act="close">×</button></div>`
        + `<div class="dbody"><div class="txt why">${esc(e.message)}</div></div>`,
        { wide: true, onClose: close }
      );
      activeToken = token;
    }
  }

  HiveUI.inspector = { open, close };
})();
