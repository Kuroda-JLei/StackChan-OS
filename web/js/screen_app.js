import { EMOTIONS, StackChanFace, normalizeEmotion } from './pet_renderer.js?v=20261205';
import { CENTER_POSE, DEFAULT_LIMITS, clampSafePose } from './protocol.js';

const params = new URLSearchParams(location.search);
if (params.get('pure') === '1') {
  document.body.classList.add('pure');
}

const $ = (id) => document.getElementById(id);

// --- Audio Synth Helper ---
let audioCtx = null;
function getAudioCtx() {
  if (!audioCtx && (window.AudioContext || window.webkitAudioContext)) {
    const Ctor = window.AudioContext || window.webkitAudioContext;
    audioCtx = new Ctor();
  }
  if (audioCtx && audioCtx.state === 'suspended') {
    audioCtx.resume().catch(() => {});
  }
  return audioCtx;
}

function playTone(freq, duration = 0.14, type = 'sine', gainPeak = 0.11) {
  const ctx = getAudioCtx();
  if (!ctx) return;
  const now = ctx.currentTime;
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  osc.type = type;
  osc.frequency.setValueAtTime(freq, now);
  gain.gain.setValueAtTime(0.001, now);
  gain.gain.exponentialRampToValueAtTime(gainPeak, now + 0.012);
  gain.gain.exponentialRampToValueAtTime(0.001, now + duration);
  osc.connect(gain);
  gain.connect(ctx.destination);
  osc.start(now);
  osc.stop(now + duration + 0.02);
}

function playWoodblock() {
  const ctx = getAudioCtx();
  if (!ctx) return;
  const now = ctx.currentTime;
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  osc.type = 'triangle';
  osc.frequency.setValueAtTime(740, now);
  osc.frequency.exponentialRampToValueAtTime(320, now + 0.075);
  gain.gain.setValueAtTime(0.16, now);
  gain.gain.exponentialRampToValueAtTime(0.001, now + 0.09);
  osc.connect(gain);
  gain.connect(ctx.destination);
  osc.start(now);
  osc.stop(now + 0.1);
}

function setLedColor(color) {
  document.documentElement.style.setProperty('--led-color', color);
  document.documentElement.style.setProperty('--led-glow', color);
}

// --- WebSocket Sync (Silent Background Link) ---
const wsUrl = params.get('ws') || 'ws://127.0.0.1:8765/ws';
let ws = null;
let wsRole = 'observer';
let cmdSeq = 0;

function sendPoseCmd(yaw, pitch) {
  if (!ws || ws.readyState !== WebSocket.OPEN || wsRole !== 'controller') return;
  const safe = clampSafePose(yaw, pitch, DEFAULT_LIMITS);
  ws.send(JSON.stringify({
    type: 'cmd',
    id: `screen-${++cmdSeq}`,
    yaw: safe.yaw,
    pitch: safe.pitch,
  }));
}

function connectWs() {
  try {
    ws = new WebSocket(wsUrl);
  } catch {
    return;
  }

  ws.addEventListener('open', () => {
    ws.send(JSON.stringify({ type: 'hello', client: 'screen_ui', version: 2 }));
    ws.send(JSON.stringify({ type: 'state_req' }));
  });

  ws.addEventListener('message', (event) => {
    try {
      const msg = JSON.parse(event.data);
      if (msg.type === 'hello' || msg.type === 'role') {
        wsRole = msg.role || wsRole;
      } else if (msg.type === 'state') {
        if (msg.emotion) {
          const expr = normalizeEmotion(msg.emotion);
          if (EMOTIONS[expr]) face.setEmotion(expr);
        }
        if (typeof msg.speaking === 'boolean' || typeof msg.voice_level === 'number') {
          const lvl = typeof msg.voice_level === 'number'
            ? msg.voice_level
            : (msg.speaking ? 0.65 : 0);
          face.setSpeakingLevel(lvl);
        }
        if (msg.led) setLedColor(msg.led);
      }
    } catch {
      // Ignore malformed packets
    }
  });

  ws.addEventListener('close', () => {
    wsRole = 'observer';
    setTimeout(connectWs, 4500);
  });
}

// --- Pure Pointer Drag Swipe Carousel (Zero Arrows, Zero Text) ---
const viewport = $('screenViewport');
const track = $('screenTrack');
const tickStrip = $('tickStrip');
const ticks = Array.from(document.querySelectorAll('.tick-mark'));

