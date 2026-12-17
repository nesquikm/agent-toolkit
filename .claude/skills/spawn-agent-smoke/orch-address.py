#!/usr/bin/env python3
"""Smoke check 11k -- the supervisor's address survives its restart, a failed send
is an event, and a question nobody was sent is STUCK.

usage: orch-address.py <plugin root>/skills/spawn-agent

Hermetic: a fake HOME, CLAUDE_CONFIG_DIR and TMPDIR per case, so no real session,
ledger or profile is read or written. "Live" records use this process's pid and its
parent's; "dead" ones use the pid of a child that has already been reaped.

  P  me.py supervisor / peer.supervisor -- resolving the ledger's .owner session id
     to the live socket, across a restart, and refusing what it cannot prove
  H  worker-event.py on recorded hook payloads -- sendfail / sent lines, the
     PreToolUse deny on a dead uds: socket, silence when not a spawned worker
  X  the guard and worker-event.py never both decide on one SendMessage
  W  watch-workers.py -- SENDFAIL, STUCK / STILL STUCK / SWEEP stuck, GATE only
     when the turn delivered a send, re-arm behaviour, and the incident's own
     grep filter, which must not hide any of them
  C  occupant.py accepts a worker restarted with `claude --resume` by its session
     id in the registry, and nothing weaker (argv, a recycled pid)
  L  a ledger and events directory written before this change still read

Exit 0 only if every case passes.
"""
import json
import os
import re
import shutil
import string
import subprocess
import sys
import tempfile
import time

SK = os.path.abspath(sys.argv[1])
LIB = os.path.join(SK, "lib")
ME = os.path.join(LIB, "me.py")
HOOK = os.path.join(LIB, "worker-event.py")
W = os.path.join(LIB, "watch-workers.py")
GUARD = os.path.normpath(os.path.join(SK, "..", "..", "hooks", "spawn-agent-guard.py"))
POLL = 0.2
SAFE = frozenset(string.ascii_letters + string.digits)

SUP = "aaaaaaaa-0000-4000-8000-000000000001"     # the supervisor's session id (.owner)
WRK = "bbbbbbbb-0000-4000-8000-000000000002"     # the worker's minted id (column 5)
OTHER = "cccccccc-0000-4000-8000-000000000003"   # a stranger

fails = 0


def check(label, ok, detail=""):
    global fails
    fails += not ok
    print(("PASS " if ok else "FAIL ") + label)
    if not ok and detail:
        print("   " + str(detail).replace("\n", "\n   "))


def dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


LIVE, LIVE2, DEAD = os.getpid(), os.getppid(), dead_pid()
# Sockets live here. A record's socket file is created with the record; the dead
# pid's is never created, so a "stale" address really has nothing on disk.
SOCKDIR = tempfile.mkdtemp(prefix="ccs-")
import atexit  # noqa: E402
atexit.register(shutil.rmtree, SOCKDIR, True)


class Box:
    """One fake machine: HOME, a profile, TMPDIR/spawn-agent/<slot>.{tsv,owner,events}."""

    def __init__(self, owner=SUP, rows=None):
        self.d = tempfile.mkdtemp(prefix="orch-addr-")
        self.home = os.path.join(self.d, "home")
        self.prof = os.path.join(self.home, ".claude")
        os.makedirs(os.path.join(self.prof, "sessions"))
        self.tmp = os.path.join(self.d, "tmp")
        self.led_dir = os.path.join(self.tmp, "spawn-agent")
        os.makedirs(self.led_dir)
        self.base = os.path.join(self.led_dir, "SLOT-1")
        self.ledger = self.base + ".tsv"
        self.events = self.base + ".events"
        os.mkdir(self.events, 0o700)
        if rows is None:
            rows = [["w1", "L1", "L2", "spawned", WRK, "-", "cmux"]]
        with open(self.ledger, "w") as fh:
            fh.write("".join("\t".join(r) + "\n" for r in rows))
        if owner is not None:
            with open(self.base + ".owner", "w") as fh:
                fh.write(owner)

    def record(self, pid, sid, name, sock=True, **extra):
        rec = {"pid": pid, "sessionId": sid, "name": name, "cwd": "/x", "status": "idle"}
        if sock:
            rec["messagingSocketPath"] = "%s/%d.sock" % (SOCKDIR, pid)
            if pid != DEAD:  # a live session's socket is on disk; a dead one's is not
                open(rec["messagingSocketPath"], "a").close()
        rec.update(extra)
        with open(os.path.join(self.prof, "sessions", "%d.json" % pid), "w") as fh:
            json.dump(rec, fh)

    def env(self, events=True, **kw):
        e = {k: v for k, v in os.environ.items() if k not in ("AGENT_TOOLKIT_EVENTS", "CLAUDE_CONFIG_DIR")}
        e.update(HOME=self.home, TMPDIR=self.tmp, CLAUDE_CONFIG_DIR=self.prof)
        if events:
            e["AGENT_TOOLKIT_EVENTS"] = self.events
        e.update(kw)
        return e

    def ev_lines(self, sid=WRK):
        try:
            return [json.loads(l) for l in open(os.path.join(self.events, sid + ".jsonl"))]
        except OSError:
            return []

    def done(self):
        shutil.rmtree(self.d, ignore_errors=True)


