#!/usr/bin/env python3
"""atk -- spawn-agent's steps as one CLI: spawn, ready, key, answer, close.

    atk.py spawn  NAME REPO [--root DIR] [--config-dir DIR]
                            [--permission-mode manual] [--remote-control] [--dry-run]
    atk.py ready  NAME [--timeout 45] [--config-dir DIR]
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
import contextlib
import fcntl
import glob
import json
import os
import re
import shlex
import signal
import stat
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
# Paths are shlex-quoted wherever they are typed into a shell line, and on top of
# that refused outright if they hold anything a shell treats specially -- checked
# on the path as given AND on its realpath, since a symlink can resolve to a name
# the given path does not contain (#45 review, 1). `!` history-expands inside
# double quotes in an interactive shell, which is what cmux types into.
UNSAFE_PATH = re.compile(r'["$`\\\n\r!\']')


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


@contextlib.contextmanager
def ledger_lock(ledger):
    """Serialise every append and every read-modify-write of a ledger. The lock is
    an flock on the ledger's directory, so it needs no file of its own for teardown
    to forget; it is held for milliseconds. Without it, a `spawn` appending in
    parallel with a `ready` rewriting could lose the new row -- a live worker no
    lookup can find (#45 review, 5)."""
    d = os.path.dirname(ledger)
    os.makedirs(d, exist_ok=True)
    fd = os.open(d, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def append_row(ledger, row):
    """Append under the lock, re-checking the name there: two parallel spawns of
    one name both pass the earlier check, and peer.py cannot see either until it
    registers (#45 re-check, c). Returns False, writing nothing, on a duplicate."""
    with ledger_lock(ledger):
        if any(r and r[0] == row[0] for r in read_rows(ledger)):
            return False
        with open(ledger, "a") as fh:
            fh.write("\t".join(row) + "\n")
    return True


def update_rows(ledger, fn):
    """Rewrite the ledger as fn(rows), under the lock, atomically."""
    with ledger_lock(ledger):
        write_rows(ledger, fn(read_rows(ledger)))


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
    if UNSAFE_PATH.search(repo):
        raise Refuse("REPO resolves to an unsafe path %r" % repo)
    if a.root:
        root = real(a.root)
        if not (repo == root or repo.startswith(root.rstrip("/") + "/")):
            raise Refuse("REPO %s is outside --root %s" % (repo, root))
    cfg = check_profile(a.config_dir) if a.config_dir else None
    return repo, cfg


def check_profile(path):
    """A --config-dir, for spawn and for ready alike: safe to type, real, swept."""
    if UNSAFE_PATH.search(path):
        raise Refuse("bad --config-dir %r" % path)
    cfg = real(path)
    if UNSAFE_PATH.search(cfg):
        raise Refuse("--config-dir resolves to an unsafe path %r" % cfg)
    if not os.path.isdir(cfg):
        raise Refuse("--config-dir %s does not exist" % cfg)
    if cfg not in swept_profiles():
        raise Refuse("--config-dir %s is not a profile the registry lookups sweep "
                     "(~/.claude, ~/.claude-*, or CLAUDE_CONFIG_DIR); nothing could find the worker" % cfg)
    return cfg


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
    if UNSAFE_PATH.search(events_path(ledger)):
        raise Refuse("the ledger path is unsafe to type: %r" % ledger)
    with ledger_lock(ledger):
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
            print(shlex.join(b.place_args(repo, a.name, env)))
            print(shlex.join(["herdr", "agent", "start", a.name, "--kind", "claude", "--pane", "<l1>", "--"]
                             + b.launch_args(a.name, sid, extra, env)))
        return 0
    record_profile(ledger, sid, cfg or NO_PROFILE)  # ready checks the worker landed there
    l1, l2 = b.place(rows, repo, a.name, env)
    # The row is on disk before anything is launched, so a crash between here and
    # readiness still leaves a slot this run can find and close.
    if not append_row(ledger, [a.name, l1, l2, "spawned", sid, "-", b.NAME]):
        # Lost the race to a parallel spawn of the same name. The slot just placed
        # holds a bare shell and nothing else: close it (never forced) and refuse.
        try:
            b.close(l1, lambda: False)
        except Exception as e:
            say("atk spawn: could not close the slot just placed (%s): %s" % (l1, e))
        raise Refuse("a parallel spawn wrote a row named %s first" % a.name)
    b.launch(l1, repo, a.name, sid, extra, env)
    print("%s %s %s" % (a.name, l1, sid))
    return 0


# --- ready --------------------------------------------------------------------
def pin_pid(ledger, name, pid):
    """Column 6 holds a pid or `-`, never an empty string: a worker that exited
    between the address lookup and the pid lookup is a refusal (#45 review, 7)."""
    if not pid.isdigit():
        raise Refuse("no pid for %s (it exited during readiness?); row left unpinned" % name)

    def pin(rows):
        for r in rows:
            if r[0] == name and len(r) >= 6:
                r[5] = pid
        return rows

    update_rows(ledger, pin)


def cmd_ready(a):
    b = host()
    ledger = ledger_path(b)
    sid = row_for(ledger, a.name)[4]
    # The profile spawn was asked for, as spawn recorded it; --config-dir overrides.
    want = check_profile(a.config_dir) if a.config_dir else requested_profile(ledger, sid, a.name)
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
    rc, pid, err = owned(ledger, a.name, "pid")
    pin_pid(ledger, a.name, pid if rc == 0 else "")  # before any refusal: close needs it
    if want:
        # The lookups sweep every profile, so a worker that landed in the wrong one
        # still registers. On herdr the profile rides on the tab's --env, and the
        # pane's shell startup files run after that and may set or unset
        # CLAUDE_CONFIG_DIR by directory (measured 2026-12-09, #43).
        got, why = profile_of(pid, sid, want)
        if got != want:
            raise Refuse("%s: %s, not the requested profile %s. Next: `atk.py close %s`, then spawn again "
                         "from a shell whose startup does not override CLAUDE_CONFIG_DIR, or fix that hook"
                         % (a.name, why, want, a.name))
    _, cwd, _ = owned(ledger, a.name, "cwd")
    print("%s pid=%s %s cwd=%s" % (a.name, pid, addr, cwd))
    return 0


NO_PROFILE = "-"


def profile_path(ledger, sid):
    """Where spawn records the profile it was asked for: beside the run's question
    events, so teardown's `rm -rf <slot>.events` takes it too. Nothing else globs
    there; the watcher opens <sid>.jsonl by name."""
    return os.path.join(events_path(ledger), sid.lower() + ".profile")


def record_profile(ledger, sid, cfg):
    """Written for EVERY spawn -- the profile, or NO_PROFILE when none was asked
    for -- and before the slot is placed or the row appended. So a row this version
    spawned always has one, and a missing sidecar marks a row spawned by hand (the
    host files' fences) or by an atk.py from before sidecars existed.

    Written the way worker-event.py writes into the same directory: a directory
    that is ours, mode 0600, never through a symlink. A temp file opened O_EXCL |
    O_NOFOLLOW and renamed over the name, so a planted link is replaced rather than
    followed, and no reader ever sees the file half-written or empty."""
    root = events_path(ledger)
    try:
        os.mkdir(root, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(root)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise Refuse("%s is not a directory of ours; not recording the profile there" % root)
    path = profile_path(ledger, sid)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError as e:
        # Something already sits at our temp name -- a planted symlink, say. Not
        # ours to remove, and nothing to write through.
        raise Refuse("cannot create the profile record's temp file %s (%s); not spawning" % (tmp, e.strerror or e))
    try:
        try:
            os.write(fd, (cfg + "\n").encode())
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise Refuse("cannot write the profile record %s (%s); not spawning" % (path, e.strerror or e))


def requested_profile(ledger, sid, name):
    """The profile to check, or None for no check. NO_PROFILE means none was asked
    for. No file at all is a row from before sidecars, or spawned by hand: passed,
    with a notice. Anything else that is not an absolute path -- empty, garbled,
    unreadable, a symlink -- is refused rather than read as 'no profile'."""
    path = profile_path(ledger, sid)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        say("atk ready: no profile record for %s (spawned by hand, or by an atk.py from before profile "
            "records); its profile is not checked" % name)
        return None
    except OSError as e:
        raise Refuse("cannot read %s's profile record %s (%s); not calling it ready" % (name, path, e))
    try:
        val = os.read(fd, 4096).decode(errors="replace").strip()
    except OSError as e:  # a directory at that name, say
        raise Refuse("cannot read %s's profile record %s (%s); not calling it ready"
                     % (name, path, e.strerror or e))
    finally:
        os.close(fd)
    if val == NO_PROFILE:
        return None
    if not val.startswith("/"):
        raise Refuse("%s's profile record %s holds %r, neither %r nor a profile path; not calling it ready"
                     % (name, path, val[:80], NO_PROFILE))
    return val


def process_env(pid):
    """A process's environment as a dict, read whole from the kernel, or None when
    it can't be read (another user's process, a gone pid, an unsupported OS).
    `ps eww` won't do: it joins argv and the environment with spaces, so a value
    with a space is cut and an argv word shaped like KEY=VALUE reads as a variable.
    Linux: /proc/<pid>/environ. macOS: sysctl kern.procargs2, whose layout is argc,
    the exec path, then argv and the environment as NUL-terminated strings."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/%d/environ" % int(pid), "rb") as fh:
                return parse_environ(fh.read())
        elif sys.platform == "darwin":
            import ctypes
            import ctypes.util
            libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
            mib = (ctypes.c_int * 3)(1, 49, int(pid))  # CTL_KERN, KERN_PROCARGS2
            size = ctypes.c_size_t(0)
            if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or not size.value:
                return None
            buf = ctypes.create_string_buffer(size.value)
            if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
                return None
            raw = buf.raw[:size.value]
            argc = int.from_bytes(raw[:4], sys.byteorder)
            rest = raw[4:]
            end = rest.find(b"\0")  # the exec path, then NUL padding
            if end < 0:
                return None
            rest = rest[end:].lstrip(b"\0")
            items = rest.split(b"\0")[argc:]  # skip argv
        else:
            return None
    except (OSError, ValueError):
        return None
    return parse_items(items)


def parse_environ(blob):
    """A /proc/<pid>/environ blob -- NUL-terminated KEY=VALUE entries -- as a dict,
    or None when it holds none (a zombie's is empty). Separate from the read so
    the parse is smoke-tested on any machine, not only on Linux."""
    return parse_items(blob.split(b"\0"))


def parse_items(items):
    """NUL-split environment entries as a dict, or None for none. The environment
    ends at the first empty entry; an entry with no `=` is dropped, and a repeated
    key keeps its last value (libc's getenv keeps the first; shells export none)."""
    env = {}
    for it in items:
        if not it:
            break
        k, eq, v = it.decode(errors="replace").partition("=")
        if eq:
            env[k] = v
    return env or None


def env_profile(pid):
    """The CLAUDE_CONFIG_DIR a process was started with: its value, the default
    ~/.claude when the environment is readable and has none, or None when the
    environment can't be read at all (never a guess)."""
    env = process_env(pid)
    if env is None:
        return None
    return real(env.get("CLAUDE_CONFIG_DIR") or "~/.claude")


def profile_of(pid, sid, want):
    """(the profile the worker -- pid, minted sid -- provably registered under, or
    None; why, in words for a refusal).

    A record counts only when its sessionId is the minted one, so a stale record a
    killed session left under a reused pid does not (#48 review). And when want's
    sessions/ is the same directory as another profile's (a symlinked layout, which
    owned.py's live_records names), the registry cannot tell the two apart, so the
    worker's own environment decides; one that can't be read proves nothing."""
    want = real(want)
    profiles = [want] + sorted(d for d in swept_profiles() if d != want)
    for d in profiles:
        try:
            rec = json.load(open(os.path.join(d, "sessions", "%s.json" % pid)))
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or str(rec.get("sessionId") or "").lower() != sid.lower():
            continue
        if d != want:
            return d, "registered under %s (the pane shell's startup files may have reset CLAUDE_CONFIG_DIR)" % d
        mine = real(os.path.join(want, "sessions"))
        if any(real(os.path.join(o, "sessions")) == mine for o in profiles[1:]):
            env = env_profile(pid)
            if env is None:
                return None, ("%s's sessions/ is shared with another profile, and the worker's environment "
                              "can't be read to tell which one it is in" % want)
            return env, "the worker's environment says CLAUDE_CONFIG_DIR=%s" % env
        return want, ""
    return None, "no profile holds a registry record for pid %s with the minted session id" % pid


# --- key / answer ---------------------------------------------------------------
def ours(ledger, name):
    """owned.py exit 0, or a refusal. owned.py is what reads the .owner sidecar
    against this session, so a caller in a reused slot cannot reach the previous
    run's worker through its ledger (#45 review, 3). Returns the status."""
    rc, status, err = owned(ledger, name, "status")
    if rc != 0:
        raise Refuse("owned.py exit %d for %s -- not provably this run's live worker: %s" % (rc, name, err))
    return status


PAGE_KEYS = ("pageup", "pagedown")


def key_mode(status, key):
    """cmux refuses keys to a surface with an open dialog; --force overrides that,
    and also types over a draft. cmux.md's Keystrokes table, as code:
      "plain" -- not waiting: never force; a refusal means re-read and decide again.
      "force" -- waiting, and a page key: selects nothing, the registry state is
                 the license (the dialog may be what scrolled out of view).
      "read"  -- waiting, any other key: force only after a screen read shows the
                 dialog's cursor row (#45 re-check, b). `answer` does this with the
                 question and row checked too, and is the way to select."""
    if status != "waiting":
        return "plain"
    return "force" if key in PAGE_KEYS else "read"


def highlighted(screen, row):
    """Is the dialog's highlighted line the row asked for? Only lines that carry
    the cursor are tested, and only the text AFTER the cursor is searched, so a
    pattern cannot match some other line (#45 review, 4).

    A search, like --question, not an anchored match. The pattern used to be
    glued to `❯ `, so it had to match from the row's first character -- and
    a dialog row starts with its number: `--row "One FR per module"` was refused
    with the very row highlighted, `❯ 1. One FR per module (Recommended)`, and
    only `.*One FR per module.*` passed. An error that quotes the row it says
    is not highlighted reads as a contradiction; the search removes it."""
    pat = re.compile(row)
    return [l for l in screen.splitlines() if "❯" in l and pat.search(l.split("❯", 1)[1].strip())]


# A dialog's option row: the cursor row, or any numbered row (`  2. Yes, and…`).
OPTION_ROW = re.compile(r"^\s*(?:❯\s*)?\d+\.\s")


def option_rows(screen):
    """The text of every option row on screen, cursor stripped: the row under the
    cursor, and every numbered row. An unnumbered dialog shows only its cursor
    row here, which is the most this can see of it."""
    out = []
    for l in screen.splitlines():
        if "❯" in l:
            out.append(l.split("❯", 1)[1].strip())
        elif OPTION_ROW.match(l):
            out.append(l.strip())
    return out


def ambiguous_row(screen, row):
    """The option rows `--row` matches, when that is more than one, else [].

    A search can match a wider option than the one meant (rv-52, should-fix 2):
    on a permission dialog `--row Yes` matches both `1. Yes` and `2. Yes, and
    allow all edits this session`, and with the cursor on 2 the old check said
    "highlighted" and the enter granted the session-wide option. So the pattern
    must pick out exactly one option row on the whole screen, not just match the
    highlighted one. That also covers the case where a shorter, exact option
    exists beside the highlighted one: it matches too, so the pattern names two."""
    pat = re.compile(row)
    hits = [t for t in option_rows(screen) if pat.search(t)]
    return hits if len(hits) > 1 else []


def cmd_key(a):
    b = host()
    ledger = ledger_path(b)
    l1 = row_for(ledger, a.name)[1]
    status = ours(ledger, a.name)
    occupant_ok(b, ledger, a.name, l1)
    mode = key_mode(status, a.key)
    if mode == "read":
        rows = [l for l in b.screen(l1).splitlines() if "❯" in l]
        if not rows:
            raise Refuse("%s is waiting but no dialog cursor is on screen; read it, or use answer" % a.name)
        say("atk key: dialog cursor on %r; sending %s" % (rows[-1].strip(), a.key))
    b.send_key(l1, a.key, force=mode != "plain")
    time.sleep(a.wait)
    print("\n".join(b.screen(l1).splitlines()[-a.lines:]))
    return 0


def cmd_answer(a):
    b = host()
    ledger = ledger_path(b)
    l1 = row_for(ledger, a.name)[1]
    status = ours(ledger, a.name)
    if status != "waiting":
        raise Refuse("%s is '%s', not waiting -- no dialog to answer" % (a.name, status))
    occupant_ok(b, ledger, a.name, l1)
    scr = b.screen(l1)
    if not re.search(a.question, scr):
        raise Refuse("question not on screen: %r" % a.question)
    if not highlighted(scr, a.row):
        hl = [l for l in scr.splitlines() if "❯" in l]
        raise Refuse("no highlighted row contains a match for %r; highlighted: %s" % (a.row, hl))
    many = ambiguous_row(scr, a.row)
    if many:
        raise Refuse("--row %r matches %d option rows, so it does not say which one you mean: %s. "
                     "Give a pattern only one row matches (anchor it, e.g. '^1\\. Yes$' or "
                     "'Yes, and allow')" % (a.row, len(many), many))
    # Forced: the screen was just read and the dialog and its row verified.
    b.send_key(l1, a.key, force=True)
    print("answered %s with %s" % (a.name, a.key))
    return 0


# --- close (B15) ----------------------------------------------------------------
def ps_table():
    """{pid: (ppid, uid, start, command)} for every process. `lstart` is the start
    time to the second; with the pid and the uid it is what proves a pid was not
    reused. One-second resolution is enough: a false match needs the pid space to
    wrap and hand the same pid to a process of the same uid within the same second
    the original started, between a snapshot and a kill a few seconds apart."""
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


def carrier(row, table):
    """The pid of a live process whose argv carries this row's minted session id:
    the pinned pid when it still does, else any such process. None if none."""
    sid = row[4] if len(row) > 4 else ""
    if not re.fullmatch(r"[0-9a-f-]{36}", sid):
        return None
    tok = re.compile(r"--session-id[= ]%s(\s|$)" % re.escape(sid))
    pinned = int(row[5]) if len(row) > 5 and row[5].isdigit() else None
    if pinned in table and tok.search(table[pinned][3]):
        return pinned
    for p, (_, uid, _, cmd) in table.items():
        if uid == os.getuid() and tok.search(cmd):
            return p
    return None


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
    table = ps_table()
    pid = None
    if rc == 0:
        _, p, _ = owned(ledger, a.name, "pid")
        pid = int(p) if p.isdigit() else None
        if status != "idle" and not a.busy_ok:
            raise Refuse("%s is '%s', not idle (pass --busy-ok to close it anyway)" % (a.name, status))
    else:
        # No registered session -- but a worker still booting, or one with no inbox,
        # is alive all the same. Look for the process that carries this row's minted
        # id (the pinned pid first); finding one means it is NOT gone, and its status
        # cannot be read, so it is not provably idle (#45 review, 8).
        pid = carrier(row, table)
        if pid and not a.busy_ok:
            raise Refuse("%s is alive (pid %d) but not registered, so not provably idle "
                         "(pass --busy-ok to close it anyway)" % (a.name, pid))
    snap, since = {}, None
    if pid and pid in table:
        snap = snapshot_tree(pid, table)
        since = start_epoch(table[pid][2])
    if b.alive(l1):
        occupant_ok(b, ledger, a.name, l1)
        b.close(l1, lambda: owned(ledger, a.name)[0] == 0)
        for _ in range(10):
            if not b.alive(l1):
                break
            time.sleep(0.5)
        if b.alive(l1):
            raise Refuse("%s's slot is still open" % a.name)
    killed, reused = reap(snap) if snap else ([], [])
    update_rows(ledger, lambda rows: [r for r in rows if r[0] != a.name])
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
    s.add_argument("--config-dir")
    s = sub.add_parser("key")
    s.add_argument("name")
    s.add_argument("key")
    s.add_argument("--wait", type=float, default=8)
    s.add_argument("--lines", type=int, default=16)
    s = sub.add_parser("answer")
    s.add_argument("name")
    s.add_argument("--question", required=True)
    s.add_argument("--row", required=True,
                   help="regex SEARCHED in the highlighted row's text after the cursor "
                        "(like --question), e.g. 'One FR per module'. It must match exactly "
                        "one option row on screen, or answer refuses")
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
