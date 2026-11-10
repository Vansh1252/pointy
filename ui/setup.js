// The first-start window: what Pointy may download and change, asked before it does any of it.
const P = window.pointy;
const form = document.querySelector('#card');

form.addEventListener('submit', (e) => {
  e.preventDefault();
  const on = (name) => form.elements[name].checked;
  P.send({ cmd: 'setup', speech: on('speech'), natural_voice: on('natural_voice'), autostart: on('autostart'), tour: on('tour') });
  P.ui('setup_done');
});
document.querySelector('#quit').addEventListener('click', () => P.ui('quit'));
// No Esc to quit: a stray key press shouldn't throw away the first start. The Quit button is right there.
