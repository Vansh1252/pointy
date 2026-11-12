// Pointy's windows: the notch (pill + panel), the see-through overlay (buddy arrow, bubble, drawings) and the
// tray icon. The engine (Python: voice, hotkeys, the model) runs as a child process and talks JSON lines.
const { app, BrowserWindow, screen, ipcMain, Tray, Menu, nativeImage, shell, protocol, session } = require('electron');
const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');
const readline = require('readline');

// The engine: next to ui/ in a checkout; in the installed app, a folder with its own Python (see build_installer.py).
const ENGINE = app.isPackaged ? path.join(process.resourcesPath, 'engine') : path.join(__dirname, '..');
const PILL = { w: 360, h: 64 };     // the collapsed window: the pill plus room for its shadow
const PANEL = { w: 460, h: 700 };
let lastHello = null;
let py, notch, tray, overlays = [], quitting = false, paused = false, fullscreen = false, expanded = false;
let update = null;  // a new version, downloaded and ready to install: { updater, version }

// Chromium stops painting a window it thinks is covered, and the full-screen overlay sits above the notch:
// the pill could freeze halfway through an animation. The windows are always visible, so skip that check.
app.commandLine.appendSwitch('disable-features', 'CalculateNativeWinOcclusion');
// Pages the model builds (see showCreation) load from pointy-make://, which has to be registered before start.
protocol.registerSchemesAsPrivileged([{ scheme: 'pointy-make', privileges: { standard: true, secure: true } }]);

const primary = app.requestSingleInstanceLock();
if (!primary) {  // already running: that copy opens its panel
  console.log('Pointy is already running, so its panel was opened. Close it from the tray (or Ctrl + C in its terminal) to restart it.');
  app.exit(0);
} else app.on('second-instance', () => expand());  // app.exit() doesn't stop this script: `primary` guards startup below

// The pages are local files: nothing may navigate them away or open new windows (the notch opens links in the browser).
app.on('web-contents-created', (_e, wc) => {
  wc.on('will-navigate', (e) => e.preventDefault());
  wc.setWindowOpenHandler(() => ({ action: 'deny' }));
});

// ---------- the engine ----------
let restarts = [];  // when the engine was last restarted after a crash
const alive = () => py && py.exitCode === null && py.signalCode === null && !py.killed;

function startEngine() {
  if (quitting) return;  // a restart was pending when Pointy quit
  const bundled = path.join(ENGINE, 'python', 'python.exe'), venv = path.join(ENGINE, '.venv', 'Scripts', 'python.exe');
  const [exe, args] = fs.existsSync(bundled) ? [bundled, []] : fs.existsSync(venv) ? [venv, []] : ['py', ['-3']];
  const child = py = spawn(exe, [...args, '-u', path.join(ENGINE, 'pointy.py'), '--backend'], {
    cwd: ENGINE, windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'],
    env: { ...process.env, POINTY_UI_PID: String(process.pid), PYTHONIOENCODING: 'utf-8' },
  });
  child.stdin.on('error', () => {});  // writing to an engine that just died: its 'exit' deals with that
  child.on('error', (e) => {  // couldn't start (no Python) or couldn't be signalled
    console.error('engine error:', e.message);
    if (!quitting) broadcast({ t: 'engine_down', d: e.message });
  });
  readline.createInterface({ input: child.stdout }).on('line', (line) => {
    let m;
    try { m = JSON.parse(line); } catch { return console.log(line); }
    route(m);
  });
  child.on('exit', (code) => {
    if (quitting) return;
    console.error(`engine stopped (exit ${code})`);
    route({ t: 'state', d: 'idle' });  // whatever it was doing is over: the pill mustn't stay down
    // A crash gets up to 3 restarts in 2 minutes (the new engine says hello again); after that, say so.
    const now = Date.now();
    restarts = restarts.filter((t) => now - t < 120000);
    if (restarts.length < 3) {
      restarts.push(now);
      setTimeout(startEngine, 1000 * 2 ** restarts.length);  // 2, 4, 8 s
    } else broadcast({ t: 'engine_down', d: code });
  });
}

function toEngine(cmd) {
  if (alive() && py.stdin.writable) py.stdin.write(JSON.stringify(cmd) + '\n');
}

function broadcast(m) {
  for (const w of [...overlays, notch, card]) if (w && !w.isDestroyed()) w.webContents.send('msg', m);
}

