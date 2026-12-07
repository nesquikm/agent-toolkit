#!/usr/bin/env python3
"""atk -- spawn-agent's steps as one CLI: spawn, ready, key, answer, close.

    atk.py spawn  NAME REPO [--root DIR] [--config-dir DIR]
                            [--permission-mode manual] [--remote-control] [--dry-run]
    atk.py ready  NAME [--timeout 45]
    atk.py key    NAME KEY [--wait 8] [--lines 16]
    atk.py answer NAME --question RE --row RE [--key enter]
    atk.py close  NAME [--busy-ok]

SKILL.md stays the source of truth. Every step here is a step SKILL.md and the host
file already describe -- the setup block's ledger and owner checks, the row written
before the launch, readiness through owned.py, the occupant check before any key
or close -- run in order so a caller does not paste them by hand. The host is the
section-0 precedence (HERDR_ENV=1 beats a set CMUX_SURFACE_ID); the commands come
from hosts/<host>_backend.py.

Exit codes: 0 ok; 1 refused or stopped (a guard, a foreign ledger, a slot that is
not ours, owned.py or occupant.py saying stop); 2 usage; 3 `ready` timed out.

close (B15): the worker and the descendants it can still be PROVEN to own -- its
live process tree walked just before the close, each pid re-checked against its
start time -- and nothing else. Processes that escaped the tree (reparented to pid
1) are listed as `ORPHAN?` lines for a human and never signalled.
"""
import argparse
import glob
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import uuid

LIB = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(LIB)
sys.path.insert(0, os.path.join(SKILL, "hosts"))

OWNED = os.path.join(LIB, "owned.py")
OCCUPANT = os.path.join(LIB, "occupant.py")
PEER = os.path.join(LIB, "peer.py")
ME = os.path.join(LIB, "me.py")

# herdr's agent-name rule, applied on both hosts: the name is typed unquoted into
# cmux's launch line, so it must be shell-inert, and one rule keeps a ledger valid
# on either host.
NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
# A path goes inside double quotes in cmux's typed line; refuse what would end or
# expand them rather than trying to escape for a shell we do not run.
UNSAFE_PATH = re.compile(r'["$`\\\n\r]')


class Refuse(Exception):
    pass


def say(msg):
    print(msg, file=sys.stderr)


# --- host ---------------------------------------------------------------------
def host():
    if os.environ.get("HERDR_ENV") == "1":
        import herdr_backend as b
    elif os.environ.get("CMUX_SURFACE_ID"):
        import cmux_backend as b
    else:
        raise Refuse("not in a supported terminal (need HERDR_ENV=1 or CMUX_SURFACE_ID)")
    if not b.caller_slot():
        raise Refuse("no caller slot")
    return b


def ledger_path(b):
    return os.path.join(os.environ.get("TMPDIR") or "/tmp", "spawn-agent", b.caller_slot() + ".tsv")


def owner_path(ledger):
    return os.path.splitext(ledger)[0] + ".owner"


def events_path(ledger):
    return os.path.splitext(ledger)[0] + ".events"


def read_rows(ledger):
    try:
        with open(ledger) as fh:
            return [l.rstrip("\n").split("\t") for l in fh if l.strip()]
    except FileNotFoundError:
        return []


def write_rows(ledger, rows):
    tmp = ledger + ".tmp.%d" % os.getpid()
    with open(tmp, "w") as fh:
        fh.write("".join("\t".join(r) + "\n" for r in rows))
    os.replace(tmp, ledger)


def row_for(ledger, name):
    rows = [r for r in read_rows(ledger) if r and r[0] == name]
    if not rows:
        raise Refuse("no row named %s in %s" % (name, ledger))
    return rows[-1]


def run(args):
    return subprocess.run(args, capture_output=True, text=True)


# --- guards -------------------------------------------------------------------
def real(p):
    return os.path.realpath(os.path.expanduser(p))


def swept_profiles():
    """The profiles peer.py, owned.py, me.py and the watcher look in. A worker whose
    registry record lands anywhere else is a worker no lookup can find."""
    out = [d for d in (os.environ.get("CLAUDE_CONFIG_DIR") or "").split(":") if d]
    out.append(os.path.expanduser("~/.claude"))
    out.extend(glob.glob(os.path.expanduser("~/.claude-*")))
    return {real(d) for d in out}


