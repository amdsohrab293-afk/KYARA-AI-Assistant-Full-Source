/* Kyara Control Center — API Hub panel (read-only viewer).
 *
 * Reads the backend through the UI proxy:
 *   GET /api/apihub/status   -> providers, caps, usage, cache, audit, mode
 *   GET /api/apihub/audit    -> recent call history (no params, no bodies)
 *
 * Nothing here can enable a provider, change a cap or trigger a call. Every
 * value is rendered from the backend payload; a missing endpoint is reported
 * as missing rather than guessed.
 */
(function () {
  'use strict';
  if (window.kyaraApiHub) return;

  var panel = document.getElementById('hubPanel');
  var openBtn = document.getElementById('hubOpen');
  var closeBtn = document.getElementById('hubClose');
  var refreshBtn = document.getElementById('hubRefresh');
  var providersEl = document.getElementById('hubProviders');
  var providersState = document.getElementById('hubProvidersState');
  var providerCount = document.getElementById('hubProviderCount');
  var policyEl = document.getElementById('hubPolicy');
  var guardEl = document.getElementById('hubGuard');
  var privacyEl = document.getElementById('hubPrivacy');
  var historyEl = document.getElementById('hubHistory');
  var historyState = document.getElementById('hubHistoryState');
  var historyCount = document.getElementById('hubHistoryCount');
  var footNote = document.getElementById('hubFootNote');

  var data = { status: null, audit: [] };
  var busy = false;

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function state(el, text, isErr) {
    if (!el) return;
    if (!text) { el.hidden = true; el.textContent = ''; el.classList.remove('err'); return; }
    el.hidden = false;
    el.textContent = text;
    el.classList.toggle('err', !!isErr);
  }

  function flag(on, yes, no) {
    return '<span class="hubFlag" data-on="' + (on ? '1' : '0') + '">' + esc(on ? yes : no) + '</span>';
  }

  function renderProviders() {
    var st = data.status || {};
    var list = st.providers || [];
    providerCount.textContent = list.length ? '(' + list.length + ')' : '';
    if (!list.length) {
      providersEl.innerHTML = '';
      state(providersState, 'no providers in the catalog', false);
      return;
    }
    state(providersState, '', false);
    var usage = st.usage || {};
    var html = '';
    for (var i = 0; i < list.length; i++) {
      var p = list[i] || {};
      var caps = p.caps || {};
      var u = usage[p.id] || {};
      var used = u.used || {};
      var rem = u.remaining || {};
      var eps = (p.endpoints || []).join(', ') || '—';
      html += '<li class="hubProvider" data-provider="' + esc(p.id) + '">' +
        '<div class="hubRowTop">' +
          '<span class="hubName">' + esc(p.name || p.id) + '</span>' +
          flag(p.enabled === true, 'enabled', 'disabled') +
          flag(p.commercial_ok === true, 'commercial ok', 'commercial blocked') +
        '</div>' +
        '<div class="hubRowMeta">' +
          '<span class="hubHost">' + esc((p.allowed_hosts || []).join(', ') || '—') + '</span>' +
          '<span class="hubCaps">' + esc(caps.requests_per_minute || 0) + '/min · ' +
            esc(caps.requests_per_day || 0) + '/day · ' +
            esc(caps.requests_per_month || 0) + '/month</span>' +
          '<span class="hubTtl">cache ' + esc(p.cache_ttl_s || 0) + 's</span>' +
        '</div>' +
        '<div class="hubRowMeta">' +
          '<span class="hubUsed">used ' + esc(used.requests_per_minute || 0) + ' · ' +
            esc(used.requests_per_day || 0) + ' · ' + esc(used.requests_per_month || 0) + '</span>' +
          '<span class="hubTtl">left ' + esc(rem.requests_per_minute || 0) + ' · ' +
            esc(rem.requests_per_day || 0) + ' · ' + esc(rem.requests_per_month || 0) + '</span>' +
        '</div>' +
        '<div class="hubRowMeta"><span class="hubTtl">endpoints: ' + esc(eps) + '</span></div>' +
        (p.commercial_note ? '<div class="hubNote">' + esc(p.commercial_note) + '</div>' : '') +
        '</li>';
    }
    providersEl.innerHTML = html;
  }

  function renderPolicy() {
    var st = data.status || {};
    var pol = st.policy || {};
    var ssrf = st.ssrf || {};
    var priv = st.privacy || {};
    var rows = [
      ['https only', pol.https_only === true],
      ['redirects followed', pol.allow_redirects === true],
      ['untrusted responses', pol.untrusted === true]
    ];
    var html = '';
    for (var i = 0; i < rows.length; i++) {
      html += '<li><span class="hubKey">' + esc(rows[i][0]) + '</span>' + flag(rows[i][1], 'yes', 'no') + '</li>';
    }
    html += '<li><span class="hubKey">max response</span><span class="hubVal">' + esc(pol.max_response_bytes || 0) + ' bytes</span></li>';
    html += '<li><span class="hubKey">timeout</span><span class="hubVal">' + esc(pol.default_timeout_s || 0) + ' s</span></li>';
    html += '<li><span class="hubKey">retries</span><span class="hubVal">' + esc(pol.max_retries || 0) + '</span></li>';
    policyEl.innerHTML = html;

    var guard = [
      ['mode', ssrf.mode || '—'],
      ['blocked ranges', String((ssrf.blocked_cidrs || []).length)],
      ['metadata hosts', String((ssrf.blocked_metadata_hosts || []).length)],
      ['resolve and pin', ssrf.resolve_and_pin === true ? 'yes' : 'no']
    ];
    var ghtml = '';
    for (var j = 0; j < guard.length; j++) {
      ghtml += '<li><span class="hubKey">' + esc(guard[j][0]) + '</span><span class="hubVal">' + esc(guard[j][1]) + '</span></li>';
    }
    guardEl.innerHTML = ghtml;

    var names = ['send_local_files', 'send_credentials', 'send_conversation_history', 'send_personal_data'];
    var phtml = '';
    for (var k = 0; k < names.length; k++) {
      phtml += '<li><span class="hubKey">' + esc(names[k].replace(/_/g, ' ')) + '</span>' + flag(priv[names[k]] === true, 'allowed', 'blocked') + '</li>';
    }
    privacyEl.innerHTML = phtml;
  }

  function renderHistory() {
    var list = data.audit || [];
    historyCount.textContent = list.length ? '(' + list.length + ')' : '';
    if (!list.length) {
      historyEl.innerHTML = '';
      state(historyState, 'no hub activity recorded yet', false);
      return;
    }
    state(historyState, '', false);
    var html = '';
    for (var i = list.length - 1; i >= 0; i--) {
      var e = list[i] || {};
      var out = String(e.outcome || '—');
      var ok = /^(ok|cache_hit)$/i.test(out) ? '1' : (/blocked|exceeded|error|fail/i.test(out) ? '0' : '');
      html += '<li>' +
        '<span class="aTs">' + esc(String(e.ts || '').replace('T', ' ')) + '</span>' +
        '<span class="aTool">' + esc((e.provider || '—') + ' / ' + (e.endpoint || '—')) + '</span>' +
        '<span class="aOut" data-ok="' + ok + '">' + esc(out) + '</span></li>';
    }
    historyEl.innerHTML = html;
  }

  function load() {
    if (busy) return Promise.resolve();
    busy = true;
    refreshBtn.classList.add('spin');
    state(providersState, 'loading hub status...', false);
    state(historyState, 'loading activity...', false);
    return Promise.all([
      fetch('/api/apihub/status').then(function (r) { if (!r.ok) throw new Error('status ' + r.status); return r.json(); }),
      fetch('/api/apihub/audit?limit=30').then(function (r) { if (!r.ok) throw new Error('audit ' + r.status); return r.json(); })
    ]).then(function (res) {
      data.status = (res[0] && res[0].status) || null;
      data.audit = (res[1] && res[1].entries) || [];
      if (!data.status) throw new Error('empty status payload');
      renderProviders();
      renderPolicy();
      renderHistory();
      var st = data.status;
      var mode = st.live_enabled === true ? 'live' : 'mock';
      footNote.textContent = 'stage 1 · ' + mode + ' transport · providers ' +
        (st.enabled_count || 0) + '/' + (st.provider_count || 0) + ' enabled · no live calls';
    }).catch(function (err) {
      var msg = String((err && err.message) || err).slice(0, 90);
      data.status = null;
      data.audit = [];
      providersEl.innerHTML = '';
      policyEl.innerHTML = '';
      guardEl.innerHTML = '';
      privacyEl.innerHTML = '';
      historyEl.innerHTML = '';
      providerCount.textContent = '';
      historyCount.textContent = '';
      state(providersState, 'hub status unavailable — ' + msg, true);
      state(historyState, '', false);
      footNote.textContent = 'backend unreachable; no data shown';
    }).then(function () {
      busy = false;
      refreshBtn.classList.remove('spin');
    });
  }

  function open() {
    panel.classList.add('open');
    panel.setAttribute('aria-hidden', 'false');
    openBtn.setAttribute('aria-expanded', 'true');
    load();
  }

  function close() {
    panel.classList.remove('open');
    panel.setAttribute('aria-hidden', 'true');
    openBtn.setAttribute('aria-expanded', 'false');
  }

  openBtn.addEventListener('click', function (e) { e.preventDefault(); open(); });
  closeBtn.addEventListener('click', close);
  refreshBtn.addEventListener('click', function () { load(); });
  panel.addEventListener('mousedown', function (e) { if (e.target === panel) close(); });

  window.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && panel.classList.contains('open')) { close(); return; }
    if (e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey && (e.key === 'H' || e.key === 'h')) {
      var el = document.activeElement;
      var tag = (el && el.tagName) || '';
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (el && el.isContentEditable)) return;
      e.preventDefault();
      if (panel.classList.contains('open')) close(); else open();
    }
  });

  window.kyaraApiHub = {
    open: open,
    close: close,
    reload: load,
    get data() { return data; },
    get isOpen() { return panel.classList.contains('open'); }
  };
})();
