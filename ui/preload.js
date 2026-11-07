// The only bridge between the pages and the rest of the app.
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('pointy', {
  on: (fn) => ipcRenderer.on('msg', (_e, m) => fn(m)),            // messages from the engine (and main)
  onCursor: (fn) => ipcRenderer.on('cursor', (_e, p) => fn(p)),   // the mouse position, for the buddy
  send: (cmd) => ipcRenderer.send('cmd', cmd),                    // commands to the engine
  ui: (what) => ipcRenderer.send('ui', what),                     // window changes: open, closed, quit
});
