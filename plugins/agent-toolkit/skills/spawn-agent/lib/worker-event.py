#!/usr/bin/env python3
"""Worker-side hook: record question events for the spawning run's watcher.

Wired by the plugin's hooks/hooks.json onto SessionStart and onto PreToolUse and
PostToolUse for AskUserQuestion. Installed for everyone who enables the plugin,
so it scopes itself: unless the launch line set AGENT_TOOLKIT_EVENTS, it reads
nothing and exits 0 at once. Only spawn-agent's launch lines set it, so a
session the user started by hand never writes a byte.

When set, it appends one JSON line to $AGENT_TOOLKIT_EVENTS/<session_id>.jsonl:

    {"t": <epoch s>, "ev": "pre"|"post"|"start", "id": <tool_use_id>,
     "q": [{"question", "header"}...], "source": <SessionStart source>}

Why it exists: the watcher otherwise learns about a question only by sampling
the registry every poll. A wait that opens and is re-written inside one poll, or
a registry write that lands late, costs an ASK (#40) or delivers one stale (#39).
PreToolUse fires about 10 ms before the registry's `waiting` (measured
2026-12-07), carries the same tool_use_id the transcript records, and
PostToolUse fires as the answer lands. So one line per question, keyed by id, is
an event the watcher cannot sample past.

What it never records: the options, the answer (`tool_response`), or anything
from any other tool. The question text is redacted by the watcher before it is
printed, the same as text read from the transcript.

It never blocks the worker. Every failure is swallowed and the exit is 0, with
no output, because a hook that errors or prints puts noise in front of a session
that is doing someone else's work.
"""
import json
import os
import re
import stat
import sys
import time


def main():
    root = os.environ.get("AGENT_TOOLKIT_EVENTS", "")
    if not root:
        return
    payload = json.loads(sys.stdin.read() or "{}")
    sid = str(payload.get("session_id") or "")
    if not re.fullmatch(r"[0-9A-Fa-f-]{8,64}", sid):
        return
    event = payload.get("hook_event_name")
    line = {"t": time.time()}
    if event == "SessionStart":
        line.update(ev="start", source=str(payload.get("source") or ""))
    elif event in ("PreToolUse", "PostToolUse") and payload.get("tool_name") == "AskUserQuestion":
        tid = str(payload.get("tool_use_id") or "")
        if not tid:
            return
        line.update(ev="pre" if event == "PreToolUse" else "post", id=tid)
        if event == "PreToolUse":
            qs = (payload.get("tool_input") or {}).get("questions") or []
            line["q"] = [
                {"question": str(q.get("question") or "")[:500], "header": str(q.get("header") or "")[:60]}
                for q in qs[:8]
                if isinstance(q, dict)
            ]
    else:
        return
    # The directory is the run's, beside its ledger; create the leaf only. A
    # missing parent means the ledger's directory is gone, i.e. the run ended.
    try:
        os.mkdir(root, 0o700)
    except FileExistsError:
        pass
    # Never write into a directory someone else prepared. Where the ledger
    # directory is shared (Linux, TMPDIR unset: /tmp/spawn-agent), another user
    # could create <slot>.events first, or a symlink by that name. The file
    # would still be 0600, but they could fill or remove it. So: a real
    # directory, owned by us, or nothing.
    st = os.lstat(root)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        return
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(os.path.join(root, sid.lower() + ".jsonl"), flags, 0o600)
    try:
        os.write(fd, (json.dumps(line) + "\n").encode())
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
