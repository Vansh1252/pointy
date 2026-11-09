// Pointy's windows: the notch (pill + panel), the see-through overlay (buddy arrow, bubble, drawings) and the
// tray icon. The engine (Python: voice, hotkeys, the model) runs as a child process and talks JSON lines.
const { app, BrowserWindow, screen, ipcMain, Tray, Menu, nativeImage, shell } = require('electron');
const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');
const readline = require('readline');

const ROOT = path.join(__dirname, '..');
const PILL = { w: 360, h: 64 };     // the collapsed window: the pill plus room for its shadow
const PANEL = { w: 460, h: 700 };
let lastHello = null;
let py, notch, tray, overlays = [], quitting = false, paused = false, fullscreen = false, expanded = false;

// Chromium stops painting a window it thinks is covered, and the full-screen overlay sits above the notch:
// the pill could freeze halfway through an animation. The windows are always visible, so skip that check.
app.commandLine.appendSwitch('disable-features', 'CalculateNativeWinOcclusion');

if (!app.requestSingleInstanceLock()) {  // already running: that copy opens its panel
  console.log('Pointy is already running, so its panel was opened. Close it from the tray (or Ctrl + C in its terminal) to restart it.');
  app.exit(0);
}
app.on('second-instance', () => expand());

// ---------- the engine ----------
function startEngine() {
  const venv = path.join(ROOT, '.venv', 'Scripts', 'python.exe');
  const [exe, args] = fs.existsSync(venv) ? [venv, []] : ['py', ['-3']];
  py = spawn(exe, [...args, '-u', path.join(ROOT, 'pointy.py'), '--backend'], {
    cwd: ROOT, windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'],
    env: { ...process.env, POINTY_UI_PID: String(process.pid), PYTHONIOENCODING: 'utf-8' },
  });
  readline.createInterface({ input: py.stdout }).on('line', (line) => {
    let m;
    try { m = JSON.parse(line); } catch { return console.log(line); }
    route(m);
  });
  py.on('exit', (code) => {
    if (quitting) return;
    console.error(`engine stopped (exit ${code})`);
    broadcast({ t: 'engine_down', d: code });
  });
}

function toEngine(cmd) {
  if (py && py.stdin.writable) py.stdin.write(JSON.stringify(cmd) + '\n');
}

function broadcast(m) {
  for (const w of [...overlays, notch]) if (w && !w.isDestroyed()) w.webContents.send('msg', m);
}

function route(m) {
  if (m.t === 'open') return expand();
  if (m.t === 'quick_menu') return showQuick(m.d);
  if (m.t === 'paused') { paused = m.d; buildTrayMenu(); }
  if (m.t === 'fullscreen') fullscreen = m.d;  // stay out of the way of games and videos
  if (m.t === 'state') {
    if (REST.includes(m.d) && !REST.includes(peek.state)) peek.lingerUntil = Date.now() + 2500;  // a moment to see it end
    peek.state = m.d;
  }
  if (m.t === 'unread' || m.t === 'hint') peek.lingerUntil = Date.now() + 6000;  // "Full answer ready", "Task done"
  if (m.t === 'glance') peek.follow = m.d.follow_up;
  if (m.t === 'pin') peek.pinned = m.d;  // the welcome tour shows it the whole time
  if (m.t === 'hello') { paused = m.d.paused; lastHello = m; buildTrayMenu(); }
  if (m.t === 'settings') lastHello = { t: 'hello', d: { ...lastHello.d, settings: m.d } };
  broadcast(m);
}

// ---------- the notch hides until it's wanted ----------
// Hidden, it lets clicks through (browser tabs sit right there). It slides down when the mouse is pushed to the
// top edge in the middle of the screen, while Pointy listens, thinks, works or teaches, and briefly when
// something new comes in; it slides away again once the mouse leaves and nothing is going on.
const REST = ['idle', 'paused'];
const peek = { shown: false, hover: false, leaveAt: 0, pinned: false, follow: false, state: 'idle', lingerUntil: 0 };
let hideTimer = null;

function notchWanted(now) {
  if (expanded) return true;
  if (fullscreen) return false;
  return peek.pinned || peek.hover || peek.follow || !REST.includes(peek.state) || now < peek.lingerUntil;
}

