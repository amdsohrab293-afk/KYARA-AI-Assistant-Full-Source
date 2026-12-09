(function () {
const canvas = document.getElementById('orb');
const out = canvas.getContext('2d');
const scene = document.createElement('canvas');
const ctx = scene.getContext('2d');
const layer = document.createElement('canvas');
const lctx = layer.getContext('2d');
const blurB = document.createElement('canvas');
const bctx = blurB.getContext('2d');
const spark = document.createElement('canvas');
const band = document.createElement('canvas');
const bandTab = document.createElement('canvas');
const smoke = document.createElement('canvas');

const TAU = Math.PI * 2;
const TILT = 0.25;
const RAMP = [
  [72, 22, 3], [104, 33, 4], [150, 55, 8], [206, 92, 14],
  [255, 130, 26], [255, 168, 58], [255, 205, 118], [255, 238, 186]
];

const LISTENING = 'listening';
const THINKING = 'thinking';
const SPEAKING = 'speaking';

const TARGETS = {
  listening: { rim: 0.92, core: 0.90, spin: 0.85, sweep: 0.00, iris: 0.90, smoke: 0.90, scale: 0.965 },
  speaking: { rim: 1.16, core: 1.30, spin: 1.40, sweep: 0.00, iris: 1.35, smoke: 1.30, scale: 1.045 },
  thinking: { rim: 0.86, core: 0.78, spin: 0.62, sweep: 1.00, iris: 0.75, smoke: 0.85, scale: 0.985 }
};

let size = 0;
let R = 0;
let dpr = 1;
let cx = 0;
let cy = 0;

let scaleS = 1;
const P = { rim: 1, core: 1, spin: 1, sweep: 0, iris: 1, smoke: 1 };

let micState = LISTENING;
let forced = null;
let levelS = 0;
let lastVoice = 0;
let thinkUntil = 0;
let micReady = false;
let micTried = false;
let audioCtx = null;
let analyser = null;
let dataArr = null;

function mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), 1 | t);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function rampColor(t) {
  const k = t < 0 ? 0 : t > 1 ? 1 : t;
  const f = k * (RAMP.length - 1);
  const i = Math.min(RAMP.length - 2, Math.floor(f));
  const u = f - i;
  const a = RAMP[i];
  const b = RAMP[i + 1];
  return 'rgb(' + Math.round(a[0] + (b[0] - a[0]) * u) + ',' +
    Math.round(a[1] + (b[1] - a[1]) * u) + ',' +
    Math.round(a[2] + (b[2] - a[2]) * u) + ')';
}

const N = 9000;
const px = new Float32Array(N);
const py = new Float32Array(N);
const pz = new Float32Array(N);
const pb = new Float32Array(N);
const psz = new Float32Array(N);
const pph = new Float32Array(N);
const psp = new Float32Array(N);
const pdr = new Float32Array(N);

const sxA = new Float32Array(N);
const syA = new Float32Array(N);
const ssA = new Float32Array(N);
const bIdx = new Uint8Array(N);
const bCount = new Int32Array(10);
const bOff = new Int32Array(11);
const bFill = new Int32Array(10);

function buildParticles() {
  const rng = mulberry32(20261117);
  let i = 0;
  let guard = 0;
  while (i < N && guard < N * 40) {
    guard++;
    const z = rng() * 2 - 1;
    const ph = rng() * TAU;
    const rr = Math.sqrt(Math.max(0, 1 - z * z));
    let x = rr * Math.cos(ph);
    let y = rr * Math.sin(ph);
    let zz = z;

    const lobe = 0.5 + 0.5 * Math.sin(x * 4.1 + 1.2) * Math.sin(y * 3.7 - 0.6) * Math.sin(zz * 4.6 + 2.1);
    if (rng() > 0.30 + 0.70 * lobe) continue;

    const shell = rng();
    let rad;
    if (shell < 0.78) {
      rad = 0.92 + rng() * 0.10;
    } else if (shell < 0.93) {
      rad = 0.66 + rng() * 0.26;
    } else {
      rad = 0.18 + rng() * 0.48;
    }
    x *= rad; y *= rad; zz *= rad;

    px[i] = x;
    py[i] = y;
    pz[i] = zz;
    pb[i] = 0.35 + 0.65 * Math.pow(rng(), 1.2);
    psz[i] = 1.1 + 2.3 * rng();
    pph[i] = rng() * TAU;
    psp[i] = 0.25 + 0.9 * rng();
    pdr[i] = 0.004 + 0.014 * rng();
    i++;
  }
}

