// The overlay: the buddy arrow that follows the mouse and flies to things, its speech bubble, the marks it
// draws around things, the user's circle while they ask, and the diagram card / freehand drawings.
// Everything is in DIPs (CSS px); the engine converts its screen pixels before sending.
const P = window.pointy;
const $ = (s) => document.querySelector(s);
const NS = 'http://www.w3.org/2000/svg';
const svg = (tag, attrs = {}, parent) => {
  const el = document.createElementNS(NS, tag);
  for (const k in attrs) el.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(el);
  return el;
};
const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
const easeOut = (t) => 1 - Math.pow(1 - t, 3);
const now = () => performance.now() / 1000;
const ARROW = { idle: '#f5b700', thinking: '#f5b700', acting: '#f5b700', searching: '#f5b700',
  listening: '#ff6b5e', dictating: '#ff6b5e', paused: '#8a93a6', teaching: '#f5b700' };
const REST_ANGLE = -45;           // tip up-left, like a normal cursor
const OFFSET = { x: 14, y: 18 };  // where the buddy sits next to the real cursor
const S = { state: 'idle', showIdle: true, fullscreen: false, rate: 0, level: 0, follow: false };

// ---------- the buddy ----------
// All positions are desktop DIPs. This window covers one monitor (`mine`); #world is shifted so the part of
// the scene on this monitor shows here, and what's on other monitors shows in their overlays.
let screens = { all: [], mine: { x: screenX, y: screenY, width: innerWidth, height: innerHeight } };
function screenAt(x, y) {  // the monitor a point is on (the nearest one if it's off every screen)
  const d = (b) => Math.max(b.x - x, 0, x - b.x - b.width) + Math.max(b.y - y, 0, y - b.y - b.height);
  return (screens.all.length ? screens.all : [screens.mine]).reduce((a, b) => (d(b) < d(a) ? b : a));
}
let cursor = { x: screenX + innerWidth / 2, y: screenY + innerHeight / 2 };
P.onCursor((p) => { cursor = { x: p.x, y: p.y }; wake(); });
const B = { x: cursor.x + OFFSET.x, y: cursor.y + OFFSET.y, vx: 0, vy: 0, angle: REST_ANGLE,
  flight: null, target: null, level: 0, bars: new Array(20).fill(0) };
const buddyEl = $('#buddy'), arrowG = $('#arrow'), arrowPoly = $('#arrow polygon'), halo = $('#halo');
const haloLines = B.bars.map(() => svg('line', {}, halo));

function home() { return { x: cursor.x + OFFSET.x, y: cursor.y + OFFSET.y }; }

function fly(end) {
  const sx = B.x, sy = B.y, dx = end.x - sx, dy = end.y - sy, dist = Math.hypot(dx, dy);
  if (dist < 4) return;
  const nx = -dy / dist, ny = dx / dist, bend = Math.min(140, dist * 0.22);  // a gentle arc
  B.flight = { sx, sy, cx: sx + dx / 2 + nx * bend, cy: sy + dy / 2 + ny * bend, ex: end.x, ey: end.y,
    t0: now(), dur: Math.min(0.95, 0.38 + dist / 2600) };
}

function turn(a, b, dt, speed) {
  const diff = ((b - a + 540) % 360) - 180;
  return a + diff * Math.min(1, dt * speed);
}

