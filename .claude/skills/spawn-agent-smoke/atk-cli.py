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
import atexit
import glob
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

SK = os.path.abspath(sys.argv[1])
ATK = os.path.join(SK, "lib", "atk.py")
fails = 0
tmp = tempfile.mkdtemp(prefix="atk-cli-")

# Everything this harness starts is reaped on ANY exit -- a pass, a failed check, an
# exception, Ctrl-C or a SIGTERM -- and the scratch directory goes with it. Process
# trees are started in their own session, so one killpg takes the whole tree,
# including a double-forked grandchild that pid 1 has adopted (it keeps the group).
groups, procs = [], []


def cleanup():
    for g in groups:
        try:
            os.killpg(g, signal.SIGKILL)
        except OSError:
            pass
    for p in procs:
        try:
            p.kill()
            p.wait(timeout=2)
        except Exception:
            pass
    shutil.rmtree(tmp, ignore_errors=True)


atexit.register(cleanup)
for _sig in (signal.SIGTERM, signal.SIGHUP):
    signal.signal(_sig, lambda n, f: sys.exit(128 + n))  # sys.exit runs atexit; a bare kill would not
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
      rc == 0 and ("CLAUDE_CONFIG_DIR=%s" % os.path.realpath(unswept)) in shlex.split(out), err or out)
rc, out, err = atk("spawn", "w1", repo, "--config-dir", unswept, "--dry-run", CLAUDE_CONFIG_DIR=unswept,
                   HERDR_ENV="1", HERDR_PANE_ID="w9:p1", HERDR_WORKSPACE_ID="w9")
plines = out.splitlines()
place = shlex.split(plines[0]) if len(plines) == 2 else []
check("G10 herdr + --config-dir -> allowed: CLAUDE_CONFIG_DIR rides on the tab's --env, never in --settings (#43)",
      rc == 0 and ("CLAUDE_CONFIG_DIR=%s" % os.path.realpath(unswept)) in place
      and place[place.index("CLAUDE_CONFIG_DIR=%s" % os.path.realpath(unswept)) - 1] == "--env"
      and "--settings" not in out, err or out)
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
tc = [l.split("$(", 1)[1].rsplit(")", 1)[0] for l in doc_lines(os.path.join(hosts, "herdr.md"), "OUT=$(herdr tab create ")]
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
            want = shlex.split(body.replace('\\"', '"').replace("$REPO", os.path.realpath(repo))
                               .replace("${LEDGER%.tsv}.events", events).replace("$NAME", "w1")
                               .replace("$SID", sid.group(1) if sid else "?"))
    # Token for token: atk.py shlex-quotes what the host file double-quotes.
    check("D cmux %s line == cmux.md's, token for token" % tag,
          len(cm) == 4 and want is not None and shlex.split(out) == want,
          "want: %s\ngot:  %s" % (want, shlex.split(out)))
for flags, tag in variants:
    rc, out, err = atk("spawn", "w1", repo, "--dry-run", *flags,
                       HERDR_ENV="1", HERDR_PANE_ID="w9:p1", HERDR_WORKSPACE_ID="w9")
    lines = out.splitlines()
    got = shlex.split(lines[-1]) if lines else []
    ev9 = os.path.join(tmp, "spawn-agent", "w9-p1.events")
    # The tab carries the environment (#43): `herdr agent start` passes none, but the
    # claude it starts inherits the pane shell's, and `tab create --env` sets that.
    wplace = shlex.split(tc[0].replace("${LEDGER%.tsv}.events", ev9).replace("$WS", "w9")
                         .replace("$REPO", os.path.realpath(repo)).replace("$NAME", "w1")) if len(tc) == 1 else None
    check("D herdr %s placement == herdr.md's tab create, --env included" % tag,
          len(lines) == 2 and wplace is not None and shlex.split(lines[0]) == wplace,
          "want: %s\ngot:  %s" % (wplace, lines[:1]))
    check("D herdr %s launch carries no --settings" % tag, got != [] and "--settings" not in got, got)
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
parent = subprocess.Popen([sys.executable, "-c", tree, pidfile], start_new_session=True)
groups.append(parent.pid)
decoy = subprocess.Popen(["sleep", "302"])          # alive, ours, NOT in the tree
procs.append(decoy)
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
cleanup()
check("B6 nothing the B cases started is left running",
      not any(alive(p) for p in [leader, *kids, orphan]) and decoy.poll() is not None)