function buildSpark() {
  spark.width = 32;
  spark.height = 32;
  const s = spark.getContext('2d');
  const g = s.createRadialGradient(16, 16, 0, 16, 16, 16);
  g.addColorStop(0, 'rgba(255,243,208,1)');
  g.addColorStop(0.25, 'rgba(255,190,90,0.55)');
  g.addColorStop(1, 'rgba(255,140,30,0)');
  s.fillStyle = g;
  s.fillRect(0, 0, 32, 32);
}

function buildSmokeSprite() {
  smoke.width = 128;
  smoke.height = 128;
  const s = smoke.getContext('2d');
  s.clearRect(0, 0, 128, 128);
  s.globalCompositeOperation = 'lighter';
  const rng = mulberry32(8181);
  for (let i = 0; i < 26; i++) {
    const a = rng() * TAU;
    const d = rng() * 44;
    const x = 64 + Math.cos(a) * d;
    const y = 64 + Math.sin(a) * d;
    const r = 10 + rng() * 26;
    const g = s.createRadialGradient(x, y, 0, x, y, r);
    g.addColorStop(0, 'rgba(255,170,70,' + (0.05 + 0.07 * rng()).toFixed(3) + ')');
    g.addColorStop(1, 'rgba(255,120,20,0)');
    s.fillStyle = g;
    s.beginPath();
    s.arc(x, y, r, 0, TAU);
    s.fill();
  }
}

function buildRimBand() {
  const rOut = R;
  const rIn = R * 0.855;
  const side = Math.ceil(2 * R * 1.02 * dpr);
  band.width = side;
  band.height = side;
  const b = band.getContext('2d');
  b.setTransform(dpr, 0, 0, dpr, 0, 0);
  const c = side / (2 * dpr);
  b.clearRect(0, 0, c * 2, c * 2);
  b.translate(c, c);

  const rng = mulberry32(5150);
  const segs = 6;
  const gap = (6 * Math.PI) / 180;
  const span = (TAU - segs * gap) / segs;
  let a = -Math.PI / 2 + 0.30;

  for (let i = 0; i < segs; i++) {
    const jitter = (rng() - 0.5) * 0.09;
    const a0 = a + jitter;
    const a1 = a0 + span - Math.abs(jitter) * 1.4;
    b.save();
    b.beginPath();
    b.arc(0, 0, rOut, a0, a1);
    b.arc(0, 0, rIn, a1, a0, true);
    b.closePath();
    b.clip();
    b.fillStyle = 'rgba(255,168,72,0.048)';
    b.fillRect(-rOut, -rOut, rOut * 2, rOut * 2);
    const n = 62;
    for (let k = 0; k < n; k++) {
      const ang = a0 + (a1 - a0) * rng();
      const rr = rIn + (rOut - rIn) * (0.06 + 0.88 * rng());
      const dir = ang + (35 * Math.PI) / 180;
      const hl = R * 0.042 * (0.7 + 0.6 * rng());
      const dx = Math.cos(dir) * hl;
      const dy = Math.sin(dir) * hl;
      const qx = Math.cos(ang) * rr;
      const qy = Math.sin(ang) * rr;
      b.strokeStyle = 'rgba(255,206,138,' + (0.11 + 0.15 * rng()).toFixed(3) + ')';
      b.lineWidth = 1.1 + 0.8 * rng();
      b.beginPath();
      b.moveTo(qx + dx, qy + dy);
      b.lineTo(qx - dx, qy - dy);
      b.stroke();
    }
    b.restore();
    a = a1 + gap;
  }

  b.strokeStyle = 'rgba(255,180,90,0.26)';
  b.lineWidth = 1.2;
  b.beginPath();
  b.arc(0, 0, rIn, 0, TAU);
  b.stroke();
  b.strokeStyle = 'rgba(255,215,150,0.30)';
  b.lineWidth = 1.6;
  b.beginPath();
  b.arc(0, 0, rOut, 0, TAU);
  b.stroke();
}