function move(t, dt) {
  const f = B.flight;
  if (f) {
    const k = Math.min(1, (t - f.t0) / f.dur), e = ease(k);
    const x = (1 - e) ** 2 * f.sx + 2 * (1 - e) * e * f.cx + e * e * f.ex;
    const y = (1 - e) ** 2 * f.sy + 2 * (1 - e) * e * f.cy + e * e * f.ey;
    const tx = 2 * (1 - e) * (f.cx - f.sx) + 2 * e * (f.ex - f.cx), ty = 2 * (1 - e) * (f.cy - f.sy) + 2 * e * (f.ey - f.cy);
    if (Math.hypot(tx, ty) > 1e-3 && k < 0.92) B.angle = turn(B.angle, Math.atan2(ty, tx) * 180 / Math.PI + 90, dt, 18);
    B.vx = (x - B.x) / Math.max(dt, 1e-3); B.vy = (y - B.y) / Math.max(dt, 1e-3);
    B.x = x; B.y = y;
    if (k >= 1) { B.flight = null; if (B.target) ripple(B.x, B.y); }
    return;
  }
  let goal;
  if (B.target && bubble) goal = B.target;
  else {
    if (B.target) {  // the bubble is gone: head home
      B.target = null;
      const h = home();
      if (Math.hypot(h.x - B.x, h.y - B.y) > 60) return fly(h);
    }
    goal = home();
  }
  const k = 520, c = 2 * Math.sqrt(k);  // critically damped: keeps up with the mouse without wobble
  B.vx += ((goal.x - B.x) * k - B.vx * c) * dt;
  B.vy += ((goal.y - B.y) * k - B.vy * c) * dt;
  B.x += B.vx * dt; B.y += B.vy * dt;
  B.angle = turn(B.angle, REST_ANGLE, dt, 10);
}

function ripple(x, y) {
  const c = svg('circle', { cx: x, cy: y, r: 32, class: 'ripple' }, $('#ink'));
  c.style.transformOrigin = `${x}px ${y}px`;
  c.animate([{ transform: 'scale(.16)', opacity: 0.9 }, { transform: 'scale(1)', opacity: 0 }],
    { duration: 750, easing: 'cubic-bezier(.2,.7,.3,1)' }).onfinish = () => c.remove();
}

function drawBuddy(t, dt) {
  const hearing = S.state === 'listening' || S.state === 'dictating';
  B.level += ((hearing ? S.level : 0) - B.level) * Math.min(1, dt * 14);
  const breathe = S.state === 'idle' && !B.flight ? 1 + 0.035 * Math.sin(t * 2.2) : 1;
  buddyEl.style.transform = `translate3d(${B.x - 70}px, ${B.y - 70}px, 0)`;
  arrowG.setAttribute('transform', `rotate(${B.angle} 70 70) translate(70 70) scale(${breathe}) translate(-70 -70)`);
  arrowPoly.style.fill = ARROW[S.state] || ARROW.idle;
  // sound bars round the arrow's body while it listens
  const show = hearing || B.level > 0.01;
  halo.style.display = show ? '' : 'none';
  if (!show) return;
  const r = (B.angle + 90) * Math.PI / 180, cx = 70 + Math.cos(r) * 15, cy = 70 + Math.sin(r) * 15;
  const n = B.bars.length;
  B.bars.forEach((v, i) => {
    const noise = Math.abs(Math.sin(i * 1.7 + t * 9));
    B.bars[i] = v + ((0.25 + 0.75 * noise) * B.level - v) * Math.min(1, dt * 18);
    const a = 2 * Math.PI * i / n, r0 = 24, r1 = r0 + 3 + B.bars[i] * 16;
    const l = haloLines[i];
    l.setAttribute('x1', cx + Math.cos(a) * r0); l.setAttribute('y1', cy + Math.sin(a) * r0);
    l.setAttribute('x2', cx + Math.cos(a) * r1); l.setAttribute('y2', cy + Math.sin(a) * r1);
  });
  halo.style.opacity = hearing ? 0.9 : 0.9 * B.level;
}

// ---------- the speech bubble ----------
const bubbleEl = $('#bubble'), labelEl = $('#bubble .label'), textEl = $('#bubble .text'), thinkEl = $('#think');
let bubble = null;  // {t0, hold, fade0, words, chars, shown}

function cps() { return 13 * (1 + 0.1 * S.rate); }  // about the speed Pointy speaks