tmp = tempfile.mkdtemp(prefix="atk-cli-")  # a fresh scratch dir for the cases below


# --- the #45 review's must-fixes, one case each ----------------------------------
def py(code, **kw):
    """Run code against atk.py / the backends in a child with the test env."""
    pre = ("import sys; sys.path[:0] = [%r, %r]\n" % (os.path.join(SK, "lib"), os.path.join(SK, "hosts")))
    p = subprocess.run([sys.executable, "-c", pre + code], capture_output=True, text=True, env=env(**kw))
    return p.returncode, p.stdout, p.stderr


# 1. a path that is safe as given but resolves to shell syntax
evil = os.path.join(tmp, 'x"; touch PWNED; "')
os.makedirs(os.path.join(evil, ".git"))
os.symlink(evil, os.path.join(tmp, "ok"))
rc, out, err = atk("spawn", "w1", os.path.join(tmp, "ok"), "--dry-run")
check("R1 a symlink whose target is shell syntax -> refused on the realpath",
      rc == 1 and "resolves to an unsafe path" in err and not os.path.exists(os.path.join(tmp, "PWNED")), err or out)
bang = os.path.join(tmp, "hi!there")
os.makedirs(os.path.join(bang, ".git"))
rc, out, err = atk("spawn", "w1", bang, "--dry-run")
check("R1b a path with ! (history expansion in the typed shell) -> refused", rc == 1 and "bad REPO" in err, err)

# 2. key forces only on a waiting worker; answer forces after reading the dialog
rc, out, err = py("import atk, cmux_backend as c\n"
                  "print(atk.key_mode('waiting', 'pageup'), atk.key_mode('waiting', 'enter'), "
                  "atk.key_mode('idle', 'enter'), atk.key_mode('busy', 'pagedown'))\n"
                  "print(' '.join(c.send_key_args('surface:9', 'enter', False)))\n"
                  "print(' '.join(c.send_key_args('surface:9', 'enter', True)))")
lines = out.splitlines()
check("R2 key: page keys force on waiting, other keys read the screen first, never force otherwise",
      rc == 0 and lines[:1] == ["force read plain plain"] and "--force" not in lines[1] and "--force" in lines[2], out + err)

# 3. key and answer refuse a ledger whose .owner is not this session's
LED2 = os.path.join(tmp, "spawn-agent", SLOT + ".tsv")
os.makedirs(os.path.dirname(LED2), exist_ok=True)
open(LED2, "w").write("w1\tSURF\tPANE\tspawned\t11111111-1111-4111-8111-111111111111\t-\tcmux\n")
open(os.path.splitext(LED2)[0] + ".owner", "w").write("00000000-0000-0000-0000-000000000000")
rc, out, err = atk("key", "w1", "enter")
check("R3 key into the previous run's ledger (foreign .owner) -> refused before any host call",
      rc == 1 and "owned.py exit" in err, err)
rc, out, err = atk("answer", "w1", "--question", "x", "--row", "y")
check("R3b answer, same ledger -> refused", rc == 1 and "owned.py exit" in err, err)
os.remove(os.path.splitext(LED2)[0] + ".owner")
rc, out, err = atk("key", "w1", "enter")
check("R3c key with no .owner at all -> refused", rc == 1 and "owned.py exit" in err, err)

# 4. the row regex is grouped and only the cursor line counts
scr = "Pick one\n❯ 1. ALPHA\n  2. BRAVO\n"
rc, out, err = py("import atk, json\nscr = %r\n"
                  "print(json.dumps([bool(atk.highlighted(scr, r)) for r in "
                  "['2. BRAVO|BRAVO', '2\\\\. BRAVO', '1\\\\. ALPHA', '2\\\\. BRAVO|1\\\\. ALPHA']]))" % scr)