function buildRimTab() {
  const side = Math.ceil(2 * R * 1.09 * dpr);
  bandTab.width = side;
  bandTab.height = side;
  const b = bandTab.getContext('2d');
  b.setTransform(dpr, 0, 0, dpr, 0, 0);
  const c = side / (2 * dpr);
  b.clearRect(0, 0, c * 2, c * 2);
  b.translate(c, c);

  const a0 = (165 * Math.PI) / 180;
  const a1 = (200 * Math.PI) / 180;
  const rIn = R * 1.02;
  const rOut = R * 1.06;
  b.beginPath();
  b.arc(0, 0, rOut, a0, a1);
  b.arc(0, 0, rIn, a1, a0, true);
  b.closePath();
  b.fillStyle = 'rgba(255,190,100,0.14)';
  b.fill();
  b.strokeStyle = 'rgba(255,225,160,0.80)';
  b.lineWidth = 2.0;
  b.stroke();

  const rng = mulberry32(606);
  b.save();
  b.clip();
  for (let k = 0; k < 40; k++) {
    const ang = a0 + (a1 - a0) * rng();
    const rr = rIn + (rOut - rIn) * rng();
    const dir = ang + (35 * Math.PI) / 180;
    const hl = R * 0.016;
    const dx = Math.cos(dir) * hl;
    const dy = Math.sin(dir) * hl;
    const qx = Math.cos(ang) * rr;
    const qy = Math.sin(ang) * rr;
    b.strokeStyle = 'rgba(255,235,180,' + (0.2 + 0.3 * rng()).toFixed(3) + ')';
    b.lineWidth = 1.1;
    b.beginPath();
    b.moveTo(qx + dx, qy + dy);
    b.lineTo(qx - dx, qy - dy);
    b.stroke();
  }
  b.restore();
}

function resize() {
  const rect = canvas.getBoundingClientRect();
  size = Math.min(rect.width, rect.height);
  if (!(size > 2)) size = Math.min(window.innerWidth, window.innerHeight) * 0.92;
  dpr = Math.min(window.devicePixelRatio || 1, 2);
  const p = Math.max(1, Math.round(size * dpr));
  canvas.width = p;
  canvas.height = p;
  scene.width = p;
  scene.height = p;
  layer.width = Math.max(1, Math.round(p / 4));
  layer.height = layer.width;
  blurB.width = Math.max(1, Math.round(p / 8));
  blurB.height = blurB.width;
  R = size * 0.42;
  cx = size / 2;
  cy = size / 2;
  buildRimBand();
  buildRimTab();
}