function showBubble(text, label, t0, sticky) {
  labelEl.textContent = label || '';
  textEl.textContent = '';
  const words = [];
  text.split(/\s+/).filter(Boolean).forEach((w, i) => {
    if (i) textEl.appendChild(document.createTextNode(' '));
    const s = document.createElement('span');
    s.className = 'w';
    s.textContent = w;
    textEl.appendChild(s);
    words.push(s);
  });
  const replacing = bubble && !bubble.fade0 && bubbleEl.classList.contains('show');
  bubble = { t0, fade0: null, words, chars: text.length, shown: replacing,
    hold: sticky ? Infinity : t0 + text.length / cps() + 3.5,
    w: bubbleEl.firstElementChild.offsetWidth, h: bubbleEl.firstElementChild.offsetHeight };
  if (replacing) {  // a new line in the same bubble: a small nudge instead of a fresh pop
    bubbleEl.firstElementChild.animate([{ transform: 'scale(.97)' }, { transform: 'none' }],
      { duration: 260, easing: 'cubic-bezier(.34,1.45,.55,1)' });
  } else {
    bubbleEl.classList.remove('show');
  }
}

function say(d) {
  B.target = null;
  let delay = 0;
  if (d.target) {
    fly({ x: d.target[0], y: d.target[1] });
    B.target = { x: d.target[0], y: d.target[1] };
    if (B.flight) delay = B.flight.dur;  // the bubble opens once the arrow has landed
  }
  showBubble(d.text, d.label, now() + delay, d.sticky);
  if (delay) bubble.shown = false, bubbleEl.classList.remove('show');
  if (d.ink) addInk(d.ink, delay);
}

function finish() {  // the end of a presented answer: let the last bubble linger, then go
  if (bubble && bubble.hold === Infinity) {
    const t = now();
    bubble.hold = Math.max(t, bubble.t0 + bubble.chars / cps()) + 3;
  }
}

function dismiss() {
  if (bubble && !bubble.fade0) bubble.fade0 = now();
}

function placeBubble(el, w, h) {
  // below-right of the tip, clear of the arrow's body; flipped to stay on screen
  const s = screenAt(B.x, B.y), right = s.x + s.width, bottom = s.y + s.height;
  const fx = B.x + 22 + w + 8 > right, fy = B.y + 26 + h + 8 > bottom;
  const x = clamp(fx ? B.x - w - 14 : B.x + 22, s.x + 4, right - w - 4);
  const y = clamp(fy ? B.y - h - 14 : B.y + 26, s.y + 4, bottom - h - 4);
  el.style.transform = `translate3d(${x}px, ${y}px, 0)`;
  el.classList.toggle('fx', fx);
  el.classList.toggle('fy', fy);
}

function stepBubble(t) {
  if (bubble) {
    if (!bubble.fade0 && t > bubble.hold) bubble.fade0 = t;
    if (bubble.fade0) {
      bubbleEl.classList.remove('show');
      if (t - bubble.fade0 > 0.22) bubble = null;
    } else if (t >= bubble.t0) {
      if (!bubble.shown) { bubble.shown = true; bubbleEl.classList.add('show'); }
      const budget = (t - bubble.t0) * cps() + 6;  // the first few letters show at once
      let chars = 0;
      for (const w of bubble.words) {
        chars += w.textContent.length + 1;
        if (chars > budget) break;
        if (!w.classList.contains('on')) w.classList.add('on');
      }
    }
    if (bubble) placeBubble(bubbleEl, bubble.w, bubble.h);
  }
  const thinking = S.state === 'thinking' && !bubble;
  thinkEl.classList.toggle('show', thinking);
  if (thinking) placeBubble(thinkEl, 74, 34);
}

// ---------- marks drawn around things (and the user's own circle) ----------
const inkSvg = $('#ink'), trailEl = $('#trail');
let marks = [], inkFade = null, trail = [];