check("R4 --row: an alternation cannot match an un-highlighted line",
      rc == 0 and out.strip() == "[false, false, true, true]", out + err)
# 4b. --row is a SEARCH, like --question: the row's own words find it without the
# number the dialog puts in front, and a word on another row still does not.
scr = "Pick one\n  ❯ 1. One FR per module (Recommended)\n    2. BRAVO\n"
rc, out, err = py("import atk, json\nscr = %r\n"
                  "print(json.dumps([bool(atk.highlighted(scr, r)) for r in "
                  "['One FR per module', '.*One FR per module.*', 'Recommended', 'BRAVO', '❯']]))" % scr)
check("R4b --row searches the highlighted row's text, not a match from its first character",
      rc == 0 and out.strip() == "[true, true, true, false, false]", out + err)
# 4c. ...but it must pick out exactly ONE option row on screen (rv-52, should-fix 2).
#     On a permission dialog `Yes` matches `1. Yes` and the session-wide `2. Yes, and
#     allow all edits`; with the cursor on 2 the search alone said "highlighted" and
#     the enter granted the wider option. Each pair is [highlighted, ambiguous].
perm = "Do you want to proceed?\n  1. Yes\n\u276f 2. Yes, and allow all edits this session\n  3. No\n"
near = "Pick one\n  1. Option A\n\u276f 2. Option AB (Alternative)\n"
rc, out, err = py("import atk, json\nperm = %r\nnear = %r\n"
                  "f = lambda s, r: [bool(atk.highlighted(s, r)), bool(atk.ambiguous_row(s, r))]\n"
                  "print(json.dumps([f(perm, 'Yes'), f(perm, 'allow all edits'), f(perm, r'^2\\. Yes'),"
                  " f(near, 'Option A'), f(near, r'Option A\\b'), f(near, 'AB')]))" % (perm, near))
check("R4c --row matching two option rows is ambiguous, even when the highlighted one matches",
      rc == 0 and json.loads(out) == [[True, True], [True, False], [True, False],
                                      [True, True], [False, False], [True, False]], out + err)

# 5. appends and rewrites in parallel lose nothing
LED3 = os.path.join(tmp, "race", "led.tsv")
os.makedirs(os.path.dirname(LED3))
open(LED3, "w").write("w0\tA\tB\tspawned\tS\t-\tcmux\n")
code = ("import atk, sys, time\nled, i = sys.argv[1], int(sys.argv[2])\n"
        "for k in range(15):\n"
        "    if i % 2: atk.append_row(led, ['w%d-%d' % (i, k), 'A', 'B', 'spawned', 'S', '-', 'cmux'])\n"
        "    else: atk.update_rows(led, lambda rows: [r[:5] + [str(i * 100 + k)] + r[6:] if r[0] == 'w0' else r for r in rows])\n")
pre = "import sys; sys.path[:0] = [%r, %r]\n" % (os.path.join(SK, "lib"), os.path.join(SK, "hosts"))
ps = [subprocess.Popen([sys.executable, "-c", pre + code, LED3, str(i)]) for i in range(16)]
for p in ps:
    p.wait()
names = {l.split("\t")[0] for l in open(LED3)}
want = {"w0"} | {"w%d-%d" % (i, k) for i in range(1, 16, 2) for k in range(15)}
check("R5 8 writers appending x 8 rewriting in parallel -> all %d rows survive" % len(want),
      names == want, "missing %d: %s" % (len(want - names), sorted(want - names)[:5]))