def check_spawn_args(a, b):
    if not NAME_RE.fullmatch(a.name or ""):
        raise Refuse("bad name %r: want [a-z][a-z0-9_-]{0,31}" % a.name)
    repo = a.repo or ""
    if not repo or UNSAFE_PATH.search(repo):
        raise Refuse("bad REPO %r" % repo)
    if not os.path.exists(os.path.join(repo, ".git")):
        raise Refuse("REPO is not a git checkout: %r" % repo)
    repo = real(repo)
    if a.root:
        root = real(a.root)
        if not (repo == root or repo.startswith(root.rstrip("/") + "/")):
            raise Refuse("REPO %s is outside --root %s" % (repo, root))
    cfg = None
    if a.config_dir:
        if UNSAFE_PATH.search(a.config_dir):
            raise Refuse("bad --config-dir %r" % a.config_dir)
        cfg = real(a.config_dir)
        if not os.path.isdir(cfg):
            raise Refuse("--config-dir %s does not exist" % cfg)
        if cfg not in swept_profiles():
            raise Refuse("--config-dir %s is not a profile the registry lookups sweep "
                         "(~/.claude, ~/.claude-*, or CLAUDE_CONFIG_DIR); nothing could find the worker" % cfg)
        if b.NAME == "herdr":
            raise Refuse("--config-dir is not supported on herdr yet: `herdr agent start` passes no "
                         "environment, and CLAUDE_CONFIG_DIR must be set before claude starts (#43)")
    return repo, cfg


def claim_ledger(ledger, write):
    """The setup block, in order: refuse a foreign-format ledger, refuse rows with no
    sidecar, refuse another run's sidecar unless it holds no rows, then stamp ours."""
    os.makedirs(os.path.dirname(ledger), exist_ok=True)
    rows = read_rows(ledger)
    for i, r in enumerate(rows, 1):
        if len(r) != 7 or not r[6]:
            raise Refuse("stale/foreign ledger at %s (line %d: %d columns, host=[%s]) -- move it aside"
                         % (ledger, i, len(r), r[6] if len(r) >= 7 else ""))
    owner = owner_path(ledger)
    try:
        held = open(owner).read().strip()
    except FileNotFoundError:
        held = ""
    if not held and rows:
        raise Refuse("%s has rows but no %s -- move the ledger aside" % (ledger, owner))
    p = run([sys.executable, ME, "sessionId"])
    mine = p.stdout.strip()
    if p.returncode != 0 or not mine:
        raise Refuse("cannot identify myself; not spawning")
    if held and held != mine:
        if rows:
            raise Refuse("ledger %s belongs to another run (%s); move it aside" % (ledger, held))
        if write:
            open(ledger, "w").close()
    if write:
        if not os.path.exists(ledger):
            open(ledger, "w").close()
        with open(owner, "w") as fh:
            fh.write(mine)
    return rows


def occupant_ok(b, ledger, name, l1):
    """Before any key, screen read or close: who is in the slot? 0 is the only pass."""
    if b.is_mine(l1):
        raise Refuse("%s's locator is MY slot" % name)
    t = b.tty(l1)
    if not t:
        raise Refuse("no tty behind %s's slot -- not touching it" % name)
    p = run([sys.executable, OCCUPANT, t, ledger, name])
    if p.returncode != 0:
        raise Refuse("occupant check refused %s (exit %d): %s" % (name, p.returncode, (p.stderr or p.stdout).strip()))


def owned(ledger, name, field=None):
    p = run([sys.executable, OWNED, ledger, name] + ([field] if field else []))
    return p.returncode, p.stdout.strip(), p.stderr.strip()


# --- spawn --------------------------------------------------------------------
def cmd_spawn(a):
    b = host()
    repo, cfg = check_spawn_args(a, b)
    ledger = ledger_path(b)
    rows = claim_ledger(ledger, write=not a.dry_run)
    if run([sys.executable, PEER, a.name, "name"]).returncode == 0:
        raise Refuse("a live session is already named %s" % a.name)
    if b.name_taken(a.name):
        raise Refuse("a live %s agent is already named %s" % (b.NAME, a.name))
    if any(r[0] == a.name for r in rows):
        raise Refuse("this run's ledger already has a row named %s" % a.name)
    sid = str(uuid.uuid4())
    env = [("AGENT_TOOLKIT_EVENTS", events_path(ledger))]
    if cfg:
        env.append(("CLAUDE_CONFIG_DIR", cfg))
    extra = []
    if a.permission_mode:
        extra += ["--permission-mode", a.permission_mode]
    if a.remote_control:
        extra += b.remote_control_args(a.name)
    if a.dry_run:
        if b.NAME == "cmux":
            print(b.launch_line(repo, a.name, sid, extra, env), end="")
        else:
            print(shlex.join(["herdr", "agent", "start", a.name, "--kind", "claude", "--pane", "<l1>", "--"]
                             + b.launch_args(a.name, sid, extra, env)))
        return 0
    l1, l2 = b.place(rows, repo, a.name)
    # The row is on disk before anything is launched, so a crash between here and
    # readiness still leaves a slot this run can find and close.
    with open(ledger, "a") as fh:
        fh.write("\t".join([a.name, l1, l2, "spawned", sid, "-", b.NAME]) + "\n")
    b.launch(l1, repo, a.name, sid, extra, env)
    print("%s %s %s" % (a.name, l1, sid))
    return 0


