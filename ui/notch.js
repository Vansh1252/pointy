// The notch: the pill (status, live sound bars / thinking dots, what's worth knowing at a glance) and the panel
// it opens into: Chat, Memory & reminders, Settings.
const P = window.pointy;
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const STATUS = { idle: 'Ready', listening: 'Listening', dictating: 'Dictating', thinking: 'Thinking',
  paused: 'Paused', acting: 'Working', searching: 'Searching', teaching: 'Your turn' };
const DOT = { idle: '#f5b700', listening: '#ff6b5e', dictating: '#ff6b5e', thinking: '#f5b700',
  acting: '#f5b700', searching: '#f5b700', paused: '#8a93a6', teaching: '#4fd1c5' };
const BUSY = ['thinking', 'acting', 'searching'];
const S = { state: 'idle', open: false, unread: false, taskHint: null, glance: null, level: 0, input: 0,
  cfg: null, providers: {}, explain: 'Ctrl + Shift + Space', closing: null, tab: 'chat', meter: 0 };

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const short = (s, n) => { s = s.replace(/\.$/, ''); return s.length <= n ? s : s.slice(0, n - 1).trimEnd() + '…'; };
const keys = (combo) => combo.split('+').map((k) => `<kbd>${esc(k.trim())}</kbd>`).join('');

// ---------- opening and closing: the window grows first, then the pill morphs into the panel ----------
function open(tab) {
  showTab(tab || S.tab);
  S.unread = false;
  S.taskHint = null;  // seen: the panel shows the task's own messages
  updateHint();
  clearTimeout(S.closing);
  if (!S.open) {
    S.open = true;
    meter();
    wake();
    P.ui('open');
    requestAnimationFrame(() => requestAnimationFrame(() => {
      document.body.classList.add('open');
      $('#panel').inert = false;
    }));
  }
  setTimeout(() => { if (S.tab === 'chat') $('#ask').focus(); }, 220);
}

function close() {
  if (!S.open) return;
  S.open = false;
  meter();
  wake();  // the pill is back
  document.body.classList.remove('open');
  $('#panel').inert = true;
  clearTimeout(S.closing);
  S.closing = setTimeout(() => { if (!S.open) P.ui('closed'); }, 520);  // after the morph back
}

$('#pill').addEventListener('click', () => open());
$('#close').addEventListener('click', close);
addEventListener('keydown', (e) => { if (e.key === 'Escape' && S.open) close(); });

// ---------- tabs ----------
const TABS = ['chat', 'memory', 'settings'];
function showTab(name) {
  S.tab = name;
  $$('#tabs button').forEach((b) => {
    b.classList.toggle('on', b.dataset.tab === name);
    b.setAttribute('aria-selected', String(b.dataset.tab === name));
  });
  TABS.forEach((t, i) => {
    const page = $('#' + t);
    page.classList.toggle('on', t === name);
    page.classList.toggle('left', i < TABS.indexOf(name));
  });
  moveThumb();
  meter();
  wake();
  if (name === 'memory') P.send({ cmd: 'memory' });
}
// The engine sends the mic level only while recording or while the Settings meter is on screen.
let meterOn = false;
function meter() {
  const want = S.open && S.tab === 'settings';
  if (want !== meterOn) P.send({ cmd: 'meter', on: (meterOn = want) });
}
function moveThumb() {
  const b = $(`#tabs button[data-tab="${S.tab}"]`), thumb = $('#tabs .thumb');
  thumb.style.width = b.offsetWidth + 'px';
  thumb.style.transform = `translateX(${b.offsetLeft}px)`;
}
$$('#tabs button').forEach((b) => b.addEventListener('click', () => showTab(b.dataset.tab)));

// ---------- status and the pill ----------
function fitPill() {  // the pill is as wide as its contents (the window allows up to 344 px)
  const w = Math.min(344, Math.ceil($('#pill').scrollWidth));
  document.documentElement.style.setProperty('--pill-w', w + 'px');
}

function setState(s) {
  S.state = s;
  $('#pill-status').textContent = STATUS[s] || s;
  fitPill();
  $('#status span').textContent = STATUS[s] || s;
  $('#status i').style.background = DOT[s] || DOT.idle;
  $('#status').classList.toggle('busy', BUSY.includes(s));
  if (s === 'listening' && S.open && !document.hasFocus()) close();
}

