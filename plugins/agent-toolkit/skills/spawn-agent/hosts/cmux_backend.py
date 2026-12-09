#!/usr/bin/env python3
"""cmux backend for lib/atk.py: the commands hosts/cmux.md documents, as functions.

Nothing here decides anything. The guards, the ledger and ownership live in atk.py,
and every command below is a transcription of a block in cmux.md, so the two can be
read side by side. Not a CLI of its own.
"""
import json
import os
import re
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SURF = os.path.join(HERE, "cmux-surface.py")
NAME = "cmux"


class HostError(Exception):
    pass


def _run(args, input=None):
    return subprocess.run(args, capture_output=True, text=True, input=input)


def caller_slot():
    return os.environ.get("CMUX_SURFACE_ID", "")


def workspace():
    ws = os.environ.get("CMUX_WORKSPACE_ID", "")
    if not ws:
        raise HostError("no CMUX_WORKSPACE_ID; not in a cmux terminal")
    return ws


def resolve(locator, field):
    """cmux-surface.py: empty string once the surface is gone."""
    if not locator:
        return ""
    p = _run([sys.executable, SURF, locator, field])
    return p.stdout.strip() if p.returncode == 0 else ""


def is_mine(l1):
    return bool(l1) and l1.upper() == caller_slot().upper()


def name_taken(name):
    return False  # cmux keeps no agent namespace of its own; peer.py covers Claude's


def place(rows, repo, name, env=()):  # env rides on the typed line (launch_line)
    """One split per run: reuse a live pane this run already owns (newest row first),
    else split once, anchored on the caller. Returns (l1 surface uuid, l2 pane uuid)."""
    ws = workspace()
    p = _run(["cmux", "--json", "--id-format", "both", "list-panes", "--workspace", ws])
    if p.returncode != 0:
        raise HostError("cmux list-panes failed: " + (p.stderr or p.stdout).strip())
    live = {x["id"]: x["ref"] for x in json.loads(p.stdout).get("panes", [])}
    pane = ""
    seen = set()
    for r in reversed(rows):
        if len(r) >= 7 and r[6] == NAME and r[2] and r[2] not in seen:
            seen.add(r[2])
            if r[2] in live:
                pane = live[r[2]]
                break
    if pane:
        p = _run(["cmux", "new-surface", "--workspace", ws, "--pane", pane, "--type", "terminal",
                  "--focus", "false"])
    else:
        p = _run(["cmux", "new-split", "right", "--workspace", ws, "--surface", caller_slot(),
                  "--focus", "false"])
    m = re.search(r"surface:[0-9]+", p.stdout or "")
    if not m:
        raise HostError("no surface came back: " + (p.stderr or p.stdout).strip())
    l1 = resolve(m.group(0), "id")
    l2 = resolve(l1, "pane_id")
    if not l1 or not l2:
        raise HostError("the new surface did not resolve")
    if is_mine(l1):
        raise HostError("that is MY surface; not launching into it")
    return l1, l2


def launch(l1, repo, name, sid, extra, env):
    """Type the launch line into the worker's shell. `env` goes in front of claude, so
    the variables reach it and its hooks without touching the surface's shell."""
    ref = resolve(l1, "ref")
    if not ref:
        raise HostError("surface gone before launch")
    line = launch_line(repo, name, sid, extra, env)
    p = _run(["cmux", "send", "--workspace", workspace(), "--surface", ref, line])
    if p.returncode != 0:
        raise HostError("cmux send failed: " + (p.stderr or p.stdout).strip())


def launch_line(repo, name, sid, extra, env):
    """cmux.md's launch line, with every value shlex-quoted rather than spliced
    between double quotes: it is typed into a shell, and a value is never allowed to
    become syntax there. atk.py also refuses unsafe paths, so this is the second
    layer, not the only one. Token for token the same as the host file's line."""
    q = shlex.quote
    pre = "".join("%s=%s " % (k, q(v)) for k, v in env)
    tail = "".join(" " + q(a) for a in extra)
    return "cd %s && %sclaude -n %s --session-id %s%s\n" % (q(repo), pre, q(name), q(sid), tail)


def remote_control_args(name):
    return ["--remote-control", name]


def alive(l1):
    return bool(resolve(l1, "ref"))


def tty(l1):
    return resolve(l1, "tty")


def send_key_args(ref, key, force):
    """cmux refuses a key to a surface with an open dialog, and --force overrides
    that -- and also types over a draft in the input box. So --force only when the
    caller has proven a dialog is what it is answering (cmux.md, Keystrokes)."""
    return ["cmux", "send-key"] + (["--force"] if force else []) + ["--workspace", workspace(),
                                                                     "--surface", ref, key]


def send_key(l1, key, force=False):
    ref = resolve(l1, "ref")
    if not ref:
        raise HostError("surface gone")
    p = _run(send_key_args(ref, key, force))
    if p.returncode != 0:
        raise HostError("send-key failed: " + (p.stderr or p.stdout).strip())


def screen(l1):
    ref = resolve(l1, "ref")
    if not ref:
        raise HostError("surface gone")
    p = _run(["cmux", "read-screen", "--workspace", workspace(), "--surface", ref])
    if p.returncode != 0:
        raise HostError("read-screen failed: " + (p.stderr or p.stdout).strip())
    return p.stdout


def close(l1, still_ours):
    """Close the surface. `--force` only while still_ours() proves the live process
    in that tab is our worker -- the same rule as cmux.md section 7."""
    ref = resolve(l1, "ref")
    if not ref:
        return "already gone"
    if is_mine(l1):
        raise HostError("that is MY surface; not closing it")
    ws = workspace()
    p = _run(["cmux", "close-surface", "--workspace", ws, "--surface", ref])
    if p.returncode == 0:
        return p.stdout.strip()
    out = (p.stderr or "") + (p.stdout or "")
    if "confirmation_required" not in out:
        raise HostError("close failed: " + out.strip())
    if not still_ours():
        raise HostError("the tab runs something that is not our worker; leaving it: " + out.strip())
    p = _run(["cmux", "close-surface", "--workspace", ws, "--surface", ref, "--force"])
    if p.returncode != 0:
        raise HostError("forced close failed: " + (p.stderr or p.stdout).strip())
    return p.stdout.strip()