function updateNotch(p) {
  const now = Date.now();
  const top = screen.getPrimaryDisplay().bounds;
  if (!peek.hover) {  // the mouse pushed against the top edge, in the middle
    peek.hover = !fullscreen && p.y <= top.y + 2 && Math.abs(p.x - (top.x + top.width / 2)) < 220;
  } else {
    const b = notch.getBounds();
    const near = p.x >= b.x - 16 && p.x <= b.x + b.width + 16 && p.y <= b.y + b.height + 16;
    if (near) peek.leaveAt = 0;
    else if (!peek.leaveAt) peek.leaveAt = now + 450;  // a short grace, so a wobble doesn't hide it
    else if (now > peek.leaveAt) { peek.hover = false; peek.leaveAt = 0; }
  }
  const want = notchWanted(now);
  if (want === peek.shown || !notch || notch.isDestroyed()) return;
  peek.shown = want;
  clearTimeout(hideTimer);
  if (want) {
    notch.showInactive();
    notch.webContents.send('msg', { t: 'peek', d: true });
  } else {
    notch.webContents.send('msg', { t: 'peek', d: false });
    hideTimer = setTimeout(() => { if (!peek.shown && !expanded) notch.hide(); }, 380);  // after it slides away
  }
}

// ---------- windows ----------
const prefs = { preload: path.join(__dirname, 'preload.js'), backgroundThrottling: false };

function topCentre(size) {
  const area = screen.getPrimaryDisplay().bounds;
  return { x: Math.round(area.x + (area.width - size.w) / 2), y: area.y, width: size.w, height: size.h };
}

// One see-through overlay per monitor. Each draws the same scene in desktop coordinates (DIPs) and shows
// the part that falls on its monitor, so the buddy can fly from one screen to another.
function displays() {
  return screen.getAllDisplays().map((d) => d.bounds);
}

let layout = '';
function makeOverlays() {
  const now = JSON.stringify(displays());
  if (now === layout) return;  // the work area changed (taskbar), not the monitors
  layout = now;
  for (const w of overlays) if (!w.isDestroyed()) w.destroy();
  overlays = screen.getAllDisplays().map((d) => makeOverlay(d.bounds));
}

function makeOverlay(b) {
  // One pixel short of the full screen, so Windows never takes it for a fullscreen app (and hides the taskbar).
  const overlay = new BrowserWindow({
    x: b.x, y: b.y, width: b.width, height: b.height - 1, transparent: true, frame: false, resizable: false,
    movable: false, focusable: false, skipTaskbar: true, hasShadow: false, alwaysOnTop: true,
    fullscreenable: false, show: false, webPreferences: prefs,
  });
  overlay.setAlwaysOnTop(true, 'screen-saver');
  overlay.setIgnoreMouseEvents(true);
  overlay.setContentProtection(true);  // never in screenshots, so the model only sees the user's screen
  overlay.loadFile(path.join(__dirname, 'overlay.html'));
  overlay.once('ready-to-show', () => overlay.showInactive());
  overlay.webContents.on('did-finish-load', () => {
    overlay.webContents.send('msg', { t: 'displays', d: { all: displays(), mine: b } });
    if (lastHello) overlay.webContents.send('msg', lastHello);  // a monitor plugged in later still gets the settings
  });
  return overlay;
}

function makeNotch() {
  notch = new BrowserWindow({
    ...topCentre(PILL), transparent: true, frame: false, resizable: false, skipTaskbar: true, hasShadow: false,
    alwaysOnTop: true, maximizable: false, minimizable: false, fullscreenable: false, show: false,
    title: 'Pointy', webPreferences: prefs,
  });
  notch.setAlwaysOnTop(true, 'pop-up-menu');
  notch.setContentProtection(true);
  notch.loadFile(path.join(__dirname, 'notch.html'));

  notch.on('blur', () => notch.webContents.send('msg', { t: 'blur' }));
  notch.webContents.setWindowOpenHandler(({ url }) => { shell.openExternal(url); return { action: 'deny' }; });
}

