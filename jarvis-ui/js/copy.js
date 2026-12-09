/* Kyara copy system: makes assistant output selectable/copyable.
   - Normal mode: floating copy button appears on #reply hover (reply innerHTML
     is rewritten during reveal, so the button lives on body, not inside it).
   - Focus mode / research reports: per-message copy button attached to the
     article wrapper (outside the copy target), re-attached via MutationObserver.
   - Per-code-block copy buttons attached to every rendered <pre>.
   - Icon-only buttons: they contribute nothing to innerText of copy targets.
   - Clipboard API first, execCommand textarea fallback, "Copied ✓" toast. */
(function () {
  'use strict';
  if (window.__kyaraCopy) return;
  window.__kyaraCopy = true;

  var COPY_ICON = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="11" height="11" rx="2"></rect><path d="M5 15V5a2 2 0 0 1 2-2h10"></path></svg>';

  function makeBtn(kind, title) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'fCopyBtn fCopy-' + kind;
    b.title = title;
    b.setAttribute('aria-label', title);
    b.innerHTML = COPY_ICON;
    return b;
  }

  /* ---------- toast ("Copied ✓") ---------- */
  var toast = document.createElement('div');
  toast.id = 'copyToast';
  toast.setAttribute('role', 'status');
  toast.textContent = 'Copied ✓';
  document.body.appendChild(toast);
  var toastT = 0;
  function showToast(btn, ok) {
    toast.textContent = ok ? 'Copied ✓' : 'Copy failed';
    var r = btn.getBoundingClientRect();
    var x = Math.min(Math.max(8, r.left), window.innerWidth - 110);
    var y = Math.max(8, r.top - 30);
    toast.style.left = Math.round(x) + 'px';
    toast.style.top = Math.round(y) + 'px';
    toast.classList.add('show');
    clearTimeout(toastT);
    toastT = setTimeout(function () { toast.classList.remove('show'); }, 1300);
  }

  /* ---------- clipboard with fallback ---------- */
  function fallbackCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:-999px;left:-999px;opacity:0;';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    try { ta.setSelectionRange(0, text.length); } catch (e) { /* ignore */ }
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    document.body.removeChild(ta);
    return ok;
  }

  function copyText(text, btn) {
    var t = String(text == null ? '' : text);
    function done(ok) { showToast(btn, ok); }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(t).then(function () { done(true); }, function () { done(fallbackCopy(t)); });
    } else {
      done(fallbackCopy(t));
    }
  }
  window.kyaraCopyText = copyText;

  /* ---------- attachers ---------- */
  function attachMsgBtn(wrap) {
    if (!wrap || wrap.__copyBtn) return;
    var isReport = wrap.classList.contains('f-report');
    if (!(wrap.classList.contains('kyara') || isReport)) return;
    var btn = makeBtn('msg', 'Copy message');
    btn.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      var text;
      if (isReport) {
        /* native innerText with the sources block hidden for the read;
           the icon-only button contributes no text nodes to innerText */
        var src = wrap.querySelector('.f-report-sources');
        var hid = false;
        if (src) { src.style.display = 'none'; hid = true; }
        try { text = wrap.innerText; } finally { if (hid) src.style.display = ''; }
      } else {
        var body = wrap.querySelector('.fBody');
        text = body ? body.innerText : wrap.innerText;
      }
      copyText(text, btn);
    });
    wrap.appendChild(btn);
    wrap.__copyBtn = btn;
  }

  function attachPreBtn(pre) {
    if (!pre || pre.__copyBtn) return;
    var btn = makeBtn('code', 'Copy code');
    btn.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      var code = pre.querySelector('code');
      copyText((code || pre).innerText, btn);
    });
    pre.appendChild(btn);
    pre.__copyBtn = btn;
  }

  function scan(root) {
    if (!root || root.nodeType !== 1) return;
    if (root.tagName === 'PRE') attachPreBtn(root);
    if (root.tagName === 'ARTICLE' && root.classList.contains('fMsg')) attachMsgBtn(root);
    var pres = root.querySelectorAll ? root.querySelectorAll('pre') : [];
    for (var i = 0; i < pres.length; i++) attachPreBtn(pres[i]);
    var msgs = root.querySelectorAll ? root.querySelectorAll('article.fMsg') : [];
    for (var j = 0; j < msgs.length; j++) attachMsgBtn(msgs[j]);
  }

  scan(document.body);
  new MutationObserver(function (muts) {
    for (var i = 0; i < muts.length; i++) {
      var added = muts[i].addedNodes;
      for (var j = 0; j < added.length; j++) scan(added[j]);
    }
  }).observe(document.body, { childList: true, subtree: true });

  /* ---------- normal mode: floating button over #reply ---------- */
  var reply = document.getElementById('reply');
  if (reply) {
    var float = makeBtn('reply', "Copy Kyara's reply");
    float.id = 'replyCopyBtn';
    document.body.appendChild(float);
    var hideT = 0;

    function place() {
      if (!reply.classList.contains('show') || !reply.textContent.replace(/\s/g, '')) { hide(); return; }
      var r = reply.getBoundingClientRect();
      if (r.width < 60 || r.height < 24) { hide(); return; }
      float.style.left = Math.round(r.right - 30) + 'px';
      float.style.top = Math.round(r.top + 6) + 'px';
      float.classList.add('show');
    }
    function hide() { float.classList.remove('show'); }

    reply.addEventListener('pointerenter', function () { clearTimeout(hideT); place(); });
    reply.addEventListener('pointermove', function () { if (!float.classList.contains('show')) place(); });
    reply.addEventListener('pointerleave', function () {
      clearTimeout(hideT);
      hideT = setTimeout(function () { if (!float.matches(':hover')) hide(); }, 180);
    });
    reply.addEventListener('scroll', function () { if (float.classList.contains('show')) place(); }, { passive: true });
    /* keep the button honest while the reply streams/hides: reposition or
       hide as the box moves, empties, or loses its .show class */
    if (typeof MutationObserver === 'function') {
      new MutationObserver(function () { place(); }).observe(reply, {
        attributes: true, attributeFilter: ['class'], childList: true, subtree: true, characterData: true
      });
    }
    window.addEventListener('resize', hide);
    float.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      copyText(reply.innerText, float);
    });
  }
})();
