#!/usr/bin/env python3
"""Smoke check 11h -- a wait nobody answered is said again, and says what it is.

usage: watch-reminders.py <watch-workers.py>

Hermetic in the same way as 11g's watch-waits.py: a fake HOME and
CLAUDE_CONFIG_DIR, and a record pid that is this process (or a child it kills),
so nothing outlives the run. Three groups:

  R  reminders  -- STILL lines while a worker stays blocked: cadence, backoff
                   cap, --remind 0, the age, idle/GONE/torn, a busy flicker that
                   must neither restart the clock nor print a fresh ASK.
  H  hints      -- what an ASK or ATTN may carry: the open question, trimmed
                   and redacted; tool NAMES only on a permission prompt; nothing
                   on a dialog the transcript cannot describe.
  C  CLI        -- the old positional form still works, the new flags parse in
                   either spelling, and bad values are a usage error, not a
                   traceback.

Exit 0 only if every case passes.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

W = sys.argv[1]
NAME, SID, CWD = "remind-probe", "11111111-2222-3333-4444-666666666666", "/remind/cwd"
POLL = 0.2
fails = 0


class Rig:
    def __init__(self, args=("--remind", "1", "--remind-max", "2"), pid=None):
        self.pid = pid or os.getpid()
        self.d = tempfile.mkdtemp(prefix="remind-")
        for sub in ("sessions", "home", "projects/-remind-cwd"):
            os.makedirs(os.path.join(self.d, sub))
        self.rec = os.path.join(self.d, "sessions", "%d.json" % self.pid)
        self.tx = os.path.join(self.d, "projects/-remind-cwd", SID + ".jsonl")
        led = os.path.join(self.d, "led.tsv")
        with open(led, "w") as fh:
            fh.write("\t".join([NAME, "L1", "L2", "spawned", SID, str(self.pid), "cmux"]) + "\n")
        env = dict(os.environ, CLAUDE_CONFIG_DIR=self.d, HOME=os.path.join(self.d, "home"))
        self.w = subprocess.Popen([sys.executable, "-u", W, led, str(POLL), *args],
                                  stdout=subprocess.PIPE, text=True, env=env)

    def reg(self, status, waiting_for=None, mark=None, raw=None):
        rec = {"pid": self.pid, "name": NAME, "sessionId": SID, "cwd": CWD, "status": status}
        if waiting_for is not None:
            rec["waitingFor"] = waiting_for
        if mark is not None:
            rec["statusUpdatedAt"] = mark
            rec["updatedAt"] = mark
        body = raw if raw is not None else json.dumps(rec)
        open(self.rec + ".tmp", "w").write(body)
        os.replace(self.rec + ".tmp", self.rec)

    def tx_line(self, line):
        with open(self.tx, "a") as fh:
            fh.write(line.rstrip("\n") + "\n")

    def finish(self):
        time.sleep(3 * POLL)
        self.w.terminate()
        out = self.w.stdout.read()
        shutil.rmtree(self.d, ignore_errors=True)
        # The EXPIRE a terminated watcher prints (11j checks it) is about the
        # watcher, not the worker this case is about.
        return [l for l in out.splitlines() if l.strip() and not l.startswith("EXPIRE ")]


def ask_use(qid, *questions):
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": qid, "name": "AskUserQuestion",
         "input": {"questions": [{"question": q, "header": "H"} for q in questions]}}]}})


def tool_use(tid, name, inp):
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": tid, "name": name, "input": inp}]}})


def result(qid):
    return json.dumps({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": qid, "content": "answered"}]}})


def prompt(text):
    return json.dumps({"type": "user", "message": {"role": "user", "content": text}})


def check(label, ok, got=None, want=None):
    global fails
    fails += not ok
    print(("PASS " if ok else "FAIL ") + label)
    if not ok:
        if want is not None:
            print("   want:", want)
        print("   got: ", got)


def match(label, got, patterns):
    """Every line matches its pattern, in order, and there are exactly as many."""
    ok = len(got) == len(patterns) and all(re.fullmatch(p, g) for p, g in zip(patterns, got))
    check(label, ok, got, patterns)


def hold(seconds):
    time.sleep(seconds)


def ms_now():
    return int(time.time() * 1000)


N = re.escape(NAME)
ASK = "ASK  " + N
ATTN = "ATTN " + N
DONE, CLEAR, GONE = "DONE " + N, "CLEAR " + N, "GONE " + N


def still(tag, hint=""):
    return r"STILL %s %s \d+[smh](?:\d\dm)?%s" % (tag, N, hint)


SQ = lambda q: ' -- "%s"' % re.escape(q)  # noqa: E731

# ---------------------------------------------------------------- R: reminders

# R1. Cadence and cap: --remind 1 --remind-max 2 -> reminders at ~1 s, ~3 s,
#     ~5 s after the ASK (1, then 2, then capped at 2). Then the answer, and the
#     transition out still reports as it always did.
r = Rig()
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("q1", "Ship it?"))
r.reg("waiting", "input needed", ms_now()); hold(5.9)
r.tx_line(result("q1")); r.reg("busy", mark=ms_now()); hold(0.6)
r.reg("idle", mark=ms_now())
got = r.finish()
match("R1 ask held ~6 s -> ASK, three STILL, DONE", got,
      [ASK + SQ("Ship it?")] + [still("ASK ", SQ("Ship it?"))] * 3 + [DONE])
ages = [int(re.search(r" (\d+)s", g).group(1)) for g in got if g.startswith("STILL")]
check("R1b ages climb 1 s, 3 s, 5 s (+-1)", len(ages) == 3 and
      all(abs(a - w) <= 1 for a, w in zip(ages, (1, 3, 5))), ages, [1, 3, 5])

# R2. --remind 0 turns reminders off: the old watcher, line for line.
r = Rig(args=("--remind", "0"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("q1", "Ship it?"))
r.reg("waiting", "input needed", ms_now()); hold(3)
r.reg("idle", mark=ms_now())
match("R2 --remind 0 -> no STILL", r.finish(), [ASK + SQ("Ship it?"), CLEAR])

# R3. The 2026-12-04 shape: the registry flickers busy <-> waiting while the SAME
#     dialog stays open. One ASK, however many flickers, and the reminder clock
#     runs on from the first report -- the age keeps climbing, never resets.
r = Rig(args=("--remind", "2", "--remind-max", "2"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("f1", "Which branch?"))
for _ in range(4):
    r.reg("waiting", "input needed", ms_now()); hold(0.6)
    r.reg("busy", mark=ms_now()); hold(0.5)
r.reg("waiting", "input needed", ms_now()); hold(1.4)
got = r.finish()
match("R3 four busy flickers, same open call -> one ASK + reminders only", got,
      [ASK + SQ("Which branch?")] + [still("ASK ", SQ("Which branch?"))] * 2)
ages = [int(re.search(r" (\d+)s", g).group(1)) for g in got if g.startswith("STILL")]
check("R3b the clock did not restart on a flicker (last age >= 4 s)",
      bool(ages) and ages[-1] >= 4, ages)

# R3c. Flickers must not reset the backoff either: with --remind 1 --remind-max
#      4 the reminders land at ~1, ~3, ~7 s however often the registry flickers.
r = Rig(args=("--remind", "1", "--remind-max", "4"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("f1", "Flicker?"))
t0 = time.time()
while time.time() - t0 < 7.6:
    r.reg("waiting", "input needed", ms_now()); hold(0.9)
    r.reg("busy", mark=ms_now()); hold(0.25)
r.reg("waiting", "input needed", ms_now()); hold(0.8)
got = r.finish()
ages = [int(re.search(r" (\d+)s", g).group(1)) for g in got if g.startswith("STILL")]
check("R3c backoff survives flickers: ages ~1, 3, 7 (+-1)", got[:1] == ["ASK  " + NAME + ' -- "Flicker?"']
      and len(ages) == 3 and all(abs(a - w) <= 1 for a, w in zip(ages, (1, 3, 7))), got)

# R3d. --remind above --remind-max: the floor is --remind, never below it.
r = Rig(args=("--remind", "2", "--remind-max", "1"))
r.reg("waiting", "input needed", ms_now()); hold(4.7)
got = r.finish()
ages = [int(re.search(r" (\d+)s", g).group(1)) for g in got if g.startswith("STILL")]
check("R3d remind 2 > max 1 -> ages 2, 4 (+-1), not every second", len(ages) == 2
      and all(abs(a - w) <= 1 for a, w in zip(ages, (2, 4))), got)

# R4. A flicker that comes back on a DIFFERENT open call is a new question.
r = Rig(args=("--remind", "30"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("g1", "First?"))
r.reg("waiting", "input needed", ms_now()); hold(0.6)
r.tx_line(result("g1")); r.reg("busy", mark=ms_now()); hold(0.5)
r.tx_line(ask_use("g2", "Second?")); r.reg("waiting", "input needed", ms_now()); hold(0.6)
match("R4 busy, then a new call -> a second ASK", r.finish(),
      [ASK + SQ("First?"), ASK + SQ("Second?")])

# R5. A flicker whose open id is unknown still reports, as before this existed:
#     suppression needs POSITIVE evidence that it is the same question.
#     The mark does not move on the return, so new_wait cannot rescue a wrongly
#     suppressed ASK a poll later: same_question alone decides.
r = Rig(args=("--remind", "30"))
r.reg("busy", mark=ms_now()); hold(0.6)
m = ms_now(); r.reg("waiting", "input needed", m); hold(0.6)
r.reg("busy", mark=ms_now()); hold(0.6)
r.reg("waiting", "input needed", m); hold(0.6)
match("R5 no transcript, ask/busy/ask, same mark -> two ASK", r.finish(), [ASK, ASK])

# R5b. The review's t3: a BARE ask (call not yet in the transcript), answered
#      before any poll saw it open, then a new turn and a new question with no
#      idle observed between. The new question must get its own ASK -- a bare
#      ASK anchors nothing, so it cannot vouch for the next turn's first call.
r = Rig(args=("--remind", "0"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); m = ms_now(); r.reg("waiting", "input needed", m); hold(0.6)
r.tx_line(ask_use("q1", "First?")); r.tx_line(result("q1")); r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("next turn")); r.tx_line(ask_use("q2", "Second question?"))
r.reg("waiting", "input needed", m); hold(0.6)
match("R5b bare ASK, turn reset, new call -> its own ASK", r.finish(),
      [ASK, ASK + SQ("Second question?")])

# R5c. An ANCHORED late copy is absorbed: ASK q1 (seen), q1 answered and the
#      registry waits again before q2 reaches the transcript (a bare ASK about
#      q2), a flicker, then q2 lands. q2 is the question that bare ASK was
#      about -- no third line.
r = Rig(args=("--remind", "0"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("q1", "One?")); r.reg("waiting", "input needed", ms_now()); hold(0.6)
r.tx_line(result("q1")); m = ms_now(); r.reg("waiting", "input needed", m); hold(0.6)
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(ask_use("q2", "Two?")); r.reg("waiting", "input needed", m); hold(0.6)
match("R5c anchored late copy after a flicker -> absorbed", r.finish(), [ASK + SQ("One?"), ASK])

# R5d. The same, but the call after q1 was answered unseen and a THIRD call is
#      the one open: that is not the late copy, it is a new question.
r = Rig(args=("--remind", "0"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("q1", "One?")); r.reg("waiting", "input needed", ms_now()); hold(0.6)
r.tx_line(result("q1")); m = ms_now(); r.reg("waiting", "input needed", m); hold(0.6)
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(ask_use("q2", "Two?")); r.tx_line(result("q2")); r.tx_line(ask_use("q3", "Three?"))
r.reg("waiting", "input needed", m); hold(0.6)
match("R5d not the next call -> a new ASK", r.finish(), [ASK + SQ("One?"), ASK, ASK + SQ("Three?")])

# R6. The hint the transcript had not written when the ASK went out arrives on
#     the reminder: registry first, tool_use a second later.
r = Rig()
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.reg("waiting", "input needed", ms_now()); hold(0.6)
r.tx_line(ask_use("late", "Late question?")); hold(1.2)
match("R6 bare ASK, then STILL carrying the hint", r.finish(),
      [ASK, still("ASK ", SQ("Late question?"))])

# R7. The age is the registry's, not the watcher's: a wait already five minutes
#     old when first seen (a re-armed watcher) is reminded as such.
r = Rig()
r.reg("waiting", "input needed", ms_now() - 300_000); hold(1.6)
match("R7 statusUpdatedAt 5 min ago -> first STILL says 5m", r.finish(),
      [ASK, r"STILL ASK  %s 5m" % N])

# R8. A mark in the future, or in seconds rather than ms, is not trusted beyond
#     what it can honestly say.
r = Rig()
r.reg("waiting", "input needed", ms_now() + 3_600_000); hold(1.6)
match("R8 a future mark -> age from first sight, not negative", r.finish(),
      [ASK, r"STILL ASK  %s [12]s" % N])
r = Rig()
r.reg("waiting", "input needed", int(time.time()) - 120); hold(1.6)
match("R8b a mark in seconds -> read as seconds", r.finish(), [ASK, r"STILL ASK  %s 2m" % N])

# R9. Idle ends the wait: no reminder after CLEAR, even if the worker blocks
#     again later on the same name (that is a NEW wait with its own ASK).
r = Rig()
r.reg("busy", mark=ms_now()); hold(0.6)
r.reg("waiting", "permission prompt", ms_now()); hold(0.6)
r.reg("idle", mark=ms_now()); hold(2.5)
match("R9 attn -> idle -> silence", r.finish(), [ATTN, CLEAR])

# R10. A worker that dies mid-wait gets its GONE and is never reminded again.
victim = subprocess.Popen(["sleep", "60"])
r = Rig(pid=victim.pid)
r.reg("busy", mark=ms_now()); hold(0.6)
r.reg("waiting", "input needed", ms_now()); hold(0.4)
victim.kill(); victim.wait(); hold(2.5)
match("R10 pid death mid-wait -> GONE, no STILL", r.finish(), [ASK, GONE])

# R11. A torn read mid-wait is held: no GONE, no fresh ASK, reminders resume.
r = Rig()
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("t1", "Torn?"))
m = ms_now(); r.reg("waiting", "input needed", m); hold(0.5)
r.reg(None, raw='{"pid": 1'); hold(0.8)
r.reg("waiting", "input needed", m); hold(0.8)
match("R11 torn read mid-wait -> one ASK, one STILL", r.finish(),
      [ASK + SQ("Torn?"), still("ASK ", SQ("Torn?"))])

# R12. ATTN is reminded too, and an unrecognised waitingFor keeps naming itself.
r = Rig()
r.reg("busy", mark=ms_now()); hold(0.6)
r.reg("waiting", "brand new thing", ms_now()); hold(1.4)
match("R12 unknown waitingFor -> ATTN + STILL ATTN, both naming it", r.finish(),
      [ATTN + " -- unrecognised waitingFor 'brand new thing'",
       still("ATTN", " -- unrecognised waitingFor 'brand new thing'")])

# R13. A long wait is never silent: with --remind-max 1, five reminders in ~5 s.
r = Rig(args=("--remind", "1", "--remind-max", "1"))
r.reg("waiting", "dialog open", ms_now()); hold(5.6)
got = r.finish()
check("R13 cap 1 s over 5.6 s -> 5 STILL ATTN (+-1)",
      got[:1] == ["ATTN " + NAME] and 4 <= sum(g.startswith("STILL ATTN") for g in got) <= 6, got)

# R14. #39, seen live on 2026-12-04: the question was answered and the worker had
#      moved on, but the registry still said `input needed` -- and a STILL ASK
#      quoted the answered question. When the transcript, written well after the
#      registry's wait began, shows that question answered and nothing else open,
#      the wait is over: no STILL, and the DONE still comes.
r = Rig(args=("--remind", "3", "--remind-max", "3"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("c1", "Can I commit YVWA7Y (be-cors)?"))
m = ms_now(); r.reg("waiting", "input needed", m); hold(0.6)
r.tx_line(result("c1")); hold(2.0)  # answered; the registry has not caught up
r.tx_line(tool_use("b1", "Bash", {"command": "git commit"})); r.tx_line(result("b1"))
hold(2.6)  # past --remind: a reminder here would be the #39 line
r.reg("busy", mark=ms_now()); hold(0.6)
r.reg("idle", mark=ms_now())
match("R14 answered question, registry stale -> ASK, no STILL, DONE", r.finish(),
      [ASK + SQ("Can I commit YVWA7Y (be-cors)?"), DONE])

# R14b. The control: the registry is AHEAD of the transcript on a new question --
#       q1 answered, the worker waits again, and nothing is written after the
#       new wait began. No evidence the wait is over, so it is reported.
r = Rig(args=("--remind", "30"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("d1", "First?"))
r.reg("waiting", "input needed", ms_now()); hold(0.6)
r.tx_line(result("d1")); r.reg("busy", mark=ms_now()); hold(2.5)
r.reg("waiting", "input needed", ms_now()); hold(1.0)
match("R14b registry ahead of the transcript -> the new wait is still an ASK", r.finish(),
      [ASK + SQ("First?"), ASK])

# R14d. Review of #41: another tool call still open blocks the verdict. A dialog
#       registering as `input needed` that is not an AskUserQuestion would sit
#       on a call of its own; a later transcript write must not hide it behind
#       the earlier, answered question.
r = Rig(args=("--remind", "3", "--remind-max", "3"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("g1", "Earlier?")); r.tx_line(result("g1"))
r.tx_line(tool_use("x1", "mcp__srv__elicit", {"q": "x"}))
m = ms_now(); r.reg("waiting", "input needed", m); hold(2.4)
r.tx_line(prompt("a peer message lands mid-wait")); hold(1.4)
got = r.finish()
check("R14d an open non-Ask call -> the wait is still reported and reminded",
      bool(got) and got[0].startswith("ASK  " + NAME) and any(g.startswith("STILL ASK") for g in got), got)

# R14c. An empty or missing waitingFor (what #39 guessed a background agent
#       writes) is never an ASK and never a STILL ASK.
r = Rig()
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("e1", "Old?")); r.tx_line(result("e1"))
r.reg("waiting", "", ms_now()); hold(1.4)
got = r.finish()
check("R14c empty waitingFor -> no ASK, no STILL ASK", bool(got) and not
      [g for g in got if g.startswith("ASK") or g.startswith("STILL ASK")], got)

# S. --stamp (#39): ASK and STILL ASK carry the watcher's wall clock, so a line that
#    reached its reader late says how late. The stamp is the time the question was
#    ASKED, the same on every reminder for it. Opt-in, so a watcher armed without it
#    prints exactly what it printed before. The stamp sits after the fixed fields
#    and before the ` -- "<q>"` hint, so a reader that splits on whitespace for the
#    name and the age, or takes the hint with ` -- "(.*)"$`, reads the same values.
STAMP = r" @\d\d:\d\d:\d\d"


def stamped_run(args):
    r = Rig(args=args)
    r.reg("busy", mark=ms_now()); hold(0.6)
    r.tx_line(prompt("go")); r.tx_line(ask_use("s1", "Stamp me?"))
    asked = time.time()
    r.reg("waiting", "input needed", int(asked * 1000)); hold(1.6)
    return r.finish(), asked


def stamp_epoch(line, near):
    """The epoch second a line's @HH:MM:SS names, taken on the day of `near`."""
    m = re.search(r" @(\d\d:\d\d:\d\d)(?: |$)", line)
    if not m:
        return None
    day = time.strftime("%Y-%m-%d ", time.localtime(near))
    return time.mktime(time.strptime(day + m.group(1), "%Y-%m-%d %H:%M:%S"))