function strokeParts(parent, lines, color, under, over) {
  const parts = [];
  let total = 0;
  for (const ln of lines) {
    if (ln.length < 2) continue;
    const d = 'M' + ln.map((p) => p[0] + ',' + p[1]).join('L');
    const u = svg('path', { d, class: 'under', 'stroke-width': under }, parent);
    const o = svg('path', { d, class: 'over', 'stroke-width': over }, parent);
    if (color) o.style.stroke = color;
    const len = o.getTotalLength();
    parts.push({ u, o, len, start: total });
    total += len;
  }
  return { parts, total: Math.max(total, 1e-6) };
}

function drawParts(s, p) {  // reveal the first p of the strokes; returns the pen tip
  const done = p * s.total;
  let tip = null;
  for (const part of s.parts) {
    const v = clamp(done - part.start, 0, part.len);
    const dash = `${v} ${part.len + 10}`;
    part.u.style.strokeDasharray = dash;
    part.o.style.strokeDasharray = dash;
    part.u.style.opacity = part.o.style.opacity = v > 0 ? 1 : 0;
    if (v > 0 && v < part.len) tip = part.o.getPointAtLength(v);
  }
  return tip;
}

function addInk(lines, delay = 0) {
  const g = svg('g', {}, inkSvg);
  const s = strokeParts(g, lines, null, 9.5, 4.5);
  marks.push({ g, ...s, t0: now() + delay, dur: clamp(s.total / 1100, 0.35, 0.9) });
  drawParts(s, 0);
  inkFade = null;
  inkSvg.style.opacity = 1;
}

function clearInk() {
  marks.forEach((m) => m.g.remove());
  marks = [];
  inkFade = null;
  inkSvg.style.opacity = 1;
}

function fadeInk() { if (marks.length && !inkFade) inkFade = now(); }

function stepInk(t) {
  let pen = null;
  for (const m of marks) {
    if (t < m.t0) continue;
    const k = (t - m.t0) / m.dur;
    if (k <= 1.05 || !m.done) {
      const tip = drawParts(m, ease(clamp(k)));
      if (k < 1 && tip) pen = { x: tip.x, y: tip.y };
      m.done = k > 1;
    }
  }
  if (inkFade) {
    const a = 1 - (t - inkFade) / 0.35;
    if (a <= 0) clearInk(); else inkSvg.style.opacity = a;
  }
  return pen;
}

function clearTrail() { trail = []; trailEl.setAttribute('d', ''); }

function stepTrail() {  // while asking, the mouse path shows, so circling something is visible
  if (S.state !== 'listening') return;
  const last = trail[trail.length - 1];
  if (!last || Math.abs(cursor.x - last[0]) + Math.abs(cursor.y - last[1]) > 3) {
    trail.push([cursor.x, cursor.y]);
    if (trail.length > 4) trailEl.setAttribute('d', 'M' + trail.map((p) => p.join(',')).join('L'));
  }
}

// ---------- the diagram card and freehand drawings ----------
class Canvas {
  constructor(el, card) {
    this.el = el; this.card = card; this.svg = el.querySelector('svg');
    this.pieces = []; this.fade0 = null; this.hideAt = null; this.x = 0; this.y = 0;
  }