def last(box):
    lines = box.ev_lines()
    return lines[-1] if lines else {}


def run(args, env, stdin=None):
    p = subprocess.run([sys.executable] + args, input=stdin, capture_output=True, text=True, env=env)
    return p.returncode, p.stdout, p.stderr


def hook(script, env, payload):
    return run([script], env, json.dumps(payload))


def decision(out):
    try:
        return json.loads(out)["hookSpecificOutput"]["permissionDecision"]
    except (ValueError, KeyError, TypeError):
        return None


# --- P: me.py supervisor --------------------------------------------------------
b = Box()
b.record(LIVE, SUP, "sup")
rc, out, err = run([ME, "supervisor"], b.env())
check("P1 resolves the .owner session id to its live socket",
      rc == 0 and out.strip() == "sup\tuds:%s/%d.sock\t%s" % (SOCKDIR, LIVE, SUP), (rc, out, err))
rc, out, err = run([ME, "supervisor", "address"], b.env())
check("P1b one field", rc == 0 and out.strip() == "uds:%s/%d.sock" % (SOCKDIR, LIVE), (rc, out, err))

# The restart: the old pid's record is still on disk (a killed session leaves it),
# the new pid holds the same session id under a new socket.
b.record(DEAD, SUP, "sup")
rc, out, err = run([ME, "supervisor", "address"], b.env())
check("P2 after a restart: the dead pid's record is skipped, the new socket wins",
      rc == 0 and out.strip() == "uds:%s/%d.sock" % (SOCKDIR, LIVE), (rc, out, err))
b.done()

b = Box()
b.record(DEAD, SUP, "sup")
rc, out, err = run([ME, "supervisor"], b.env())
check("P3 supervisor not running -> refused, says retry, prints nothing",
      rc != 0 and not out and "not running" in err, (rc, out, err))
b.record(LIVE, SUP, "sup")
b.record(LIVE2, SUP, "sup-twin")
rc, out, err = run([ME, "supervisor"], b.env())
check("P4 two live sessions hold the id -> refused, nothing printed",
      rc != 0 and not out and "refusing" in err, (rc, out, err))
rc, out, err = run([ME, "supervisor"], b.env(events=False))
check("P5 AGENT_TOOLKIT_EVENTS unset -> refused", rc != 0 and not out and "not a spawned worker" in err, err)
rc, out, err = run([ME, "supervisor"], b.env(AGENT_TOOLKIT_EVENTS=b.ledger))
check("P6 AGENT_TOOLKIT_EVENTS that is not an .events path -> refused", rc != 0 and not out, err)
rc, out, err = run([ME, "supervisor", "pid"], b.env())
check("P7 unknown field -> usage", rc != 0 and "usage" in err, err)
b.done()

b = Box(owner=None)
b.record(LIVE, SUP, "sup")
rc, out, err = run([ME, "supervisor"], b.env())
check("P8 no .owner (run torn down) -> refused", rc != 0 and not out and ".owner" in err, err)
b.done()

b = Box()
b.record(LIVE, SUP, "sup", sock=False)
rc, out, err = run([ME, "supervisor"], b.env())
check("P9 a live supervisor with no socket -> refused, never an empty address", rc != 0 and not out, err)
b.done()

# --- H: worker-event.py on SendMessage --------------------------------------------
STALE_TO = "uds:%s/%d.sock" % (SOCKDIR, DEAD)


def send_payload(event, to, tid="toolu_h", **kw):
    p = {"session_id": WRK, "hook_event_name": event, "tool_name": "SendMessage",
         "tool_use_id": tid, "tool_input": {"to": to, "message": "SECRET BODY"}}
    p.update(kw)
    return p


