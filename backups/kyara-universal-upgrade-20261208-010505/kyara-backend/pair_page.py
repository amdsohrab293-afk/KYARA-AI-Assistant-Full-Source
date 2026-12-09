from __future__ import annotations

PAGE: str = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kyara - pair a cloud drive</title>
<style>
:root { color-scheme: dark; }
body { margin: 0; font-family: "Segoe UI", system-ui, sans-serif; background: #0d1117; color: #e6edf3; }
main { max-width: 760px; margin: 0 auto; padding: 32px 20px 64px; }
h1 { font-size: 22px; margin: 0 0 6px; }
p.lede { color: #9aa7b4; margin: 0 0 22px; font-size: 14px; }
section { border: 1px solid #22303c; border-radius: 10px; padding: 18px; margin-bottom: 16px; background: #11161d; }
label { display: block; font-size: 13px; color: #9aa7b4; margin-bottom: 6px; }
input, select, textarea, button { font: inherit; }
input, select, textarea { width: 100%; box-sizing: border-box; padding: 9px 10px; border-radius: 8px; border: 1px solid #2b3a48; background: #0b1016; color: #e6edf3; }
textarea { min-height: 96px; font-family: Consolas, monospace; font-size: 12px; }
button { padding: 9px 16px; border-radius: 8px; border: 1px solid #2b3a48; background: #1b2530; color: #e6edf3; cursor: pointer; }
button.primary { background: #1f6feb; border-color: #1f6feb; }
button:disabled { opacity: .5; cursor: default; }
.row { display: flex; gap: 10px; flex-wrap: wrap; align-items: flex-end; }
.row > div { flex: 1 1 190px; }
.link { word-break: break-all; font-family: Consolas, monospace; font-size: 12px; background: #0b1016; border: 1px solid #2b3a48; border-radius: 8px; padding: 10px; margin-top: 10px; }
.state { font-size: 13px; color: #9aa7b4; margin-top: 10px; }
.state b { color: #e6edf3; }
details { margin-top: 14px; }
summary { cursor: pointer; font-size: 13px; color: #9aa7b4; }
.note { font-size: 13px; color: #9aa7b4; line-height: 1.6; }
.note strong { color: #e6edf3; }
.err { color: #ff7b72; font-size: 13px; margin-top: 8px; }
a { color: #58a6ff; }
</style>
</head>
<body>
<main>
<h1>Pair a cloud drive</h1>
<p class="lede">Connects a Google Drive account to rclone so Kyara can list, copy, read and clean up files.</p>

<section>
  <div class="row">
    <div>
      <label for="name">Remote name</label>
      <input id="name" value="gdrive" autocomplete="off" spellcheck="false">
    </div>
    <div>
      <label for="type">Backend</label>
      <select id="type">
        <option value="drive" selected>Google Drive</option>
      </select>
    </div>
    <div style="flex:0 0 auto">
      <button id="connect" class="primary">Connect</button>
    </div>
  </div>
  <div id="state" class="state">No session yet.</div>
  <div id="linkbox" class="link" hidden></div>
  <div id="error" class="err" hidden></div>
  <div class="row" style="margin-top:12px">
    <div style="flex:0 0 auto"><button id="cancel" disabled>Cancel</button></div>
  </div>

  <details>
    <summary>Paste a token instead</summary>
    <p class="note">Run <code>rclone authorize drive --auth-no-open-browser</code> on a machine with a browser, then paste the block between the paste markers here.</p>
    <textarea id="token" placeholder='{"access_token":"...","token_type":"Bearer","refresh_token":"...","expiry":"..."}'></textarea>
    <div class="row" style="margin-top:10px">
      <div style="flex:0 0 auto"><button id="submit">Submit token</button></div>
    </div>
  </details>
</section>

<section class="note">
  <p><strong>The Google login happens in your own browser.</strong> This page only shows the link rclone prints and never sees your password.</p>
  <p>Google may warn that the app <strong>hasn't verified this app</strong>. Click <strong>Advanced</strong>, then <strong>Go to rclone (unsafe)</strong> to continue.</p>
  <p>rclone requests the <strong>drive</strong> scope, which is full read and write access to the whole Drive, not a single folder.</p>
</section>
</main>
<script>
(function () {
  var stateEl = document.getElementById("state");
  var linkBox = document.getElementById("linkbox");
  var errorEl = document.getElementById("error");
  var connectBtn = document.getElementById("connect");
  var cancelBtn = document.getElementById("cancel");
  var submitBtn = document.getElementById("submit");
  var nameEl = document.getElementById("name");
  var typeEl = document.getElementById("type");
  var tokenEl = document.getElementById("token");
  var session = "";
  var timer = null;
  var terminal = { completed: 1, expired: 1, failed: 1, cancelled: 1 };

  function showError(text) {
    if (!text) { errorEl.hidden = true; errorEl.textContent = ""; return; }
    errorEl.hidden = false;
    errorEl.textContent = text;
  }

  function showLink(link) {
    if (!link) { linkBox.hidden = true; linkBox.textContent = ""; return; }
    linkBox.hidden = false;
    linkBox.textContent = "";
    var anchor = document.createElement("a");
    anchor.href = link;
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    anchor.textContent = link;
    linkBox.appendChild(anchor);
    linkBox.appendChild(document.createElement("br"));
    linkBox.appendChild(document.createTextNode(link));
  }

  function stopPolling() {
    if (timer) { clearInterval(timer); timer = null; }
  }

  function poll() {
    if (!session) { return; }
    fetch("/api/pair/status?session=" + encodeURIComponent(session))
      .then(function (response) { return response.json(); })
      .then(function (data) {
        if (data.error && !data.state) { showError(data.error); stopPolling(); return; }
        stateEl.textContent = "";
        stateEl.appendChild(document.createTextNode("State: "));
        var strong = document.createElement("b");
        strong.textContent = data.state || "unknown";
        stateEl.appendChild(strong);
        stateEl.appendChild(document.createTextNode("  elapsed " + (data.elapsed || 0) + "s"));
        if (data.link) { showLink(data.link); }
        if (data.error) { showError(data.error); }
        if (terminal[data.state]) {
          stopPolling();
          connectBtn.disabled = false;
          cancelBtn.disabled = true;
          if (data.state === "completed") {
            stateEl.appendChild(document.createTextNode("  remote " + (data.remote || "")));
          }
        }
      })
      .catch(function () { showError("status request failed"); });
  }

  connectBtn.addEventListener("click", function () {
    showError("");
    connectBtn.disabled = true;
    fetch("/api/pair/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: nameEl.value.trim(), type: typeEl.value })
    })
      .then(function (response) {
        return response.json().then(function (data) { return { status: response.status, data: data }; });
      })
      .then(function (result) {
        if (result.status !== 200 || !result.data.ok) {
          showError(result.data.error || "could not start pairing");
          connectBtn.disabled = false;
          return;
        }
        session = result.data.session;
        cancelBtn.disabled = false;
        showLink(result.data.link);
        stateEl.textContent = "State: pending  expires in " + result.data.expires_in + "s";
        stopPolling();
        timer = setInterval(poll, 2000);
        poll();
      })
      .catch(function () {
        showError("start request failed");
        connectBtn.disabled = false;
      });
  });

  cancelBtn.addEventListener("click", function () {
    if (!session) { return; }
    fetch("/api/pair/cancel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session: session })
    })
      .then(function (response) { return response.json(); })
      .then(function (data) {
        if (data.error) { showError(data.error); }
        stopPolling();
        cancelBtn.disabled = true;
        connectBtn.disabled = false;
        poll();
      })
      .catch(function () { showError("cancel request failed"); });
  });

  submitBtn.addEventListener("click", function () {
    if (!session) { showError("start a session first"); return; }
    showError("");
    fetch("/api/pair/complete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session: session, token: tokenEl.value })
    })
      .then(function (response) {
        return response.json().then(function (data) { return { status: response.status, data: data }; });
      })
      .then(function (result) {
        if (result.status !== 200 || !result.data.ok) {
          showError(result.data.error || "could not complete pairing");
          return;
        }
        tokenEl.value = "";
        stopPolling();
        cancelBtn.disabled = true;
        connectBtn.disabled = false;
        stateEl.textContent = "State: completed  remote " + result.data.remote;
      })
      .catch(function () { showError("complete request failed"); });
  });
})();
</script>
</body>
</html>
"""