# --- ready --------------------------------------------------------------------
def cmd_ready(a):
    b = host()
    ledger = ledger_path(b)
    row_for(ledger, a.name)
    end = time.monotonic() + a.timeout
    while True:
        rc, addr, err = owned(ledger, a.name)
        if rc == 0:
            break
        if rc != 1:  # 2 is a wrong call, 3+ a stop: neither improves by waiting
            raise Refuse("owned.py exit %d for %s: %s" % (rc, a.name, err))
        if time.monotonic() >= end:
            print("%s NOT REGISTERED after %ds" % (a.name, a.timeout))
            return 3
        time.sleep(1)
    _, pid, _ = owned(ledger, a.name, "pid")
    _, cwd, _ = owned(ledger, a.name, "cwd")
    rows = read_rows(ledger)
    for r in rows:
        if r[0] == a.name and len(r) >= 6:
            r[5] = pid
    write_rows(ledger, rows)
    print("%s pid=%s %s cwd=%s" % (a.name, pid, addr, cwd))
    return 0


# --- key / answer ---------------------------------------------------------------
def cmd_key(a):
    b = host()
    ledger = ledger_path(b)
    l1 = row_for(ledger, a.name)[1]
    occupant_ok(b, ledger, a.name, l1)
    b.send_key(l1, a.key)
    time.sleep(a.wait)
    print("\n".join(b.screen(l1).splitlines()[-a.lines:]))
    return 0


def cmd_answer(a):
    b = host()
    ledger = ledger_path(b)
    l1 = row_for(ledger, a.name)[1]
    occupant_ok(b, ledger, a.name, l1)
    scr = b.screen(l1)
    if not re.search(a.question, scr):
        raise Refuse("question not on screen: %r" % a.question)
    if not re.search(r"❯ " + a.row, scr):
        hl = [l for l in scr.splitlines() if "❯" in l]
        raise Refuse("row not highlighted: %r; highlighted: %s" % (a.row, hl))
    b.send_key(l1, a.key)
    print("answered %s with %s" % (a.name, a.key))
    return 0


# --- close (B15) ----------------------------------------------------------------
def ps_table():
    """{pid: (ppid, uid, start, command)} for every process. `lstart` is the start
    time to the second; with the pid it is what proves a pid was not reused."""
    p = run(["ps", "-A", "-ww", "-o", "pid=,ppid=,uid=,lstart=,command="])
    out = {}
    for line in p.stdout.splitlines():
        f = line.split(None, 8)
        if len(f) < 8:
            continue
        try:
            out[int(f[0])] = (int(f[1]), int(f[2]), " ".join(f[3:8]), f[8] if len(f) > 8 else "")
        except ValueError:
            continue
    return out


