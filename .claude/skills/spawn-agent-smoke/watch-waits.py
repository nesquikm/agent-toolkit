#!/usr/bin/env python3
"""Smoke check 11g -- a blocked worker's NEW waits, each reported exactly once.

usage: watch-waits.py <watch-workers.py>

Hermetic: a fake HOME and CLAUDE_CONFIG_DIR, and the record's pid is this
process, so nothing outlives the run. Each case drives the watcher at a 0.2 s
poll over a registry record and a transcript, and must print exactly its lines.
The shapes are the ones measured live on 2026-11-30 (see SKILL.md 11g): a busy
leg between two questions that no poll lands in, and two parallel
AskUserQuestion calls that the registry records as ONE wait. Exit 0 only if
every case passes.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

W = sys.argv[1]
NAME, SID, CWD = "replay-probe", "11111111-2222-3333-4444-555555555555", "/replay/cwd"
POLL = 0.2
fails = 0


class Rig:
    def __init__(self):
        self.d = tempfile.mkdtemp(prefix="replay-")
        for sub in ("sessions", "home", "projects/-replay-cwd"):
            os.makedirs(os.path.join(self.d, sub))
        self.rec = os.path.join(self.d, "sessions", "%d.json" % os.getpid())
        self.tx = os.path.join(self.d, "projects/-replay-cwd", SID + ".jsonl")
        led = os.path.join(self.d, "led.tsv")
        with open(led, "w") as fh:
            fh.write("\t".join([NAME, "L1", "L2", "spawned", SID, str(os.getpid()), "cmux"]) + "\n")
        env = dict(os.environ, CLAUDE_CONFIG_DIR=self.d, HOME=os.path.join(self.d, "home"))
        self.w = subprocess.Popen([sys.executable, "-u", W, led, str(POLL)],
                                  stdout=subprocess.PIPE, text=True, env=env)

    def reg(self, status, waiting_for=None, mark=None, raw=None):
        rec = {"pid": os.getpid(), "name": NAME, "sessionId": SID, "cwd": CWD, "status": status}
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


ASK, ATTN = "ASK  " + NAME, "ATTN " + NAME
DONE, CLEAR = "DONE " + NAME, "CLEAR " + NAME


def Q(text):
    """An ASK that carries its question's hint -- the transcript had the call."""
    return '%s -- "%s"' % (ASK, text)

# 1. Back-to-back questions whose busy leg fell between two polls: the watcher
#    never sees `busy`, only a new mark and a new open question.
r = Rig()
r.reg("busy", mark=1000); hold()
r.tx_line(prompt("go")); r.tx_line(use("q1", "one?")); r.reg("waiting", "input needed", 1001); hold()
r.tx_line(result("q1")); r.tx_line(use("q2", "two?")); r.reg("waiting", "input needed", 1003); hold()
r.tx_line(result("q2")); r.reg("busy", mark=1004); hold()
r.reg("idle", mark=1005); hold()
check("1 burst, busy leg unseen -> two ASK", r.finish(), [Q("one?"), Q("two?"), DONE])

# 2. Parallel pair answered at human pace: ONE registry wait, two questions.
r = Rig()
r.reg("busy", mark=2000); hold()
r.tx_line(prompt("go")); r.tx_line(use("p1", "p1?")); r.tx_line(use("p2", "p2?"))
r.reg("waiting", "input needed", 2001); hold()
r.tx_line(result("p1")); hold()          # registry untouched; p2 now on screen
r.tx_line(result("p2")); r.reg("busy", mark=2002); hold()
r.reg("idle", mark=2003); hold()
check("2 parallel pair, no registry write -> two ASK", r.finish(), [Q("p1?"), Q("p2?"), DONE])

# 3. A stale wait read for many polls, with unrelated transcript growth: once.
r = Rig()
r.reg("busy", mark=3000); hold()
r.tx_line(prompt("go")); r.tx_line(use("s1", "s?")); r.reg("waiting", "input needed", 3001); hold(10)
r.tx_line(json.dumps({"type": "system", "content": "noise"})); hold(5)
check("3 stale wait, 15 polls -> one ASK", r.finish(), [Q("s?")])

