#!/usr/bin/env python3
"""herdr backend for lib/atk.py: the commands hosts/herdr.md documents, as functions.

Nothing here decides anything; see cmux_backend.py. Verified live on herdr 0.8.0
(2026-12-09, #43): spawn, ready, an AskUserQuestion answered through `answer`, and
close, with and without --config-dir.
"""
import json
import os
import subprocess
import time

NAME = "herdr"


class HostError(Exception):
    pass


def _run(args):
    return subprocess.run(args, capture_output=True, text=True)


def _json(p):
    try:
        return json.loads(p.stdout or "{}")
    except ValueError:
        return {}


def _error_code(p):
    """herdr 0.8.0 writes its error JSON to stderr, not stdout; read either."""
    for text in (p.stderr, p.stdout):
        try:
            code = ((json.loads(text or "{}").get("error")) or {}).get("code", "")
        except (ValueError, AttributeError):
            continue
        if code:
            return code
    return ""


def caller_pane():
    return os.environ.get("HERDR_PANE_ID", "")


def caller_slot():
    return caller_pane().replace(":", "-")


def workspace():
    ws = os.environ.get("HERDR_WORKSPACE_ID", "")
    if not ws:
        raise HostError("no HERDR_WORKSPACE_ID; not in a herdr pane")
    return ws


def is_mine(l1):
    return bool(l1) and l1 == caller_pane()


def name_taken(name):
    """herdr's own agent namespace covers 21 kinds; peer.py sees only claude."""
    return _run(["herdr", "agent", "get", name]).returncode == 0


def place_args(repo, name, env=()):
    """`herdr agent start` builds claude's argv itself and passes no environment, but
    the claude it starts inherits the pane shell's, and `tab create --env` sets that
    (measured 2026-12-09, #43). So the worker's variables ride on the tab, and
    CLAUDE_CONFIG_DIR is in claude's environment before it starts."""
    args = ["herdr", "tab", "create", "--workspace", workspace(), "--cwd", repo, "--label", name, "--no-focus"]
    for k, v in env:
        args += ["--env", "%s=%s" % (k, v)]
    return args


def place(rows, repo, name, env=()):
    """A tab per worker: --no-focus does not steal focus, and --cwd is the launch
    directory (herdr.md section 3). Returns (l1 pane id, l2 terminal id)."""
    p = _run(place_args(repo, name, env))
    root = (_json(p).get("result") or {}).get("root_pane") or {}
    l1, l2 = root.get("pane_id", ""), root.get("terminal_id", "")
    if p.returncode != 0 or not l1 or not l2:
        raise HostError("herdr tab create failed: " + (p.stderr or p.stdout).strip())
    if is_mine(l1):
        raise HostError("that is MY pane; not launching into it")
    return l1, l2


# A tab's shell takes a moment to reach its prompt, and until it does `agent start`
# refuses with agent_pane_busy and starts nothing. The first live run hit exactly
# that, calling agent start straight after tab create (2026-12-09, #43). That refusal
# is the only one retried, and only until START_WAIT runs out.
START_WAIT = 15.0


def launch(l1, repo, name, sid, extra, env):
    """`env` is already in the pane: place() put it on the tab."""
    args = ["herdr", "agent", "start", name, "--kind", "claude", "--pane", l1, "--"] + launch_args(name, sid, extra, env)
    deadline = time.monotonic() + START_WAIT
    while True:
        p = _run(args)
        if p.returncode == 0 or time.monotonic() >= deadline:
            break
        if _error_code(p) != "agent_pane_busy":
            break
        time.sleep(0.25)
    if p.returncode != 0:
        raise HostError("herdr agent start failed: " + (p.stderr or p.stdout).strip())


def launch_args(name, sid, extra, env=()):
    return ["-n", name, "--session-id", sid] + list(extra)


def remote_control_args(name):
    return ["--remote-control", name]


def alive(l1):
    return bool(l1) and _run(["herdr", "pane", "get", l1]).returncode == 0


def tty(l1):
    """The pane's shell pid, then its controlling tty (herdr.md section 5): PaneInfo
    carries no tty of its own."""
    p = _run(["herdr", "pane", "process-info", "--pane", l1])
    pid = ((_json(p).get("result") or {}).get("process_info") or {}).get("shell_pid")
    if not pid:
        return ""
    q = _run(["ps", "-o", "tty=", "-p", str(pid)])
    t = q.stdout.strip()
    return "" if t in ("", "??") else t


def send_key(l1, key, force=False):  # herdr has no refusal to override
    p = _run(["herdr", "pane", "send-keys", l1, key])
    if p.returncode != 0:
        raise HostError("send-keys failed: " + (p.stderr or p.stdout).strip())


def screen(l1):
    # `visible` answers while the worker is working; recent-unwrapped errors then.
    p = _run(["herdr", "pane", "read", l1, "--source", "visible"])
    if p.returncode != 0:
        raise HostError("pane read failed: " + (p.stderr or p.stdout).strip())
    return p.stdout


def panes_in_tab(tab):
    """Pane ids in a tab, from `pane list`; None when the answer cannot be read.
    Tolerates the list being under result.panes or result itself, each entry a
    PaneInfo (or wrapping one under "pane")."""
    p = _run(["herdr", "pane", "list", "--workspace", workspace()])
    if p.returncode != 0:
        return None
    res = _json(p).get("result")
    items = res.get("panes") if isinstance(res, dict) else res
    if not isinstance(items, list):
        return None
    out = []
    for it in items:
        info = it.get("pane", it) if isinstance(it, dict) else {}
        if not isinstance(info, dict) or "pane_id" not in info or "tab_id" not in info:
            return None
        if info["tab_id"] == tab:
            out.append(info["pane_id"])
    return out


def close(l1, still_ours):
    """Close the worker's tab only when its pane is the only one in it -- the tidy
    default herdr.md gives for the worker's own tab. Anything else in that tab may
    be the user's, so then (or when the tab's panes cannot be counted) close only
    the worker's pane (#45 review, 6)."""
    p = _run(["herdr", "pane", "get", l1])
    if p.returncode != 0:
        return "already gone"
    if is_mine(l1):
        raise HostError("that is MY pane; not closing it")
    tab = (((_json(p).get("result") or {}).get("pane")) or {}).get("tab_id", "")
    if tab and panes_in_tab(tab) == [l1]:
        q = _run(["herdr", "tab", "close", tab])
    else:
        q = _run(["herdr", "pane", "close", l1])
    if q.returncode != 0:
        raise HostError("close failed: " + (q.stderr or q.stdout).strip())
    return q.stdout.strip()