def start_epoch(lstart):
    try:
        return time.mktime(time.strptime(lstart, "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return None


def snapshot_tree(root, table=None):
    """The root and every live descendant, as {pid: start}. Walked from the table,
    so only processes still parented inside the tree count."""
    table = table if table is not None else ps_table()
    if root not in table:
        return {}
    kids = {}
    for pid, (ppid, _, _, _) in table.items():
        kids.setdefault(ppid, []).append(pid)
    out, todo = {}, [root]
    while todo:
        pid = todo.pop()
        if pid in out or pid not in table:
            continue
        out[pid] = table[pid][2]
        todo.extend(kids.get(pid, ()))
    return out


def reap(snap, grace=2.0):
    """Signal each snapshotted pid that is alive with its start time unchanged, ours,
    and never pid 1 or this process. Returns (killed, skipped-as-reused)."""
    me, uid = os.getpid(), os.getuid()

    def provable():
        t = ps_table()
        return {p for p, s in snap.items()
                if p > 1 and p != me and p in t and t[p][2] == s and t[p][1] == uid}

    t0 = ps_table()
    hit = provable()
    reused = {p for p in snap if p in t0 and t0[p][2] != snap[p]}
    for p in hit:
        try:
            os.kill(p, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and provable() & hit:
        time.sleep(0.1)
    for p in provable() & hit:
        try:
            os.kill(p, signal.SIGKILL)
        except OSError:
            pass
    return sorted(hit), sorted(reused)


# A same-uid process under launchd is also every app the user opened since the
# worker started. Those are not orphans of anything; leave them out of the report.
SYSTEMISH = ("/System/", "/usr/libexec/", "/usr/sbin/", "/Library/Apple/")


def orphans(since, exclude=(), table=None, cap=20):
    """Report only: same-uid processes reparented to pid 1 that started at or after
    the worker did. Never signalled -- close cannot prove they were the worker's."""
    table = table if table is not None else ps_table()
    uid, out = os.getuid(), []
    for pid, (ppid, puid, start, cmd) in sorted(table.items()):
        if ppid != 1 or puid != uid or pid in exclude:
            continue
        t = start_epoch(start)
        if t is None or since is None or t < since:
            continue
        if cmd.startswith(SYSTEMISH) or ".app/Contents/" in cmd:
            continue
        out.append("ORPHAN? %d %s %s" % (pid, start, cmd[:160]))
    if len(out) > cap:
        out = out[:cap] + ["ORPHAN? ... %d more" % (len(out) - cap)]
    return out


def cmd_close(a):
    b = host()
    ledger = ledger_path(b)
    row = row_for(ledger, a.name)
    l1 = row[1]
    if len(row) >= 7 and row[6] != b.NAME:
        raise Refuse("%s's row is tagged %s, not %s -- close it from that host's file" % (a.name, row[6], b.NAME))
    rc, status, err = owned(ledger, a.name, "status")
    if rc >= 2:
        raise Refuse("owned.py exit %d for %s: %s" % (rc, a.name, err))
    if rc == 0 and status != "idle" and not a.busy_ok:
        raise Refuse("%s is '%s', not idle (pass --busy-ok to close it anyway)" % (a.name, status))
    snap, since = {}, None
    if b.alive(l1):
        occupant_ok(b, ledger, a.name, l1)
        if rc == 0:
            _, pid, _ = owned(ledger, a.name, "pid")
            table = ps_table()
            if pid.isdigit() and int(pid) in table:
                snap = snapshot_tree(int(pid), table)
                since = start_epoch(table[int(pid)][2])
        b.close(l1, lambda: owned(ledger, a.name)[0] == 0)
        for _ in range(10):
            if not b.alive(l1):
                break
            time.sleep(0.5)
        if b.alive(l1):
            raise Refuse("%s's slot is still open" % a.name)
    killed, reused = reap(snap) if snap else ([], [])
    write_rows(ledger, [r for r in read_rows(ledger) if r[0] != a.name])
    left = " ".join(r[0] for r in read_rows(ledger))
    print("closed %s; signalled %d proven descendant(s)%s; left: %s"
          % (a.name, len(killed), (", skipped %d reused pid(s)" % len(reused)) if reused else "", left))
    for line in orphans(since, exclude=set(snap)):
        print(line)
    return 0


# --- main ---------------------------------------------------------------------
def parse(argv):
    ap = argparse.ArgumentParser(prog="atk.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("spawn")
    s.add_argument("name")
    s.add_argument("repo")
    s.add_argument("--root")
    s.add_argument("--config-dir")
    s.add_argument("--permission-mode", choices=["manual"])
    s.add_argument("--remote-control", action="store_true")
    s.add_argument("--dry-run", action="store_true", help="run the guards, print the launch, change nothing")
    s = sub.add_parser("ready")
    s.add_argument("name")
    s.add_argument("--timeout", type=int, default=45)
    s = sub.add_parser("key")
    s.add_argument("name")
    s.add_argument("key")
    s.add_argument("--wait", type=float, default=8)
    s.add_argument("--lines", type=int, default=16)
    s = sub.add_parser("answer")
    s.add_argument("name")
    s.add_argument("--question", required=True)
    s.add_argument("--row", required=True)
    s.add_argument("--key", default="enter")
    s = sub.add_parser("close")
    s.add_argument("name")
    s.add_argument("--busy-ok", action="store_true")
    return ap.parse_args(argv)


def main(argv=None):
    a = parse(sys.argv[1:] if argv is None else argv)
    try:
        return {"spawn": cmd_spawn, "ready": cmd_ready, "key": cmd_key,
                "answer": cmd_answer, "close": cmd_close}[a.cmd](a)
    except Refuse as e:
        say("atk %s: %s" % (a.cmd, e))
        return 1
    except Exception as e:  # a backend HostError, or anything unforeseen: a stop, loudly
        say("atk %s: %s: %s" % (a.cmd, type(e).__name__, e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
