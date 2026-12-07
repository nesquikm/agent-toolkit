#!/usr/bin/env python3
"""Smoke check 13 -- lib/atk.py, the scripted spawn-agent, without spawning anything.

usage: atk-cli.py <plugin root>/skills/spawn-agent

G cases run `atk.py spawn --dry-run` under a fake caller slot and a scratch TMPDIR,
so the guards and the ledger checks run for real and nothing is placed or written.
D cases compare the dry-run launch with the launch lines in the host files, so
the CLI cannot drift from the documented line. B cases run close's B15 logic on a
real process tree of sleepers (no claude anywhere): it must signal exactly the
tree it walked, skip a pid whose start time does not match, and only list an
orphan. Run it from inside a Claude Code session: the ledger cases need me.py to
name the caller. Exit 0 only if every case passes.
"""
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

SK = os.path.abspath(sys.argv[1])
ATK = os.path.join(SK, "lib", "atk.py")
fails = 0
tmp = tempfile.mkdtemp(prefix="atk-cli-")
SLOT = "AAAAAAAA-0000-4000-8000-000000000013"


def check(label, ok, detail=""):
    global fails
    fails += not ok
    print(("PASS " if ok else "FAIL ") + label)
    if not ok and detail:
        print("   " + str(detail).replace("\n", "\n   "))


def env(**kw):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("CMUX_", "HERDR_"))}
    e.update(TMPDIR=tmp, CMUX_SURFACE_ID=SLOT, CMUX_WORKSPACE_ID="WS-FAKE")
    e.update(kw)
    return e


def atk(*args, **kw):
    p = subprocess.run([sys.executable, ATK] + list(args), capture_output=True, text=True, env=env(**kw))
    return p.returncode, p.stdout, p.stderr


repo = os.path.join(tmp, "repo")
os.makedirs(os.path.join(repo, ".git"))
notrepo = os.path.join(tmp, "plain")
os.makedirs(notrepo)
root = os.path.join(tmp, "root")
os.makedirs(root)
inside = os.path.join(root, "inside")
os.makedirs(os.path.join(inside, ".git"))
os.symlink(repo, os.path.join(root, "link-out"))       # a link inside root to a repo outside it
os.symlink(root, os.path.join(tmp, "root-link"))       # root reached through a link
led_dir = os.path.join(tmp, "spawn-agent")
LED = os.path.join(led_dir, SLOT + ".tsv")
OWN = os.path.join(led_dir, SLOT + ".owner")

# --- guards ---------------------------------------------------------------------
rc, out, err = atk("spawn", "Bad_Name", repo, "--dry-run")
check("G1 a name outside [a-z][a-z0-9_-] -> refused", rc == 1 and "bad name" in err, err)
rc, out, err = atk("spawn", "w1", notrepo, "--dry-run")
check("G2 REPO not a git checkout -> refused", rc == 1 and "git checkout" in err, err)
q = os.path.join(tmp, 'qu"ote')
os.makedirs(os.path.join(q, ".git"))
rc, out, err = atk("spawn", "w1", q, "--dry-run")
check("G3 REPO that would break the typed line's quoting -> refused", rc == 1 and "bad REPO" in err, err)
rc, out, err = atk("spawn", "w1", repo, "--root", root, "--dry-run")
check("G4 REPO outside --root -> refused", rc == 1 and "outside --root" in err, err)
rc, out, err = atk("spawn", "w1", os.path.join(root, "link-out"), "--root", root, "--dry-run")
check("G5 a symlink inside --root to a repo outside it -> refused", rc == 1 and "outside --root" in err, err)
rc, out, err = atk("spawn", "w1", inside, "--root", os.path.join(tmp, "root-link"), "--dry-run")
check("G6 REPO inside a --root reached through a link -> allowed", rc == 0 and "claude -n w1" in out, err)
rc, out, err = atk("spawn", "w1", repo, "--config-dir", os.path.join(tmp, "nope"), "--dry-run")
check("G7 --config-dir that does not exist -> refused", rc == 1 and "does not exist" in err, err)
unswept = os.path.join(tmp, "unswept-profile")
os.makedirs(unswept)
rc, out, err = atk("spawn", "w1", repo, "--config-dir", unswept, "--dry-run")
check("G8 --config-dir no lookup sweeps -> refused", rc == 1 and "sweep" in err, err)
rc, out, err = atk("spawn", "w1", repo, "--config-dir", unswept, "--dry-run", CLAUDE_CONFIG_DIR=unswept)
check("G9 --config-dir named by CLAUDE_CONFIG_DIR -> allowed, and it is on the line",
      rc == 0 and ('CLAUDE_CONFIG_DIR="%s"' % os.path.realpath(unswept)) in out, err or out)
