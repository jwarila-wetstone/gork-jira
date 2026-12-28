/* Evolution Chamber wide review drawer: human-first decision brief, clickable option cards,
 * lineage/provenance rail, multi-turn discourse thread, and read-only source doc viewer.
 * Exports window.HiveUI.evolution = { open, close, sync, onDecided, clearDraft, selectedReply, parseOptions }. */
(function () {
  'use strict';
  const HiveUI = (window.HiveUI = window.HiveUI || {});
  const drafts = Object.create(null);
  const draftRevs = Object.create(null);
  const selectedOpts = Object.create(null);
  let active = null;

  function icon(method, ...args) {
    try { return HiveUI.icons?.[method]?.(...args) || ''; } catch { return ''; }
  }

  function renderMd(text) {
    if (HiveUI.panels && typeof HiveUI.panels.renderMarkdown === 'function') {
      return HiveUI.panels.renderMarkdown(text);
    }
    return `<p>${String(text ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))}</p>`;
  }

  function img(src, size = 14) {
    return `<img class="z-ico z-sc2-ico" src="${src}" width="${size}" height="${size}" alt="" aria-hidden="true" decoding="async">`;
  }

  function cleanOptionTitle(raw) {
    return String(raw || '')
      .replace(/^\*+|\*+$/g, '')
      .replace(/^\((?:recommended)\s*[—–:-]?\s*/i, '')
      .replace(/\s*\(recommended\)\s*$/i, '')
      .replace(/^recommended\s*[—–:-]\s*/i, '')
      .replace(/\)\s*$/, m => (String(raw || '').includes('(') && !String(raw || '').replace(/^\(/, '').includes('(') ? '' : m))
      .replace(/^[:—–-]\s*/, '')
      .trim();
  }

  function dedentLines(lines) {
    const nonEmpty = lines.filter(l => l.trim());
    if (!nonEmpty.length) return '';
    const min = Math.min(...nonEmpty.map(l => (l.match(/^\s*/) || [''])[0].length));
    return lines.map(l => (l.length >= min ? l.slice(min) : l.trimStart())).join('\n').trim();
  }

  // Parse structured d.options when provided; otherwise extract Option A/B/C cards + preamble from legacy options_md.
  function parseOptionsWithPreamble(d) {
    if (d && Array.isArray(d.options) && d.options.length) {
      return {
        preamble: '',
        options: d.options.map((o, i) => ({
          id: String(o.id || String.fromCharCode(65 + i)),
          title: String(o.title || ''),
          summary: String(o.summary || ''),
          bodyMd: '',
          pros: Array.isArray(o.pros) ? o.pros.filter(Boolean) : [],
          cons: Array.isArray(o.cons) ? o.cons.filter(Boolean) : [],
          scope: String(o.scope || ''),
          recommended: Boolean(o.recommended),
          structured: true,
        })),
      };
    }
    const md = String((d && d.options_md) || '').replace(/\r\n?/g, '\n').trim();
    if (!md) return { preamble: '', options: [] };
    const lines = md.split('\n');
    const preambleLines = [];
    const blocks = [];
    // Require explicit option heading syntax (list/heading prefix, bold Option label, or Option X[:—–]) so prose lines never split into fake cards.
    const optStart = /^(?:(?:[-*+]\s+|\d+[.)]\s+|#{1,6}\s+)\*{0,2}Option\s+([A-Z0-9]{1,4})\b([^:\n]*?)\*{0,2}(?:\s*:\s*(.*))?|\*\*Option\s+([A-Z0-9]{1,4})\b([^:*\n]*?)\*\*(?:\s*[:—–-]\s*(.*)|\s*$)|Option\s+([A-Z0-9]{1,4})\b(?:\s*\(([^)\n]{1,120})\))?\s*[:—–]\s*(.*))$/i;
    let cur = null;
    for (const raw of lines) {
      const m = !/^\s{2,}/.test(raw) ? raw.trim().match(optStart) : null;
      if (m) {
        if (cur) blocks.push(cur);
        const id = (m[1] || m[4] || m[7] || '').toUpperCase();
        const headRest = (m[2] !== undefined ? m[2] : (m[5] !== undefined ? m[5] : (m[8] ? `(${m[8]})` : ''))).trim();
        const tail = (m[3] || m[6] || m[9] || '').trim();
        cur = { id, headRest, tail, lines: [] };
      } else if (cur) {
        cur.lines.push(raw);
      } else {
        preambleLines.push(raw);
      }
    }
    if (cur) blocks.push(cur);
    if (blocks.length < 2) return { preamble: '', options: [] };
    const seenIds = new Set();
    for (const b of blocks) {
      if (!b.id || seenIds.has(b.id)) return { preamble: '', options: [] };
      seenIds.add(b.id);
    }

    // Explicit affirmative recommendation check: exclude negated headers and require affirmative recommendation language.
    function headerNegated(h) {
      return /\b(?:not(?:\s+(?:currently|anymore|yet|really))?|no\s+longer|never|non[-\s]?|un)\s*(?:recommended|preferred|rec)\b|\b(?:recommended|preferred)\s+(?:no\s+longer|not|never)\b|\b(?:avoid|reject(?:ed)?|deprecated|obsolete|superseded|do\s+not\s+(?:use|pick|choose))\b/i.test(h);
    }
    function headerRecommended(h) {
      if (headerNegated(h)) return false;
      return /\b(?:recommended|preferred)\b/i.test(h);
    }
    const negatedHeaderIds = new Set(blocks.filter(b => headerNegated(b.headRest)).map(b => b.id));
    const headerRecIds = blocks.filter(b => headerRecommended(b.headRest)).map(b => b.id);
    let recId = '';
    if (headerRecIds.length === 0) {
      const recText = String((d && d.recommendation) || '').trim();
      const firstSentenceRec = recText.split(/(?<=[.!?])\s+|\n/)[0] || recText;
      const mentioned = [...new Set([...recText.matchAll(/\bOption\s+([A-Z0-9]{1,4})\b/gi)].map(m => m[1].toUpperCase()))];
      if (mentioned.length === 1 && !negatedHeaderIds.has(mentioned[0])) {
        const cid = mentioned[0];
        const affirmative = new RegExp(
          `^(?:(?:we\\s+)?(?:strongly\\s+)?(?:recommend(?:ed|ing|s)?|prefer(?:red|s)?|go\\s+with|choose|pick|use|adopt|ship|select)\\s*:?\\s*Option\\s+${cid}\\b`
          + `|Option\\s+${cid}\\s*(?:$|[.:—–-])`
          + `|Option\\s+${cid}\\b[^.!?;\\n]{0,40}\\b(?:is\\s+(?:the\\s+)?(?:recommended|preferred|best|clear\\s+winner)|recommended|preferred)\\b)`,
          'i'
        );
        const negAny = /\b(?:not|never|no\s+longer|don'?t|doesn'?t|isn'?t|aren'?t|shouldn'?t|won'?t|cannot|can'?t|avoid|reject(?:ed|ing)?|discard|drop|skip|against|unrecommended|non[-\s]?recommended)\b/i;
        if (affirmative.test(firstSentenceRec) && !negAny.test(firstSentenceRec)) {
          recId = cid;
        }
      }
    }
    return {
      preamble: preambleLines.join('\n').trim(),
      options: blocks.map(b => {
        const header = b.headRest;
        const isRec = headerRecIds.length === 1 ? headerRecIds[0] === b.id : (headerRecIds.length === 0 && Boolean(recId && b.id === recId));
        const title = cleanOptionTitle(header.replace(/\s*\*\*\s*$/, '')) || `Option ${b.id}`;
        const bodyParts = [];
        if (b.tail) bodyParts.push(b.tail);
        const sub = dedentLines(b.lines);
        if (sub) bodyParts.push(sub);
        const bodyMd = bodyParts.join('\n\n').trim();
        return {
          id: b.id,
          title,
          summary: '',
          bodyMd,
          pros: [],
          cons: [],
          scope: '',
          recommended: Boolean(isRec),
          structured: false,
        };
      }),
    };
  }

  function parseOptions(d) {
    return parseOptionsWithPreamble(d).options;
  }

  function extractSubHeadlines(bodyMd) {
    const out = [];
    for (const line of String(bodyMd || '').split('\n')) {
      const m = line.trim().match(/^(?:\d+[.)]|[-*+])\s+\*\*([^*]{3,90})\*\*/);
      if (m) out.push(m[1].replace(/:\s*$/, '').trim());
    }
    return out;
  }

  function firstSentence(text, max) {
    const plain = String(text || '')
      .replace(/```[\s\S]*?```/g, '')
      .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
      .replace(/[*_`#>]/g, '')
      .replace(/\s+/g, ' ')
      .trim();
    if (!plain) return '';
    const m = plain.match(/^(.{24,}?[.!?])(?:\s|$)/);
    const lead = m && m[1].length <= max ? m[1] : plain;
    return lead.length > max ? lead.slice(0, max - 1).trimEnd() + '…' : lead;
  }

  const STATUS_CHIP = { open: 'warn', discussing: 'warn', approved: 'ok', rejected: 'bad', revised: 'merged', completed: 'ok', authorized: 'ok', executing: 'ok', reconcile: 'warn', skipped: 'merged', pending: 'bad', revoked: 'bad' };
  const OPS_TIMING_WORD = { now: 'now', pre_merge: 'pre-merge', before_next_wave: 'before next wave', post_merge: 'post-merge', cleanup: 'cleanup' };
  const TASK_CHIP = { claimed: 'ok', in_progress: 'ok', blocked: 'bad', done: 'ok', pr_open: 'merged', proposed: 'warn' };
  const cap = w => (w ? w[0].toUpperCase() + w.slice(1) : '');

  function narrowDrawer() {
    try { return Boolean(window.matchMedia && window.matchMedia('(max-width: 899px)').matches); } catch { return false; }
  }

  function isGateOpen(d) {
    if (!d) return false;
    if (d.kind === 'ops') return d.ops_state === 'pending' || d.ops_state === 'authorized';
    return d.status === 'open' || d.status === 'discussing';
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
    if (typeof HiveUI.parseCommandSegments === 'function') {
      return HiveUI.parseCommandSegments(md);
    }
    const raw = String(md || '').replace(/\r\n?/g, '\n');
    const lines = raw.split('\n');
    const segs = [];
    let prose = [];
    let fence = null;
    let sawFence = false;
    const flushProse = () => {
      const text = prose.join('\n').trim();
      prose = [];
      if (text) segs.push({ kind: 'prose', text });
    };
    for (const line of lines) {
      if (fence) {
        const closeM = line.match(/^[ \t]*(`{3,}|~{3,})[ \t]*$/);
        if (closeM && closeM[1][0] === fence.ch && closeM[1].length >= fence.len) {
          const code = finalizeCodeLines(fence.lines, fence.indent);
          if (code) segs.push({ kind: 'code', lang: fence.lang, code });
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
        fence = { indent, ch: openM[2][0], len: openM[2].length, lang, lines: [] };
      } else {
        prose.push(line);
      }
    }
    if (fence) {
      const code = finalizeCodeLines(fence.lines, fence.indent);
      if (code) segs.push({ kind: 'code', lang: fence.lang, code });
    }
    flushProse();
    if (!sawFence && /\S/.test(raw)) {
      return [{ kind: 'code', lang: '', code: raw.replace(/^\n+|\n+$/g, '') }];
    }
    return segs;
  }

  function close() {
    if (!active) return;
    if (active.controller) active.controller.abort();
    if (active.docController) active.docController.abort();
    active = null;
  }

  function clearDraft(id, submittedRaw, clearSelection) {
    const key = String(id);
    if (submittedRaw === undefined || drafts[key] === submittedRaw) {
      delete drafts[key];
      if (!selectedOpts[key] || submittedRaw === undefined || clearSelection) delete draftRevs[key];
    }
    if (submittedRaw === undefined || clearSelection) {
      delete selectedOpts[key];
      if (drafts[key] === undefined) delete draftRevs[key];
    }
  }

  function getSelection(id, dec) {
    const key = String(id);
    const sel = selectedOpts[key];
    if (!sel) return null;
    const curRev = dec && dec.proposal_rev != null ? Number(dec.proposal_rev) : null;
    if (curRev != null && sel.proposalRev != null) {
      if (curRev > Number(sel.proposalRev)) {
        delete selectedOpts[key];
        return null;
      }
      if (curRev < Number(sel.proposalRev)) {
        return null;
      }
    }
    return sel;
  }

  function isOpenFor(id) {
    return Boolean(active && active.id === String(id));
  }

  function currentProposalRev(id) {
    if (!active || active.id !== String(id) || !active.dec) return null;
    return active.dec.proposal_rev != null ? Number(active.dec.proposal_rev) : 1;
  }

  function isNewerOrEqual(incoming, current) {
    if (!current) return true;
    if (!incoming) return false;
    if (incoming.revision != null && current.revision != null) {
      return Number(incoming.revision) >= Number(current.revision);
    }
    if (incoming.decided_at != null && current.decided_at != null) {
      return Number(incoming.decided_at) >= Number(current.decided_at);
    }
    return true;
  }

  function activeDecision(id) {
    if (!active || active.id !== String(id) || !active.dec) return null;
    return {
      id: active.id,
      kind: active.dec.kind || 'design',
      status: active.dec.status,
      ops_state: active.dec.ops_state || '',
      revision: active.dec.revision != null ? Number(active.dec.revision) : null,
      decided_at: active.dec.decided_at != null ? Number(active.dec.decided_at) : null,
    };
  }

  function activeOpenDecision() {
    if (!active || !active.dec) return null;
    if (!isGateOpen(active.dec)) return null;
    return {
      id: active.id,
      revision: active.dec.revision != null ? Number(active.dec.revision) : null,
      decided_at: active.dec.decided_at != null ? Number(active.dec.decided_at) : null,
    };
  }

  function recordDraftRev(id, dec) {
    if (!dec) return;
    const key = String(id);
    const rev = dec.revision != null ? Number(dec.revision) : null;
    const decidedAt = dec.decided_at != null ? Number(dec.decided_at) : null;
    const prev = draftRevs[key];
    if (prev && prev.revision != null && rev != null && prev.revision > rev) return;
    draftRevs[key] = { revision: rev, decided_at: decidedAt };
  }

  function keepActiveOpen(id, recentDecisions) {
    const key = String(id);
    const closed = Array.isArray(recentDecisions) ? recentDecisions.find(d => String(d.id) === key) : null;
    if (!closed) return false;
    const ao = activeOpenDecision();
    const candidates = [];
    if (ao && ao.id === key) candidates.push(ao);
    if (draftRevs[key]) candidates.push(draftRevs[key]);
    if (!candidates.length) return false;
    for (const c of candidates) {
      if (closed.revision != null && c.revision != null && Number(closed.revision) < c.revision) return true;
      if (closed.decided_at != null && c.decided_at != null && Number(closed.decided_at) < c.decided_at) return true;
    }
    return false;
  }

  function pruneDrafts(openDecisions, recentDecisions) {
    const openIds = new Set((openDecisions || []).map(d => String(d.id)));
    const keep = id => openIds.has(id) || keepActiveOpen(id, recentDecisions);
    Object.keys(drafts).forEach(id => { if (!keep(id)) delete drafts[id]; });
    Object.keys(selectedOpts).forEach(id => { if (!keep(id)) delete selectedOpts[id]; });
    Object.keys(draftRevs).forEach(id => { if (!keep(id)) delete draftRevs[id]; });
    if (typeof document !== 'undefined' && document && typeof document.querySelectorAll === 'function') {
      document.querySelectorAll('[data-dec-input]').forEach(el => {
        if (!keep(String(el.dataset.decInput))) el.value = '';
      });
    }
  }

  function selectedReply(id) {
    const key = String(id);
    const dec = active && active.id === key ? active.dec : null;
    const sel = getSelection(key, dec);
    if (!sel) return '';
    return sel.title ? `Approved Option ${sel.id}: ${sel.title}` : `Approved Option ${sel.id}`;
  }

  function findCached(id, hiveData) {
    const key = String(id);
    if (!hiveData) return null;
    for (const list of [hiveData.open_ops_gates, hiveData.recent_ops_gates, hiveData.open_decisions, hiveData.recent_decisions]) {
      if (!Array.isArray(list)) continue;
      const found = list.find(d => String(d.id) === key);
      if (found) return found;
    }
    return null;
  }

  function headerHtml(d, host) {
    const { esc, ago } = host;
    const isOps = d.kind === 'ops';
    const open = isGateOpen(d);
    const st = isOps ? (d.ops_state || 'pending') : (d.status || 'open');
    let word;
    let cls;
    if (isOps && isOpsExecuting(d)) {
      word = d.status === 'discussing' ? 'Reconcile needed · claim locked' : 'Executing · claimed';
      cls = d.status === 'discussing' ? 'bad' : 'ok';
    } else if (isOps && st === 'authorized') {
      word = 'Authorized · Overlord running'; cls = 'ok';
    } else if (isOps && st === 'pending') {
      word = d.status === 'discussing' ? 'Discussing' : 'Needs Overmind'; cls = 'warn';
    } else {
      word = cap(st); cls = STATUS_CHIP[st] || '';
    }
    const ts = open ? d.created_at : (d.updated_at || d.decided_at || d.created_at);
    const a = ago(ts);
    const when = a ? (open ? `opened ${a === 'now' ? 'just now' : a + ' ago'}` : `resolved ${a === 'now' ? 'just now' : a + ' ago'}`) : '';
    const timing = isOps && d.ops_timing ? cap(OPS_TIMING_WORD[d.ops_timing] || String(d.ops_timing)) : '';
    // An open gate states what it blocks; a resolved one keeps its scope as history.
    const scope = !isOps ? ''
      : open ? (d.gate_scope === 'swarm' ? 'blocks team' : d.gate_scope === 'task' ? `blocks task${d.task_id ? ' #' + d.task_id : ''}` : 'advisory')
        : (d.task_id ? `Task #${d.task_id}` : d.gate_scope === 'swarm' ? 'Team-wide' : '');
    const bits = [timing, scope, d.swarm_name || '', when].filter(Boolean).map(esc);
    const headIco = isOps
      ? img('/static/hive/sc2_neural.png', 28)
      : (icon('caste', 'evo', { size: 28, title: '' }) || img('/static/hive/sc2_evo.png', 28));
    return `${headIco}
      <div class="z-evo-head-meta">
        <div class="z-evo-head-top">
          <span class="title" title="${esc(d.title || '')}">#${esc(d.id)} ${esc(d.title || (isOps ? 'Manual Ops Gate' : 'Decision'))}</span>
        </div>
        <div class="z-evo-head-status"><span class="z-flag ${cls}">${esc(word)}</span>${bits.length ? ' · ' + bits.join(' · ') : ''}</div>
      </div>
      <button class="x" data-act="close" aria-label="Close drawer" title="Close (Esc)">×</button>`;
  }

  function optionCardHtml(opt, decId, selectable, selectedId, esc) {
    const isSel = selectable && selectedId === opt.id;
    const attrs = selectable
      ? `data-evo-opt="${esc(opt.id)}" data-evo-opt-title="${esc(opt.title)}" role="button" tabindex="0" aria-pressed="${isSel ? 'true' : 'false'}"`
      : '';
    let body = '';
    if (opt.structured) {
      const pros = opt.pros.length
        ? `<div class="z-evo-pc pros"><h5>Pros</h5><ul>${opt.pros.map(p => `<li>${esc(p)}</li>`).join('')}</ul></div>` : '';
      const cons = opt.cons.length
        ? `<div class="z-evo-pc cons"><h5>Tradeoffs</h5><ul>${opt.cons.map(c => `<li>${esc(c)}</li>`).join('')}</ul></div>` : '';
      body = `${opt.summary ? `<div class="z-evo-opt-summary md">${renderMd(opt.summary)}</div>` : ''}
        ${pros || cons ? `<div class="z-evo-pc-grid">${pros}${cons}</div>` : ''}
        ${opt.scope ? `<div class="z-evo-opt-scope"><span>Scope:</span> ${esc(opt.scope)}</div>` : ''}`;
    } else {
      const headlines = extractSubHeadlines(opt.bodyMd);
      const dense = opt.bodyMd.length > 420 && headlines.length >= 2;
      if (dense) {
        const previewList = `<ul class="z-evo-opt-bullets">${headlines.map(h => `<li>${esc(h)}</li>`).join('')}</ul>`;
        body = `${previewList}<details class="z-evo-opt-more"><summary>Read full breakdown (${headlines.length} details)</summary><div class="md">${renderMd(opt.bodyMd)}</div></details>`;
      } else {
        body = `<div class="z-evo-opt-summary md">${renderMd(opt.bodyMd)}</div>`;
      }
    }
    return `<article class="z-evo-opt${opt.recommended ? ' rec' : ''}${isSel ? ' sel' : ''}${selectable ? ' pick' : ''}" ${attrs}>
      <div class="z-evo-opt-head">
        <span class="z-evo-opt-id">Option ${esc(opt.id)}</span>
        <span class="z-evo-opt-title">${esc(opt.title)}</span>
        ${opt.recommended ? '<span class="z-evo-opt-rec">Recommended</span>' : ''}
        ${isSel ? '<span class="z-evo-opt-sel">Selected</span>' : ''}
      </div>
      ${body}
    </article>`;
  }

  function commentsHtml(d, host) {
    const { esc, ago } = host;
    const list = Array.isArray(d.comments) ? d.comments : [];
    if (!list.length) return '';
    const rows = list.map(c => {
      const who = String(c.author || 'overmind');
      const isHuman = c.role === 'human' || (!c.role && who.toLowerCase() === 'overmind');
      const st = String(c.ops_action || c.ops_state || c.status || '');
      const stCls = STATUS_CHIP[c.ops_state || c.status || ''] || (c.ops_action === 'authorize' ? 'ok' : '');
      const stLabel = c.ops_action === 'authorize' ? 'authorized Overlord'
        : c.ops_action === 'complete' ? 'marked done'
        : c.ops_action === 'skip' ? 'skipped'
        : st;
      return `<div class="z-evo-msg ${isHuman ? 'human' : 'agent'}">
        <div class="z-evo-msg-head">
          <b>${esc(isHuman ? 'Overmind' : who)}</b>
          ${stLabel && stLabel !== 'comment' ? `<span class="z-flag ${stCls}">${esc(stLabel)}</span>` : ''}
          ${c.at ? `<span class="age">${esc(ago(c.at))}</span>` : ''}
        </div>
        ${c.body ? `<div class="md">${renderMd(c.body)}</div>` : `<div class="z-evo-msg-empty">Marked ${esc(stLabel || 'updated')} without comment.</div>`}
      </div>`;
    }).join('');
    return `<section class="z-evo-sec z-evo-thread">
      <h4>Discourse Thread <span class="z-group-count">${list.length}</span></h4>
      <div class="z-evo-msgs">${rows}</div>
    </section>`;
  }

  function opsCommandsHtml(commandsMd, esc) {
    const segs = parseCommandSegments(commandsMd);
    const codeCount = segs.filter(s => s.kind === 'code').length;
    let blockIdx = 0;
    return segs.map(seg => {
      if (seg.kind === 'prose') {
        return `<div class="md z-ops-cmd-prose">${renderMd(seg.text)}</div>`;
      }
      blockIdx++;
      const lbl = codeCount > 1
        ? `Block ${blockIdx}${seg.lang ? ' · ' + seg.lang : ''}`
        : (seg.lang || 'commands');
      return `<div class="z-ops-code-block">
        <div class="z-ops-code-head">
          <span class="z-ops-code-lbl">${esc(lbl)}</span>
          <button class="btn sm z-cmd-btn" data-hive-act="copy" data-v="${esc(seg.code)}">Copy${codeCount > 1 ? ' #' + blockIdx : ''}</button>
        </div>
        <pre><code>${esc(seg.code)}</code></pre>
      </div>`;
    }).join('');
  }

  function opsMainColumnHtml(d, host) {
    const { esc } = host;
    const tldr = d.summary || firstSentence(d.context_md, 240);
    const showFullContext = Boolean(d.context_md && (!tldr || d.context_md.trim() !== tldr.trim()));
    const isAuth = d.ops_state === 'authorized';
    const isExec = isOpsExecuting(d);
    const authBanner = isExec
      ? (d.status === 'discussing'
        ? `<section class="z-ops-auth-banner"><b>Post-execution reconciliation required.</b> Linked runbook docs changed after verified execution started. Completion evidence is preserved below — verify live state before unlocking recovery.</section>`
        : `<section class="z-ops-auth-banner"><b>Overlord execution in progress (claim locked).</b> The Overlord verified the runbook snapshot and claimed execution. Wait for <code>ops_gate_complete</code>, or unlock explicit execution recovery below after confirming live state.</section>`)
      : isAuth
        ? `<section class="z-ops-auth-banner"><b>Authorized for Overlord execution.</b> This gate stays blocking until the Overlord finishes executing, verifies live state, and calls <code>ops_gate_complete</code> (or you click <b>I ran it (Done)</b> below).</section>`
        : '';
    const long = String(d.commands_md || '').length + String(d.context_md || '').length + String(d.current_md || '').length > 1200;
    return `<div class="z-evo-main">
      ${long && d.verify_md ? '<div class="z-evo-jumps"><button type="button" class="btn sm" data-evo-jump="verify">Jump to verification</button></div>' : ''}
      ${tldr ? `<section class="z-evo-tldr z-ops-tldr">
        <span class="z-evo-kicker">Manual cluster / DB operation</span>
        <div class="md">${renderMd(tldr)}</div>
      </section>` : ''}
      ${authBanner}
      ${d.commands_md ? `<section class="z-evo-sec z-ops-commands">
        <h4>Runbook &amp; commands</h4>
        ${opsCommandsHtml(d.commands_md, esc)}
      </section>` : ''}
      ${d.verify_md ? `<section class="z-evo-sec z-evo-rec" data-evo-sec="verify">
        <h4>Post-op verification</h4>
        <div class="md">${renderMd(d.verify_md)}</div>
      </section>` : ''}
      ${showFullContext ? `<section class="z-evo-sec">
        <h4>Why now &amp; impact</h4>
        <div class="md">${renderMd(d.context_md)}</div>
      </section>` : ''}
      ${d.current_md ? `<section class="z-evo-sec z-evo-current">
        <h4>Current state / rollback</h4>
        <div class="md">${renderMd(d.current_md)}</div>
      </section>` : ''}
      ${d.ops_evidence ? `<section class="z-evo-sec z-ops-evidence">
        <h4>Verification evidence</h4>
        <div class="md">${renderMd(d.ops_evidence)}</div>
      </section>` : ''}
      ${commentsHtml(d, host)}
    </div>`;
  }

  function mainColumnHtml(d, host, selectedId) {
    if (d.kind === 'ops') return opsMainColumnHtml(d, host);
    const { esc } = host;
    const isOpen = isGateOpen(d);
    const tldr = d.summary || firstSentence(d.context_md, 240);
    const showFullContext = Boolean(d.context_md && (!tldr || d.context_md.trim() !== tldr.trim()));
    const parsedOpts = parseOptionsWithPreamble(d);
    const opts = parsedOpts.options;

    let optionsBlock = '';
    if (opts.length) {
      optionsBlock = `<section class="z-evo-sec" data-evo-sec="opts">
        <div class="z-evo-sec-head">
          <h4>Options</h4>
          ${isOpen ? '<span class="z-evo-hint">Click an option to select it for Approve</span>' : ''}
        </div>
        ${parsedOpts.preamble ? `<div class="z-evo-opt-preamble md">${renderMd(parsedOpts.preamble)}</div>` : ''}
        <div class="z-evo-opts">${opts.map(o => optionCardHtml(o, d.id, isOpen, selectedId, esc)).join('')}</div>
      </section>`;
    } else if (d.options_md) {
      optionsBlock = `<section class="z-evo-sec" data-evo-sec="opts"><h4>Options</h4><div class="md">${renderMd(d.options_md)}</div></section>`;
    }
    const long = String(d.context_md || '').length + String(d.current_md || '').length + String(d.options_md || '').length > 1500;

    const recBlock = d.recommendation
      ? `<section class="z-evo-sec z-evo-rec">
          <h4>Overlord recommendation</h4>
          <div class="md">${renderMd(d.recommendation)}</div>
        </section>` : '';

    const currentBlock = d.current_md
      ? `<section class="z-evo-sec z-evo-current">
          <h4>Current design</h4>
          <div class="md">${renderMd(d.current_md)}</div>
        </section>` : '';

    return `<div class="z-evo-main">
      ${long && optionsBlock ? '<div class="z-evo-jumps"><button type="button" class="btn sm" data-evo-jump="opts">Jump to options</button></div>' : ''}
      ${tldr ? `<section class="z-evo-tldr">
        <span class="z-evo-kicker">Summary</span>
        <div class="md">${renderMd(tldr)}</div>
      </section>` : ''}
      ${currentBlock}
      ${showFullContext ? `<section class="z-evo-sec">
        <h4>Background &amp; why now</h4>
        <div class="md">${renderMd(d.context_md)}</div>
      </section>` : ''}
      ${optionsBlock}
      ${recBlock}
      ${commentsHtml(d, host)}
    </div>`;
  }

  function railHtml(d, host, railOpen) {
    const { esc } = host;
    const lin = d.lineage || {};
    const tasks = Array.isArray(lin.tasks) ? lin.tasks : [];
    const prs = Array.isArray(lin.prs) ? lin.prs : [];
    const docs = Array.isArray(lin.docs) ? lin.docs : [];
    const urls = Array.isArray(lin.urls) ? lin.urls : [];
    const commits = Array.isArray(lin.commits) ? lin.commits : [];

    const docItems = docs.length ? docs.map(doc => {
      if (doc.readable) {
        return `<button class="z-evo-ref doc" data-evo-doc="${esc(doc.idx)}" title="${esc(doc.display_path)}">
          <span class="z-evo-ref-main"><b>${esc(doc.label)}</b><span class="z-evo-ref-sub">${esc(doc.display_path)}</span></span>
          <span class="z-evo-ref-tag ok">Read</span>
        </button>`;
      }
      return `<div class="z-evo-ref doc dim" title="${esc(doc.display_path)}">
        <span class="z-evo-ref-main"><b>${esc(doc.label)}</b><span class="z-evo-ref-sub">${esc(doc.display_path)}</span></span>
        <span class="z-evo-ref-tag">Unavailable</span>
      </div>`;
    }).join('') : '<div class="z-evo-empty">No source design docs linked yet.</div>';

    const taskItems = tasks.map(t => `<button class="z-evo-ref task" data-hive-act="inspect" data-id="${esc(t.id)}" title="Open Drone Inspector for #${esc(t.id)}">
      <span class="z-evo-ref-main"><b>#${esc(t.id)} ${esc(t.title)}</b>
        <span class="z-evo-ref-sub">${esc([t.assignee, t.branch].filter(Boolean).join(' · ') || 'Inspect Drone')}</span></span>
      <span class="z-evo-ref-tag ${TASK_CHIP[t.status] || ''}">${esc(t.status || 'task')}</span>
    </button>`).join('');

    const prItems = prs.map(p => {
      const cls = p.state === 'MERGED' ? 'merged' : p.state === 'CLOSED' ? 'bad' : p.state === 'OPEN' ? 'ok' : '';
      const sub = [p.repo, p.title].filter(Boolean).join(' · ');
      const inner = `<span class="z-evo-ref-main"><b>${esc(p.label || ('PR #' + p.number))}</b>
        ${sub ? `<span class="z-evo-ref-sub">${esc(sub)}</span>` : ''}</span>
        ${p.state ? `<span class="z-evo-ref-tag ${cls}">${esc(p.state.toLowerCase())}</span>` : ''}`;
      return p.url
        ? `<a class="z-evo-ref pr" href="${esc(p.url)}" target="_blank" rel="noopener noreferrer">${inner}</a>`
        : `<div class="z-evo-ref pr">${inner}</div>`;
    }).join('');

    const urlItems = urls.map(u => `<a class="z-evo-ref url" href="${esc(u.url)}" target="_blank" rel="noopener noreferrer">
      <span class="z-evo-ref-main"><b>${esc(u.label)}</b><span class="z-evo-ref-sub">${esc(u.url)}</span></span>
    </a>`).join('');

    const commitItems = commits.map(c => `<div class="z-evo-ref commit">
      <span class="z-evo-ref-main"><code>${esc(c.ref)}</code>${c.label && c.label !== c.ref ? `<span class="z-evo-ref-sub">${esc(c.label)}</span>` : ''}</span>
    </div>`).join('');

    const open = narrowDrawer() ? Boolean(railOpen) : true;
    return `<details class="z-evo-rail"${open ? ' open' : ''}><summary>Sources &amp; lineage</summary>
      <div class="z-evo-rail-body" role="complementary" aria-label="Source context and lineage">
      <div class="z-evo-rail-sec">
        <h4>Origin Swarm</h4>
        <div class="z-evo-origin">
          <div class="z-evo-origin-name">
            <b>${esc(d.swarm_name || 'Swarm')}</b>
            ${d.swarm_repo_name ? `<span class="z-evo-ref-tag">${esc(d.swarm_repo_name)}</span>` : ''}
          </div>
          ${d.swarm_goal ? `<p class="z-evo-goal">${esc(d.swarm_goal)}</p>` : ''}
          ${d.overlord_resume ? `<button class="btn sm z-cmd-btn" data-hive-act="copy" data-v="${esc(d.overlord_resume)}">Copy Overlord link</button>` : ''}
        </div>
      </div>
      <div class="z-evo-rail-sec">
        <h4>${d.kind === 'ops' ? 'Runbook Docs' : 'Design Docs'}</h4>
        <div class="z-evo-refs">${docItems}</div>
      </div>
      ${taskItems ? `<div class="z-evo-rail-sec"><h4>Related Tasks &amp; Drones</h4><div class="z-evo-refs">${taskItems}</div></div>` : ''}
      ${prItems ? `<div class="z-evo-rail-sec"><h4>Related Pull Requests</h4><div class="z-evo-refs">${prItems}</div></div>` : ''}
      ${urlItems ? `<div class="z-evo-rail-sec"><h4>Reference Links</h4><div class="z-evo-refs">${urlItems}</div></div>` : ''}
      ${commitItems ? `<div class="z-evo-rail-sec"><h4>Commits</h4><div class="z-evo-refs">${commitItems}</div></div>` : ''}
      </div>
    </details>`;
  }

  function docPaneHtml(d, docState, host) {
    const { esc } = host;
    const docs = ((d.lineage || {}).docs || []).filter(x => x.readable);
    const tabs = docs.length > 1
      ? `<div class="z-evo-doc-tabs">${docs.map(x => `<button class="btn sm${x.idx === docState.idx ? ' ok' : ''}" data-evo-doc="${esc(x.idx)}">${esc(x.label)}</button>`).join('')}</div>`
      : '';
    let body = '';
    if (docState.loading) {
      body = '<div class="wait"><span class="pulse"></span>Loading source document…</div>';
    } else if (docState.error) {
      body = `<div class="txt why">${esc(docState.error)}</div>`;
    } else if (docState.data) {
      const dd = docState.data;
      body = `${dd.truncated ? '<div class="z-evo-trunc">Document truncated at 128 KiB for fast preview.</div>' : ''}
        <div class="md z-evo-doc-md">${renderMd(dd.content)}</div>`;
    }
    const path = (docState.data && docState.data.display_path) || docState.displayPath || '';
    const label = (docState.data && docState.data.label) || docState.label || 'Source Document';
    return `<section class="z-evo-doc-pane" aria-label="Source document viewer">
      <div class="z-evo-doc-head">
        <div class="z-evo-doc-title">
          <b>${esc(label)}</b>
          ${path ? `<span class="z-evo-doc-path" title="${esc(path)}">${esc(path)}</span>` : ''}
        </div>
        <div class="z-evo-doc-acts">
          ${path ? `<button class="btn sm z-cmd-btn" data-hive-act="copy" data-v="${esc(path)}">Copy path</button>` : ''}
          <button class="btn sm z-cmd-btn" data-evo-doc-close="1">Back to proposal</button>
        </div>
      </div>
      ${tabs}
      <div class="z-evo-doc-scroll">${body}</div>
    </section>`;
  }

  function isOpsExecuting(d) {
    return Boolean(d && d.kind === 'ops' && d.ops_state === 'authorized'
      && Number(d.authorized_seq || 0) > 0 && Number(d.verified_auth_seq || 0) === Number(d.authorized_seq || 0));
  }

  function footerHtml(d, host, selectedOpt, opsReviewRequired, recoveryUnlocked) {
    const { esc, ago } = host;
    const isOps = d.kind === 'ops';
    const isOpen = isGateOpen(d);
    if (!isOpen) return '';
    const busy = typeof host.isDecisionPending === 'function' && host.isDecisionPending(d.id) ? ' disabled' : '';
    const draft = drafts[String(d.id)] ?? '';
    const propRev = Number(d.proposal_rev || 1);
    const decRev = Number(d.revision || 1);
    const docDig = String(d.doc_digest || '');
    if (isOps) {
      const isAuth = d.ops_state === 'authorized';
      const isExec = isOpsExecuting(d);
      const locked = Boolean(opsReviewRequired);
      const lockTip = opsReviewRequired && opsReviewRequired.reason === 'doc'
        ? 'Linked runbook document changed on disk — review updated runbook before authorizing or marking Done'
        : `Runbook revised (rev ${propRev}) — review updated commands before authorizing or marking Done`;
      if (isExec) {
        const recAttr = recoveryUnlocked ? ' data-recover-execution="1"' : '';
        const execMsg = d.status === 'discussing'
          ? 'Post-execution document drift detected after verified execution. Completion evidence is preserved above — unlock reconciliation after confirming live state.'
          : 'Overlord verified the runbook snapshot and claimed execution. Normal Skip/Done/Discuss are locked while running to prevent duplicate execution.';
        return `<div class="z-evo-foot z-ops-foot">
          <div class="z-evo-sel-bar">
            <span>${esc(execMsg)}</span>
            ${!recoveryUnlocked ? '<button class="btn sm z-cmd-btn warn" data-evo-unlock-recovery="1">Unlock Execution Recovery</button>' : '<span class="chip warn">RECOVERY UNLOCKED</span>'}
          </div>
          <textarea data-dec-input="${esc(d.id)}" aria-label="Overmind reconciliation note for ops gate #${esc(d.id)}" placeholder="Live verification / reconciliation note…">\n${esc(draft)}</textarea>
          <div class="dacts">
            ${recoveryUnlocked
              ? `<button class="btn sm z-cmd-btn ok" data-dec-act="approved" data-ops-action="complete"${recAttr} data-id="${esc(d.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>Reconcile &amp; Mark Done</button>
                 <button class="btn sm z-cmd-btn" data-dec-act="discussing" data-ops-action="discuss"${recAttr} data-id="${esc(d.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>Release Claim &amp; Discuss</button>
                 <button class="btn sm z-cmd-btn bad" data-dec-act="rejected" data-ops-action="skip"${recAttr} data-id="${esc(d.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>Release Claim &amp; Skip</button>`
              : `<button class="btn sm z-cmd-btn ok" data-ops-exec-locked="1" disabled title="${esc(execMsg)}">I ran it (Done)</button>
                 <button class="btn sm z-cmd-btn" data-ops-exec-locked="1" disabled title="${esc(execMsg)}">Revoke &amp; Discuss</button>
                 <button class="btn sm z-cmd-btn bad" data-ops-exec-locked="1" disabled title="${esc(execMsg)}">Defer / Skip</button>`}
          </div>
        </div>`;
      }
      return `<div class="z-evo-foot z-ops-foot">
        ${locked ? `<div class="z-evo-sel-bar">
          <span>${esc(lockTip)}</span>
          <button class="btn sm z-cmd-btn warn" data-evo-ack-ops="1">I've reviewed the updated runbook</button>
        </div>` : ''}
        <textarea data-dec-input="${esc(d.id)}" aria-label="Overmind reply to ops gate #${esc(d.id)}" placeholder="${isAuth ? 'Optional note if completing manually or revoking authorization… (⌘/Ctrl+Enter to Discuss)' : 'Verification output, conditions, or follow-up question… (⌘/Ctrl+Enter to Discuss)'}">\n${esc(draft)}</textarea>
        <div class="dacts">
          ${!isAuth ? (locked
            ? `<button class="btn sm z-cmd-btn primary" data-ops-drawer-locked="1" data-ops-action="authorize" data-id="${esc(d.id)}" disabled title="${esc(lockTip)}">Authorize Overlord to run</button>`
            : `<button class="btn sm z-cmd-btn primary" data-dec-act="approved" data-ops-action="authorize" data-id="${esc(d.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>Authorize Overlord to run</button>`) : ''}
          ${locked
            ? `<button class="btn sm z-cmd-btn" data-ops-drawer-locked="1" data-ops-action="complete" data-id="${esc(d.id)}" disabled title="${esc(lockTip)}">I ran it (Done)</button>`
            : `<button class="btn sm z-cmd-btn" data-dec-act="approved" data-ops-action="complete" data-id="${esc(d.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>I ran it (Done)</button>`}
          <button class="btn sm z-cmd-btn" data-dec-act="discussing" data-ops-action="discuss" data-id="${esc(d.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>${isAuth ? 'Revoke & Discuss' : 'Discuss'}</button>
          <button class="btn sm z-cmd-btn bad" data-dec-act="rejected" data-ops-action="skip" data-id="${esc(d.id)}" data-prop-rev="${esc(propRev)}" data-dec-rev="${esc(decRev)}" data-doc-digest="${esc(docDig)}"${busy}>Defer / Skip</button>
        </div>
      </div>`;
    }
    const approveLabel = selectedOpt ? `Approve Option ${selectedOpt.id}` : 'Approve';
    // Leading newline survives the HTML parser's initial textarea newline strip.
    return `<div class="z-evo-foot">
      ${selectedOpt ? `<div class="z-evo-sel-bar">
        <span>Selected: <b>Option ${esc(selectedOpt.id)}</b>${selectedOpt.title ? ` — ${esc(selectedOpt.title)}` : ''}</span>
        <button class="btn sm" data-evo-opt-clear="1">Clear</button>
      </div>` : ''}
      <textarea data-dec-input="${esc(d.id)}" aria-label="Overmind reply to decision #${esc(d.id)}" placeholder="Feedback, conditions, or follow-up question… (⌘/Ctrl+Enter to send as Discuss)">\n${esc(draft)}</textarea>
      <div class="dacts">
        <button class="btn sm z-cmd-btn primary" data-dec-act="approved" data-id="${esc(d.id)}" data-prop-rev="${esc(propRev)}"${busy}>${esc(approveLabel)}</button>
        <button class="btn sm z-cmd-btn" data-dec-act="discussing" data-id="${esc(d.id)}" data-prop-rev="${esc(propRev)}"${busy}>Discuss</button>
        <button class="btn sm z-cmd-btn" data-dec-act="revised" data-id="${esc(d.id)}" data-prop-rev="${esc(propRev)}"${busy}>Revise</button>
        <button class="btn sm z-cmd-btn bad" data-dec-act="rejected" data-id="${esc(d.id)}" data-prop-rev="${esc(propRev)}"${busy}>Reject</button>
      </div>
    </div>`;
  }

  function isOlderThanLocal(id, dec) {
    if (!dec) return false;
    const key = String(id);
    const sel = selectedOpts[key];
    if (sel && sel.proposalRev != null && dec.proposal_rev != null && Number(dec.proposal_rev) < Number(sel.proposalRev)) {
      return true;
    }
    const dr = draftRevs[key];
    if (dr && dr.revision != null && dec.revision != null && Number(dec.revision) < dr.revision) {
      return true;
    }
    return false;
  }

  function open(id, host, opts) {
    const o = opts || {};
    const { esc } = host;
    const rawCached = findCached(id, typeof host.getHiveData === 'function' ? host.getHiveData() : null);
    const cached = isOlderThanLocal(id, rawCached) ? null : rawCached;

    host.openDrawerHtml(
      `<div class="dhead z-evo-head"><span class="title">Decision #${esc(id)}</span>
        <button class="x" data-act="close" aria-label="Close Evolution Chamber">×</button></div>
      <div class="z-evo-shell">
        <div class="z-evo-notice" role="status"></div>
        <div class="z-evo-body"></div>
        <div class="z-evo-foot-wrap"></div>
      </div>`,
      { wide: true, evo: true, onClose: close }
    );

    const session = {
      id: String(id),
      host,
      dec: cached,
      controller: new AbortController(),
      docController: null,
      docState: null,
      opsReviewRequired: null,
      recoveryUnlocked: false,
      railOpen: false,
      lastMainSig: '',
      lastFootSig: '',
      lastHeadSig: '',
    };
    active = session;

    const drawer = host.$('drawer');
    const headEl = drawer.querySelector('.z-evo-head');
    const noticeEl = drawer.querySelector('.z-evo-notice');
    const bodyEl = drawer.querySelector('.z-evo-body');
    const footEl = drawer.querySelector('.z-evo-foot-wrap');

    function captureDraft() {
      const ta = footEl.querySelector('[data-dec-input]');
      if (ta) {
        drafts[session.id] = ta.value;
        if (ta.value) recordDraftRev(session.id, session.dec);
      }
    }

    function render(force) {
      if (active !== session || !session.dec) return;
      const d = session.dec;
      const sel = getSelection(session.id, d);
      const selId = sel ? sel.id : '';

      const head = headerHtml(d, host);
      if (force || head !== session.lastHeadSig) {
        const hadHeadFocus = Boolean(headEl && document.activeElement && headEl.contains && headEl.contains(document.activeElement));
        headEl.innerHTML = head;
        session.lastHeadSig = head;
        if (hadHeadFocus) {
          const closeBtn = headEl.querySelector && headEl.querySelector('[data-act="close"]');
          if (closeBtn && typeof closeBtn.focus === 'function') closeBtn.focus({ preventScroll: true });
        }
      }

      const gridScroll = bodyEl.querySelector('.z-evo-grid')?.scrollTop || 0;
      const mainScroll = bodyEl.querySelector('.z-evo-main')?.scrollTop || 0;
      const docScroll = bodyEl.querySelector('.z-evo-doc-scroll')?.scrollTop || 0;
      const railScroll = bodyEl.querySelector('.z-evo-rail')?.scrollTop || 0;
      const openDetails = new Set();
      bodyEl.querySelectorAll('.z-evo-opt-more').forEach((el, i) => { if (el.open) openDetails.add(i); });

      const right = session.docState ? docPaneHtml(d, session.docState, host) : railHtml(d, host, session.railOpen);
      const grid = `<div class="z-evo-grid${session.docState ? ' doc-open' : ''}">${mainColumnHtml(d, host, selId)}${right}</div>`;
      if (force || grid !== session.lastMainSig) {
        bodyEl.innerHTML = grid;
        session.lastMainSig = grid;
        const g = bodyEl.querySelector('.z-evo-grid');
        const m = bodyEl.querySelector('.z-evo-main');
        const ds = bodyEl.querySelector('.z-evo-doc-scroll');
        const rl = bodyEl.querySelector('.z-evo-rail');
        if (g && gridScroll) g.scrollTop = gridScroll;
        if (m && mainScroll) m.scrollTop = mainScroll;
        if (ds && docScroll) ds.scrollTop = docScroll;
        if (rl && railScroll) rl.scrollTop = railScroll;
        bodyEl.querySelectorAll('.z-evo-opt-more').forEach((el, i) => { if (openDetails.has(i)) el.open = true; });
      }

      const taPrev = footEl.querySelector('[data-dec-input]');
      const hadFocus = Boolean(taPrev && document.activeElement === taPrev);
      const selRange = hadFocus ? [taPrev.selectionStart, taPrev.selectionEnd, taPrev.selectionDirection] : null;
      if (taPrev) drafts[session.id] = taPrev.value;

      const footSig = JSON.stringify([d.kind, d.status, d.ops_state, d.authorized_seq || 0, d.verified_auth_seq || 0, d.decided_at, d.revision, d.proposal_rev, d.doc_digest || '', session.opsReviewRequired ? session.opsReviewRequired.reason : '', Boolean(session.recoveryUnlocked), selId, typeof host.isDecisionPending === 'function' && host.isDecisionPending(d.id)]);
      if (force || footSig !== session.lastFootSig) {
        footEl.innerHTML = footerHtml(d, host, sel, session.opsReviewRequired, session.recoveryUnlocked);
        session.lastFootSig = footSig;
        if (hadFocus) {
          const taNext = footEl.querySelector('[data-dec-input]');
          if (taNext) {
            taNext.focus({ preventScroll: true });
            if (selRange && typeof taNext.setSelectionRange === 'function') {
              taNext.setSelectionRange(selRange[0], selRange[1], selRange[2] || 'none');
            }
          }
        }
      }
    }

    let pendingDocIdx = (o.docIdx !== undefined && o.docIdx !== null) ? Number(o.docIdx) : null;
    let pendingFocusReply = Boolean(o.focusReply);

    function docIdentity(meta) {
      return meta ? `${meta.doc_id || ''}\0${meta.display_path || ''}\0${meta.label || ''}` : '';
    }

    const rawDocMeta = pendingDocIdx !== null && rawCached
      ? ((rawCached.lineage || {}).docs || []).find(x => Number(x.idx) === pendingDocIdx) : null;
    const pendingDocExpectedId = rawDocMeta ? docIdentity(rawDocMeta) : null;

    function clearDocView() {
      if (session.docController) {
        session.docController.abort();
        session.docController = null;
      }
      session.docState = null;
    }

    async function loadDoc(idx) {
      if (active !== session || !session.dec) return false;
      const docs = ((session.dec.lineage || {}).docs || []);
      const meta = docs.find(x => Number(x.idx) === Number(idx));
      if (!meta || !meta.readable) return false;
      if (session.docController) session.docController.abort();
      const ctrl = new AbortController();
      session.docController = ctrl;
      const expectedIdentity = docIdentity(meta);
      session.docState = {
        idx: Number(idx), label: meta.label, displayPath: meta.display_path,
        docIdentity: expectedIdentity, loading: true, error: '', data: null,
      };
      render(true);
      try {
        const resp = await fetch(`/api/decision/doc?id=${encodeURIComponent(session.id)}&idx=${encodeURIComponent(idx)}`, {
          cache: 'no-store', signal: ctrl.signal,
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.error || resp.statusText || ('HTTP ' + resp.status));
        }
        const payload = await resp.json();
        if (active !== session || session.docController !== ctrl || !session.docState
            || session.docState.idx !== Number(idx) || session.docState.docIdentity !== expectedIdentity) return true;
        if (String(payload.decision_id) !== session.id || Number(payload.idx) !== Number(idx)
            || docIdentity(payload) !== expectedIdentity) {
          clearDocView();
          noticeEl.innerHTML = '<div class="z-evo-trunc">Source document list changed while loading — refreshing decision context.</div>';
          render(true);
          refreshDecisionDetail();
          return true;
        }
        session.docState = {
          idx: Number(idx), label: payload.label, displayPath: payload.display_path,
          docIdentity: expectedIdentity, loading: false, error: '', data: payload,
        };
        render(true);
      } catch (e) {
        if (e && e.name === 'AbortError') return true;
        if (active !== session || session.docController !== ctrl || !session.docState
            || session.docState.idx !== Number(idx) || session.docState.docIdentity !== expectedIdentity) return true;
        session.docState = {
          idx: Number(idx), label: meta.label, displayPath: meta.display_path,
          docIdentity: expectedIdentity, loading: false, error: e.message || 'Failed to load document', data: null,
        };
        render(true);
      }
      return true;
    }

    session.render = render;
    session.loadDoc = loadDoc;

    const sigOpt = { signal: session.controller.signal };
    drawer.addEventListener('input', ev => {
      if (active !== session) return;
      if (ev.target && ev.target.dataset && ev.target.dataset.decInput === session.id) {
        drafts[session.id] = ev.target.value;
        recordDraftRev(session.id, session.dec);
      }
    }, sigOpt);

    drawer.addEventListener('click', ev => {
      if (active !== session) return;
      // Narrow layout: remember the Sources disclosure across live re-renders (click precedes the toggle).
      const railSum = ev.target.closest('summary');
      const rail = railSum && typeof railSum.closest === 'function' ? railSum.closest('.z-evo-rail') : null;
      if (rail && railSum.parentElement === rail) {
        session.railOpen = !rail.open;
        return;
      }
      const jump = ev.target.closest('[data-evo-jump]');
      if (jump) {
        ev.preventDefault();
        const sec = bodyEl.querySelector(`[data-evo-sec="${jump.dataset.evoJump === 'verify' ? 'verify' : 'opts'}"]`);
        if (sec && typeof sec.scrollIntoView === 'function') sec.scrollIntoView({ block: 'start' });
        return;
      }
      const docBtn = ev.target.closest('[data-evo-doc]');
      if (docBtn) {
        ev.preventDefault();
        pendingDocIdx = null;
        loadDoc(Number(docBtn.dataset.evoDoc));
        return;
      }
      if (ev.target.closest('[data-evo-doc-close]')) {
        ev.preventDefault();
        pendingDocIdx = null;
        clearDocView();
        render(true);
        return;
      }
      if (ev.target.closest('[data-evo-unlock-recovery]')) {
        ev.preventDefault();
        session.recoveryUnlocked = true;
        render(true);
        return;
      }
      if (ev.target.closest('[data-evo-ack-ops]')) {
        ev.preventDefault();
        session.opsReviewRequired = null;
        noticeEl.innerHTML = '';
        if (session.dec && session.dec.kind === 'ops' && HiveUI.panels && typeof HiveUI.panels.markOpsReviewed === 'function') {
          HiveUI.panels.markOpsReviewed(session.dec.id, session.dec.proposal_rev, session.dec.doc_digest || '');
          const hd = typeof host.getHiveData === 'function' ? host.getHiveData() : null;
          if (hd && typeof HiveUI.panels.renderHive === 'function') {
            HiveUI.panels.renderHive(hd, typeof host.getQuery === 'function' ? host.getQuery() : '', host);
          }
        }
        render(true);
        return;
      }
      if (ev.target.closest('[data-evo-opt-clear]')) {
        ev.preventDefault();
        delete selectedOpts[session.id];
        captureDraft();
        render(true);
        return;
      }
      const optCard = ev.target.closest('[data-evo-opt]');
      if (optCard && !ev.target.closest('summary, a, button')) {
        const oid = optCard.dataset.evoOpt;
        const otitle = optCard.dataset.evoOptTitle || '';
        const propRev = Number((session.dec && session.dec.proposal_rev) || 1);
        if (selectedOpts[session.id] && selectedOpts[session.id].id === oid) {
          delete selectedOpts[session.id];
        } else {
          selectedOpts[session.id] = { id: oid, title: otitle, proposalRev: propRev };
          recordDraftRev(session.id, session.dec);
        }
        captureDraft();
        render(true);
      }
    }, sigOpt);

    drawer.addEventListener('keydown', ev => {
      if (active !== session) return;
      if ((ev.key !== 'Enter' && ev.key !== ' ') || ev.metaKey || ev.ctrlKey || ev.altKey) return;
      const optCard = ev.target && ev.target.matches && ev.target.matches('[data-evo-opt]') ? ev.target : null;
      if (!optCard) return;
      ev.preventDefault();
      optCard.click();
    }, sigOpt);

    let detailSettled = false;
    function consumePendingActions(finalAttempt) {
      if (active !== session || !session.dec) return;
      if (pendingDocIdx !== null && !session.docState) {
        const idxToLoad = pendingDocIdx;
        const docs = ((session.dec.lineage || {}).docs || []);
        const meta = docs.find(x => Number(x.idx) === idxToLoad);
        const idMatches = Boolean(meta && (!pendingDocExpectedId || docIdentity(meta) === pendingDocExpectedId));
        if (meta && meta.readable && idMatches) {
          pendingDocIdx = null;
          loadDoc(idxToLoad);
        } else if (finalAttempt) {
          pendingDocIdx = null;
        }
      }
      if (pendingFocusReply) {
        const ta = footEl.querySelector('[data-dec-input]');
        if (ta) {
          ta.focus();
          pendingFocusReply = false;
        } else if (finalAttempt) {
          pendingFocusReply = false;
        }
      }
    }

    function applyDecision(incoming, force, conflictMsg, opts) {
      if (active !== session || !incoming) return false;
      if (!isNewerOrEqual(incoming, session.dec)) return false;
      if (isOlderThanLocal(session.id, incoming)) return false;
      const o = opts || {};
      const hadDec = Boolean(session.dec);
      if (!hadDec) noticeEl.innerHTML = '';
      const prevProp = session.dec ? Number(session.dec.proposal_rev || 1) : Number(incoming.proposal_rev || 1);
      const nextProp = Number(incoming.proposal_rev || 1);
      const revised = Boolean(session.dec && nextProp > prevProp && !o.fromOwnAction);
      const prevDocDig = session.dec ? String(session.dec.doc_digest || '') : String(incoming.doc_digest || '');
      const nextDocDig = String(incoming.doc_digest || '');
      const docChanged = Boolean(session.dec && incoming.kind === 'ops' && nextDocDig !== prevDocDig);
      let docInvalidated = false;
      if (session.docState) {
        const nextDocs = ((incoming.lineage || {}).docs || []);
        const nextMeta = nextDocs.find(x => Number(x.idx) === Number(session.docState.idx));
        if (revised || docChanged || !nextMeta || !nextMeta.readable || docIdentity(nextMeta) !== session.docState.docIdentity) {
          clearDocView();
          docInvalidated = true;
        }
      }
      const resolved = !isGateOpen(incoming);
      if (resolved || !isOpsExecuting(incoming) || revised || docChanged) {
        session.recoveryUnlocked = false;
      }
      if (resolved) {
        session.opsReviewRequired = null;
      } else if (incoming.kind === 'ops' && (revised || docChanged || o.fromConflict)) {
        session.opsReviewRequired = {
          propRev: nextProp,
          docDigest: nextDocDig,
          reason: docChanged && !revised ? 'doc' : 'rev',
        };
      }
      const curSel = selectedOpts[session.id];
      const selOutdated = Boolean(curSel && curSel.proposalRev != null && nextProp > Number(curSel.proposalRev));
      if (resolved || selOutdated) delete selectedOpts[session.id];
      if ((revised && (!curSel || selOutdated)) || docChanged || (!resolved && selOutdated)) {
        const defMsg = incoming.kind === 'ops'
          ? (docChanged && !revised
            ? 'Linked runbook document changed on disk — review updated runbook before authorizing or marking Done.'
            : `Runbook revised (rev ${nextProp}) — re-review commands before authorizing or marking Done.`)
          : `Proposal revised (rev ${nextProp}) — re-review options before approving.`;
        noticeEl.innerHTML = `<div class="z-evo-trunc">${esc(conflictMsg || defMsg)}</div>`;
      } else if (conflictMsg) {
        noticeEl.innerHTML = `<div class="z-evo-trunc">${esc(conflictMsg)}</div>`;
      } else if (!resolved && incoming.kind === 'ops' && incoming.doc_drifted) {
        noticeEl.innerHTML = '<div class="z-evo-trunc">Linked runbook document changed on disk since this gate was stored — review updated document before authorizing or marking Done.</div>';
      }
      session.dec = incoming;
      render(Boolean(force || revised || docChanged || selOutdated || docInvalidated));
      consumePendingActions(detailSettled);
      return true;
    }

    session.applyDecision = applyDecision;

    if (cached) {
      render(true);
      consumePendingActions(false);
    } else {
      noticeEl.innerHTML = '<div class="wait"><span class="pulse"></span>Loading decision…</div>';
    }

    function refreshDecisionDetail() {
      return fetch('/api/decision?id=' + encodeURIComponent(id), {
        cache: 'no-store', signal: session.controller.signal,
      }).then(async resp => {
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.error || resp.statusText || ('HTTP ' + resp.status));
        }
        const fresh = await resp.json();
        if (active !== session) return;
        if (!isNewerOrEqual(fresh, session.dec)) return;
        const prevHad = Boolean(session.dec);
        const prevProp = prevHad ? Number(session.dec.proposal_rev || 1) : null;
        const prevDig = prevHad ? String(session.dec.doc_digest || '') : null;
        const changedWhileOpening = Boolean(
          prevHad && fresh.kind === 'ops'
          && (Number(fresh.proposal_rev || 1) > prevProp || String(fresh.doc_digest || '') !== prevDig)
        );
        applyDecision(fresh, true);
        if (!changedWhileOpening && !session.opsReviewRequired && fresh && fresh.kind === 'ops' && HiveUI.panels && typeof HiveUI.panels.markOpsReviewed === 'function') {
          HiveUI.panels.markOpsReviewed(fresh.id, fresh.proposal_rev, fresh.doc_digest || '');
          const hd = typeof host.getHiveData === 'function' ? host.getHiveData() : null;
          if (hd && typeof HiveUI.panels.renderHive === 'function') {
            HiveUI.panels.renderHive(hd, typeof host.getQuery === 'function' ? host.getQuery() : '', host);
          }
        }
      }).catch(e => {
        if (e && e.name === 'AbortError') return;
        if (active === session) noticeEl.innerHTML = `<div class="txt why">${esc(e.message || 'Failed to load decision')}</div>`;
      });
    }

    return refreshDecisionDetail().finally(() => {
      detailSettled = true;
      consumePendingActions(true);
    });
  }

  function sync(hiveData) {
    if (!active) return;
    const found = findCached(active.id, hiveData);
    if (!found) return;
    active.applyDecision(found, false, '', { fromSync: true });
  }

  function onConflict(id, freshDec, code) {
    if (!active || active.id !== String(id) || !freshDec) return;
    const isOps = freshDec.kind === 'ops';
    const curState = isOps ? (freshDec.ops_state || freshDec.status) : freshDec.status;
    const msg = code === 'already_resolved'
      ? `${isOps ? 'Ops gate' : 'Decision'} already ${curState || 'resolved'} in another tab — showing the latest state.`
      : code === 'execution_in_progress'
        ? 'Overlord has claimed execution of this gate — wait for ops_gate_complete or unlock explicit execution recovery below.'
        : `${isOps ? 'Runbook' : 'Proposal'} changed (rev ${freshDec.proposal_rev || '?'}) while open — review the updated details before replying.`;
    active.applyDecision(freshDec, true, msg, { fromConflict: code === 'revision_mismatch' });
  }

  function onDecided(id, saved, status) {
    if (!active || active.id !== String(id)) return;
    const merged = Object.assign({}, active.dec || {}, saved || {});
    if (!merged.status && status) merged.status = status;
    const staysOpen = merged.status === 'discussing' || isGateOpen(merged);
    if (staysOpen) {
      if (saved && saved.id) active.applyDecision(merged, true, '', { fromOwnAction: true });
      if (!active.opsReviewRequired && merged.kind === 'ops' && HiveUI.panels && typeof HiveUI.panels.markOpsReviewed === 'function') {
        HiveUI.panels.markOpsReviewed(merged.id, merged.proposal_rev, merged.doc_digest || '');
      }
      const drawer = active.host.$('drawer');
      const main = drawer && drawer.querySelector('.z-evo-main');
      if (main) main.scrollTop = merged.kind === 'ops' && merged.ops_state === 'authorized' ? 0 : main.scrollHeight;
      return;
    }
    if (active.host && typeof active.host.closeDrawer === 'function') active.host.closeDrawer();
  }

  HiveUI.evolution = {
    open, close, sync, onDecided, onConflict, clearDraft, pruneDrafts,
    selectedReply, isOpenFor, currentProposalRev, activeDecision, activeOpenDecision, keepActiveOpen, parseOptions,
  };
})();