function drawParticles(t, rot, flick) {
  const ca = Math.cos(rot);
  const sa = Math.sin(rot);
  const ct = Math.cos(TILT);
  const st = Math.sin(TILT);

  bCount.fill(0);
  for (let i = 0; i < N; i++) {
    const wob = Math.sin(t * psp[i] + pph[i]) * pdr[i];
    const x = px[i] + wob;
    const y = py[i] + Math.cos(t * psp[i] * 0.8 + pph[i]) * pdr[i];
    const z = pz[i];
    const xr = x * ca + z * sa;
    const zr = -x * sa + z * ca;
    const yr = y * ct - zr * st;
    const zz = y * st + zr * ct;
    const front = zz > 0;
    const e = 1 - Math.abs(zz);
    let a = pb[i] * (front ? 1 : 0.30) * (1 + 0.95 * e * e * e);
    if (a > 1) a = 1;
    let lv = (a * 10) | 0;
    if (lv > 9) lv = 9;
    if (lv < 0) lv = 0;
    bIdx[i] = lv;
    bCount[lv]++;
    sxA[i] = cx + R * xr;
    syA[i] = cy + R * yr;
    ssA[i] = psz[i] * (front ? 1 : 0.7);
  }

  bOff[0] = 0;
  for (let i = 0; i < 10; i++) bOff[i + 1] = bOff[i] + bCount[i];
  for (let i = 0; i < 10; i++) bFill[i] = bOff[i];

  for (let b = 0; b < 10; b++) {
    const c = bCount[b];
    if (!c) continue;
    const tt = b / 9;
    ctx.fillStyle = rampColor(0.10 + tt * 0.86);
    ctx.globalAlpha = (0.18 + 0.82 * tt) * flick;
    const base = bOff[b];
    for (let i = 0; i < N; i++) {
      if (bIdx[i] !== b) continue;
      const s = ssA[i];
      ctx.fillRect(sxA[i] - s * 0.5, syA[i] - s * 0.5, s, s);
    }
  }
  ctx.globalAlpha = 1;
}

function drawBrightParticles(t, rot, flick) {
  const ca = Math.cos(rot);
  const sa = Math.sin(rot);
  const ct = Math.cos(TILT);
  const st = Math.sin(TILT);
  for (let i = 0; i < N; i += 7) {
    if (pb[i] < 0.80) continue;
    const wob = Math.sin(t * psp[i] + pph[i]) * pdr[i];
    const x = px[i] + wob;
    const y = py[i] + Math.cos(t * psp[i] * 0.8 + pph[i]) * pdr[i];
    const z = pz[i];
    const xr = x * ca + z * sa;
    const zr = -x * sa + z * ca;
    const yr = y * ct - zr * st;
    const zz = y * st + zr * ct;
    if (zz <= 0) continue;
    const k = 0.5 + 0.5 * Math.sin(t * psp[i] * 2 + pph[i]);
    const d = 3 + 5 * k;
    ctx.globalAlpha = 0.55 * k * flick;
    ctx.drawImage(spark, cx + R * xr - d / 2, cy + R * yr - d / 2, d, d);
  }
  ctx.globalAlpha = 1;
}

function drawLava(t, flick) {
  const pulse = 1 + 0.06 * Math.sin(t * TAU * 0.45);
  ctx.save();
  ctx.translate(cx, cy);
  ctx.scale(pulse, pulse);

  ctx.globalCompositeOperation = 'source-over';
  const crust = ctx.createRadialGradient(0, 0, 0, 0, 0, R * 0.30);
  crust.addColorStop(0, 'rgba(0,0,0,0.90)');
  crust.addColorStop(0.55, 'rgba(6,2,0,0.78)');
  crust.addColorStop(1, 'rgba(10,3,0,0)');
  ctx.fillStyle = crust;
  ctx.beginPath();
  ctx.arc(0, 0, R * 0.30, 0, TAU);
  ctx.fill();

  ctx.globalCompositeOperation = 'lighter';

  const rng = mulberry32(4242);
  for (let i = 0; i < 14; i++) {
    const ph = rng() * TAU;
    const sp = 0.16 + rng() * 0.30;
    const orb = 0.045 + rng() * 0.075;
    const rr = R * orb;
    const ax = Math.cos(t * sp + ph) * R * 0.075;
    const ay = Math.sin(t * sp * 0.8 + ph * 1.7) * R * 0.062;
    const rad = R * (0.090 + 0.090 * rng());
    const g = ctx.createRadialGradient(ax, ay, 0, ax, ay, rad);
    const hot = 0.55 + 0.45 * Math.sin(t * 0.9 + ph);
    g.addColorStop(0, 'rgba(255,246,214,' + (0.46 * hot * flick * P.core).toFixed(3) + ')');
    g.addColorStop(0.35, 'rgba(255,170,60,' + (0.24 * hot * flick * P.core).toFixed(3) + ')');
    g.addColorStop(1, 'rgba(255,110,16,0)');
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.arc(ax, ay, rad, 0, TAU);
    ctx.fill();
    void rr;
  }

  const core = ctx.createRadialGradient(0, 0, 0, 0, 0, R * 0.13);
  core.addColorStop(0, 'rgba(255,252,236,' + (0.72 * flick * P.core).toFixed(3) + ')');
  core.addColorStop(0.4, 'rgba(255,206,120,' + (0.34 * flick * P.core).toFixed(3) + ')');
  core.addColorStop(1, 'rgba(255,140,30,0)');
  ctx.fillStyle = core;
  ctx.beginPath();
  ctx.arc(0, 0, R * 0.13, 0, TAU);
  ctx.fill();

  ctx.restore();
  ctx.globalAlpha = 1;
}