rc, out, err = atk("spawn", "w1", repo, "--config-dir", unswept, "--dry-run", CLAUDE_CONFIG_DIR=unswept,
                   HERDR_ENV="1", HERDR_PANE_ID="w9:p1", HERDR_WORKSPACE_ID="w9")
check("G10 herdr + --config-dir -> refused, naming #43", rc == 1 and "#43" in err, err)
rc, out, err = atk("spawn", "w1", repo, "--dry-run", CMUX_SURFACE_ID="")
check("G11 no host at all -> refused", rc == 1 and "supported terminal" in err, err)
rc, out, err = atk("bogus")
check("G12 unknown subcommand -> usage, exit 2", rc == 2, err)

# --- the ledger -----------------------------------------------------------------
os.makedirs(led_dir, exist_ok=True)
open(LED, "w").write("a\tb\tc\td\te\tf\n")
rc, out, err = atk("spawn", "w1", repo, "--dry-run")
check("L1 a six-column (foreign) ledger -> refused", rc == 1 and "foreign ledger" in err, err)
open(LED, "w").write("x\tl1\tl2\tspawned\tsid\t-\tcmux\n")
rc, out, err = atk("spawn", "w1", repo, "--dry-run")
check("L2 rows with no .owner -> refused", rc == 1 and "no " in err and ".owner" in err, err)
open(OWN, "w").write("00000000-0000-0000-0000-000000000000")
rc, out, err = atk("spawn", "w1", repo, "--dry-run")
check("L3 rows under another run's .owner -> refused", rc == 1 and ("another run" in err or "identify myself" in err), err)
open(LED, "w").close()
rc, out, err = atk("spawn", "w1", repo, "--dry-run")
check("L4 another run's .owner but no rows -> allowed, and --dry-run writes nothing",
      rc == 0 and open(OWN).read() == "00000000-0000-0000-0000-000000000000", err)
os.remove(OWN)
os.remove(LED)

# --- the launch line matches the host files -------------------------------------
hosts = os.path.join(SK, "hosts")


def doc_lines(path, start):
    return [l for l in open(path).read().splitlines() if l.startswith(start)]


cm = [l for l in doc_lines(os.path.join(hosts, "cmux.md"), "cmux send --workspace") if "claude -n" in l]
hd = [l for l in doc_lines(os.path.join(hosts, "herdr.md"), "herdr agent start ") if "--kind claude" in l]
variants = [([], "plain"), (["--permission-mode", "manual"], "manual"),
            (["--remote-control"], "remote"), (["--permission-mode", "manual", "--remote-control"], "manual+remote")]
events = os.path.join(tmp, "spawn-agent", SLOT + ".events")
for flags, tag in variants:
    rc, out, err = atk("spawn", "w1", repo, "--dry-run", *flags)
    sid = re.search(r"--session-id (\S+)", out)
    want = None
    for l in cm:
        m = re.search(r'"(cd \\"\$REPO\\" && .*)\\n"$', l)
        body = m.group(1) if m else ""
        has_pm, has_rc = "--permission-mode" in body, "--remote-control" in body
        if has_pm == ("--permission-mode" in flags) and has_rc == ("--remote-control" in flags):
            want = (body.replace('\\"', '"').replace("$REPO", os.path.realpath(repo))
                    .replace("${LEDGER%.tsv}.events", events).replace("$NAME", "w1")
                    .replace("$SID", sid.group(1) if sid else "?"))
    check("D cmux %s line == cmux.md's" % tag, len(cm) == 4 and want is not None and out.rstrip("\n") == want,
          "want: %s\ngot:  %s" % (want, out.rstrip()))
