(function () {
  const ring = document.getElementById('ring');
  const say = document.getElementById('say');
  const mic = document.getElementById('mic');
  const reply = document.getElementById('reply');

  let busy = false;
  let typing = null;
  let recog = null;
  let listening = false;

  function setState(name) {
    if (window.jarvis && window.jarvis.setState) window.jarvis.setState(name);
  }

  function show(text) {
    reply.textContent = text;
    reply.classList.toggle('show', !!text);
  }

  function typeOut(text, done) {
    if (typing) clearInterval(typing);
    let i = 0;
    reply.textContent = '';
    reply.classList.add('show');
    typing = setInterval(function () {
      i += 2;
      reply.textContent = text.slice(0, i);
      if (i >= text.length) {
        clearInterval(typing);
        typing = null;
        if (done) done();
      }
    }, 28);
  }

  async function ask(text) {
    if (busy || !text.trim()) return;
    busy = true;
    ring.classList.add('active');
    show('');
    setState('thinking');
    const t0 = performance.now();

    let answer = '';
    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: text })
      });
      if (!res.ok) throw new Error('status ' + res.status);
      const data = await res.json();
      answer = (data && data.reply) || '';
    } catch (e) {
      answer = 'link offline. local core only.';
    }

    const held = performance.now() - t0;
    if (held < 900) await new Promise(function (r) { setTimeout(r, 900 - held); });

    if (!answer) answer = 'no response.';
    setState('speaking');
    typeOut(answer, function () {
      setTimeout(function () {
        setState('listening');
        ring.classList.remove('active');
        busy = false;
      }, 900);
    });
  }

  ring.addEventListener('submit', function (e) {
    e.preventDefault();
    const text = say.value;
    say.value = '';
    ask(text);
  });

  function startRecog() {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) return false;
    recog = new SR();
    recog.lang = 'en-US';
    recog.interimResults = true;
    recog.continuous = false;
    recog.onresult = function (ev) {
      let s = '';
      for (let i = 0; i < ev.results.length; i++) s += ev.results[i][0].transcript;
      say.value = s;
      if (ev.results[ev.results.length - 1].isFinal) {
        const text = s;
        say.value = '';
        ask(text);
      }
    };
    recog.onend = function () {
      listening = false;
      mic.classList.remove('on');
      if (!busy) setState('listening');
    };
    recog.onerror = function () {
      listening = false;
      mic.classList.remove('on');
    };
    try {
      recog.start();
      listening = true;
      mic.classList.add('on');
      setState('listening');
      return true;
    } catch (e) {
      return false;
    }
  }

  mic.addEventListener('click', function () {
    if (listening && recog) {
      recog.stop();
      return;
    }
    if (!startRecog()) say.focus();
  });

  window.addEventListener('keydown', function (e) {
    if (e.key === '/' && document.activeElement !== say) {
      e.preventDefault();
      say.focus();
    }
  });
})();