const SLIDE_COUNT = 5;
const SCREEN_W = 320;
let currentSlide = 0;
let fadeTimer = null;
let swipeState = null;

function revealTicks() {
  tickStrip.classList.remove('quiet');
  clearTimeout(fadeTimer);
  if (currentSlide === 0) {
    fadeTimer = setTimeout(() => tickStrip.classList.add('quiet'), 1800);
  }
}

function goToSlide(index) {
  const prevSlide = currentSlide;
  currentSlide = Math.max(0, Math.min(SLIDE_COUNT - 1, index));
  track.classList.remove('dragging');
  track.style.transform = `translate3d(${-currentSlide * SCREEN_W}px, 0, 0)`;
  ticks.forEach((t, i) => t.classList.toggle('active', i === currentSlide));
  revealTicks();

  if (prevSlide === 1 && currentSlide !== 1) stopDanceServo();
  if (prevSlide === 2 && currentSlide !== 2) stopMicLoop();
  if (currentSlide === 3 && prevSlide !== 3) {
    setTimeout(() => {
      if (currentSlide === 3 && simonSeq.length === 0) startSimonGame();
    }, 320);
  }
}

viewport.addEventListener('pointerdown', (e) => {
  if (e.target.closest('#micToggleBtn')) return;
  try {
    viewport.setPointerCapture(e.pointerId);
  } catch {
    // Ignore if pointer capture is unavailable
  }
  swipeState = {
    id: e.pointerId,
    startX: e.clientX,
    startY: e.clientY,
    deltaX: 0,
    dragged: false,
    startTime: performance.now(),
    target: e.target,
    clientX: e.clientX,
    clientY: e.clientY,
  };
  viewport.classList.add('grabbing');
  track.classList.add('dragging');
});

viewport.addEventListener('pointermove', (e) => {
  if (!swipeState || e.pointerId !== swipeState.id) return;
  const dx = e.clientX - swipeState.startX;
  const dy = e.clientY - swipeState.startY;
  if (!swipeState.dragged && (Math.abs(dx) > 8 || Math.abs(dy) > 8)) {
    if (Math.abs(dx) >= Math.abs(dy) * 0.85) {
      swipeState.dragged = true;
      tickStrip.classList.remove('quiet');
    } else {
      swipeState = null;
      viewport.classList.remove('grabbing');
      track.classList.remove('dragging');
      return;
    }
  }
  if (!swipeState.dragged) return;
  swipeState.deltaX = dx;
  const base = -currentSlide * SCREEN_W;
  const offset = (currentSlide === 0 && dx > 0) || (currentSlide === SLIDE_COUNT - 1 && dx < 0)
    ? dx * 0.24
    : dx;
  track.style.transform = `translate3d(${base + offset}px, 0, 0)`;
});

function handleTapOnSlide(slideIdx, info) {
  if (slideIdx === 0) tapFace(info.clientX, info.clientY);
  else if (slideIdx === 1) cycleDanceMode();
  else if (slideIdx === 2) tapDrum(info.clientX, info.clientY);
  else if (slideIdx === 3) tapSimonTarget(info.target);
  else if (slideIdx === 4) tapZen(info.clientX, info.clientY);
}

function finishPointer(e) {
  if (!swipeState || e.pointerId !== swipeState.id) return;
  const state = swipeState;
  swipeState = null;
  viewport.classList.remove('grabbing');
  try {
    if (viewport.hasPointerCapture(e.pointerId)) {
      viewport.releasePointerCapture(e.pointerId);
    }
  } catch {
    // Ignore
  }

  if (state.dragged) {
    const dt = Math.max(1, performance.now() - state.startTime);
    const velocity = Math.abs(state.deltaX) / dt;
    const step = Math.abs(state.deltaX) > 28 || (Math.abs(state.deltaX) > 12 && velocity > 0.18)
      ? (state.deltaX < 0 ? 1 : -1)
      : 0;
    goToSlide(currentSlide + step);
  } else {
    goToSlide(currentSlide);
    handleTapOnSlide(currentSlide, state);
  }
}

viewport.addEventListener('pointerup', finishPointer);
viewport.addEventListener('pointercancel', finishPointer);