got, asked = stamped_run(("--remind", "1", "--remind-max", "2", "--stamp"))
match("S1 --stamp: ASK and STILL ASK carry @HH:MM:SS before the hint", got,
      [ASK + STAMP + SQ("Stamp me?"), r"STILL ASK  %s \d+[smh](?:\d\dm)?%s%s" % (N, STAMP, SQ("Stamp me?"))])
eps = [stamp_epoch(g, asked) for g in got]
check("S1b the stamp is when the question was asked, and STILL ASK repeats it unchanged",
      len(eps) == 2 and None not in eps and eps[0] == eps[1] and abs(eps[0] - asked) < 1.5, (got, asked))
r = Rig(args=("--remind", "1", "--remind-max", "2", "--stamp"))
old = time.time() - 300
r.reg("waiting", "input needed", int(old * 1000)); hold(1.0)
got1 = r.finish()
e = stamp_epoch(got1[0], old) if got1 else None
check("S1c a re-armed watcher's ASK for a question open 5 min is stamped 5 min ago, not now",
      bool(got1) and got1[0].startswith("ASK  " + NAME + " @") and e is not None and abs(e - old) < 1.5, (got1, old))
check("S2 an old reader still gets name, age and hint from stamped lines",
      len(got) == 2 and got[0].split()[0] == "ASK" and got[0].split()[1] == NAME
      and got[1].split()[:3] == ["STILL", "ASK", NAME] and re.fullmatch(r"\d+[smh](?:\d\dm)?", got[1].split()[3])
      and all(re.search(r' -- "(.*)"$', g).group(1) == "Stamp me?" for g in got)
      and all(g.startswith(("ASK", "STILL ASK")) for g in got), got)
