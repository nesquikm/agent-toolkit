#!/usr/bin/env python3
"""Smoke check 11j -- the flags that shape a watcher's stream, and its own end.

usage: watch-flags.py <watch-workers.py>

Hermetic like 11g and 11h: a fake HOME and CLAUDE_CONFIG_DIR, and three fake
workers whose records point at `sleep` children of this process, so each has
its own live pid and nothing outlives the run. Groups:

  X  --exclude, --sweep, --only-blocking: three workers, questions reported
     for exactly the ones not excluded, a sweep that lists only the workers
     blocked right now, and a stream with DONE, CLEAR and GONE left out.
  E  the end: --for exits on its own with an EXPIRE line, and a SIGTERM -- a
     Monitor timing out -- prints one before the watcher dies.
  C  bad values for the new flags are a usage line, never a traceback.

Exit 0 only if every case passes.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

W = sys.argv[1]
POLL = 0.2
NAMES = ("flag-a", "flag-b", "flag-c")
fails = 0


def ms_now():
    return int(time.time() * 1000)


class Rig:
    """Three workers, one ledger, one watcher."""

    def __init__(self, args=()):
        self.d = tempfile.mkdtemp(prefix="flags-")
        os.makedirs(os.path.join(self.d, "sessions"))
        os.makedirs(os.path.join(self.d, "home"))
        self.kids = {n: subprocess.Popen(["sleep", "300"]) for n in NAMES}
        self.sid = {n: "11111111-2222-3333-4444-%012d" % i for i, n in enumerate(NAMES)}
        led = os.path.join(self.d, "led.tsv")
        with open(led, "w") as fh:
            for n in NAMES:
                fh.write("\t".join([n, "L1", "L2", "spawned", self.sid[n],
                                    str(self.kids[n].pid), "cmux"]) + "\n")
        env = dict(os.environ, CLAUDE_CONFIG_DIR=self.d, HOME=os.path.join(self.d, "home"))
        self.w = subprocess.Popen([sys.executable, "-u", W, led, str(POLL), *args],
                                  stdout=subprocess.PIPE, text=True, env=env)

    def reg(self, name, status, waiting_for=None):
        pid = self.kids[name].pid
        rec = {"pid": pid, "name": name, "sessionId": self.sid[name], "cwd": "/flags",
               "status": status, "statusUpdatedAt": ms_now()}
        if waiting_for is not None:
            rec["waitingFor"] = waiting_for
        path = os.path.join(self.d, "sessions", "%d.json" % pid)
        with open(path + ".tmp", "w") as fh:
            fh.write(json.dumps(rec))
        os.replace(path + ".tmp", path)

    def kill(self, name):
        self.kids[name].kill()
        self.kids[name].wait()

    def finish(self, term=True):
        time.sleep(3 * POLL)
        if term:
            self.w.terminate()
        out = self.w.stdout.read()
        rc = self.w.wait()
        for k in self.kids.values():
            k.kill()
            k.wait()
        shutil.rmtree(self.d, ignore_errors=True)
        return [l for l in out.splitlines() if l.strip()], rc


def check(label, ok, got=None, want=None):
    global fails
    fails += not ok
    print(("PASS " if ok else "FAIL ") + label)
    if not ok:
        if want is not None:
            print("   want:", want)
        print("   got: ", got)


def body(lines):
    """The worker lines, without the EXPIRE a terminated watcher now prints."""
    return [l for l in lines if not l.startswith("EXPIRE ")]


# ---------------------------------------------------------- X: stream flags

# X1. Three workers, one excluded, all three ask: two ASK lines, none for b.
r = Rig(args=("--exclude", "flag-b", "--remind", "0"))
for n in NAMES:
    r.reg(n, "busy")
time.sleep(0.6)
for n in NAMES:
    r.reg(n, "waiting", "input needed")
time.sleep(0.8)
got, _ = r.finish()
check("X1 --exclude flag-b -> ASK for a and c only",
      sorted(body(got)) == ["ASK  flag-a", "ASK  flag-c"], got)

# X2. A comma list, and the repeated spelling, exclude the same way.
for label, args in [("comma list", ("--exclude", "flag-b,flag-c")),
                    ("repeated", ("--exclude=flag-b", "--exclude", "flag-c"))]:
    r = Rig(args=args + ("--remind", "0"))
    for n in NAMES:
        r.reg(n, "waiting", "input needed")
    time.sleep(0.8)
    got, _ = r.finish()
    check("X2 --exclude " + label + " -> only flag-a", body(got) == ["ASK  flag-a"], got)

# X3. --sweep 1: every second, one SWEEP per worker blocked RIGHT NOW -- here a
#     (asking) and c (permission), never b (busy), never the excluded one. A
#     sweep does not depend on the transition: c's ATTN was printed once, and
#     the sweep keeps listing it.
r = Rig(args=("--sweep", "1", "--remind", "0", "--exclude", "flag-b"))
r.reg("flag-a", "waiting", "input needed")
r.reg("flag-b", "waiting", "input needed")
r.reg("flag-c", "waiting", "permission prompt")
time.sleep(2.6)
got, _ = r.finish()
sweeps = [l for l in got if l.startswith("SWEEP ")]
names = {l.split()[1] for l in sweeps}
check("X3 --sweep lists only blocked, non-excluded workers, about every second",
      names == {"flag-a", "flag-c"} and 2 <= sum(l.startswith("SWEEP flag-a ask ") for l in sweeps) <= 3
      and all(re.fullmatch(r"SWEEP flag-[ac] (ask|attn) \d+s", l) for l in sweeps), got)

# X4. --only-blocking: a finishes (DONE dropped), c dies (GONE dropped), b
#     asks (kept). Exactly one line: b's ASK.
r = Rig(args=("--only-blocking", "--remind", "0"))
for n in NAMES:
    r.reg(n, "busy")
time.sleep(0.6)
r.reg("flag-a", "idle")
r.reg("flag-b", "waiting", "input needed")
r.kill("flag-c")
time.sleep(1.2)
got, _ = r.finish()
check("X4 --only-blocking -> ASK kept; DONE and GONE dropped", body(got) == ["ASK  flag-b"], got)

# X4b. The same run without the flag prints all three, so X4 is not vacuous.
r = Rig(args=("--remind", "0"))
for n in NAMES:
    r.reg(n, "busy")
time.sleep(0.6)
r.reg("flag-a", "idle")
r.reg("flag-b", "waiting", "input needed")
r.kill("flag-c")
time.sleep(1.2)
got, _ = r.finish()
check("X4b control: without the flag -> DONE, ASK and GONE",
      sorted(body(got)) == ["ASK  flag-b", "DONE flag-a", "GONE flag-c"], got)

# ----------------------------------------------------------------- E: the end

# E1. --for 1.5: the watcher ends itself, rc 0, last line an EXPIRE naming --for.
r = Rig(args=("--for", "1.5"))
r.reg("flag-a", "busy")
time.sleep(2.5)
got, rc = r.finish(term=False)
check("E1 --for -> EXPIRE ... (--for) ... re-arm, rc 0",
      rc == 0 and bool(got) and re.fullmatch(
          r"EXPIRE watcher stopped after \d+s \(--for\), 1 worker\(s\) seen; re-arm", got[-1]) is not None,
      (rc, got))

# E2. SIGTERM -- how a Monitor ends a watch -- prints an EXPIRE before dying.
r = Rig()
r.reg("flag-a", "busy")
time.sleep(0.8)
r.w.send_signal(signal.SIGTERM)
got, rc = r.finish(term=False)
check("E2 SIGTERM -> EXPIRE watcher killed ... re-arm",
      bool(got) and re.fullmatch(r"EXPIRE watcher killed after \d+s, 1 worker\(s\) seen; re-arm",
                                 got[-1]) is not None, (rc, got))

# E3. --only-blocking never hides the end: re-arming is the action.
r = Rig(args=("--only-blocking", "--for", "1"))
time.sleep(1.8)
got, rc = r.finish(term=False)
check("E3 --only-blocking keeps EXPIRE", bool(got) and got[-1].startswith("EXPIRE "), got)

# --------------------------------------------------------------------- C: CLI


def usage_rc(*args):
    try:
        p = subprocess.run([sys.executable, W, *args], capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        return "ran (no usage error)", ""
    return p.returncode, p.stderr


for label, args in [
    ("switch given a value", ("led", "--only-blocking=1")),
    ("empty exclude", ("led", "--exclude", ",")),
    ("exclude without value", ("led", "--exclude")),
    ("exclude swallowing the next flag", ("led", "--exclude", "--sweep", "600")),
    ("negative sweep", ("led", "--sweep", "-1")),
    ("nan for", ("led", "--for", "nan")),
    ("for too long", ("led", "--for", str(8 * 86400))),
]:
    rc, err = usage_rc(*args)
    check("C usage error: " + label, rc == 1 and err.startswith("usage:") and "Traceback" not in err,
          (rc, err.strip()[:120]))

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