// Subtle trackpad horizontal wheel support
let wheelLock = 0;
viewport.addEventListener('wheel', (e) => {
  if (Math.abs(e.deltaX) < 18 || performance.now() - wheelLock < 420) return;
  wheelLock = performance.now();
  goToSlide(currentSlide + (e.deltaX > 0 ? 1 : -1));
}, { passive: true });

// --- Slide 0: Monochrome Living Face ---
const faceCanvas = $('faceCanvas');
const face = new StackChanFace(faceCanvas);
const startExpr = normalizeEmotion(params.get('expr') || 'neutral');
face.setEmotion(EMOTIONS[startExpr] ? startExpr : 'neutral');

let emotionResetTimer = 0;
function setTransientEmotion(expr, ms = 1800) {
  face.setEmotion(expr);
  clearTimeout(emotionResetTimer);
  emotionResetTimer = setTimeout(() => {
    face.setEmotion('neutral');
  }, ms);
}

let lastFaceTap = 0;
function tapFace(clientX, clientY) {
  const rect = faceCanvas.getBoundingClientRect();
  const nx = ((clientX - rect.left) / rect.width) * 2 - 1;
  const ny = ((clientY - rect.top) / rect.height) * 2 - 1;
  const now = performance.now();

  if (now - lastFaceTap < 340) {
    face.blinkNow();
    setTransientEmotion('happy', 1800);
    setLedColor('rgba(94, 234, 212, 0.7)');
    sendPoseCmd(0, 34);
    setTimeout(() => sendPoseCmd(CENTER_POSE.yaw, CENTER_POSE.pitch), 220);
  } else {
    face.react(nx, ny);
    setLedColor('rgba(96, 165, 250, 0.65)');
  }
  lastFaceTap = now;
}

// --- Slide 1: Kinetic Dot-Matrix Dance Synthesizer ---
const danceCanvas = $('danceCanvas');
const danceCtx = danceCanvas.getContext('2d');
const DANCE_MODES = [
  { color: '#5eead4', speed: 0.9, active: false, fn: null },
  {
    color: '#5eead4',
    speed: 3.1,
    active: true,
    fn: (t) => ({ yaw: Math.sin(t * 3.1) * 34, pitch: CENTER_POSE.pitch + Math.sin(t * 6.2) * 11 }),
  },
  {
    color: '#fbbf24',
    speed: 4.5,
    active: true,
    fn: (t) => ({ yaw: Math.sin(t * 2.3) * 16, pitch: CENTER_POSE.pitch - Math.abs(Math.sin(t * 5.2)) * 16 + 6 }),
  },
  {
    color: '#60a5fa',
    speed: 3.6,
    active: true,
    fn: (t) => {
      const steps = [
        { yaw: -28, pitch: CENTER_POSE.pitch - 10 },
        { yaw: 0, pitch: CENTER_POSE.pitch + 8 },
        { yaw: 28, pitch: CENTER_POSE.pitch - 10 },
        { yaw: 0, pitch: CENTER_POSE.pitch },
      ];
      return steps[Math.floor(t * 2.5) % 4];
    },
  },
];
let danceIdx = 0;
let lastDanceCmdAt = 0;

function stopDanceServo() {
  if (danceIdx !== 0) {
    danceIdx = 0;
    sendPoseCmd(CENTER_POSE.yaw, CENTER_POSE.pitch);
  }
}

function cycleDanceMode() {
  danceIdx = (danceIdx + 1) % DANCE_MODES.length;
  const m = DANCE_MODES[danceIdx];
  setLedColor(m.active ? m.color : 'rgba(244, 246, 249, 0.45)');
  playTone(m.active ? 380 + danceIdx * 90 : 240, 0.08, 'triangle', 0.09);
  if (!m.active) sendPoseCmd(CENTER_POSE.yaw, CENTER_POSE.pitch);
}