# 4. Mark moves before the transcript does (absorb): one ASK, not two.
r = Rig()
r.reg("busy", mark=4000); hold()
r.tx_line(prompt("go")); r.tx_line(use("a1", "a1?")); r.reg("waiting", "input needed", 4001); hold()
r.tx_line(result("a1")); r.reg("waiting", "input needed", 4003); hold()   # tool_use not yet written
r.tx_line(use("a2", "a2?")); hold()                                       # ... now it is
check("4 transcript late -> the late id is absorbed", r.finish(), [Q("a1?"), ASK])

# 5. Torn read in the middle of a wait: held, not re-reported, no GONE.
r = Rig()
r.reg("busy", mark=5000); hold()
r.tx_line(prompt("go")); r.tx_line(use("t1", "t?")); r.reg("waiting", "input needed", 5001); hold()
r.reg(None, raw='{"pid": 1'); hold()
r.reg("waiting", "input needed", 5001); hold()
check("5 torn read mid-wait -> one ASK", r.finish(), [Q("t?")])

# 6. ATTN -> ATTN with a new mark (two permission prompts, leg unseen).
r = Rig()
r.reg("busy", mark=6000); hold()
r.reg("waiting", "permission prompt", 6001); hold()
r.reg("waiting", "permission prompt", 6003); hold()
r.reg("busy", mark=6004); hold(); r.reg("idle", mark=6005); hold()
check("6 attn, new mark -> two ATTN", r.finish(), [ATTN, ATTN, DONE])

# 7. A record with no statusUpdatedAt and no transcript: exactly the old watcher.
r = Rig()
r.reg("busy"); hold()
r.reg("waiting", "input needed"); hold()
r.reg("waiting", "input needed"); hold()
r.reg("busy"); hold(); r.reg("idle"); hold()
check("7 no mark, no transcript -> old behaviour", r.finish(), [ASK, DONE])

# 8. A finished turn's questions do not leak into the next turn.
r = Rig()
r.reg("busy", mark=8000); hold()
r.tx_line(prompt("first")); r.tx_line(use("old", "old?")); r.reg("waiting", "input needed", 8001); hold()
r.tx_line(result("old")); r.reg("busy", mark=8002); hold()
r.tx_line(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}}))
r.reg("idle", mark=8003); hold()
r.tx_line(prompt("second")); r.reg("busy", mark=8004); hold()
r.tx_line(use("n1", "n1?")); r.tx_line(use("n2", "n2?")); r.reg("waiting", "input needed", 8005); hold()
r.tx_line(result("n1")); hold()
check("8 new turn, new pair -> ASK per question", r.finish(), [Q("old?"), DONE, Q("n1?"), Q("n2?")])

# 9. A transcript that is garbage: degrades to the mark, never kills the watcher.
r = Rig()
r.reg("busy", mark=9000); hold()
r.tx_line("{not json"); r.tx_line('{"type":"assistant","message":{"content":[{"type":"tool_use"}]}}')
r.tx_line('{"type":"user","message":{"content":[7, null, {"type":"tool_result"}]}}')
r.reg("waiting", "input needed", 9001); hold()
r.reg("waiting", "input needed", 9002); hold()
r.reg("busy", mark=9003); hold(); r.reg("idle", mark=9004); hold()
check("9 garbage transcript -> marks still work", r.finish(), [ASK, ASK, DONE])


# 10. The registry's wait reaches disk before the call does (measured live): the
#     first ASK has no question id, the id fills in a poll later, and the SECOND
#     parallel call must still be reported -- the filled-in id is not a new one,
#     but the one after it is.
r = Rig()
r.reg("busy", mark=10000); hold()
r.tx_line(prompt("go")); r.reg("waiting", "input needed", 10001); hold()
r.tx_line(use("x1", "x1?")); r.tx_line(use("x2", "x2?")); hold()
r.tx_line(result("x1")); hold()
r.tx_line(result("x2")); r.reg("busy", mark=10002); hold(); r.reg("idle", mark=10003); hold()
check("10 registry before transcript, then a parallel pair -> two ASK", r.finish(), [ASK, Q("x2?"), DONE])

