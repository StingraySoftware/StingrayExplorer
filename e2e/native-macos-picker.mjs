/** Drive an actual macOS chooser in one isolated Electron process. */
import { execFile } from 'node:child_process';
import { basename, dirname, extname } from 'node:path';
import { promisify } from 'node:util';

const execute = promisify(execFile);
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

export async function nativeMacosPicker(pid, file, action, save = false) {
  const script = `on chooserPresent(p)
tell application "System Events"
  repeat with w in (get windows of p)
    if (subrole of w as text) is in {"AXDialog", "AXSystemDialog"} then return true
    if exists sheet 1 of w then return true
  end repeat
end tell
return false
end chooserPresent

on enterNativeText(p, expectedText)
set fieldDeadline to (current date) + 10
tell application "System Events"
  repeat
    if not frontmost of p then error "The isolated native picker lost focus before text entry"
    if not my chooserPresent(p) then error "The isolated native picker closed before text entry"
    set focusedField to value of attribute "AXFocusedUIElement" of p
    if role of focusedField is "AXTextField" then exit repeat
    if (current date) is greater than fieldDeadline then error "The isolated native picker text field is not focused"
    delay 0.25
  end repeat
  set value of focusedField to expectedText
  delay 0.5
  if (value of focusedField as text) is not expectedText then error "The isolated native picker text differs from the requested value"
end tell
end enterNativeText

on run argv
set targetPid to item 1 of argv as integer
set selectedPath to item 2 of argv
set saveFile to item 3 of argv
set saveName to item 4 of argv
tell application "System Events"
set p to first application process whose unix id is targetPid
set frontmost of p to true
set dialogReady to false
set dialogDeadline to (current date) + 10
repeat
  set dialogReady to my chooserPresent(p)
  if dialogReady then exit repeat
  if (current date) is greater than dialogDeadline then exit repeat
  delay 0.125
end repeat
if not dialogReady then error "No native picker appeared in the isolated process"
if not frontmost of p then error "The isolated native picker lost focus"
tell p
  delay 0.4
  if not frontmost then error "The isolated native picker lost focus before navigation"
  keystroke "g" using {command down, shift down}
  delay 1.8
end tell
my enterNativeText(p, selectedPath)
tell p
  if not frontmost then error "The isolated native picker lost focus before confirming a path"
  key code 36
  delay 1.8
  if not frontmost then error "The isolated native picker lost focus before selection"
end tell
if saveFile is "true" then my enterNativeText(p, saveName)
tell p
  if not frontmost then error "The isolated native picker lost focus before final confirmation"
  key code 36
end tell
set closeDeadline to (current date) + 12
repeat
  if not my chooserPresent(p) then return true
  if (current date) is greater than closeDeadline then exit repeat
  delay 0.2
end repeat
if frontmost of p and my chooserPresent(p) then tell p to key code 53
error "The isolated native picker did not close after selection"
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
    await execute('/usr/bin/osascript', ['-e', script, String(pid), save ? dirname(file) : file, String(save), saveName], { timeout: 65_000 });
  } catch (error) {
    throw new Error('Native picker: ' + error.message);
  }
  let actionTimeout;
  try {
    await Promise.race([picking, new Promise((_, reject) => {
      actionTimeout = setTimeout(() => reject(new Error('Native picker selection did not complete its action')), 30_000);
    })]);
  } finally {
    clearTimeout(actionTimeout);
  }
  if (actionError) throw actionError;
}