# 6. herdr close: tab only when the worker's pane is alone in it
bindir = os.path.join(tmp, "bin")
os.makedirs(bindir)
fake = os.path.join(bindir, "herdr")
open(fake, "w").write("""#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
st = json.load(open(os.environ["FAKE_HERDR"]))
open(os.environ["FAKE_HERDR"] + ".log", "a").write(" ".join(a) + "\\n")
if a[:2] == ["pane", "get"]:
    tab = st["tabs"].get(a[2])
    if tab is None: print(json.dumps({"error": {"code": "pane_not_found"}})); sys.exit(1)
    print(json.dumps({"result": {"pane": {"pane_id": a[2], "tab_id": tab}}, "type": "pane_info"}))
elif a[:2] == ["tab", "create"]:
    print(json.dumps({"result": {"root_pane": {"pane_id": "w9:p5", "terminal_id": "t5"}, "tab": {"tab_id": "w9:t5"}}}))
elif a[:2] == ["agent", "get"]:
    print(json.dumps({"error": {"code": "agent_not_found"}}), file=sys.stderr); sys.exit(1)
elif a[:2] == ["agent", "start"]:
    n = st.get("starts", 0) + 1
    st["starts"] = n
    json.dump(st, open(os.environ["FAKE_HERDR"], "w"))
    code = st.get("start_err") if n <= st.get("busy", 0) else None
    # Real herdr writes its error JSON to stderr, not stdout (measured on 0.8.0).
    if code: print(json.dumps({"error": {"code": code, "message": "x"}}), file=sys.stderr); sys.exit(1)
    print(json.dumps({"result": {"type": "agent_started"}}))
elif a[:2] == ["pane", "list"]:
    if st.get("garbled"): print("not json"); sys.exit(0)
    print(json.dumps({"result": {"panes": [{"pane_id": p, "tab_id": t} for p, t in st["tabs"].items()]}}))
else:
    print(json.dumps({"type": "ok"}))
""")
os.chmod(fake, 0o755)


def herdr_close(tabs, garbled=False):
    stf = os.path.join(tmp, "herdr-%d.json" % len(os.listdir(tmp)))
    json.dump({"tabs": tabs, "garbled": garbled}, open(stf, "w"))
    rc, out, err = py("import herdr_backend as h\nprint(h.close('w9:p5', lambda: True))",
                      HERDR_ENV="1", HERDR_PANE_ID="w9:p1", HERDR_WORKSPACE_ID="w9",
                      FAKE_HERDR=stf, PATH=bindir + os.pathsep + os.environ["PATH"])
    log = open(stf + ".log").read().splitlines() if os.path.exists(stf + ".log") else []
    return [l for l in log if l.endswith(("close w9:t5", "close w9:p5"))], err


got, err = herdr_close({"w9:p1": "w9:t1", "w9:p5": "w9:t5"})
check("R6 herdr: worker alone in its tab -> tab close", got == ["tab close w9:t5"], (got, err))
got, err = herdr_close({"w9:p1": "w9:t1", "w9:p5": "w9:t5", "w9:p6": "w9:t5"})
check("R6b herdr: the user split the worker's tab -> only the worker's pane closes", got == ["pane close w9:p5"], (got, err))
got, err = herdr_close({"w9:p1": "w9:t1", "w9:p5": "w9:t5"}, garbled=True)
check("R6c herdr: panes cannot be counted -> only the worker's pane closes", got == ["pane close w9:p5"], (got, err))

# 6d. herdr launch: a pane whose shell is still starting refuses `agent start` with
# agent_pane_busy and starts nothing (first live run, 2026-12-09, #43). Retry that
# one refusal briefly; never retry any other error.
def herdr_launch(busy, err_code="agent_pane_busy", wait=None):
    stf = os.path.join(tmp, "herdr-%d.json" % len(os.listdir(tmp)))
    json.dump({"tabs": {}, "busy": busy, "start_err": err_code}, open(stf, "w"))
    code = "import herdr_backend as h\n"
    if wait is not None:
        code += "h.START_WAIT = %r\n" % wait
    code += ("try:\n    h.launch('w9:p5', '/r', 'w1', 'sid', [], [])\n    print('OK')\n"
             "except h.HostError as e:\n    print('ERR', e)\n")
    t0 = time.monotonic()
    rc, out, err = py(code, HERDR_ENV="1", HERDR_PANE_ID="w9:p1", HERDR_WORKSPACE_ID="w9",
                      FAKE_HERDR=stf, PATH=bindir + os.pathsep + os.environ["PATH"])
    starts = sum(1 for l in open(stf + ".log") if l.startswith("agent start")) if os.path.exists(stf + ".log") else 0
    return out.strip(), starts, time.monotonic() - t0, err