function drawWisps(t, flick) {
  const rng = mulberry32(9091);
  ctx.lineCap = 'round';
  for (let i = 0; i < 26; i++) {
    const a0 = rng() * TAU;
    const r0 = R * (0.05 + 0.10 * rng());
    const r1 = R * (0.20 + 0.22 * rng());
    const sw = (0.5 + 1.5 * rng()) * (rng() < 0.5 ? -1 : 1);
    const sp = 0.10 + 0.22 * rng();
    const ph = rng() * TAU;
    const lw = 0.8 + 2.0 * rng();
    const al = 0.05 + 0.13 * rng();
    ctx.strokeStyle = rampColor(0.45 + 0.45 * rng());
    ctx.globalAlpha = al * flick * P.smoke * (0.7 + 0.3 * Math.sin(t * 0.8 + ph));
    ctx.lineWidth = lw;
    ctx.beginPath();
    for (let k = 0; k <= 22; k++) {
      const u = k / 22;
      const rr = r0 + (r1 - r0) * u;
      const ang = a0 + sw * u * u + t * sp;
      const x = cx + Math.cos(ang) * rr;
      const y = cy + Math.sin(ang) * rr * 0.82;
      if (k === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
}

function drawSmoke(t, flick) {
  const n = 7;
  const base = R * 0.30;
  for (let i = 0; i < n; i++) {
    const ph = i * 2.399;
    const sp = 0.10 + 0.05 * (i % 3);
    const ang = t * sp + ph;
    const d = R * 0.05 * (1 + 0.5 * Math.sin(t * 0.4 + ph));
    const x = cx + Math.cos(ang) * d;
    const y = cy + Math.sin(ang * 0.8) * d * 0.7;
    const s = base * (1.5 + 0.25 * Math.sin(t * 0.5 + ph));
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(ang * 0.5);
    ctx.globalAlpha = (0.26 + 0.10 * Math.sin(t * 0.7 + ph)) * flick * P.smoke;
    ctx.drawImage(smoke, -s / 2, -s / 2, s, s);
    ctx.restore();
  }
  ctx.globalAlpha = 1;
}

function drawRings(t, flick) {
  const rings = [
    { r: 1.06, tilt: 0.22, rot: 0.40, sp: 0.018, a: 0.30, lw: 1.5 },
    { r: 1.14, tilt: 0.55, rot: -0.30, sp: -0.013, a: 0.24, lw: 1.3 },
    { r: 1.24, tilt: 0.34, rot: 1.05, sp: 0.010, a: 0.19, lw: 1.1 },
    { r: 1.34, tilt: 0.68, rot: -0.85, sp: -0.007, a: 0.14, lw: 1.0 },
    { r: 1.46, tilt: 0.12, rot: 0.15, sp: 0.005, a: 0.10, lw: 0.9 }
  ];
  ctx.strokeStyle = '#c08a45';
  for (let i = 0; i < rings.length; i++) {
    const g = rings[i];
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(g.rot + t * g.sp);
    ctx.globalAlpha = g.a * flick * P.rim;
    ctx.lineWidth = g.lw;
    ctx.beginPath();
    ctx.ellipse(0, 0, R * g.r, R * g.r * Math.cos(g.tilt), 0, 0, TAU);
    ctx.stroke();
    ctx.restore();
  }
  ctx.globalAlpha = 1;
}

function drawRingTicks(t, flick) {
  ctx.save();
  ctx.translate(cx, cy);
  ctx.rotate(-0.30 + t * -0.013);
  ctx.strokeStyle = '#ffb24d';
  ctx.lineWidth = 1.2;
  ctx.globalAlpha = 0.55 * flick * P.rim;
  const rx = R * 1.14;
  const ry = R * 1.14 * Math.cos(0.55);
  ctx.beginPath();
  for (let i = 0; i < 72; i++) {
    const a = (i / 72) * TAU;
    const ca = Math.cos(a);
    const sa = Math.sin(a);
    const k0 = 1.0;
    const k1 = i % 6 === 0 ? 1.045 : 1.022;
    ctx.moveTo(ca * rx * k0, sa * ry * k0);
    ctx.lineTo(ca * rx * k1, sa * ry * k1);
  }
  ctx.stroke();
  ctx.restore();
  ctx.globalAlpha = 1;
}

function drawRimBand(rot, flick) {
  ctx.save();
  ctx.translate(cx, cy);
  ctx.rotate(rot);
  ctx.globalAlpha = 0.55 * flick * P.rim;
  const s = band.width / dpr;
  ctx.drawImage(band, -s / 2, -s / 2, s, s);
  ctx.restore();

  ctx.save();
  ctx.translate(cx, cy);
  ctx.rotate(rot * 0.35);
  ctx.globalAlpha = 0.85 * flick * P.rim;
  const s2 = bandTab.width / dpr;
  ctx.drawImage(bandTab, -s2 / 2, -s2 / 2, s2, s2);
  ctx.restore();
  ctx.globalAlpha = 1;
}

function drawSweep(t, flick) {
  if (P.sweep < 0.02) return;
  ctx.save();
  ctx.translate(cx, cy);
  ctx.rotate(t * 1.1);
  ctx.globalAlpha = 0.45 * P.sweep * flick;
  ctx.strokeStyle = '#ffd08a';
  ctx.lineWidth = 2.2;
  ctx.beginPath();
  ctx.arc(0, 0, R * 0.72, 0, 0.9);
  ctx.stroke();
  ctx.restore();
  ctx.globalAlpha = 1;
}

function drawBloom() {
  lctx.setTransform(1, 0, 0, 1, 0, 0);
  lctx.clearRect(0, 0, layer.width, layer.height);
  lctx.filter = 'blur(2px)';
  lctx.drawImage(scene, 0, 0, layer.width, layer.height);
  lctx.filter = 'none';
  bctx.setTransform(1, 0, 0, 1, 0, 0);
  bctx.clearRect(0, 0, blurB.width, blurB.height);
  bctx.filter = 'blur(2px)';
  bctx.drawImage(layer, 0, 0, blurB.width, blurB.height);
  bctx.filter = 'none';
  out.globalAlpha = 0.10;
  out.drawImage(layer, 0, 0, size, size);
  out.globalAlpha = 0.05;
  out.drawImage(blurB, 0, 0, size, size);
  out.globalAlpha = 1;
}

function initMic() {
  if (micTried) return;
  micTried = true;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
  navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true }
  }).then(function (stream) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    audioCtx = new AC();
    const src = audioCtx.createMediaStreamSource(stream);
    analyser = audioCtx.createAnalyser();
    analyser.fftSize = 1024;
    analyser.smoothingTimeConstant = 0.6;
    src.connect(analyser);
    dataArr = new Uint8Array(analyser.fftSize);
    micReady = true;
    if (audioCtx.state === 'suspended') audioCtx.resume();
  }).catch(function () {
    micReady = false;
  });
}

