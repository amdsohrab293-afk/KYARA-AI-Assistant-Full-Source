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
  let toastTimer = 0;
  let streamMsg = null;
  let streamBuf = '';
  let pendingRender = false;
  let streamRaf = 0;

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
    if (!streamMsg) streamMsg = makeMsg('kyara', 'kyara');
    streamMsg.body.style.whiteSpace = '';
    streamMsg.body.innerHTML = '<em class="f-err">' + esc(detail || 'request failed') + '</em>';
    streamMsg = null;
    streamBuf = '';
    afterGrow();
  }

  function flushStream() {
    if (streamRaf) { cancelAnimationFrame(streamRaf); streamRaf = 0; }
    pendingRender = false;
    if (streamMsg) finishStream(streamBuf);
  }

  window.kyaraStream = {
    user: function (p) {
      if (!p || !p.text) return;
      addUser(p.text);
    },
    delta: function (p) {
      if (!p || !p.text) return;
      if (!streamMsg) streamMsg = makeMsg('kyara', 'kyara');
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

  let programmaticUntil = 0;

  function prefersReduced() {
    try { return window.matchMedia('(prefers-reduced-motion: reduce)').matches; } catch (e) { return false; }
  }

  function toBottom(smooth) {
    const reduced = prefersReduced();
    if (smooth && !reduced) {
      programmaticUntil = performance.now() + 900;
      scrollEl.scrollTo({ top: scrollEl.scrollHeight, behavior: 'smooth' });
    } else {
      scrollEl.scrollTop = scrollEl.scrollHeight;
    }
  }

  function nearBottom() {
    return scrollEl.scrollHeight - scrollEl.scrollTop - scrollEl.clientHeight <= FOLLOW_GAP;
  }

  scrollEl.addEventListener('scroll', function () {
    if (performance.now() < programmaticUntil) return;
    follow = nearBottom();
    syncLatest();
  }, { passive: true });

  latestBtn.addEventListener('click', function () {
    follow = true;
    toBottom(true);
    syncLatest();
  });

  function setMode(next, announce) {
    mode = next === 'focus' ? 'focus' : 'normal';
    body.dataset.mode = mode;
    focusEl.setAttribute('aria-hidden', mode === 'focus' ? 'false' : 'true');
    // Research is OFF by default every time Focus Mode opens: never inherit a
    // stuck research state from a previous session (user asked explicitly).
    if (mode === 'focus' && researchOn) {
      researchOn = false;
      if (researchBtn) {
        researchBtn.classList.remove('on');
        researchBtn.title = 'deep research off';
      }
    }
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
    if (researchOn) {
      if (researchBusy) {
        toast('Research is still running - message not sent. Try again when it finishes.');
        return;
      }
      sayEl.value = '';
      autosize();
      addUser(text);
      runResearch(text, lastReportId);
      return;
    }
    sayEl.value = '';
    autosize();
    follow = true;
    flushStream();
    window.kyara.ask(text);
  });

  let researchOn = false;
  let researchBusy = false;
  let researchAbort = null;
  let lastReportId = null;
  const researchBtn = document.getElementById('focusResearch');
  const focusAskForm = document.getElementById('focusAsk');
  if (focusAskForm) {
    const mainAsk = document.getElementById('ask');
    if (mainAsk) {
      new MutationObserver(function () {
        focusAskForm.classList.toggle('busy', mainAsk.classList.contains('busy') && mode === 'focus');
      }).observe(mainAsk, { attributes: true, attributeFilter: ['class'] });
    }
  }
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
    researchAbort = new AbortController();
    if (focusAskForm) focusAskForm.classList.add('busy');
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
        signal: researchAbort.signal,
        body: JSON.stringify({ question: question, mode: reportId ? 'followup' : 'deep', report_id: reportId || null, session: (window.kyara && window.kyara.session) || 'kyara-ui' })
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
            msgEl.innerHTML = sanitizeReportHtml(window.kyaraFocus.render(text));
            toBottom();
          } else if (ev[1] === 'error') {
            researchMsg('stage', '<em class="f-err">' + payload.error + '</em>');
          } else if (ev[1] === 'report') {
            lastReportId = payload.report_id || lastReportId;
            if (!msgEl && payload.report) {
              stageEl.remove();
              msgEl = researchMsg('report', '');
              text = payload.report;
              msgEl.innerHTML = sanitizeReportHtml(window.kyaraFocus.render(text));
            }
            if (msgEl) {
              const srcDiv = document.createElement('div');
              srcDiv.className = 'f-report-sources';
              srcDiv.innerHTML = '<hr><strong>Sources</strong><br>' + cleanSourcesHtml(payload.sources) +
                ' <a href="#" class="f-new">new research</a>';
              msgEl.appendChild(srcDiv);
            }
          } else if (STAGE_LABEL[ev[1]]) {
            setStage(STAGE_LABEL[ev[1]]);
          } else if (ev[1] === 'done') {
            stageEl.remove();
          }
        }
      }
    } catch (err) {
      stageEl.remove();
      if (err && err.name === 'AbortError') {
        researchMsg('stage', '<em>research stopped</em>');
      } else {
        researchMsg('stage', '<em class="f-err">research failed: ' + err.message + '</em>');
      }
    } finally {
      researchBusy = false;
      if (focusAskForm) focusAskForm.classList.remove('busy');
      researchBtn.classList.remove('busy');
      researchBtn.classList.toggle('on', researchOn);
    }
  }

  const focusStopBtn = document.getElementById('focusStop');
  if (focusStopBtn) {
    focusStopBtn.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      if (window.kyaraStop) window.kyaraStop();
      else if (researchAbort) { try { researchAbort.abort(); } catch (err2) { /* ignore */ } }
    });
  }

  if (researchBtn) {
    researchBtn.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      researchOn = !researchOn;
      if (!researchOn) {
        if (researchBusy && researchAbort) { try { researchAbort.abort(); } catch (err) { /* ignore */ } }
        researchBusy = false;
      }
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

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function sanitizeReportHtml(html) {
    const tmp = document.createElement('div');
    tmp.innerHTML = html;
    const walker = document.createTreeWalker(tmp, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(function (n) {
      if (/https?:\/\//.test(n.nodeValue)) {
        n.nodeValue = n.nodeValue.replace(/https?:\/\/[^\s)\]>"']+/g, function (u) {
          try { return new URL(u).hostname; } catch (e) { return ''; }
        });
      }
    });
    tmp.querySelectorAll('a').forEach(function (a) {
      const visible = (a.textContent || '').trim();
      if (/^https?:\/\//.test(visible)) {
        try { a.textContent = new URL(a.getAttribute('href') || visible).hostname; } catch (e) { /* keep */ }
      }
    });
    return tmp.innerHTML;
  }

  function cleanSourcesHtml(sources) {
    const seen = {};
    const rows = [];
    (sources || []).forEach(function (s) {
      if (!s || !s.url || seen[s.url]) return;
      seen[s.url] = 1;
      const title = (s.title || '').trim();
      const label = title.length > 1 ? title : s.domain;
      rows.push('[' + s.n + '] <a href="' + escapeHtml(s.url) + '" target="_blank" rel="noopener">' + escapeHtml(label) + ' — ' + escapeHtml(s.domain) + '</a>' + (s.verified ? ' ✓' : ''));
    });
    return rows.join('<br>');
  }

  let autoHandle = null;

  function syncLatest() {
    if (!latestBtn) return;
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

  function beginAuto(kind) {
    setMode('focus', false);
    if (autoHandle) autoHandle.end();
    const keepToggleOn = kind === 'research' && researchOn;
    if (kind === 'research' && researchBtn && !researchOn) {
      researchOn = true;
      researchBtn.classList.add('on');
      researchBtn.title = 'deep research ON — messages run /api/research';
    }
    const m = makeMsg('kyara', 'kyara');
    const textEl = document.createElement('div');
    textEl.className = 'fBodyText';
    m.body.appendChild(textEl);
    const stageEl = document.createElement('div');
    stageEl.className = 'fMsg f-stage';
    stageEl.innerHTML = '<em>' + (kind === 'research' ? 'research: Planning...' : 'thinking...') + '</em>';
    threadEl.appendChild(stageEl);
    follow = true;
    toBottom();
    const h = {
      kind: kind,
      dismissed: false,
      _text: '',
      _raf: 0,
      _flush: function () {
        if (h._raf) { cancelAnimationFrame(h._raf); h._raf = 0; }
        if (h._text) textEl.innerHTML = sanitizeReportHtml(window.kyaraFocus.render(h._text));
      },
      append: function (t) {
        h._text += t;
        if (h._raf) return;
        h._raf = requestAnimationFrame(function () {
          h._raf = 0;
          textEl.innerHTML = sanitizeReportHtml(window.kyaraFocus.render(h._text));
          if (follow) toBottom();
          syncLatest();
        });
      },
      stage: function (ev) {
        const label = STAGE_LABEL[ev] || ev;
        stageEl.innerHTML = '<em>research: ' + escapeHtml(label) + '</em>';
        follow = true;
        toBottom();
      },
      report: function (payload) {
        lastReportId = (payload && payload.report_id) || lastReportId;
        const src = document.createElement('div');
        src.className = 'f-report-sources';
        src.innerHTML = '<hr><strong>Sources</strong><br>' + cleanSourcesHtml(payload && payload.sources) +
          ' <a href="#" class="f-new">new research</a>';
        m.body.appendChild(src);
        follow = true;
        toBottom();
      },
      end: function (err) {
        h._flush();
        stageEl.remove();
        if (err) {
          textEl.innerHTML = '<em class="f-err">' + escapeHtml(err) + '</em>';
        }
        if (autoHandle === h) autoHandle = null;
        if (kind === 'research' && researchBtn && !keepToggleOn && researchOn) {
          researchOn = false;
          researchBusy = false;
          researchBtn.classList.remove('on');
          researchBtn.title = 'deep research off';
        }
      },
    };
    autoHandle = h;
    return h;
  }

  const _origSetMode = setMode;
  setMode = function (next, announce) {
    _origSetMode(next, announce);
    if (mode === 'normal' && autoHandle) autoHandle.dismissed = true;
  };

  window.kyaraFocus = {
    get mode() { return mode; },
    openFocus: function () { setMode('focus', false); },
    beginAuto: beginAuto,
    stopResearch: function () {
      if (researchAbort) { try { researchAbort.abort(); } catch (e) { /* ignore */ } }
    },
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
