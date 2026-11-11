// The on-screen answer card: the whole written answer next to the user's work. Pointy reads it out, lighting the
// paragraph it's on, then points at what's on screen. It closes with its button or Esc (anywhere: the engine
// sees the key), which also stop the reading, or when a new question starts.
const P = window.pointy;
const $ = (s) => document.querySelector(s);

let building = null;  // while a page is being written: { started, timer }

function mode(build) {
  $('#kind').textContent = build ? 'Pointy is building' : 'Pointy explains';
  $('#build').hidden = !build;
  $('#details').hidden = build;
  $('#foot').textContent = build ? 'Esc stops building. It opens on your screen when it\'s done.'
    : 'Esc stops reading and closes it. Ask a follow-up any time.';
  if (!build && building) { clearInterval(building.timer); building = null; }
}

// A page being written: its steps tick off (the model names each one in a comment) and the code scrolls in.
function build(d) {
  if (!building) {
    mode(true);
    $('#steps').hidden = true;
    $('#scroll').scrollTop = 0;
    building = { started: Date.now(), chars: 0, timer: setInterval(meta, 1000) };
    requestAnimationFrame(() => $('#card').classList.add('on'));
  }
  building.chars = d.chars;
  $('#lead').textContent = d.failed ? `Couldn't build ${d.title} this time.` : d.done ? `Here it is: ${d.title}` : `Building ${d.title}`;
  const steps = d.steps.length ? d.steps : ['Getting started'];
  $('#build-steps').innerHTML = steps.map((s, i) => {
    const state = d.done || i < steps.length - 1 ? 'ok' : d.failed ? '' : 'now';
    return `<li class="${state}">${esc(s)}</li>`;
  }).join('');
  $('#code').textContent = d.tail.split('\n').slice(-14).join('\n');
  meta();
  if (d.done || d.failed) {
    clearInterval(building.timer);
    setTimeout(() => { if (building && building.chars === d.chars) { hide(); mode(false); } }, d.done ? 1600 : 4000);
  }
}

function meta() {
  if (!building) return;
  const secs = Math.round((Date.now() - building.started) / 1000);
  $('#build-meta').textContent = `${building.chars.toLocaleString()} characters written in ${secs} s`;
}

function show(d) {
  mode(false);
  $('#lead').textContent = d.say || '';
  $('#details').innerHTML = rich(d.details || '');
  const steps = (d.steps || []).filter(Boolean);
  $('#steps').hidden = !steps.length;
  $('#steps ol').innerHTML = steps.map((s) => `<li>${inline(s)}</li>`).join('');
  $('#scroll').scrollTop = 0;
  requestAnimationFrame(() => $('#card').classList.add('on'));
}

// The paragraph being read aloud is lit, and kept in view (the engine reads the blocks in this same order).
function reading(i) {
  const blocks = document.querySelectorAll('#details p, #details h3, #details li');
  blocks.forEach((b, n) => b.classList.toggle('now', n === i));
  if (blocks[i]) blocks[i].scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

function hide() {
  $('#card').classList.remove('on');
  P.ui('card_close');
}
function close() {  // closed by the user: stop reading it out too
  P.send({ cmd: 'stop' });
  hide();
}

$('#close').addEventListener('click', close);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); });
document.addEventListener('click', (e) => {  // links open in the browser (main.js allows web links only)
  const a = e.target.closest('a');
  if (a) { e.preventDefault(); window.open(a.href); }
});

P.on((m) => {
  if (m.t === 'explain') show(m.d);
  else if (m.t === 'build') build(m.d);
  else if (m.t === 'explain_part') reading(m.d);
  else if (m.t === 'done') reading(-1);
  // "thinking" also comes while a page is being built: the card stays up for that
  else if (m.t === 'escape' || (m.t === 'state' && (m.d === 'listening' || (m.d === 'thinking' && !building)))) {
    hide();
    mode(false);
  }
  else if (m.t === 'hello' || m.t === 'settings') document.body.classList.toggle('easy', !!(m.d.settings || m.d).easy);
});
