// The on-screen answer card: the whole written answer next to the user's work. Pointy reads it out, lighting the
// paragraph it's on, then points at what's on screen. It closes with its button or Esc (anywhere: the engine
// sees the key), which also stop the reading, or when a new question starts.
const P = window.pointy;
const $ = (s) => document.querySelector(s);

function show(d) {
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
  else if (m.t === 'explain_part') reading(m.d);
  else if (m.t === 'done') reading(-1);
  else if (m.t === 'escape' || (m.t === 'state' && ['listening', 'thinking'].includes(m.d))) hide();
  else if (m.t === 'hello' || m.t === 'settings') document.body.classList.toggle('easy', !!(m.d.settings || m.d).easy);
});