function renderDanceCanvas(now) {
  const t = now * 0.001;
  const mode = DANCE_MODES[danceIdx];
  danceCtx.fillStyle = '#050608';
  danceCtx.fillRect(0, 0, 320, 240);

  const cols = 18;
  const rows = 11;
  const spacingX = 16;
  const spacingY = 18;
  const originX = (320 - (cols - 1) * spacingX) / 2;
  const originY = (240 - (rows - 1) * spacingY) / 2;

  for (let r = 0; r < rows; r += 1) {
    for (let c = 0; c < cols; c += 1) {
      const nx = c / (cols - 1) - 0.5;
      const ny = r / (rows - 1) - 0.5;
      const dist = Math.hypot(nx, ny);
      const wave = mode.active
        ? Math.sin(dist * 9.5 - t * mode.speed * 2.2) + Math.cos(nx * 5 + t * mode.speed) * 0.5
        : Math.sin(dist * 6 - t * 1.4) * 0.45;

// Boost dot sizes for physical 2.0-inch 320x240 ILI9342C legibility
      const radius = Math.max(1.4, (mode.active ? 3.2 : 2.1) + wave * (mode.active ? 1.8 : 0.9));
      const yLift = wave * (mode.active ? 7 : 3);
      const alpha = Math.max(0.12, Math.min(0.95, 0.35 + wave * 0.42));

      danceCtx.beginPath();
      danceCtx.arc(originX + c * spacingX, originY + r * spacingY - yLift, radius, 0, Math.PI * 2);
      danceCtx.fillStyle = mode.active && dist < 0.36 ? mode.color : `rgba(244, 246, 249, ${alpha.toFixed(2)})`;
      danceCtx.fill();
    }
  }

  // Minimal floating StackChan gaze eyes inside the wave field when dancing
  if (mode.active) {
    const bobY = Math.sin(t * mode.speed * 2) * 5;
    const lookX = Math.sin(t * mode.speed) * 7;
    danceCtx.strokeStyle = '#ffffff';
    danceCtx.lineWidth = 3;
    danceCtx.lineCap = 'round';
    [-22, 22].forEach((ex) => {
      danceCtx.beginPath();
      danceCtx.arc(160 + ex + lookX, 120 + bobY, 7, Math.PI * 1.12, Math.PI * 1.88);
      danceCtx.stroke();
    });

    if (now - lastDanceCmdAt > 50) {
      lastDanceCmdAt = now;
      const p = mode.fn(t);
      sendPoseCmd(p.yaw, p.pitch);
    }
  }
}

// --- Slide 2: Acoustic Particle Ripple Drum & Breath ---
const drumCanvas = $('drumCanvas');
const drumCtx = drumCanvas.getContext('2d');
let drumCount = 0;
let drumRipples = [];
let drumPulse = 0;
let micStream = null;
let micAnalyser = null;
let lastMicHit = 0;

function triggerDrum(cx = 160, cy = 120, color = '#5eead4', fromMic = false) {
  drumCount += 1;
  $('drumCount').textContent = String(drumCount).padStart(2, '0');
  drumPulse = 1;
  drumRipples.push({ x: cx, y: cy, r: 14, maxR: 150, alpha: 1, color });
  setLedColor(color);
  playTone(fromMic ? 520 : 210 + (drumCount % 4) * 55, 0.1, 'triangle', 0.14);

  sendPoseCmd((drumCount % 2 === 0 ? 1 : -1) * 14, CENTER_POSE.pitch - 8);
  setTimeout(() => sendPoseCmd(CENTER_POSE.yaw, CENTER_POSE.pitch), 140);
}

function tapDrum(clientX, clientY) {
  const rect = drumCanvas.getBoundingClientRect();
  const x = clientX - rect.left;
  const y = clientY - rect.top;
  const palette = ['#5eead4', '#60a5fa', '#fbbf24', '#fb7185'];
  triggerDrum(x, y, palette[drumCount % palette.length], false);
}

function stopMicLoop() {
  if (micStream) {
    micStream.getTracks().forEach((t) => t.stop());
    micStream = null;
  }
  micAnalyser = null;
  $('micToggleBtn')?.classList.remove('active');
}

async function toggleMic() {
  if (micStream) {
    stopMicLoop();
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia) return;
  try {
    micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const ctx = getAudioCtx();
    const src = ctx.createMediaStreamSource(micStream);
    micAnalyser = ctx.createAnalyser();
    micAnalyser.fftSize = 256;
    src.connect(micAnalyser);
    $('micToggleBtn').classList.add('active');
  } catch {
    $('micToggleBtn')?.classList.remove('active');
  }
}

$('micToggleBtn').addEventListener('click', (e) => {
  e.stopPropagation();
  toggleMic();
});

