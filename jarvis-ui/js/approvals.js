(function () {
  "use strict";

  if (window.__kyaraApprovalsLoaded) return;
  window.__kyaraApprovalsLoaded = true;

  var POLL_FAST = 2000;
  var POLL_SLOW = 6000;
  var SLOW_AFTER = 5;

  var root = document.getElementById("approval");
  var card = document.getElementById("approvalCard");
  var toolEl = document.getElementById("approvalTool");
  var countEl = document.getElementById("approvalCount");
  var descEl = document.getElementById("approvalDesc");
  var argsEl = document.getElementById("approvalArgs");
  var statusEl = document.getElementById("approvalStatus");
  var approveBtn = document.getElementById("approvalApprove");
  var denyBtn = document.getElementById("approvalDeny");

  if (!root || !approveBtn || !denyBtn) return;

  var current = null;
  var resolved = Object.create(null);
  var inFlight = false;
  var emptyStreak = 0;
  var timer = null;
  var statusTimer = null;

  function setStatus(text, kind) {
    statusEl.textContent = text || "";
    statusEl.className = kind || "";
    if (statusTimer) {
      clearTimeout(statusTimer);
      statusTimer = null;
    }
    if (text && kind !== "warn") {
      statusTimer = setTimeout(function () {
        statusEl.textContent = "";
        statusEl.className = "";
      }, 4000);
    }
  }

  function describe(item) {
    var args = item.arguments || item.args || {};
    var keys = Object.keys(args);
    if (!keys.length) return "no arguments";
    var parts = [];
    for (var i = 0; i < keys.length; i++) {
      var value = args[keys[i]];
      var text = typeof value === "string" ? value : JSON.stringify(value);
      if (text && text.length > 120) text = text.slice(0, 117) + "...";
      parts.push(keys[i] + ": " + text);
    }
    return parts.join("\n");
  }

  function show(item, total) {
    current = item.token;
    toolEl.textContent = item.tool || "tool";
    descEl.textContent = item.description || "Kyara wants to run a sensitive action.";
    argsEl.textContent = describe(item);
    countEl.textContent = total > 1 ? "+" + (total - 1) + " more" : "";
    approveBtn.disabled = false;
    denyBtn.disabled = false;
    inFlight = false;
    setStatus("awaiting your decision", "warn");
    root.classList.add("show");
    root.setAttribute("aria-hidden", "false");
    approveBtn.focus();
  }

  function hide(statusText, kind) {
    current = null;
    root.classList.remove("show");
    root.setAttribute("aria-hidden", "true");
    if (statusText) setStatus(statusText, kind);
  }

  function schedule(delay) {
    if (timer) clearTimeout(timer);
    timer = setTimeout(poll, delay);
  }

  function poll() {
    if (document.hidden) {
      schedule(POLL_SLOW);
      return;
    }
    fetch("/api/tools/pending", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        var pending = (data && data.pending) || [];
        var usable = [];
        for (var i = 0; i < pending.length; i++) {
          if (!resolved[pending[i].token]) usable.push(pending[i]);
        }
        if (usable.length) {
          emptyStreak = 0;
          if (current !== usable[0].token) show(usable[0], usable.length);
          schedule(POLL_FAST);
          return;
        }
        if (current) hide("request expired", "warn");
        emptyStreak += 1;
        schedule(emptyStreak >= SLOW_AFTER ? POLL_SLOW : POLL_FAST);
      })
      .catch(function () {
        emptyStreak += 1;
        schedule(POLL_SLOW);
      });
  }

  function resolve(approved) {
    if (!current || inFlight) return;
    var token = current;
    inFlight = true;
    approveBtn.disabled = true;
    denyBtn.disabled = true;
    setStatus(approved ? "approving..." : "denying...", "warn");
    resolved[token] = true;
    fetch("/api/tools/approve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: token, approved: approved === true })
    })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (data && data.ok) {
          hide(approved ? "approved" : "denied", approved ? "ok" : "warn");
        } else {
          hide("already resolved", "warn");
        }
      })
      .catch(function () {
        hide("could not reach backend", "warn");
      })
      .then(function () {
        inFlight = false;
        emptyStreak = 0;
        schedule(300);
      });
  }

  approveBtn.addEventListener("click", function () { resolve(true); });
  denyBtn.addEventListener("click", function () { resolve(false); });

  document.addEventListener("keydown", function (event) {
    if (!root.classList.contains("show")) return;
    if (event.key === "Escape") {
      event.preventDefault();
      resolve(false);
    }
  });

  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) {
      emptyStreak = 0;
      schedule(200);
    }
  });

  schedule(600);
})();
