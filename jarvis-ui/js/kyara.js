(function () {
  const scene = document.getElementById('scene');
  const canvas = document.getElementById('kyara');
  const statusEl = document.getElementById('status');
  const statusText = document.getElementById('statusText');
  const replyEl = document.getElementById('reply');
  const zoomLabel = document.getElementById('zoomLabel');
  const askForm = document.getElementById('ask');
  const sayInput = document.getElementById('say');
  const btnZoomIn = document.getElementById('zoomIn');
  const btnZoomOut = document.getElementById('zoomOut');
  const btnReset = document.getElementById('reset');
  const btnLock = document.getElementById('lock');
  const btnFull = document.getElementById('full');
  const btnMic = document.getElementById('mic');
  const btnStop = document.getElementById('stop');
  const btnVoice = document.getElementById('voice');
  const dock = document.getElementById('dock');

  const ZOOM_MIN = 0.5;
  const ZOOM_MAX = 2.0;
  const ZOOM_STEP = 0.1;
  const DEFAULT_ZOOM = 0.72;
  const DEFAULT_OFFSET_Y = 0.34;
  const STORE_KEY = 'kyara.view.v1';
  const SESSION = 'kyara-ui';
  const SPEAK_GRACE_MS = 400;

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
  let speakingFlag = false;
  let speakEndedAt = 0;
  let chatAbort = null;

  const audio = {
    ctx: null,
    analyser: null,
    data: null,
    source: null,
    el: null,
    playing: false
  };

  const _STATE_EMOTION_MAP = {
    idle: 'neutral',
    listening: 'focused',
    thinking: 'thoughtful',
    queued: 'thoughtful',
    processing: 'focused',
    executing: 'focused',
    acting: 'focused',
    observing: 'curious',
    speaking: 'happy',
    solving: 'happy',
    success: 'happy',
    happy: 'happy',
    excited: 'excited',
    confused: 'confused',
    error: 'concerned'
  };

  function syncCharacterState(state) {
    if (!controller || !controller.setEmotion) return;
    const key = String(state || 'idle').toLowerCase();
    const mapped = _STATE_EMOTION_MAP[key];
    if (mapped) controller.setEmotion(mapped);
  }

  function setStatus(state, text, hold) {
    orbState = state === 'speaking' ? 'solving' : state;
    syncCharacterState(state);
    if (state === 'speaking') {
      speakingFlag = true;
      if (window.kyaraMic && window.kyaraMic.noteSpeaking) window.kyaraMic.noteSpeaking(true);
    } else if (speakingFlag) {
      speakingFlag = false;
      speakEndedAt = performance.now();
      if (window.kyaraMic && window.kyaraMic.noteSpeaking) window.kyaraMic.noteSpeaking(false);
    }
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
    syncCharacterState('idle');
    if (speakingFlag) {
      speakingFlag = false;
      speakEndedAt = performance.now();
      if (window.kyaraMic && window.kyaraMic.noteSpeaking) window.kyaraMic.noteSpeaking(false);
    }
  }

  // Echo guard: true while Kyara's own voice is audible, plus a short grace after it ends.
  function isSpeakingNow() {
    const now = performance.now();
    const active = speakingFlag || audio.playing || synthActive ||
      !!(window.speechSynthesis && window.speechSynthesis.speaking);
    if (active) {
      speakEndedAt = now;
      return true;
    }
    return now - speakEndedAt < SPEAK_GRACE_MS;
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
    if (!replyFollowOn) { return; }
    replyProgrammaticUntil = performance.now() + 120;
    replyEl.scrollTop = replyEl.scrollHeight;
  }

  function replyNearBottom() {
    return replyEl.scrollHeight - replyEl.scrollTop - replyEl.clientHeight <= 28;
  }

  function replyRender(force) {
    const now = performance.now();
    if (!force && now - rr.lastRender < 90) return;
    rr.lastRender = now;
    replyEl.innerHTML = renderMd(rr.target.slice(0, rr.shown));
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
      if (replyFollowOn) replyEl.scrollTop = replyEl.scrollHeight;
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
      replyEl.innerHTML = '';
      replyEl.classList.remove('show');
      replyFollowOn = true;
        return;
    }
    replyEl.innerHTML = renderMd(text);
    replyEl.classList.add('show');
    replyEl.scrollTop = replyEl.scrollHeight;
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
      if (replyFollowOn) replyEl.scrollTop = replyEl.scrollHeight;
        return;
    }
    rr.active = true;
    rr.lastTick = performance.now();
    replyTick();
  }

  replyEl.addEventListener('scroll', function () {
    if (performance.now() < replyProgrammaticUntil) return;
    replyFollowOn = replyNearBottom();
  }, { passive: true });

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
      if (trim.length >= 280) {
        const win = trim.slice(0, 280);
        const cut = win.lastIndexOf(' ');
        const at = cut > 60 ? cut : 280;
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

  function newRequestId() {
    return 'r' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  }

  let stopRequested = false;

  function doStop() {
    const mainBusy = busy;
    if (mainBusy) {
      stopRequested = true;
      if (chatAbort) { try { chatAbort.abort(); } catch (e) { /* ignore */ } }
    }
    try {
      fetch('/api/task/cancel', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session: SESSION })
      }).catch(function () { /* offline is fine; UI already stopped */ });
    } catch (e) { /* ignore */ }
    if (window.kyaraFocus && window.kyaraFocus.stopResearch) {
      try { window.kyaraFocus.stopResearch(); } catch (e) { /* ignore */ }
    }
  }
  window.kyaraStop = doStop;

  let toastTimer = 0;
  let toastEl = null;
  window.kyaraToast = function (message) {
    if (!toastEl) {
      toastEl = document.createElement('div');
      toastEl.style.cssText = 'position:fixed;right:18px;bottom:96px;z-index:60;max-width:320px;padding:10px 14px;' +
        'border-radius:10px;background:rgba(20,22,30,0.92);color:#e8eaf2;font:13px/1.4 system-ui,sans-serif;' +
        'box-shadow:0 6px 24px rgba(0,0,0,0.4);pointer-events:none;opacity:0;transition:opacity .3s;';
      document.body.appendChild(toastEl);
    }
    toastEl.textContent = message;
    toastEl.style.opacity = '1';
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { if (toastEl) toastEl.style.opacity = '0'; }, 8000);
  };
  if (btnStop) btnStop.addEventListener('click', doStop);

  async function ask(text) {
    const msg = (text || '').trim();
    if (!msg) return;
    if (busy) {
      enqueueCommand(msg, newRequestId());
      return;
    }
    busy = true;
    stopRequested = false;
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
    let aborted = false;
    let stalled = false;
    let stallReported = false;

    qTtsBroken = false;
    qStreamDone = false;
    qFinalized = false;
    qFullText = '';
    qPending = '';

    let streamWatchdog = null;
    try {
      const rid = newRequestId();
      chatAbort = new AbortController();
      const res = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: chatAbort.signal,
        body: JSON.stringify({ message: msg, session: SESSION, request_id: rid })
      });
      if (!res.ok || !res.body) throw new Error('stream ' + res.status);
      handle = feedStreamStart('kyara');
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      let finished = false;
      let firstDelta = true;
      let lastActivity = Date.now();
      streamWatchdog = setInterval(function () {
        if (Date.now() - lastActivity > 90000) {
          stalled = true;
          clearInterval(streamWatchdog);
          try { chatAbort.abort(); } catch (e) { /* ignore */ }
          askForm.classList.remove('busy');
          busy = false;
          setStatus('error', 'offline', 3200);
          showReply('Kyara stopped waiting: the response stalled. Please send again.');
          feed('system', null, 'stream stalled after 90s; unlocked for retry');
        }
      }, 5000);
      while (!finished) {
          const r = await reader.read();
          lastActivity = Date.now();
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
      chatAbort = null;
      clearInterval(streamWatchdog);
    } catch (e) {
      if (streamWatchdog) clearInterval(streamWatchdog);
      if (handle) {
        feedStreamEnd(handle);
        handle = null;
      }
      if (e && e.name === 'AbortError') aborted = true;
      else failed = e;
    }

    if (aborted) {
      chatAbort = null;
      askForm.classList.remove('busy');
      busy = false;
      if (stalled) {
        if (!stallReported) {
          stallReported = true;
          setStatus('error', 'offline', 3200);
          showReply('Kyara stopped waiting: the response stalled. Please send again.');
          feed('system', null, 'stream stalled after 90s; unlocked for retry');
        }
      } else {
        setStatus('idle', 'idle', 1200);
        if (stopRequested) {
          showReply('Task stopped.');
          feed('system', null, 'Task stopped');
        } else {
          feed('system', null, 'request cancelled');
        }
        stopRequested = false;
      }
      return;
    }

    if (!answer) {
      try {
        const res = await fetch('/api/chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          signal: chatAbort ? chatAbort.signal : undefined,
          body: JSON.stringify({ message: msg, session: SESSION, speak: false })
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
      if (controller && controller.setEmotion) controller.setEmotion('confused');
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
  let micFastEnds = 0;
  let lastMicEndAt = 0;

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
    rec.continuous = true;
    let lastFinalAt = 0;
    let lastFinalText = '';

    rec.onstart = function () {
      micState = 'listening';
      lastFinalAt = 0;
      lastFinalText = '';
      updateMicUi(true);
      plog('mic_start', { lang: micLang, continuous: true });
      if (window.kyaraMic && window.kyaraMic.reportStarted) window.kyaraMic.reportStarted();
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
        if (now - lastFinalAt < 2500 && text.toLowerCase() === lastFinalText.toLowerCase()) {
          return;
        }
        // Echo guard: drop finals captured while Kyara is speaking so the mic never enqueues her own voice.
        if (isSpeakingNow()) {
          sayInput.value = '';
          return;
        }
        lastFinalAt = now;
        lastFinalText = text;
        sayInput.value = '';
        micFastEnds = 0;
        if (window.kyaraMic && window.kyaraMic.captureAllowed === false) return;
        ask(text);
        if (micDesired && micState === 'listening') {
          setTimeout(function () {
            if (micDesired && micState === 'listening' && !busy && orbState !== 'speaking' && orbState !== 'thinking' && orbState !== 'queued') {
              setStatus('listening', 'listening', 0);
            }
          }, 900);
        }
        if (!micDesired) stopMic();
      }
    };

    rec.onerror = function (ev) {
      const err = ev && ev.error ? ev.error : 'unknown';
      plog('mic_error', { error: err });
      if (err === 'no-speech') {
        if (micDesired) {
          setStatus('idle', 'no speech', 1500);
        }
      } else if (err === 'audio-capture') {
        micDesired = false;
        micFastEnds = 0;
        setStatus('error', 'mic unavailable', 3000);
        feed('system', null, 'microphone capture failed: hardware unavailable');
      } else if (err === 'not-allowed' || err === 'service-not-allowed') {
        micDesired = false;
        micFastEnds = 0;
        setStatus('error', 'mic permission denied', 4000);
        feed('system', null, 'microphone access denied by browser or system');
      } else if (err === 'network') {
        micFastEnds += 1;
        if (micFastEnds >= 4) {
          micDesired = false;
          setStatus('paused', 'paused: network', 5000);
          feed('system', null, 'continuous listening paused after repeated network errors');
        } else {
          setStatus('error', 'mic network error', 3000);
        }
      } else if (err === 'aborted') {
        // Programmatic or intentional stop
      } else {
        setStatus('error', 'mic error: ' + err, 2500);
      }
      micState = 'inactive';
      updateMicUi(false);
      if (window.kyaraMic && window.kyaraMic.reportError) window.kyaraMic.reportError(err);
    };

    rec.onend = function () {
      micState = 'inactive';
      updateMicUi(false);
      plog('mic_end');
      if (!micDesired) return;
      const now = Date.now();
      if (now - lastMicEndAt < 700) {
        micFastEnds += 1;
      } else {
        micFastEnds = 0;
      }
      lastMicEndAt = now;
      if (micFastEnds >= 5) {
        micDesired = false;
        micFastEnds = 0;
        setStatus('paused', 'paused: tap mic', 5000);
        feed('system', null, 'continuous listening paused: recognition kept ending');
        return;
      }
      if (micRestartTimer) clearTimeout(micRestartTimer);
      micRestartTimer = setTimeout(function () {
        if (micDesired && micState === 'inactive') {
          startMic();
        }
      }, 300);
    };

    return rec;
  }

  function startMic() {
    if (micState === 'listening' || micState === 'starting') return true;
    if (!recognition) recognition = initMic();
    if (!recognition) return false;
    micDesired = true;
    micState = 'starting';
    if (!busy) stopSpeech();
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
    if (window.kyaraMic && window.kyaraMic.toggle) {
      window.kyaraMic.toggle();
      return;
    }
    if (micState === 'listening' || micState === 'starting' || btnMic.classList.contains('active')) {
      micFastEnds = 0;
      stopMic();
      setStatus('idle', 'hands-free off', 1800);
      feed('system', null, 'hands-free listening off');
    } else {
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) {
        setStatus('error', 'voice unsupported', 4000);
        feed('system', null, 'this browser has no SpeechRecognition API — use Chrome or Edge for hands-free voice');
        sayInput.focus();
        return;
      }
      if (!startMic()) {
        sayInput.focus();
        return;
      }
      setStatus('listening', 'listening: hands-free', 0);
      feed('system', null, 'hands-free listening on — speak your commands');
    }
  }

  function abortChat() {
    if (!chatAbort) return false;
    try { chatAbort.abort(); } catch (e) { /* ignore */ }
    chatAbort = null;
    return true;
  }

  async function enqueueCommand(text, requestId) {
    const msg = (text || '').trim();
    if (!msg) return;
    const rid = requestId || newRequestId();
    let data = null;
    let res = null;
    try {
      res = await fetch('/api/task/enqueue', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session: SESSION, message: msg, request_id: rid })
      });
      data = await res.json().catch(function () { return null; });
    } catch (e) {
      feed('system', null, 'queue failed: ' + String((e && e.message) || e).slice(0, 80));
      return;
    }
    if (!res || !res.ok || !data || data.ok === false) {
      const reason = String((data && (data.reason || data.error)) || ('enqueue ' + (res ? res.status : 'failed')));
      if (reason === 'duplicate_request_id' || reason === 'duplicate_recent') {
        feed('system', null, 'duplicate ignored');
      } else {
        feed('system', null, 'queue failed: ' + reason.slice(0, 80));
      }
      return;
    }
    const cls = data.classification || 'new_task';
    if (cls === 'control') {
      const act = (data.action && (data.action.action || data.action.type || data.action.status)) || 'control';
      feed('chat', 'user', msg);
      feed('system', null, 'task ' + act);
      setStatus('idle', String(act), 1600);
    } else {
      feed('chat', 'user', msg);
      feed('system', null, 'queued (position ' + (data.position != null ? data.position : '?') + ')');
      setStatus('queued', 'queued', 1600);
      if (controller && controller.setEmotion) controller.setEmotion('thoughtful');
    }
    if (window.kyaraTaskPanel && window.kyaraTaskPanel.refresh) window.kyaraTaskPanel.refresh();
  }

  const TaskPanel = {
    expanded: false,
    lastSeq: 0,
    es: null,
    pollTimer: 0,
    retryTimer: 0,
    status: null,
    el: null,
    init: function () {
      const panel = document.getElementById('taskPanel');
      if (!panel) return;
      this.el = {
        panel: panel,
        toggle: document.getElementById('taskToggle'),
        state: document.getElementById('taskState'),
        active: document.getElementById('taskActive'),
        queue: document.getElementById('taskQueue'),
        pause: document.getElementById('taskPause'),
        resume: document.getElementById('taskResume'),
        cancel: document.getElementById('taskCancel')
      };
      const self = this;
      if (this.el.toggle) {
        this.el.toggle.addEventListener('click', function () { self.setExpanded(!self.expanded); });
      }
      if (this.el.pause) this.el.pause.addEventListener('click', function () { self.command('pause'); });
      if (this.el.resume) this.el.resume.addEventListener('click', function () { self.command('resume'); });
      if (this.el.cancel) this.el.cancel.addEventListener('click', function () { self.command('cancel'); });
      this.refresh();
    },
    setExpanded: function (on) {
      this.expanded = !!on;
      if (!this.el) return;
      this.el.panel.classList.toggle('collapsed', !this.expanded);
      if (this.el.toggle) this.el.toggle.setAttribute('aria-expanded', this.expanded ? 'true' : 'false');
      if (this.expanded) {
        this.refresh();
        if (!this.es) this.startPolling();
      } else {
        this.stopPolling();
      }
    },
    refresh: async function () {
      let data = null;
      try {
        const res = await fetch('/api/task/status?session=' + encodeURIComponent(SESSION));
        if (!res.ok) throw new Error('status ' + res.status);
        data = await res.json();
      } catch (e) {
        if (this.el && this.el.state) this.el.state.textContent = 'offline';
        return;
      }
      this.status = data || null;
      this.render();
      if (!this.es) this.startSse();
    },
    render: function () {
      if (!this.el) return;
      const st = this.status || {};
      const active = st.active || null;
      const cp = st.checkpoint || null;
      const queue = st.queue || [];
      let status = active ? String(active.status || 'active') : '';
      if (active && active.waiting_approval) status = 'awaiting approval';
      else if (active && active.resuming) status = 'resuming';
      this.el.state.textContent = active ? status : (cp && cp.status === 'checkpointed' ? 'checkpointed' : (queue.length ? 'queued ' + queue.length : 'idle'));

      if (active) {
        const steps = active.steps || [];
        const b = active.budget || {};
        const metaParts = [];
        if (active.phase) metaParts.push('phase: ' + active.phase);
        if (b.current_budget) metaParts.push('budget: ' + (b.rounds_used || 0) + '/' + b.current_budget + 'r');
        if (b.complexity) metaParts.push(b.complexity);
        const doneCount = steps.filter(function (s) { return s && (s.status === 'done' || s.status === 'completed'); }).length;
        const pendCount = steps.filter(function (s) { return s && (s.status === 'running' || s.status === 'pending'); }).length;
        if (steps.length) metaParts.push('steps: ' + doneCount + ' done, ' + pendCount + ' active');
        let html = '<div class="task-active"><div class="task-row"><span class="task-name">' +
          escHtml(active.title || active.id || 'task') + '</span><span class="task-badge" data-s="' +
          escHtml(status) + '">' + escHtml(status) + '</span></div>';
        if (metaParts.length) {
          html += '<div class="task-detail">' + escHtml(metaParts.join(' · ')) + '</div>';
        }
        if (steps.length) {
          html += '<ul class="task-steps">';
          for (let i = 0; i < steps.length; i++) {
            const s = steps[i] || {};
            const cur = s.status === 'running' || s.status === 'active' || s.status === 'current';
            html += '<li class="' + (cur ? 'cur' : '') + '" data-s="' + escHtml(s.status || '') + '">' +
              '<span class="task-step-name">' + escHtml(s.name || '') + '</span>' +
              (s.detail ? '<span class="task-step-detail">' + escHtml(String(s.detail).slice(0, 90)) + '</span>' : '') +
              '</li>';
          }
          html += '</ul>';
        } else if (active.detail) {
          html += '<div class="task-detail">' + escHtml(String(active.detail).slice(0, 140)) + '</div>';
        }
        html += '</div>';
        this.el.active.innerHTML = html;
      } else if (cp && (cp.status === 'checkpointed' || cp.status === 'provider_blocked' || cp.status === 'awaiting_approval')) {
        const b = cp.budget || {};
        const doneN = (cp.completed_steps || []).length;
        const pendN = (cp.pending_steps || []).length;
        const info = 'checkpoint (' + cp.status + ') · ' + doneN + ' done, ' + pendN + ' pending · budget ' + (b.rounds_used || 0) + '/' + (b.current_budget || '?') + 'r';
        this.el.active.innerHTML = '<div class="task-active"><div class="task-detail">' + escHtml(info) + '</div></div>';
      } else {
        this.el.active.innerHTML = '<div class="task-empty">no active task</div>';
      }

      let qhtml = '';
      for (let i = 0; i < queue.length; i++) {
        const q = queue[i] || {};
        qhtml += '<li><span class="task-qpos">' + (i + 1) + '</span>' +
          escHtml(String(q.message || '').slice(0, 90)) + '</li>';
      }
      this.el.queue.innerHTML = qhtml;

      const running = !!active && status === 'running';
      const paused = !!active && status === 'paused';
      if (this.el.pause) this.el.pause.hidden = !running;
      if (this.el.resume) this.el.resume.hidden = !paused;
      if (this.el.cancel) this.el.cancel.hidden = !active;
      const off = !active;
      [this.el.pause, this.el.resume, this.el.cancel].forEach(function (b) {
        if (b) b.classList.toggle('off', off);
      });
    },
    command: async function (kind) {
      if (kind === 'cancel') {
        const ok = window.confirm('Cancel the active task? Cancel takes effect at the next step boundary; a running native action cannot be forcibly stopped.');
        if (!ok) return;
      }
      let data = null;
      let res = null;
      try {
        res = await fetch('/api/task/' + kind, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ session: SESSION })
        });
        data = await res.json().catch(function () { return null; });
      } catch (e) {
        feed('system', null, 'task ' + kind + ' failed: ' + String((e && e.message) || e).slice(0, 80));
        return;
      }
      if (!res || !res.ok || !data || data.ok === false) {
        const reason = String((data && (data.reason || data.error)) || ('task ' + kind + ' ' + (res ? res.status : 'failed')));
        if (reason === 'no_active_task') {
          if (this.el) {
            [this.el.pause, this.el.resume, this.el.cancel].forEach(function (b) {
              if (b) b.classList.add('off');
            });
          }
          feed('system', null, 'no active task');
        } else {
          feed('system', null, 'task ' + kind + ' failed: ' + reason.slice(0, 80));
        }
        return;
      }
      if (kind === 'cancel') {
        abortChat();
        feed('system', null, 'cancel requested — effective at next step boundary; a running native action cannot be forcibly stopped');
      } else {
        feed('system', null, 'task ' + kind + ' requested');
      }
      this.refresh();
    },
    startSse: function () {
      if (typeof window.EventSource !== 'function') {
        this.startPolling();
        return;
      }
      const self = this;
      let es = null;
      try {
        es = new EventSource('/api/task/events?session=' + encodeURIComponent(SESSION) + '&since=' + this.lastSeq);
      } catch (e) {
        this.startPolling();
        return;
      }
      this.es = es;
      es.onmessage = function (ev) {
        let data = null;
        try { data = JSON.parse(ev.data); } catch (e) { data = null; }
        if (data && typeof data.seq === 'number' && data.seq > self.lastSeq) self.lastSeq = data.seq;
        if (data && data.type === 'system' && data.message) {
          try { window.kyaraToast && window.kyaraToast(data.message); } catch (e) { /* ignore */ }
        }
        self.refresh();
      };
      es.onerror = function () {
        try { es.close(); } catch (e) { /* ignore */ }
        if (self.es === es) self.es = null;
        if (self.expanded) self.startPolling();
        if (self.retryTimer) clearTimeout(self.retryTimer);
        self.retryTimer = setTimeout(function () {
          self.retryTimer = 0;
          if (!self.es) self.startSse();
        }, 30000);
      };
    },
    startPolling: function () {
      if (this.pollTimer) return;
      const self = this;
      this.pollTimer = setInterval(function () {
        if (!self.expanded) return;
        self.refresh();
      }, 3000);
    },
    stopPolling: function () {
      if (!this.pollTimer) return;
      clearInterval(this.pollTimer);
      this.pollTimer = 0;
    }
  };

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
  const micLangSel = document.getElementById('micLang');
  if (micLangSel) {
    const savedLang = localStorage.getItem('kyaraMicLang');
    if (savedLang === 'en-IN' || savedLang === 'hi-IN') setMicLang(savedLang);
    micLangSel.value = micLang;
    micLangSel.addEventListener('change', function () {
      setMicLang(micLangSel.value);
      localStorage.setItem('kyaraMicLang', micLang);
    });
  }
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
    speak: speak,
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
    get emotion() { return controller && controller._currentEmotion ? controller._currentEmotion : 'neutral'; },
    setEmotion: function (e) { if (controller && controller.setEmotion) controller.setEmotion(String(e || 'neutral')); return window.kyara.emotion; },
    analyzeText: function (t) { return controller && controller.analyzeAiText ? controller.analyzeAiText(String(t || '')) : null; },
    get face() {
      if (!controller) return null;
      return {
        smile: +(+controller._smoothedSmile).toFixed(3),
        mouthForm: +(+controller._smoothedMouthForm).toFixed(3),
        cheek: controller._smoothedCheek !== undefined ? +(+controller._smoothedCheek).toFixed(3) : undefined,
        headTilt: +(+controller._headTilt).toFixed(3),
        headTurn: +(+controller._headTurn).toFixed(3),
        eyeX: +(+controller._smoothedEyeX).toFixed(3),
        eyeY: +(+controller._smoothedEyeY).toFixed(3)
      };
    },
    get mic() { return { state: micState, desired: micDesired, lang: micLang, continuous: !!(recognition && recognition.continuous), fastEnds: micFastEnds, restartTimer: !!micRestartTimer }; },
    get recognition() { return recognition; },
    toggleMic: toggleMic,
    startMic: startMic,
    stopMic: stopMic,
    unlockAudio: unlockAudio,
    setMuted: setMuted,
    isMuted: function () { return muted; },
    ask: ask,
    enqueueCommand: enqueueCommand,
    abortChat: abortChat,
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

  window.kyaraTaskPanel = TaskPanel;

  applyZoom(DEFAULT_ZOOM);
  TaskPanel.init();
  boot();
  requestAnimationFrame(frame);
})();