for flags, tag in variants:
    rc, out, err = atk("spawn", "w1", repo, "--dry-run", *flags,
                       HERDR_ENV="1", HERDR_PANE_ID="w9:p1", HERDR_WORKSPACE_ID="w9")
    got = shlex.split(out)
    ev9 = os.path.join(tmp, "spawn-agent", "w9-p1.events")
    want = None
    for l in hd:
        has_pm, has_rc = "--permission-mode" in l, "--remote-control" in l
        if has_pm == ("--permission-mode" in flags) and has_rc == ("--remote-control" in flags):
            sid = got[got.index("--session-id") + 1] if "--session-id" in got else "?"
            want = shlex.split(l.replace("${LEDGER%.tsv}.events", ev9).replace("$NAME", "w1")
                               .replace("$SID", sid).replace("$L1", "<l1>"))
    norm = lambda a: [json.loads(x) if x.startswith("{") else x for x in a]
    check("D herdr %s argv == herdr.md's" % tag, len(hd) == 4 and want is not None and norm(got) == norm(want),
          "want: %s\ngot:  %s" % (want, got))

# --- B15: close kills the proven tree, skips what it cannot prove, lists orphans -
spec = importlib.util.spec_from_file_location("atk", ATK)
atkmod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(atkmod)

pidfile = os.path.join(tmp, "tree.pids")
tree = r'''
import os, subprocess, sys, time
kids = [subprocess.Popen(["sleep", "300"]) for _ in range(2)]
r, w = os.pipe()
if os.fork() == 0:                  # double fork: the grandchild ends up under pid 1
    if os.fork() == 0:
        os.close(r)
        os.write(w, str(os.getpid()).encode()); os.close(w)
        os.execvp("sleep", ["sleep", "301"])
    os._exit(0)
os.close(w)
orphan = int(os.read(r, 32)); os.wait()
open(sys.argv[1], "w").write(" ".join(str(p) for p in [os.getpid()] + [k.pid for k in kids] + [orphan]))
time.sleep(300)
'''
parent = subprocess.Popen([sys.executable, "-c", tree, pidfile])
decoy = subprocess.Popen(["sleep", "302"])          # alive, ours, NOT in the tree
for _ in range(50):
    if os.path.exists(pidfile) and open(pidfile).read().strip():
        break
    time.sleep(0.1)
time.sleep(0.5)
pids = [int(x) for x in open(pidfile).read().split()]
leader, kids, orphan = pids[0], pids[1:3], pids[3]
table = atkmod.ps_table()
snap = atkmod.snapshot_tree(leader, table)
since = atkmod.start_epoch(table[leader][2])
check("B1 the walk finds the leader and both children, not the reparented one",
      set(snap) == {leader, *kids} and orphan not in snap, (snap, orphan))
snap[decoy.pid] = "Thu Jan  1 00:00:00 1970"      # a live pid whose start time is not the one recorded
snap[1] = "Thu Jan  1 00:00:00 1970"
snap[os.getpid()] = table[os.getpid()][2]
killed, reused = atkmod.reap(snap, grace=2.0)
parent.wait(timeout=5)


def alive(p):
    try:
        os.kill(p, 0)
        return True
    except OSError:
        return False


time.sleep(0.3)
check("B2 the proven tree is signalled and gone",
      sorted(killed) == sorted([leader, *kids]) and not any(alive(p) for p in [leader, *kids]), killed)
check("B3 a pid whose start time does not match is skipped, still alive", decoy.pid in reused and decoy.poll() is None, reused)  # poll: a killed child of ours is a zombie kill(0) still finds
check("B4 pid 1 and this process are never signalled", 1 not in killed and os.getpid() not in killed)
rep = atkmod.orphans(since, exclude=set(snap))
check("B5 the escaped grandchild is listed as ORPHAN? and is still alive",
      any(l.startswith("ORPHAN? %d " % orphan) for l in rep) and alive(orphan), rep)
for p in (orphan, decoy.pid):
    try:
        os.kill(p, 9)
    except OSError:
        pass
decoy.wait()

shutil.rmtree(tmp, ignore_errors=True)
print("FAILURES:", fails)
sys.exit(1 if fails else 0)