got, _ = stamped_run(("--remind", "1", "--remind-max", "2"))
match("S3 without --stamp: the lines are exactly the old ones", got,
      [ASK + SQ("Stamp me?"), still("ASK ", SQ("Stamp me?"))])
r = Rig(args=("--remind", "1", "--remind-max", "2", "--stamp"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.reg("waiting", "permission prompt", ms_now()); hold(1.4)
r.reg("idle", mark=ms_now())
match("S4 --stamp leaves ATTN, STILL ATTN and CLEAR alone", r.finish(), [ATTN, still("ATTN"), CLEAR])

# S5. No asked time known -> no stamp, never "now" posing as one (#49 review 2). A
#     registry wait with no statusUpdatedAt, no transcript call and no events.
r = Rig(args=("--remind", "1", "--remind-max", "2", "--stamp"))
r.reg("waiting", "input needed"); hold(1.6)
got = r.finish()
check("S5 no mark, no event -> ASK and STILL ASK print with no stamp",
      bool(got) and got[0] == "ASK  " + NAME and all(" @" not in g for g in got), got)

# -------------------------------------------------------------------- H: hints

# H1. A permission prompt names the pending tool -- and NEVER its arguments.
secret_cmd = "curl -H 'Authorization: Bearer abc123' https://x.example/deploy"
r = Rig()
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(tool_use("b1", "Bash", {"command": secret_cmd}))
r.reg("waiting", "permission prompt", ms_now()); hold(1.4)
got = r.finish()
match("H1 permission prompt -> tool name only", got,
      [ATTN + " -- pending Bash", still("ATTN", " -- pending Bash")])
check("H1b no byte of the arguments reached the output",
      not any(t in "\n".join(got) for t in ("curl", "Bearer", "abc123", "example")), got)

# H2. A session-limit dialog sits on no tool call: no hint, even with one pending.
r = Rig(args=("--remind", "30"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(tool_use("b1", "Bash", {"command": "ls"}))
r.reg("waiting", "dialog open", ms_now()); hold(0.6)
match("H2 dialog open -> bare ATTN", r.finish(), [ATTN])

# H3. A multi-question call is one ASK, the hint names the first and counts.
r = Rig(args=("--remind", "30"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("m1", "Which DB?", "Which region?", "Size?"))
r.reg("waiting", "input needed", ms_now()); hold(0.6)
match("H3 three questions -> first + (+2 more)", r.finish(), [ASK + SQ("Which DB? (+2 more)")])

# H4. A hostile question: control characters, an escape sequence, secrets, a
#     newline, a double quote, and far too much of it.
nasty = ("\x1b[31mDeploy\x1b[0m /Users/me/fix-watch-reminders-2026 at 0456a88aa0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5 with key sk-ant-api03-AbCdEfGhIjKlMnOpQrStUv and\n"
         "password=hunter2 or ghp_" + "a1B2" * 10 + " token: 's3cr3t value' to "
         "https://bob:pw123@host/x AKIAABCDEFGHIJKLMNOP eyJhbGciOi.eyJzdWIiOiJ4.c2lnbmF0dXJl"
         + " pad" * 60)
r = Rig(args=("--remind", "30"))
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go")); r.tx_line(ask_use("n1", nasty))
r.reg("waiting", "input needed", ms_now()); hold(0.6)
got = r.finish()
line = got[0] if got else ""
hint = line.split(' -- "', 1)[1][:-1] if ' -- "' in line else ""
check("H4a one ASK with a hint", len(got) == 1 and line.startswith("ASK  " + NAME + ' -- "'), got)
check("H4b no control characters, no escape remnant",
      all(c.isprintable() for c in line) and "[31m" not in line and "[0m" not in line, line)
leaks = [t for t in ("AbCdEfGhIjKl", "hunter2", "a1B2a1B2", "s3cr3t", "pw123", "AKIAABCD", "c2lnbmF0")
         if t in line]
check("H4c every secret redacted", not leaks, leaks)
check("H4d the honest parts survive (path segment, short sha)",
      "Deploy" in hint and "fix-watch-reminders-2026" in hint and "0456a88aa0b1" in hint, hint)
check("H4e trimmed to 120 chars, ellipsis", len(hint) <= 120 and hint.endswith("..."), len(hint))

# H5. A transcript whose AskUserQuestion input is garbage: no hint, no crash.
r = Rig()
r.reg("busy", mark=ms_now()); hold(0.6)
r.tx_line(prompt("go"))
r.tx_line(json.dumps({"type": "assistant", "message": {"content": [
    {"type": "tool_use", "id": "z1", "name": "AskUserQuestion", "input": {"questions": [7, None, {"question": 5}]}}]}}))
r.reg("waiting", "input needed", ms_now()); hold(0.6)
r.reg("idle", mark=ms_now()); hold(0.6)
match("H5 garbage input -> bare ASK, watcher alive", r.finish(), [ASK, CLEAR])

# H6. The unit under the line, imported directly: redact() alone.
spec = importlib.util.spec_from_file_location("ww", W)
ww = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ww)
if not all(hasattr(ww, f) for f in ("redact", "safe_hint", "tool_hint", "age_text")):
    # A watcher from before this check (v0.12.3) has none of these: say so as a
    # failure and go on to the CLI cases, rather than dying on an AttributeError.
    check("H6 the hint functions exist", False, "redact/safe_hint/tool_hint/age_text missing")

    class _Dead:  # every later call answers "" and its check FAILs instead of raising
        def __getattr__(self, _):
            return lambda *a, **k: ""
    ww = _Dead()
cases = [
    ("uuid 11111111-2222-3333-4444-555555555555 kept", "11111111-2222-3333-4444-555555555555"),
    ("sha 0456a88aa0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5 kept", "0456a88aa0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5"),
    ("branch feature-make-the-watcher-remind-every-two-minutes kept", "remind-every-two-minutes"),
]
ok = all(keep in ww.redact(text) for text, keep in cases)
gone = ["xoxb-1234567890-abcdefghij", "AIza" + "B" * 35, "a" * 64]
ok = ok and all(g not in ww.redact("x " + g + " y") for g in gone)
check("H6 redact keeps uuid/sha/kebab, drops slack/google/64-hex", ok,
      [ww.redact(t) for t, _ in cases] + [ww.redact(g) for g in gone])
whole = ww.safe_hint(nasty, 10_000)  # untrimmed: the secrets past the cut too
check("H6a the whole hostile text, untrimmed, leaks nothing; keys keep their label",
      "password=[redacted]" in whole and "token: [redacted]" in whole and
      not [t for t in ("AbCdEfGhIjKl", "hunter2", "a1B2a1B2", "s3cr3t", "pw123", "AKIAABCD", "c2lnbmF0")
           if t in whole] and "\x1b" not in whole, whole)
check("H6b tool_hint refuses a name that is not a name",
      ww.tool_hint(["Bash", "rm -rf /", "x" * 200]) == "pending Bash"
      and ww.tool_hint(["mcp__srv__do", "Bash", "Bash"]) == "pending mcp__srv__do, Bash"
      and ww.tool_hint([]) is None, [ww.tool_hint(["Bash", "rm -rf /"])])
check("H6c age_text", [ww.age_text(s) for s in (0, 59, 60, 3599, 3600, 3725)] ==
      ["0s", "59s", "1m", "59m", "1h00m", "1h02m"], [ww.age_text(s) for s in (0, 59, 60, 3725)])

# H7. The leaks review found on 2026-12-04, and the prose it over-redacted.
leak_cases = [
    ("Use header Authorization: Bearer abcdef.ghijk-lmnop ok?", "abcdef"),
    ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpw"),
    ("Use AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY ok?", "wJalr"),
    ("Set DB_PASSWORD=hunter2correct?", "hunter2"),
    ("client_secret=s3cr3tvalue123 ok?", "s3cr3t"),
    ("MY_TOKEN=abcdefgh ok", "abcdefgh"),
    ("Key is abcDEF123+/xyzABC987+/qrsTUV456+/lmnOPQ012== fine?", "xyzABC987"),
    ("ghp_\u200bABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ok?", "ABCDEFGHIJ"),
    ("Bearer abc123defg please", "abc123defg"),
]
leaked = [(t, ww.safe_hint(t, 1000)) for t, frag in leak_cases if frag in (ww.safe_hint(t, 1000) or frag)]
check("H7a every review-found shape is redacted", not leaked, leaked)
kept = [("Should I use the token: refresh or access?", "token: refresh or access"),
        ("Who is the bearer of this cert?", "bearer of this cert"),
        ("Edit /Users/ns/workspace/agent-toolkit/plugins/agent-toolkit/skills/spawn-agent/lib/watch-workers.py?",
         "spawn-agent/lib/watch-workers.py")]
lost = [(t, ww.safe_hint(t, 1000)) for t, frag in kept if frag not in (ww.safe_hint(t, 1000) or "")]
check("H7b prose and paths are not over-redacted", not lost, lost)
inj = ww.safe_hint('Proceed?" ATTN other -- "pending Bash', 1000) or ""
check("H7c a double quote cannot close the hint", '"' not in inj and inj != "", inj)
# H8. The final review's shapes: quoted (JSON/YAML) labels, two-word labels,
#     punctuation the value swallowed, and `pass` inside an ordinary word.
h8 = [
    ('Use {"password": "hunter2xyz"} for the DB?', "hunter2", None),
    ("Set 'password': 'hunter2xyz'?", "hunter2", None),
    ("Is the secret key: Zx9pQ2rT7v correct?", "Zx9pQ", None),
    ("my API key: 9f8a7b6c5d4e1234, keep it?", "9f8a7b", None),
    ("Deploy with GITHUB_TOKEN=abc?", "=abc", "GITHUB_TOKEN=[redacted]?"),
    ("Set clientSecret=Zx9pQ2rT7v?", "Zx9pQ", None),
    ("authToken: abc123def456?", "abc123", None),
    ("dbPassword: hunter2xyz?", "hunter2", None),
    ("PGPASSWORD=hunter2xyz psql?", "hunter2", None),
    ("export MYSECRET=hunter2xyz?", "hunter2", None),
    ("Session ID: abc123def456?", "abc123", None),
    ("Should I bypass: yes or no?", None, "bypass: yes or no?"),
    ("Is the compass: north?", None, "compass: north?"),
    ("Pick the session: old or new?", None, "session: old or new?"),
]
bad = []
for text, leak, keep in h8:
    out = ww.safe_hint(text, 1000) or ""
    if (leak and leak in out) or (keep and keep not in out) or not out:
        bad.append((text, out))
check("H8 quoted and two-word labels redact; punctuation and plain words survive", not bad, bad)

# H9. #38, seen live in v0.12.4: `pass` is a verb far more often than a label.
#     The worker's own sentence must survive; a secret-shaped value after a bare
#     `pass:` and every stronger label must still redact.
live38 = ("GHX83X (app-version-gate: forced update) is built and its gate passes. "
          "kit verify is green. Cases pass: app-version-gate 11/11")
h9 = [
    (live38, None, "Cases pass: app-version-gate 11/11"),
    ("All tests pass: yes, ship?", None, "pass: yes, ship?"),
    ("Pass: app-version-gate", None, "Pass: app-version-gate"),
    # ALL CAPS is env/config style -- a label, so it stays strong.
    ("PASS: letmein", "letmein", "PASS: [redacted]"),
    ("PASS: app-version-gate", "app-version-gate", None),
    ("Login with pass: hunter2x9?", "hunter2x9", "pass: [redacted]"),
    ("db pass='quoted'?", "quoted", None),
    ("Set pass=hunter2?", "hunter2", None),
    ("The password: correcthorse?", "correcthorse", None),
    ("passwd: abcdefgh?", "abcdefgh", None),
    # Review of #41: identifier labels and unspaced forms stay strong, as in
    # v0.12.4 -- the first version of the fix leaked every one of these.
    ("db_pass: letmein", "letmein", "db_pass: [redacted]"),
    ("DB_PASS: hunter", "hunter", None),
    ("MYSQL_PASS: letmein", "letmein", None),
    ("user_pass: abcdefgh", "abcdefgh", None),
    ("pass_word: letmein", "letmein", None),
    ("pass:letmein", "letmein", None),
    ("pass : letmein", "letmein", None),
    ('{"pass": "letmein"}', "letmein", None),
    # Four or more digits after a bare `pass:` is a PIN; a small count is prose.
    ("pass: 1234", "1234", "pass: [redacted]"),
    ("All pass: 42 tests", None, "All pass: 42 tests"),
    # Short letter+digit values are password-shaped too (review nit on #41).
    ("pass: Pa55", "Pa55", "pass: [redacted]"),
    ("wifi pass: abc1?", "abc1", None),
    # The accepted price of the rule above (review of #42): short IDs and units
    # right after a bare `pass:` redact too. Known and pinned, not a surprise.
    ("Gates pass: KC11", "KC11", "Gates pass: [redacted]"),
    ("All pass: 120s total", "120s", None),
    ("Tests pass: v1.2 ok", "v1.2", None),
    ("Checks pass: 3m12s", "3m12s", None),
    # ...and the line itself: three characters is below the floor.
    ("Gate pass: C07", None, "Gate pass: C07"),
]
bad = []
for text, leak, keep in h9:
    out = ww.safe_hint(text, 1000) or ""
    if (leak and leak in out) or (keep and keep not in out) or not out:
        bad.append((text, out))
check("H9 #38: `Cases pass: <module>` survives; secret-shaped and strong labels redact", not bad, bad)

straddle = "x" * 105 + " password=hunter2secretvalue"
th = ww.safe_hint(straddle) or ""
check("H7d redaction runs before the trim (a value cut by the trim still never leaks)",
      "hunter" not in th and len(th) <= 120, th)

# ---------------------------------------------------------------------- C: CLI


def usage_rc(*args):
    try:
        p = subprocess.run([sys.executable, W, *args], capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        # A watcher that accepted the arguments and started watching: not a usage error.
        return "ran (no usage error)", ""
    return p.returncode, p.stderr


for label, args in [
    ("no ledger", ()),
    ("unknown flag", ("led", "--bogus", "1")),
    ("flag without value", ("led", "--remind")),
    ("negative remind", ("led", "--remind", "-1")),
    ("zero remind-max", ("led", "--remind-max", "0")),
    ("nan remind", ("led", "--remind", "nan")),
    ("bad poll", ("led", "x")),
    ("three positionals", ("led", "1", "2")),
    ("--stamp with a value", ("led", "--stamp=1")),
]:
    rc, err = usage_rc(*args)
    check("C usage error: " + label, rc == 1 and err.startswith("usage:") and "Traceback" not in err,
          (rc, err.strip()[:120]))

for label, args in [
    ("legacy <ledger> <poll>", ()),
    ("--remind=1 spelling", ("--remind=1", "--remind-max=2")),
    ("flags before the poll", None),
]:
    r = Rig(args=args) if args is not None else None
    if r is None:
        # Flags first, positionals after: the parser must not care about order.
        r = Rig(args=())
        r.w.terminate(); r.w.stdout.read()
        led = os.path.join(r.d, "led.tsv")
        env = dict(os.environ, CLAUDE_CONFIG_DIR=r.d, HOME=os.path.join(r.d, "home"))
        r.w = subprocess.Popen([sys.executable, "-u", W, "--remind", "1", led, str(POLL)],
                               stdout=subprocess.PIPE, text=True, env=env)
    r.reg("waiting", "input needed", ms_now()); hold(1.5)
    got = r.finish()
    want_still = label != "legacy <ledger> <poll>"
    check("C runs: " + label, got[:1] == ["ASK  " + NAME] and
          any(g.startswith("STILL ASK") for g in got) == want_still, got)

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
