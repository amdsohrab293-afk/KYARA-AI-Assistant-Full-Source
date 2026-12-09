/* Kyara microphone controller — single source of truth for mic ON/OFF.
 *
 * Backend (port 8802, proxied through the UI server) owns the persistent state:
 *   GET  /api/mic/state?session=<id>
 *   POST /api/mic/state  {session, action}
 * and publishes `mic_state` events on the session event stream.
 *
 * This module never opens its own MediaStream or SpeechRecognition instance: it
 * drives the one recognition instance that kyara.js already owns (startMic /
 * stopMic), so switching modes or re-clicking can never create duplicates.
 */
(function () {
  'use strict';
  if (window.kyaraMic) return;

  var SESSION = 'kyara-ui';
  var API = '/api/mic/state';
  var RETRYABLE = { 'audio-capture': 1, 'network': 1, 'aborted': 0 };

  var st = {
    session: SESSION, enabled: false, status: 'off', speaking: false,
    capture_active: false, capture_allowed: false, stream_id: '', error: '', updated_at: 0
  };

  var es = null, lastSeq = 0, esRetry = 0, pollTimer = 0;
  var reconcileTimer = 0, lastWant = null;
  var speakingPosted = null, speakingTimer = 0;
  var retryCount = 0, retryTimer = 0;
  var lastError = '';

  var btnMain = document.getElementById('mic');
  var btnFocus = document.getElementById('focusMicBtn');

  /* ---------------- rendering ---------------- */
  function render() {
    var on = !!st.enabled;
    var err = !!st.error;
    var listening = on && st.capture_allowed && !err;

    [btnMain, btnFocus].forEach(function (b) {
      if (!b) return;
      b.classList.toggle('active', on);
      b.classList.toggle('mic-error', err);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
      b.title = err
        ? 'microphone error: ' + st.error
        : (on ? 'Microphone ON — click to turn off' : 'Microphone OFF — click to turn on');
    });

    var k = window.kyara;
    if (!k || !k.setStatus) return;
    if (err) {
      k.setStatus('error', 'mic error', 3200);
    } else if (listening && !k.busy && !st.speaking) {
      k.setStatus('listening', 'listening', 0);
    }
  }

  /* ---------------- capture reconciliation ---------------- */
  function reconcile() {
    var want = !!(st.enabled && st.capture_allowed);
    if (want === lastWant) return;
    lastWant = want;
    if (reconcileTimer) clearTimeout(reconcileTimer);
    reconcileTimer = setTimeout(function () {
      reconcileTimer = 0;
      var k = window.kyara;
      if (!k || !k.startMic) return;
      if (want) {
        if (!k.micListening && k.micState !== 'starting') k.startMic();
      } else {
        if (k.micListening || k.micState === 'starting' || k.micState === 'stopping') k.stopMic();
      }
    }, 200);
  }

  function apply(view) {
    if (!view || typeof view.enabled !== 'boolean') return;
    /* SSE through the proxy can deliver a stale snapshot after a fresher
       response (observed live: an old enable event landed after a newer
       toggle-off). updated_at is monotonic per session, so the newest view
       always wins and replays/reordering are harmless. */
    var incoming = view.updated_at || 0;
    if (st.updated_at && incoming && incoming < st.updated_at) return;
    st = {
      session: view.session || SESSION,
      enabled: !!view.enabled,
      status: view.status || (view.enabled ? 'listening' : 'off'),
      speaking: !!view.speaking,
      capture_active: !!view.capture_active,
      capture_allowed: !!view.capture_allowed,
      stream_id: view.stream_id || '',
      error: view.error || '',
      updated_at: view.updated_at || 0
    };
    render();
    reconcile();
  }

  /* ---------------- backend calls ---------------- */
  function post(action) {
    return fetch(API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session: SESSION, action: action })
    }).then(function (r) { return r.json(); }).then(function (data) {
      apply(data);
      return data;
    }).catch(function () { return null; });
  }

  function sync() {
    return fetch(API + '?session=' + encodeURIComponent(SESSION))
      .then(function (r) { return r.json(); })
      .then(function (data) { apply(data); return data; })
      .catch(function () { return null; });
  }

  /* ---------------- event stream ---------------- */
  function startStream() {
    if (typeof window.EventSource !== 'function') { startPoll(); return; }
    try {
      es = new EventSource('/api/task/events?session=' + encodeURIComponent(SESSION) + '&since=' + lastSeq);
    } catch (e) { startPoll(); return; }
    es.onmessage = function (ev) {
      var d = null;
      try { d = JSON.parse(ev.data); } catch (e) { return; }
      if (!d) return;
      if (typeof d.seq === 'number' && d.seq > lastSeq) lastSeq = d.seq;
      if (d.type === 'mic_state') apply(d);
    };
    es.onerror = function () {
      try { es.close(); } catch (e) { /* ignore */ }
      es = null;
      startPoll();
      esRetry = Math.min(8000, (esRetry || 500) * 2);
      setTimeout(function () { if (!es) startStream(); }, esRetry);
    };
  }

  function startPoll() {
    if (pollTimer) return;
    pollTimer = setInterval(function () { if (!es) sync(); }, 4000);
  }

  /* ---------------- speaking (echo protection) ---------------- */
  function noteSpeaking(on) {
    on = !!on;
    if (speakingPosted === on) return;
    speakingPosted = on;
    if (speakingTimer) clearTimeout(speakingTimer);
    speakingTimer = setTimeout(function () {
      speakingTimer = 0;
      post(on ? 'speaking_start' : 'speaking_end');
    }, 120);
  }

  /* ---------------- error / retry ---------------- */
  function reportError(err) {
    /* An intentionally stopped mic ('off' click, mode switch) makes the
       recognition fire 'aborted' — that is not an error. Never record one
       while the user has the mic off, so the status lands on MIC OFF. */
    if (!st.enabled) return;
    lastError = String(err || 'microphone error');
    post('error');
    if (RETRYABLE[lastError] && st.enabled && retryCount < 3) {
      retryCount += 1;
      if (retryTimer) clearTimeout(retryTimer);
      retryTimer = setTimeout(function () {
        retryTimer = 0;
        post('clear_error').then(function () {
          var k = window.kyara;
          if (k && k.startMic && st.enabled) k.startMic();
        });
      }, 1200 * retryCount);
    }
  }

  function reportStarted() {
    retryCount = 0;
    if (st.error) post('clear_error');
  }

  /* ---------------- public toggle ---------------- */
  function toggle() {
    if (window.kyara && window.kyara.unlockAudio) { try { window.kyara.unlockAudio(); } catch (e) {} }
    return post('toggle').then(function (data) {
      if (!data) return null;
      var k = window.kyara;
      if (data.enabled) {
        if (k && k.setStatus) k.setStatus('listening', 'listening: hands-free', 0);
      } else {
        if (k && k.setStatus) k.setStatus('idle', 'mic off', 1800);
      }
      return data;
    });
  }

  function setEnabled(v) { return post(v ? 'on' : 'off'); }

  /* ---------------- boot ---------------- */
  function bind() {
    if (btnFocus) {
      btnFocus.addEventListener('click', function (e) { e.preventDefault(); toggle(); });
    }
    sync().then(function () {
      startStream();
      render();
      reconcile();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bind);
  } else {
    bind();
  }

  window.kyaraMic = {
    get state() { return st; },
    get enabled() { return !!st.enabled; },
    get captureAllowed() { return !!(st.enabled && st.capture_allowed); },
    get status() { return st.status; },
    get error() { return st.error; },
    get streamId() { return st.stream_id; },
    toggle: toggle,
    setEnabled: setEnabled,
    sync: sync,
    noteSpeaking: noteSpeaking,
    reportError: reportError,
    reportStarted: reportStarted,
    _post: post
  };
})();