// The last of these, for an overlay made later (a monitor plugged in) to catch up on.
const REPLAY = ['state', 'glance', 'fullscreen'], latest = {};
const KEEP = [...REPLAY, 'explain', 'build'];  // the card loads after its first answer arrives

function route(m) {
  if (KEEP.includes(m.t)) latest[m.t] = { ...m, at: Date.now() };
  if (m.t === 'quick_menu') return showQuick(m.d);
  if (m.t === 'creation') {
    if (!live && m.d.replace) closeCreations();  // a changed version that wasn't shown being built
    return live ? finishLive(m.d) : showCreation(m.d);
  }
  if (m.t === 'explain' || (m.t === 'build' && !m.d.chars)) { showCard(); setTimeout(fitCard, 150); }
  if (m.t === 'build') liveBuild(m.d);
  if (m.t === 'escape') closeCreations();  // Esc stops a build and puts away what Pointy made (a 3D page fills the screen)  // once the card has laid the answer out
  if (m.t === 'creation_fixed') return reloadCreation(m.d);
  if (m.t === 'paused') { paused = m.d; buildTrayMenu(); }
  if (m.t === 'fullscreen') fullscreen = m.d;  // stay out of the way of games and videos
  if (m.t === 'state') {
    if (REST.includes(m.d) && !REST.includes(peek.state)) peek.lingerUntil = Date.now() + 2500;  // a moment to see it end
    peek.state = m.d;
  }
  if (m.t === 'hint') peek.lingerUntil = Date.now() + 6000;  // "Task done"
  if (m.t === 'glance') peek.follow = m.d.follow_up;
  if (m.t === 'pin') peek.pinned = m.d;  // the welcome tour shows it the whole time
  if (m.t === 'hello') {
    paused = m.d.paused; lastHello = m; buildTrayMenu(); startWithWindows(m.d.settings);
    if (!m.d.settings.setup_done) showSetup(); else checkForUpdates();
  }
  if (m.t === 'settings') { lastHello = { t: 'hello', d: { ...lastHello.d, settings: m.d } }; startWithWindows(m.d); if (m.d.setup_done) checkForUpdates(); }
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
  if (quitting || !notch || notch.isDestroyed()) return;  // closing down: the windows may already be gone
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
    hideTimer = setTimeout(() => { if (!peek.shown && !expanded && !notch.isDestroyed()) notch.hide(); }, 380);  // after it slides away
  }
}

// Installed copies start with Windows if the user chose that (a checkout never registers itself).
function startWithWindows(settings) {
  if (app.isPackaged) app.setLoginItemSettings({ openAtLogin: !!(settings.autostart && settings.setup_done) });
}

// The first start: a window asks what Pointy may download and change before it does any of it.
let setup = null;
function showSetup() {
  if (setup && !setup.isDestroyed()) return setup.focus();
  const area = screen.getPrimaryDisplay().workArea, w = 460, h = 540;
  setup = new BrowserWindow({
    x: Math.round(area.x + (area.width - w) / 2), y: Math.round(area.y + (area.height - h) / 2), width: w, height: h,
    transparent: true, frame: false, resizable: false, maximizable: false, minimizable: false, fullscreenable: false,
    hasShadow: false, alwaysOnTop: true, show: false, title: 'Set up Pointy', icon: path.join(__dirname, 'icon.png'),
    webPreferences: prefs,
  });
  setup.loadFile(path.join(__dirname, 'setup.html'));
  setup.once('ready-to-show', () => { setup.show(); setup.focus(); });
  const win = setup;
  win.on('closed', () => { if (!win.answered) quit(); });  // closed without choosing: nothing was agreed to
}