const micBuf = new Uint8Array(128);
function renderDrumCanvas(now) {
  const t = now * 0.001;
  drumPulse *= 0.88;

  if (micAnalyser && currentSlide === 2) {
    micAnalyser.getByteTimeDomainData(micBuf);
    let sum = 0;
    for (let i = 0; i < micBuf.length; i += 1) {
      const v = (micBuf[i] - 128) / 128;
      sum += v * v;
    }
    const rms = Math.sqrt(sum / micBuf.length);
    if (rms > 0.14 && now - lastMicHit > 240) {
      lastMicHit = now;
      triggerDrum(160, 120, '#5eead4', true);
    }
  }

  drumCtx.fillStyle = '#050608';
  drumCtx.fillRect(0, 0, 320, 240);

  // Orbiting phosphor dots around center numeral (sized for 2.0" LCD)
  const orbDots = 20;
  const baseR = 56 + drumPulse * 14;
  for (let i = 0; i < orbDots; i += 1) {
    const a = (i / orbDots) * Math.PI * 2 + t * 0.45;
    const r = baseR + Math.sin(t * 3 + i) * (2.5 + drumPulse * 4);
    drumCtx.beginPath();
    drumCtx.arc(160 + Math.cos(a) * r, 120 + Math.sin(a) * r, 2.8 + drumPulse * 1.4, 0, Math.PI * 2);
    drumCtx.fillStyle = `rgba(94, 234, 212, ${(0.35 + drumPulse * 0.55).toFixed(2)})`;
    drumCtx.fill();
  }

  // Shockwave rings
  drumRipples = drumRipples.filter((rp) => rp.alpha > 0.03);
  for (const rp of drumRipples) {
    rp.r += 4.2;
    rp.alpha *= 0.91;
    drumCtx.beginPath();
    drumCtx.arc(rp.x, rp.y, rp.r, 0, Math.PI * 2);
    drumCtx.strokeStyle = rp.color;
    drumCtx.globalAlpha = rp.alpha;
    drumCtx.lineWidth = 2;
    drumCtx.stroke();
    drumCtx.globalAlpha = 1;
  }
}

// --- Slide 3: Phosphor Matrix Simon Says ---
const SIMON_FREQS = [329.63, 392.0, 523.25, 659.25];
const SIMON_COLORS = ['#38bdf8', '#fbbf24', '#fb7185', '#34d399'];
const simonCells = Array.from(document.querySelectorAll('.simon-cell'));
let simonSeq = [];
let simonIdx = 0;
let simonReady = false;
let simonTimers = [];

function clearSimonTimers() {
  simonTimers.forEach((t) => clearTimeout(t));
  simonTimers = [];
}

function flashSimonCell(idx, ms = 250) {
  const cell = simonCells[idx];
  if (!cell) return;
  cell.classList.add('lit');
  setLedColor(SIMON_COLORS[idx]);
  playTone(SIMON_FREQS[idx], ms / 1000, 'sine', 0.12);
  simonTimers.push(setTimeout(() => cell.classList.remove('lit'), ms));
}

function nextSimonRound() {
  if (currentSlide !== 3) return;
  simonReady = false;
  simonIdx = 0;
  simonSeq.push(Math.floor(Math.random() * 4));
  $('simonLevel').textContent = String(simonSeq.length).padStart(2, '0');

  simonSeq.forEach((padIdx, step) => {
    simonTimers.push(setTimeout(() => {
      if (currentSlide !== 3) return;
      flashSimonCell(padIdx, 250);
      if (step === simonSeq.length - 1) {
        simonTimers.push(setTimeout(() => { simonReady = true; }, 300));
      }
    }, 360 + step * 420));
  });
}

function startSimonGame() {
  clearSimonTimers();
  simonSeq = [];
  simonIdx = 0;
  nextSimonRound();
}

function tapSimonTarget(target) {
  const cell = target.closest('.simon-cell');
  if (!cell || !simonReady) return;
  const idx = Number(cell.dataset.pad);
  flashSimonCell(idx, 180);

  if (idx === simonSeq[simonIdx]) {
    simonIdx += 1;
    if (simonIdx >= simonSeq.length) {
      simonReady = false;
      setTransientEmotion('happy', 1500);
      simonTimers.push(setTimeout(nextSimonRound, 560));
    }
  } else {
    simonReady = false;
    playTone(145, 0.25, 'sawtooth', 0.09);
    $('simonLevel').textContent = '--';
    setTransientEmotion('dizzy', 1200);
    simonTimers.push(setTimeout(startSimonGame, 850));
  }
}