# A. The registry's wait lands first (ASK with no id); before the next poll the
#    transcript gains a whole parallel pair AND the first answer. The open call
#    is then x2 -- a new question, not the late id of the first ASK.
r = Rig()
r.reg("busy", mark=11000); hold()
r.tx_line(prompt("go")); r.reg("waiting", "input needed", 11001); hold()
r.tx_line(use("x1", "x1?")); r.tx_line(use("x2", "x2?")); r.tx_line(result("x1")); hold()
r.tx_line(result("x2")); r.reg("busy", mark=11002); hold(); r.reg("idle", mark=11003); hold()
check("A late transcript already past the first call -> two ASK", r.finish(), [ASK, Q("x2?"), DONE])

# A2. The same, with an earlier question in the same turn already covered.
r = Rig()
r.reg("busy", mark=12000); hold()
r.tx_line(prompt("go")); r.tx_line(use("q0", "q0?")); r.reg("waiting", "input needed", 12001); hold()
r.tx_line(result("q0")); r.reg("waiting", "input needed", 12003); hold()
r.tx_line(use("x1", "x1?")); r.tx_line(use("x2", "x2?")); r.tx_line(result("x1")); hold()
r.tx_line(result("x2")); r.reg("busy", mark=12004); hold(); r.reg("idle", mark=12005); hold()
check("A2 same, after an earlier question -> three ASK", r.finish(), [Q("q0?"), ASK, Q("x2?"), DONE])

# B. A plain-text user record mid-dialog (a message arriving) is not a new turn.
r = Rig()
r.reg("busy", mark=13000); hold()
r.tx_line(prompt("go")); r.tx_line(use("b1", "b1?")); r.tx_line(use("b2", "b2?"))
r.reg("waiting", "input needed", 13001); hold()
r.tx_line(prompt("a message from somewhere")); r.tx_line(result("b1")); hold()
r.tx_line(result("b2")); r.reg("busy", mark=13002); hold(); r.reg("idle", mark=13003); hold()
check("B text record mid-dialog -> still two ASK", r.finish(), [Q("b1?"), Q("b2?"), DONE])

# D. The registry rewrites the same wait under the same open call: one ASK.
r = Rig()
r.reg("busy", mark=14000); hold()
r.tx_line(prompt("go")); r.tx_line(use("d1", "d1?")); r.reg("waiting", "input needed", 14001); hold()
r.reg("waiting", "input needed", 14002); hold()
r.tx_line(result("d1")); r.reg("busy", mark=14003); hold(); r.reg("idle", mark=14004); hold()
check("D same call, mark moved -> one ASK", r.finish(), [Q("d1?"), DONE])

# F1. An orphaned call (never answered: a killed turn) in a continued session
#     must not pin the open id. A new turn's pair still gets two ASK.
r = Rig()
r.reg("busy", mark=15000); hold()
r.tx_line(prompt("first")); r.tx_line(use("dead", "never answered?")); hold()
r.reg("idle", mark=15001); hold()
r.tx_line(prompt("second")); r.reg("busy", mark=15002); hold()
r.tx_line(use("n1", "n1?")); r.tx_line(use("n2", "n2?")); r.reg("waiting", "input needed", 15003); hold()
r.tx_line(result("n1")); hold()
r.tx_line(result("n2")); r.reg("busy", mark=15004); hold(); r.reg("idle", mark=15005); hold()
check("F1 orphan, then a pair -> two ASK", r.finish(), [DONE, Q("n1?"), Q("n2?"), DONE])

# F2. The same orphan, then two sequential questions with the busy leg unseen.
r = Rig()
r.reg("busy", mark=16000); hold()
r.tx_line(prompt("first")); r.tx_line(use("dead", "never answered?")); hold()
r.reg("idle", mark=16001); hold()
r.tx_line(prompt("second")); r.reg("busy", mark=16002); hold()
r.tx_line(use("s1", "s1?")); r.reg("waiting", "input needed", 16003); hold()
r.tx_line(result("s1")); r.tx_line(use("s2", "s2?")); r.reg("waiting", "input needed", 16005); hold()
r.tx_line(result("s2")); r.reg("busy", mark=16006); hold(); r.reg("idle", mark=16007); hold()
check("F2 orphan, then two sequential, leg unseen -> two ASK", r.finish(), [DONE, Q("s1?"), Q("s2?"), DONE])

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