function updateHint() {
  let text, hot = true;
  const g = S.glance || {};
  if (S.unread) text = 'Full answer ready: click to read';
  else if (g.follow_up) text = 'Still listening: ask a follow-up';
  else if (g.watching) text = 'Watching: ' + short(g.watching, 26);
  else if (S.taskHint) text = S.taskHint;
  else if (g.reminder) { text = `${g.reminder.when}  ${short(g.reminder.text, 22)}`; hot = false; }
  else { text = `Hold ${g.hotkey || (S.cfg && S.cfg.hotkey) || 'Ctrl + Shift'} to ask`; hot = false; }
  const el = $('#pill-hint');
  if (el.textContent === text) return;
  el.textContent = text;
  el.classList.toggle('hot', hot);
  fitPill();
  el.animate([{ opacity: 0, transform: 'translateY(5px)' }, { opacity: 1, transform: 'none' }], { duration: 280, easing: 'ease-out' });
}

const live = $('#live'), lctx = live.getContext('2d');
const liveWidth = (s) => (s === 'listening' || s === 'dictating' ? 44 : BUSY.includes(s) ? 28 : 8);
function drawLive(t) {  // sound bars while listening, a wave of dots while thinking, a still dot otherwise
  const dpr = devicePixelRatio || 1, w = liveWidth(S.state), h = 16;
  if (live.width !== w * dpr) { live.width = w * dpr; live.height = h * dpr; live.style.width = w + 'px'; fitPill(); }
  lctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  lctx.clearRect(0, 0, w, h);
  const s = S.state, mid = h / 2;
  lctx.lineCap = 'round';
  if (s === 'listening' || s === 'dictating') {
    const level = Math.min(1, S.level * 1.4);
    lctx.strokeStyle = DOT[s];
    lctx.lineWidth = 3;
    for (let i = 0; i < 5; i++) {
      const wob = 0.55 + 0.45 * Math.sin(t * 9 + i * 1.3), bh = Math.max(3, h * (0.18 + 0.82 * level * wob));
      const x = 4.4 + i * 8.8;
      lctx.beginPath(); lctx.moveTo(x, mid - bh / 2 + 1.5); lctx.lineTo(x, mid + bh / 2 - 1.5); lctx.stroke();
    }
  } else if (BUSY.includes(s)) {
    for (let i = 0; i < 3; i++) {
      const phase = (t * 1.6 - i * 0.18) % 1, lift = phase < 0.5 ? Math.sin(phase * Math.PI * 2) * 3 : 0;
      lctx.fillStyle = lift > 0 ? '#f5b700' : '#6b5a24';
      lctx.beginPath(); lctx.arc(4 + i * 9, mid - lift, 2.6, 0, Math.PI * 2); lctx.fill();
    }
  } else {
    lctx.fillStyle = DOT[s] || DOT.idle;
    lctx.beginPath(); lctx.arc(4, mid, 4, 0, Math.PI * 2); lctx.fill();
  }
}

// ---------- chat ----------
const log = $('#log');
function inline(s) {
  return esc(s).replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(https?:\/\/[^\s<)]+)/g, '<a href="$1" target="_blank">$1</a>');
}
function rich(text) {  // paragraphs, bullet and numbered lists, **bold**, `code`, links
  const out = [];
  let list = null;
  for (const raw of String(text).split('\n')) {
    const line = raw.trim(), b = line.match(/^[-*•]\s+(.*)/), n = line.match(/^\d+[.)]\s+(.*)/);
    if (b || n) {
      const tag = b ? 'ul' : 'ol';
      if (!list || list.tag !== tag) out.push(list = { tag, items: [] });
      list.items.push(inline((b || n)[1]));
      continue;
    }
    list = null;
    if (line) out.push(`<p>${inline(line)}</p>`);
  }
  return out.map((x) => (typeof x === 'string' ? x : `<${x.tag}>${x.items.map((i) => `<li>${i}</li>`).join('')}</${x.tag}>`)).join('');
}

// ---------- history: day separators, and search ----------
let lastDay = null;
function dayLabel(day) {
  const d = new Date(day + 'T12:00'), today = new Date();
  const diff = Math.round((new Date(today.toDateString()) - new Date(d.toDateString())) / 864e5);
  if (diff === 0) return 'Today';
  if (diff === 1) return 'Yesterday';
  return d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short',
    ...(d.getFullYear() !== today.getFullYear() ? { year: 'numeric' } : {}) });
}
function separate(day) {
  if (!day || day === lastDay) return;
  lastDay = day;
  const el = document.createElement('div');
  el.className = 'day';
  el.textContent = dayLabel(day);
  log.appendChild(el);
}