  start(d) {
    this.clear();
    const { el } = this;
    el.style.width = d.w + 'px'; el.style.height = d.h + 'px';
    this.svg.setAttribute('width', d.w); this.svg.setAttribute('height', d.h);
    if (this.card) {
      const s = screenAt(cursor.x, cursor.y);  // on the monitor you're working on
      this.x = Math.round(s.x + (s.width - d.w) / 2);
      this.y = Math.round(s.y + Math.max(60, s.height * 0.16));
      el.querySelector('.title').textContent = d.title;
    } else {
      this.x = d.x; this.y = d.y;
    }
    el.style.transform = `translate(${this.x}px, ${this.y}px)`;
    el.style.opacity = 1;
    el.classList.add('on');
    const thin = this.card ? [8.5, 3.8] : [9.5, 4.5];
    this.pieces = d.pieces.map((p) => {
      const g = svg('g', {}, this.svg);
      const piece = { id: p.id, t0: null, dur: p.dur, g };
      if (p.wedge) {
        const [x1, y1, x2] = p.wedge.box;
        const el = svg('path', {}, g);
        el.style.cssText = `fill: ${p.color}; fill-opacity: .47; stroke: none`;  // CSS gives paths no fill
        piece.wedge = { el,
          cx: (x1 + x2) / 2, cy: y1 + (x2 - x1) / 2, r: (x2 - x1) / 2, a0: p.wedge.a0, a1: p.wedge.a1 };
      }
      if (p.fill) {
        const [x1, y1, x2, y2] = p.fill;
        piece.fill = { el: svg('rect', { x: x1, width: x2 - x1, fill: p.color, 'fill-opacity': p.wedge ? 1 : 0.43, rx: p.wedge ? 3 : 2 }, g),
          y1, y2, grow: !p.wedge };
      }
      Object.assign(piece, strokeParts(g, p.lines, p.wedge ? null : p.color, ...thin));
      drawParts(piece, 0);
      piece.texts = p.texts.map((tx) => {
        const anchor = { l: 'start', m: 'middle', r: 'end' }[tx.anchor[0]] || 'start';
        const base = { a: 'hanging', m: 'central', s: 'alphabetic' }[tx.anchor[1]] || 'alphabetic';
        const el = svg('text', { x: tx.x, y: tx.y, 'text-anchor': anchor, 'dominant-baseline': base,
          class: 'f-' + tx.font + (tx.outlined ? ' outlined' : ''), fill: tx.color, 'font-size': tx.size, opacity: 0 }, g);
        el.textContent = tx.text;
        return el;
      });
      return piece;
    });
    if (this.card) requestAnimationFrame(() => el.classList.add('show'));
  }

  reveal(id) {  // start drawing one piece, right after whatever is still being drawn
    const t = now();
    const busy = Math.max(t, ...this.pieces.filter((p) => p.t0 !== null).map((p) => p.t0 + p.dur));
    for (const p of this.pieces) if (p.id === id && p.t0 === null) p.t0 = busy;
  }

  revealAll() { this.pieces.forEach((p) => this.reveal(p.id)); }

  linger(seconds) { this.revealAll(); this.hideAt = now() + seconds; }

  fade() { if (this.pieces.length && !this.fade0) this.fade0 = now(); }

  clear() {
    this.svg.textContent = '';
    this.pieces = []; this.fade0 = null; this.hideAt = null;
    this.el.classList.remove('on', 'show');
  }

  step(t) {
    if (!this.pieces.length) return null;
    if (this.hideAt && t > this.hideAt) this.fade();
    if (this.fade0) {
      const a = 1 - (t - this.fade0) / 0.4;
      if (a <= 0) { this.clear(); return null; }
      this.el.style.opacity = a;
    }
    let pen = null;
    for (const p of this.pieces) {
      if (p.t0 === null || t < p.t0 || p.settled) continue;
      const k = (t - p.t0) / p.dur, prog = ease(clamp(k));
      const tip = drawParts(p, prog);
      if (k < 1 && tip) pen = { x: this.x + tip.x, y: this.y + tip.y };
      const grow = easeOut(clamp((prog - 0.6) / 0.4));
      if (p.wedge) {  // the slice sweeps round as its edge is drawn
        const w = p.wedge, a1 = w.a0 + Math.min(359.99, (w.a1 - w.a0)) * grow, rad = Math.PI / 180;
        if (grow > 0) {
          w.el.setAttribute('d', `M${w.cx},${w.cy} L${w.cx + w.r * Math.cos(w.a0 * rad)},${w.cy + w.r * Math.sin(w.a0 * rad)} ` +
            `A${w.r},${w.r} 0 ${a1 - w.a0 > 180 ? 1 : 0} 1 ${w.cx + w.r * Math.cos(a1 * rad)},${w.cy + w.r * Math.sin(a1 * rad)} Z`);
        }
      }
      if (p.fill) {  // a bar grows up from the axis; a legend swatch just appears
        const f = p.fill, h = (f.y2 - f.y1) * (f.grow ? grow : 1);
        f.el.setAttribute('y', f.y2 - h);
        f.el.setAttribute('height', Math.max(0, h));
        f.el.style.opacity = f.grow ? 1 : grow;
      }
      const ta = clamp((t - p.t0 - p.dur * 0.5) / 0.35);  // words appear as the pen finishes
      p.texts.forEach((el) => {
        el.setAttribute('opacity', ta);
        el.style.transform = `translateY(${(1 - easeOut(ta)) * 4}px)`;
      });
      p.settled = k > 1 && ta >= 1;
    }
    return pen;
  }
}
const canvases = { sketch: new Canvas($('#sketch'), true), doodle: new Canvas($('#doodle'), false) };
const eachCanvas = (fn) => Object.values(canvases).forEach(fn);