// The quick-actions menu: a small window by the mouse when text is selected and Ctrl + Shift + Space pressed.
const QUICK = { w: 320, h: 360 };
let quick = null;

function showQuick(data) {
  if (!quick || quick.isDestroyed()) {
    quick = new BrowserWindow({
      width: QUICK.w, height: QUICK.h, transparent: true, frame: false, resizable: false, skipTaskbar: true,
      alwaysOnTop: true, maximizable: false, minimizable: false, fullscreenable: false, show: false,
      hasShadow: false, title: 'Pointy quick actions', webPreferences: prefs,
    });
    quick.setAlwaysOnTop(true, 'pop-up-menu');
    quick.setContentProtection(true);
    quick.loadFile(path.join(__dirname, 'quick.html'));
    quick.on('blur', () => quick.hide());  // clicking anywhere else closes it
  }
  const p = screen.getCursorScreenPoint(), area = screen.getDisplayNearestPoint(p).workArea;
  const clampTo = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  quick.setBounds({
    x: clampTo(p.x + 10, area.x + 8, area.x + area.width - QUICK.w - 8),
    y: clampTo(p.y + 14, area.y + 8, area.y + area.height - QUICK.h - 8), width: QUICK.w, height: QUICK.h,
  });
  const go = () => {
    quick.webContents.send('msg', { t: 'quick_menu', d: data });
    quick.show();
    quick.focus();
  };
  if (quick.webContents.isLoading()) quick.webContents.once('did-finish-load', go); else go();
}

function expand() {
  if (!notch) return;
  notch.webContents.send('msg', { t: 'expand' });
}

ipcMain.on('cmd', (_e, cmd) => toEngine(cmd));
ipcMain.on('ui', (_e, what) => {
  if (what === 'open') {          // grow the window first; the page then morphs the pill into the panel
    expanded = true;
    notch.setBounds(topCentre(PANEL));
    notch.webContents.invalidate();  // repaint at the new size straight away
    notch.show();
    notch.focus();
  } else if (what === 'closed') { // the page finished shrinking back into the pill
    expanded = false;
    notch.setBounds(topCentre(PILL));
    notch.webContents.invalidate();
  } else if (what === 'quick_close') {
    if (quick && !quick.isDestroyed()) quick.hide();
  } else if (what === 'quit') {
    quit();
  }
});

// ---------- tray ----------
function buildTrayMenu() {
  if (!tray) return;
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: 'Open Pointy', click: expand },
    { label: 'Pause listening', type: 'checkbox', checked: paused, click: () => toEngine({ cmd: 'pause' }) },
    { label: 'Show the intro', click: () => toEngine({ cmd: 'intro' }) },
    { type: 'separator' },
    { label: 'Quit', click: quit },
  ]));
}

function quit() {
  if (quitting) return;
  quitting = true;
  toEngine({ cmd: 'quit' });
  const done = () => app.exit(0);
  if (!py || py.exitCode !== null) return done();
  py.once('exit', done);
  setTimeout(() => { try { py.kill(); } catch {} done(); }, 2000);
}

app.whenReady().then(() => {
  makeOverlays();
  makeNotch();
  for (const ev of ['display-added', 'display-removed', 'display-metrics-changed']) screen.on(ev, makeOverlays);
  tray = new Tray(nativeImage.createFromPath(path.join(__dirname, 'icon.png')).resize({ width: 16, height: 16 }));
  tray.setToolTip('Pointy');
  tray.on('click', expand);
  buildTrayMenu();
  // The buddy follows the mouse: the overlay can't see it (it ignores the mouse), so feed it the position.
  let last = '';
  setInterval(() => {
    const p = screen.getCursorScreenPoint();
    updateNotch(p);
    const key = p.x + ',' + p.y;
    if (key === last) return;
    last = key;
    for (const w of overlays) if (!w.isDestroyed()) w.webContents.send('cursor', p);
  }, 8);
  let loaded = 0;
  const ready = () => { if (++loaded === 2) startEngine(); };  // both pages listen before the engine talks
  overlays[0].webContents.once('did-finish-load', ready);
  notch.webContents.once('did-finish-load', ready);
});

process.on('SIGINT', quit);  // Ctrl+C in the terminal
app.on('window-all-closed', () => {});