const searchEl = $('#search input');
function search() {  // show only the messages that contain every word typed, with the words marked
  const words = searchEl.value.toLowerCase().split(/\s+/).filter(Boolean);
  log.classList.toggle('searching', words.length > 0);
  let found = 0;
  for (const el of log.querySelectorAll('.msg, .note')) {
    unmark(el);
    const hit = words.every((w) => el.textContent.toLowerCase().includes(w));
    el.classList.toggle('miss', words.length > 0 && !hit);
    if (words.length && hit) { found++; mark(el, words); }
  }
  $('#found').textContent = words.length ? (found ? `${found} found` : 'No matches') : '';
  if (!words.length) log.scrollTop = log.scrollHeight;
}
function mark(el, words) {
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  const re = new RegExp('(' + words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|') + ')', 'gi');
  for (const n of nodes) {
    if (!n.textContent.match(re)) continue;  // match(), not test(): a /g regex's test() remembers where it stopped
    const span = document.createElement('span');
    span.className = 'hl';
    span.innerHTML = esc(n.textContent).replace(re, '<mark>$1</mark>');
    n.replaceWith(span);
  }
}
function unmark(el) {
  el.querySelectorAll('span.hl').forEach((s) => s.replaceWith(document.createTextNode(s.textContent)));
  el.normalize();
}
searchEl.addEventListener('input', search);
searchEl.addEventListener('keydown', (e) => { if (e.key === 'Escape' && searchEl.value) { e.stopPropagation(); searchEl.value = ''; search(); } });

function append(el) {
  const welcome = $('#welcome');
  if (welcome) welcome.remove();
  const stick = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  log.appendChild(el);
  if (stick) log.scrollTo({ top: log.scrollHeight, behavior: 'smooth' });
}

function addChat(d, old = false) {
  separate(d.day);
  const el = document.createElement('div');
  if (d.role === 'you') {
    el.className = 'msg you';
    el.innerHTML = `<div class="body">${esc(d.text)}</div><span class="time">${esc(d.time)}</span>`;
  } else if (d.role === 'pointy') {
    el.className = 'msg pointy';
    el.innerHTML = `<div class="who"><svg><use href="#mark"/></svg>Pointy <span class="time">${esc(d.time)}</span></div>` +
      `<div class="body">${rich(d.text)}</div>`;
  } else {
    el.className = 'note';
    el.innerHTML = inline(d.text);
  }
  if (old) el.classList.add('old');  // from an earlier run: no entrance animation
  append(el);
  if (searchEl.value) search();
}

function addLink(d) {
  const el = document.createElement('div');
  el.className = 'note action';
  const b = document.createElement('button');
  b.type = 'button'; b.className = 'link'; b.textContent = d.text; b.dataset.link = d.id;
  b.addEventListener('click', () => P.send({ cmd: 'link', id: d.id }));
  el.appendChild(b);
  append(el);
}

const welcomeHTML = $('#welcome').outerHTML;
function fillWelcome() {
  const w = $('#welcome');
  if (!w) return;
  $$('.combo', w).forEach((c) => {
    const k = c.dataset.key;
    c.innerHTML = keys(k === 'explain' ? S.explain : (S.cfg && S.cfg[k]) || '');
  });
  $$('.chips button', w).forEach((b) => b.addEventListener('click', () => ask(b.textContent)));
}

function ask(text) {
  text = text.trim();
  if (!text) return;
  P.send({ cmd: 'ask', text });
}

const askEl = $('#ask'), sendEl = $('#send');
function sizeAsk() {
  askEl.style.height = 'auto';
  askEl.style.height = Math.min(120, askEl.scrollHeight) + 'px';
  sendEl.disabled = !askEl.value.trim();
}
askEl.addEventListener('input', sizeAsk);
askEl.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); $('#composer').requestSubmit(); }
});
$('#composer').addEventListener('submit', (e) => {
  e.preventDefault();
  ask(askEl.value);
  askEl.value = '';
  sizeAsk();
});
$('#clear').addEventListener('click', () => {
  P.send({ cmd: 'clear' });
  log.innerHTML = welcomeHTML;
  lastDay = null;
  searchEl.value = '';
  search();
  fillWelcome();
});
sizeAsk();