b = Box()
b.record(LIVE, SUP, "sup")
fail_resp = {"success": False, "message": "Failed to send to %s: ENOENT: no such file or directory" % STALE_TO}
rc, out, err = hook(HOOK, b.env(), send_payload("PostToolUse", STALE_TO, "toolu_h1", tool_response=fail_resp))
ev = b.ev_lines()
check("H1 PostToolUse success:false -> one sendfail line, no output",
      rc == 0 and not out and len(ev) == 1 and ev[0]["ev"] == "sendfail" and ev[0]["id"] == "toolu_h1"
      and ev[0]["to"] == STALE_TO and "ENOENT" in ev[0]["why"], (rc, out, ev))
check("H1b the message body is never recorded", "SECRET" not in json.dumps(ev), ev)
rc, out, err = hook(HOOK, b.env(), send_payload("PostToolUse", STALE_TO, "toolu_h1s",
                                                tool_response=json.dumps(fail_resp)))
check("H1c a tool_response that arrives as a JSON string is read too",
      rc == 0 and last(b).get("ev") == "sendfail", b.ev_lines()[-1:])
rc, out, err = hook(HOOK, b.env(), send_payload("PostToolUse", "uds:/x/%d.sock" % LIVE, "toolu_h2",
                                                tool_response={"success": True, "message": "ok"}))
check("H2 PostToolUse delivered -> a 'sent' line", rc == 0 and not out and last(b).get("ev") == "sent",
      b.ev_lines()[-1:])
rc, out, err = hook(HOOK, b.env(), send_payload("PostToolUseFailure", "sup", "toolu_h3", error="boom"))
check("H3 PostToolUseFailure -> sendfail with the error",
      rc == 0 and not out and last(b).get("ev") == "sendfail" and last(b).get("why") == "boom",
      b.ev_lines()[-1:])
n = len(b.ev_lines())
rc, out, err = hook(HOOK, b.env(), send_payload("PreToolUse", STALE_TO, "toolu_h4"))
reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if decision(out) else ""
check("H4 PreToolUse to a dead uds: socket -> deny naming the supervisor's live address",
      rc == 0 and decision(out) == "deny" and ("uds:%s/%d.sock" % (SOCKDIR, LIVE)) in reason
      and "me.py" in reason, (rc, out, err))
check("H4b ...and a sendfail line for it", len(b.ev_lines()) == n + 1 and last(b).get("ev") == "sendfail"
      and last(b).get("id") == "toolu_h4", b.ev_lines()[-2:])
n = len(b.ev_lines())
rc, out, err = hook(HOOK, b.env(), send_payload("PreToolUse", "uds:%s/%d.sock" % (SOCKDIR, LIVE)))
check("H5 PreToolUse to a live session -> silent, no event", rc == 0 and not out and len(b.ev_lines()) == n, out)
rc, out, err = hook(HOOK, b.env(), send_payload("PreToolUse", "sup"))
check("H6 PreToolUse to a name -> silent", rc == 0 and not out and len(b.ev_lines()) == n, out)
rc, out, err = hook(HOOK, b.env(), send_payload("PreToolUse", "uds:/tmp/weird-name.sock"))
check("H6b PreToolUse to an unparseable socket -> silent (not this hook's call)", rc == 0 and not out, out)
rc, out, err = hook(HOOK, b.env(events=False), send_payload("PreToolUse", STALE_TO))
check("H7 not a spawned worker -> silent, writes nothing", rc == 0 and not out and len(b.ev_lines()) == n, out)
b.done()

b = Box()
b.record(DEAD, SUP, "sup")
rc, out, err = hook(HOOK, b.env(), send_payload("PreToolUse", STALE_TO))
check("H8 dead socket and supervisor down too -> deny that says it could not resolve",
      decision(out) == "deny" and "could not be resolved" in out, out)
rc, out, err = hook(HOOK, b.env(), {"session_id": WRK, "hook_event_name": "PreToolUse",
                                    "tool_name": "AskUserQuestion", "tool_use_id": "toolu_q",
                                    "tool_input": {"questions": [{"question": "q?", "header": "h"}]}})
check("H9 AskUserQuestion pre still recorded as before", rc == 0 and not out and last(b).get("ev") == "pre",
      b.ev_lines()[-1:])
rc, out, err = run([HOOK], b.env(), "not json")
check("H10 garbage on stdin -> exit 0, silent", rc == 0 and not out and not err, (rc, out, err))
b.done()