// Installed copies update themselves from the GitHub Releases: a new version downloads in the background and
// installs when Pointy quits (or straight away from the tray). A checkout never updates itself.
// Only once the first-start questions are answered: nothing downloads before the user has said yes to anything.
let updatesOn = false;
function checkForUpdates() {
  if (!app.isPackaged || updatesOn) return;
  updatesOn = true;
  const { autoUpdater } = require('electron-updater');
  autoUpdater.autoInstallOnAppQuit = false;  // quit() installs it, once the engine has stopped
  autoUpdater.on('error', (e) => console.error('update check failed:', e.message));
  autoUpdater.on('update-downloaded', (info) => {
    update = { updater: autoUpdater, version: info.version };
    buildTrayMenu();
    route({ t: 'hint', d: `Pointy ${info.version} is ready: it installs when Pointy closes` });
  });
  const check = () => autoUpdater.checkForUpdates().catch(() => {});  // offline: try again later
  check();
  setInterval(check, 6 * 3600 * 1000);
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
    for (const k of REPLAY) if (latest[k]) overlay.webContents.send('msg', latest[k]);
    booted('overlay');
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

  notch.on('blur', () => { if (!notch.isDestroyed()) notch.webContents.send('msg', { t: 'blur' }); });
  notch.webContents.setWindowOpenHandler(({ url }) => {  // chat links open in the browser: web links only
    try { if (['https:', 'http:'].includes(new URL(url).protocol)) shell.openExternal(url); } catch {}
    return { action: 'deny' };
  });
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
    const win = quick;
    win.on('blur', () => { if (!win.isDestroyed()) win.hide(); });  // clicking anywhere else closes it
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

// ---------- creations: 3D scenes, animations and small tools the model builds ----------
// The page is code written by the model, so it's treated as untrusted: its own in-memory session, sandboxed, no
// preload (it can't reach the engine or the other windows), no permissions (camera, mic...), and it can load
// nothing but itself and the bundled three.js: no internet, no files. Esc or the close button closes it.
// Installed: a resources folder (electron-builder leaves any "examples" folder out of app.asar, and the addons live there).
const THREE_DIR = app.isPackaged ? path.join(process.resourcesPath, 'three') : path.join(__dirname, 'node_modules', 'three');
const IMPORTS = '<script type="importmap">{"imports":{"three":"/three/build/three.module.js",'
  + '"three/addons/":"/three/examples/jsm/","pointy":"/pointy.js"}}</script>';  // pointy: the 3D kit (kit.js)
const MAKE_CSP = "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data: blob:; "
  + "media-src data: blob:; font-src data:; worker-src blob:; connect-src 'none'; form-action 'none'; base-uri 'none'";
// Pointy's own buttons on every page: drag to move, x to close (the window has no frame).
const CHROME = '<div style="position:fixed;top:10px;right:10px;z-index:2147483647;display:flex;gap:6px;'
  + 'font:600 12px Segoe UI,sans-serif;color:#f6f3ea">'
  + '<div style="-webkit-app-region:drag;cursor:move;padding:6px 12px;border-radius:9px;background:rgba(31,29,26,.82)">Move</div>'
  + '<button onclick="window.close()" aria-label="Close" style="width:30px;border:0;border-radius:9px;cursor:pointer;'
  + 'background:rgba(31,29,26,.82);color:#f6f3ea;font:18px Segoe UI,sans-serif">&times;</button></div>';
const pages = new Map();  // window id -> { html, win }, while the window is open
let made = 0, makeSession = null;

function creationSession() {
  if (makeSession) return makeSession;
  makeSession = session.fromPartition('pointy-creations');  // no "persist:": nothing it stores outlives Pointy
  const notFound = () => new Response('', { status: 404 });
  makeSession.protocol.handle('pointy-make', (req) => {
    const u = new URL(req.url), html = pages.get(u.hostname)?.html;
    if (html === undefined) return notFound();
    if (u.pathname === '/') {
      const page = /<head[^>]*>|<html[^>]*>/i.test(html) ? html.replace(/<head[^>]*>|<html[^>]*>/i, (t) => t + IMPORTS) : IMPORTS + html;
      return new Response(page + CHROME, { headers: { 'content-type': 'text/html; charset=utf-8', 'content-security-policy': MAKE_CSP } });
    }
    if (u.pathname === '/pointy.js') {
      return new Response(fs.readFileSync(path.join(__dirname, 'kit.js')), { headers: { 'content-type': 'text/javascript' } });
    }
    const m = u.pathname.match(/^\/three\/(build|examples\/jsm)\/([\w/.-]+\.js)$/);
    if (!m || m[2].includes('..')) return notFound();
    try {
      return new Response(fs.readFileSync(path.join(THREE_DIR, m[1], m[2])), { headers: { 'content-type': 'text/javascript' } });
    } catch { return notFound(); }
  });
  makeSession.webRequest.onBeforeRequest((d, cb) => cb({ cancel: !/^(pointy-make|data|blob):/.test(d.url) }));
  makeSession.setPermissionRequestHandler((_wc, _perm, cb) => cb(false));
  makeSession.setPermissionCheckHandler(() => false);
  return makeSession;
}

// Models often load three.js from a CDN (blocked here), in their own import map or straight in the import.
// Both are pointed at the bundled copy instead: only our import map stays, and CDN links become "three".
const withoutImportMaps = (html) => html
  .replace(/<script[^>]*importmap[^>]*>[\s\S]*?<\/script>/gi, '')
  .replace(/(["'])https?:\/\/[^"']*?three(?:@[^/"']*)?\/build\/three\.module(?:\.min)?\.js\1/g, '$1three$1')
  .replace(/(["'])https?:\/\/[^"']*?three(?:@[^/"']*)?\/examples\/jsm\//g, '$1three/addons/')
  .replace(/(["'])https?:\/\/[^"']*\/pointy(?:@[^/"']*)?(?:\.js)?\1/g, '$1pointy$1');  // the 3D kit, "from a CDN"

function reloadCreation(d) {
  const p = d && pages.get(d.id);
  if (!p || typeof d.html !== 'string' || p.win.isDestroyed()) return;
  p.html = withoutImportMaps(d.html);
  p.added = Infinity;  // the reloaded page is whole
  p.win.webContents.reload();
}

function showCreation(d) {
  if (d && typeof d.html === 'string') openCreation(d.title, withoutImportMaps(d.html), false);
}

// ---------- building live: the page appears on screen while it's written ----------
// The model writes the page as steps, one <script> each (prompts.MAKE). Once the styles and markup before the first
// script have arrived the window opens with them, and each script runs in the page as soon as it's complete, so
// the user watches the sun appear, then the planets, instead of waiting a minute for the whole page.
let live = null;  // the window id of the page being built

function splitPage(text) {
  const at = text.search(/<script\b/i);
  if (at < 0) return null;  // still writing the styles and markup
  const scripts = [];
  for (const m of text.slice(at).matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)) {
    if (!/importmap/i.test(m[1])) scripts.push({ module: /module/i.test(m[1]), code: m[2] });
  }
  return { head: text.slice(0, at), scripts };
}

// A page built with the 3D kit takes the whole screen it's on (it brings its own backdrop).
const USES_KIT = /from\s*["']pointy["']/;
function fullScreen(p) {
  if (p.full || p.win.isDestroyed()) return;
  p.full = true;
  p.win.setBounds(screen.getDisplayMatching(p.win.getBounds()).bounds);
}

function addSteps(p) {  // run the steps that are complete and haven't run yet, in order
  if (!p.ready || !p.parts || p.win.isDestroyed()) return;
  if (p.parts.scripts.some((s) => USES_KIT.test(s.code))) fullScreen(p);
  for (const s of p.parts.scripts.slice(p.added)) {
    p.win.webContents.executeJavaScript(`{ const s = document.createElement('script');${s.module ? " s.type = 'module';" : ''}
      s.textContent = ${JSON.stringify(s.code)}; document.body.appendChild(s); }`).catch(() => {});
  }
  p.added = p.parts.scripts.length;
}

function liveBuild(d) {
  if (d.failed) return closeLive();
  if (typeof d.html !== 'string' || d.done) return;  // done: the page itself follows as 'creation'
  const parts = splitPage(withoutImportMaps(d.html));
  if (!parts) return;
  if (!live) {
    if (d.replace) closeCreations();  // a changed version of the page: it takes the old one's place
    live = openCreation(d.title, parts.head, true);
  }
  const p = pages.get(live);
  if (!p) { live = null; return; }  // the user closed it while it was being built
  p.parts = parts;
  addSteps(p);
}

function finishLive(d) {
  const p = pages.get(live);
  live = null;
  if (!p || typeof d.html !== 'string') return showCreation(d);
  p.html = withoutImportMaps(d.html);  // the whole page, for a reload after a fix
  p.parts = splitPage(p.html) || p.parts;
  addSteps(p);
  p.building = false;
  if (p.error) p.askFix(p.error);  // a step crashed while it was being built
}

function closeLive() {
  const p = live && pages.get(live);
  live = null;
  if (p && !p.win.isDestroyed()) p.win.close();
}

function closeCreations() {
  live = null;
  for (const p of pages.values()) if (!p.win.isDestroyed()) p.win.close();
}

function openCreation(title, html, building) {
  if (quitting) return null;
  const id = 'c' + ++made;
  const area = screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).workArea;
  // see-through, above other windows, in the space left of the answer card (which shows the build's steps)
  const room = area.width - 460 - 72;
  const w = Math.round(Math.min(1100, room)), h = Math.round(Math.min(760, area.height * 0.75));
  const win = new BrowserWindow({
    x: Math.round(area.x + 24 + (room - w) / 2), y: Math.round(area.y + (area.height - h) / 2), width: w, height: h,
    title: `Pointy made: ${String(title || 'something').slice(0, 60)}`, icon: path.join(__dirname, 'icon.png'),
    alwaysOnTop: true, transparent: true, frame: false, hasShadow: false, resizable: false, show: false,
    webPreferences: { session: creationSession(), sandbox: true, contextIsolation: true, nodeIntegration: false,
      webviewTag: false, spellcheck: false, devTools: !app.isPackaged },
  });
  win.removeMenu();
  win.webContents.on('before-input-event', (e, i) => { if (i.type === 'keyDown' && i.key === 'Escape') win.close(); });
  // A 12B model often calls a three.js function that doesn't exist. The first crash goes back to the model once
  // (a crash while it's still being built waits for the whole page).
  let asked = false;
  // added: steps already in the page (a whole page has them all; a live one starts with none)
  const p = { html, win, building, added: building ? 0 : Infinity, ready: false, error: null };
  p.askFix = async (error) => {
    if (asked) return;
    asked = true;
    // With the kit, each step only adds its own part: once the scene is showing, a broken step just loses that
    // part. Rewriting the whole page (what a fix does) is how a small model turns a good scene into a bad one.
    if (USES_KIT.test(p.html) && !win.isDestroyed()) {
      const shown = await win.webContents.executeJavaScript('!!(window.stage && window.stage.scene.children.length > 2)')
        .catch(() => false);
      if (shown) return console.log(`creation ${id}: a step failed (${error.slice(0, 120)}); the scene is up, so it stays`);
    }
    toEngine({ cmd: 'fix_creation', id, html: p.html, error });
  };
  pages.set(id, p);
  if (!building && USES_KIT.test(html)) fullScreen(p);
  win.webContents.on('console-message', (e) => {
    if (e.level !== 'error' || !/^Uncaught/.test(e.message) || !pages.has(id)) return;
    const error = `${e.message} (line ${e.lineNumber})`;
    if (p.building) p.error = p.error || error; else p.askFix(error);
  });
  win.webContents.on('did-finish-load', () => { p.ready = true; addSteps(p); });
  win.on('closed', () => pages.delete(id));
  win.once('ready-to-show', () => (building ? win.showInactive() : win.show()));
  win.loadURL(`pointy-make://${id}/`);
  return id;
}

// ---------- the answer card: a written answer, on screen beside the user's work ----------
// Made once and kept (hidden between answers), so it's ready instantly. Left out of screenshots like the overlay.
let card = null;
function showCard() {
  const area = screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).workArea;
  const w = 460, h = Math.min(760, area.height - 48);
  // ponytail: always the right edge; put it on the side away from what Pointy points at if it ever covers it
  const bounds = { x: area.x + area.width - w - 16, y: area.y + 24, width: w, height: h };
  if (!card || card.isDestroyed()) {
    card = new BrowserWindow({
      ...bounds, transparent: true, frame: false, resizable: false, skipTaskbar: true, hasShadow: false,
      alwaysOnTop: true, maximizable: false, minimizable: false, fullscreenable: false, show: false,
      title: "Pointy's answer", webPreferences: prefs,
    });
    card.setAlwaysOnTop(true, 'pop-up-menu');  // above a full-screen 3D page
    card.setContentProtection(true);
    card.webContents.setWindowOpenHandler(({ url }) => {
      try { if (['https:', 'http:'].includes(new URL(url).protocol)) shell.openExternal(url); } catch {}
      return { action: 'deny' };
    });
    card.loadFile(path.join(__dirname, 'card.html'));
    const win = card;  // the answer that opened it arrives before the page has loaded: replay it
    win.webContents.once('did-finish-load', () => {
      if (lastHello) win.webContents.send('msg', lastHello);
      const first = [latest.explain, latest.build].filter(Boolean).sort((a, b) => (a.at || 0) - (b.at || 0)).pop();
      if (first) win.webContents.send('msg', first);
      setTimeout(() => { fitCard(); win.showInactive(); }, 150);  // the user keeps typing in their own app
    });
    return;
  }
  card.setBounds(bounds);
  card.showInactive();
}