// ---------- memory & reminders ----------
function rows(box, items, empty, action, cmd) {
  box.innerHTML = '';
  if (!items.length) {
    box.innerHTML = `<div class="empty">${esc(empty)}</div>`;
    return;
  }
  for (const it of items) {
    const row = document.createElement('div');
    row.className = 'item';
    row.innerHTML = (it.when ? `<span class="when">${esc(it.when)}</span>` : '') + `<span class="what">${esc(it.text)}</span>`;
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'link'; b.textContent = action;
    b.addEventListener('click', () => {
      row.classList.add('gone');
      setTimeout(() => P.send({ cmd, id: it.id }), 230);
    });
    row.appendChild(b);
    box.appendChild(row);
  }
}
function showMemory(d) {
  rows($('#reminders'), d.reminders, 'None set. Say "remind me in 20 minutes to…" or "set a timer for 5 minutes".', 'Cancel', 'cancel_reminder');
  rows($('#memories'), d.memories, 'Nothing yet. Tell Pointy about yourself, or say "remember that…".', 'Forget', 'forget');
}
$('#forget-all').addEventListener('click', () => P.send({ cmd: 'forget_all' }));

// ---------- settings ----------
const form = $('#form'), F = (name) => form.elements[name];
const options = (sel, values, current) => {
  sel.innerHTML = values.map((v) => `<option>${esc(v)}</option>`).join('');
  if (current !== undefined && !values.includes(current) && current) sel.insertAdjacentHTML('afterbegin', `<option>${esc(current)}</option>`);
  if (current !== undefined) sel.value = current;
};
function rangeFill() {
  const r = F('rate');
  r.style.setProperty('--fill', ((r.value - r.min) / (r.max - r.min)) * 100 + '%');
}
function fillForm(c) {
  S.cfg = c;
  options(F('provider'), Object.keys(S.providers), c.provider);
  options(F('fast_provider'), Object.keys(S.providers).filter((p) => p !== 'Ollama'), c.fast_provider);
  for (const k of ['url', 'model', 'key', 'fast_url', 'fast_model', 'fast_key', 'private_apps']) F(k).value = c[k] || '';
  for (const k of ['hotkey', 'dictate_hotkey', 'whisper']) F(k).value = c[k];
  if (![...F('voice').options].some((o) => o.value === c.voice)) options(F('voice'), [c.voice], c.voice);
  F('voice').value = c.voice;
  F('rate').value = c.rate;
  rangeFill();
  for (const k of ['wake_word', 'follow_up', 'buddy', 'confirm_actions', 'web_search', 'fast', 'autostart', 'easy', 'speech']) F(k).checked = !!c[k];
  $('#privacy').textContent = c.privacy || '';
  $('#fast-privacy').textContent = c.fast_privacy || '';
  foldFast();
}
function foldFast() {
  const off = !F('fast').checked;
  $('#fast-fields').classList.toggle('off', off);
  $('#fast-fields').inert = off;  // folded away: Tab mustn't land in fields nobody can see
}
function collect() {
  const d = {};
  for (const k of ['provider', 'url', 'model', 'key', 'hotkey', 'dictate_hotkey', 'whisper', 'voice',
    'fast_provider', 'fast_url', 'fast_model', 'fast_key', 'private_apps']) d[k] = F(k).value;
  d.rate = Number(F('rate').value);
  for (const k of ['wake_word', 'follow_up', 'buddy', 'confirm_actions', 'web_search', 'fast', 'autostart', 'easy', 'speech']) d[k] = F(k).checked;
  return d;
}
let urlTimer = null;
for (const fast of [false, true]) {  // each server has its own key and privacy note
  const pre = fast ? 'fast_' : '';
  F(pre + 'url').addEventListener('input', () => {
    clearTimeout(urlTimer);
    urlTimer = setTimeout(() => P.send({ cmd: 'url_info', url: F(pre + 'url').value, fast }), 350);
  });
  F(pre + 'provider').addEventListener('change', () => {
    const url = S.providers[F(pre + 'provider').value];
    if (url) { F(pre + 'url').value = url; P.send({ cmd: 'url_info', url, fast }); }
  });
}
F('fast').addEventListener('change', foldFast);
$('#fast-refresh').addEventListener('click', () => P.send({ cmd: 'models', form: collect(), fast: true }));
$('#fast-test').addEventListener('click', () => P.send({ cmd: 'test', form: collect(), fast: true }));
F('rate').addEventListener('input', rangeFill);
$('#save').addEventListener('click', () => P.send({ cmd: 'save', form: collect() }));
$('#refresh-models').addEventListener('click', () => P.send({ cmd: 'models', form: collect() }));
$('#test').addEventListener('click', () => P.send({ cmd: 'test', form: collect() }));
$('#intro').addEventListener('click', () => { close(); P.send({ cmd: 'intro' }); });
$('#quit').addEventListener('click', () => P.ui('quit'));
$('#preview').addEventListener('click', () => P.send({ cmd: 'preview_voice', form: collect() }));

