"""Observe actual macOS default-handler dispatch without reading existing mail.

Use only with explicit approval for both actual external openings. Run the
companion native-external-macos.mjs first and follow its printed phases. Invoke
this script with baseline, https and mailto (in order) and the same output path.
The initial opaque browser tab IDs stay in the private output. Only URLs of
uniquely identified new task-owned tabs are inspected. No default association,
profile settings, preexisting tabs, or email contents are accessed or changed.
"""

import argparse
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import unquote_plus, urlsplit

CHROME = "Google Chrome"
EDGE = "Microsoft Edge"
DOCS = "https://stingrayexplorer.readthedocs.io/"
RECIPIENT = "qa@example.invalid"
SUBJECT = "Stingray Explorer native handler qualification (unsent)"


def applescript(script):
    return subprocess.check_output(["osascript", "-e", script], text=True).strip()


def tabs(app):
    result = applescript(f'''if application "{app}" is running then
 tell application "{app}" to get id of tabs of every window
else
 return {{}}
end if''')
    assert re.fullmatch(r"[0-9,\s]*", result), "Only opaque numeric tab IDs expected"
    return {int(item) for item in re.findall(r"\d+", result)}


def tab_url(app, identifier):
    return applescript(f'''tell application "{app}"
 repeat with w in every window
  repeat with t in every tab of w
   if (id of t as text) is "{identifier}" then return URL of t
  end repeat
 end repeat
end tell
return ""''')


def close_owned(app, identifier, expected_url):
    # The actual selected tab must still contain the exact approved URL. Only
    # the owned window/tab may be closed, even if the user navigates meanwhile.
    assert '"' not in expected_url and "\n" not in expected_url
    result = applescript(f'''tell application "{app}"
 repeat with w in every window
  repeat with t in every tab of w
   if (id of t as text) is "{identifier}" then
    if URL of t is "{expected_url}" then
     close t
     return "closed"
    end if
    return "changed"
   end if
  end repeat
 end repeat
end tell
return "missing"''')
    assert result == "closed", "Owned tab changed or unavailable; preserve current browser state"
    assert identifier not in tabs(app)


def save(root, name, data):
    (root / name).write_text(json.dumps(data, indent=2), encoding="utf-8")


def load(root, name):
    return json.loads((root / name).read_text(encoding="utf-8"))


def await_new_tab(app, before):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        after = tabs(app)
        assert before <= after, "Preexisting browser tabs changed; stop for ownership review"
        new = after - before
        if len(new) > 1:
            raise AssertionError("Ambiguous browser tab ownership; do not inspect or close unknown tabs")
        if new:
            return next(iter(new))
        time.sleep(0.2)
    raise AssertionError("Actual OS handler did not open a new owned tab")


def await_event(root, phase):
    deadline = time.monotonic() + 30
    stream = root / "electron-evidence.json"
    while time.monotonic() < deadline:
        if stream.is_file():
            try:
                for event in load(root, stream.name)["events"]:
                    if event["phase"] == phase:
                        return event
            except json.JSONDecodeError:
                pass
        time.sleep(0.2)
    raise AssertionError("Actual trusted production IPC dispatch did not resolve")


def baseline(root):
    script = '''ObjC.import("AppKit");
    var w=$.NSWorkspace.sharedWorkspace;
    ["https://stingrayexplorer.readthedocs.io/","mailto:qa@example.invalid"].map(function(s){
      return ObjC.unwrap(w.URLForApplicationToOpenURL($.NSURL.URLWithString(s)).path)
    }).join("\\n")'''
    handlers = subprocess.check_output(["osascript", "-l", "JavaScript", "-e", script], text=True).strip().splitlines()
    assert handlers == ["/Applications/Google Chrome.app", "/Applications/Microsoft Edge.app"], "Use the actual approved OS handlers; never change associations for this test"
    states = {app: applescript(f'application "{app}" is running') == "true" for app in (CHROME, EDGE)}
    before = {app: sorted(tabs(app)) for app in (CHROME, EDGE)}
    assert not before[EDGE], "Preserve existing Edge browser windows; use an approved clean handler window slot"
    save(root, "baseline-handler-state.json", {"handlers": handlers, "running": states})
    save(root, "baseline-tab-ids.json", before)
    print("Actual registered handlers and opaque tab baseline recorded privately")


def https(root):
    event = await_event(root, "real native HTTPS IPC resolved")
    assert event["url"] == DOCS
    before = set(load(root, "baseline-tab-ids.json")[CHROME])
    identifier = await_new_tab(CHROME, before)
    deadline = time.monotonic() + 20
    while True:
        url = tab_url(CHROME, identifier)
        page = urlsplit(url)
        if page.scheme == "https" and page.hostname == "stingrayexplorer.readthedocs.io":
            break
        if time.monotonic() >= deadline:
            raise AssertionError("Approved official docs tab not confirmed; preserve unknown browser state")
        time.sleep(0.2)
    close_owned(CHROME, identifier, url)
    assert before <= tabs(CHROME)
    save(root, "https-browser-observation.json", {"handler": CHROME, "ownedTabId": identifier, "scheme": page.scheme,
        "publicHost": page.hostname, "path": page.path, "approvedDocs": True, "ownedTabClosed": True, "priorTabsPreserved": True})
    (root / "dispatch-mail").touch()
    print("Actual official HTTPS docs opened and only owned tab closed")


def mailto(root):
    event = await_event(root, "real native mailto IPC resolved")
    assert event["recipient"] == RECIPIENT and event["subject"] == SUBJECT
    before = set(load(root, "baseline-tab-ids.json")[EDGE])
    identifier = await_new_tab(EDGE, before)
    url = tab_url(EDGE, identifier)
    page = urlsplit(url)
    decoded = unquote_plus(url)
    record = {"handler": EDGE, "ownedTabId": identifier, "scheme": page.scheme, "publicHost": page.hostname,
        "dummyRecipientInNavigation": RECIPIENT in decoded, "ownedSubjectInNavigation": SUBJECT in decoded,
        "actualDispatch": True, "composerVerified": False}
    # The verified default handler opened a newtab without a mail composer.
    # A future configured compose surface may need an explicit native discard;
    # never inspect mailbox content or automatically send/close an unknown draft.
    if page.scheme == "edge" and page.hostname == "newtab" and not record["dummyRecipientInNavigation"]:
        close_owned(EDGE, identifier, url)
        record["ownedTabClosed"] = True
        record["composerUnavailable"] = True
        save(root, "mailto-observation.json", record)
        (root / "finished").touch()
        print("Actual mailto dispatch opened the registered Edge handler; no compose UI was available. Owned newtab closed.")
    else:
        save(root, "mailto-observation.json", record)
        raise AssertionError("New native handler response observed. Verify and discard only the explicitly owned unsent composer manually before signaling finished.")


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("phase", choices=("baseline", "https", "mailto"))
parser.add_argument("output", type=Path)
args = parser.parse_args()
assert args.output.is_dir()
{"baseline": baseline, "https": https, "mailto": mailto}[args.phase](args.output)
