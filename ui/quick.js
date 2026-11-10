// The quick-actions menu for selected text: pick one with the mouse, the number keys, or the arrows and Enter,
// or type a question about the text. With nothing selected it's just a box to type a question to Pointy.
// Esc (or clicking anywhere else) closes it.
const P = window.pointy;
const $ = (s) => document.querySelector(s);
const items = [...document.querySelectorAll('#items button')];
const question = $('#question');
let hot = 0, asking = false;  // asking: no selection, the box is for any question

function highlight(i) {
  hot = (i + items.length) % items.length;
  items.forEach((b, j) => b.classList.toggle('hot', j === hot));
}

function choose(action, text = '') {
  P.send({ cmd: 'quick', action, text });
  close();
}

function close() {
  $('#menu').classList.remove('on');
  P.ui('quick_close');
}

items.forEach((b, i) => {
  b.addEventListener('click', () => choose(b.dataset.action));
  b.addEventListener('mousemove', () => highlight(i));
});

$('#ask').addEventListener('submit', (e) => {
  e.preventDefault();
  const text = question.value.trim();
  if (asking) { if (text) { P.send({ cmd: 'ask', text }); close(); } return; }
  if (text) choose('ask', text);
  else choose(items[hot].dataset.action);
});

addEventListener('keydown', (e) => {
  if (e.key === 'Escape') return close();
  if (asking) return;
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault();
    highlight(hot + (e.key === 'ArrowDown' ? 1 : -1));
  } else if (/^[1-5]$/.test(e.key) && !question.value && !e.ctrlKey && !e.altKey && !e.metaKey) {
    // a number picks; once typing, it's part of the question (one starting with a digit: type a space first)
    e.preventDefault();
    choose(items[Number(e.key) - 1].dataset.action);
  }
});

P.on((m) => {
  if (m.t !== 'quick_menu') return;
  const d = m.d;
  asking = d.words === 0;
  $('#menu').classList.toggle('asking', asking);
  question.placeholder = asking ? 'Ask Pointy anything about your screen…' : 'Or ask anything about it…';
  const preview = $('#preview');
  preview.textContent = '“' + d.preview + (d.preview.length >= 180 ? '…”' : '”');
  const count = document.createElement('b');
  count.textContent = `  ${d.words} word${d.words === 1 ? '' : 's'}`;
  preview.appendChild(count);
  question.value = '';
  highlight(0);
  const menu = $('#menu');
  menu.classList.remove('on');
  requestAnimationFrame(() => requestAnimationFrame(() => menu.classList.add('on')));
  question.focus();
});