function note(text) {
  const el = $('#note');
  el.textContent = text;
  el.animate([{ opacity: 0, transform: 'translateY(4px)' }, { opacity: 1, transform: 'none' }], { duration: 250, easing: 'ease-out' });
}

// ---------- messages ----------
P.on((m) => {
  const d = m.d;
  switch (m.t) {
    case 'hello':  // also after the engine restarts: start the chat over, and tell it about the meter again
      log.innerHTML = welcomeHTML;
      lastDay = null;
      if (meterOn) P.send({ cmd: 'meter', on: true });
      S.providers = d.providers;
      S.explain = d.explain_key;
      options(F('hotkey'), d.hotkeys);
      options(F('dictate_hotkey'), d.hotkeys);
      options(F('whisper'), d.whisper);
      F('rate').min = d.rate_range[0];
      F('rate').max = d.rate_range[1];
      fillForm(d.settings);
      fillWelcome();
      (d.history || []).forEach((h) => addChat(h, true));  // earlier conversations, kept on this PC
      log.scrollTop = log.scrollHeight;
      updateHint();
      break;
    case 'settings': fillForm(d); updateHint(); break;
    case 'url_info':
      F(d.fast ? 'fast_key' : 'key').value = d.key;
      $(d.fast ? '#fast-privacy' : '#privacy').textContent = d.privacy;
      break;
    case 'models':
      $(d.fast ? '#fast-models' : '#models').innerHTML = d.ids.map((id) => `<option value="${esc(id)}">`).join('');
      break;
    case 'voices': {
      const cur = F('voice').value;
      options(F('voice'), d, cur || d[0]);
      break;
    }
    case 'note': note(d); break;
    case 'state': setState(d); break;
    case 'chat': addChat(d); break;
    case 'link': addLink(d); break;
    case 'links_expired':
      d.forEach((id) => { const b = $(`button[data-link="${id}"]`); if (b) { b.disabled = true; b.classList.add('expired'); } });
      break;
    case 'memory': showMemory(d); break;
    case 'glance': S.glance = d; updateHint(); break;
    case 'hint':
      S.taskHint = d;
      updateHint();
      clearTimeout(hintTimer);
      hintTimer = setTimeout(() => { S.taskHint = null; updateHint(); }, 60000);  // old news after a minute
      break;
    case 'unread': if (!S.open) { S.unread = true; updateHint(); } break;
    case 'level': S.level = d[0]; S.input = d[1]; break;
    case 'expand': open('chat'); break;
    case 'open_tab': open(d); break;
    case 'peek': document.body.classList.toggle('away', !d); wake(); break;
    case 'blur': setTimeout(() => { if (!document.hasFocus()) close(); }, 150); break;
    case 'engine_down':
      addChat({ role: 'dim', text: "Pointy's engine stopped. Its log is in %APPDATA%\\Pointy\\pointy.log. Restart Pointy to carry on." });
      setState('paused');
      break;
  }
});

// ---------- the frame loop: only what's on screen moves, and nothing while the pill is away ----------
let hintTimer = null, running = false;
const drawing = () => (S.open ? S.tab === 'settings' : !document.body.classList.contains('away'));
function wake() { if (!running && drawing()) { running = true; requestAnimationFrame(frame); } }
function frame(ms) {
  const t = ms / 1000;
  if (!S.open) drawLive(t);
  else if (S.tab === 'settings') {
    S.meter = Math.max(Math.min(1, S.input * 1.4), S.meter * 0.85);  // rises at once, falls back smoothly
    $('#meter').style.transform = `scaleX(${S.meter})`;
  }
  if (drawing()) requestAnimationFrame(frame); else running = false;
}
wake();
showTab('chat');
setState('idle');
updateHint();
document.fonts.ready.then(fitPill);
