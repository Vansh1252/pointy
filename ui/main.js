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
  if (m.t === 'fullscreen') {  // stay out of the way of games and videos
    fullscreen = m.d;
    if (fullscreen && !expanded) notch.hide(); else notch.showInactive();
  }
  if (m.t === 'hello') { paused = m.d.paused; lastHello = m; buildTrayMenu(); }
  if (m.t === 'settings') lastHello = { t: 'hello', d: { ...lastHello.d, settings: m.d } };
  broadcast(m);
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
  notch.once('ready-to-show', () => notch.showInactive());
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
    notch.show();
    notch.focus();
  } else if (what === 'closed') { // the page finished shrinking back into the pill
    expanded = false;
    notch.setBounds(topCentre(PILL));
    if (fullscreen) notch.hide();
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
