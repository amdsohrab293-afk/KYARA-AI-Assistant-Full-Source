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

  function showReply(text) {
    replyEl.textContent = text;
    replyEl.classList.toggle('show', !!text);
  }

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

  const ASK_KEY = 'kyara.ask.v1';
  let askX = 0;
  let askY = 0;
  let askLocked = false;
  let askDragging = false;
  let askDragSX = 0;
  let askDragSY = 0;
  let askBaseX = 0;
  let askBaseY = 0;

  function applyAskPos() {
    askForm.style.setProperty('--ask-x', askX + 'px');
    askForm.style.setProperty('--ask-y', askY + 'px');
    const posEl = document.getElementById('setPos');
    if (posEl) posEl.textContent = Math.round(askX) + ', ' + Math.round(askY);
  }

  function saveAsk() {
    try {
      localStorage.setItem(ASK_KEY, JSON.stringify({ x: askX, y: askY, locked: askLocked }));
    } catch (e) {
      /* storage unavailable */
    }
  }

  function syncAskLock() {
    const b = document.getElementById('setLock');
    if (b) {
      b.textContent = askLocked ? 'unlock position' : 'lock position';
      b.classList.toggle('on', askLocked);
    }
    askForm.classList.toggle('ask-locked', askLocked);
  }

  function loadAsk() {
    try {
      const raw = localStorage.getItem(ASK_KEY);
      if (raw) {
        const v = JSON.parse(raw);
        if (v && typeof v === 'object') {
          const x = Number(v.x);
          const y = Number(v.y);
          if (isFinite(x)) askX = Math.max(-600, Math.min(600, x));
          if (isFinite(y)) askY = Math.max(-600, Math.min(600, y));
          askLocked = !!v.locked;
        }
      }
    } catch (e) {
      /* ignore */
    }
    applyAskPos();
    syncAskLock();
  }

  function toggleAskLock() {
    askLocked = !askLocked;
    syncAskLock();
    saveAsk();
  }

  function resetAskPos() {
    askX = 0;
    askY = 0;
    applyAskPos();
    saveAsk();
  }

  function openSettings(open) {
    const p = document.getElementById('settingsPanel');
    if (!p) return;
    const show = open === undefined ? !p.classList.contains('show') : !!open;
    p.classList.toggle('show', show);
    p.setAttribute('aria-hidden', show ? 'false' : 'true');
    const b = document.getElementById('settings');
    if (b) b.classList.toggle('on', show);
  }

  function initAskDrag() {
    askForm.addEventListener('pointerdown', function (e) {
      if (askLocked) return;
      const tag = (e.target && e.target.tagName) || '';
      if (tag === 'INPUT' || tag === 'BUTTON' || tag === 'SVG' || tag === 'PATH') return;
      askDragging = true;
      askDragSX = e.clientX;
      askDragSY = e.clientY;
      askBaseX = askX;
      askBaseY = askY;
      askForm.classList.add('dragging');
      try { askForm.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
    });

    askForm.addEventListener('pointermove', function (e) {
      if (!askDragging) return;
      askX = Math.max(-600, Math.min(600, askBaseX + (e.clientX - askDragSX)));
      askY = Math.max(-600, Math.min(600, askBaseY + (e.clientY - askDragSY)));
      applyAskPos();
    });

    const endDrag = function () {
      if (!askDragging) return;
      askDragging = false;
      askForm.classList.remove('dragging');
      saveAsk();
    };
    askForm.addEventListener('pointerup', endDrag);
    askForm.addEventListener('pointercancel', endDrag);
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

  function stopSpeech() {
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
    try {
      if (window.speechSynthesis) window.speechSynthesis.cancel();
    } catch (e) { /* ignore */ }
  }

  function speakSynth(text) {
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
        setStatus('speaking', 'speaking', 0);
      };
      u.onboundary = function () {
        synthEnv = 0.92;
      };
      u.onend = function () {
        synthActive = false;
        synthEnv = 0;
        hideStatus();
      };
      u.onerror = function () {
        synthActive = false;
        synthEnv = 0;
        hideStatus();
      };
      window.speechSynthesis.speak(u);
    } catch (e) {
      hideStatus();
    }
  }

  async function speak(text) {
    if (!voiceOn || !text) return;
    stopSpeech();
    unlockAudio();
    try {
      const res = await fetch('/api/tts/audio', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: text })
      });
      if (!res.ok) throw new Error('tts ' + res.status);
      const buf = await res.arrayBuffer();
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
      speakSynth(text);
    }
  }

  async function ask(text, source) {
    const msg = (text || '').trim();
    if (!msg || busy) return;
    busy = true;
    showReply('');
    setStatus('thinking', 'thinking', 0);
    askForm.classList.add('busy');
    feed(source === 'voice' ? 'voice' : 'chat', 'user', msg);

    let answer = '';
    let handle = null;
    let failed = null;

    try {
      const res = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: msg, session: 'kyara-ui' })
      });
      if (!res.ok || !res.body) throw new Error('stream ' + res.status);
      handle = feedStreamStart('kyara');
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      let finished = false;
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
          if (ev.event === 'delta') {
            const t = (ev.data && ev.data.text) || '';
            if (t) {
              answer += t;
              feedStreamAppend(handle, t);
            }
          } else if (ev.event === 'done') {
            finished = true;
          } else if (ev.event === 'error') {
            throw new Error((ev.data && (ev.data.error || ev.data.text)) || 'stream error');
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
    }

    if (!answer) {
      const detail = failed && failed.message ? failed.message : 'no response';
      setStatus('error', 'offline', 3200);
      showReply('Kyara could not answer: ' + detail);
      feed('system', null, 'request failed: ' + detail);
      askForm.classList.remove('busy');
      busy = false;
      return;
    }

    showReply(cleanText(answer));
    if (controller && controller.analyzeAiText) controller.analyzeAiText(answer);
    askForm.classList.remove('busy');
    busy = false;
    if (voiceOn) {
      await speak(answer);
    } else {
      setStatus('speaking', 'speaking', 0);
      setTimeout(function () { hideStatus(); }, 1200);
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
        return m.getParameterValueByIndex(i);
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

    zoom += (zoomTarget - zoom) * 0.14;
    if (synthActive) {
      synthEnv = 0.30 + 0.50 * Math.abs(Math.sin(now / 1000 * 9.5));
    } else {
      synthEnv *= 0.86;
    }

    if (ready && controller && !document.hidden) {
      controller.setUserZoom(zoom);
      controller.setUserOffset(offsetX, offsetY);
      const vol = ttsVolume();
      controller.updateFrame(dt, orbState, mouseX, mouseY, vol, audio.playing || synthActive);
      controller.draw(canvas.width, canvas.height);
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

  const btnSettings = document.getElementById('settings');
  if (btnSettings) btnSettings.addEventListener('click', function () { openSettings(); });
  const setClose = document.getElementById('setClose');
  if (setClose) setClose.addEventListener('click', function () { openSettings(false); });
  const setLock = document.getElementById('setLock');
  if (setLock) setLock.addEventListener('click', toggleAskLock);
  const setReset = document.getElementById('setReset');
  if (setReset) setReset.addEventListener('click', resetAskPos);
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
    else if (e.key === 'm' || e.key === 'M') { if (window.kyaraVoice) window.kyaraVoice.toggle(); }
    else if (e.key === 'v' || e.key === 'V') btnVoice.click();
    else if (e.key === 's' || e.key === 'S') openSettings();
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
    toggleDock: togglePanels,
    saveView: saveView,
    get askPos() { return { x: askX, y: askY, locked: askLocked }; },
    get settingsShown() { return document.getElementById('settingsPanel').classList.contains('show'); },
    openSettings: openSettings,
    toggleAskLock: toggleAskLock,
    resetAskPos: resetAskPos,
    setState: function (s) { setStatus(s, s, 0); },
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
  loadAsk();
  initAskDrag();
  boot();
  requestAnimationFrame(frame);
})();
