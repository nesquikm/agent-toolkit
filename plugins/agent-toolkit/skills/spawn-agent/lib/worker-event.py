#!/usr/bin/env python3
"""Worker-side hook: record question and failed-send events for the spawning
run's watcher, and turn a send to a dead socket into the live address.

Wired by the plugin's hooks/hooks.json onto SessionStart; onto PreToolUse and
PostToolUse for AskUserQuestion; and onto PreToolUse, PostToolUse and
PostToolUseFailure for SendMessage. Installed for everyone who enables the
plugin, so it scopes itself: unless the launch line set AGENT_TOOLKIT_EVENTS, it
reads nothing and exits 0 at once. Only spawn-agent's launch lines set it, so a
session the user started by hand never writes a byte and is never denied.

When set, it appends one JSON line to $AGENT_TOOLKIT_EVENTS/<session_id>.jsonl:

    {"t": <epoch s>, "ev": "pre"|"post"|"start", "id": <tool_use_id>,
     "q": [{"question", "header"}...], "source": <SessionStart source>}
    {"t": <epoch s>, "ev": "sendfail", "id": <tool_use_id>, "to": <target>,
     "why": <first 160 chars of the failure>}
    {"t": <epoch s>, "ev": "sent", "id": <tool_use_id>, "to": <target>}

Why the questions: the watcher otherwise learns about a question only by
sampling the registry every poll. A wait that opens and is re-written inside one
poll, or a registry write that lands late, costs an ASK (#40) or delivers one
stale (#39). PreToolUse fires about 10 ms before the registry's `waiting`
(measured 2026-12-07), carries the same tool_use_id the transcript records, and
PostToolUse fires as the answer lands. So one line per question, keyed by id, is
an event the watcher cannot sample past.

Why the failed sends: 2026-12-15..17, three times, a supervisor restarted (same
session id, new pid, new socket), its workers sent to the dead socket, every send
failed, and each worker asked its question in its own tab and went idle. Nothing
outside the worker knew. A worker cannot be relied on to report that it cannot
report, so the hook does: one `sendfail` line, which the watcher prints as
SENDFAIL. And at PreToolUse, a `uds:` target with no live session behind it is
DENIED with the supervisor's live address in the reason (peer.supervisor), so a
worker holding an old address is corrected before the send rather than told to
go guess with ListAgents. That deny is the only output this hook ever makes, and
it is never an allow: the SendMessage guard's rule holds. The guard and this
hook never both decide on one call -- see _guard().

What it never records: the options, the answer, a message body, or anything
from any other tool. Question and failure text is redacted by the watcher before
it is printed, the same as text read from the transcript.

It never blocks the worker otherwise. Every failure is swallowed and the exit is
0, with no output, because a hook that errors or prints puts noise in front of a
session that is doing someone else's work.
"""
import json
import os
import re
import stat
import sys
import time

LIB = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, LIB)
try:
    import peer  # noqa: E402  (by path, as me.py and owned.py do)
except Exception:  # the hook must never fail loudly; on_send degrades without it
    peer = None


def append(root, sid, line):
    """One JSON line to <root>/<sid>.jsonl -- the only write this hook makes."""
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


