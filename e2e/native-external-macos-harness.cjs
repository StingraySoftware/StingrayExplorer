/** Native trusted-document IPC qualification harness using actual compiled source. */
const { app, BrowserWindow } = require('electron');
const { join } = require('node:path');
const { pathToFileURL } = require('node:url');
const { setupIpcHandlers } = require('./compiled/electron/ipcHandlers.js');
const { isTrustedRendererLocation } = require('./compiled/electron/backendSessionPolicy.js');
const { BackendStatusStore } = require('./compiled/electron/backendStatus.js');
app.setName('Stingray native external handler qualification');
app.setPath('userData', join(__dirname, 'profile'));
app.setPath('crashDumps', join(__dirname, 'crashes'));
app.whenReady().then(async () => {
  const entry = join(__dirname, 'trusted.html');
  const expected = pathToFileURL(entry).href;
  const window = new BrowserWindow({width:560,height:230,show:true,title:'Stingray native external handler qualification',webPreferences:{
    preload:join(__dirname,'compiled/electron/preload.js'),contextIsolation:true,sandbox:true,nodeIntegration:false,
  }});
  const backend = new BackendStatusStore(() => undefined);
  setupIpcHandlers(() => null, async () => { throw Error('This link-only native harness has no running scientific backend'); },
    () => backend.getSnapshot(), event => {
      const frame=event.senderFrame;
      return !window.isDestroyed() && event.sender===window.webContents && frame!==null &&
        frame===window.webContents.mainFrame && isTrustedRendererLocation(frame.url,expected);
    }, false);
  await window.loadFile(entry);
});