out, n, dt, err = herdr_launch(2)
check("R6d herdr: agent_pane_busy twice, then ready -> launched on the 3rd try", out == "OK" and n == 3, (out, n, err))
out, n, dt, err = herdr_launch(1, err_code="agent_not_supported")
check("R6e herdr: any other agent start error -> no retry, refused", out.startswith("ERR") and n == 1, (out, n, err))
out, n, dt, err = herdr_launch(10 ** 6, wait=1.0)
check("R6f herdr: a pane that never frees -> refused once START_WAIT runs out", out.startswith("ERR") and "agent_pane_busy" in out
      and 2 <= n and dt < 5, (out, n, dt, err))

# 7. ready never pins an empty pid
open(LED2, "w").write("w1\tSURF\tPANE\tspawned\tsid\t-\tcmux\n")
rc, out, err = py("import atk\ntry:\n    atk.pin_pid(%r, 'w1', '')\nexcept atk.Refuse as e:\n    print('refused', e)" % LED2)
check("R7 ready: an empty pid is refused and the row keeps '-'",
      out.startswith("refused") and open(LED2).read().split("\t")[5] == "-", out + err)

# 8. close refuses an unregistered worker that is still alive
me = subprocess.run([sys.executable, os.path.join(SK, "lib", "me.py"), "sessionId"],
                    capture_output=True, text=True).stdout.strip()
SID8 = "22222222-2222-4222-8222-222222222222"
carrier = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)", "--session-id", SID8])
procs.append(carrier)
open(LED2, "w").write("w8\tSURF\tPANE\tspawned\t%s\t%d\tcmux\n" % (SID8, carrier.pid))
open(os.path.splitext(LED2)[0] + ".owner", "w").write(me)
rc, out, err = atk("close", "w8")
check("R8 close: alive but unregistered -> refused without --busy-ok",
      bool(me) and rc == 1 and "not registered" in err and carrier.poll() is None, err or out)

# 8b. A requested profile is checked by `ready` itself, every time (#43, #48 review).
# On herdr the profile rides on the tab's --env, and the pane shell's startup files
# run after that and may reset CLAUDE_CONFIG_DIR. The registry lookups sweep every
# profile, so without this a worker in the wrong profile reads as ready.
#   P1     spawn records the profile it was asked for, beside the run's events
#   P2-P3  plain `ready` refuses a worker that registered elsewhere, before any
#          success line, and says what to do; passes the right one
#   P4     a stale record left in the wanted profile under the same pid does not count
#   P5-P6  a shared (symlinked) sessions/ cannot tell profiles apart, so the
#          worker's own environment decides
#   P7-P8  no request -> no check; `ready --config-dir` is validated like spawn's
pa, pb, pc = (os.path.join(tmp, "prof-" + x) for x in "abc")
for d in (pa, pb):
    os.makedirs(os.path.join(d, "sessions"))
os.makedirs(pc)
os.symlink(os.path.join(pb, "sessions"), os.path.join(pc, "sessions"))
roots = "%s:%s:%s" % (pa, pb, pc)

stf = os.path.join(tmp, "herdr-spawn.json")
json.dump({"tabs": {}}, open(stf, "w"))
repo5 = os.path.join(tmp, "repo5")
os.makedirs(os.path.join(repo5, ".git"))
rc, out, err = atk("spawn", "w5", repo5, "--config-dir", pa, CLAUDE_CONFIG_DIR=roots,
                   HERDR_ENV="1", HERDR_PANE_ID="w9:p1", HERDR_WORKSPACE_ID="w9",
                   FAKE_HERDR=stf, PATH=bindir + os.pathsep + os.environ["PATH"])
