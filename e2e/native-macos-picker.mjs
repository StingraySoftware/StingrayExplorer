/** Drive an actual macOS chooser in one isolated Electron process. */
import { execFile } from 'node:child_process';
import { basename, dirname, extname } from 'node:path';
import { promisify } from 'node:util';

const execute = promisify(execFile);
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

export async function nativeMacosPicker(pid, file, action, save = false) {
  const script = `on run argv
set targetPid to item 1 of argv as integer
set selectedPath to item 2 of argv
set saveFile to item 3 of argv
set saveName to item 4 of argv
tell application "System Events"
set p to first application process whose unix id is targetPid
set frontmost of p to true
set dialogReady to false
repeat 80 times
  repeat with w in (get windows of p)
    if (subrole of w as text) is in {"AXDialog", "AXSystemDialog"} then set dialogReady to true
    if exists sheet 1 of w then set dialogReady to true
  end repeat
  if dialogReady then exit repeat
  delay 0.125
end repeat
if not dialogReady then error "No native picker appeared in the isolated process"
tell p
  keystroke "g" using {command down, shift down}
  delay 0.9
  keystroke selectedPath
  delay 0.5
  key code 36
  delay 1.0
  if saveFile is "true" then
    keystroke "a" using command down
    keystroke saveName
    delay 0.4
  end if
  key code 36
end tell
end tell
end run`;
  if (process.platform !== 'darwin') throw new Error('The native macOS picker requires a graphical macOS session');
  // Native menu commands and chooser actions can depend on the focused
  // BrowserWindow. Activate this isolated process before invoking the action,
  // including when another application used the display after Electron launch.
  const focusScript = `on run argv
set targetPid to item 1 of argv as integer
tell application "System Events"
set p to first application process whose unix id is targetPid
set frontmost of p to true
repeat 40 times
  if frontmost of p then return true
  delay 0.125
end repeat
error "The isolated Electron process could not become frontmost"
end tell
end run`;
  await execute('/usr/bin/osascript', ['-e', focusScript, String(pid)], { timeout: 10_000 });
  let actionError;
  const picking = Promise.resolve().then(action).catch(error => { actionError = error; });
  await pause(500);
  if (actionError) throw actionError;
  try {
    // NSSavePanel's filtered scientific-format name field may already retain a
    // hidden suffix. Type the stem for the actual single-extension formats
    // verified with this native chooser, leaving the panel to append its suffix.
    const extension = extname(file);
    const filteredSave = save && ['.srproj', '.ecsv', '.json', '.fits'].includes(extension.toLowerCase());
    const saveName = filteredSave ? basename(file, extension) : basename(file);
    await execute('/usr/bin/osascript', ['-e', script, String(pid), save ? dirname(file) : file, String(save), saveName], { timeout: 25_000 });
  } catch (error) {
    throw new Error('Native picker: ' + error.message);
  }
  await picking;
  if (actionError) throw actionError;
}
