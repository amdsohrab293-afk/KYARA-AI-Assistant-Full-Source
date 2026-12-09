(function () {
  const askForm = document.getElementById('ask');
  const btnMic = document.getElementById('mic');
  const sayInput = document.getElementById('say');
  const replyEl = document.getElementById('reply');

  const TARGET_RATE = 16000;
  const SILENCE_MS = 900;
  const MIN_SPEECH_MS = 250;
  const MAX_MS = 15000;
  const RMS_GATE = 0.012;

  let state = 'idle';
  let stream = null;
  let ctx = null;
  let source = null;
  let proc = null;
  let chunks = [];
  let totalSamples = 0;
  let speechMs = 0;
  let silenceMs = 0;
  let elapsedMs = 0;
  let sawSpeech = false;
  let stopping = false;
  let lastError = '';
  let recognition = null;
  let usingRecognition = false;

  function setState(next, detail) {
    state = next;
    askForm.dataset.mic = next;
    btnMic.classList.toggle('active', next === 'listening');
    btnMic.classList.toggle('busy', next === 'processing');
    if (next === 'error') lastError = detail || 'voice input failed';
    if (window.kyaraFeed && (next === 'error' || next === 'recognised')) {
      window.kyaraFeed.push({ ch: 'voice', text: next === 'error' ? lastError : 'voice: ' + (detail || '') });
    }
  }

  function showError(msg) {
    setState('error', msg);
    if (replyEl) {
      replyEl.textContent = msg;
      replyEl.classList.add('show');
    }
  }

  function clearError() {
    if (replyEl && state !== 'error') return;
    if (replyEl) replyEl.classList.remove('show');
  }

  async function ensureStream() {
    if (stream && stream.active && stream.getAudioTracks().some(function (t) { return t.readyState === 'live'; })) {
      return stream;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error('microphone API unavailable in this browser');
    }
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true }
    });
    return stream;
  }

  function encodeWav(samples, rate) {
    const len = samples.length;
    const buf = new ArrayBuffer(44 + len * 2);
    const view = new DataView(buf);
    const w = function (off, s) {
      for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i));
    };
    w(0, 'RIFF');
    view.setUint32(4, 36 + len * 2, true);
    w(8, 'WAVE');
    w(12, 'fmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, rate, true);
    view.setUint32(28, rate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    w(36, 'data');
    view.setUint32(40, len * 2, true);
    let off = 44;
    for (let i = 0; i < len; i++) {
      let s = samples[i];
      s = s < -1 ? -1 : s > 1 ? 1 : s;
      view.setInt16(off, s < 0 ? s * 0x8000 : s * 0x7fff, true);
      off += 2;
    }
    return buf;
  }

  function flatten() {
    const out = new Float32Array(totalSamples);
    let o = 0;
    for (let i = 0; i < chunks.length; i++) {
      out.set(chunks[i], o);
      o += chunks[i].length;
    }
    return out;
  }

  function teardown() {
    if (proc) {
      try { proc.disconnect(); } catch (e) { /* ignore */ }
      proc.onaudioprocess = null;
      proc = null;
    }
    if (source) {
      try { source.disconnect(); } catch (e) { /* ignore */ }
      source = null;
    }
    if (ctx) {
      try { ctx.close(); } catch (e) { /* ignore */ }
      ctx = null;
    }
  }

  async function transcribe(wav) {
    const res = await fetch('/api/stt', {
      method: 'POST',
      headers: { 'Content-Type': 'audio/wav' },
      body: wav
    });
    let data = null;
    try {
      data = await res.json();
    } catch (e) {
      data = null;
    }
    if (!res.ok) {
      const msg = (data && data.error) || ('stt http ' + res.status);
      throw new Error(msg);
    }
    if (data && data.error) throw new Error(String(data.error));
    return (data && data.text) || '';
  }

  function browserRecognition() {
    return new Promise(function (resolve, reject) {
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) {
        reject(new Error('no speech recognition available'));
        return;
      }
      let done = false;
      const rec = new SR();
      recognition = rec;
      rec.lang = 'en-IN';
      rec.interimResults = false;
      rec.continuous = false;
      rec.maxAlternatives = 1;
      const finish = function (fn, arg) {
        if (done) return;
        done = true;
        recognition = null;
        try { rec.abort(); } catch (e) { /* ignore */ }
        fn(arg);
      };
      rec.onresult = function (ev) {
        const t = ev.results && ev.results[0] && ev.results[0][0] ? ev.results[0][0].transcript : '';
        finish(resolve, t);
      };
      rec.onerror = function (ev) {
        finish(reject, new Error('speech recognition: ' + (ev.error || 'error')));
      };
      rec.onend = function () {
        finish(reject, new Error('speech recognition ended without result'));
      };
      try {
        rec.start();
      } catch (e) {
        finish(reject, new Error('speech recognition could not start'));
      }
    });
  }

  async function finishCapture() {
    if (stopping) return;
    stopping = true;
    teardown();

    const samples = flatten();
    chunks = [];
    totalSamples = 0;

    if (!sawSpeech || speechMs < MIN_SPEECH_MS || samples.length < TARGET_RATE * 0.2) {
      setState('idle');
      stopping = false;
      showError('no speech detected - try again');
      return;
    }

    setState('processing');
    const wav = encodeWav(samples, TARGET_RATE);

    let text = '';
    let backendErr = null;
    try {
      text = await transcribe(wav);
    } catch (e) {
      backendErr = e;
    }

    if (!text) {
      try {
        text = await browserRecognition();
      } catch (e) {
        const reason = backendErr ? backendErr.message : e.message;
        setState('idle');
        stopping = false;
        showError('transcription failed: ' + reason);
        return;
      }
    }

    text = (text || '').trim();
    if (!text) {
      setState('idle');
      stopping = false;
      showError('could not recognise speech - try again');
      return;
    }

    setState('recognised', text);
    if (sayInput) sayInput.value = '';
    stopping = false;
    if (window.kyara && window.kyara.ask) {
      window.kyara.ask(text, 'voice');
    }
  }

  async function start() {
    if (state === 'listening') {
      finishCapture();
      return;
    }
    if (state === 'processing') return;

    clearError();
    setState('listening');

    let s;
    try {
      s = await ensureStream();
    } catch (e) {
      const name = e && e.name ? e.name : '';
      let msg = 'microphone unavailable';
      if (name === 'NotAllowedError' || name === 'SecurityError') msg = 'microphone permission denied - allow it in the browser';
      else if (name === 'NotFoundError' || name === 'DevicesNotFoundError') msg = 'no microphone device found';
      else if (name === 'NotReadableError') msg = 'microphone is in use by another app';
      else if (e && e.message) msg = e.message;
      setState('idle');
      showError(msg);
      return;
    }

    const AC = window.AudioContext || window.webkitAudioContext;
    try {
      ctx = new AC({ sampleRate: TARGET_RATE });
    } catch (e) {
      ctx = new AC();
    }
    if (ctx.state === 'suspended') {
      try { await ctx.resume(); } catch (e) { /* ignore */ }
    }

    source = ctx.createMediaStreamSource(s);
    proc = ctx.createScriptProcessor(4096, 1, 1);

    chunks = [];
    totalSamples = 0;
    speechMs = 0;
    silenceMs = 0;
    elapsedMs = 0;
    sawSpeech = false;
    stopping = false;

    const blockMs = (4096 / ctx.sampleRate) * 1000;

    proc.onaudioprocess = function (ev) {
      if (stopping) return;
      const input = ev.inputBuffer.getChannelData(0);
      const copy = new Float32Array(input.length);
      copy.set(input);
      chunks.push(copy);
      totalSamples += copy.length;
      elapsedMs += blockMs;

      let sum = 0;
      for (let i = 0; i < copy.length; i++) sum += copy[i] * copy[i];
      const rms = Math.sqrt(sum / copy.length);

      if (rms > RMS_GATE) {
        sawSpeech = true;
        speechMs += blockMs;
        silenceMs = 0;
      } else if (sawSpeech) {
        silenceMs += blockMs;
      }

      if (sawSpeech && silenceMs >= SILENCE_MS) {
        finishCapture();
        return;
      }
      if (elapsedMs >= MAX_MS) finishCapture();
    };

    source.connect(proc);
    proc.connect(ctx.destination);
  }

  function stop() {
    if (state === 'listening') finishCapture();
    if (recognition) {
      try { recognition.abort(); } catch (e) { /* ignore */ }
      recognition = null;
    }
  }

  if (btnMic) {
    btnMic.addEventListener('click', function (e) {
      e.preventDefault();
      start();
    });
  }

  window.kyaraVoice = {
    get state() { return state; },
    get error() { return lastError; },
    start: start,
    stop: stop,
    toggle: function () { return state === 'listening' ? stop() : start(); }
  };
})();
