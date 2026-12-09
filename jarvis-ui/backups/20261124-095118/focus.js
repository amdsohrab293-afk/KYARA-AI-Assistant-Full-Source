(function () {
  const body = document.body;
  const focusEl = document.getElementById('focus');
  const scrollEl = document.getElementById('focusScroll');
  const threadEl = document.getElementById('focusThread');
  const latestBtn = document.getElementById('focusLatest');
  const askForm = document.getElementById('focusAsk');
  const sayEl = document.getElementById('focusSay');
  const toastEl = document.getElementById('modeToast');

  const MODE_KEY = 'kyara.mode.v1';
  const FOLLOW_GAP = 90;

  let mode = 'normal';
  let follow = true;
  let autoScrolling = false;
  let toastTimer = 0;
  let streamMsg = null;
  let streamBuf = '';
  let streamRaf = 0;
  let pendingRender = false;

  function esc(s) {
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function inline(s) {
    let t = esc(s);
    t = t.replace(/`([^`]+)`/g, '<code>$1</code>');
    t = t.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    t = t.replace(/(^|[\s(])\*([^*\n]+)\*/g, '$1<em>$2</em>');
    t = t.replace(/(^|[\s(])_([^_\n]+)_/g, '$1<em>$2</em>');
    t = t.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    return t;
  }

  function renderMarkdown(src) {
    const lines = String(src || '').replace(/\r\n/g, '\n').split('\n');
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      if (/^\s*```/.test(line)) {
        const lang = line.replace(/^\s*```/, '').trim();
        const buf = [];
        i++;
        while (i < lines.length && !/^\s*```/.test(lines[i])) { buf.push(lines[i]); i++; }
        i++;
        out.push('<pre><code' + (lang ? ' data-lang="' + esc(lang) + '"' : '') + '>' + esc(buf.join('\n')) + '</code></pre>');
        continue;
      }

      if (/^\s*$/.test(line)) { i++; continue; }

      const h = line.match(/^(#{1,6})\s+(.*)$/);
      if (h) {
        const lvl = Math.min(4, h[1].length);
        out.push('<h' + lvl + '>' + inline(h[2].trim()) + '</h' + lvl + '>');
        i++;
        continue;
      }

      if (/^\s*([-*_])\s*\1\s*\1[\s\S]*$/.test(line) && line.replace(/[\s\-*_]/g, '') === '') {
        out.push('<hr>');
        i++;
        continue;
      }

      if (/^\s*>\s?/.test(line)) {
        const buf = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          buf.push(lines[i].replace(/^\s*>\s?/, ''));
          i++;
        }
        out.push('<blockquote>' + inline(buf.join(' ')) + '</blockquote>');
        continue;
      }

      if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
        const head = line.trim().replace(/^\||\|$/g, '').split('|').map(function (c) { return c.trim(); });
        i += 2;
        const rows = [];
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
          rows.push(lines[i].trim().replace(/^\||\|$/g, '').split('|').map(function (c) { return c.trim(); }));
          i++;
        }
        let tbl = '<table><thead><tr>';
        for (const c of head) tbl += '<th>' + inline(c) + '</th>';
        tbl += '</tr></thead><tbody>';
        for (const r of rows) {
          tbl += '<tr>';
          for (let k = 0; k < head.length; k++) tbl += '<td>' + inline(r[k] === undefined ? '' : r[k]) + '</td>';
          tbl += '</tr>';
        }
        tbl += '</tbody></table>';
        out.push(tbl);
        continue;
      }

      if (/^\s*([-*+]|\d+[.)])\s+/.test(line)) {
        const ordered = /^\s*\d+[.)]\s+/.test(line);
        const items = [];
        while (i < lines.length && /^\s*([-*+]|\d+[.)])\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*([-*+]|\d+[.)])\s+/, ''));
          i++;
        }
        const tag = ordered ? 'ol' : 'ul';
        out.push('<' + tag + '>' + items.map(function (t) { return '<li>' + inline(t) + '</li>'; }).join('') + '</' + tag + '>');
        continue;
      }

      const para = [];
      while (i < lines.length && !/^\s*$/.test(lines[i]) && !/^\s*(#{1,6}\s|```|>|\||([-*+]|\d+[.)])\s)/.test(lines[i])) {
        para.push(lines[i]);
        i++;
      }
      if (!para.length) { i++; continue; }
      out.push('<p>' + inline(para.join(' ')) + '</p>');
    }

    return out.join('');
  }

  function nearBottom() {
    return scrollEl.scrollHeight - scrollEl.scrollTop - scrollEl.clientHeight <= FOLLOW_GAP;
  }

  function toBottom() {
    autoScrolling = true;
    scrollEl.scrollTop = scrollEl.scrollHeight;
    requestAnimationFrame(function () { autoScrolling = false; });
  }

  function syncLatest() {
    const show = !follow && !nearBottom();
    latestBtn.classList.toggle('show', show);
  }

  function afterGrow() {
    if (follow) toBottom();
    syncLatest();
  }

  function makeMsg(who, cls) {
    const wrap = document.createElement('article');
    wrap.className = 'fMsg ' + cls;
    const label = document.createElement('div');
    label.className = 'fWho';
    label.textContent = who;
    const bodyEl = document.createElement('div');
    bodyEl.className = 'fBody';
    wrap.appendChild(label);
    wrap.appendChild(bodyEl);
    threadEl.appendChild(wrap);
    return { wrap: wrap, body: bodyEl };
  }

  function addUser(text) {
    const m = makeMsg('you', 'user');
    m.body.textContent = text;
    afterGrow();
    return m;
  }

  function addKyara() {
    const m = makeMsg('kyara', 'kyara');
    m.body.innerHTML = '<span class="fThinking"><i></i><i></i><i></i></span>';
    afterGrow();
    return m;
  }

  function paintStream() {
    if (!streamMsg) return;
    streamMsg.body.textContent = streamBuf;
    streamMsg.body.style.whiteSpace = 'pre-wrap';
    if (follow) toBottom();
    syncLatest();
  }

  function scheduleStream() {
    if (pendingRender) return;
    pendingRender = true;
    streamRaf = requestAnimationFrame(function () {
      pendingRender = false;
      paintStream();
    });
  }

  function finishStream(finalText) {
    if (!streamMsg) return;
    const text = finalText || streamBuf;
    streamMsg.body.style.whiteSpace = '';
    streamMsg.body.innerHTML = renderMarkdown(text);
    streamMsg = null;
    streamBuf = '';
    afterGrow();
  }

  function failStream(detail) {
    if (!streamMsg) {
      streamMsg = addKyara();
    }
    streamMsg.body.style.whiteSpace = '';
    streamMsg.body.innerHTML = '<span class="fErr">' + esc(detail || 'request failed') + '</span>';
    streamMsg = null;
    streamBuf = '';
    afterGrow();
  }

  window.kyaraStream = {
    user: function (p) {
      if (!p || !p.text) return;
      addUser(p.text);
    },
    delta: function (p) {
      if (!p || !p.text) return;
      if (!streamMsg) streamMsg = addKyara();
      streamBuf += p.text;
      scheduleStream();
    },
    done: function (p) {
      finishStream(p && p.text ? p.text : '');
    },
    error: function (p) {
      failStream(p && p.text ? p.text : 'request failed');
    }
  };

  function setMode(next, announce) {
    mode = next === 'focus' ? 'focus' : 'normal';
    body.dataset.mode = mode;
    focusEl.setAttribute('aria-hidden', mode === 'focus' ? 'false' : 'true');
    try { localStorage.setItem(MODE_KEY, mode); } catch (e) { /* ignore */ }
    if (mode === 'focus') {
      follow = true;
      requestAnimationFrame(function () {
        toBottom();
        syncLatest();
      });
    }
    if (announce) showToast(mode === 'focus' ? 'focus mode enabled' : 'normal mode enabled');
  }

  function showToast(text) {
    toastEl.textContent = text;
    toastEl.classList.add('show');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.classList.remove('show'); }, 1600);
  }

  function toggleMode() {
    setMode(mode === 'focus' ? 'normal' : 'focus', true);
  }

  window.addEventListener('keydown', function (e) {
    if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (e.code !== 'KeyZ' && e.key !== 'z' && e.key !== 'Z') return;
    e.preventDefault();
    e.stopPropagation();
    toggleMode();
  }, true);

  scrollEl.addEventListener('scroll', function () {
    if (autoScrolling) return;
    follow = nearBottom();
    syncLatest();
  }, { passive: true });

  latestBtn.addEventListener('click', function () {
    follow = true;
    toBottom();
    syncLatest();
  });

  function autosize() {
    sayEl.style.height = 'auto';
    sayEl.style.height = Math.min(168, sayEl.scrollHeight) + 'px';
  }

  sayEl.addEventListener('input', autosize);

  sayEl.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      askForm.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
    }
  });

  askForm.addEventListener('submit', function (e) {
    e.preventDefault();
    const text = sayEl.value.trim();
    if (!text) return;
    if (!window.kyara || !window.kyara.ask) return;
    sayEl.value = '';
    autosize();
    if (researchOn) {
      if (researchBusy) return;
      addUser(text);
      runResearch(text, lastReportId);
      return;
    }
    follow = true;
    window.kyara.ask(text);
  });

  let researchOn = false;
  let researchBusy = false;
  let lastReportId = null;
  const researchBtn = document.getElementById('focusResearch');
  const STAGE_LABEL = {
    plan: 'Planning…',
    search: 'Searching…',
    read: 'Reading sources…',
    verify: 'Cross-checking…',
    write: 'Writing report…',
  };

  function researchMsg(kind, html) {
    const wrap = document.createElement('div');
    wrap.className = 'fMsg f-' + kind;
    wrap.innerHTML = html;
    threadEl.appendChild(wrap);
    follow = true;
    toBottom();
    return wrap;
  }

  async function runResearch(question, reportId) {
    if (!researchBtn || researchBusy) return;
    researchBusy = true;
    researchBtn.classList.add('busy');
    const stageEl = researchMsg('stage', '<em>research: Planning…</em>');
    let msgEl = null, text = '';
    const setStage = function (name) {
      stageEl.innerHTML = '<em>research: ' + name + '</em>';
      toBottom();
    };
    try {
      const res = await fetch('/api/research', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: question, mode: reportId ? 'followup' : 'deep', report_id: reportId || null })
      });
      if (!res.ok || !res.body) throw new Error('research ' + res.status);
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const r = await reader.read();
        if (r.done) break;
        buf += dec.decode(r.value, { stream: true });
        let idx;
        while ((idx = buf.indexOf('\n\n')) >= 0) {
          const frame = buf.slice(0, idx); buf = buf.slice(idx + 2);
          const ev = /^event: (.*)$/m.exec(frame);
          const data = /^data: (.*)$/m.exec(frame);
          if (!ev || !data) continue;
          let payload;
          try { payload = JSON.parse(data[1]); } catch (_e) { continue; }
          if (ev[1] === 'delta') {
            if (!msgEl) {
              stageEl.remove();
              msgEl = researchMsg('report', '');
            }
            text += payload.detail || payload.text || '';
            msgEl.innerHTML = window.kyaraFocus.render(text);
            toBottom();
          } else if (ev[1] === 'error') {
            researchMsg('stage', '<em class="f-err">' + payload.error + '</em>');
          } else if (ev[1] === 'report') {
            lastReportId = payload.report_id || lastReportId;
            if (!msgEl && payload.report) {
              stageEl.remove();
              msgEl = researchMsg('report', '');
              text = payload.report;
              msgEl.innerHTML = window.kyaraFocus.render(text);
            }
            const srcs = (payload.sources || []).map(function (s) {
              return '[' + s.n + '] <a href="' + s.url + '" target="_blank" rel="noopener">' + s.domain + '</a>' + (s.verified ? ' ✓' : '');
            }).join('<br>');
            researchMsg('sources', '<small>' + srcs + ' — <a href="#" class="f-new">new research</a></small>');
          } else if (STAGE_LABEL[ev[1]]) {
            setStage(STAGE_LABEL[ev[1]]);
          } else if (ev[1] === 'done') {
            stageEl.remove();
          }
        }
      }
    } catch (err) {
      stageEl.remove();
      researchMsg('stage', '<em class="f-err">research failed: ' + err.message + '</em>');
    } finally {
      researchBusy = false;
      researchBtn.classList.remove('busy');
      researchBtn.classList.toggle('on', researchOn);
    }
  }

  if (researchBtn) {
    researchBtn.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      researchOn = !researchOn;
      if (!researchOn) researchBusy = false;
      researchBtn.classList.toggle('on', researchOn);
      researchBtn.title = researchOn ? 'deep research ON — messages run /api/research' : 'deep research off';
    });
  }

  threadEl.addEventListener('click', function (e) {
    const link = e.target.closest && e.target.closest('.f-new');
    if (!link) return;
    e.preventDefault();
    lastReportId = null;
    researchMsg('stage', '<em>new research will start from scratch</em>');
  });

  window.kyaraFocus = {
    get mode() { return mode; },
    get follow() { return follow; },
    get count() { return threadEl.querySelectorAll('.fMsg').length; },
    get streaming() { return !!streamMsg; },
    setMode: setMode,
    toggle: toggleMode,
    toBottom: function () { follow = true; toBottom(); syncLatest(); },
    latestShown: function () { return latestBtn.classList.contains('show'); },
    render: renderMarkdown,
    appendTest: function (lines) {
      const m = makeMsg('kyara', 'kyara');
      const parts = [];
      for (let i = 0; i < lines; i++) parts.push('Line ' + (i + 1) + ' of the long research response with some sample content to exercise scrolling.');
      m.body.innerHTML = renderMarkdown(parts.join('\n\n'));
      afterGrow();
      return threadEl.querySelectorAll('.fMsg').length;
    }
  };

  let saved = 'normal';
  try { saved = localStorage.getItem(MODE_KEY) || 'normal'; } catch (e) { saved = 'normal'; }
  setMode(saved === 'focus' ? 'focus' : 'normal', false);
  autosize();
})();