sid5 = out.split()[2] if rc == 0 and len(out.split()) == 3 else ""
pf = os.path.join(tmp, "spawn-agent", "w9-p1.events", sid5 + ".profile")
check("P1 spawn --config-dir records the profile as <events>/<sid>.profile",
      bool(sid5) and os.path.exists(pf) and open(pf).read().strip() == os.path.realpath(pa), (rc, out, err))

SID9 = "33333333-3333-4333-8333-333333333333"


def ready_case(rec_in, want=None, carrier_cfg=None, stale_in=None, flag=None, raw=None):
    """One `atk ready` against a fake registry: a live carrier whose record sits in
    rec_in's sessions/, and (want) a requested profile recorded the way spawn does."""
    for d in (pa, pb):
        for f in glob.glob(os.path.join(d, "sessions", "*.json")):
            os.remove(f)
    evd = os.path.splitext(LED2)[0] + ".events"
    shutil.rmtree(evd, ignore_errors=True)
    cenv = dict(os.environ)
    cenv.pop("CLAUDE_CONFIG_DIR", None)
    if carrier_cfg:
        cenv["CLAUDE_CONFIG_DIR"] = carrier_cfg
    c = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], env=cenv)
    procs.append(c)
    rec = {"pid": c.pid, "name": "w9", "sessionId": SID9, "messagingSocketPath": "/tmp/none.sock",
           "cwd": "/x", "status": "idle"}
    json.dump(rec, open(os.path.join(rec_in, "sessions", "%d.json" % c.pid), "w"))
    if stale_in:
        json.dump(dict(rec, sessionId="44444444-4444-4444-8444-444444444444", name="old"),
                  open(os.path.join(stale_in, "sessions", "%d.json" % c.pid), "w"))
    open(LED2, "w").write("w9\tSURF\tPANE\tspawned\t%s\t-\tcmux\n" % SID9)
    open(os.path.splitext(LED2)[0] + ".owner", "w").write(me)
    if want or raw is not None:
        os.makedirs(evd, mode=0o700)
        open(os.path.join(evd, SID9 + ".profile"), "w").write(
            raw if raw is not None else os.path.realpath(want) + "\n")
    rc, out, err = atk("ready", "w9", "--timeout", "3", *(["--config-dir", flag] if flag else []),
                       CLAUDE_CONFIG_DIR=roots)
    c.kill()
    c.wait()
    return rc, out, err


rc, out, err = ready_case(pb, want=pa)
check("P2 spawn asked for A, the worker registered in B -> plain ready refuses, no success line, says close",
      rc == 1 and "pid=" not in out and os.path.realpath(pb) in err and "close" in err, (rc, out, err))
rc, out, err = ready_case(pa, want=pa)
check("P3 the worker registered in A -> ready passes", rc == 0 and "pid=" in out, (rc, out, err))
rc, out, err = ready_case(pb, want=pa, stale_in=pa)
check("P4 a stale same-pid record in A (another sessionId) does not make B pass", rc == 1 and "pid=" not in out,
      (rc, out, err))
rc, out, err = ready_case(pb, want=pc, carrier_cfg=pb)
check("P5 C's sessions/ is B's: the worker's env says B -> refused", rc == 1 and "pid=" not in out, (rc, out, err))
rc, out, err = ready_case(pb, want=pc, carrier_cfg=pc)
check("P6 C's sessions/ is B's: the worker's env says C -> passes", rc == 0 and "pid=" in out, (rc, out, err))
rc, out, err = ready_case(pb, raw="-\n")
check("P7 spawn recorded '-' (no profile requested) -> no check, no notice", rc == 0 and "pid=" in out and not err,
      (rc, out, err))
rc, out, err = ready_case(pb)
check("P7b no sidecar at all (a hand-spawned or pre-sidecar row) -> passes, with a notice on stderr",
      rc == 0 and "pid=" in out and "not checked" in err, (rc, out, err))
rc, out, err = ready_case(pb, raw="")
check("P7c an empty sidecar -> refused, not read as 'no profile'", rc == 1 and "pid=" not in out, (rc, out, err))
rc, out, err = ready_case(pb, raw="garbage\n")
check("P7d a sidecar that is neither '-' nor an absolute path -> refused", rc == 1 and "pid=" not in out,
      (rc, out, err))