# rv-52 should-fix 1: "no record I can see" is not "socket gone". A deny needs both.
import socket as _socket  # noqa: E402
b = Box()
b.record(LIVE, SUP, "sup")
listening = "%s/%d.sock" % (SOCKDIR, 99999)
srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
srv.bind(listening)
srv.listen(4)
n = len(b.ev_lines())
rc, out, err = hook(HOOK, b.env(), send_payload("PreToolUse", "uds:" + listening, "toolu_h11"))
check("H11 a LISTENING socket with no registry record (supervisor in an unswept profile) -> no deny, no event",
      rc == 0 and not out and len(b.ev_lines()) == n, (out, b.ev_lines()[n:]))
srv.close()
rc, out, err = hook(HOOK, b.env(), send_payload("PreToolUse", "uds:" + listening, "toolu_h12"))
check("H12 the same path once nothing listens (stale socket file, ECONNREFUSED) -> deny",
      decision(out) == "deny" and last(b).get("id") == "toolu_h12", out)
plain = "%s/%d.sock" % (SOCKDIR, 99998)
open(plain, "w").close()
rc, out, err = hook(HOOK, b.env(), send_payload("PreToolUse", "uds:" + plain, "toolu_h13"))
check("H13 a plain file where the socket should be (ENOTSOCK) -> deny", decision(out) == "deny", out)
b.done()

# rv-52 nit: a recycled pid keeps the dead supervisor's record "alive", but its socket is gone.
b = Box()
b.record(LIVE, SUP, "sup")
os.remove("%s/%d.sock" % (SOCKDIR, LIVE))
rc, out, err = run([ME, "supervisor"], b.env())
check("P10 a live-pid record whose socket is gone is not the supervisor -> refused",
      rc != 0 and not out and "not running" in err, (rc, out, err))
b.done()

# --- X: one hook decision per SendMessage -------------------------------------------
b = Box(rows=[["w1", "L1", "L2", "spawned", WRK, str(LIVE2), "cmux"]])
b.record(LIVE, SUP, "sup")                     # the supervisor, after its restart
b.record(LIVE2, WRK, "w1")                     # the worker itself
# A stranger: live (pid 1 answers alive), not in any ledger.
b.record(1, OTHER, "stranger")
targets = {
    "stale uds (dead pid)": STALE_TO,
    "live supervisor": "uds:%s/%d.sock" % (SOCKDIR, LIVE),
    "live stranger": "uds:%s/1.sock" % SOCKDIR,
    "stranger by name": "stranger",
    "unparseable uds": "uds:/tmp/weird.sock",
    "unknown name": "nobody-here",
}
want = {"stale uds (dead pid)": (None, "deny"), "live supervisor": (None, None),
        "live stranger": ("ask", None), "stranger by name": ("ask", None),
        "unparseable uds": (None, None), "unknown name": (None, None)}
for label, to in targets.items():
    for events in (True, False):
        p = send_payload("PreToolUse", to)
        g = decision(hook(GUARD, b.env(events=events), p)[1])
        h = decision(hook(HOOK, b.env(events=events), p)[1])
        exp = want[label] if events else (want[label][0], None)
        check("X %s%s: guard=%s hook=%s, never both" % (label, "" if events else " (hand-started)", g, h),
              (g, h) == exp and not (g and h), "want %s" % (exp,))
b.done()

# --- W: the watcher -----------------------------------------------------------------
NAME, SID, CWD = "orch-probe", "11111111-2222-3333-4444-555555555555", "/orch/cwd"
OLD_FILTER = re.compile(r"^(DONE|CLEAR|GATE|ATTN|STILL ATTN) ")  # the incident's grep -vE