// ---------- translations laid over the screen ----------
const labelsEl = $('#labels');
let labelsTimer = null;

function showLabels(items) {
  clearLabels(true);
  items.sort((a, b) => a.y - b.y || a.x - b.x).forEach((it, i) => {
    const el = document.createElement('div');
    el.className = 'tl';
    el.textContent = it.text;
    // a little bigger than the original, so a longer translation still fits
    Object.assign(el.style, { left: it.x - 3 + 'px', top: it.y - 2 + 'px', minWidth: it.w + 6 + 'px', minHeight: it.h + 4 + 'px',
      maxWidth: Math.max(it.w * 1.6, 160) + 'px' });
    labelsEl.appendChild(el);
    let size = clamp(it.h * 0.72, 10, 18);  // about the original's text size, shrunk until it fits
    el.style.fontSize = size + 'px';
    while (size > 9 && el.scrollHeight > Math.max(it.h * 1.6, it.h + 24)) el.style.fontSize = (size -= 1) + 'px';
    setTimeout(() => el.classList.add('on'), 40 * i);  // they appear one after another, top to bottom
  });
  labelsTimer = setTimeout(() => clearLabels(), 120000);
}

function clearLabels(now) {
  clearTimeout(labelsTimer);
  const old = [...labelsEl.children];
  if (now) return old.forEach((el) => el.remove());
  old.forEach((el) => el.classList.add('out'));
  setTimeout(() => old.forEach((el) => el.remove()), 320);
}

// ---------- messages ----------
function setState(s) {
  const was = S.state;
  S.state = s;
  if (s === 'listening' || s === 'dictating' || s === 'thinking') dismiss();
  if (s === 'listening' || s === 'dictating') { eachCanvas((c) => c.fade()); clearLabels(); }  // a new question clears the drawings
  if (s === 'listening' && was !== 'listening') clearTrail();
  if (s === 'idle' || s === 'paused') clearTrail();
}

// Confetti over the monitor you're on: each piece falls with a CSS animation and removes itself.
function confetti() {
  const s = screenAt(cursor.x, cursor.y), colors = ['#f5b700', '#ff6b5e', '#4cc9f0', '#80ed99', '#c77dff'];
  for (let i = 0; i < 120; i++) {
    const p = document.createElement('i');
    p.className = 'confetti';
    p.style.left = `${s.x + Math.random() * s.width}px`;
    p.style.top = `${s.y - 20}px`;
    p.style.background = colors[i % colors.length];
    p.style.setProperty('--fall', `${s.height + 40}px`);
    p.style.setProperty('--drift', `${(Math.random() - 0.5) * 200}px`);
    p.style.setProperty('--spin', `${Math.random() * 1440 - 720}deg`);
    p.style.animationDelay = `${Math.random() * 0.8}s`;
    p.style.animationDuration = `${2.5 + Math.random() * 1.5}s`;
    p.addEventListener('animationend', () => p.remove());
    $('#world').appendChild(p);
  }
}