function readLevel() {
  if (!micReady || !analyser) return 0;
  analyser.getByteTimeDomainData(dataArr);
  let s = 0;
  for (let i = 0; i < dataArr.length; i++) {
    const v = (dataArr[i] - 128) / 128;
    s += v * v;
  }
  return Math.sqrt(s / dataArr.length);
}

function updateState(t, dt) {
  const raw = readLevel();
  const atk = raw > levelS ? 0.35 : 0.06;
  levelS += (raw - levelS) * atk;

  if (forced) {
    micState = forced;
  } else if (levelS > 0.055) {
    lastVoice = t;
    micState = SPEAKING;
  } else if (micState === SPEAKING) {
    if (t - lastVoice > 0.7) {
      micState = THINKING;
      thinkUntil = t + 2.2;
    }
  } else if (micState === THINKING) {
    if (t > thinkUntil) micState = LISTENING;
  }

  const tg = TARGETS[micState];
  const k = 1 - Math.exp(-dt / 0.30);
  P.rim += (tg.rim - P.rim) * k;
  P.core += (tg.core - P.core) * k;
  P.spin += (tg.spin - P.spin) * k;
  P.sweep += (tg.sweep - P.sweep) * k;
  P.iris += (tg.iris - P.iris) * k;
  P.smoke += (tg.smoke - P.smoke) * k;

  let target = tg.scale + Math.min(levelS, 0.25) * 0.02;
  if (target > 1.06) target = 1.06;
  if (target < 0.95) target = 0.95;
  scaleS += (target - scaleS) * k;
}