def _guard():
    """The SendMessage guard, imported from the plugin's hooks/ directory.

    Imported rather than copied because of one invariant: the guard and this
    hook both decide on a SendMessage, and they must never both decide on one
    call. The guard decides (asks) only when target_record() finds a LIVE
    session behind the target; this hook decides (denies) only when the same
    function says there is none behind a `uds:` socket. One function, so the
    two predicates cannot drift apart into an overlap.
    """
    import importlib.util

    path = os.path.join(LIB, "..", "..", "..", "hooks", "spawn-agent-guard.py")
    spec = importlib.util.spec_from_file_location("spawn_agent_guard", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


STALE = "no live session behind that socket"
WHY = 160
CONNECT_S = 0.5


def socket_dead(path):
    """True only when nothing can be listening at `path`: the file is gone, or a
    connect to it is refused. Anything else -- it accepted, it timed out, some
    other error -- is "maybe alive", and a maybe-alive socket is never denied.

    The registry cannot decide this on its own. "No record in the profiles this
    worker can see" is not "socket gone" (rv-52, should-fix 1): a supervisor whose
    CLAUDE_CONFIG_DIR lies outside ~/.claude* registers where a worker does not
    look, and a torn registry file reads as no record. Denying those would strand
    the very worker this hook exists to rescue, on a send that would have landed.
    So the deny needs both: no record AND a socket that cannot answer. The
    connect is made only on that rare path, and closed at once without a byte.
    """
    import errno
    import socket

    if not os.path.exists(path):
        return True
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(CONNECT_S)
    try:
        s.connect(path)
    except OSError as e:
        return e.errno in (errno.ECONNREFUSED, errno.ENOENT, errno.ENOTSOCK)
    finally:
        s.close()
    return False


def send_failure(payload):
    """The failure text of a finished SendMessage, or None when it was sent.

    Measured on the incident's own transcript (g-be, 2026-12-17 07:31:09Z): a
    send to a dead socket is NOT a tool error. It returns normally, with
    `{"success": false, "message": "Failed to send to uds:...: ENOENT ..."}`, so
    PostToolUse sees it and PostToolUseFailure does not. Both are wired; this
    reads either shape.
    """
    if payload.get("hook_event_name") == "PostToolUseFailure":
        return str(payload.get("error") or "tool error")
    resp = payload.get("tool_response")
    if isinstance(resp, str):
        try:
            resp = json.loads(resp)
        except ValueError:
            return None
    if isinstance(resp, dict) and resp.get("success") is False:
        return str(resp.get("message") or "success: false")
    return None


def on_send(payload, root, sid):
    """SendMessage, Pre and Post. Returns the hook's stdout (a deny), or ''."""
    event = payload.get("hook_event_name")
    to = str((payload.get("tool_input") or {}).get("to") or "")
    line = {"t": time.time(), "ev": "sendfail", "id": str(payload.get("tool_use_id") or ""), "to": to[:200]}
    if event in ("PostToolUse", "PostToolUseFailure"):
        why = send_failure(payload)
        if why is None:
            if event == "PostToolUse":
                # Delivered. Recorded so a re-armed watcher can tell a failure
                # the worker has since recovered from (a later delivery) from
                # one still standing.
                line["ev"] = "sent"
                append(root, sid, line)
            return ""
        line["why"] = why[:WHY]
        append(root, sid, line)
        return ""
    if event != "PreToolUse" or not to.startswith("uds:"):
        return ""
    g = _guard()
    rec, label = g.target_record(to, g.live_sessions())
    if rec is not None or label != STALE:
        return ""  # a live session, or not a peer at all: the guard's business
    if not socket_dead(to[4:]):
        return ""  # something answers there; only the send itself can tell
    # A send that cannot succeed. Record it now -- the watcher prints SENDFAIL
    # within a poll -- and deny it, so the worker gets the live address instead
    # of an ENOENT that tells it to go guess with ListAgents.
    line["why"] = "stale socket: " + STALE
    append(root, sid, line)
    sup, why = peer.supervisor(root) if peer else (None, "lib/peer.py could not be imported")
    if sup is not None:
        live = "uds:" + sup["messagingSocketPath"]
        reason = (
            f"{to} has no live session behind it -- that process exited or restarted. "
            f"The session that spawned you is live at {live}. If this message was for "
            f"it, resend it to {live}, and from now on resolve its address at every "
            f"send with `python3 {os.path.join(LIB, 'me.py')} supervisor` instead of "
            f"reusing an old one. Do not ask your question in your own tab instead: "
            f"nobody is watching it."
        )
    else:
        reason = (
            f"{to} has no live session behind it -- that process exited or restarted. "
            f"Your supervisor's address could not be resolved: {why}"
        )
    return json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    })


def main():
    root = os.environ.get("AGENT_TOOLKIT_EVENTS", "")
    if not root:
        return ""
    payload = json.loads(sys.stdin.read() or "{}")
    sid = str(payload.get("session_id") or "")
    if not re.fullmatch(r"[0-9A-Fa-f-]{8,64}", sid):
        return ""
    event = payload.get("hook_event_name")
    tool = payload.get("tool_name")
    if tool == "SendMessage":
        return on_send(payload, root, sid)
    line = {"t": time.time()}
    if event == "SessionStart":
        line.update(ev="start", source=str(payload.get("source") or ""))
    elif event in ("PreToolUse", "PostToolUse") and tool == "AskUserQuestion":
        tid = str(payload.get("tool_use_id") or "")
        if not tid:
            return ""
        line.update(ev="pre" if event == "PreToolUse" else "post", id=tid)
        if event == "PreToolUse":
            qs = (payload.get("tool_input") or {}).get("questions") or []
            line["q"] = [
                {"question": str(q.get("question") or "")[:500], "header": str(q.get("header") or "")[:60]}
                for q in qs[:8]
                if isinstance(q, dict)
            ]
    else:
        return ""
    append(root, sid, line)
    return ""


if __name__ == "__main__":
    try:
        result = main()
    except Exception:
        result = ""
    if result:
        sys.stdout.write(result)
    sys.exit(0)