rc, out, err = ready_case(pa, flag=os.path.join(tmp, "no-such-profile"))
check("P8 ready --config-dir that does not exist -> refused like spawn's", rc == 1 and "does not exist" in err,
      (rc, out, err))

# 8c. Round two of #48's review.
#   P9   the environment is read whole: a profile path with a space is one value, and
#        an argv word shaped like CLAUDE_CONFIG_DIR= is not the environment
#   P10  an environment that can't be read is None, never "unset, so ~/.claude"
#   P11  the sidecar is written like worker-event.py's files: 0600, through no symlink
#   P12  spawn with no --config-dir still records '-', so its row is told apart
#        from a hand-spawned one
spacey = os.path.join(tmp, "prof with space")
os.makedirs(spacey)
c = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)", "CLAUDE_CONFIG_DIR=/bogus"],
                     env=dict(os.environ, CLAUDE_CONFIG_DIR=spacey))
procs.append(c)
time.sleep(0.3)
c2 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)", "CLAUDE_CONFIG_DIR=/bogus"],
                      env={k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"})
procs.append(c2)
time.sleep(0.3)
rc, out, err = py("import atk, json\nprint(json.dumps([atk.env_profile(%d), atk.env_profile(%d), atk.env_profile(1)]))"
                  % (c.pid, c2.pid))
got = json.loads(out) if rc == 0 and out.strip() else None
check("P9 a profile path with a space is read whole, and an argv word is not the environment",
      got is not None and got[0] == os.path.realpath(spacey), (out, err))
check("P9b unset in a readable environment -> ~/.claude, whatever the argv says",
      got is not None and got[1] == os.path.realpath(os.path.expanduser("~/.claude")), (out, err))
check("P10 an environment that can't be read (pid 1) -> None", got is not None and got[2] is None, (out, err))
c.kill(); c2.kill()
json.dump({"pid": 4242, "name": "w9", "sessionId": SID9}, open(os.path.join(pb, "sessions", "4242.json"), "w"))
rc, out, err = py("import atk\natk.env_profile = lambda pid: None\nprint(atk.profile_of(%r, %r, %r))"
                  % ("4242", SID9, pc), CLAUDE_CONFIG_DIR=roots)
check("P10b shared sessions/ and an unreadable environment -> no profile proven, not a guess",
      rc == 0 and out.strip().startswith("(None,") and "environment" in out, (out, err))
os.remove(os.path.join(pb, "sessions", "4242.json"))

led11 = os.path.join(tmp, "p11", "led.tsv")
os.makedirs(os.path.dirname(led11))
os.makedirs(os.path.splitext(led11)[0] + ".events", mode=0o700)
victim = os.path.join(tmp, "p11-victim")
open(victim, "w").write("untouched\n")
os.symlink(victim, os.path.join(os.path.splitext(led11)[0] + ".events", SID9 + ".profile"))
rc, out, err = py("import atk\natk.record_profile(%r, %r, %r)" % (led11, SID9, os.path.realpath(pa)))
pf11 = os.path.join(os.path.splitext(led11)[0] + ".events", SID9 + ".profile")
check("P11 the sidecar is 0600 and a planted symlink is replaced, never written through",
      rc == 0 and open(victim).read() == "untouched\n" and not os.path.islink(pf11)
      and oct(os.stat(pf11).st_mode & 0o777) == "0o600" and open(pf11).read().strip() == os.path.realpath(pa),
      (rc, err, open(victim).read()))

json.dump({"tabs": {}}, open(stf, "w"))
repo12 = os.path.join(tmp, "repo12")
os.makedirs(os.path.join(repo12, ".git"))
rc, out, err = atk("spawn", "w12", repo12, CLAUDE_CONFIG_DIR=roots,
                   HERDR_ENV="1", HERDR_PANE_ID="w9:p1", HERDR_WORKSPACE_ID="w9",
                   FAKE_HERDR=stf, PATH=bindir + os.pathsep + os.environ["PATH"])
sid12 = out.split()[2] if rc == 0 and len(out.split()) == 3 else ""
pf12 = os.path.join(tmp, "spawn-agent", "w9-p1.events", sid12 + ".profile")
check("P12 spawn with no --config-dir still records '-'",
      bool(sid12) and os.path.exists(pf12) and open(pf12).read().strip() == "-", (rc, out, err))

# 8d. #48 round-three follow-ups.
#   Q1  the environment parse, bytes to dict, on a canned /proc/<pid>/environ blob,
#       so the Linux path is tested on any machine
#   Q2  a sidecar that is a directory -> a worded refusal, not IsADirectoryError
#   Q3  a symlink planted at the sidecar's temp name -> a worded refusal, not
#       FileExistsError, and nothing written through it
blob = b"A=1\0PATH=/usr/bin:/x y\0NOEQUALS\0CLAUDE_CONFIG_DIR=/p with space\0EMPTY=\0\0STALE=after-end\0"
rc, out, err = py("import atk, json\nprint(json.dumps(atk.parse_environ(%r)))" % blob)
check("Q1 parse_environ: NUL-split, values whole, no-'=' dropped, stops at the first empty entry",
      rc == 0 and json.loads(out) == {"A": "1", "PATH": "/usr/bin:/x y", "CLAUDE_CONFIG_DIR": "/p with space", "EMPTY": ""},
      (out, err))
rc, out, err = py("import atk, json\nprint(json.dumps(atk.parse_environ(b'')))")
check("Q1b an empty blob (a zombie's environ) -> None", rc == 0 and out.strip() == "null", (out, err))

led13 = os.path.join(tmp, "q2", "led.tsv")
evd13 = os.path.splitext(led13)[0] + ".events"
os.makedirs(os.path.join(evd13, SID9 + ".profile"))
rc, out, err = py("import atk\ntry:\n    atk.requested_profile(%r, %r, 'w9')\n    print('PASSED')\n"
                  "except atk.Refuse as e:\n    print('REFUSED', e)\nexcept Exception as e:\n    print('RAISED', type(e).__name__)"
                  % (led13, SID9))
check("Q2 a sidecar that is a directory -> a worded refusal", out.startswith("REFUSED") and "profile record" in out,
      (out, err))
led14 = os.path.join(tmp, "q3", "led.tsv")
evd14 = os.path.splitext(led14)[0] + ".events"
os.makedirs(evd14, mode=0o700)
victim14 = os.path.join(tmp, "q3-victim")
code = ("import atk, os\n"
        "tmpname = '%%s.%%d.tmp' %% (atk.profile_path(%r, %r), os.getpid())\n"
        "os.symlink(%r, tmpname)\n"
        "try:\n    atk.record_profile(%r, %r, '-')\n    print('WROTE')\n"
        "except atk.Refuse as e:\n    print('REFUSED', e)\nexcept Exception as e:\n    print('RAISED', type(e).__name__)"
        % (led14, SID9, victim14, led14, SID9))
rc, out, err = py(code)
check("Q3 a symlink planted at the temp name -> a worded refusal, nothing written through it",
      out.startswith("REFUSED") and not os.path.exists(victim14), (out, err))

# c. a name appended under the lock is never appended twice
LED4 = os.path.join(tmp, "dup", "led.tsv")
os.makedirs(os.path.dirname(LED4))
open(LED4, "w").close()
code = ("import atk, sys\nprint(atk.append_row(sys.argv[1], ['twin', 'A', 'B', 'spawned', sys.argv[2], '-', 'cmux']))")
ps = [subprocess.Popen([sys.executable, "-c", pre + code, LED4, "S%d" % i], stdout=subprocess.PIPE, text=True)
      for i in range(8)]
wins = [p.communicate()[0].strip() for p in ps]
check("R9 8 parallel appends of one name -> exactly one row, exactly one True",
      sum(1 for l in open(LED4) if l.startswith("twin\t")) == 1 and wins.count("True") == 1, wins)

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
