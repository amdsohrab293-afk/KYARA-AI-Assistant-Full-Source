(function () {
  const clockTime = document.getElementById('clockTime');
  const clockDate = document.getElementById('clockDate');
  const clockZone = document.getElementById('clockZone');
  const feedList = document.getElementById('feedList');
  const feedCount = document.getElementById('feedCount');
  const mapCanvas = document.getElementById('mapCanvas');
  const locName = document.getElementById('locName');
  const locCoords = document.getElementById('locCoords');
  const locAcc = document.getElementById('locAcc');

  const MAX_ITEMS = 7;
  let total = 0;
  let sweep = 0;
  let blip = 0;
  let hasFix = false;
  let fixLat = 0;
  let fixLon = 0;
  let fixAcc = 0;
  let mapCtx = null;
  let mapSize = 0;
  let mapDpr = 1;

  const zone = (function () {
    try {
      return Intl.DateTimeFormat().resolvedOptions().timeZone || 'local';
    } catch (e) {
      return 'local';
    }
  })();

  const region = (function () {
    const parts = zone.split('/');
    return parts.length > 1 ? parts[parts.length - 1].replace(/_/g, ' ') : zone;
  })();

  function pad(n) {
    return n < 10 ? '0' + n : '' + n;
  }

  function tickClock() {
    const d = new Date();
    clockTime.textContent = pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
    let date = '';
    try {
      date = d.toLocaleDateString(undefined, { weekday: 'short', day: '2-digit', month: 'short', year: 'numeric' });
    } catch (e) {
      date = d.toDateString();
    }
    clockDate.textContent = date;
    let off = -d.getTimezoneOffset() / 60;
    const sign = off >= 0 ? '+' : '-';
    off = Math.abs(off);
    const offH = Math.floor(off);
    const offM = Math.round((off - offH) * 60);
    clockZone.textContent = zone + '  UTC' + sign + pad(offH) + ':' + pad(offM);
  }

  function push(item) {
    if (!item || !item.text) return;
    total++;
    feedCount.textContent = String(total);
    const li = document.createElement('li');
    li.dataset.ch = item.ch || 'system';
    const t = document.createElement('span');
    t.className = 't';
    const d = new Date();
    t.textContent = pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
    const c = document.createElement('span');
    c.className = 'c';
    c.textContent = item.ch || 'sys';
    const m = document.createElement('span');
    m.className = 'm';
    m.textContent = item.text;
    m.title = item.text;
    li.appendChild(t);
    li.appendChild(c);
    li.appendChild(m);
    feedList.insertBefore(li, feedList.firstChild);
    while (feedList.children.length > MAX_ITEMS) {
      feedList.removeChild(feedList.lastChild);
    }
  }

  window.kyaraFeed = { push: push };

  function resizeMap() {
    mapDpr = Math.min(window.devicePixelRatio || 1, 2.5);
    const rect = mapCanvas.getBoundingClientRect();
    mapSize = Math.max(40, Math.round(rect.width || 78));
    const px = Math.round(mapSize * mapDpr);
    if (mapCanvas.width !== px || mapCanvas.height !== px) {
      mapCanvas.width = px;
      mapCanvas.height = px;
    }
    mapCtx = mapCanvas.getContext('2d');
  }

  function drawMap(now) {
    if (!mapCtx) return;
    const s = mapSize;
    const c = s / 2;
    const r = s * 0.44;
    mapCtx.setTransform(mapDpr, 0, 0, mapDpr, 0, 0);
    mapCtx.clearRect(0, 0, s, s);

    mapCtx.fillStyle = 'rgba(2, 8, 22, 0.85)';
    mapCtx.fillRect(0, 0, s, s);

    mapCtx.strokeStyle = 'rgba(70, 130, 235, 0.16)';
    mapCtx.lineWidth = 0.6;
    mapCtx.beginPath();
    for (let i = 1; i < 5; i++) {
      const g = (s / 5) * i;
      mapCtx.moveTo(g, 0);
      mapCtx.lineTo(g, s);
      mapCtx.moveTo(0, g);
      mapCtx.lineTo(s, g);
    }
    mapCtx.stroke();

    mapCtx.strokeStyle = 'rgba(90, 160, 255, 0.30)';
    mapCtx.lineWidth = 0.9;
    for (let i = 1; i <= 3; i++) {
      mapCtx.beginPath();
      mapCtx.arc(c, c, (r / 3) * i, 0, Math.PI * 2);
      mapCtx.stroke();
    }

    mapCtx.strokeStyle = 'rgba(90, 160, 255, 0.22)';
    mapCtx.beginPath();
    mapCtx.moveTo(c, c - r);
    mapCtx.lineTo(c, c + r);
    mapCtx.moveTo(c - r, c);
    mapCtx.lineTo(c + r, c);
    mapCtx.stroke();

    const grad = mapCtx.createConicGradient
      ? mapCtx.createConicGradient(sweep, c, c)
      : null;
    if (grad) {
      grad.addColorStop(0, 'rgba(90, 200, 255, 0.34)');
      grad.addColorStop(0.12, 'rgba(60, 150, 255, 0.05)');
      grad.addColorStop(1, 'rgba(60, 150, 255, 0)');
      mapCtx.fillStyle = grad;
      mapCtx.beginPath();
      mapCtx.arc(c, c, r, 0, Math.PI * 2);
      mapCtx.fill();
    }

    mapCtx.strokeStyle = 'rgba(120, 220, 255, 0.55)';
    mapCtx.lineWidth = 1;
    mapCtx.beginPath();
    mapCtx.moveTo(c, c);
    mapCtx.lineTo(c + Math.cos(sweep) * r, c + Math.sin(sweep) * r);
    mapCtx.stroke();

    const pulse = 0.5 + 0.5 * Math.sin(now / 420);
    mapCtx.fillStyle = hasFix ? 'rgba(120, 235, 255, ' + (0.55 + 0.35 * pulse) + ')' : 'rgba(120, 165, 255, 0.55)';
    mapCtx.beginPath();
    mapCtx.arc(c, c, 2.6, 0, Math.PI * 2);
    mapCtx.fill();

    mapCtx.strokeStyle = hasFix ? 'rgba(120, 235, 255, ' + (0.30 + 0.30 * (1 - pulse)) + ')' : 'rgba(120, 165, 255, 0.22)';
    mapCtx.lineWidth = 1;
    mapCtx.beginPath();
    mapCtx.arc(c, c, 4 + 9 * pulse, 0, Math.PI * 2);
    mapCtx.stroke();

    mapCtx.strokeStyle = 'rgba(140, 190, 255, 0.45)';
    mapCtx.lineWidth = 1.2;
    const k = 5;
    mapCtx.beginPath();
    mapCtx.moveTo(c - r - 2, c - r + k);
    mapCtx.lineTo(c - r - 2, c - r - 2);
    mapCtx.lineTo(c - r + k, c - r - 2);
    mapCtx.moveTo(c + r + 2, c + r - k);
    mapCtx.lineTo(c + r + 2, c + r + 2);
    mapCtx.lineTo(c + r - k, c + r + 2);
    mapCtx.stroke();
  }

  function setLocation(name, coords, acc) {
    locName.textContent = name;
    locCoords.textContent = coords;
    locAcc.textContent = acc;
  }

  function requestFix() {
    if (!navigator.geolocation) {
      setLocation(region, 'no geolocation', 'timezone only');
      return;
    }
    navigator.geolocation.getCurrentPosition(
      function (pos) {
        hasFix = true;
        fixLat = pos.coords.latitude;
        fixLon = pos.coords.longitude;
        fixAcc = pos.coords.accuracy || 0;
        const ns = fixLat >= 0 ? 'N' : 'S';
        const ew = fixLon >= 0 ? 'E' : 'W';
        setLocation(
          'position lock',
          Math.abs(fixLat).toFixed(4) + '\u00b0' + ns + '  ' + Math.abs(fixLon).toFixed(4) + '\u00b0' + ew,
          '\u00b1' + Math.round(fixAcc) + ' m'
        );
        push({ ch: 'system', text: 'location fix acquired' });
      },
      function () {
        setLocation(region, 'no gps fix', 'timezone only');
        push({ ch: 'system', text: 'location permission denied' });
      },
      { enableHighAccuracy: false, timeout: 8000, maximumAge: 300000 }
    );
  }

  const AMBIENT = [
    { ch: 'anim', text: 'idle breathing loop running' },
    { ch: 'anim', text: 'hair physics settle pass' },
    { ch: 'anim', text: 'eye blink sequence queued' },
    { ch: 'anim', text: 'parameter blend recomputed' },
    { ch: 'telegram', text: 'message received (simulated)' },
    { ch: 'telegram', text: 'chat relay idle (simulated)' },
    { ch: 'system', text: 'renderer frame budget nominal' },
    { ch: 'system', text: 'texture atlas resident' }
  ];

  let ambientIndex = 0;
  let lastAmbient = 0;

  function ambient(now) {
    if (now - lastAmbient < 4200) return;
    lastAmbient = now;
    const item = AMBIENT[ambientIndex % AMBIENT.length];
    ambientIndex++;
    push(item);
  }

  let lastState = null;

  function watchState() {
    const scene = document.getElementById('scene');
    const s = scene ? scene.dataset.state : null;
    if (s && s !== lastState) {
      if (lastState !== null && s !== 'idle') {
        push({ ch: s === 'speaking' ? 'voice' : 'chat', text: 'state -> ' + s });
      }
      lastState = s;
    }
  }

  function loop(now) {
    sweep += 0.028;
    if (sweep > Math.PI * 2) sweep -= Math.PI * 2;
    drawMap(now);
    ambient(now);
    watchState();
    requestAnimationFrame(loop);
  }

  tickClock();
  setInterval(tickClock, 1000);
  resizeMap();
  window.addEventListener('resize', resizeMap);
  setLocation(region, 'acquiring', 'pending');
  requestFix();
  push({ ch: 'system', text: 'hud online' });
  requestAnimationFrame(loop);
})();
