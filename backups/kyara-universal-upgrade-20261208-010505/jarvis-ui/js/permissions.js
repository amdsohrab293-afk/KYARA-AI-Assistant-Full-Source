/* Kyara Control Center — permission & autonomy panel.
 *
 * Reads only the existing backend surface (proxied through the UI server):
 *   GET  /api/permissions
 *   GET  /api/permissions/audit?limit=50
 *   POST /api/permissions/level   {tool, level}
 *   POST /api/permissions/clear   {tool}
 *   GET  /api/tools               (tool inventory)
 *
 * Per-tool level/category are resolved from real API data only: the snapshot's
 * always_critical / overrides / multistep lists, then the most recent audit
 * entry observed for that tool. Anything unresolved is shown as unknown rather
 * than guessed. The backend stays the authority on floors and rejections.
 */
(function () {
  'use strict';
  if (window.kyaraPermissions) return;

  var RULE = {
    1: 'Automatic',
    2: 'Automatic',
    3: 'Automatic within allowed scope',
    4: 'Approval required',
    5: 'Strong confirmation required'
  };
  var OK_OUTCOMES = { completed: 1, ok: 1, allowed: 1, approved: 1, executed: 1, sent: 1 };

  var panel = document.getElementById('permPanel');
  var openBtn = document.getElementById('permOpen');
  var closeBtn = document.getElementById('permClose');
  var refreshBtn = document.getElementById('permRefresh');
  var levelsEl = document.getElementById('permLevels');
  var toolsEl = document.getElementById('permTools');
  var toolsState = document.getElementById('permToolsState');
  var toolCount = document.getElementById('permToolCount');
  var auditEl = document.getElementById('permAudit');
  var auditState = document.getElementById('permAuditState');
  var auditCount = document.getElementById('permAuditCount');

  var data = { snap: null, tools: [], audit: [], observed: {} };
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

  function resolve(tool) {
    var snap = data.snap || {};
    var always = snap.always_critical || [];
    var multi = snap.multistep || [];
    var over = snap.overrides || {};
    if (always.indexOf(tool) >= 0) return { level: 5, src: 'floor' };
    if (Object.prototype.hasOwnProperty.call(over, tool)) return { level: Number(over[tool]), src: 'override' };
    if (multi.indexOf(tool) >= 0) return { level: 3, src: 'multistep' };
    var seen = data.observed[tool];
    if (seen && seen.level) return { level: Number(seen.level), src: 'observed' };
    return { level: null, src: 'unknown' };
  }

  function badge(level, src) {
    if (!level) return '<span class="permBadge unknown" title="no level observed for this tool yet">unknown</span>';
    var title = src === 'override' ? 'user override' : src === 'floor' ? 'always critical' : src === 'multistep' ? 'multi-step tool' : 'observed in audit log';
    return '<span class="permBadge" data-lv="' + level + '" title="' + esc(title) + '">L' + level + ' · ' + esc(RULE[level] || '') + '</span>';
  }

  function renderLevels() {
    var levels = (data.snap && data.snap.levels) || {};
    var html = '';
    for (var i = 1; i <= 5; i++) {
      html += '<li><span class="lvNum">level ' + i + '</span>' +
        '<span class="lvName">' + esc(levels[String(i)] || '') + '</span>' +
        '<span class="lvRule">' + esc(RULE[i]) + '</span></li>';
    }
    levelsEl.innerHTML = html;
  }

  function renderTools() {
    var list = (data.tools || []).slice();
    toolCount.textContent = list.length ? '(' + list.length + ')' : '';
    if (!list.length) {
      toolsEl.innerHTML = '';
      state(toolsState, 'no tools reported by the backend', false);
      return;
    }
    state(toolsState, '', false);
    list.sort(function (a, b) {
      var ra = resolve(String((a && a.name) || '')).level ? 0 : 1;
      var rb = resolve(String((b && b.name) || '')).level ? 0 : 1;
      if (ra !== rb) return ra - rb;
      return String((a && a.name) || '').localeCompare(String((b && b.name) || ''));
    });
    var over = (data.snap && data.snap.overrides) || {};
    var html = '';
    for (var i = 0; i < list.length; i++) {
      var t = list[i] || {};
      var name = String(t.name || '');
      var r = resolve(name);
      var seen = data.observed[name];
      var cat = seen && seen.category ? String(seen.category) : '—';
      var hasOverride = Object.prototype.hasOwnProperty.call(over, name);
      var sel = r.level || 4;
      var opts = '';
      for (var lv = 1; lv <= 5; lv++) {
        opts += '<option value="' + lv + '"' + (lv === sel ? ' selected' : '') + '>L' + lv + '</option>';
      }
      html += '<li data-tool="' + esc(name) + '">' +
        '<span class="tName">' + esc(name) + '</span>' +
        '<span class="tCat">' + esc(cat) + '</span>' +
        '<span class="tMeta">' + badge(r.level, r.src) + '</span>' +
        '<span class="tMeta">' +
          '<select aria-label="level for ' + esc(name) + '">' + opts + '</select>' +
          '<button class="tApply" type="button">apply</button>' +
          (hasOverride ? '<button class="tClear" type="button">clear</button>' : '') +
        '</span></li>';
    }
    toolsEl.innerHTML = html;
  }

  function renderAudit() {
    var list = data.audit || [];
    auditCount.textContent = list.length ? '(' + list.length + ')' : '';
    if (!list.length) {
      auditEl.innerHTML = '';
      state(auditState, 'no activity recorded yet', false);
      return;
    }
    state(auditState, '', false);
    var html = '';
    for (var i = list.length - 1; i >= 0; i--) {
      var e = list[i] || {};
      var out = String(e.outcome || '—');
      var ok = OK_OUTCOMES[out.toLowerCase()] ? '1' : (/denied|blocked|error|fail|timeout|cancel/i.test(out) ? '0' : '');
      html += '<li>' +
        '<span class="aTs">' + esc(String(e.ts || '').replace('T', ' ')) + '</span>' +
        '<span class="aTool">' + esc(e.tool || '—') + '</span>' +
        badge(Number(e.level) || null, 'observed') +
        '<span class="aOut" data-ok="' + ok + '">' + esc(out) + '</span></li>';
    }
    auditEl.innerHTML = html;
  }

  function load() {
    if (busy) return Promise.resolve();
    busy = true;
    refreshBtn.classList.add('spin');
    state(toolsState, 'loading tools…', false);
    state(auditState, 'loading activity…', false);
    return Promise.all([
      fetch('/api/permissions').then(function (r) { if (!r.ok) throw new Error('permissions ' + r.status); return r.json(); }),
      fetch('/api/tools').then(function (r) { if (!r.ok) throw new Error('tools ' + r.status); return r.json(); }),
      fetch('/api/permissions/audit?limit=50').then(function (r) { if (!r.ok) throw new Error('audit ' + r.status); return r.json(); })
    ]).then(function (res) {
      data.snap = res[0] || null;
      data.tools = (res[1] && res[1].tools) || [];
      data.audit = (res[2] && res[2].entries) || [];
      data.observed = {};
      for (var i = 0; i < data.audit.length; i++) {
        var e = data.audit[i] || {};
        if (e.tool) data.observed[String(e.tool)] = e;
      }
      renderLevels();
      renderTools();
      renderAudit();
    }).catch(function (err) {
      var msg = String((err && err.message) || err).slice(0, 90);
      state(toolsState, 'could not load tools — ' + msg, true);
      state(auditState, 'could not load activity — ' + msg, true);
      toolsEl.innerHTML = '';
      auditEl.innerHTML = '';
      toolCount.textContent = '';
      auditCount.textContent = '';
    }).then(function () {
      busy = false;
      refreshBtn.classList.remove('spin');
    });
  }

  function post(path, body) {
    return fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (r) { return r.json(); });
  }

  function applyLevel(tool, level, btn) {
    var ok = window.confirm(
      'Set ' + tool + ' to level ' + level + ' (' + (RULE[level] || '') + ')?\n\n' +
      'The backend enforces its safety floors: critical tools stay at level 5 and an override can only raise a level.'
    );
    if (!ok) return;
    btn.disabled = true;
    post('/api/permissions/level', { tool: tool, level: level }).then(function (res) {
      if (!res || res.ok !== true) {
        window.alert('Rejected by backend: ' + ((res && res.error) || 'unknown error'));
      }
      return load();
    }).catch(function (err) {
      window.alert('Request failed: ' + String((err && err.message) || err).slice(0, 90));
    }).then(function () { btn.disabled = false; });
  }

  function clearLevel(tool, btn) {
    var ok = window.confirm('Clear the level override for ' + tool + ' and return it to its policy default?');
    if (!ok) return;
    btn.disabled = true;
    post('/api/permissions/clear', { tool: tool }).then(function () { return load(); })
      .catch(function (err) { window.alert('Request failed: ' + String((err && err.message) || err).slice(0, 90)); })
      .then(function () { btn.disabled = false; });
  }

  toolsEl.addEventListener('click', function (ev) {
    var btn = ev.target.closest ? ev.target.closest('.tApply, .tClear') : null;
    if (!btn) return;
    var row = btn.closest('li');
    if (!row) return;
    var tool = row.getAttribute('data-tool');
    if (btn.classList.contains('tApply')) {
      var sel = row.querySelector('select');
      applyLevel(tool, Number(sel && sel.value), btn);
    } else {
      clearLevel(tool, btn);
    }
  });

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
    if (e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey && (e.key === 'P' || e.key === 'p')) {
      var el = document.activeElement;
      var tag = (el && el.tagName) || '';
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (el && el.isContentEditable)) return;
      e.preventDefault();
      if (panel.classList.contains('open')) close(); else open();
    }
  });

  window.kyaraPermissions = {
    open: open,
    close: close,
    reload: load,
    get data() { return data; },
    get isOpen() { return panel.classList.contains('open'); }
  };
})();