// --- Slide 4: Zen Orbital Harmonics (Mokuyu Resonator) ---
const zenCanvas = $('zenCanvas');
const zenCtx = zenCanvas.getContext('2d');
let merit = Number(localStorage.getItem('stackchan_merit') || 0);
let mood = 0;
let zenSquash = 0;
let zenWaves = [];

function syncZenNumeral() {
  $('zenCount').textContent = String(merit).padStart(3, '0');
}

function tapZen(clientX, clientY) {
  merit += 1;
  mood += 10;
  zenSquash = 1;
  localStorage.setItem('stackchan_merit', String(merit));
  playWoodblock();

  const rect = zenCanvas.getBoundingClientRect();
  const x = clientX - rect.left;
  const y = clientY - rect.top;

  if (mood >= 100) {
    mood = 0;
    zenWaves.push({ x: 160, y: 120, r: 24, alpha: 1, color: '#34d399' });
    setLedColor('#34d399');
    setTransientEmotion('happy', 1800);
    playTone(587.33, 0.13, 'triangle', 0.13);
    setTimeout(() => playTone(783.99, 0.18, 'triangle', 0.13), 100);
    sendPoseCmd(0, CENTER_POSE.pitch - 12);
    setTimeout(() => sendPoseCmd(CENTER_POSE.yaw, CENTER_POSE.pitch), 220);
  } else {
    zenWaves.push({ x, y, r: 16, alpha: 0.9, color: '#fbbf24' });
    setLedColor('#fbbf24');
  }
  syncZenNumeral();
}

function renderZenCanvas(now) {
  const t = now * 0.001;
  zenSquash *= 0.84;

  zenCtx.fillStyle = '#050608';
  zenCtx.fillRect(0, 0, 320, 240);

  // Progress aura arc (0 -> 100%)
  const pct = mood / 100;
  zenCtx.beginPath();
  zenCtx.arc(160, 120, 62 - zenSquash * 6, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * pct);
  zenCtx.strokeStyle = 'rgba(251, 191, 36, 0.72)';
  zenCtx.lineWidth = 2.5;
  zenCtx.stroke();

  // Orbital harmonic bead ring (sized for 2.0" LCD)
  const beads = 28;
  const ringR = 48 - zenSquash * 5;
  for (let i = 0; i < beads; i += 1) {
    const a = (i / beads) * Math.PI * 2 - t * 0.25;
    const x = 160 + Math.cos(a) * ringR;
    const y = 120 + Math.sin(a) * ringR;
    zenCtx.beginPath();
    zenCtx.arc(x, y, i % 3 === 0 ? 3.2 : 1.8, 0, Math.PI * 2);
    zenCtx.fillStyle = i % 3 === 0 ? 'rgba(251, 191, 36, 0.78)' : 'rgba(244, 246, 249, 0.24)';
    zenCtx.fill();
  }

  // Expanding Zen waves
  zenWaves = zenWaves.filter((w) => w.alpha > 0.02);
  for (const w of zenWaves) {
    w.r += 3.2;
    w.alpha *= 0.93;
    zenCtx.beginPath();
    zenCtx.arc(w.x, w.y, w.r, 0, Math.PI * 2);
    zenCtx.strokeStyle = w.color;
    zenCtx.globalAlpha = w.alpha;
    zenCtx.lineWidth = 1.6;
    zenCtx.stroke();
    zenCtx.globalAlpha = 1;
  }
}

// --- Unified 60fps Frame Loop (Renders active slide + adjacent neighbors during swipe) ---
function mainLoop(now) {
  face.render(now);
  if (currentSlide === 1 || swipeState?.dragged) renderDanceCanvas(now);
  if (currentSlide === 2 || swipeState?.dragged) renderDrumCanvas(now);
  if (currentSlide === 4 || swipeState?.dragged) renderZenCanvas(now);
  requestAnimationFrame(mainLoop);
}

syncZenNumeral();
const initialSlide = Number(params.get('slide') || 0);
goToSlide(Number.isFinite(initialSlide) ? initialSlide : 0);
window.addEventListener('keydown', (e) => {
  if (e.key === 'ArrowRight') goToSlide(currentSlide + 1);
  else if (e.key === 'ArrowLeft') goToSlide(currentSlide - 1);
});
connectWs();
requestAnimationFrame(mainLoop);