// The window is only as tall as the answer: below the card it would block clicks on the user's work.
const CARD_HEIGHT = `(() => { const c = document.querySelector('#card'); return c.querySelector('header').offsetHeight
  + c.querySelector('#scroll').scrollHeight + c.querySelector('footer').offsetHeight + 24; })()`;
function fitCard() {
  if (!card || card.isDestroyed()) return;
  card.webContents.executeJavaScript(CARD_HEIGHT).then((h) => {
    if (card.isDestroyed()) return;
    const b = card.getBounds(), area = screen.getDisplayMatching(b).workArea;
    card.setBounds({ ...b, height: Math.round(Math.min(h, 760, area.height - 48)) });
  }).catch(() => {});
}

function expand() {
  if (!notch || notch.isDestroyed()) return;
  notch.webContents.send('msg', { t: 'expand' });
}

// Each page may only ask for what it needs (the overlays: nothing); the notch is the full UI.
const owns = (w, wc) => w && !w.isDestroyed() && w.webContents === wc;
function pageOf(e) {
  if (owns(notch, e.sender)) return 'notch';
  if (owns(quick, e.sender)) return 'quick';
  if (owns(card, e.sender)) return 'card';
  if (owns(setup, e.sender)) return 'setup';
  return null;
}
const CMDS = { card: ['stop'], quick: ['quick', 'ask'], setup: ['setup'] };
const UIS = { notch: ['open', 'closed', 'quit'], quick: ['quick_close'], card: ['card_close'], setup: ['setup_done', 'quit'] };

