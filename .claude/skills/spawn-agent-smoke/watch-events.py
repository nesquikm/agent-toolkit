#!/usr/bin/env python3
"""Smoke check 11i -- questions the worker reports itself, through its hooks.

usage: watch-events.py <watch-workers.py>

Hermetic, like 11g: a fake HOME and CLAUDE_CONFIG_DIR, and the record's pid is
this process. Each W case drives the watcher at a 0.2 s poll over a registry
record, a transcript, and the run's event directory (<ledger minus .tsv>.events/)
that lib/worker-event.py writes inside a worker launched with
AGENT_TOOLKIT_EVENTS. The H cases run worker-event.py itself on hook payloads.
Exit 0 only if every case passes.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

W = sys.argv[1]
HOOK = os.path.join(os.path.dirname(os.path.abspath(W)), "worker-event.py")
NAME, SID, CWD = "replay-probe", "11111111-2222-3333-4444-555555555555", "/replay/cwd"
POLL = 0.2
fails = 0


class Rig:
    def __init__(self, events=True, pre_events=(), args=()):
        self.d = tempfile.mkdtemp(prefix="replay-")
        for sub in ("sessions", "home", "projects/-replay-cwd"):
            os.makedirs(os.path.join(self.d, sub))
        self.rec = os.path.join(self.d, "sessions", "%d.json" % os.getpid())
        self.tx = os.path.join(self.d, "projects/-replay-cwd", SID + ".jsonl")
        self.ev_dir = os.path.join(self.d, "led.events")
        self.ev = os.path.join(self.ev_dir, SID + ".jsonl")
        if events:
            os.mkdir(self.ev_dir, 0o700)
        for e in pre_events:  # on disk before the watcher's first poll
            self.event(**e)
        led = os.path.join(self.d, "led.tsv")
        with open(led, "w") as fh:
            fh.write("\t".join([NAME, "L1", "L2", "spawned", SID, str(os.getpid()), "cmux"]) + "\n")
        env = dict(os.environ, CLAUDE_CONFIG_DIR=self.d, HOME=os.path.join(self.d, "home"))
        self.w = subprocess.Popen([sys.executable, "-u", W, led, str(POLL), *args],
                                  stdout=subprocess.PIPE, text=True, env=env)

    def reg(self, status, waiting_for=None, mark=None):
        rec = {"pid": os.getpid(), "name": NAME, "sessionId": SID, "cwd": CWD, "status": status}
        if waiting_for is not None:
            rec["waitingFor"] = waiting_for
        if mark is not None:
            rec["statusUpdatedAt"] = mark
            rec["updatedAt"] = mark
        open(self.rec + ".tmp", "w").write(json.dumps(rec))
        os.replace(self.rec + ".tmp", self.rec)

    def tx_line(self, line):
        with open(self.tx, "a") as fh:
            fh.write(line.rstrip("\n") + "\n")

    def event(self, ev, id=None, q=None, t=None, raw=None):
        line = raw if raw is not None else json.dumps(
            {k: v for k, v in {"t": time.time() if t is None else t, "ev": ev, "id": id,
                               "q": [{"question": q, "header": "H"}] if q else None}.items()
             if v is not None})
        with open(self.ev, "a") as fh:
            fh.write(line + "\n")

    def finish(self):
        time.sleep(3 * POLL)
        self.w.terminate()
        out = self.w.stdout.read()
        shutil.rmtree(self.d, ignore_errors=True)
        return [l for l in out.splitlines() if l.strip() and not l.startswith("EXPIRE ")]


def use(qid, q):
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": qid, "name": "AskUserQuestion",
         "input": {"questions": [{"question": q}]}}]}})


def result(qid):
    return json.dumps({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": qid, "content": "answered"}]}})


def prompt(text):
    return json.dumps({"type": "user", "message": {"role": "user", "content": text}})


def check(label, got, want):
    global fails
    ok = got == want
    fails += not ok
    print(("PASS " if ok else "FAIL ") + label)
    if not ok:
        print("   want:", want)
        print("   got: ", got)


def hold(n=3):
    time.sleep(n * POLL)


def now_ms():
    return int(time.time() * 1000)


ASK, DONE = "ASK  " + NAME, "DONE " + NAME
WARN = ("WARN ASK %s came from the registry with no hook event -- worker hooks inactive "
        "(plugin disabled, or launched without AGENT_TOOLKIT_EVENTS); questions are "
        "poll-sampled" % NAME)


def Q(text):
    return '%s -- "%s"' % (ASK, text)


# W1. The miss #40 is about: a question opened and answered with the registry
#     never read in `waiting`. Only the hook saw it.
r = Rig()
r.reg("busy", mark=now_ms()); hold()
r.event("pre", "toolu_w1", "unseen?"); hold()
r.event("post", "toolu_w1"); hold()
r.reg("idle", mark=now_ms()); hold()
check("W1 question the registry never showed -> ASK from the event", r.finish(), [Q("unseen?"), DONE])

# W2. The ordinary case: hook, transcript and registry all see one question.
#     One ASK, not one per source.
r = Rig()
r.reg("busy", mark=now_ms()); hold()
r.tx_line(prompt("go")); r.event("pre", "toolu_w2", "once?"); r.tx_line(use("toolu_w2", "once?"))
r.reg("waiting", "input needed", now_ms()); hold(5)
r.event("post", "toolu_w2"); r.tx_line(result("toolu_w2")); r.reg("busy", mark=now_ms()); hold()
r.reg("idle", mark=now_ms()); hold()
check("W2 event + registry for one call -> one ASK", r.finish(), [Q("once?"), DONE])

# W3. The registry write lags: event ASK first, `waiting` arrives a poll later
#     carrying no transcript id yet. Still one ASK.
r = Rig()
r.reg("busy", mark=now_ms()); hold()
r.tx_line(prompt("go")); r.event("pre", "toolu_w3", "lag?"); hold()
r.reg("waiting", "input needed", now_ms()); hold()
r.tx_line(use("toolu_w3", "lag?")); hold()
check("W3 registry late, transcript later -> one ASK", r.finish(), [Q("lag?")])

# W4. A stale wait (#39): the answer landed, the transcript has not caught up,
#     and the registry still says `waiting` under the old mark. Nothing to say.
m = now_ms() - 5000
r = Rig(pre_events=[dict(ev="pre", id="toolu_w4", q="old?", t=m / 1000.0 + 0.5),
                    dict(ev="post", id="toolu_w4", t=m / 1000.0 + 2)])
r.reg("waiting", "input needed", m); hold(8)
check("W4 post newer than the wait -> no ASK for a stale waiting", r.finish(), [])

# W5. Two questions back to back with the busy leg unseen: two ASKs, each with
#     its own hint, whichever source arrives first.
r = Rig()
r.reg("busy", mark=now_ms()); hold()
r.tx_line(prompt("go")); r.event("pre", "toolu_a", "first?"); r.tx_line(use("toolu_a", "first?"))
r.reg("waiting", "input needed", now_ms()); hold()
r.event("post", "toolu_a"); r.tx_line(result("toolu_a"))
r.event("pre", "toolu_b", "second?"); r.tx_line(use("toolu_b", "second?"))
r.reg("waiting", "input needed", now_ms()); hold()
r.event("post", "toolu_b"); r.tx_line(result("toolu_b")); r.reg("busy", mark=now_ms()); hold()
r.reg("idle", mark=now_ms()); hold()
check("W5 two questions, busy leg unseen -> two ASK", r.finish(), [Q("first?"), Q("second?"), DONE])

# W6. An interrupted question never gets its post. Seeing the worker idle
#     retires it, so the next question is reported and the dead one is not.
r = Rig()
r.reg("busy", mark=now_ms()); hold()
r.event("pre", "toolu_x", "cancelled?"); hold()
r.reg("idle", mark=now_ms()); hold()
r.reg("busy", mark=now_ms()); hold()
r.event("pre", "toolu_y", "next?"); hold()
check("W6 idle retires an open pre", r.finish(), [Q("cancelled?"), DONE, Q("next?")])

# W7. A SessionStart after an open pre (resume, /clear, /compact) retires it:
#     a watcher armed afterwards does not report a question nobody can answer.
t0 = time.time()
r = Rig(pre_events=[dict(ev="pre", id="toolu_z", q="before restart?", t=t0 - 3),
                    dict(ev="start", t=t0 - 2)])
r.reg("busy", mark=now_ms()); hold(5)
check("W7 SessionStart retires an open pre", r.finish(), [])

# W8. The run opted in (the directory exists) but this worker's hooks never
#     wrote: the registry still reports both questions, and one WARN says why
#     they are poll-sampled.
r = Rig()
r.reg("busy", mark=now_ms()); hold()
r.tx_line(prompt("go")); r.tx_line(use("toolu_h1", "h1?")); r.reg("waiting", "input needed", now_ms()); hold()
r.tx_line(result("toolu_h1")); r.reg("busy", mark=now_ms()); hold()
r.tx_line(use("toolu_h2", "h2?")); r.reg("waiting", "input needed", now_ms()); hold()
r.tx_line(result("toolu_h2")); r.reg("busy", mark=now_ms()); hold()
r.reg("idle", mark=now_ms()); hold()
check("W8 hookless worker -> ASKs from the registry, WARN once", r.finish(), [Q("h1?"), WARN, Q("h2?"), DONE])

# W9. No event directory at all: exactly the pre-B11 behaviour, and no WARN.
r = Rig(events=False)
r.reg("busy", mark=now_ms()); hold()
r.tx_line(prompt("go")); r.tx_line(use("toolu_n1", "n1?")); r.reg("waiting", "input needed", now_ms()); hold()
r.tx_line(result("toolu_n1")); r.reg("busy", mark=now_ms()); hold()
r.tx_line(use("toolu_n2", "n2?")); r.reg("waiting", "input needed", now_ms()); hold()
r.tx_line(result("toolu_n2")); r.reg("busy", mark=now_ms()); hold()
r.reg("idle", mark=now_ms()); hold()
check("W9 no event dir -> unchanged, no WARN", r.finish(), [Q("n1?"), Q("n2?"), DONE])

# W11. A watcher re-armed after a question was interrupted (Esc, then a new
#      instruction): the pre has no post and no start after it, and this
#      watcher never saw the idle in between. The registry's busy write, newer
#      than the pre, is the proof the dialog closed. (#44 review, P1.)
t0 = time.time()
r = Rig(pre_events=[dict(ev="pre", id="toolu_old", q="interrupted long ago?", t=t0 - 600)])
r.reg("busy", mark=now_ms()); hold(5)
check("W11 re-arm over an interrupted pre -> no ghost ASK", r.finish(), [])

# W12. Retirement sticks: a later, unrelated `waiting` does not bring the dead
#      pre back. Only the new question is reported.
r = Rig(pre_events=[dict(ev="pre", id="toolu_dead", q="dead?", t=t0 - 600)])
r.reg("busy", mark=now_ms()); hold()
r.tx_line(prompt("go")); r.event("pre", "toolu_new", "new?"); r.tx_line(use("toolu_new", "new?"))
r.reg("waiting", "input needed", now_ms()); hold()
check("W12 retired pre stays retired under a new wait", r.finish(), [Q("new?")])

# W13. Re-armed while the worker sits on a permission prompt, with an Esc'd
#      question from before on disk: the first sighting is `attn`, and the old
#      pre is not the dialog on screen. ATTN only, no ghost. (#44 re-check, D.)
ATTN = "ATTN " + NAME
r = Rig(pre_events=[dict(ev="pre", id="toolu_d", q="old d?", t=t0 - 600)])
r.reg("waiting", "permission prompt", now_ms()); hold(3)
r.reg("busy", mark=now_ms()); hold(3)
check("W13 re-arm on attn over an interrupted pre -> ATTN, no ghost ASK", r.finish(), [ATTN])

# W14. A real question still open when the registry shows `attn` mid-dialog
#      (step 0 saw a permission_prompt Notification ~6 s into one): one ASK, and
#      when the registry reads `ask` again for the same call it stays one.
r = Rig()
r.reg("busy", mark=now_ms()); hold()
r.tx_line(prompt("go")); r.event("pre", "toolu_r", "real?"); r.tx_line(use("toolu_r", "real?"))
r.reg("waiting", "input needed", now_ms()); hold()
time.sleep(1.2); r.reg("waiting", "permission prompt", now_ms()); hold()
r.reg("waiting", "input needed", now_ms()); hold()
r.event("post", "toolu_r"); r.tx_line(result("toolu_r")); r.reg("busy", mark=now_ms()); hold()
r.reg("idle", mark=now_ms()); hold()
check("W14 attn mid-question -> still one ASK for it", r.finish(), [Q("real?"), ATTN, DONE])

# W15. A question that opens while the registry still reads `attn` (its pre is
#      newer than the attn mark) is reported, not cut off.
r = Rig()
r.reg("waiting", "permission prompt", now_ms()); hold()
time.sleep(1.2); r.event("pre", "toolu_f", "fresh?"); hold()
check("W15 pre newer than the attn mark -> ASK", r.finish(), [ATTN, Q("fresh?")])

# W16. Why the attn cutoff is per poll and not a raised floor: re-armed while a
#      real question shows `attn`, with the transcript not yet holding the call.
#      When the registry reads `ask` again, the event still knows the question.
#      A floor raised on attn would leave only the registry, which here can
#      give a bare ASK.
r = Rig(pre_events=[dict(ev="pre", id="toolu_o", q="open?", t=time.time() - 3)])
r.reg("waiting", "permission prompt", now_ms()); hold(3)
r.reg("waiting", "input needed", now_ms()); hold(3)
check("W16 attn seen first mid-question -> the later ASK keeps its question", r.finish(), [ATTN, Q("open?")])

# W10. A torn line (a hook killed mid-write) costs that line only.
r = Rig()
r.reg("busy", mark=now_ms()); hold()
r.event(None, raw='{"t": 1, "ev": "pre", "id": "toolu_tor'); r.event("pre", "toolu_ok", "intact?"); hold()
check("W10 torn event line skipped, the next one read", r.finish(), [Q("intact?")])


# WS. --stamp on the event path (#39, #49 review): the ASK a hook event produces is
#     stamped with the hook's own `t`, when the question was asked, not when the
#     line was printed. The pre is dated 90 s back, so a print-time stamp would miss.
t_asked = time.time() - 90
r = Rig(args=("--stamp",))
r.reg("busy", mark=int((t_asked - 5) * 1000)); hold()  # older than the pre, so it can't retire it
r.event("pre", "toolu_ws", "stamped?", t=t_asked); hold()
r.event("post", "toolu_ws"); hold()
r.reg("idle", mark=now_ms()); hold()
check("WS --stamp: the event-path ASK carries the hook's asked time", r.finish(),
      ['%s @%s -- "stamped?"' % (ASK, time.strftime("%H:%M:%S", time.localtime(t_asked))), DONE])

# WS2-WS3. A hook event's `t` is data, not a promise (#49 review 2). Under --stamp an
#     out-of-range one (1e30) used to kill the watcher inside time.localtime, and the
#     event never retires, so every re-arm died the same way. A `t` outside the week
#     window wait_age uses gets no stamp: the line prints bare, the watcher lives on.
for tag, bad in (("WS2", 1e30), ("WS3", time.time() - 8 * 86400)):
    r = Rig(args=("--stamp",))
    r.reg("busy", mark=int((min(bad, time.time()) - 5) * 1000) if bad < 1e12 else now_ms() - 1000); hold()
    r.event("pre", "toolu_" + tag, "bad clock?", t=bad); hold()
    r.event("post", "toolu_" + tag); hold()
    r.reg("idle", mark=now_ms()); hold()
    got = r.finish()
    check("%s --stamp, hook t=%r -> the ASK prints without a stamp and the watcher survives to DONE" % (tag, bad),
          [g for g in got if not g.startswith("WARN")][-1:], [DONE])
    check("%s ... and no ASK line carries a stamp" % tag, [g for g in got if g.startswith("ASK") and " @" in g], [])

# WS4. The STILL ASK repeats the stamp its ASK printed (#49 review 3). The event-path
#     ASK prints from the hook's `t` before the transcript shows the call; the
#     registry's mark lands a moment later. Here they straddle a second boundary
#     (t at .95 s, the mark 0.3 s on), so a reminder that re-derived its time from
#     the mark would read one second later than the ASK.
base = int(time.time()) - 30 + 0.95
r = Rig(args=("--stamp", "--remind", "1", "--remind-max", "1"))
r.reg("busy", mark=int((base - 5) * 1000)); hold()
r.event("pre", "toolu_ws4", "same second?", t=base); hold()
r.reg("waiting", "input needed", int((base + 0.3) * 1000)); hold(8)
got = r.finish()
st = [g.split(" @")[1][:8] for g in got if g.startswith(("ASK", "STILL ASK")) and " @" in g]
check("WS4 the STILL ASK carries the stamp its ASK printed",
      (len(st) >= 2, len(set(st))), (True, 1))

# --- the hook itself -------------------------------------------------------
def hook(payload, env_dir):
    env = {k: v for k, v in os.environ.items() if k != "AGENT_TOOLKIT_EVENTS"}
    if env_dir is not None:
        env["AGENT_TOOLKIT_EVENTS"] = env_dir
    p = subprocess.run([sys.executable, HOOK], input=json.dumps(payload), text=True,
                       capture_output=True, env=env)
    return p.returncode, p.stdout + p.stderr


ASKP = {"session_id": SID, "hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
        "tool_use_id": "toolu_h", "tool_input": {"questions": [
            {"question": "Which?", "header": "Pick", "options": [{"label": "SECRET-OPTION"}]}]}}

d = tempfile.mkdtemp(prefix="hook-")
root = os.path.join(d, "led.events")
rc, out = hook(ASKP, None)
check("H1 env unset -> rc 0, silent, nothing written",
      (rc, out, os.path.exists(root)), (0, "", False))

rc, out = hook(ASKP, root)
f = os.path.join(root, SID + ".jsonl")
body = open(f).read() if os.path.exists(f) else ""
rec = json.loads(body.splitlines()[0]) if body else {}
check("H2 pre -> one line with id and question, never the options",
      (rc, out, rec.get("ev"), rec.get("id"), rec.get("q"), "SECRET-OPTION" in body,
       oct(os.stat(root).st_mode & 0o777) if os.path.exists(root) else None),
      (0, "", "pre", "toolu_h", [{"question": "Which?", "header": "Pick"}], False, "0o700"))

post = dict(ASKP, hook_event_name="PostToolUse", tool_response={"answers": {"Which?": "SECRET-ANSWER"}})
hook(post, root)
body = open(f).read()
check("H3 post -> appended, the answer never recorded",
      (len(body.splitlines()), json.loads(body.splitlines()[1]).get("ev"), "SECRET-ANSWER" in body),
      (2, "post", False))

hook(dict(ASKP, tool_name="Bash"), root)
hook(dict(ASKP, session_id="../../etc/passwd"), root)
rc, out = hook({"garbage": True}, root)
rc2, out2 = subprocess.run([sys.executable, HOOK], input="not json", text=True, capture_output=True,
                           env=dict(os.environ, AGENT_TOOLKIT_EVENTS=root)).returncode, ""
check("H4 other tool, bad session id, junk payload -> nothing written, rc 0",
      (len(open(f).read().splitlines()), sorted(os.listdir(root)), rc, out, rc2),
      (2, [SID + ".jsonl"], 0, "", 0))

# H6. A directory that is not ours to write into: a symlink planted where the
#     events dir goes (another user on a shared /tmp would do this) gets nothing.
d2 = tempfile.mkdtemp(prefix="hook-")
target = os.path.join(d2, "elsewhere"); os.mkdir(target)
planted = os.path.join(d2, "led.events"); os.symlink(target, planted)
rc, out = hook(ASKP, planted)
check("H6 events path is a symlink -> rc 0, nothing written through it",
      (rc, out, os.listdir(target)), (0, "", []))
shutil.rmtree(d2, ignore_errors=True)

hook({"session_id": SID, "hook_event_name": "SessionStart", "source": "compact"}, root)
last = json.loads(open(f).read().splitlines()[-1])
check("H5 SessionStart -> a start line with its source", (last.get("ev"), last.get("source")), ("start", "compact"))
shutil.rmtree(d, ignore_errors=True)

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
