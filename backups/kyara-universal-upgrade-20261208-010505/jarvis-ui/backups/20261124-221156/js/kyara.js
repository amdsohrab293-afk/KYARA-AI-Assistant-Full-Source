(function () {
  const scene = document.getElementById('scene');
  const canvas = document.getElementById('kyara');
  const statusEl = document.getElementById('status');
  const statusText = document.getElementById('statusText');
  const replyEl = document.getElementById('reply');
  const replyInner = document.getElementById('replyInner');
  const replyLatest = document.getElementById('replyLatest');
  const zoomLabel = document.getElementById('zoomLabel');
  const askForm = document.getElementById('ask');
  const sayInput = document.getElementById('say');
  const btnZoomIn = document.getElementById('zoomIn');
  const btnZoomOut = document.getElementById('zoomOut');
  const btnReset = document.getElementById('reset');
  const btnLock = document.getElementById('lock');
  const btnFull = document.getElementById('full');
  const btnMic = document.getElementById('mic');
  const btnVoice = document.getElementById('voice');
  const dock = document.getElementById('dock');

  const ZOOM_MIN = 0.5;
  const ZOOM_MAX = 2.0;
  const ZOOM_STEP = 0.1;
  const DEFAULT_ZOOM = 0.72;
  const DEFAULT_OFFSET_Y = 0.34;
  const STORE_KEY = 'kyara.view.v1';

  let controller = null;
  let gl = null;
  let ready = false;
  let zoom = DEFAULT_ZOOM;
  let zoomTarget = DEFAULT_ZOOM;
  let locked = false;
  let voiceOn = true;
  let orbState = 'idle';
  let statusTimer = 0;
  let lastTime = 0;
  let mouseX = 0;
  let mouseY = 0;
  let dragX = 0;
  let dragY = 0;
  let offsetX = 0;
  let offsetY = DEFAULT_OFFSET_Y;
  let dragging = false;
  let dragStartX = 0;
  let dragStartY = 0;
  let dragBaseX = 0;
  let dragBaseY = 0;
  let busy = false;
  let synthActive = false;
  let synthEnv = 0;
  let lastSynthEventAt = 0;
  const SYNTH_STALL_MS = 1500;

  const audio = {
    ctx: null,
    analyser: null,
    data: null,
    source: null,
    el: null,
    playing: false
  };

  function setStatus(state, text, hold) {
    orbState = state === 'speaking' ? 'solving' : state;
    scene.dataset.state = state;
    statusEl.dataset.state = state;
    statusText.textContent = text || state;
    statusEl.classList.add('show');
    if (statusTimer) clearTimeout(statusTimer);
    if (hold) {
      statusTimer = setTimeout(function () {
        if (state !== 'speaking') statusEl.classList.remove('show');
      }, hold);
    }
  }

  function hideStatus() {
    statusEl.classList.remove('show');
    scene.dataset.state = 'idle';
    orbState = 'idle';
  }

  function renderMd(text) {
    if (window.kyaraFocus && window.kyaraFocus.render) {
      try { return window.kyaraFocus.render(text); } catch (e) { /* fall through */ }
    }
    return escHtml(text);
  }

  function escHtml(s) {
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  let rr = { target: '', shown: 0, raf: 0, active: false, eos: true, lastRender: 0, lastTick: 0, complete: true };
  let replyFollowOn = true;
  let replyProgrammaticUntil = 0;

  function replyFollow() {
    if (!replyFollowOn) { syncReplyLatest(); return; }
    replyProgrammaticUntil = performance.now() + 120;
    replyInner.scrollTop = replyInner.scrollHeight;
    syncReplyLatest();
  }

  function replyNearBottom() {
    return replyInner.scrollHeight - replyInner.scrollTop - replyInner.clientHeight <= 28;
  }

  function syncReplyLatest() {
    if (!replyLatest) return;
    const scrollable = replyInner.scrollHeight > replyInner.clientHeight + 8;
    replyLatest.classList.toggle('show', scrollable && !replyNearBottom());
  }

  function replyRender(force) {
    const now = performance.now();
    if (!force && now - rr.lastRender < 90) return;
    rr.lastRender = now;
    replyInner.innerHTML = renderMd(rr.target.slice(0, rr.shown));
    replyFollow();
  }

  function replyTick() {
    rr.raf = 0;
    if (!rr.active) return;
    const now = performance.now();
    const dt = Math.min(0.25, Math.max(0.004, (now - rr.lastTick) / 1000));
    rr.lastTick = now;
    const cps = Math.max(300, rr.target.length / 4.5);
    let next = rr.shown + cps * dt;
    if (next < rr.target.length) {
      const sp = rr.target.indexOf(' ', Math.floor(next));
      if (sp > 0 && sp - next < 60) next = sp;
    }
    rr.shown = Math.min(rr.target.length, Math.floor(next));
    replyRender(false);
    if (rr.shown >= rr.target.length) {
      if (!rr.eos) { rr.active = false; return; }
      rr.active = false;
      rr.complete = true;
      replyRender(true);
      if (replyFollowOn) replyInner.scrollTop = replyInner.scrollHeight;
      syncReplyLatest();
      return;
    }
    rr.raf = requestAnimationFrame(replyTick);
  }

  function cancelReplyAnim() {
    if (rr.raf) { cancelAnimationFrame(rr.raf); rr.raf = 0; }
    rr.active = false;
  }

  function showReply(text) {
    cancelReplyAnim();
    rr.target = text || '';
    rr.shown = rr.target.length;
    rr.eos = true;
    rr.complete = true;
    if (!text) {
      replyInner.innerHTML = '';
      replyEl.classList.remove('show');
      replyFollowOn = true;
      syncReplyLatest();
      return;
    }
    replyInner.innerHTML = renderMd(text);
    replyEl.classList.add('show');
    replyInner.scrollTop = replyInner.scrollHeight;
    syncReplyLatest();
  }

  function revealAppend(fullText) {
    rr.target = fullText || '';
    rr.eos = false;
    replyEl.classList.add('show');
    if (rr.active) return;
    rr.active = true;
    rr.lastTick = performance.now();
    replyTick();
  }

  function revealReply(fullText) {
    cancelReplyAnim();
    rr.target = fullText || '';
    rr.shown = 0;
    rr.eos = true;
    rr.complete = false;
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      showReply(rr.target);
      return;
    }
    replyEl.classList.add('show');
    rr.active = true;
    rr.lastTick = performance.now();
    replyTick();
  }

  function revealEOS(fullText) {
    rr.target = fullText || rr.target;
    rr.eos = true;
    if (rr.active) return;
    if (rr.shown >= rr.target.length) {
      rr.complete = true;
      replyRender(true);
      if (replyFollowOn) replyInner.scrollTop = replyInner.scrollHeight;
      syncReplyLatest();
      return;
    }
    rr.active = true;
    rr.lastTick = performance.now();
    replyTick();
  }

  replyInner.addEventListener('scroll', function () {
    if (performance.now() < replyProgrammaticUntil) return;
    replyFollowOn = replyNearBottom();
    syncReplyLatest();
  }, { passive: true });

  if (replyLatest) {
    replyLatest.addEventListener('click', function () {
      replyFollowOn = true;
      const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      replyProgrammaticUntil = performance.now() + (reduced ? 0 : 700);
      replyInner.scrollTo({ top: replyInner.scrollHeight, behavior: reduced ? 'auto' : 'smooth' });
      syncReplyLatest();
    });
  }

  replyEl.addEventListener('click', function (e) {
    const a = e.target && e.target.closest ? e.target.closest('a') : null;
    if (!a) return;
    const href = a.getAttribute('href') || '';
    if (!href || href.charAt(0) === '#') return;
    e.preventDefault();
    try { window.open(href, '_blank', 'noopener'); } catch (err) { /* ignore */ }
  });

  function feed(ch, speaker, text) {
    if (!window.kyaraFeed || !window.kyaraFeed.push) return;
    window.kyaraFeed.push({ ch: ch, speaker: speaker, text: text });
  }

  function feedStreamStart(speaker) {
    if (!window.kyaraFeed || !window.kyaraFeed.start) return null;
    return window.kyaraFeed.start({ ch: 'chat', speaker: speaker, text: '' });
  }

  function feedStreamAppend(handle, chunk) {
    if (window.kyaraFeed && window.kyaraFeed.append) window.kyaraFeed.append(handle, chunk);
  }

  function feedStreamEnd(handle) {
    if (window.kyaraFeed && window.kyaraFeed.end) window.kyaraFeed.end(handle);
  }

  function feedStreamSet(handle, text) {
    if (window.kyaraFeed && window.kyaraFeed.set) window.kyaraFeed.set(handle, text);
  }

  function emitStream(kind, payload) {
    if (window.kyaraStream && typeof window.kyaraStream[kind] === 'function') {
      try { window.kyaraStream[kind](payload); } catch (e) { /* ignore */ }
    }
  }

  function cleanText(s) {
    return String(s || '')
      .replace(/\*\*([^*]+)\*\*/g, '$1')
      .replace(/(^|\s)\*([^*\n]+)\*/g, '$1$2')
      .replace(/`([^`]+)`/g, '$1')
      .replace(/^#{1,6}\s+/gm, '')
      .trim();
  }

  function parseSse(raw) {
    let event = 'message';
    const dataLines = [];
    const lines = raw.split('\n');
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (line.indexOf('event:') === 0) event = line.slice(6).trim();
      else if (line.indexOf('data:') === 0) dataLines.push(line.slice(5).trim());
    }
    if (!dataLines.length) return null;
    let data = null;
    try {
      data = JSON.parse(dataLines.join('\n'));
    } catch (e) {
      data = null;
    }
    return { event: event, data: data };
  }

  function applyZoom(z) {
    zoomTarget = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, z));
    zoomLabel.textContent = Math.round(zoomTarget * 100) + '%';
  }

  function saveView() {
    try {
      localStorage.setItem(STORE_KEY, JSON.stringify({
        zoom: zoomTarget,
        x: offsetX,
        y: offsetY,
        locked: locked,
        ts: Date.now()
      }));
    } catch (e) {
      /* storage unavailable */
    }
  }

  function loadView() {
    try {
      const raw = localStorage.getItem(STORE_KEY);
      if (!raw) return null;
      const v = JSON.parse(raw);
      if (!v || typeof v !== 'object') return null;
      const z = Number(v.zoom);
      const x = Number(v.x);
      const y = Number(v.y);
      if (!isFinite(z) || !isFinite(x) || !isFinite(y)) return null;
      return {
        zoom: Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, z)),
        x: Math.max(-1, Math.min(1, x)),
        y: Math.max(-0.6, Math.min(0.6, y)),
        locked: !!v.locked
      };
    } catch (e) {
      return null;
    }
  }

  function applyLockUi() {
    scene.classList.toggle('locked', locked);
    btnLock.classList.toggle('on', locked);
    btnLock.title = locked ? 'Unlock (L)' : 'Lock (L)';
  }

  function restoreView() {
    const saved = loadView();
    if (!saved) return false;
    applyZoom(saved.zoom);
    zoom = saved.zoom;
    offsetX = saved.x;
    offsetY = saved.y;
    locked = saved.locked;
    applyLockUi();
    return true;
  }

  function togglePanels() {
    const showDock = !dock.classList.contains('show');
    dock.classList.toggle('show', showDock);
    dock.setAttribute('aria-hidden', showDock ? 'false' : 'true');
    askForm.classList.toggle('hidden', showDock);
    askForm.setAttribute('aria-hidden', showDock ? 'true' : 'false');
    if (showDock && document.activeElement === sayInput) sayInput.blur();
  }

  function unlockAudio() {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!audio.ctx) audio.ctx = new AC();
      if (audio.ctx.state === 'suspended') audio.ctx.resume().catch(function () {});
    } catch (e) {
      /* ignore */
    }
  }

  function ttsVolume() {
    if (synthActive) return synthEnv;
    if (!audio.analyser || !audio.data || !audio.playing) return 0;
    try {
      audio.analyser.getByteTimeDomainData(audio.data);
      let sum = 0;
      for (let i = 0; i < audio.data.length; i++) {
        const v = (audio.data[i] - 128) / 128;
        sum += v * v;
      }
      return Math.min(1, Math.sqrt(sum / audio.data.length) * 4.2);
    } catch (e) {
      return 0;
    }
  }

  let qToken = 0;
  let qItems = [];
  let qSegs = [];
  let qSrcs = new Set();
  let qCtrls = new Set();
  let qNextAt = 0;
  let qStreamDone = false;
  let qFinalized = false;
  let qTtsBroken = false;
  let qFullText = '';
  let qPending = '';
  let qPerf = [];

  function plog(e, extra) {
    qPerf.push(Object.assign({ t: Math.round(performance.now()), e: e }, extra || {}));
    if (qPerf.length > 400) qPerf.shift();
  }

  function segInfo(text) {
    const words = text.split(/\s+/).filter(Boolean);
    const cum = [];
    let c = 0;
    for (let i = 0; i < words.length; i++) { cum.push(c); c += words[i].length + 1; }
    return { words: words, cum: cum, total: Math.max(1, c) };
  }

  function ensureGraph() {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return false;
    if (!audio.ctx) audio.ctx = new AC();
    if (!audio.analyser) {
      audio.analyser = audio.ctx.createAnalyser();
      audio.analyser.fftSize = 256;
      audio.analyser.smoothingTimeConstant = 0.25;
      audio.analyser.connect(audio.ctx.destination);
      audio.data = new Uint8Array(audio.analyser.frequencyBinCount);
    }
    if (audio.ctx.state === 'suspended') audio.ctx.resume().catch(function () {});
    return true;
  }

  function stopSpeech() {
    qToken++;
    qItems = [];
    qSegs = [];
    qNextAt = 0;
    qStreamDone = false;
    qFinalized = false;
    qFullText = '';
    qPending = '';
    for (const c of qCtrls) { try { c.abort(); } catch (e) { /* ignore */ } }
    qCtrls.clear();
    for (const s of qSrcs) { try { s.stop(); s.disconnect(); } catch (e) { /* ignore */ } }
    qSrcs.clear();
    if (audio.source) {
      try { audio.source.stop(); audio.source.disconnect(); } catch (e) { /* ignore */ }
      audio.source = null;
    }
    if (audio.el) {
      try { audio.el.pause(); audio.el.currentTime = 0; } catch (e) { /* ignore */ }
      audio.el = null;
    }
    audio.playing = false;
    synthActive = false;
    synthEnv = 0;
    lastSynthEventAt = 0;
    try {
      if (window.speechSynthesis) window.speechSynthesis.cancel();
    } catch (e) { /* ignore */ }
  }

  function speakSynth(text, configure) {
    if (muted) {
      hideStatus();
      return;
    }
    if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) {
      hideStatus();
      return;
    }
    try {
      window.speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(text);
      u.rate = 1.0;
      u.pitch = 1.05;
      u.onstart = function () {
        synthActive = true;
        lastSynthEventAt = performance.now();
        setStatus('speaking', 'speaking', 0);
      };
      u.onboundary = function () {
        synthEnv = 0.92;
        lastSynthEventAt = performance.now();
      };
      u.onend = function () {
        synthActive = false;
        synthEnv = 0;
        lastSynthEventAt = 0;
        hideStatus();
      };
      u.onerror = function () {
        synthActive = false;
        synthEnv = 0;
        lastSynthEventAt = 0;
        hideStatus();
      };
      if (typeof configure === 'function') configure(u);
      window.speechSynthesis.speak(u);
    } catch (e) {
      hideStatus();
    }
  }

  function ttsError(res) {
    return res.text().then(function (body) {
      let detail = '';
      try {
        detail = String((JSON.parse(body) || {}).error || '');
      } catch (e) {
        detail = String(body || '').slice(0, 80);
      }
      return 'tts ' + res.status + (detail ? ': ' + detail : '');
    }, function () {
      return 'tts ' + res.status;
    });
  }

  function ttsFetch(body, signal, attempts) {
    const left = typeof attempts === 'number' ? attempts : 1;
    return fetch('/api/tts/audio', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: body }),
      signal: signal
    }).then(function (res) {
      if (res.ok) return res.arrayBuffer();
      return ttsError(res).then(function (msg) {
        if (left > 0 && res.status >= 500) {
          return new Promise(function (resolve) { setTimeout(resolve, 350); })
            .then(function () { return ttsFetch(body, signal, left - 1); });
        }
        throw new Error(msg);
      });
    });
  }

  function enqueueChunk(text) {
    const body = (text || '').trim();
    if (!body || qTtsBroken || muted) return;
    const tok = qToken;
    const ctl = new AbortController();
    qCtrls.add(ctl);
    plog('chunk_enqueued', { chars: body.length });
    ttsFetch(body, ctl.signal, 1).then(function (buf) {
      if (tok !== qToken || !buf) return;
      if (!ensureGraph()) return;
      const t0 = performance.now();
      return audio.ctx.decodeAudioData(buf).then(function (decoded) {
        if (tok !== qToken) return;
        plog('chunk_decoded', { ms: Math.round(performance.now() - t0), dur: +decoded.duration.toFixed(2) });
        qItems.push({ buf: decoded, info: segInfo(body) });
        scheduleQueued();
      });
    }).catch(function (e) {
      if (tok !== qToken) return;
      if (e && e.name === 'AbortError') return;
      qTtsBroken = true;
      plog('tts_fail', { msg: String((e && e.message) || e).slice(0, 120) });
      feed('voice', null, 'tts failed: ' + String((e && e.message) || e).slice(0, 90));
      if (!qSegs.length && qStreamDone) fallbackSynth();
    });
  }

  function scheduleQueued() {
    if (!audio.ctx || !audio.analyser) return;
    while (qItems.length) {
      const item = qItems.shift();
      const startAt = Math.max(audio.ctx.currentTime + 0.05, qNextAt);
      const src = audio.ctx.createBufferSource();
      src.buffer = item.buf;
      src.connect(audio.analyser);
      const seg = { startAt: startAt, dur: item.buf.duration, info: item.info, src: src, done: false, revealed: 0 };
      qSegs.push(seg);
      qSrcs.add(src);
      plog('speech_start', { at: +startAt.toFixed(2), dur: +item.buf.duration.toFixed(2) });
      src.onended = function () {
        seg.done = true;
        qSrcs.delete(src);
        plog('speech_end');
        if (!qSrcs.size) audio.playing = false;
        if (qStreamDone && !qSrcs.size && !qFinalized) finalizeVoice();
      };
      try { src.start(startAt); } catch (e) { /* ignore */ }
      audio.playing = true;
      qNextAt = startAt + item.buf.duration + 0.02;
      setStatus('speaking', 'speaking', 0);
    }
  }

  function updateReveal() {
    if (!qSegs.length || qFinalized) return;
    if (!audio.ctx) return;
    const now = audio.ctx.currentTime;
    let out = '';
    for (let i = 0; i < qSegs.length; i++) {
      const seg = qSegs[i];
      const info = seg.info;
      if (seg.done) { out += info.words.join(' ') + ' '; continue; }
      const frac = (now - seg.startAt) / seg.dur;
      if (frac < 0) break;
      let n = seg.revealed;
      const cap = Math.min(1, frac);
      while (n < info.words.length && info.cum[n] / info.total <= cap) n++;
      seg.revealed = n;
      out += info.words.slice(0, n).join(' ');
      break;
    }
    if (out.trim()) showReply(out.replace(/\s+/g, ' ').trim());
    if (qStreamDone && !qSrcs.size && !qFinalized) finalizeVoice();
  }

  function finalizeVoice() {
    qFinalized = true;
    if (qFullText) showReply(qFullText);
    plog('all_done');
    audio.playing = false;
    hideStatus();
  }

  function fallbackSynth() {
    const text = qFullText;
    if (!text) return;
    feed('voice', null, 'falling back to the system voice');
    speakSynth(text, function (u) {
      u.onboundary = function (e) {
        synthEnv = 0.92;
        const idx = e && typeof e.charIndex === 'number' ? e.charIndex : 0;
        let end = text.indexOf(' ', idx + 1);
        if (end < 0) end = text.length;
        showReply(text.slice(0, end));
      };
    });
  }

  function drainSentences() {
    if (!voiceOn || qTtsBroken) { qPending = ''; return; }
    let guard = 0;
    while (guard++ < 30) {
      const m = qPending.match(/^([\s\S]*?[.!?])(\s+|$)/);
      if (m) {
        const s = cleanText(m[1]).trim();
        qPending = qPending.slice(m[1].length);
        if (s) enqueueChunk(s);
        continue;
      }
      const trim = qPending.trim();
      if (trim.length >= 160) {
        const win = trim.slice(0, 160);
        const cut = win.lastIndexOf(' ');
        const at = cut > 60 ? cut : 160;
        const s = cleanText(trim.slice(0, at)).trim();
        qPending = trim.slice(at).trim();
        if (s) enqueueChunk(s);
        continue;
      }
      break;
    }
  }

  async function speak(text) {
    if (!voiceOn || !text) return;
    stopSpeech();
    unlockAudio();
    try {
      const buf = await ttsFetch(text, undefined, 1);
      if (!audio.ctx) return;
      if (!audio.analyser) {
        audio.analyser = audio.ctx.createAnalyser();
        audio.analyser.fftSize = 256;
        audio.analyser.smoothingTimeConstant = 0.25;
        audio.analyser.connect(audio.ctx.destination);
        audio.data = new Uint8Array(audio.analyser.frequencyBinCount);
      }
      const decoded = await audio.ctx.decodeAudioData(buf);
      const src = audio.ctx.createBufferSource();
      src.buffer = decoded;
      src.connect(audio.analyser);
      audio.source = src;
      audio.playing = true;
      setStatus('speaking', 'speaking', 0);
      feed('voice', null, 'tts playback started');
      src.onended = function () {
        if (audio.source === src) {
          audio.source = null;
          audio.playing = false;
          hideStatus();
        }
      };
      src.start(0);
    } catch (e) {
      audio.playing = false;
      const msg = String((e && e.message) || e).slice(0, 90);
      plog('tts_fail', { msg: msg });
      feed('voice', null, 'tts failed: ' + msg);
      feed('voice', null, 'falling back to the system voice');
      speakSynth(text);
    }
  }

  async function ask(text) {
    const msg = (text || '').trim();
    if (!msg || busy) return;
    busy = true;
    stopSpeech();
    if (voiceOn) qCtrls.clear();
    showReply('');
    setStatus('thinking', 'thinking', 0);
    askForm.classList.add('busy');
    feed('chat', 'user', msg);
    emitStream('user', { text: msg });
    plog('chat_start');

    let answer = '';
    let handle = null;
    let auto = null;
    let failed = null;

    qTtsBroken = false;
    qStreamDone = false;
    qFinalized = false;
    qFullText = '';
    qPending = '';

    try {
      const rid = 'r' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
      const res = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: msg, session: 'kyara-ui', request_id: rid })
      });
      if (!res.ok || !res.body) throw new Error('stream ' + res.status);
      handle = feedStreamStart('kyara');
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      let finished = false;
      let firstDelta = true;
      while (!finished) {
        const r = await reader.read();
        if (r.done) break;
        buf += dec.decode(r.value, { stream: true });
        let idx;
        while ((idx = buf.indexOf('\n\n')) >= 0) {
          const raw = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          const ev = parseSse(raw);
          if (!ev) continue;
          if (ev.event === 'route') {
            const rm = (ev.data && ev.data.mode) || 'normal';
            if (rm === 'focus' && window.kyaraFocus && window.kyaraFocus.openFocus) {
              window.kyaraFocus.openFocus();
            } else if (rm === 'research' && window.kyaraFocus && window.kyaraFocus.beginAuto) {
              auto = window.kyaraFocus.beginAuto('research');
            }
          } else if (ev.event === 'delta') {
            const isResearch = ev.data && typeof ev.data.detail === 'string' && ev.data.text === undefined;
            const t = (ev.data && (ev.data.text || ev.data.detail)) || '';
            if (t) {
              if (firstDelta) { plog('first_delta'); firstDelta = false; }
              answer += t;
              if (isResearch && auto && !auto.dismissed) {
                auto.append(t);
              } else if (!isResearch) {
                feedStreamAppend(handle, t);
                emitStream('delta', { text: t });
                qPending += t;
                drainSentences();
                if (!voiceOn) revealAppend(answer);
              }
            }
          } else if (ev.event === 'report') {
            if (auto && !auto.dismissed) auto.report(ev.data);
          } else if (auto && !auto.dismissed && ['plan', 'search', 'read', 'verify', 'write'].indexOf(ev.event) >= 0) {
            auto.stage(ev.event);
          } else if (ev.event === 'done') {
            finished = true;
            if (auto && !auto.dismissed) auto.end();
          } else if (ev.event === 'error') {
            if (auto && !auto.dismissed) { auto.end((ev.data && ev.data.error) || 'research failed'); finished = true; }
            else throw new Error((ev.data && (ev.data.error || ev.data.text)) || 'stream error');
          }
        }
      }
      feedStreamEnd(handle);
      feedStreamSet(handle, cleanText(answer));
      handle = null;
    } catch (e) {
      if (handle) {
        feedStreamEnd(handle);
        handle = null;
      }
      failed = e;
    }

    if (!answer) {
      try {
        const res = await fetch('/api/chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ message: msg, session: 'kyara-ui' })
        });
        if (!res.ok) throw new Error('chat ' + res.status);
        const data = await res.json();
        answer = (data && data.reply) || '';
        if (!answer && data && data.error) throw new Error(String(data.error));
        if (answer) feed('chat', 'kyara', cleanText(answer));
      } catch (e2) {
        failed = e2;
      }
      if (answer && !failed) {
        revealReply(answer);
        setStatus('speaking', 'speaking', 0);
        setTimeout(function () { hideStatus(); }, 1200);
        askForm.classList.remove('busy');
        busy = false;
        return;
      }
    }

    if (!answer) {
      const detail = failed && failed.message ? failed.message : 'no response';
      setStatus('error', 'offline', 3200);
      showReply('Kyara could not answer: ' + detail);
      feed('system', null, 'request failed: ' + detail);
      emitStream('error', { text: detail });
      askForm.classList.remove('busy');
      busy = false;
      return;
    }

    qFullText = cleanText(answer);
    emitStream('done', { text: qFullText });
    plog('chat_done');
    if (controller && controller.analyzeAiText) controller.analyzeAiText(answer);
    askForm.classList.remove('busy');
    busy = false;

    if (!voiceOn) {
      revealEOS(answer);
      setStatus('speaking', 'speaking', 0);
      setTimeout(function () { hideStatus(); }, 1200);
      return;
    }

    const rest = qPending.trim();
    if (rest) enqueueChunk(cleanText(rest));
    qPending = '';
    qStreamDone = true;

    if (qTtsBroken && !qSegs.length) {
      fallbackSynth();
      return;
    }
    if (!qItems.length && !qSegs.length) {
      showReply(qFullText);
      hideStatus();
    }
  }

  let recognition = null;
  let micLang = 'en-IN';
  let muted = false;
  let micState = 'inactive'; // 'inactive' | 'starting' | 'listening' | 'stopping'
  let micDesired = false;
  let micRestartTimer = null;

  function updateMicUi(active) {
    if (active) {
      btnMic.classList.add('active');
      askForm.classList.add('listening');
      setStatus('listening', 'listening', 0);
    } else {
      btnMic.classList.remove('active');
      askForm.classList.remove('listening');
      if (!busy && orbState === 'listening') hideStatus();
    }
  }

  function initMic() {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) return null;
    if (recognition) {
      try { recognition.abort(); } catch (e) {}
      recognition = null;
    }
    const rec = new SR();
    rec.lang = micLang;
    rec.interimResults = true;
    rec.continuous = false;
    let finalIndex = -1;
    let lastFinalAt = 0;
    let lastFinalText = '';

    rec.onstart = function () {
      micState = 'listening';
      finalIndex = -1;
      lastFinalAt = 0;
      lastFinalText = '';
      updateMicUi(true);
      plog('mic_start', { lang: micLang });
    };

    rec.onresult = function (ev) {
      let interim = '';
      let finalChunk = '';
      for (let i = ev.resultIndex; i < ev.results.length; ++i) {
        const item = ev.results[i];
        if (item && item.isFinal) {
          finalChunk += item[0].transcript;
        } else if (item) {
          interim += item[0].transcript;
        }
      }
      if (interim) sayInput.value = interim;
      if (finalChunk.trim()) {
        const text = finalChunk.trim();
        const now = Date.now();
        if (now - lastFinalAt < 1200 && text.toLowerCase() === lastFinalText.toLowerCase()) {
          return;
        }
        finalIndex = typeof ev.resultIndex === 'number' ? ev.resultIndex : ev.results.length - 1;
        lastFinalAt = now;
        lastFinalText = text;
        sayInput.value = '';
        stopMic();
        ask(text);
      }
    };

    rec.onerror = function (ev) {
      const err = ev && ev.error ? ev.error : 'unknown';
      plog('mic_error', { error: err });
      if (err === 'no-speech') {
        if (micDesired && !busy) {
          setStatus('idle', 'no speech', 1500);
        }
      } else if (err === 'audio-capture') {
        micDesired = false;
        setStatus('error', 'mic unavailable', 3000);
        feed('system', null, 'microphone capture failed: hardware unavailable');
      } else if (err === 'not-allowed' || err === 'service-not-allowed') {
        micDesired = false;
        setStatus('error', 'mic permission denied', 4000);
        feed('system', null, 'microphone access denied by browser or system');
      } else if (err === 'network') {
        micDesired = false;
        setStatus('error', 'mic network error', 3000);
        feed('system', null, 'speech recognition network error');
      } else if (err === 'aborted') {
        // Programmatic or intentional stop
      } else {
        micDesired = false;
        setStatus('error', 'mic error: ' + err, 2500);
      }
      micState = 'inactive';
      updateMicUi(false);
    };

    rec.onend = function () {
      micState = 'inactive';
      updateMicUi(false);
      plog('mic_end');
      if (micDesired && !busy) {
        if (micRestartTimer) clearTimeout(micRestartTimer);
        micRestartTimer = setTimeout(function () {
          if (micDesired && !busy && micState === 'inactive') {
            startMic();
          }
        }, 300);
      }
    };

    return rec;
  }

  function startMic() {
    if (busy) return false;
    if (micState === 'listening' || micState === 'starting') return true;
    if (!recognition) recognition = initMic();
    if (!recognition) return false;
    micDesired = true;
    micState = 'starting';
    stopSpeech();
    try {
      recognition.start();
      return true;
    } catch (e) {
      if (e && e.name === 'InvalidStateError') {
        micState = 'listening';
        updateMicUi(true);
        return true;
      }
      micState = 'inactive';
      micDesired = false;
      updateMicUi(false);
      return false;
    }
  }

  function stopMic() {
    micDesired = false;
    if (micRestartTimer) {
      clearTimeout(micRestartTimer);
      micRestartTimer = null;
    }
    if (!recognition || micState === 'inactive') {
      micState = 'inactive';
      updateMicUi(false);
      return;
    }
    micState = 'stopping';
    try {
      recognition.stop();
    } catch (e) {
      try { recognition.abort(); } catch (e2) {}
      micState = 'inactive';
      updateMicUi(false);
    }
  }

  function setMicLang(lang) {
    const next = String(lang || '').trim();
    if (!next) return micLang;
    micLang = next;
    if (recognition) {
      try { recognition.abort(); } catch (e) { /* ignore */ }
      recognition = null;
      micState = 'inactive';
      updateMicUi(false);
    }
    return micLang;
  }

  function setMuted(value) {
    muted = !!value;
    if (muted) stopSpeech();
    return muted;
  }

  function toggleMic() {
    unlockAudio();
    if (micState === 'listening' || micState === 'starting' || btnMic.classList.contains('active')) {
      stopMic();
    } else {
      if (!startMic()) {
        sayInput.focus();
      }
    }
  }

  function toggleFull() {
    if (!document.fullscreenElement) {
      const el = document.documentElement;
      if (el.requestFullscreen) el.requestFullscreen().catch(function () {});
    } else if (document.exitFullscreen) {
      document.exitFullscreen().catch(function () {});
    }
  }

  function toggleLock() {
    locked = !locked;
    applyLockUi();
    if (locked) saveView();
  }

  function mouthValue() {
    if (!controller || !controller.getModel) return null;
    const m = controller.getModel();
    if (!m) return null;
    const n = m.getParameterCount();
    for (let i = 0; i < n; i++) {
      const id = m.getParameterId(i);
      if (id && id.getString && id.getString() === 'ParamMouthOpenY') {
        const v = m.getParameterValueByIndex(i);
        return typeof v === 'number' ? 1 - v : v;
      }
    }
    return null;
  }

  function resize() {
    if (!canvas) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2.5);
    const w = Math.floor(window.innerWidth * dpr);
    const h = Math.floor(window.innerHeight * dpr);
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
  }

  function frame(now) {
    const dt = lastTime ? Math.min((now - lastTime) / 1000, 0.1) : 0.016;
    lastTime = now;

    if (synthActive && lastSynthEventAt && now - lastSynthEventAt > SYNTH_STALL_MS) {
      synthActive = false;
      synthEnv = 0;
      lastSynthEventAt = 0;
      hideStatus();
    }

    zoom += (zoomTarget - zoom) * 0.14;
    if (synthActive) {
      synthEnv = 0.30 + 0.50 * Math.abs(Math.sin(now / 1000 * 9.5));
    } else {
      synthEnv *= 0.86;
    }
    updateReveal();

    if (ready && controller) {
      if (document.hidden) {
        controller.forceMouthClosed();
      } else {
        controller.setUserZoom(zoom);
        controller.setUserOffset(offsetX, offsetY);
        const speaking = audio.playing || synthActive;
        const vol = ttsVolume();
        controller.updateFrame(dt, orbState, mouseX, mouseY, vol, speaking);
        if (!speaking) controller.forceMouthClosed();
        controller.draw(canvas.width, canvas.height);
      }
    }
    requestAnimationFrame(frame);
  }

  function boot() {
    if (!window.KyaraLive2D) {
      setStatus('error', 'runtime missing', 0);
      return;
    }
    const api = window.KyaraLive2D;
    try {
      api.setupCubism();
    } catch (e) {
      setStatus('error', 'cubism init failed', 0);
      return;
    }

    gl = canvas.getContext('webgl', {
      alpha: true,
      premultipliedAlpha: true,
      preserveDrawingBuffer: true,
      antialias: true,
      powerPreference: 'high-performance'
    });
    if (!gl) {
      setStatus('error', 'webgl unavailable', 0);
      return;
    }

    resize();
    controller = new api.Live2DModelController();
    setStatus('thinking', 'loading', 0);

    controller
      .loadAssets('/live2d/Kyara/', 'Kyara_Final-Project.model3.json', gl)
      .then(function (ok) {
        if (!ok) {
          setStatus('error', 'model load failed', 0);
          return;
        }
        ready = true;
        restoreView();
        hideStatus();
        feed('system', null, 'kyara model loaded');
      })
      .catch(function () {
        setStatus('error', 'model load failed', 0);
      });
  }

  btnZoomIn.addEventListener('click', function () { applyZoom(zoomTarget + ZOOM_STEP); });
  btnZoomOut.addEventListener('click', function () { applyZoom(zoomTarget - ZOOM_STEP); });
  btnReset.addEventListener('click', function () {
    applyZoom(DEFAULT_ZOOM);
    offsetX = 0;
    offsetY = DEFAULT_OFFSET_Y;
    dragX = 0;
    dragY = 0;
  });
  btnLock.addEventListener('click', toggleLock);
  btnFull.addEventListener('click', toggleFull);
  btnMic.addEventListener('click', toggleMic);
  btnVoice.addEventListener('click', function () {
    voiceOn = !voiceOn;
    btnVoice.classList.toggle('on', voiceOn);
    if (!voiceOn) stopSpeech();
  });

  askForm.addEventListener('submit', function (e) {
    e.preventDefault();
    const text = sayInput.value;
    sayInput.value = '';
    ask(text);
  });

  window.addEventListener('mousemove', function (e) {
    mouseX = (e.clientX / window.innerWidth) * 2 - 1;
    mouseY = -((e.clientY / window.innerHeight) * 2 - 1);
    if (dragging && !locked) {
      const dx = (e.clientX - dragStartX) / window.innerWidth;
      const dy = (e.clientY - dragStartY) / window.innerHeight;
      offsetX = Math.max(-1, Math.min(1, dragBaseX + dx * 2));
      offsetY = Math.max(-0.6, Math.min(0.6, dragBaseY - dy * 2));
    }
  }, { passive: true });

  canvas.addEventListener('pointerdown', function (e) {
    if (locked) return;
    dragging = true;
    dragStartX = e.clientX;
    dragStartY = e.clientY;
    dragBaseX = offsetX;
    dragBaseY = offsetY;
    canvas.style.cursor = 'grabbing';
  });

  window.addEventListener('pointerup', function () {
    dragging = false;
    canvas.style.cursor = 'default';
  });

  canvas.addEventListener('wheel', function (e) {
    if (locked) return;
    e.preventDefault();
    applyZoom(zoomTarget - e.deltaY * 0.0012);
  }, { passive: false });

  window.addEventListener('keydown', function (e) {
    const el = document.activeElement;
    const tag = (el && el.tagName) || '';
    const editable = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (el && el.isContentEditable);

    if (e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey && (e.key === 'K' || e.key === 'k')) {
      if (editable) return;
      e.preventDefault();
      togglePanels();
      return;
    }

    if (editable) return;
    if (e.key === '+' || e.key === '=') applyZoom(zoomTarget + ZOOM_STEP);
    else if (e.key === '-' || e.key === '_') applyZoom(zoomTarget - ZOOM_STEP);
    else if (e.key === '0') { applyZoom(DEFAULT_ZOOM); offsetX = 0; offsetY = DEFAULT_OFFSET_Y; }
    else if (e.key === 'l' || e.key === 'L') toggleLock();
    else if (e.key === 'f' || e.key === 'F') toggleFull();
    else if (e.key === 'm' || e.key === 'M') toggleMic();
    else if (e.key === 'v' || e.key === 'V') btnVoice.click();
    else if (e.key === '/') { e.preventDefault(); sayInput.focus(); }
  });

  document.addEventListener('fullscreenchange', function () {
    btnFull.classList.toggle('on', !!document.fullscreenElement);
    resize();
  });

  window.addEventListener('resize', resize);

  window.kyara = {
    get state() { return orbState; },
    get zoom() { return zoomTarget; },
    get locked() { return locked; },
    get ready() { return ready; },
    get mouth() { return mouthValue(); },
    get offset() { return { x: offsetX, y: offsetY }; },
    get dockShown() { return dock.classList.contains('show'); },
    get askShown() { return !askForm.classList.contains('hidden'); },
    get perf() { return qPerf.slice(); },
    showReply: showReply,
    revealReply: revealReply,
    revealAppend: revealAppend,
    revealEOS: revealEOS,
    get replyShown() { return rr.shown; },
    get replyTarget() { return rr.target; },
    get replyFollow() { return replyFollowOn; },
    get replyAnimActive() { return rr.active; },
    get diag() {
      const out = { orbState: orbState, synthActive: synthActive, playing: audio.playing, vol: Math.round(ttsVolume() * 1000) / 1000 };
      const m = mouthValue();
      out.rawOpenY = m;
      if (controller && controller.getModel) {
        const model = controller.getModel();
        if (model) {
          try {
            const n = model.getParameterCount();
            const rows = [];
            for (let i = 0; i < n; i++) {
              const h = model.getParameterId(i);
              const s = h && h.getString ? h.getString() : String(h);
              let def = null;
              try {
                if (model.getParameterDefaultValueByIndex) def = +model.getParameterDefaultValueByIndex(i).toFixed(2);
              } catch (e2) { /* ignore */ }
              rows.push([s, +model.getParameterValueByIndex(i).toFixed(2), def]);
            }
            out.params = rows;
          } catch (e) { out.perr = String(e).slice(0, 60); }
        }
      }
      if (controller) {
        out.currentMouthOpen = controller._currentMouthOpen !== undefined ? +(+controller._currentMouthOpen).toFixed(3) : undefined;
        out.emotion = controller._currentEmotion;
        out.smile = controller._smoothedSmile !== undefined ? +(+controller._smoothedSmile).toFixed(3) : undefined;
        if (controller._smoothedMouthForm !== undefined) out.mouthFormSmoothed = +(+controller._smoothedMouthForm).toFixed(3);
      }
      return out;
    },
    get voice() { return { playing: audio.playing, pending: qItems.length, segs: qSegs.length, broken: qTtsBroken, ctxState: audio.ctx ? audio.ctx.state : 'none' }; },
    get mode() { return document.body.dataset.mode || 'normal'; },
    get busy() { return busy; },
    get micListening() { return micState === 'listening'; },
    get micState() { return micState; },
    get micLang() { return micLang; },
    toggleDock: togglePanels,
    saveView: saveView,
    setState: function (s) { setStatus(s, s, 0); },
    stopSpeech: stopSpeech,
    setMicLang: setMicLang,
    toggleMic: toggleMic,
    startMic: startMic,
    stopMic: stopMic,
    setMuted: setMuted,
    isMuted: function () { return muted; },
    ask: ask,
    speak: speak,
    forceSpeak: function (sec) {
      synthActive = true;
      setStatus('speaking', 'speaking', 0);
      setTimeout(function () {
        synthActive = false;
        synthEnv = 0;
        hideStatus();
      }, Math.max(300, (sec || 2) * 1000));
    }
  };

  applyZoom(DEFAULT_ZOOM);
  boot();
  requestAnimationFrame(frame);
})();