P.on((m) => {
  const d = m.d;
  wake();
  switch (m.t) {
    case 'hello': case 'settings': {
      const st = m.t === 'hello' ? d.settings : d;
      S.showIdle = st.buddy; S.rate = st.rate;
      document.body.classList.toggle('easy', !!st.easy);  // Easy mode: a bigger bubble
      break;
    }
    case 'state': setState(d); break;
    case 'say': say(d); break;
    case 'finish': finish(); break;
    case 'clear':
      clearInk();
      if (d === 'fade') { clearTrail(); eachCanvas((c) => c.fade()); }
      if (d === 'now') { clearTrail(); eachCanvas((c) => c.clear()); }
      break;
    case 'trail': clearTrail(); break;
    case 'sketch': canvases.sketch.start(d); if (d.auto) canvases.sketch.revealAll(); break;
    case 'drawing': canvases.doodle.start(d); break;
    case 'reveal': canvases[d.canvas].reveal(d.id); break;
    case 'linger': canvases[d.canvas].linger(d.seconds); break;
    case 'escape': document.querySelectorAll('.confetti').forEach((p) => p.remove()); dismiss(); fadeInk(); eachCanvas((c) => c.fade()); clearLabels(); break;
    case 'labels': showLabels(d); break;
    case 'confetti': confetti(); break;
    case 'level': S.level = d[0]; break;
    case 'glance': S.follow = d.follow_up; buddyEl.classList.toggle('follow', d.follow_up); break;
    case 'displays':
      screens = d;
      $('#world').style.transform = `translate(${-d.mine.x}px, ${-d.mine.y}px)`;
      break;
    case 'fullscreen': S.fullscreen = d; break;
    case 'engine_down':
      say({ text: "Pointy's engine stopped. Its log is in %APPDATA%\\Pointy\\pointy.log. Restart Pointy to carry on.", label: 'Something went wrong', sticky: true });
      break;
  }
});

// ---------- the frame loop ----------
// It sleeps once nothing here moves: the buddy has caught up with the mouse and is hidden or on another
// monitor (the idle buddy breathes, so on its own screen it keeps going), with no bubble, marks or drawings.
// Any message or mouse move wakes it.
let last = now(), running = false;
function wake() { if (!running) { running = true; last = now(); requestAnimationFrame(frame); } }
function still() {
  if (B.flight || bubble || marks.length || inkFade || canvases.sketch.pieces.length || canvases.doodle.pieces.length) return false;
  if (['listening', 'dictating', 'thinking'].includes(S.state) || B.level > 0.01) return false;
  const h = home(), m = screens.mine, pad = 160;  // the buddy is drawn within ~70 px of its tip
  if (Math.hypot(h.x - B.x, h.y - B.y) > 0.5 || Math.hypot(B.vx, B.vy) > 1) return false;  // still catching up
  const away = B.x < m.x - pad || B.x > m.x + m.width + pad || B.y < m.y - pad || B.y > m.y + m.height + pad;
  return away || buddyEl.classList.contains('hidden');
}
function frame() {
  const t = now(), dt = Math.min(1 / 30, t - last);
  last = t;
  try {
    move(t, dt);
    stepTrail();
    const pen = [stepInk(t), canvases.sketch.step(t), canvases.doodle.step(t)].find(Boolean);
    if (pen && !B.flight && bubble) B.target = pen;  // the arrow holds the pen while a mark is drawn
    if (!bubble && marks.length) fadeInk();             // the drawing leaves with the answer
    stepBubble(t);
    const busy = bubble || S.follow || ['listening', 'dictating', 'thinking'].includes(S.state);
    buddyEl.classList.toggle('hidden', !((S.showIdle && !S.fullscreen) || busy || B.flight));
    drawBuddy(t, dt);
  } catch (e) {
    console.error(e);
  }
  if (still()) running = false; else requestAnimationFrame(frame);
}
wake();