class Rig:
    def __init__(self, args=(), pre=None, rows=None):
        self.d = tempfile.mkdtemp(prefix="orch-w-")
        for sub in ("sessions", "home"):
            os.makedirs(os.path.join(self.d, sub))
        tdir = os.path.join(self.d, "projects", "".join(c if c in SAFE else "-" for c in CWD))
        os.makedirs(tdir)
        self.rec = os.path.join(self.d, "sessions", "%d.json" % os.getpid())
        self.txp = os.path.join(tdir, SID + ".jsonl")
        self.led = os.path.join(self.d, "led.tsv")
        self.ev_dir = os.path.join(self.d, "led.events")
        os.mkdir(self.ev_dir, 0o700)
        self.ev = os.path.join(self.ev_dir, SID + ".jsonl")
        rows = rows or [[NAME, "L1", "L2", "spawned", SID, str(os.getpid()), "cmux"]]
        with open(self.led, "w") as fh:
            fh.write("".join("\t".join(r) + "\n" for r in rows))
        self.n = 0
        if pre:
            pre(self)
        env = dict(os.environ, CLAUDE_CONFIG_DIR=self.d, HOME=os.path.join(self.d, "home"))
        self.w = subprocess.Popen([sys.executable, "-u", W, self.led, str(POLL), *args],
                                  stdout=subprocess.PIPE, text=True, env=env)

    def reg(self, status):
        rec = {"pid": os.getpid(), "name": NAME, "sessionId": SID, "cwd": CWD, "status": status,
               "statusUpdatedAt": int(time.time() * 1000)}
        open(self.rec + ".tmp", "w").write(json.dumps(rec))
        os.replace(self.rec + ".tmp", self.rec)
        time.sleep(3 * POLL)

    def tx(self, *recs):
        with open(self.txp, "a") as fh:
            for r in recs:
                fh.write(json.dumps(r) + "\n")

    def event(self, **kw):
        kw.setdefault("t", time.time())
        with open(self.ev, "a") as fh:
            fh.write(json.dumps(kw) + "\n")

    def finish(self, settle=3):
        time.sleep(settle * POLL)
        self.w.terminate()
        out = self.w.stdout.read()
        shutil.rmtree(self.d, ignore_errors=True)
        return [l for l in out.splitlines() if l.strip() and not l.startswith("EXPIRE ")]