ipcMain.on('cmd', (e, cmd) => {
  if (!cmd || typeof cmd !== 'object' || typeof cmd.cmd !== 'string') return;
  const page = pageOf(e);
  if (page === 'notch' || (CMDS[page] || []).includes(cmd.cmd)) toEngine(cmd);
});
ipcMain.on('ui', (e, what) => {
  if (!(UIS[pageOf(e)] || []).includes(what)) return;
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
  } else if (what === 'setup_done') {
    if (setup && !setup.isDestroyed()) { setup.answered = true; setup.close(); }
  } else if (what === 'card_close') {
    if (card && !card.isDestroyed()) card.hide();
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
    ...(update ? [{ label: `Restart to update to ${update.version}`, click: () => quit(true) }] : []),
    { type: 'separator' },
    { label: 'Quit', click: () => quit() },
  ]));
}

function quit(restart = false) {
  if (quitting) return;
  quitting = true;
  const running = alive();
  if (running) toEngine({ cmd: 'quit' });
  // With an update downloaded, its installer runs silently once the engine has let go of its files.
  let finished = false;
  const done = () => {
    if (finished) return;
    finished = true;
    if (tray && !tray.isDestroyed()) tray.destroy();  // else a ghost icon stays in the tray until hovered
    setTimeout(() => app.exit(0), 3000);  // the installer didn't take over: quit anyway
    try {
      if (update) update.updater.quitAndInstall(true, restart); else app.exit(0);
    } catch (e) {
      console.error('update install failed:', e.message);
      app.exit(0);
    }
  };
  if (!running) return done();
  py.once('exit', done);
  setTimeout(() => { try { py.kill(); } catch {} done(); }, 2000);
}

// Start the engine once the notch and an overlay listen (overlays may be remade by display changes before loading).
const boot = { notch: false, overlay: false };
function booted(page) {
  if (boot[page]) return;
  boot[page] = true;
  if (boot.notch && boot.overlay) startEngine();
}

if (primary) app.whenReady().then(() => {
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
    if (quitting) return;
    const p = screen.getCursorScreenPoint();
    updateNotch(p);
    const key = p.x + ',' + p.y;
    if (key === last) return;
    last = key;
    for (const w of overlays) if (!w.isDestroyed()) w.webContents.send('cursor', p);  // all of them: the buddy flies between screens
  }, 16);
  notch.webContents.once('did-finish-load', () => booted('notch'));
});

if (primary) process.on('SIGINT', () => quit());  // Ctrl+C in the terminal
app.on('window-all-closed', () => {});