let last = 0;

function frame(now) {
  const t = now / 1000;
  let dt = last ? t - last : 0.016;
  if (dt > 0.05) dt = 0.05;
  if (dt < 0) dt = 0;
  last = t;

  updateState(t, dt);

  const flick = 1 + 0.05 * (Math.sin(t * 1.7) + Math.sin(t * 2.63 + 1.1) + Math.sin(t * 0.83 + 2.4)) / 3;
  const rot = t * 0.05 * P.spin;

  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.globalCompositeOperation = 'source-over';
  ctx.globalAlpha = 1;
  ctx.filter = 'none';
  ctx.clearRect(0, 0, size, size);

  ctx.save();
  ctx.translate(cx, cy);
  ctx.scale(scaleS, scaleS);
  ctx.translate(-cx, -cy);

  ctx.globalCompositeOperation = 'lighter';
  drawRings(t, flick);
  drawRingTicks(t, flick);
  drawParticles(t, rot, flick);
  drawBrightParticles(t, rot, flick);
  drawSmoke(t, flick);
  drawWisps(t, flick);
  drawLava(t, flick);
  drawSweep(t, flick);
  drawRimBand(rot, flick);

  ctx.restore();

  out.setTransform(dpr, 0, 0, dpr, 0, 0);
  out.globalCompositeOperation = 'source-over';
  out.globalAlpha = 1;
  out.clearRect(0, 0, size, size);
  out.drawImage(scene, 0, 0, size, size);
  out.globalCompositeOperation = 'lighter';
  drawBloom();

  requestAnimationFrame(frame);
}

window.jarvis = {
  setState: function (n) {
    forced = TARGETS[n] ? n : null;
  },
  getState: function () {
    return micState;
  },
  get level() {
    return levelS;
  },
  get scale() {
    return scaleS;
  },
  get mic() {
    return micReady;
  }
};

buildSpark();
buildSmokeSprite();
buildParticles();
resize();
window.addEventListener('resize', resize);
if (window.ResizeObserver) new ResizeObserver(resize).observe(canvas);
initMic();
window.addEventListener('pointerdown', initMic);
window.addEventListener('keydown', initMic);
requestAnimationFrame(frame);
})();