def turn(rig, text, sends=()):
    """One turn: a prompt, then per send a SendMessage and its result, then the closing text.
    `sends` holds the result per send: True delivered, False success:false, "deny" a hook deny."""
    rig.n += 1
    pid = "prompt-%d" % rig.n
    recs = [{"type": "user", "promptId": pid, "message": {"role": "user", "content": "go %d" % rig.n}}]
    for i, res in enumerate(sends):
        tid = "toolu_s%d_%d" % (rig.n, i)
        recs.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": tid, "name": "SendMessage", "input": {"to": "uds:/x", "message": "m"}}]}})
        if res == "deny":
            block = {"type": "tool_result", "tool_use_id": tid, "is_error": True, "content": "denied"}
            tur = "Error: denied"
        else:
            body = {"success": bool(res), "message": "ok" if res else "Failed to send: ENOENT"}
            block = {"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text", "text": json.dumps(body)}]}
            tur = body
        recs.append({"type": "user", "promptId": pid, "toolUseResult": tur, "message": {"role": "user", "content": [block]}})
    recs.append({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
    rig.tx(*recs)


Q = "Which layout should the FRs use? [a / b]"

# W1. The incident, in order: the send fails, the worker asks in its tab, goes idle.
r = Rig(args=("--remind", "1", "--remind-max", "1"))
r.reg("busy")
r.event(ev="sendfail", id="toolu_x", to="uds:/tmp/cc-socks/47772.sock", why="Failed to send: ENOENT")
r.event(ev="sendfail", id="toolu_x", to="uds:/tmp/cc-socks/47772.sock", why="stale socket")  # Pre + Post, one call
time.sleep(4 * POLL)
turn(r, "I could not reach the orchestrator, so asking here.\n\n" + Q, sends=[False])
r.reg("idle")
time.sleep(1.6)
r.reg("busy")
time.sleep(1.5)
lines = r.finish()
sf = [l for l in lines if l.startswith("SENDFAIL ")]
check("W1a one SENDFAIL for one failed call (Pre and Post lines share its id)",
      len(sf) == 1 and re.fullmatch(r'SENDFAIL orch-probe @\d\d:\d\d:\d\d -- uds:/tmp/cc-socks/47772\.sock \(.*ENOENT.*\)', sf[0]),
      lines)
check("W1b the turn end is STUCK, quoting the question", ('STUCK %s -- "%s"' % (NAME, Q)) in lines, lines)
check("W1c STUCK is said again while it stands (STILL STUCK)",
      any(l.startswith("STILL STUCK %s " % NAME) for l in lines), lines)
still_after = lines[[i for i, l in enumerate(lines) if l.startswith("STILL STUCK")][-1] + 1:] if \
    any(l.startswith("STILL STUCK") for l in lines) else []
check("W1d ...and stops once the worker works again", not any(l.startswith("STILL STUCK") for l in still_after), lines)
check("W1e no GATE and no DONE for that turn", not any(l.startswith(("GATE ", "DONE ")) for l in lines), lines)
kept = [l for l in lines if not OLD_FILTER.search(l)]
check("W1f the incident's grep -vE '^(DONE|CLEAR|GATE|ATTN|STILL ATTN) ' hides none of it",
      any(l.startswith("SENDFAIL") for l in kept) and any(l.startswith("STUCK") for l in kept)
      and any(l.startswith("STILL STUCK") for l in kept), kept)

# W2. Same question, but it was delivered in chat this turn: GATE, once, no reminder.
r = Rig(args=("--remind", "1", "--remind-max", "1"))
r.reg("busy")
turn(r, "PLAN sent.\n\nWaiting on your go-ahead.", sends=[True])
r.reg("idle")
time.sleep(1.6)
lines = r.finish()
check("W2 a question also SENT this turn -> GATE, no STUCK, no reminder",
      lines == ['GATE %s -- "Waiting on your go-ahead."' % NAME], lines)

# W3. A failed send, then a delivered retry, in one turn: heard -> GATE.
r = Rig()
r.reg("busy")
turn(r, Q, sends=[False, True])
r.reg("idle")
lines = r.finish()
check("W3 failed then retried and delivered -> GATE", lines == ['GATE %s -- "%s"' % (NAME, Q)], lines)

# W4. A hook deny is not a delivery.
r = Rig()
r.reg("busy")
turn(r, Q, sends=["deny"])
r.reg("idle")
lines = r.finish()
check("W4 the only send was denied -> STUCK", lines == ['STUCK %s -- "%s"' % (NAME, Q)], lines)

# W5. A delivered send in an EARLIER turn does not cover this one.
r = Rig()
r.reg("busy")
turn(r, "Report sent.", sends=[True])
r.reg("idle")
r.reg("busy")
turn(r, Q)
r.reg("idle")
lines = r.finish()
check("W5 the send was last turn's -> DONE, then STUCK", lines == ["DONE " + NAME, 'STUCK %s -- "%s"' % (NAME, Q)], lines)

# W6. Ending without a question is DONE whatever was sent.
r = Rig()
r.reg("busy")
turn(r, "All checks pass.")
r.reg("idle")
lines = r.finish()
check("W6 no question, no send -> DONE (STUCK needs a question)", lines == ["DONE " + NAME], lines)

# W7. Re-arm: the watcher starts with the worker already idle and stuck, a failure
#     standing from before it started, and an older failure since recovered from.
def stale_world(rig):
    t0 = time.time() - 600
    turn(rig, Q, sends=[False])
    rig.event(ev="sendfail", id="toolu_old", to="uds:/a", why="ENOENT", t=t0)
    rig.event(ev="sent", id="toolu_ok", to="uds:/b", t=t0 + 10)
    rig.event(ev="sendfail", id="toolu_new", to="uds:/c", why="ENOENT", t=t0 + 20)
    rec = {"pid": os.getpid(), "name": NAME, "sessionId": SID, "cwd": CWD, "status": "idle",
           "statusUpdatedAt": int((t0 + 30) * 1000)}
    open(rig.rec, "w").write(json.dumps(rec))


r = Rig(pre=stale_world, args=("--sweep", "1"))
time.sleep(1.5)
lines = r.finish()
sf = [l for l in lines if l.startswith("SENDFAIL ")]
check("W7a a re-armed watcher reports the failure still standing, not the recovered one",
      len(sf) == 1 and "uds:/c" in sf[0], lines)
check("W7b ...and a worker already STUCK on first sight", ('STUCK %s -- "%s"' % (NAME, Q)) in lines, lines)
check("W7c SWEEP lists it as stuck, with its age from the registry",
      any(re.match(r"SWEEP %s stuck (9|10|11)m -- " % NAME, l) for l in lines), lines)

# W10. rv-52 should-fix 3: the question was SENT, then a background task's
#      notification started a new turn that ends on the same question with no send.
#      The supervisor already has it: GATE, not STUCK.
def notify(rig, text, kind="task-notification"):
    rig.n += 1
    rig.tx({"type": "user", "promptId": "prompt-%d" % rig.n, "origin": {"kind": kind},
            "message": {"role": "user", "content": "<task-notification>done</task-notification>"}},
           {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})


r = Rig(args=("--remind", "1", "--remind-max", "1"))
r.reg("busy")
turn(r, "PLAN sent, background check running.\n\nWaiting for your GO?", sends=[True])
r.reg("idle")
r.reg("busy")
notify(r, "Background check done. Still waiting for your GO -- shall I proceed?")
r.reg("idle")
time.sleep(1.5)
lines = r.finish()
check("W10 a task-notification turn after a delivered question -> GATE, no STUCK",
      lines == ['GATE %s -- "Waiting for your GO?"' % NAME,
                'GATE %s -- "Background check done. Still waiting for your GO -- shall I proceed?"' % NAME], lines)

# W11. Walking back stops at a real prompt: a notification after an UNSENT question is still STUCK.
r = Rig()
r.reg("busy")
turn(r, Q)
r.reg("idle")
r.reg("busy")
notify(r, "Done in the background. " + Q, kind="auto-continuation")
r.reg("idle")
lines = r.finish()
check("W11 a self-started turn after a question nobody was sent -> STUCK both times",
      lines == ['STUCK %s -- "%s"' % (NAME, Q), 'STUCK %s -- "Done in the background. %s"' % (NAME, Q)], lines)

# W12. A peer message is a real prompt: the send before it does not cover the turn it starts.
r = Rig()
r.reg("busy")
turn(r, "Report sent.", sends=[True])
r.reg("idle")
r.reg("busy")
notify(r, Q, kind="peer")
r.reg("idle")
lines = r.finish()
check("W12 a peer-message turn is not walked past -> DONE, then STUCK",
      lines == ["DONE " + NAME, 'STUCK %s -- "%s"' % (NAME, Q)], lines)

# W8. --only-blocking keeps every new kind.
r = Rig(args=("--only-blocking", "--remind", "1", "--remind-max", "1"))
r.reg("busy")
r.event(ev="sendfail", id="toolu_ob", to="uds:/z", why="ENOENT")
turn(r, Q)
r.reg("idle")
time.sleep(1.5)
lines = r.finish()
check("W8 --only-blocking keeps SENDFAIL, STUCK and STILL STUCK",
      any(l.startswith("SENDFAIL ") for l in lines) and any(l.startswith("STUCK ") for l in lines)
      and any(l.startswith("STILL STUCK ") for l in lines), lines)

# W9. Hostile text in a failure is redacted like a question.
r = Rig()
r.reg("busy")
r.event(ev="sendfail", id="toolu_sec", to="uds:/y", why="token ghp_" + "A" * 36 + " \x1b[31mred")
time.sleep(4 * POLL)
lines = r.finish()
check("W9 a secret and an escape sequence in `why` never reach the line",
      len(lines) == 1 and "ghp_" not in lines[0] and "\x1b" not in lines[0], lines)

# --- C: occupant.py and a worker restarted with --resume ------------------------------
# occupant.py asks `ps` which claude sits on a tty. A harness cannot put a process
# named claude on a tty, so the driver below stubs that one function and runs the
# real main() -- every join, the registry lookup and the exit code are the shipped
# code. LIVE is this process: a pid the registry records can point at honestly.
OCC_DRIVER = """
import sys
sys.path.insert(0, sys.argv[1])
import occupant
procs = [(int(p), c) for p, c in (x.split(":", 1) for x in sys.argv[5:])]
occupant.claude_procs_on = lambda tty: procs
sys.argv = ["occupant.py", sys.argv[2], sys.argv[3], sys.argv[4]]
sys.exit(occupant.main())
"""


def occupant(box, rows, procs, name="w1"):
    with open(box.ledger, "w") as fh:
        fh.write("".join("\t".join(r) + "\n" for r in rows))
    args = [LIB, "ttys999", box.ledger, name] + ["%d:%s" % pc for pc in procs]
    p = subprocess.run([sys.executable, "-c", OCC_DRIVER] + args, capture_output=True, text=True,
                       env=box.env(events=False))
    return p.returncode, p.stderr.strip()


RESUMED = "claude -n w1 --resume " + WRK
row_pinned_stale = ["w1", "L1", "L2", "spawned", WRK, str(DEAD), "cmux"]
row_unpinned = ["w1", "L1", "L2", "spawned", WRK, "-", "cmux"]

b = Box()
b.record(LIVE, WRK, "w1")
rc, err = occupant(b, [row_pinned_stale], [(LIVE, RESUMED)])
check("C1 resumed worker: stale pin, argv has --resume, registry says our minted id -> 0", rc == 0, err)
rc, err = occupant(b, [row_unpinned], [(LIVE, RESUMED)])
check("C2 control: unpinned row, argv has only --resume <id> -> 0 (the argv join already took this)", rc == 0, err)
rc, err = occupant(b, [row_pinned_stale], [(LIVE, RESUMED), (LIVE2, "claude")])
check("C3 a second claude on that tty with no such record -> 3, naming only the stranger",
      rc == 3 and str(LIVE2) in err and str(LIVE) not in err.split("did not start")[0], err)
b.done()

b = Box()
b.record(LIVE, OTHER, "w1")
rc, err = occupant(b, [row_pinned_stale], [(LIVE, RESUMED)])
check("C4 the record names ANOTHER session id -> 3 (the argv saying --resume proves nothing)",
      rc == 3 and "none is registered under its minted id" in err, err)
b.done()

b = Box()
with open(os.path.join(b.prof, "sessions", "%d.json" % LIVE), "w") as fh:
    json.dump({"pid": LIVE2, "sessionId": WRK, "name": "w1"}, fh)  # filename and pid disagree
rc, err = occupant(b, [row_pinned_stale], [(LIVE, RESUMED)])
check("C5 a record whose own pid is not the file's (recycled pid) vouches for nobody -> 3", rc == 3, err)
b.done()

b = Box()
other = os.path.join(b.home, ".claude-other", "sessions")
os.makedirs(other)
with open(os.path.join(other, "%d.json" % LIVE), "w") as fh:
    json.dump({"pid": LIVE, "sessionId": WRK.upper(), "name": "w1"}, fh)
rc, err = occupant(b, [row_pinned_stale], [(LIVE, RESUMED)])
check("C6 the record lives in another profile, id in upper case -> 0", rc == 0, err)
b.done()

b = Box()
rc, err = occupant(b, [["w1", "L1", "L2", "spawned", "", "-", "cmux"]], [(LIVE, RESUMED)])
check("C7 a row with no minted id still proves nothing -> 4", rc == 4, err)
rc, err = occupant(b, [["w1", "L1", "L2", "spawned", WRK, str(LIVE), "cmux"]], [(LIVE, "claude")])
check("C8 regression: the pinned pid itself -> 0", rc == 0, err)
rc, err = occupant(b, [row_unpinned], [(LIVE, "claude -n w1 --session-id " + WRK)])
check("C9 regression: unpinned, argv carries --session-id -> 0", rc == 0, err)
rc, err = occupant(b, [row_unpinned], [])
check("C10 regression: an empty slot -> 0", rc == 0, err)
b.done()


# --- L: a ledger and events written before this change ---------------------------------
def old_world(rig):
    # Events in the pre-change vocabulary only: start / pre / post.
    rig.event(ev="start", source="startup")
    rig.event(ev="pre", id="toolu_o", q=[{"question": "old?", "header": "h"}])
    rig.event(ev="post", id="toolu_o")
    # A transcript from before promptId: assistant records only.
    rig.tx({"type": "assistant", "message": {"content": [{"type": "text", "text": "Done, all green."}]}})


r = Rig(pre=old_world)
r.reg("busy")
r.tx({"type": "assistant", "message": {"content": [{"type": "text", "text": "Finished."}]}})
r.reg("idle")
lines = r.finish()
check("L1 pre-change events and a promptId-less transcript -> plain DONE", lines == ["DONE " + NAME], lines)

r = Rig(rows=[[NAME, "L1", "L2", "spawned", SID, str(os.getpid())]])  # a 6-column row
r.reg("busy")
r.reg("idle")
lines = r.finish()
check("L2 a 6-column ledger row still watched", lines == ["DONE " + NAME], lines)

b = Box(rows=[["w1", "L1", "L2", "spawned", WRK, "-", "cmux"], ["w2", "L1", "L2", "spawned", OTHER, "4242", "cmux"]])
for f in ("w.jsonl",):
    open(os.path.join(b.events, WRK + ".jsonl"), "w").write('{"t": 1, "ev": "start", "source": "startup"}\n')
b.record(LIVE, SUP, "sup")
rc, out, err = run([ME, "supervisor", "address"], b.env())
check("L3 a ledger atk.py wrote before this change resolves its supervisor",
      rc == 0 and out.strip() == "uds:%s/%d.sock" % (SOCKDIR, LIVE), (rc, out, err))
b.done()

print("%s: %d failure(s)" % ("PASS" if not fails else "FAIL", fails))
sys.exit(1 if fails else 0)
