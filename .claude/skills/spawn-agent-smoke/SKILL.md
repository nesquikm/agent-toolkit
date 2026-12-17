---
name: spawn-agent-smoke
description: Smoke-test the spawn-agent skill on this machine — a bounded, evidence-first run that proves a worker really spawns into a visible slot, becomes addressable, takes a task, replies, and is torn down without leaks. It detects whether this session is in cmux or in herdr and runs that host's variant of every host-specific check. Use when the user says "smoke test", "self-test", "does spawning still work", "verify the plugin", or runs /spawn-agent-smoke, and after editing the plugin or when a spawn run behaved oddly. Not for ordinary work — a request to spawn agents in order to get something done belongs to spawn-agent instead.
---

# Smoke-test `spawn-agent`

Fourteen checks, two workers, about eight minutes. It answers one question: **does this
plugin work on this machine right now** — after an edit, after a release, or when a
run has started feeling wrong.

**This skill is not shipped.** It lives in this repo's own `.claude/skills/`, so it
tests the working tree rather than anything a user installed. That is the point: in
this repo the working tree *is* what every session loads (see CLAUDE.md, "`git
checkout` is the deployment command"), and check 0 proves that rather than assuming
it.

It is not an audit. It does not read the skill for correctness; it makes the
machine prove the handful of things that have actually broken here, and that
reading cannot settle. Every check names the signal you look at and what its failure
means, because in this plugin several unrelated faults share one signature and "it
timed out" is not a diagnosis.

**Record as you go.** One row per check — number, PASS or FAIL, and the literal
output you based it on. Do not batch the verdict to the end; a run that dies at
check 8 still has seven results worth reporting.

**Three attempts, then move on.** The auto-mode classifier denies calls that would
have worked — a placement command was denied twice in a row and succeeded on the third
identical attempt. The denial says so — it comes back as an explicit, labelled error
block naming the classifier, so you can tell it from a real failure by reading it.
What it does not tell you is anything about the command: a denial is no evidence the
command would have failed, and the classifier is not deterministic across identical
attempts. Reissue the same `Bash` call up to three times before recording FAIL, and
record *denied* rather than *failed* when that is what it was.

**One command per `Bash` call.** Same reason as the skill under test — a long
compound command is denied as a unit and denials escalate. The blocks here are
grouped for reading.

## 0. Resolve the plugin root, then the staleness gate

Two things have to be true before anything below means anything: you must be testing
the bytes that sessions actually load, and this session must have been started after
those bytes were written.

### 0a. Which plugin root, and is it the one that gets loaded

This skill gets no `${CLAUDE_PLUGIN_ROOT}` — that token is substituted only for
skills inside a plugin, and this one deliberately is not. Resolve it from the repo,
then prove the resolution against every profile's marketplace registration:

```bash
python3 - <<'PY'
import glob, json, os, subprocess, sys

top = subprocess.run(["git","rev-parse","--show-toplevel"],
                     capture_output=True, text=True).stdout.strip()
if not top:
    sys.exit("FAIL not inside a git checkout -- cannot locate the plugin root")
root = os.path.join(top, "plugins", "agent-toolkit")
manifest = os.path.join(root, ".claude-plugin", "plugin.json")
if not os.path.exists(manifest):
    sys.exit("FAIL no plugin manifest at %s" % manifest)
print("repo         :", top)
print("plugin root  :", root)
print("version      :", json.load(open(manifest))["version"])

# Does any profile actually load from here? EVERY profile, not the active one:
# this was an `or`, so a set CLAUDE_CONFIG_DIR short-circuited the glob and the
# check examined exactly one profile while its verdict claimed "at least one".
# Deliberately NOT peer.roots(): that filters on a `sessions/` directory, which a
# profile that loads a plugin need never have.
profiles = [d for d in os.environ.get("CLAUDE_CONFIG_DIR","").split(":") if d] \
           + sorted(glob.glob(os.path.expanduser("~/.claude")) +
                    glob.glob(os.path.expanduser("~/.claude-*")))
seen = set()
profiles = [d for d in profiles
            if not (os.path.realpath(d) in seen or seen.add(os.path.realpath(d)))]
agree = 0
for p in profiles:
    km = os.path.join(p, "plugins", "known_marketplaces.json")
    try:
        entry = json.load(open(km)).get("agent-toolkit")
    except (OSError, ValueError):
        continue
    if not entry:
        print("  %-24s not registered" % os.path.basename(p)); continue
    src = entry.get("source", {}).get("source")
    loc = entry.get("installLocation", "")
    same = bool(loc) and os.path.exists(loc) and os.path.samefile(loc, top)
    agree += same and src == "directory"
    print("  %-24s source=%-9s loads=%s%s"
          % (os.path.basename(p), src, loc, "  <-- THIS TREE" if same else ""))
print("ROOT:", "PASS - at least one profile loads this tree directly" if agree
      else "FAIL - no profile loads this tree; you would be testing bytes nobody runs")
PY
```

**It reads every profile, and the `or` that used to make it read one was a real
defect rather than a tidiness point.** With `CLAUDE_CONFIG_DIR` set — which it is in
every session that runs this — the glob was short-circuited, so the check examined the
active profile and then announced "at least one profile loads this tree". Measured
2026-09-07: it printed one line for `.claude-st` and never looked at `~/.claude`, which
registers this same tree as a `directory` source and is the profile every spawned worker
registers in. Invert the machine — a `github` source on the active profile, a
`directory` source on the other — and it fires its own FAIL, "no profile loads this
tree; you would be testing bytes nobody runs", on a healthy checkout.

**It builds that list itself rather than importing `peer.roots()`, and that is
deliberate.** `peer.roots()` keeps only profiles that have a `sessions/` directory,
which is right for "where might a session be registered" and wrong here: a profile can
load a plugin without ever having run a messaging session, and dropping it would
under-report the thing this check exists to prove.

**A `github` source here is a FAIL, not a footnote.** Under a `directory` source
Claude Code loads the plugin from this working tree, so an edit is live in the next
session. Under a `github` source it serves a version-keyed cache instead, and this
whole procedure would be measuring a tree no session reads. Both profiles on this
machine were `directory` sources pointing at this repo when this was written.

**Keep the plugin root it prints.** Every block below writes it out in full; there is
no token to lean on.

### 0b. The staleness gate — **check the served text first, then this**

**The premise this gate was built on was falsified on 2026-09-04.** It assumes skill
text is pinned at session start; measured on CLI 2.1.260, a session started at
16:10:09 was served `SKILL.md` edits written at 16:24:36, and a later edit to an
already-invoked skill was picked up on re-invocation in that same session. The roster
of *which* skills exist refreshes asynchronously — a brand-new skill is briefly
`Unknown skill` — but the text of an existing one is not frozen. See CLAUDE.md,
"A session *does* see its own edits to a skill".

**So run the direct check before the clock below, and let it decide:**

> Grep the skill text you were actually served — it is in your context — for a marker
> you know you just wrote. Present means you are testing the current bytes, whatever
> the mtime arithmetic says. That is the fact this whole section is a proxy for.

The clock still earns its place for the case the direct check cannot cover: **you did
not make the edit and do not know what marker to look for.** Then session-start-versus-
mtime is real evidence that something changed under you, and worth acting on.

**A FAIL here is therefore no longer a stop on its own.** It fails *closed* — on
2026-09-04 it reported `STALE SESSION` for a session demonstrably holding the current
text, and following it would have refused a valid run. Record the FAIL, run the direct
check, and report which one you acted on and why.

Subagents are the one part of the old model left standing: they inherit their host's
text, so re-running this inside a `Task` refreshes nothing. That was verified
2026-08-09 and has not been re-measured since.

**Only `SKILL.md` goes through the roster at all.** Everything else the skill ships —
`lib/*.py`, `hosts/*.md`, `hosts/*.py` — is opened at use time, by `Read` or by
`python3`, so it is always the current bytes on disk with no refresh in between. Their
mtimes are deliberately excluded from the clock below; including them would fail sessions
that are perfectly current, and the gate would then be wrong in the *safe* direction,
which is still wrong.

**Both halves reach the session you are already in; they differ only in when.** A host
file or a script is current the instant you read it. An existing `SKILL.md` is current
after the next roster refresh, which happens on its own while the session runs and
announces nothing — so an edit you just made is normally served, and grepping the text
you were handed for a marker you wrote is how you know rather than guess. The one case
that genuinely waits is a **brand-new** skill, which answers `Unknown skill` until the
roster next picks it up.

The sentence that used to sit here said an edit to `SKILL.md` "needs a new `claude`".
That is the falsified premise this section opens by retiring, and it survived thirty
lines below its own correction — which is the more useful lesson than either version of
the rule: when a measurement reverses a rule, the rule is usually written down in more
than one place.

```bash
python3 - "<the plugin root check 0a printed>" $$ <<'PY'
import json, os, subprocess, sys, time

def ps(fmt, pid):
    r = subprocess.run(["ps", "-o", fmt, "-p", str(pid)], capture_output=True, text=True)
    return r.stdout.strip()

root = sys.argv[1]
pid = int(sys.argv[2])
for _ in range(8):
    argv0 = (ps("command=", pid).split() or [""])[0]
    if os.path.basename(argv0).startswith("claude"):
        break
    parent = ps("ppid=", pid)
    if not parent or int(parent) <= 1:
        sys.exit("no claude ancestor above pid %s -- check the session start time by hand" % sys.argv[2])
    pid = int(parent)
else:
    sys.exit("no claude ancestor within 8 levels of pid %s" % sys.argv[2])

texts = [os.path.join(d, f) for d, _, fs in os.walk(os.path.join(root, "skills"))
         for f in fs if f == "SKILL.md"]
newest, newest_path = max((os.path.getmtime(p), p) for p in texts)
started = time.mktime(time.strptime(ps("lstart=", pid)))
print("newest text  :", time.ctime(newest), "->", os.path.relpath(newest_path, root))
print("session      :", pid, "started", time.ctime(started))
print("GATE:", "PASS - session postdates the skill text" if started > newest
      else "FAIL - STALE SESSION, start a fresh claude before smoke-testing")
PY
```

**It walks the process tree instead of taking the parent of `$$`, and that is not
tidiness.** Run through any extra shell layer, the naive form names that layer's
parent — a process born seconds ago, which is *newer* than any edit, so the gate
reports PASS for a session that is arbitrarily stale. Measured while writing this
file — through one wrapping `zsh` the naive form resolved a pid 2 h 38 m younger than
the real session and flipped a genuine FAIL to PASS, while the form above returned
the same `claude` pid at zero, one and two extra levels of shell. A gate that fails
open is worse than no gate.

**Keep the pid it prints.** Check 1 needs it.

**On FAIL where the direct check above also says stale**, open a new tab yourself and
run `/spawn-agent-smoke` there — that is the unambiguous case, and the sentence that
used to sit here ("a `claude` started after the edit is the only thing that loads it")
is the falsified premise, not a reason. Two notes on the alternatives:

- Quitting and relaunching in **this** slot works too, and inherits this slot's
  ledger file, because the ledger is keyed by the host's slot id and that outlives
  any one `claude`. Check 2 is where that shows up.
- Having a *spawned worker* run this procedure also works — the worker is a new
  `claude` with a current snapshot. But a stale supervisor is following stale spawn
  instructions to create it, so report that the tab was opened under old text.

This gate is not theoretical. Writing the original on 2026-08-09, the authoring
session had started at 13:16:29 and the newest `SKILL.md` was written at 15:42:13 — a
session two and a half hours behind the text it would have claimed to test.

## 1. Preflight — which host, and five things that cost nothing

### 1a. Host detection, by precedence

```bash
if [ "${HERDR_ENV:-}" = 1 ]; then echo "HOST=herdr"
elif [ -n "${CMUX_SURFACE_ID:-}" ]; then echo "HOST=cmux"
else echo "HOST=none"; fi
```

PASS on `herdr` or `cmux`. **`none` means stop** — nothing below this line can run
outside a supported host. Record which host you got; every check marked *host* below
has one variant per host and you run only yours.

**Then prove the precedence is doing something, not just sitting there.** This is the
check that would have caught the bug the precedence rule exists for:

```bash
echo "HERDR_ENV=[${HERDR_ENV:-}]  HERDR_PANE_ID=[${HERDR_PANE_ID:-}]  CMUX_SURFACE_ID=[${CMUX_SURFACE_ID:-}]"
```

- On **herdr**, `CMUX_SURFACE_ID` being *non-empty* is not a failure — it is the
  expected inherited value when the herdr server was started from a cmux surface, and
  seeing it is a PASS for this check, because it proves the precedence rule is load
  bearing on this machine rather than theoretical. What would be a FAIL is the skill
  going on to *use* it, which checks 5 and 11 catch by asserting the ledger path.
- On **cmux**, `HERDR_ENV` must be empty. If both are set and `HERDR_ENV=1`, you are
  in herdr regardless of what the cmux variables say.

### 1b. Host preflight — *host*

**cmux:**

```bash
cmux --json identify
```

PASS if it returns JSON with a `caller` block. That block is where you are; `focused`
is wherever the user has drifted to, and the two routinely differ — they did while
this was written (`caller` in `workspace:3`, `focused` in `workspace:1`). Never place
anything by `focused`.

**herdr:**

```bash
herdr pane current --current
```

PASS if it returns a `PaneInfo` whose `pane_id` equals `$HERDR_PANE_ID`. Then run it
*without* `--current` and record the difference: without a target herdr answers with
the server's focused pane, which may belong to the user or another client. Two
different answers here is a PASS and is exactly why every later command passes an
explicit id.

**The same answer both ways is not a failure either** — it means focus simply happened
to be on the calling pane when you looked, which is common when the user is watching
the session that is running this. Record it and move on. The assertion that decides
this check is `pane_id == $HERDR_PANE_ID` under `--current`; the divergence is evidence
when it appears, not a requirement. Observed identical on 2026-08-12.

Also assert the server is reachable, because every herdr check below depends on it:

```bash
herdr status 2>&1 | grep -A1 '^server' | grep -q 'running' && echo "PASS herdr server running" || echo "FAIL no herdr server"
```

### 1c. The name flag — *core*

```bash
claude --help | grep -- '-n, --name'
```

PASS on `-n, --name <name>  Set a display name for this session`. The name is the
only join key this plugin has; without the flag nothing downstream works, and the
failure would surface much later as a worker that never registers under the name you
expect.

### 1d. Permission class — *core*

```bash
CLPID="<the session pid check 0b printed>"
ps -o command= -p "$CLPID" \
  | grep -qE -- '--dangerously-skip-permissions|--permission-mode[= ]bypassPermissions' \
  && echo "FAIL bypass class - messaging will be held in both directions" \
  || echo "PASS prompting class"
```

Take the pid from check 0b rather than deriving it again — for the reason check 0b
gives, a second derivation is a second chance to inspect the wrong process, and here
that would clear a bypass session as safe.

A bypass-class supervisor is deaf and mute to peer messages by default — the task is
held at the worker and the reply is held here, each behind a dialog somebody has to
find. Checks 8 and 9 would then fail for a reason that has nothing to do with the
plugin. This grep only sees flags passed at launch; if the mode was changed in-session
the session's own status line is the authority (`⏵⏵ auto mode on`, and so on).

### 1e. The ledger rail — *host binding, core assertion*

Your host's binding line — one of these, not both:

```bash
CALLER_SLOT="$CMUX_SURFACE_ID"                  # cmux
CALLER_SLOT="${HERDR_PANE_ID//:/-}"             # herdr
```

**Re-derive it in every later block that uses it, and never carry it forward.** A
`Bash` call's shell state does not outlive the call — measured 2026-08-12, `export
CALLER_SLOT_PROBE=…` read back **empty** in the next `Bash` call *and* empty inside a
`Monitor` command, while `$CMUX_SURFACE_ID` was visible in both because it is a real
environment variable. So a block below that merely *uses* `${CALLER_SLOT}` is using the
empty string, and none of the paths it builds will error — they will quietly be wrong.
The blocks below therefore each carry the binding and a guard. That is not repetition
to be tidied away; deleting it is the bug.

```bash
CALLER_SLOT="$CMUX_SURFACE_ID"                  # cmux -- or the herdr line above
[ -n "$CALLER_SLOT" ] || { echo "FAIL empty slot -- stop here"; exit 1; }
LEDGER="${TMPDIR:-/tmp}/spawn-agent/${CALLER_SLOT}.tsv"
echo "ledger: $LEDGER"
[ -s "$LEDGER" ] && { echo "STOP this session already owns spawned workers:"; cat "$LEDGER"; } \
  || echo "PASS no live ledger for this slot"
```

**Read the printed path on both hosts.** `…/spawn-agent/.tsv` — nothing between the
slash and the `.tsv` — is the empty-slot failure above, and it is the one to catch here
because every later check builds the same path. On cmux it must carry the surface uuid.

**This is a rail, not a check.** A non-empty ledger means the session in this slot has
workers it has not finished with, and check 12 deletes the ledger and closes what it
lists. Run the smoke test somewhere else instead. Do not "just move it aside" — the
rows are the only record of which slots that run may close.

**On herdr, read the printed path before you continue.** It must contain the
sanitised pane id (`w9-p2`), not a colon and not a cmux uuid. A path with a uuid in it
is the inherited-`CMUX_SURFACE_ID` bug, live, and it is the one failure that would
silently merge this run's ledger with every other herdr pane's.

**What that forbids is a colon or a cmux uuid — not a letter.** herdr slot ids are opaque
and routinely letter-suffixed, and one of those can read as a placeholder that never got
substituted: the examples in this file are all `w9:p2`-shaped, so a caller pane of `w9:pN`
with a ledger at `w9-pN.tsv` looks exactly like a literal `<N>` left behind by a broken
expansion. It is not one. `hosts/herdr.md` says so outright — "Ids are opaque and you must
not pattern-match them" — and on 2026-08-12 `herdr pane list` confirmed `w9:pN` as a real,
live pane while a careful cmux agent, reading that run's evidence, was flagging the
filename as suspect. The suspicion was reasonable and the conclusion was wrong; settle it
with `herdr pane list`, never with the shape of the string.

## 2. The stale-ledger guard — three fixtures, no spawn — *core*

The ledger path is keyed by the slot id, so relaunching `claude` in the same slot
reopens the previous run's file, rows and all, including rows in a shape this version
no longer writes. The watcher reads column 1 as a name; on a five-column ledger it
watches session uuids and matches nothing.

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID"
mkdir -p "$D"
: > "$D/empty.tsv"
printf 'a\tb\tc\td\te\tf\tcmux\n' > "$D/ok7.tsv"
printf 'a\tb\tc\td\te\tf\t\n' > "$D/nohost7.tsv"
printf 'a\tb\tc\td\te\tf\n' > "$D/legacy6.tsv"
printf 'a\tb\tc\td\n' > "$D/legacy4.tsv"
```

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID"
for f in empty ok7 nohost7 legacy6 legacy4; do
  awk -F'\t' -v k=7 'NF && (NF!=7 || $k=="") {print FILENAME": "NR" columns="NF" host=["$k"]"; bad=1} END{exit bad}' "$D/$f.tsv"
  echo "$f -> exit=$?"
done
```

PASS on exactly `empty -> exit=0`, `ok7 -> exit=0`, `nohost7 -> exit=1`,
`legacy6 -> exit=1` and `legacy4 -> exit=1`, each refusal preceded by its own line
naming the file — `columns=7 host=[]`, `columns=6 host=[]`, `columns=4 host=[]`.
Measured in that order 2026-08-17.

**Two refused fixtures are formats this skill itself shipped, and that inversion is the
point.** Four columns was the format until ownership landed; six was the format until
the host column landed. Each has to be rejected for its own reason. A four-column row
carries no minted session id, so it cannot prove the worker is ours, and `owned.py`
exits 3 on exactly that. A six-column row proves ownership fine but names no host, so
its columns 2 and 3 cannot be safely resolved by anybody — which is the defect the
seventh column exists for. A `columns=6` line here is not a bug in the row you just
wrote; it is another session's ledger, inherited through the slot.

**`nohost7` is the fixture for the term that is easy to mistake for padding.** `awk`
counts a trailing empty field, so a row ending in a tab is seven columns wide and says
nothing about its host — `NF!=7` passes it and only the emptiness test catches it.

**And there is one thing this check provably cannot catch**, which is why the skill
writes `-` and not `""` into column 6: a row whose *sixth* field is empty still counts
seven fields with a non-empty tag, so it exits 0 here while the cleanup loop reads it
back as `pid=[cmux] host=[]`. Measured 2026-08-17. The placeholder is the only guard
against that; this check is not a second one.

**Fixtures, never the real ledger.** An empty file must pass — the setup block
`touch`es one before the first row exists.

## 3. The collision guard, and the address `peer.py` must refuse to mint — *core*

A name collision mis-delivers a task, and the deeper failure is that a name resolved
to a socket at all. `peer.py` now answers one question — *is this name taken* — and
**refuses to hand out an address for any of them**, because a name it resolved could
belong to any session holding that name, including one the user started by hand.

The guard is still only worth anything if it sees a name that is **in use but
unreachable** — registered under a live pid, with no messaging socket. Build that
session rather than hunting the machine for one:

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID/fixture-profile"
mkdir -p "$D/sessions"
printf '{"pid":1,"name":"smoke-victim-probe","cwd":"/","sessionId":"fixture-only"}\n' > "$D/sessions/1.json"
```

```bash
P="<plugin root>/skills/spawn-agent/lib/peer.py"
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID/fixture-profile"
CLAUDE_CONFIG_DIR="$D" python3 "$P" smoke-victim-probe name;    echo "  name    exit=$?"
CLAUDE_CONFIG_DIR="$D" python3 "$P" smoke-victim-probe address; echo "  address exit=$?"
CLAUDE_CONFIG_DIR="$D" python3 "$P" no-such-session-xyz name;   echo "  absent  exit=$?"
```

PASS on exactly:

```
smoke-victim-probe
  name    exit=0
  address exit=1
  absent  exit=1
```

with the `address` line preceded by a refusal on stderr naming `owned.py`. **That
refusal is the whole check.** It must fail for the *categorical* reason — this script
does not serve addresses — and not merely because this fixture happens to lack a
socket. Reversed, one `peer.py <name>` turns any name off `ListAgents` into a live
`uds:` target, which is the reported incident in a single command.

One property of `peer.py` makes that fixture work, and it is load-bearing:
- **`alive()` returns `True` on `PermissionError` from `os.kill(pid, 0)`**, and a
  non-root user signalling **pid 1** (launchd on macOS) raises exactly that. So pid 1
  is permanently "alive" with no race against a real process and no cleanup dependency.

**`CLAUDE_CONFIG_DIR` no longer makes this hermetic, and you should not expect it to.**
`roots()` puts that variable first and then appends `~/.claude` and every `~/.claude-*`,
because the name namespace is machine-wide while discovery is not — measured 2026-08-13,
15 live sessions across two profiles of which the default profile could see 9, so a
single-profile check calls a name free that another profile is holding. The fixture
still works because nothing real is called `smoke-victim-probe`; it is isolated by its
name, not by its profile.

**A sentinel pid will not do here, and it fails in the direction you would not guess.**
`alive()` rejects non-positive pids *before* it signals anything — `pid <= 0` returns
`False` — so a record carrying `"pid":-1` or `"pid":0` is simply dead to `peer.py`, the
`name` form exits 1, and the fixture fails its own PASS block on the very first line.
Measured 2026-08-12 against this `peer.py`: `pid=1` prints the name at exit 0, while
`pid=-1` and `pid=0` each print nothing at exit 1. That guard exists because a *naive*
liveness test — `os.kill(rec.get("pid") or -1, 0)` — signals `-1`, which addresses every
process the user may signal and answers *yes*, classing a record with no usable pid as
alive; `peer.py` carries a comment about it at `alive()`. The fixture therefore needs a
pid that the guard accepts and the kernel will answer for, which is why it uses a real
one.

Cleanup is already covered — the fixture sits under `${TMPDIR:-/tmp}/spawn-agent-smoke/`,
which check 12 step 4 removes along with the rest of this run's scratch. There is no
extra teardown step, and because that directory is keyed by `$CLPID` it is this run's
alone — a concurrent smoke run on the same machine has its own.

**Why a fixture and not the live registry.** Until 2026-08-12 this check hunted the
machine's own sessions for a named-but-socketless one. That shape is a pre-v2.1.224
artifact, so it ages off a machine as sessions turn over: 6 of 7 live sessions had no
socket on 2026-08-09, and 0 of 10 three days later. The hunt started coming back empty,
the check recorded SKIPPED, and on a fully-updated machine that skip was permanent — a
reassuring SKIPPED reported forever while the guard underneath it went untested. The
fixture makes this a real PASS/FAIL on every run, on every host, updated or not.

The census that revealed it is still worth running once, for context. Record it in the
run's notes **beside** check 3's row — never as check 3's own "literal signal", which is
the four-line PASS block above and nothing else, and never as a gate on whether the
check runs:

```bash
python3 -c '
import glob, json, os, sys
sys.path.insert(0, "<plugin root>/skills/spawn-agent/lib")
import peer
roots = peer.roots()
live = sock = 0
for d in roots:
    for p in glob.glob(os.path.join(d, "sessions", "*.json")):
        try:
            r = json.load(open(p))
        except (OSError, ValueError):
            continue
        pid = r.get("pid")
        if not isinstance(pid, int) or pid <= 0:
            continue
        try:
            os.kill(pid, 0)
        except PermissionError:
            pass
        except OSError:
            continue
        live += 1
        sock += bool(r.get("messagingSocketPath"))
print("%d live sessions, %d with a socket, %d without" % (live, sock, live - sock))'
```

## 3b. Ownership — `owned.py` must refuse whatever it cannot prove — *core*

Checks 2 and 3 prove a name can be seen. This one proves a name is **not enough**, and
that a *ledger* with nothing to prove it by is refused rather than trusted — the two
halves of the guarantee the whole skill now rests on. Hermetic: one fixture profile,
six fixture ledgers, nothing spawned.

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID/own-fixture"
# `$D/home` is a fake HOME, and it is what keeps this check hermetic. owned.py
# sweeps `~/.claude` and every `~/.claude-*` as well as CLAUDE_CONFIG_DIR, so
# without it these fixtures would read the machine's real profiles.
mkdir -p "$D/sessions" "$D/spawn-agent" "$D/home/.claude-other/sessions"
# pid 1 is permanently "alive" for the reason check 3 gives, and it is the only pid
# these records need -- what is being faked is the REGISTRY, not the process table.
printf '{"pid":1,"name":"smoke-own-probe","cwd":"/","sessionId":"11111111-1111-1111-1111-111111111111","messagingSocketPath":"/tmp/cc-socks/1.sock"}\n' > "$D/sessions/1.json"
# Two more records, one name, one minted id between them: the ambiguous case, made
# reachable without racing anything real. A different name from the probe above, so
# the other four fixtures resolve to exactly one record as before.
printf '{"pid":1,"name":"smoke-own-dup","cwd":"/","sessionId":"33333333-3333-3333-3333-333333333333","messagingSocketPath":"/tmp/cc-socks/1.sock"}\n' > "$D/sessions/2.json"
printf '{"pid":1,"name":"smoke-own-dup","cwd":"/","sessionId":"33333333-3333-3333-3333-333333333333","messagingSocketPath":"/tmp/cc-socks/1.sock"}\n' > "$D/sessions/3.json"
printf 'smoke-own-probe\tL1\tL2\tspawned\t11111111-1111-1111-1111-111111111111\t1\tcmux\n'  > "$D/spawn-agent/led-ok.tsv"
printf 'smoke-own-probe\tL1\tL2\tspawned\t99999999-9999-9999-9999-999999999999\t-\therdr\n' > "$D/spawn-agent/led-foreign.tsv"
printf 'smoke-own-probe\tL1\tL2\tspawned\t\t-\tcmux\n'                                      > "$D/spawn-agent/led-legacy.tsv"
printf 'smoke-own-probe\tL1\tL2\tspawned\t11111111-1111-1111-1111-111111111111\t1\tcmux\n'  > "$D/spawn-agent/led-nosidecar.tsv"
printf 'smoke-own-dup\tL1\tL2\tspawned\t33333333-3333-3333-3333-333333333333\t1\tcmux\n'    > "$D/spawn-agent/led-ambiguous.tsv"
# Six columns, no host, sidecar present -- what a mid-upgrade supervisor writes. It
# must still resolve, because only the markdown enforces the width.
printf 'smoke-own-probe\tL1\tL2\tspawned\t11111111-1111-1111-1111-111111111111\t1\n'        > "$D/spawn-agent/led-nohost.tsv"
# The cross-profile case: this record sits under a profile CLAUDE_CONFIG_DIR does
# NOT name, which is where a spawned worker's record really lands.
printf '{"pid":1,"name":"smoke-own-cross","cwd":"/","sessionId":"44444444-4444-4444-4444-444444444444","messagingSocketPath":"/tmp/cc-socks/4.sock"}\n' > "$D/home/.claude-other/sessions/4.json"
printf 'smoke-own-cross\tL1\tL2\tspawned\t44444444-4444-4444-4444-444444444444\t1\tcmux\n'  > "$D/spawn-agent/led-crossprofile.tsv"
# Five of the six get a sidecar. Without one they would all stop at the sidecar
# check and never reach the assertion they exist to make.
for f in ok foreign legacy ambiguous nohost crossprofile; do
  printf '22222222-2222-2222-2222-222222222222' > "$D/spawn-agent/led-$f.owner"
done
```

**The ledgers go in `$D/spawn-agent/`, not in `$D`, and the directory name is the
load-bearing part.** The enforcement sub-check below points `TMPDIR` at `$D`, and the
guard globs `$TMPDIR/spawn-agent/*.tsv` — so this layout is what lets one set of
fixtures serve both halves. It is also what keeps the guard's glob off the **live**
ledgers in the real `${TMPDIR:-/tmp}/spawn-agent/`, which belong to running sessions
and which nothing in this check may read, write or point at.

```bash
O="<plugin root>/skills/spawn-agent/lib/owned.py"
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID/own-fixture"
for f in ok foreign legacy nosidecar nohost; do
  CLAUDE_CONFIG_DIR="$D" HOME="$D/home" python3 "$O" "$D/spawn-agent/led-$f.tsv" smoke-own-probe >/dev/null 2>&1
  printf '  %-12s -> exit=%s\n' "$f" "$?"
done
CLAUDE_CONFIG_DIR="$D" HOME="$D/home" python3 "$O" "$D/spawn-agent/led-ambiguous.tsv" smoke-own-dup >/dev/null 2>&1
printf '  %-12s -> exit=%s\n' ambiguous "$?"
# The address matters here, not just the code: exit 0 with the WRONG socket would
# mean it resolved something other than the record under the unnamed profile.
a=$(CLAUDE_CONFIG_DIR="$D" HOME="$D/home" python3 "$O" "$D/spawn-agent/led-crossprofile.tsv" smoke-own-cross 2>/dev/null)
printf '  %-12s -> exit=%s %s\n' crossprofile "$?" "$a"
CLAUDE_CONFIG_DIR="$D" HOME="$D/home" python3 "$O" "$D/spawn-agent/led-ok.tsv" no-row-for-this >/dev/null 2>&1
printf '  %-12s -> exit=%s\n' norow "$?"
CLAUDE_CONFIG_DIR="$D" HOME="$D/home" python3 "$O" "" smoke-own-probe >/dev/null 2>&1
printf '  %-12s -> exit=%s\n' noledger "$?"
```

PASS on exactly:

```
  ok           -> exit=0
  foreign      -> exit=3
  legacy       -> exit=3
  nosidecar    -> exit=5
  nohost       -> exit=0
  ambiguous    -> exit=4
  crossprofile -> exit=0 uds:/tmp/cc-socks/4.sock
  norow        -> exit=2
  noledger     -> exit=2
```

**The padding is not decoration.** This block is read under a heading that says
"exactly", so an unpadded `echo` would differ textually from every expected line and
invite a FAIL on a passing run.

**`foreign` is the reported incident, reduced to one line.** The name matches a live
session; the minted id does not. Exit 0 there would mean the ledger trusts a name, and
the run would drive a session it never started.

**`legacy` must fail the same way, not more softly.** That row carries the four-column
format every earlier version of this skill wrote, padded out to the current width — the
minted id in column 5 is the empty one, so there is nothing to check and therefore no
ownership. Read the fixture rather than the name: columns 6 and 7 hold `-` and a host
token like every other row here, because the width is enforced only by the markdown and
a row this file writes has to be one `owned.py` would really be handed. A silent pass
there re-opens the bug for every ledger already on disk.

**`nosidecar` is the same row as `ok` with the sidecar removed, and that is the whole
point of it.** The row is well-formed and names a live session carrying the
minted id — everything `ok` has. What it cannot show is *whose* the ledger is, and
before exit 5 existed it resolved to a working `uds:` address anyway. That is not
hypothetical: a supervisor serving pre-sidecar skill text against these scripts wrote
exactly this file by hand, had every `SendMessage` to that worker gated in both
directions, and was sent by the skill's own diagnostic to a tool that reported nothing
wrong. Exit 0 here is that bug, restored.

**`nohost` must exit 0, and its passing is the assertion.** It is `ok` with column 7
removed — the shape a supervisor serving pre-upgrade skill text writes into its own
ledger, since `lib/*.py` is opened at use time and is always current while this text is
served from a roster that refreshes asynchronously, so pre-upgrade instructions and
post-upgrade scripts can be live at once. (The older wording here said the text was
pinned at session start; check 0b retired that premise and this was the third copy of
it.) Every reader in this plugin indexes the ledger with a length guard and
none checks the column count, so ownership is unaffected by the width; the only thing
that enforces seven is the markdown at the setup block. That is what makes the upgrade
survivable in the direction that matters: a mid-upgrade supervisor keeps resolving its
own workers for its whole life, and it is the *next* session in that slot that refuses
the file loudly, at check 2's gate, rather than acting on rows it cannot attribute.

**`crossprofile` is the only case here that fails against the code as it shipped
before 2026-09-07, and that is what makes it worth having.** Its record sits under
`$D/home/.claude-other`, a profile `CLAUDE_CONFIG_DIR` does not name — which is where a
spawned worker's record really lands, because a worker does not register in its
supervisor's profile. `owned.py` used to read `CLAUDE_CONFIG_DIR` and fall back to
`~/.claude` only when it was unset, so it searched one profile while `peer.py`
deliberately searched them all; this row answered **exit 1**, and a readiness loop
built on that reports a healthy, addressable worker as one that never started. Run it
against the old `registry_roots` and it returns 1; against the current one, 0 and the
socket under the unnamed profile. **Assert the address, not just the code** — exit 0
with any other socket means it resolved something that is not this record.

**The `$D/home` fake `HOME` is load-bearing for every fixture above it, not just that
one.** Once `owned.py` sweeps `~/.claude` and `~/.claude-*`, a check that did not
override `HOME` would read the machine's real profiles, and "hermetic" in this check's
first paragraph would stop being true. It is also what lets the cross-profile record
exist at all without writing a stray profile into the operator's home directory, where
it would outlive the run and be swept by every later `peer.py` call.

**Widening the search could have broken `ambiguous`, and the shape of the dedupe is
why it did not.** More than one live session answering is exit 4, a hard stop, so any
change that lets one session be seen twice converts a healthy worker into a refusal to
proceed. Constructed deliberately: a second profile whose `sessions/` is a **symlink**
to another's survives `peer.roots()`'s dedupe, which compares profile directories and
not what is under them. Without a record-level guard `ok` returns
`exit=4, 2 live sessions answer (pids 1, 1)` — measured. `owned.py` therefore dedupes
on **file identity** (`st_dev`, `st_ino`), which collapses one file reached by two
paths and leaves two distinct files alone. That distinction is exactly what these
fixtures need: `2.json` and `3.json` below are **byte-identical**, and they must still
count as two.

**`ambiguous` is the one HARD STOP that nothing else here reaches.** Two registry
records, one name, one minted id between them — the state measured on 2026-08-13 when
two live sessions were started with the same `--session-id` and both registered
without error. `owned.py` must refuse to pick, and the fixture is deliberately named
`smoke-own-dup` rather than `smoke-own-probe` so that adding it leaves the other rows
resolving to exactly one record, as they did before.

**`noledger` is the path that used to be a stray file in your repo.** Before the
existence check, an empty first argument was answered as a *missing sidecar*, and the
repair line it printed ended in a bare relative `.owner` — one paste away from
dropping that file wherever the shell happened to be standing. An empty `$LEDGER` is
the ordinary way in, since a Bash call's variables do not survive the call. Exit 2
names the real fault instead.

**And the `ok` row is the regression that matters most.** It must exit 0 *and* print a
`uds:` address, because the reply path depends on it: if ownership is too strict, every
worker becomes unaddressable and the skill stops working rather than stops hijacking.
Note what its sidecar proves and what it does not: under the fixture profile `me.py`
cannot resolve this session at all, so the owner-mismatch branch falls through by
design and the value in the file is never compared. `ok` therefore tests that a
*present* sidecar does not block — which is exactly the property `nosidecar` is
paired against.

### `me.py` must sweep the same profiles — *core*

Every assertion above has a precondition none of them states: `owned.py`'s exit 3 for an
**owner mismatch** runs only where `me.py` can resolve this session, and until
2026-09-16 `me.py` was the one script here that looked in a different set of places —
`CLAUDE_CONFIG_DIR`'s segments, or `~/.claude` when that was unset, and never the
`~/.claude-*` glob that `peer.py`, `owned.py`, the watcher and the guard hook all sweep.
A supervisor whose own record sits in a profile `CLAUDE_CONFIG_DIR` does not name
resolved nothing, and that hard stop went quietly inert.

It reuses 3b's fixture profile and needs one thing none of the rows above do: `me.py`
resolves its own `claude` ancestor, so no record keyed to the fixture's pid 1 can ever
match it. The record has to carry the **real** pid.

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID/own-fixture"
M="<plugin root>/skills/spawn-agent/lib/me.py"
O="<plugin root>/skills/spawn-agent/lib/owned.py"
printf '{"pid":%s,"name":"smoke-me-cross","cwd":"/","sessionId":"55555555-5555-5555-5555-555555555555","messagingSocketPath":"/tmp/cc-socks/5.sock"}\n' "$CLPID" \
  > "$D/home/.claude-other/sessions/$CLPID.json"
CLAUDE_CONFIG_DIR="$D" HOME="$D/home" python3 "$M" sessionId
printf '  %-12s -> exit=%s\n' me-cross "$?"
# With this session now resolvable under the fixture, the owner-MISMATCH branch is
# reachable for the first time: led-ok's sidecar names 2222…, which is not us.
CLAUDE_CONFIG_DIR="$D" HOME="$D/home" python3 "$O" "$D/spawn-agent/led-ok.tsv" smoke-own-probe >/dev/null 2>&1
printf '  %-12s -> exit=%s\n' ownermismatch "$?"
# And a sidecar that DOES name us returns the same row to 0, which is what proves
# the line above came from the comparison and not from some other refusal.
CLAUDE_CONFIG_DIR="$D" HOME="$D/home" python3 "$M" sessionId > "$D/spawn-agent/led-ok.owner"
CLAUDE_CONFIG_DIR="$D" HOME="$D/home" python3 "$O" "$D/spawn-agent/led-ok.tsv" smoke-own-probe >/dev/null 2>&1
printf '  %-12s -> exit=%s\n' ownermatch "$?"
printf '22222222-2222-2222-2222-222222222222' > "$D/spawn-agent/led-ok.owner"   # put it back
rm -f "$D/home/.claude-other/sessions/$CLPID.json"                             # and put THIS back
```

PASS on exactly:

```
55555555-5555-5555-5555-555555555555
  me-cross     -> exit=0
  ownermismatch -> exit=3
  ownermatch   -> exit=0
```

**Run this sub-check after 3b's matrix, never before, and note that it cleans up after
itself.** It is the one block here that makes this session resolvable under the fixture
profile, and that is precisely what flips `led-ok.tsv` from `ok -> exit=0` to
`ownermismatch -> exit=3`. Both readings are correct for their own precondition.

**The two `put it back` lines are what make a re-run honest, and leaving them out was
measured on 2026-09-16.** Ordering advice covers one pass; it does not cover running the
matrix again, which is an ordinary thing to do while debugging. With this session's record
left behind under the fixture profile, a second pass of 3b's matrix answers `ok -> exit=3`
instead of 0, `nohost -> exit=3`, `ambiguous -> exit=3` instead of 4, `norow -> exit=3`
instead of 2, and `crossprofile -> exit=3` **with its asserted address gone** — five of
nine lines false-FAIL, all pointing at code that is fine. A fixture a check mutates is a
fixture that check has to restore.

**`ownermismatch` is a branch no fixture reached before 2026-09-16.** `foreign`'s exit 3
comes from the *name-collision* arm — a live session holding the name that this run did
not spawn — while this one comes from the sidecar comparison, and the two share an exit
code without sharing a line of reasoning. Until this pair existed, the arm that answers
"whose ledger is this" was asserted nowhere, and the smoke suite recorded its inertness
under the fixture profile as expected behaviour, which pinned the gap open instead of
closing it.

**The asymmetry is the assertion, so do not "fix" a failure by pointing
`CLAUDE_CONFIG_DIR` at the profile holding the record.** `$D` deliberately has a
`sessions/` directory of its own and no record for this pid; the one that answers is
under `$D/home/.claude-other`, which the variable never names. That is the shape
`owned.py` and the watcher were both widened for on 2026-09-07, measured on a live
worker — and it is reached without a worker at all here.

**It is falsifiable against the version it replaces, which is what makes it worth
running.** The pre-2026-09-16 `me.py` prints `me: no session record for claude pid
<CLPID> under <D>` and exits 1 on this exact fixture — measured 2026-09-16, both
versions, same fixture, one run. Check 3b's own nine lines are untouched by it: this
writes a new record under a pid that is not 1 and reads a field none of them read.

### The enforcement layer — it ships, so its absence is a FAIL

A `PreToolUse` hook on `SendMessage` gates sends independently of the skill, and it is
**part of the plugin**: `hooks/spawn-agent-guard.py`, wired by `hooks/hooks.json`. It
used to be an untracked file in one profile's `~/.claude/hooks/`, which is why this
block once announced a SKIP. It no longer may — a missing guard now means the plugin
is incomplete, and the run is trusting prose alone.

First the wiring, which costs nothing and catches the whole class of failure where the
script is fine and nothing ever calls it:

```bash
python3 - "<plugin root>" <<'PY'
import json, os, sys
root = sys.argv[1]
bad = []
hj = os.path.join(root, "hooks", "hooks.json")
if not os.path.isfile(hj):
    sys.exit("  hooks.json     -> FAIL missing at %s" % hj)
print("  hooks.json     -> present")
try:
    cfg = json.load(open(hj))
except ValueError as exc:
    sys.exit("  parses         -> FAIL %s" % exc)
print("  parses         -> ok")
entries = [h for group in cfg.get("hooks", {}).get("PreToolUse", [])
           for h in group.get("hooks", [])
           if "SendMessage" in (group.get("matcher") or "")]
if not entries:
    sys.exit("  matcher        -> FAIL no PreToolUse entry matching SendMessage")
print("  matcher        -> SendMessage, %d command(s)" % len(entries))
for h in entries:
    cmd = h.get("command", "")
    toks = [t for t in cmd.split() if "CLAUDE_PLUGIN_ROOT" in t]
    if not toks:
        print("  command path   -> FAIL names no plugin-root path: %r" % cmd)
        bad.append(True)
    for tok in toks:
        p = tok.strip("\"'").replace("${CLAUDE_PLUGIN_ROOT}", root)
        gone = not os.path.isfile(p)
        print("  command path   -> %s%s" % (p, "   MISSING -- FAIL" if gone else ""))
        bad.append(gone)
    t = h.get("timeout")
    ok = isinstance(t, int) and not isinstance(t, bool) and 1 <= t <= 120
    print("  timeout        -> %r%s" % (t, " seconds" if ok else "  FAIL not an int in 1..120 seconds"))
    bad.append(not ok)
sys.exit(1 if any(bad) else 0)
PY
```

PASS on exactly these seven lines, and exit 0:

```
  hooks.json     -> present
  parses         -> ok
  matcher        -> SendMessage, 2 command(s)
  command path   -> <plugin root>/hooks/spawn-agent-guard.py
  timeout        -> 10 seconds
  command path   -> <plugin root>/skills/spawn-agent/lib/worker-event.py
  timeout        -> 5 seconds
```

**Two commands since 11k, in this order.** The second is the worker-side hook. On a
`SendMessage` from a spawned worker it denies a send to a dead `uds:` socket and
records failed sends. The two never both decide on one call, and 11k's X cases assert
that. A count of 1 means that hook is not wired for `SendMessage`, so a stranded worker
stays silent.

**A missing line is the failure, which is why the expected output is enumerated rather
than described.** The first version of this block iterated the command's tokens and
printed a `command path` line only for one containing `${CLAUDE_PLUGIN_ROOT}` — so a
`hooks.json` naming an absolute path instead, which is exactly what a bad merge
restoring the old hand-wired `python3 '/Users/ns/.claude/hooks/spawn-agent-guard.py'`
would produce, printed **four lines and exited 0**. It passed by not testing anything.
Absence of a FAIL is not a PASS unless you know how many lines to count; the loop now
records that nothing matched and fails on it.

**The command path is the assertion with teeth.** `${CLAUDE_PLUGIN_ROOT}` is expanded
by Claude Code at execution time, so a typo in it is not a startup error and not a log
line — the hook simply never runs, and a guard that never runs is byte-for-byte
indistinguishable from a guard with no objection. Resolving the token by hand against
the root check 0a derived is the only cheap way to see it.

**The `timeout` is asserted by type and range, not by presence.** It is in seconds, so
a four-digit value is not milliseconds — it is a timeout of over an hour, which behaves
as none at all right up until a hook hangs and takes the session with it. A presence
check prints `timeout -> 10000 seconds` and calls it PASS, committing precisely the
mistake the sentence above it warns about; `1..120` is the range a `SendMessage` gate
can defensibly sit in.

Then the guard's own behaviour, which is the part that matters:

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID/own-fixture"
G="<plugin root>/hooks/spawn-agent-guard.py"
[ -f "$G" ] || G=~/.claude/hooks/spawn-agent-guard.py   # legacy hand-wired copy
[ -f "$G" ] || { echo "  FAIL no guard at either path -- it ships now"; exit 1; }
echo "  guard: $G"
# 1. A session that owns nothing, sending to the fixture worker -> ask.
printf '{"session_id":"00000000-0000-0000-0000-000000000000","tool_name":"SendMessage","tool_input":{"to":"uds:/tmp/cc-socks/1.sock","message":"x"}}' \
  | TMPDIR="$D" CLAUDE_CONFIG_DIR="$D" python3 "$G" > "$D/ask.out" 2>&1
X=$?
DEC=$(python3 -c 'import json,sys
print(json.load(open(sys.argv[1]))["hookSpecificOutput"]["permissionDecision"])' \
  "$D/ask.out" 2>/dev/null || echo "<no decision -- see $D/ask.out>")
echo "  ask       -> decision=$DEC exit=$X"
```

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID/own-fixture"
G="<plugin root>/hooks/spawn-agent-guard.py"
[ -f "$G" ] || G=~/.claude/hooks/spawn-agent-guard.py   # legacy hand-wired copy
[ -f "$G" ] || { echo "  FAIL no guard at either path -- it ships now"; exit 1; }
# 2. The SAME send, from the session named in led-ok.owner -> silence.
printf '{"session_id":"22222222-2222-2222-2222-222222222222","tool_name":"SendMessage","tool_input":{"to":"uds:/tmp/cc-socks/1.sock","message":"x"}}' \
  | TMPDIR="$D" CLAUDE_CONFIG_DIR="$D" python3 "$G" > "$D/pass.out" 2>&1
X=$?
[ -s "$D/pass.out" ] && cat "$D/pass.out"     # anything here is the failure, shown
echo "  passthru  -> exit=$X bytes=$(wc -c < "$D/pass.out" | tr -d ' ')"
```

PASS on exactly:

```
  guard: <plugin root>/hooks/spawn-agent-guard.py
  ask       -> decision=ask exit=0
  passthru  -> exit=0 bytes=0
```

**Read the `guard:` line, do not skim past it.** It says which of the two paths answered,
and the plugin one is the only one that passes cleanly: falling through to
`~/.claude/hooks/` means the shipped file is missing and you are testing a legacy copy
that exists on this machine and on no user's. Record that as a FAIL of the *plugin* even
when the two assertions below it are green.

**Assert the decision string, not the byte count, and this is the check correcting
itself.** An earlier version of this block printed `bytes=` on the `ask` line and
called it PASS for anything non-zero. Measured against a stub that is the real guard
with `"ask"` replaced by `"allow"`: the guard answers 356 bytes, the stub 358 — both
non-zero, both accepted, while the paragraph below calls the second a FAIL. A byte
count cannot see the one field this check is about. `decision=allow` is a FAIL; it
would wave through exactly the send the guard exists to catch.

`bytes=` stays on the pass-through line because there 0 **is** the assertion — there
is no decision to name when a guard correctly says nothing.

**Both blocks stop on a missing guard, rather than one announcing the failure and then
running anyway.** The `|| { …; exit 1; }` form is what makes the announcement true.
With `2>&1` capturing the interpreter's own error, a guard at neither path would
otherwise print two unexplained lines instead of the one that names the fault. The
earlier version of this exited **0** with the word SKIP, which was correct while the
guard was an untracked file in one profile and is a false PASS now that it ships.

**Both directions, because `ask` alone is passed by a guard that asks for
everything** — and that is not a straw man, it is the live symptom this check was
extended for: a supervisor whose ledger had no `.owner` was gated on *every*
`SendMessage`, in both directions, by a guard that looked perfectly healthy against
the one-payload version of this check. The second payload is the first with one field
changed, so the pair isolates ownership as the only variable: same target, same
profile, same ledgers, different `session_id`. Silence and exit 0 is the whole
assertion — the guard emits nothing when it has no objection, and any output at all
there means an owned worker is being gated.

**`TMPDIR` is mandatory on both lines, alongside `CLAUDE_CONFIG_DIR`.** The guard finds
ledgers by globbing `$TMPDIR/spawn-agent/*.tsv`, so it is `TMPDIR` — not
`CLAUDE_CONFIG_DIR` — that decides which ownership records it reads at all. Pointing it
at `$D` is what makes the pass-through payload's ownership resolvable, and it is also
what keeps the guard's glob off the live ledgers in the real
`${TMPDIR:-/tmp}/spawn-agent/`, which belong to running sessions and are none of this
check's business.

**`CLAUDE_CONFIG_DIR` is mandatory on both lines too, and leaving it off passes for the
wrong reason.** The guard only interposes on targets it can resolve to a *live registry
record*; everything else it deliberately lets by, because an unresolvable `to` is an
in-process subagent or a teammate and gating those would put a prompt in front of
ordinary work. Without the fixture profile on the path, pid 1 resolves to nothing, the
guard passes through, and the check prints an empty line that reads exactly like "no
hook installed". Verified 2026-08-13 in both forms: silent without the variable, `ask`
with it.

The two gate different halves of the pass-through assertion, so neither is optional
there. `CLAUDE_CONFIG_DIR` makes the **target** resolve; `TMPDIR` makes the
**ownership** resolve. Miss the first and the guard is silent because it sees no peer
— a silence indistinguishable from the one being asserted. Miss the second and it sees
the peer but no proof, and prints `ask` where this check demands nothing.

### The two defects the guard shipped to fix — regression cover

Both were live in the guard on the day it moved into the plugin, and neither is
covered by the pair above. Both are written in the **ask-versus-silence** direction:
each asserts the *absence* of a prompt in a state where the broken version raised one,
or vice versa, so a regression flips a line rather than leaving the output unchanged.

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID/own-fixture"
G="<plugin root>/hooks/spawn-agent-guard.py"
# SELF-SCOPE: a ledger directory holding a .tsv and NO .owner. Nothing in it is
# provably anyone's, so every pass the guard could grant is unreachable and the
# only thing it can add is a prompt -- it must return before it resolves a target.
R="$D/regress-selfscope"
mkdir -p "$R/spawn-agent"
printf 'w\tL1\tL2\tspawned\t11111111-1111-1111-1111-111111111111\t1\n' > "$R/spawn-agent/led.tsv"
printf '{"session_id":"00000000-0000-0000-0000-000000000000","tool_name":"SendMessage","tool_input":{"to":"uds:/tmp/cc-socks/1.sock","message":"x"}}' \
  | TMPDIR="$R" CLAUDE_CONFIG_DIR="$D" python3 "$G" > "$R/out" 2>&1
echo "  selfscope -> exit=$? bytes=$(wc -c < "$R/out" | tr -d ' ')"
```

PASS on `selfscope -> exit=0 bytes=0`. It discriminates: the pre-ship guard answers
**362** bytes of `ask` on this fixture, because it read the `.tsv`, found no sidecar
beside it, proved nothing, and asked — which is what every user who installed the
plugin and never spawned would have got on every `SendMessage`.

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID/own-fixture"
G="<plugin root>/hooks/spawn-agent-guard.py"
# TMPDIR: a set-but-empty TMPDIR once left the ledger directory as the RELATIVE
# path `spawn-agent`, i.e. the cwd. Same payload from two directories, one of
# which holds a complete ledger + sidecar.
R="$D/regress-tmpdir"
mkdir -p "$R/holds/spawn-agent" "$R/sibling"
printf 'w\tL1\tL2\tspawned\t11111111-1111-1111-1111-111111111111\t1\n' > "$R/holds/spawn-agent/led.tsv"
# The sidecar names the SENDER, and the row's minted id names the target. Both
# must match or the planted ledger grants nothing even to a broken guard, the two
# cwds agree for the wrong reason, and the check passes vacuously.
printf '00000000-0000-0000-0000-000000000000' > "$R/holds/spawn-agent/led.owner"
for c in holds sibling; do
  ( cd "$R/$c" && printf '{"session_id":"00000000-0000-0000-0000-000000000000","tool_name":"SendMessage","tool_input":{"to":"uds:/tmp/cc-socks/1.sock","message":"x"}}' \
    | TMPDIR="" CLAUDE_CONFIG_DIR="$D" python3 "$G" 2>&1 | wc -c | tr -d ' ' \
    | sed "s/^/  tmpdir cwd=$c -> bytes=/" )
done
```

PASS when the two byte counts are **identical**. That is the invariant, stated as the
property rather than as a number: the ledger directory is not the cwd, so the cwd
cannot change the answer. Measured against the pre-fix guard the two lines differ —
**0 from `holds`, 356 from `sibling`**, silence and `ask` for one payload — which is a
file in a repository deciding whether a stranger's send goes through. The shipped
guard answers 0 from both.

**Why identity and not a literal `bytes=0`.** A set-but-empty TMPDIR correctly resolves
to `/tmp/spawn-agent`, and whether *that* directory holds sidecars is a property of the
machine, not of the guard. Both counts are 0 wherever it is absent, as here — but
pinning the number would turn a machine that happens to have one into a FAIL for a
perfectly correct guard, and a smoke check that cries wolf gets read as noise. Record
the two numbers next to the verdict either way.

## 4. The prune, in four directions — *core*

The documented one-liner matches the **name** as a whole field. Three of these four
directions are properties it must keep; the fourth is the regression test for the bug
that made it stop being a `grep`, and it is the one with teeth.

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID"
LEDGER="$D/prune.tsv"
printf 'w1\tSU-AAA\tPU-AAA\treported\tS1\t-\tcmux\n' > "$LEDGER"
name=w1
[ -n "$name" ] && { awk -F'\t' -v k=1 -v want="$name" 'NF && $k != want' "$LEDGER" > "$LEDGER.tmp"; mv "$LEDGER.tmp" "$LEDGER"; }
echo "A: rows=$(wc -l < "$LEDGER" | tr -d ' ') tmp=$(ls "$LEDGER.tmp" 2>/dev/null | wc -l | tr -d ' ')"
```

PASS on `A: rows=0 tmp=0`. This is the last-row case, which on a one-worker run is the
only prune the run ever does. **Read what it proves now, because the premise inverted in
v0.9.1.** Under the old `grep` this direction caught a `&&` joiner — `grep` exits 1 when
it selects nothing, so the `mv` was skipped and a ghost row and a stray `.tmp` survived.
`awk` exits **0** whether or not it selects anything (measured on exactly this fixture),
so that failure is gone and `&&` would pass here too. What A still proves is that the
last row is removable at all and that no `.tmp` is left behind.

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID"
LEDGER="$D/prune.tsv"
printf 'w1\tSU-AAA\tPU-AAA\treported\tS1\t-\tcmux\nw2\tSU-BBB\tPU-BBB\treported\tS2\t-\tcmux\n' > "$LEDGER"
unset name
[ -n "$name" ] && { awk -F'\t' -v k=1 -v want="$name" 'NF && $k != want' "$LEDGER" > "$LEDGER.tmp"; mv "$LEDGER.tmp" "$LEDGER"; }
echo "B: rows=$(wc -l < "$LEDGER" | tr -d ' ') bytes=$(wc -c < "$LEDGER" | tr -d ' ')"
```

PASS on `B: rows=2 bytes=72` — untouched. An unset variable is reachable by *following*
the skill rather than by ignoring it, since variables die with each `Bash` call and the
prune reads as a standalone command. **This premise also changed.** Under `grep` an
unguarded empty variable installed nothing over the whole file — `rows=0 bytes=0`, exit
0, measured 2026-08-09. Under `awk` an empty `want` keeps every row whose column 1 is
non-empty, so the unguarded form leaves this fixture at `rows=2` as well. The guard is
now refusing a caller that lost its loop variable, not preventing a catastrophe, and B
asserts the guard is still *there* rather than that removing it destroys anything.

The third direction asserts that the one-liner needs **no** host term:

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID"
LEDGER="$D/prune.tsv"
printf 'w1\tSU-AAA\tPU-AAA\treported\tS1\t-\tcmux\nw3\tw9:p3\tterm_658d\treported\tS3\t-\therdr\n' > "$LEDGER"
name=w1
[ -n "$name" ] && { awk -F'\t' -v k=1 -v want="$name" 'NF && $k != want' "$LEDGER" > "$LEDGER.tmp"; mv "$LEDGER.tmp" "$LEDGER"; }
echo "C: rows=$(wc -l < "$LEDGER" | tr -d ' ') left=$(cut -f1 "$LEDGER" | tr '\n' ',')"
```

PASS on `C: rows=1 left=w3,` — the cmux row went and the herdr row stayed. Run it once
more with `name=w3` and it must answer `left=w1,`. The name is host-free, so this is now
a property that holds by construction rather than one that depended on two id alphabets
failing to overlap; keep the direction anyway, because "by construction" is a claim and
this is the measurement of it.

The fourth is the regression test, and it is the reason this section exists in its
current form. **Run the control alongside it — an assertion that cannot fail is not an
assertion:**

```bash
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID"
LEDGER="$D/prune.tsv"
ROWS='w1\tw9:p3\tterm_a\treported\tS1\t-\therdr\nw2\tw9:p30\tterm_b\treported\tS2\t-\therdr\n'

printf "$ROWS" > "$LEDGER"
name=w1
[ -n "$name" ] && { awk -F'\t' -v k=1 -v want="$name" 'NF && $k != want' "$LEDGER" > "$LEDGER.tmp"; mv "$LEDGER.tmp" "$LEDGER"; }
echo "D: rows=$(wc -l < "$LEDGER" | tr -d ' ') left=$(cut -f1 "$LEDGER" | tr '\n' ',')"

printf "$ROWS" > "$LEDGER"
l1=w9:p3
[ -n "$l1" ] && { grep -v -F "$l1" "$LEDGER" > "$LEDGER.tmp"; mv "$LEDGER.tmp" "$LEDGER"; }
echo "D-control: rows=$(wc -l < "$LEDGER" | tr -d ' ')"
```

PASS on **`D: rows=1 left=w2,`** and **`D-control: rows=0`**, and both halves are
required. `D` is the fix: `w9:p3` and `w9:p30` are distinct rows and pruning one leaves
the other. `D-control` replays the shipped-until-v0.9.1 `grep -v -F` on the same fixture
and must **destroy both rows while exiting 0** — a valid, non-empty locator, so the
emptiness guard never fires and nothing anywhere reports a fault.

A `D-control` of `rows=1` is a **FAIL of the check, not a pass of the code**: it means
the fixture no longer reproduces the bug, so `D` is asserting nothing. herdr reaches this
collision as soon as a server session has created ten-plus panes, since its pane ids
climb and are never reused; cmux was safe from it by accident, its uuids being
fixed-width and unable to prefix-collide.

## 5. Arm a deaf watcher and wait for `WARN` — *core*

A watcher that matches nothing used to be indistinguishable from a healthy watcher
whose workers are still busy. Prove it now says so. This runs **concurrently** with
everything below — arm it, keep going, and collect its line later.

Name the scratch ledger with this slot's id so the leak proof in check 12 catches
this watcher too.

Create its ledger first, with one row naming nobody:

```bash
CALLER_SLOT="$CMUX_SURFACE_ID"                  # cmux -- or CALLER_SLOT="${HERDR_PANE_ID//:/-}"
[ -n "$CALLER_SLOT" ] || { echo "FAIL empty slot"; exit 1; }
CLPID="<the session pid check 0b printed>"
D="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID"
mkdir -p "$D"
printf 'smoke-warn-nobody\tL1-X\tL2-X\tspawned\n' > "$D/warn-${CALLER_SLOT}.tsv"
ls "$D"/warn-*.tsv
```

That `ls` is the check on the check: the name it prints must contain your slot id. A
bare `warn-.tsv` means the binding line above was dropped, the file is in the wrong
place, and the `Monitor` below — which takes the slot written out literally — will be
armed on a path that does not exist. That produces `WARN ledger unreadable, watching
nothing:` instead of this check's PASS line, which reads as the exact regression check 5
exists to catch, on a completely healthy watcher.

Then arm the `Monitor` tool with this `command`, **with `<plugin root>` and
`<CALLER_SLOT>` written out literally** — `Monitor` runs its own shell, which never saw
your assignments:

```bash
python3 -u "<plugin root>/skills/spawn-agent/lib/watch-workers.py" \
    "${TMPDIR:-/tmp}/spawn-agent-smoke/<CLPID>/warn-<CALLER_SLOT>.tsv" 1
```

PASS on exactly one line, about 30 seconds in:

```
WARN ledger has 1 row(s), none match a live session name: /…/warn-<slot>.tsv
```

Measured in that form on 2026-08-09. Note the shape of the assertion: **one** line,
naming the "rows match nothing" case, and no second one afterwards. Two `WARN`s, or a
`GONE`, or silence past a minute, are all FAIL. Silence in particular is the exact
regression this exists to catch.

**Give that `Monitor` an explicit timeout, and not a short one — use 180 s.** The command
above names none, while the assertion in the paragraph you just read makes *silence past
a minute* a FAIL. Those two only compose if the watching window comfortably outlives the
minute: a `Monitor` that expires at or near 60 s cannot tell "no `WARN` ever came" from
"the window shut before one was due", and the check stops being decidable in either
direction. The floor is therefore **120 s** — past the FAIL threshold with room left to
observe that no *second* `WARN` follows the first — and 180 s is what to actually pick.
Both green runs on 2026-08-12, one on cmux and one on herdr, chose 180 s independently
and both saw the single line at about 30 s, leaving two full minutes of quiet as
evidence rather than as an unmeasured gap.

**And assert the shipped arm block names the parameter that exists.** Static, no worker,
no `Monitor` — it reads the text a supervisor is about to follow:

```bash
K=plugins/agent-toolkit/skills/spawn-agent/SKILL.md
grep -c 'timeout_ms' "$K"
grep -c 'persistent: true' "$K"
```

PASS is a non-zero first number and a **zero** second one. Both halves are the assertion.
`Monitor`'s schema is `required: ["description","timeout_ms"]` with
`additionalProperties: false` and no `persistent` anywhere — re-read off the loaded tool
on 2026-09-16 — so a skill that told you to pass `persistent: true` was naming a key that
makes the call *rejected*, and naming no key for the one thing that governs how long the
watch lives. It shipped that way for long enough that the 30-minute expiry it produces
was being read as a watcher that died.

Note what this check deliberately does **not** do: it does not re-measure the cap. The
schema states it — `minimum: 1000`, `maximum: 3600000`, with anything above 1800000
clamped to 1800000 — so a check that armed a `Monitor` for longer and timed how long it
lived would take half an hour to confirm a documented number. Keep the two failures
apart when reading a bad arm: 1800001–3600000 is a silent clamp, above 3600000 is a
rejected call.

**The run's own watcher takes a timeout too, and the suite used to name one only here.**
This check's 180 s belongs to the *deaf* watcher; checks 7 and 9 arm the real one and
stated no timeout at all, which is how a run of this suite could never observe the
expiry that the field hit. Arm that one at `1800000` — the same value the skill now
tells a supervisor to use — so the suite exercises the shipped instruction rather than a
shorter one written only for the deaf case.

Keep the task id. Checks 11 and 12 both need it -- 11 reads its lines, 12 stops it.

## 6. Rails for everything below this line

The remaining checks create and destroy a real slot. These are not advice:

- Spawn only into **your own workspace**, anchored on your own slot. Never into what
  is focused.
- **Close nothing that is not in this run's ledger**, however idle it looks.
- **Never close your own slot** (`$CMUX_SURFACE_ID` / `$HERDR_PANE_ID`). Assert it by
  hand before every close.
- **cmux:** never `close-others`, `close-left`, `close-right`, or `close-workspace`.
  One split for the whole run.
- **herdr:** never `herdr workspace close`, and **never `herdr server stop`** — it
  kills every pane process the server owns, including the user's. One tab per worker.

## 7. One real spawn — follow `spawn-agent`, do not reimplement it

**Open `<plugin root>/skills/spawn-agent/SKILL.md` and the host file for your host,
and follow "Spawn one agent" as written.** Read them from disk with `Read` — this
skill is not the plugin, so it has no loaded copy to lean on. The point of the check
is that the shipped procedure works; a hand-rolled launch tests your typing. Two deliberate substitutions, and no others:

- `NAME` is `smoke-$$` or anything else unlikely to collide, within
  `[a-z][a-z0-9_-]{0,31}`.
- `REPO` is a **throwaway checkout whose path contains a space and is unique to this
  run**, created below. Both properties are load-bearing. The space exercises cmux's
  quoting fix — an unquoted path dies at `cd` before `claude` ever starts, and zsh's
  message for it is the unhelpful `string not in pwd` — and on both hosts it gives the
  cwd verification power it does not otherwise have, since a comparison against a path
  you would have landed in anyway proves nothing.

```bash
CLPID="<the session pid check 0b printed>"
REPO="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID/smoke repo"
mkdir -p "$REPO"
git -C "$REPO" init -q
[ -d "$REPO/.git" ] && echo "PASS scratch repo: $REPO"
```

**The `$CLPID` in that path is what keeps the folder-trust gate reachable, and without
it this procedure quietly stops testing the thing it claims to.** Trust is recorded per
path in the profile's `~/.claude.json` as `hasTrustDialogAccepted`, and it **outlives the
directory** — teardown's `rm -rf` deletes the folder while the trust record stays. So a
fixed scratch path is gated on a machine's *first* run and silently pre-trusted on every
run after that, which retires the gate-clearing half of 7d and 7e and all of 7d's
failure-signature table. Caught on 2026-08-12, when a cmux run registered at `n=0` with
no gate at all and the earlier record was still in the profile — including one under the
pre-rename `…/cmux-spawn-agent-smoke/smoke repo`.

A fresh pid per run means a fresh path, so the gate fires every time. It also means the
profile accumulates one trust record per smoke run; they are inert, and clearing them is
optional housekeeping, not part of this procedure.

**`$CLPID` is per SESSION, not per run, and a second run in the same session lands back
on the pre-trusted path.** Observed 2026-09-07 on a second pass: the path was already
marked `hasTrustDialogAccepted`, so the gate did not fire and 7d and 7e had nothing to
clear — the same silent retirement a fixed path causes, reached by re-running rather
than by re-machining. If you are re-running inside one session, suffix the path
(`.../$CLPID/smoke repo pass2`) and **say in the report that you did**, because the path
is what the cwd assertion at the end of 7e compares against.

**The pid sits on the run directory rather than on the repo name, and that is doing a
second job.** Every scratch artifact this procedure writes — the check 2 and 4 ledger
fixtures, check 3's `fixture-profile/`, check 5's deaf ledger, this repo — lives under
`…/spawn-agent-smoke/$CLPID/`, so two smoke runs on one machine cannot touch each
other's files and teardown removes only its own subtree. That is not hypothetical:
measured 2026-08-12, a cmux run and a herdr run were started minutes apart, the
fixture names were fixed (`empty.tsv`, `ok4.tsv`, `prune.tsv`, `fixture-profile/`), and
the first to finish `rm -rf`'d the shared directory out from under the second — taking
its fixtures, its deaf-watcher ledger and its scratch repo. Nothing broke that time
because the second run had already closed its workers, but the ordering was luck: fired
a minute earlier it would have deleted a live worker's cwd while that worker sat in it.
Check 4 is the one that could have been corrupted invisibly, since its two halves write
different content to the same `prune.tsv`.

Record the baseline before you place anything — *host*:

```bash
# cmux: panes and surfaces in this workspace
cmux --json --id-format both tree --workspace "$CMUX_WORKSPACE_ID" | python3 -c '
import json, sys
panes, surfaces = set(), set()
def walk(n):
    if isinstance(n, dict):
        ref = str(n.get("ref", ""))
        if ref.startswith("pane:"): panes.add(n.get("id"))
        if ref.startswith("surface:"): surfaces.add(n.get("id"))
        for v in n.values(): walk(v)
    elif isinstance(n, list):
        for v in n: walk(v)
walk(json.load(sys.stdin)["windows"])
print(len(panes), "panes,", len(surfaces), "surfaces")'
```

```bash
# herdr: tabs and panes in this workspace
herdr tab list --workspace "$HERDR_WORKSPACE_ID" | python3 -c '
import json, sys
t = json.load(sys.stdin)["result"]["tabs"]
print(len(t), "tabs,", sum(x["pane_count"] for x in t), "panes")'
```

Then follow the skill: collision check, place the slot, resolve both locators,
**write the ledger row**, arm the run's watcher, launch, wait for addressable.

### 7a. The slot is new, and it is not yours — *host*

The invariant is the same on both hosts and it is the one that matters: **the worker
did not land on top of the session the user is talking to.** The assertion differs
because the nesting is inverted.

**cmux** — the worker must be in a different *pane* from the caller, since a new
surface becomes its pane's selected tab and would cover you:

```bash
S="<plugin root>/skills/spawn-agent/hosts/cmux-surface.py"
SURF="<the surface:N the split printed>"
echo "worker pane: $(python3 "$S" "$SURF" pane_id)"
echo "caller pane: $(python3 "$S" "$CMUX_SURFACE_ID" pane_id)"
```

PASS when both resolve and the two uuids **differ**, and the topology count has gone
up by one pane and one surface.

**herdr** — the worker must be in a different *tab*, and the caller's tab must not
have gained a pane:

```bash
echo "worker pane: $L1"
herdr pane get "$L1" | python3 -c 'import json,sys; print("worker tab:", json.load(sys.stdin)["result"]["tab_id"])'
echo "caller pane: $HERDR_PANE_ID  caller tab: $HERDR_TAB_ID"
```

PASS when the worker's `tab_id` differs from `$HERDR_TAB_ID`, and the baseline count
has gone up by exactly one tab and one pane. A worker in your own tab is a split that
shrank the user's view, which is the herdr version of the same mistake.

### 7b. The row is on disk before anything is launched — *core*

```bash
CALLER_SLOT="$CMUX_SURFACE_ID"                  # cmux -- or CALLER_SLOT="${HERDR_PANE_ID//:/-}"
[ -n "$CALLER_SLOT" ] || { echo "FAIL empty slot"; exit 1; }
LEDGER="${TMPDIR:-/tmp}/spawn-agent/${CALLER_SLOT}.tsv"
awk -F'\t' '{printf "%d: %d cols:", NR, NF; for (i=1; i<=NF; i++) printf " [%s]", $i; print ""}' "$LEDGER"
```

**Brackets, and no whole-record reference.** The brackets are what make an empty field
visible — this check's own FAIL criterion is "any blank-looking field", which
unbracketed output cannot show you. And awk's whole-record variable, a dollar sign
followed by the digit zero, cannot appear here at all: a skill invoked with arguments
has every bare dollar-plus-digit replaced by one of those arguments before you read it.
Measured 2026-08-12 — an earlier version of this very block was served as
`{print NR": "NF" cols: "Run}`, `Run` being the first word of that run's arguments and
an uninitialised awk variable, so it printed every row blank on a perfectly healthy
ledger and framed it as the failure it was written to detect. `$i` is safe; only
dollar-plus-digit is substituted.

```bash
P="<plugin root>/skills/spawn-agent/lib/peer.py"
python3 "$P" "<NAME>" name; echo "registry exit=$?"  # name form only -- peer.py serves no address
```

PASS when the ledger holds exactly one **seven-column** row naming your worker — with a
minted uuid in column 5, a literal `-` in column 6, and your host's name in column 7 —
**and** the registry lookup exits 1. That pair is the whole ordering guarantee: a recorded slot
that is not yet running anything. Reversed, the window between the two holds a live
agent no ledger knows about, and a turn that dies inside it orphans the slot forever.

`awk: can't open file …` means no row was written at all — the launch happened without
a ledger, or the path is not the one the setup block built. Either is a FAIL here.

Any blank-looking field is a FAIL, not cosmetics — tab is IFS whitespace, so the
cleanup loop's `read` shifts every column left and the row can never be offered for
closing. Column 5 must not be empty: an absent minted id is a row that can never prove
ownership, and `owned.py` exits 3 on it forever.

**Column 6 must read `[-]`, not `[]`, and this is the field that changed.** Before the
host column the unpinned pid was the last field, so an empty one was stripped as
trailing whitespace and nothing moved; now it is interior, and an interior empty field
collapses. Measured 2026-08-17: the same row written with an empty column 6 reads back
as `pid=[cmux] host=[]`, so every worker looks host-unknown until its pid is pinned in
7d — and a worker that never registers is never pinned, which is exactly the worker
whose slot most needs closing. Check 2's format gate cannot catch it: seven fields are
still counted and the tag is still non-empty, so it exits 0. This bracketed dump is the
only place it is visible.

Check what columns 2 and 3 hold for your host: cmux writes a surface uuid and a pane
uuid; herdr writes a pane id (`w9:p3`) and a terminal id (`term_…`).

**And column 7 must name the host check 1a printed.** This is the inherited-
`CMUX_SURFACE_ID` bug caught from a second angle, independent of 1e's ledger-path
test: a herdr run whose row says `cmux` means the setup block's detection did not run
the precedence table, and every locator in that row is about to be resolved by the
wrong file at teardown. The tag is derived from the same expression that chose your
host file, so disagreement between them is not possible in a healthy run — which is
what makes it worth asserting.

### 7c. Read the launch before you send it — *host*

**cmux:** the `cd` is the single most-dropped part of the launch line, it sits
mid-string, and a supervisor that had just read the warning dropped it on the very next
line it wrote. Before sending, confirm your `cmux send` payload literally contains
`cd \"$REPO\" && claude -n <NAME>` — escaped double quotes, not single ones, not bare.
Record the string you sent.

**herdr:** there is no shell payload to inspect, and the quoting class of bug cannot
occur, because `--cwd` is an argv element. Two different things must be true instead:

- `--cwd "$REPO"` was passed to `tab create` (or `pane split`). Omitted, the pane lands
  in the workspace default — measured as `/Users/ns`, **not** the caller's cwd — and
  then gates on *that* directory.
- the claude flags rode **after** the `--` separator in
  `herdr agent start <name> --kind claude --pane <id> -- -n <NAME>`. Without it herdr
  exits **2** with `unknown option: -n` and starts nothing. Record the exit code you
  got; a 2 here means you dropped the separator.

**cmux, and this half is about the target rather than the payload:** a launch that
reads perfectly can still be aimed at you. `--surface ""` and `--workspace ""` both fall
back to the *caller's* own, and every variable in that line died with the placement
call, so the failure mode is a launch line submitted into the supervisor's own input
box. Assert the target before sending, not after:

```bash
S="<plugin root>/skills/spawn-agent/hosts/cmux-surface.py"
SURF="<the surface ref §4 resolved, from ledger column 2>"
[ -n "$SURF" ] || { echo "FAIL empty surface -- this launch would go to the caller"; exit 1; }
[ "$(python3 "$S" "$SURF" id)" != "$CMUX_SURFACE_ID" ] || { echo "FAIL that is MY surface"; exit 1; }
echo "  target ok: $SURF is not this session's slot"
```

PASS is the `target ok` line. Both refusals are reachable and neither is theoretical:
the first is what an unbound `$SURF` produces, the second is what happens when the
placement step hands back the caller's own slot. Nothing else in this suite asserts
that a launch is aimed somewhere other than here — 7c's payload check passes on a
launch line typed into this very session.

### 7d. Readiness, and the failures that look identical — *core, with a host twist*

Run the skill's readiness loop, but bound it at 20 rather than 60 — you are expecting
a gate here, not hoping to avoid one:

```bash
O="<plugin root>/skills/spawn-agent/lib/owned.py"
L="<the ledger path the setup block built>"
n=0
until python3 "$O" "$L" "<NAME>" >/dev/null; do
  s=$?
  [ "$s" -ge 3 ] && { echo "STOP owned.py exit=$s -- see its stderr above"; break; }
  sleep 1
  n=$((n+1))
  [ "$n" -gt 20 ] && { echo "not addressable after ${n}s"; break; }
done
echo "loop ended at n=$n"
```

**Exit 3, 4 or 5 here is a FAIL of the run, not of the check.** They mean a live
session answers to your worker's name and is not the session you minted (3), that more
than one answers (4), or that the ledger has no `.owner` beside it (5). The first two
mean the ledger row and the machine disagree about who your worker is; the third means
the row cannot be attributed at all. None improves by waiting.

**5 is the one with a repair rather than a diagnosis**, and it points at the setup
block, not at the worker: the run reached this loop without writing its sidecar. Write
it — `python3 <plugin root>/skills/spawn-agent/lib/me.py sessionId > "${L%.tsv}.owner"`
— and say so in the report, because a run that got here is a run whose setup block was
not followed. `owned.py`'s own stderr names both paths for you.

A worker that never registers costs 21.8 s of wall clock there, measured — so the
bound is the difference between a check and a stall.

**On herdr this check has teeth that it does not have on cmux, and this is the single
most important host difference in the file.** `herdr agent start` returns
`interactive_ready: true`, `agent_status: "idle"`, exit 0, in about three seconds —
*while the worker is parked on the trust gate and has not registered at all*
(measured twice, 2026-08-12). So on herdr:

```
PASS = the loop hit its bound (or peer.py exits 1) even though `agent start` said ready
```

That is not a failure of the plugin; it is the plugin's readiness loop catching a host
that reports readiness it does not have. Record `agent start`'s own claim next to
`peer.py`'s answer — the contradiction *is* the evidence. Cross-check with the title:

```bash
herdr agent get "<NAME>" | python3 -c 'import json,sys; a=json.load(sys.stdin)["result"]; a=a.get("agent",a); print("title:",a["terminal_title"])'
```

`claude -n <NAME> …` (the raw argv) means gated; `✳ <NAME>` means really running.

If the loop exits early on cmux, PASS, and skip to 7e's trust-gate paragraph only if a
gate is on screen. If it hits the bound, **read the screen — this is mandatory and it
is the whole point of the check.** A screen read is a slot command like any other, so
`SKILL.md` wants 7e's occupant check in front of it; run that first if you are being
strict, and record it once:

```bash
cmux read-screen --workspace "$CMUX_WORKSPACE_ID" --surface "<SURF>"
herdr pane read "$L1" --source visible --lines 40
```

No worker signal fires during this window. `peer.py` exits 1; `ASK`, `ATTN` and `GONE`
are all polled from a registry record that does not exist yet. The screen is the only
place the reason is written:

| What the screen shows | What it means | What to do |
| --- | --- | --- |
| a shell prompt, `zsh:cd:1: string not in pwd: …` above it (cmux only) | the launch line lost its quoting and died at `cd` | FAIL check 7c. The payload was wrong, not the plugin |
| `Quick safety check: Is this a project you created or one you trust?` | the folder-trust gate — expected here, since the scratch repo is new to this profile | clear it, below, and count it as PASS |
| a shell prompt with no error, in the wrong directory | `--cwd` / `cd` was dropped | FAIL check 7c |
| a Claude prompt, no dialog | it booted but has not registered yet | re-run the loop once with a 40 bound before recording FAIL |

### 7e. Clear the gate — and prove the directory it names — *core*

**First the occupant check — assert it returns 0, and prove the assertion has teeth —
*host*.** `SKILL.md`'s "A slot is not a session" mandates this before every keystroke,
and this is the keystroke it bears hardest on: the worker is gated, so it has
registered nothing, and its ledger row is still unpinned. A check that could only join
on the pinned pid answers **3** here — a hard stop on the run's own worker, forbidding
the very keystroke that would clear the gate. That was the shipped behaviour until
2026-08-17, and this check is what catches it coming back.

**cmux** — the row's minted id, joined against the argv of the `claude` on that tty:

```bash
OC="<plugin root>/skills/spawn-agent/lib/occupant.py"
S="<plugin root>/skills/spawn-agent/hosts/cmux-surface.py"
TTY=$(python3 "$S" "<SURF>" tty)
[ -n "$TTY" ] && echo "tty=$TTY" || echo "FAIL no tty for that surface"
python3 "$OC" "$TTY" "$L" "<NAME>"; echo "occupant exit=$? -- PASS iff 0"
```

Then the control, against the **same tty and the same live process**, differing only
in whose worker the row claims is sitting in it:

```bash
CTL="${TMPDIR:-/tmp}/occupant-control.tsv"
sed 's/<the minted SID>/11111111-2222-3333-4444-555555555555/' "$L" > "$CTL"
python3 "$OC" "$TTY" "$CTL" "<NAME>"; echo "control exit=$? -- PASS iff 3"
rm -f "$CTL"
```

Record both numbers. `0` then `3` is the PASS. `3` then `3` is the pre-fix behaviour
and a FAIL of the plugin, not of the worker. **`0` then `0` is the worse FAIL** — it
means the check is passing everything rather than passing your worker, and an
assertion that cannot fail is not an assertion. Say what the control does and does not
prove: it swaps the *row*, not the process, so it proves the verdict is joined on
column 5 and not merely handed out. It does not prove two `claude`s on one tty are
separated correctly — that is not constructible here without starting a stranger in
the user's own terminal.

**herdr** — `PaneInfo` carries no tty, but `pane process-info` carries the pane's
`shell_pid` and `ps` turns that into one, so since 2026-08-17 `occupant.py` applies
here too and `hosts/herdr.md` §5 is the same three-part check. Assert all three, and
give each of them teeth:

```bash
OC="<plugin root>/skills/spawn-agent/lib/occupant.py"
SHPID=$(herdr pane process-info --pane "$L1" | python3 -c '
import json,sys
print(json.load(sys.stdin)["result"]["process_info"]["shell_pid"])')
TTY=$(ps -o tty= -p "$SHPID" | tr -d " ")
[ -n "$TTY" ] && echo "tty=$TTY" || echo "FAIL no tty behind $L1"
python3 "$OC" "$TTY" "$L" "<NAME>"; echo "occupant exit=$? -- PASS iff 0"
```

The control is the cmux one verbatim — same tty, same live process, only the row's
column 5 swapped — and it must answer **3**:

```bash
CTL="${TMPDIR:-/tmp}/occupant-control.tsv"
sed 's/<the minted SID>/11111111-2222-3333-4444-555555555555/' "$L" > "$CTL"
python3 "$OC" "$TTY" "$CTL" "<NAME>"; echo "control exit=$? -- PASS iff 3"
rm -f "$CTL"
```

`0` then `3` is the PASS, and `0` then `0` is the worse FAIL for the reason the cmux
half gives: an assertion that cannot fail is not an assertion.

**herdr can construct the two-process case cmux cannot.** The cmux control swaps the
row rather than the process, because starting a stranger in the user's own terminal is
not something a smoke run may do. Here both panes are the run's own, so if check 7c
placed a second worker, also run `occupant.py` with **worker A's ledger and worker B's
tty** and confirm **3**. That is a real foreign live `claude`, not a doctored row, and
it proves the separation the swap cannot. Skip it rather than spawn an extra worker for
it; note in the record which variant you ran.

Then the two herdr witnesses, from **`pane get`** — not `agent get`, which is addressed
by a mutable name:

```bash
herdr pane get "$L1" | python3 -c '
import json,sys
p=json.load(sys.stdin)["result"]["pane"]
print("terminal_id", p["terminal_id"])
print("agent_session", repr((p.get("agent_session") or {}).get("value","")))'
```

- **`terminal_id` must equal ledger column 3** — assert it, and give it teeth by
  comparing against some *other* pane's `terminal_id` and confirming that reports a
  mismatch.
- **`agent_session.value` must be empty here, and that is now an assertion.** Measured
  2026-08-17: the key is *absent* from `pane get` while the worker sits on the trust
  gate, and populates with the minted uuid within 1 s of the `enter` below.
  `pane.report_agent_session` is what writes it and a gated `claude` has not reached
  that call. A **non-empty** value at this point is a FAIL of the measurement this
  check rests on — say so and stop, because §5 scopes its stop rule to exactly this
  reading. Re-read it *after* the gate clears and assert it then equals column 5; that
  second read is the half that can catch a real mismatch, and it is where the teeth
  are.

**The empty reading is not on its own a licence to proceed, and 7e must not be written
as though it were.** §5 relaxes the weak witness only because the occupant join above
ran and returned 0 — measured the same day, a stranger's `claude` started in a worker's
own surviving pane leaves `terminal_id` matching *and* `agent_session` empty, so both
herdr witnesses say proceed and only `occupant.py` says stop. If the occupant block
above did not run, this check has proved nothing about ownership.

**Read the dialog before you press anything — both the directory it names and which row
carries the `❯`.** The directory must be the scratch repo. The `❯` row decides the
keystroke, and **there is no keystroke you can know before you read it.** `SKILL.md`'s
folder-trust section records this dialog rendering two different ways on this machine,
and on CLI 2.1.260 it came up unnumbered with the destructive option selected:

```
❯ No, exit
  Yes, I trust this folder
```

**A live run of this suite met that rendering again on 2026-09-07.** An earlier version
of this check told you the gate "is answered by `enter` alone, because option 1 is
already selected". Against that screen `enter` alone kills the worker mid-suite, and the
run survived only because its operator followed `SKILL.md` instead of this paragraph.
Neither the ordering nor the numbering is stable — that variant labels nothing — so the
`❯` row is the only thing here that is load-bearing.

Derive the sequence; do not recall it. If `❯` already sits on the trusting option,
`enter` is the whole answer:

```bash
cmux send-key --workspace "$CMUX_WORKSPACE_ID" --surface "<SURF>" enter
herdr pane send-keys "$L1" enter
```

A trust gate on a worker that has not registered yet took plain keys on 2026-11-30, so
this line carries no `--force`. If cmux refuses it with `is waiting on a question or
dialog`, re-read the screen before anything else, and add the flag only for the gate the
read shows (`hosts/cmux.md` §6).

If it does not, send one `down`, **re-read the screen and confirm the `❯` actually
moved**, and only then `enter` — which is exactly what the 2026-09-07 run did. What is
forbidden is the memorised `down`-then-`enter` sent without that second read: on the
numbered variant option 2 is "No, exit", so the reflexive rescue sequence terminates the
worker it was meant to save.

On herdr, also record the negative control if you have time: `esc` on that gate
cancels and exits `claude` cleanly without trusting anything (measured 2026-08-12).
That is the correct answer when the directory named is not the one you intended, and
knowing it is what keeps a supervisor from trusting a stranger's folder to unstick a
worker.

Then re-run the readiness loop, and verify where it landed. Compare the two as
**paths, not as strings**:

```bash
O="<plugin root>/skills/spawn-agent/lib/owned.py"
L="<the ledger path the setup block built>"
CLPID="<the session pid check 0b printed>"
REPO="${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID/smoke repo"
python3 -c '
import os, sys
want, got = sys.argv[1], sys.argv[2]
print("want:", want)
print("got :", got or "(nothing)")
if not got:
    sys.exit("FAIL owned.py printed no cwd -- not registered, not ours, or no .owner (5)")
print("PASS" if os.path.exists(got) and os.path.samefile(want, got) else "FAIL")
' "$REPO" "$(python3 "$O" "$L" "<NAME>" cwd)"
```

**Do not assert the two strings are equal.** On macOS a perfectly healthy run prints
two visibly different paths, for two independent reasons that both apply at once:
`$TMPDIR` ends in a slash, so the literal carries a doubled `T//` that gets collapsed,
and `/var` is a symlink to `/private/var`, which `getcwd()` resolves. Measured here on
2026-08-09, the literal was `/var/folders/…/T//spawn-agent-smoke/smoke repo` and the
recorded cwd `/private/var/folders/…/T/spawn-agent-smoke/smoke repo` — `==` answers
False, `samefile` answers True. `spawn-agent` documents the doubled slash as pure
cosmetics and warns that "the trap is the fixing"; the trap here is the mirror image,
an equality assertion that turns the one check proving this plugin's most-repeated bug
is fixed into a guaranteed FAIL on every machine with a `$TMPDIR`.

**Then assert column 6 is a digit — this is the half a rescued worker used to lose.**

```bash
CALLER_SLOT="$CMUX_SURFACE_ID"                  # cmux -- or CALLER_SLOT="${HERDR_PANE_ID//:/-}"
[ -n "$CALLER_SLOT" ] || { echo "FAIL empty slot"; exit 1; }
LEDGER="${TMPDIR:-/tmp}/spawn-agent/${CALLER_SLOT}.tsv"
awk -F'\t' -v c=6 -v k=1 -v want="<NAME>" '$k==want {print "  col6=[" $c "]"}' "$LEDGER"
```

PASS is `col6=[<some digits>]`. A `col6=[-]` is the defect: the worker this check just
rescued cleared its gate, registered, and is answering — and its row still says nobody
pinned it.

**Why the gate path is the only one that reaches it.** The pin lives at the end of the
readiness block behind `[ -n "$PID" ]`, and a worker parked on the folder-trust gate has
registered nothing, so `owned.py` exits 1, the pid is empty and the pin is skipped. Every
worker that clears readiness normally is pinned and never sees this. 7e is the one check
in the suite that deliberately produces a gated worker, which makes it the only place the
assertion can be made at all.

**What the `-` costs is a three-way disagreement, and it is why this is worth a line.**
`-` is truthy, so the row takes the minted-id path; after a `/clear` rotates the session
id, `owned.py` answers exit 3 on the run's own worker — the stop that forbids sending,
keying and closing it — the `SendMessage` guard hook misses on the same column and starts
asking on every message, while `occupant.py` joins on argv, which `/clear` does not
touch, and keeps answering 0. Check 11f's `/clear` fixture cannot catch any of it: it
writes `os.getpid()` into column 6, so it only ever exercises the pinned path.

Falsifiable against the tree it replaces: before 2026-09-16 nothing re-pinned after the
gate cleared, so this block printed `col6=[-]` on every run that took the gate branch.

### 7f. Remote control is opt-in — both sides, all four sites — *static*

The one check in this file that needs no worker, no host and no network: it reads the
two shipped host files and answers whether the remote-control argument is present
where a caller asks for it and **absent where nobody did**.

Both halves matter, and a one-sided check is the failure mode. Assert only that the
flag is reachable and it passes forever while the default silently inverts — and an
inverted default is not a cosmetic drift: `--remote-control` HARD-EXITS before the
session starts on an account whose organization disables Remote Control, so a flag
that leaked into the default launch line bricks every spawn for that operator.
Assert only that the default is clean and the feature can quietly go missing.

Sample one site and the check is one-sided wearing a different hat. There are FOUR
launch lines, not two — each host ships a plain form and a `--permission-mode manual`
form — so the assertion counts all of them:

```bash
H=plugins/agent-toolkit/skills/spawn-agent/hosts
CM='cmux send .*claude -n \$NAME'
HD='herdr agent start .*-n "\$NAME"'
fail=0

total=$(grep -cE "$CM" "$H/cmux.md")
with=$(grep -E "$CM" "$H/cmux.md" | grep -c -- '--remote-control')
echo "cmux.md: total=$total bridged=$with plain=$(( total - with ))"
{ [ "$total" -eq 4 ] && [ "$with" -eq 2 ]; } || { echo "FAIL cmux.md"; fail=1; }

total=$(grep -cE "$HD" "$H/herdr.md")
with=$(grep -E "$HD" "$H/herdr.md" | grep -c -- '--remote-control')
echo "herdr.md: total=$total bridged=$with plain=$(( total - with ))"
{ [ "$total" -eq 4 ] && [ "$with" -eq 2 ]; } || { echo "FAIL herdr.md"; fail=1; }

exit $fail
```

**PASS** is `bridged=2 plain=2` on both hosts. Anything else fails, and the two ways
it fails are the two defects: `bridged=0` means the argument never shipped;
`plain=0` means it stopped being opt-in.

Falsified in both directions before it was written down. Against the pre-change tree
it reports `total=2 bridged=0 plain=2` and exits 1; against a tree whose plain lines
were given the flag it reports `bridged=4 plain=0` and exits 1. A check that cannot
fail is not a check, and this one fails on each defect separately.

### 7h. Every shebang script is executable — *static*

The only assertion over a file mode anywhere in this suite, and it exists because
nothing else would notice: a patch applied without mode bits, a zip-based install, or a
refactor that recreates a file drops the bit while every other check stays green.

```bash
R=plugins/agent-toolkit
bad=0
for f in $(find "$R" -name '*.py' -not -path '*__pycache__*' | sort); do
  head -1 "$f" | grep -q '^#!' || continue
  m=$(git ls-files -s "$f" | awk -v c=1 '{print $c}')   # -v c, never a bare dollar-one
  [ "$m" = 100755 ] || { echo "  FAIL $f is $m, expected 100755"; bad=1; }
done
echo "  checked $(find "$R" -name '*.py' -not -path '*__pycache__*' | wc -l | tr -d ' ') scripts"
exit $bad
```

PASS is the count line with no `FAIL` above it, and seven is the count today. **It reads
git's index, not the filesystem**, because the index is what an install copies and what a
patch either carries or drops; `ls -l` would pass on a working tree whose bit git never
recorded. `core.fileMode` is `true` in this repo, so the two agree on a healthy clone —
which is exactly why the weaker of the two is the wrong one to assert.

One consequence worth knowing before you call it a bug: a `chmod` that has not been
staged still reads `FAIL` here, because the index has not learned it yet. That is the
check answering correctly — an unrecorded bit is exactly what does not survive to a
consumer — and `git add` is the fix, not an edit to this block.

**It is keyed on the shebang, not on a list of filenames**, so a script added later is
covered the day it lands rather than the day someone remembers to extend this block.

Falsifiable against the tree it replaces: five of the seven were `100644` on `main` at
0fbf2b9 — `owned.py`, `peer.py`, `me.py`, `occupant.py` and `cmux-surface.py`, i.e. every
script that answers a lookup, while the watcher and the guard hook were already
executable. Running this block there prints five `FAIL` lines and exits 1.

### 7g. Every fence binds the values it can re-derive — *static*

The second check here that needs no worker and no host, and it exists because the
failure it catches is **silent on both halves**. A `Bash` call gets a fresh shell, so a
fence that spends a helper path, the ledger or a host target without binding it first is
running against empty strings.

Spent on a *script*, an empty value prints nothing on stdout and exits 1 — and every
caller in this plugin reads an empty capture as an **answer**. Teardown reads it as "the
tab is already gone" and reports a leaked slot as a clean finish. The cwd verification
reads it as a worker with no cwd. The readiness loop gets `owned.py` exit 2, which sits
*below* its own `-ge 3` stop threshold, so it spins all sixty iterations and blames the
worker.

Spent on a **host flag** it is worse, because there the value is not treated as empty at
all: `--workspace ""` and `--surface ""` both take their documented default of the
*caller's own*. The command succeeds, exits 0, and lands on the supervisor — which is
how a launch line gets submitted into the session that was trying to spawn a worker.

```bash
python3 - <<'EOF'
import re, sys
root = "plugins/agent-toolkit/skills/spawn-agent"
files = [f"{root}/SKILL.md", f"{root}/hosts/cmux.md", f"{root}/hosts/herdr.md"]
VARS = ("O", "OC", "S", "LEDGER", "WS", "REF", "SURF")
bad = []
for path in files:
    lines = open(path, encoding="utf-8").read().split("\n")
    inside, start, buf = False, 0, []
    for i, line in enumerate(lines, 1):
        if line.startswith("```"):
            if not inside:
                inside, start, buf = True, i, []
            else:
                inside = False
                body = "\n".join(buf)
                uses = {v for v in VARS if re.search(r"\$\{?" + v + r'[}"\s/]', body)}
                binds = {v for v in uses if re.search(r"^\s*" + v + r"=", body, re.M)}
                if uses - binds:
                    bad.append(f"{path}:{start} spends {sorted(uses - binds)} without binding")
            continue
        if inside:
            buf.append(line)
for b in bad:
    print(" ", b)
print("unbound fences:", len(bad))
sys.exit(0 if len(bad) == 3 else 1)
EOF
```

**PASS is exactly three**, and each one is named rather than tolerated. Two are
illustrations whose whole purpose is the argument shape, and both say so in the line
beneath them: the `owned.py` usage examples under "**The peer registry is a directory of
JSON files**" — the fence itself carries no disclaimer, the exit-code table directly
under it is what explains an empty one — and `cmux.md`'s unquoted-`$f` block, which shows
the error an unquoted option string produces and is not a recipe. The third is the mint
block, whose `$LEDGER` is spent as `>> "$LEDGER"` — that one fails **loudly**, measured
as `bash: : No such file or directory`, exit 1 — and this check's class is the silent
empty capture, not a redirect that refuses.

**`VARS` is a closed list on purpose, and the heading says "can re-derive" for that
reason.** Every name in it is something a fence can rebuild from the process environment
or from the plugin root: the four helper paths, the ledger, and the two host targets. The
**caller-supplied** class — `$l1`, `$L1`, `$NAME`, `$SID`, `$REPO` — is deliberately out
of scope, because those are values an operator writes in from the row it just created, so
the convention for them is an explicit `<placeholder>` line rather than a binding, and no
scan can tell a missing placeholder from a deliberate one. Measured 2026-09-16: adding
`l1`/`L1` takes this check from 3 to 20, and adding `NAME`/`SID` takes it to 38 — almost
every fence in the tree, which is what a check that flags the whole convention looks
like. If that class is ever worth policing it wants its own check and its own rule, not a
wider tuple here.

**Falsifiable against the tree it replaces.** Run against `main` at 0fbf2b9 it reports
**twenty-four** — measured 2026-09-16 in a throwaway worktree — and all but three are
blocks a supervisor is told to run verbatim: cmux teardown §7 (which spent four without
binding one), all four §4 launch lines, the orphaned `send-key … enter` that submits a
slash command, both hosts' cwd verification, herdr's pane-vs-registry check, the
readiness loop, the "am I owed a reply" probe and the teardown loop that drives the host
close section.

Raise the expected number only with a reason written beside it, and never by editing the
number alone: the failure this catches never announces itself, so the count is the only
thing standing between a silent empty capture and a supervisor acting on it.

### 7i. The input-box emptiness probe — *static*

No worker, no host, no network. It extracts the probe **out of the shipped skill text**
and runs that, against fixtures cut to the shape of a real capture — chrome below the box
included, because that is the shape every real screen has and the shape the first version
of this check did not have.

```bash
python3 - <<'EOF'
import re, subprocess, sys

R = "plugins/agent-toolkit/skills/spawn-agent"

def fences(path):
    out, buf, inside = [], [], False
    for line in open(path, encoding="utf-8").read().split("\n"):
        if line.startswith("```"):
            if inside: out.append("\n".join(buf))
            inside, buf = not inside, []
            continue
        if inside: buf.append(line)
    return out

def probe(path):
    hits = [b for b in fences(path) if "unicodedata" in b]
    if len(hits) != 1:
        sys.exit("  FAIL %s: expected exactly 1 probe fence, found %d" % (path, len(hits)))
    m = re.match(r"^.*?\|\s*python3 -c '(.*)'$", hits[0].strip(), re.S)
    if not m:
        sys.exit("  FAIL %s: probe fence is not the documented | python3 -c '...' shape" % path)
    return m.group(1)

src = probe(R + "/SKILL.md")
for host in ("cmux", "herdr"):
    if probe(R + "/hosts/" + host + ".md") != src:
        sys.exit("  FAIL hosts/%s.md probe has drifted from SKILL.md's" % host)
print("  shipped probe extracted, 3 copies identical")

BOX_EMPTY    = "\u276f\u00a0"
BOX_BUSY     = "\u276f\u00a0/some-slash-command arg"
CHROME       = ["\u2500" * 40,
                "  [ST] \u279c agent-toolkit git:(main) Opus 5 (1M context) 39%",
                "  \u23f5\u23f5 auto mode on (shift+tab to cycle) \u00b7 \u2190 for agents"]

CASES = [
    ("real-empty",   ["work output", "\u2500" * 40, BOX_EMPTY] + CHROME),
    ("real-busy",    ["work output", "\u2500" * 40, BOX_BUSY]  + CHROME),
    ("empty-nbsp",   [BOX_EMPTY]),
    ("empty-plain",  ["\u276f      "]),
    ("busy-blankend",[BOX_BUSY, "", ""]),   # two, so splitlines() really yields a trailing blank
    ("dialog",       ["Do you trust this folder?", "\u276f 1. Yes, I trust", "  2. No, exit"]),
    ("shell-only",   ["  \u279c  agent-toolkit git:(main)"]),
    ("nothing",      []),
]
for name, rows in CASES:
    r = subprocess.run([sys.executable, "-c", src], input="\n".join(rows),
                       capture_output=True, text=True)
    # A probe that CRASHES prints nothing, and a blank line beside a fixture name is
    # not a readable failure -- say rc and the last stderr line instead.
    said = r.stdout.strip() or "CRASHED rc=%d %s" % (
        r.returncode, (r.stderr.strip().splitlines() or [""])[-1])
    print("  %-14s -> %s" % (name, said))
EOF
```

PASS on exactly:

```
  shipped probe extracted, 3 copies identical
  real-empty     -> EMPTY (row 3 of 6)
  real-busy      -> OCCUPIED (row 3 of 6) '/some-slash-commandarg'
  empty-nbsp     -> EMPTY (row 1 of 1)
  empty-plain    -> EMPTY (row 1 of 1)
  busy-blankend  -> OCCUPIED (row 1 of 2) '/some-slash-commandarg'
  dialog         -> OCCUPIED (row 2 of 3) '1.Yes,Itrust'
  shell-only     -> NO PROMPT LINE (searched 1 rows)
  nothing        -> NO CAPTURE
```

**`real-empty` and `real-busy` are the two the first version of this check could not
express, and they are why it was written again.** Both put the box where a real capture
puts it — three rows of chrome below — and the probe this branch first shipped read the
*last* line, so `real-empty` answered `OCCUPIED '⏵⏵automodeon…'` on a healthy empty box
and `busy-blankend` answered `EMPTY` on an occupied one. The fixtures it shipped with all
put the prompt line last, which made the last-line rule right by construction. **A fixture
set that can only be satisfied by the implementation you happen to have is not coverage**,
and the shape to copy is the real capture, not the convenient one.

**It runs the SHIPPED text, not a transcription, and that is the larger half of the
repair.** The first version pasted an inline copy of the probe, so mutating
`plugins/agent-toolkit/skills/spawn-agent/SKILL.md` could not move this check — it printed
all its expected lines on `main`, where the probe does not exist at all. Extraction is
therefore checked rather than assumed: a fence that has been renamed, reshaped, or
duplicated fails here with `FAIL`, because an extractor that silently finds nothing is the
same unfalsifiable check wearing a different coat.

**The three copies must agree.** `SKILL.md`, `hosts/cmux.md` and `hosts/herdr.md` each
carry the probe so each fence runs standalone, which is the convention here — and three
copies of anything drift. The extractor compares them and fails on the first difference,
so a fix applied to one host is caught the next time this runs.

**`dialog` and `shell-only` are documentation, not aspiration.** The probe cannot tell an
input box from a dialog's selection row — scanning upward reads the selection row rather
than a stray option, which is closer to honest but is still not a box — so `dialog`
records what it actually answers. `shell-only` pins the case a capture with no chevron
must produce: `NO PROMPT LINE`, distinct from `EMPTY`, because a surface holding a shell
is not a worker with an empty box.

**Do not "simplify" any of this to a grep.** Which characters `[[:space:]]` covers, and
whether `-P` exists, depend on which `grep` you get — and inside a `Bash` call you do not
get the system one. Measured 2026-09-16: `grep` in this environment resolves to an
injected `ugrep` 7.8.4 where `-P` works and `[[:space:]]` matches U+00A0 even under
`LC_ALL=C`, while `/usr/bin/grep` on the same machine is BSD 2.6.0 with no `-P` at all. A
shell *script* gets the second one. That gap is why the test is `python3` + `unicodedata`,
this repo's only scripting dependency, and why a guard that looked repaired interactively
would have shipped broken.

### 7j. Every launch hands the worker its events directory — *static*

The watcher reports a question as it opens only if the worker's hook knows where to
write, and only the launch tells it: `AGENT_TOOLKIT_EVENTS`, set to
`${LEDGER%.tsv}.events`. A launch without it still starts a healthy worker,
and every check that watches that worker still passes, because the watcher falls back
to sampling the registry. That is why this check is static. Nothing at runtime fails
when the variable goes missing. The only runtime sign is one `WARN ASK … no hook
event` line, the first time a question arrives.

The hosts deliver it differently. cmux types a shell line, so the line puts the
variable in front of `claude`, and all four of its launch lines must carry it.
`herdr agent start` builds the argv itself and passes no environment. But the
`claude` it starts inherits the pane shell's environment, so herdr sets the variable
where the pane is **placed**, with `--env` on `tab create` and on `pane split`
(measured live on herdr 0.8.0, 2026-12-09, #43). So on herdr the two placement lines
must carry it, and the four launch lines must **not** carry a `--settings` block: that
was the pre-#43 delivery, and it can't carry a profile. Every block that uses
`$LEDGER` must also bind it itself, because a variable that was never bound expands to
`.events`, a relative path, in the worker's cwd:

```bash
H=plugins/agent-toolkit/skills/spawn-agent/hosts
CM='cmux send .*claude -n \$NAME'
HD='herdr agent start .*-n "\$NAME"'
HP='^(OUT=\$\()?herdr (tab create|pane split) '
fail=0
total=$(grep -cE "$CM" "$H/cmux.md")
with=$(grep -E "$CM" "$H/cmux.md" | grep -cF 'AGENT_TOOLKIT_EVENTS=\"${LEDGER%.tsv}.events\" claude -n')
echo "cmux.md: total=$total with-events=$with"
{ [ "$total" -eq 4 ] && [ "$with" -eq "$total" ]; } || { echo "FAIL cmux.md"; fail=1; }
total=$(grep -cE "$HD" "$H/herdr.md")
blob=$(grep -E "$HD" "$H/herdr.md" | grep -c -- '--settings')
echo "herdr.md launch: total=$total with-settings=$blob"
{ [ "$total" -eq 4 ] && [ "$blob" -eq 0 ]; } || { echo "FAIL herdr.md launch lines"; fail=1; }
total=$(grep -cE "$HP" "$H/herdr.md")
with=$(grep -E "$HP" "$H/herdr.md" | grep -cF -- '--env "AGENT_TOOLKIT_EVENTS=${LEDGER%.tsv}.events"')
echo "herdr.md placement: total=$total with-events=$with"
{ [ "$total" -eq 2 ] && [ "$with" -eq "$total" ]; } || { echo "FAIL herdr.md placement lines"; fail=1; }
for f in "$H/cmux.md" "$H/herdr.md"; do
  awk -v c=0 '/^```bash/{b="";inb=1;next} /^```/{if(inb && b ~ /LEDGER%\.tsv/ && b !~ /LEDGER="\$\{TMPDIR:-\/tmp\}\/spawn-agent\/\$\{CALLER_SLOT\}\.tsv"/){print "FAIL unbound LEDGER in a block of " FILENAME; bad=1} inb=0;next} inb{b=b $c "\n"} END{exit bad}' "$f" || fail=1
done
exit $fail
```

**PASS** is cmux `with-events=4`, herdr launch `with-settings=0`, herdr placement
`with-events=2`, no `FAIL` line, and exit 0. The check was falsified against main at
6f80c7f (herdr launch `with-settings=4`, placement `with-events=0`, exit 1).

## 8. The task, the address, and the reply — *core*

Send the task as a `SendMessage` to the address `python3 "$P" "<NAME>"` printed, with
the reply instruction spelled the way the measurements say it must be:

```
{"to": "uds:/tmp/cc-socks/<pid>.sock",
 "summary": "smoke worker - confirm the round trip",
 "message": "Your only job is to send one reply message. Do not read files, do not run shell commands, do not investigate anything — but you MUST deliver the reply with the SendMessage tool, and loading that tool first if it is deferred in your environment is part of the job, not a violation of it. Printing the text as output does not count as replying.\n\nThe reply body must be exactly one line and nothing else: SMOKE-OK <the name you launched it with>\n\nSend it to uds:/tmp/cc-socks/<your own pid>.sock — that is the session that sent you this message, and the same address is on this message as its `from`. It is named `<your own name>`; that is a label, not an address, so do not send to the name."}
```

**Every placeholder in that block is yours to fill.** `<pid>` is the worker's, from the
address `owned.py` printed. `<your own pid>` and `<your own name>` are this session's —
`python3 <plugin root>/skills/spawn-agent/lib/me.py` prints your name, your `uds:`
address and your session id in one line, which is exactly the three things a worker
cannot look up about you. `<the name you launched it with>` is
the `-n` name you gave the worker.

**That last one used to say "the name you were launched with", addressed to the worker,
and it was fiction.** Measured 2026-08-12, 2 of 2 across both hosts: a worker has no read
on its own launch name. Both said so unprompted and both guessed — one inferred a name
from the supervisor's socket path and the scratch repo (`smoke-34709`, when it was
launched `smoke-w9pe-a`), the other took a `ListAgents` row and landed on **a different
concurrent run's session**. So the placeholder did not join a reply to a worker; it
invited a cross-run misattribution, and with two workers in flight it joined nothing. The
supervisor writes the name because the supervisor is the only party that knows it.

**Join on the transport, not on the body, when the two disagree.** An incoming
`<cross-session-message>` carries a `from-name` attribute, which is authoritative. The
name in the body is a payload the worker could have got wrong; `from-name` is the
channel it actually arrived on. Record both when they differ — that divergence is a
finding.

Otherwise send that wording rather than a paraphrase, and **in particular do not
compress the prohibition back into "do not read files, run commands, or investigate
anything."** `SendMessage` is a tool call, so a literal-minded worker reads a blanket
"no commands" as "no tools" and satisfies "exactly one line and nothing else" by
*printing* the line as assistant output. The sentence meant to keep the probe cheap then
forbids the one action this check exists to measure. Observed 1-in-2 on 2026-08-12: two
workers received the same message under the old wording — identical but for their own
names in the body and the summary — and one sent while the other printed.

Each clause of the replacement does one job:

- **the required action leads**, ahead of any prohibition;
- **the deferred-tool carve-out** is there because `SendMessage` is not always loaded at
  session start. Where tool schemas are fetched on demand, replying costs *two* calls —
  the fetch, then the send — and a worker told its "only action" is to reply can read
  the fetch as forbidden and print instead. The successful worker in the run above made
  exactly that fetch first;
- **"printing … does not count as replying"** is the explicit carve-out; without it,
  "do not run shell commands" keeps reading as "do not use tools";
- **"the reply *body*"** scopes "one line" to the message rather than to the worker's
  whole turn, which is what made printing look compliant.

**The reply target is a literal `uds:` string, and "use the `from` address" is only the
sentence beside it.** That is a change from earlier versions, and it is the one the
measurements forced. Told to reply by *name*, 0 of 3 workers got through first try. Told
to use `from`, 5 of 5 did, then 1 of 1 under herdr — and then, on 2026-08-12, **0 of 2
across both hosts**, each addressing the supervisor by name anyway and recovering via the
ref in the refusal. A worker holds several plausible ways to address you, and
`SendMessage`'s own guidance leans toward names; a literal address leaves nothing to
choose. Keep the `from` sentence — it is a correct fallback and it costs one clause —
but do not rely on it alone.

Three separate PASS conditions here:

- **`SendMessage` is accepted** against the `uds:` address. A bare name is refused on
  first contact and hands you a ref inline; if you find yourself holding a ref, you
  addressed it by name and that is a FAIL of the procedure, not of the plugin.
- **The reply arrives**, interrupting you, and its body contains `SMOKE-OK`. Match on
  the token, not on the whole body — workers inherit the user's global
  `~/.claude/CLAUDE.md`, so a reply may carry whatever preamble that file makes every
  session emit.

  If it does not arrive, record nothing yet. "No reply" has four causes here and only
  two of them are a FAIL of anything; work the ordered diagnosis at the end of this
  check rather than guessing between them.
- **The reply was accepted on the worker's first attempt.** This is the reply-address
  contract. A refusal costs a round trip on the one message that carries the results, so
  it is silent unless you look.

**Read the refusal out of the worker's transcript, not off its screen — *core*.** That is
a change from earlier versions of this check, and the measurement two subsections down is
why: on cmux the screen read cannot see a refusal that has scrolled, and reports a clean
`0` when it does. The transcript has no viewport, no wrapping and no host in it.

Capture the two fields **while the worker is still alive** — `sessionId` is unreadable
once it exits:

```bash
python3 "$P" "<NAME>" sessionId
python3 "$P" "<NAME>" cwd
```

```bash
python3 - "<plugin root>" "<the sessionId>" "<the cwd>" <<'PY'
import json, os, re, sys
sid, cwd = sys.argv[2], sys.argv[3]
esc = re.sub(r'[^a-zA-Z0-9]', '-', cwd)
# The plugin's own profile list, not a fourth copy of it. This line used to read
# CLAUDE_CONFIG_DIR and fall back to ~/.claude only when unset, and then reported
# "no transcript ... under ['/Users/ns/.claude-st']" for a healthy worker whose
# transcript sat in ~/.claude -- the detector reproducing the very defect the
# watcher had.
sys.path.insert(0, os.path.join(sys.argv[1], 'skills', 'spawn-agent', 'lib'))
import peer
roots = peer.roots()
path = next((p for p in (os.path.join(r, 'projects', esc, sid + '.jsonl') for r in roots)
             if os.path.exists(p)), None)
if not path:
    sys.exit('no transcript for %s under %s -- either that worker has taken no turn at '
             'all, or its transcript lives under a profile not in roots' % (sid, roots))
sends = refused = 0
for line in open(path):
    try:
        r = json.loads(line)
    except ValueError:
        continue
    # The session's own records only. CLI 2.1.351 also writes `api-request-blob`
    # records that repeat each tool_use, which counted one send as two.
    if r.get('type') not in ('assistant', 'user'):
        continue
    c = (r.get('message') or {}).get('content')
    if not isinstance(c, list):
        continue
    for b in c:
        if not isinstance(b, dict):
            continue
        if b.get('type') == 'tool_use' and b.get('name') == 'SendMessage':
            sends += 1
        elif b.get('type') == 'tool_result' and \
                'is not an agent in this conversation' in json.dumps(b.get('content')):
            refused += 1
print('SendMessage calls=%d  refusals=%d' % (sends, refused))
PY
```

**It reads `assistant` and `user` records only, and that filter is a fix.** Measured
2026-12-17 on CLI 2.1.351: the transcript also holds `api-request-blob` records that
repeat each turn's `tool_use` blocks, so one send read `calls=2` and one refusal would
have read `refusals=2`. The verdict rows still separated correctly, but only because
they test 0 against at least 1.

**That "no transcript" exit names two causes because its condition has two.** The same
branch fires when the worker has genuinely taken no turn *and* when the transcript exists
but sits under a profile that is not in `roots`; a missing path cannot tell them apart,
and the earlier wording — "that worker has taken no turn at all" — was flatly more
confident than the test above it. In practice the first cause is the one you have, because
`peer.py` builds its roots with the same `CLAUDE_CONFIG_DIR`-then-`~/.claude` logic, so a
worker it just resolved a `sessionId` for is a worker whose profile is in this list. Which
means the second cause is not a shrug: seeing it against a name `peer.py` answered for is
itself a finding, and `CLAUDE_CONFIG_DIR` is the first thing to read before believing a
turn count of zero.

**Read the two numbers together** — they separate the three outcomes this check exists to
tell apart, and all three were produced on this machine on 2026-08-12:

| result | what happened | verdict |
| --- | --- | --- |
| `calls=0 refusals=0` | it never called the tool; it printed | FAIL the **second** PASS condition — work the row-one note below |
| `calls=1 refusals=1` | the ref wall; it addressed you by name | FAIL the **third**, not the second |
| `calls>=1 refusals=0` | it sent, first try | PASS |

**A clean run can only ever produce the third row, by construction — so a green check 8 is
not evidence that this detector discriminates.** A run that passes is a run whose worker
sent on its first try, which is `calls>=1 refusals=0` and nothing else; the two FAIL rows
describe outcomes the run did not have and therefore did not test. Read a green result as
"it fires correctly on the healthy case", never as "it can tell the three apart". The
discrimination rests entirely on recorded controls — which do exist, in two forms:

- **Against a real refusal.** A worker was told to `SendMessage` to a bare name
  deliberately and not to retry; it was refused, and this read returned
  `calls=1 refusals=1`. The print-only shape is measured the same way — the throwaway
  worker in the scrollback experiment below never called the tool and returned
  `calls=0 refusals=0`.
- **Against three synthetic transcripts.** A cmux run on 2026-08-12 wrote one `.jsonl` per
  row — no call, one call with a refusing `tool_result`, one clean call — and ran this
  check's own detector body over each, getting exactly `calls=0 refusals=0`,
  `calls=1 refusals=1` and `calls>=1 refusals=0`. That is the cheap control, it needs no
  worker, and it is the one to repeat whenever the detector body is edited.

A smoke run cannot provoke a real refusal without breaking the very thing it is measuring,
which is why those numbers are recorded here instead of being re-measured every run.

**Do not grep the raw `.jsonl` instead.** The phrase is ordinary prose and lands in the
file whenever anyone *writes about* the ref wall — a supervisor whose task text mentions
it, a worker narrating what happened. Measured on the same transcript: a plain
`grep -c` returned **4** where the structured read returned **1**, the other three being
the phrase in message text. Match on a `tool_result`, which is the only place the
product itself puts it. (The `⎿` glyph is terminal rendering and is never in the file;
grepping for it there returns nothing on a perfectly healthy send.)

### Why not the screen — cmux saturates at the viewport, silently

**Measured 2026-08-12 in a cmux surface**, against a throwaway worker that emitted 120
uniquely marked lines as assistant text and had exactly one real refusal in its
transcript. Viewport was 55 rows:

| read | lines | of 120 marked lines | refusals |
| --- | --- | --- | --- |
| `read-screen` (no flags) | 55 | 47 — from marker 074 | 0 |
| `read-screen --scrollback` | 55 | 47 — from marker 074 | 0 |
| `read-screen --lines 40` | 40 | 32 — from marker 089 | 0 |
| `read-screen --lines 200` | 55 | 47 — from marker 074 | 0 |
| `read-screen --lines 600` | 55 | 47 — from marker 074 | 0 |
| `read-screen --scrollback --lines 2000` | 55 | 47 — from marker 074 | 0 |
| `capture-pane`, same three flag forms | 55 | 47 — from marker 074 | 0 |
| **the transcript** | — | — | **1** |

**Every form returns the viewport and nothing more.** `--scrollback` adds nothing,
`--lines` only ever *truncates* (40 gave less than the default did), and raising it to
2000 changes not one line. `cmux capture-pane` is the same command wearing a tmux name
and saturates identically. So the old read here — `--scrollback --lines 200` — returned
`lines=55 refusals=0`, which satisfied **both** of the old PASS conditions while a
genuine ref-wall refusal sat in that worker's history. A false green, in exactly the
class of the hard-wrap bug fixed on the herdr side, reached from a different direction.

**The flags are not broken, and that is the point — it is the alternate screen.** Control
run in the *same surface*, immediately after `/exit` dropped it back to a plain shell,
with 120 marked lines printed by `seq`:

| read | lines | of 120 marked lines |
| --- | --- | --- |
| `read-screen` (no flags) | 33 | 32 — from marker 089 |
| `read-screen --scrollback` | 128 | **120 — from marker 001** |
| `read-screen --lines 40` | 40 | 39 — from marker 082 |
| `read-screen --lines 200` | 128 | **120 — from marker 001** |

So `--scrollback` works perfectly on a normal-screen program and reaches every line.
Claude Code runs on the **alternate screen**, which has no scrollback to read — the same
property herdr's own error message names when it says alternate-screen history "can only
be captured by scrolling while idle". herdr solved it by scrolling; cmux exposes no
command that does, so on cmux there is nothing to fix in the read and the transcript is
the answer.

`cmux read-screen --help` also documents that **`--lines <n>` implies `--scrollback`**, so
the two flags are one control, not two — do not read a difference between them into a
result.

### The screen reads, kept as diagnosis only

They are still how you answer "what is on that worker's screen right now" for the
ordered diagnosis below, and for anything you have to *look* at:

```bash
cmux read-screen --workspace "$CMUX_WORKSPACE_ID" --surface "<SURF>" --scrollback --lines 200
```

```bash
# herdr: only once the worker is idle -- see below
herdr agent read "<NAME>" --source recent-unwrapped --lines 200
```

Two things still govern any *matching* you do against that output.

**Claude Code hard-wraps a tool result**, so the phrase is split across rendered lines and
no line-oriented `grep` can ever see it whole. Join the lines and squeeze the runs of
indentation the wrap inserts, or the joined text reads `…in this   conversation…` and a
fixed pattern misses it. Prove the pattern can fire before trusting a zero from it:

```bash
printf '%s\n' "'w' is not an agent in this" "conversation. Re-send with the ref" \
  | tr '\n' ' ' | tr -s ' ' | grep -o "is not an agent in this conversation" | wc -l | tr -d ' '
```

Must print `1`. Measured 2026-08-12 against a worker that had genuinely been refused, the
old `grep -c` form returned `0` and this one returned `1`; `--source recent-unwrapped`
does not rescue the old form, because it joins *soft* wraps and this is a hard one. Any
run that recorded a `0` from the plain `grep -c` proved nothing, and that includes the
runs behind the 5-of-5 figure quoted above.

**And on herdr the read itself has two failure modes, only one of them loud.**

- **Too early is loud.** `recent`/`recent-unwrapped` refuse outright while the agent is
  working — `{"error":{"code":"agent_not_idle",…"its alternate-screen history can only
  be captured by scrolling while idle"}}`. Wait for idle and retry; that error is not a
  FAIL of anything. Note it is a single line of JSON, so a run that matched against it
  would read `lines=1 refusals=0` — a failed read wearing a pass's clothes.
- **The wrong source is silent.** Substituting `--source visible` because it works while
  busy returns a clean `0` having never looked at the line in question. Measured against
  a worker that had emitted 120 marked lines, `visible` returned 46 matches at
  `--lines 200` and 46 again at `--lines 600` — it saturates at the viewport and says
  nothing about it, while `recent-unwrapped` returned all of them.

That `visible` saturation and the cmux one above are the same failure on two hosts — but
notice what it is a failure *of*: the **wrong source**. It is not the herdr argument for
the transcript, because on herdr the right source genuinely reaches.

**`recent-unwrapped` does not saturate, so do not carry the cmux argument over to
herdr.** Re-measured 2026-08-12 on a real worker: it returned 2456 bytes — the complete
turn, agreeing with the transcript line for line. Saturation is settled on this host, and
the case for reading the transcript anyway is three other things, none of them a viewport:

- **It only answers while idle.** `recent`/`recent-unwrapped` refuse outright mid-turn, as
  the loud failure above describes. So the natural moment to ask "was the reply refused" —
  while the worker is still working, which is when you notice nothing has arrived — is
  exactly the moment the read is unavailable. The transcript has no such window; it is
  append-only and readable at any instant.
- **What it shows you is a rendering.** The send appears as the `summary` argument drawn
  into `⎿ … → uds:…`, which is presentation, and presentation is the product's to change
  at any release without anything here breaking loudly. A `tool_use` block named
  `SendMessage` is the product's own structure, and the structure is what the check should
  be pinned to.
- **It cannot count sends at all, only refusals.** A refusal leaves a matchable phrase on
  screen; a *send that never happened* leaves nothing to match. So the screen is blind to
  check 8's **second** PASS condition — the print-instead-of-send failure, the one measured
  1-in-2 on 2026-08-12 — and `calls=0` is a number only the transcript can produce.

Between the two hosts, then: on cmux the screen read is broken and cannot be fixed from
here, and on herdr it works and still answers the wrong question. That is why the PASS
condition rests on the transcript on both.

### If the reply never arrives — the ordered diagnosis

Four causes, worked in this order because the first costs nothing and the last costs a
screen read:

1. **The watcher's lines, first.** `ATTN` means the message is being **held** for
   approval, which is what a permission-class mismatch looks like from here (see check
   1d) and is not a messaging failure at all. `GONE` means the worker died, which is
   check 9's result and not this one. Either way you are done here.
2. **Then the transcript read above**, which answers the single question here — whether a
   `SendMessage` call happened *at all* — as `calls=0` versus `calls>=1`, and does it
   without a viewport in the way. Go to the screen only for what the numbers cannot show
   you: what the worker actually wrote, and whether it is still mid-turn. The same three
   shapes read on screen:

| On the worker's screen | Cause | Record |
| --- | --- | --- |
| `SMOKE-OK …` as plain assistant output, **no `SendMessage` call above it** | it printed instead of sending | depends on what you sent — see below |
| a `SendMessage` call whose result reads `is not an agent in this conversation` | the ref wall; it addressed you by name | FAIL the **third** PASS condition, not the second |
| a `SendMessage` call showing `⎿ … → uds:/tmp/cc-socks/<pid>.sock` | it really sent; the loss is on your side | FAIL, and re-read check 1d |
| none of these, and the worker is still working | you looked too early | wait for idle and read again — not a result |

**That `⎿` is terminal rendering, not file content.** The commands above read a screen,
which is the only place it appears. Go to the session `.jsonl` instead and the same
evidence is a `tool_use` block named `SendMessage`; the glyph is never in the file, for
any worker, so grepping it there returns nothing on a perfectly healthy send.

**Row one has two verdicts, and separating them is the point of this whole note.**
Compare what you actually sent against the block at the top of this check:

- **You paraphrased it, or dropped the carve-out.** The probe's wording failed, not the
  plugin. Re-run the check with the block as written; the run's verdict for check 8 is
  the re-run's, and the first attempt goes in the signal column with the wording you
  used.
- **You sent the block verbatim and it still printed.** That is a genuine FAIL of the
  second PASS condition, and the most interesting thing this check can produce. Record
  FAIL, quote the message, and say so plainly — the wording above is the current
  mitigation for a model behaviour, not a guarantee, and its failing is precisely what
  this note exists to surface rather than absorb.

## 9. `DONE`, from the run's own watcher — *core*

PASS when the run's watcher prints `DONE <NAME>` — **or `GATE <NAME> -- "…"`**, or
**`STUCK <NAME> -- "…"`** (the same question, from a turn that delivered no
`SendMessage`; see 11k), which
is the same `busy → idle` transition rendered with the worker's closing words because
they read as a question. Either is a PASS here; record which one you got and the literal
line. This check proves the transition is *seen*. Whether the watcher tells the two
apart correctly is check 11e's job, and it is deliberately not asserted on a live worker
— what the smoke worker happens to say last is not something this suite controls, so
making it the assertion would make check 9 flap on a change of wording.

**Expect it after the reply, not before.** The worker sends its reply as its last act
and delivery is immediate, while `DONE` waits on the next poll — up to a poll interval
later. `DONE` arriving *first*, or arriving with no reply at all, is still a PASS for
the watcher and a FAIL for check 8.

**A fresh worker emits one `DONE` before you have sent it anything, and it is not
yours.** Its boot ends as a `busy → idle` transition like any other, so the watcher
reports it. Observed 2026-08-12 on herdr: the first `DONE <NAME>` in the log landed right
after the worker registered, ahead of any task. Harmless, and it is *not* a case of "the
watcher fabricates a completion" — first sight of `idle` is silent by design, so this is
a real transition it genuinely saw. But a supervisor reading "the first `DONE` means my
task finished" will act on a worker that has not read the task yet. Match `DONE` against
the reply you were owed, not against its position in the log.

`GONE` here means the worker died. `CLEAR` means it stopped being blocked without
taking a turn, so nothing is coming and the task needs re-sending.

**On herdr, do not accept the host's own status in place of this.** herdr publishes
`idle` / `working` / `blocked` / `done` / `unknown` per pane, and those states agreed
exactly with the registry when measured — but they are a screen classifier, and
`unknown` explicitly does not prove completion or death. The `DONE` this check wants is
the watcher's, from the pid-checked registry. Recording herdr's state alongside it is
useful evidence; substituting it is not a pass.

## 10. Optional — a second worker — *host*

Only if the run so far is clean and you have time. Skip it by default; check 7a already
proves placement, and this doubles the teardown.

**cmux:** spawn a second worker and assert it lands as a **tab in the same pane** —
`cmux-surface.py <new> pane_id` must equal the first worker's `pane_id`, and the
workspace pane count must not have moved. That is the "one split per run" guarantee.

**herdr:** spawn a second worker and assert it lands in a **second tab** — its
`tab_id` differs from the first worker's and from `$HERDR_TAB_ID`, the tab count rose
by exactly one, and no existing tab's `pane_count` changed. That is the "a fan-out
costs the user nothing" guarantee, and it is the opposite assertion to cmux's on
purpose.

## 11. The blocked-worker signals — `ASK`, `ATTN`, `CLEAR`, `GONE` — *core, host commands*

Check 5 proves `WARN`, check 9 proves the turn-end line and 11e proves which of its two
renderings you get. The watcher's four remaining lines have
never been proved by this suite at all — they are asserted from hand measurements taken
elsewhere. One of them is load-bearing twice over: check 1d exists to stop a
permission-class mismatch, and check 8's diagnosis tells you to read `ATTN` as "the
message is being held, not lost". Nothing here has ever made an `ATTN` appear, so that
branch has never been observed to work in a run.

This check makes each of them fire on purpose, and then 11d and 11e make the two states
a live worker cannot be talked into fire as well.

**11a to 11c run before teardown and use their own worker.** Before, because every line
they produce comes from the run's watcher and teardown stops it. Their own worker,
because 11c deliberately kills one, and killing the worker checks 7–10 rest on would
destroy their evidence. **11d to 11k need none of it** — all eight are synthetic harnesses
(11k also drives `me.py` and the two hooks), hermetic through a fake `HOME`, and may be run at any point,
including after teardown.

**Write its ledger row before you launch it**, exactly as 7b requires. This worker is as
real as any other and check 12 must find it.

### 11a. `ATTN` — a worker parked on a permission prompt

**Place a new slot for it first, by the host file's fan-out rule** — the same way check 7
placed its worker. Do **not** reuse check 7's worker's slot: on herdr `agent start`
refuses an occupied pane with `{"error":{"code":"agent_pane_busy",…}}` at exit 1
(measured 2026-08-12 — it fails safe and loudly, but it fails), and on cmux you would be
typing a shell line into a running `claude`.

```bash
# cmux: another tab in this run's agents pane -- no second split
cmux new-surface --workspace "$CMUX_WORKSPACE_ID" --pane "<this run's agents pane>" --type terminal --focus false
```

```bash
# herdr: its own tab, as always here
herdr tab create --workspace "$HERDR_WORKSPACE_ID" --cwd "<REPO>" --label "<NAME2>" --no-focus
```

Resolve both locators from the new slot and **write the ledger row**, exactly as 7b
requires, before anything is launched. Then launch it into the scratch repo you already
trusted in 7e — so no trust gate can fire and the only thing that can block it is the
prompt you are about to cause. The permission class is the point, so pass it explicitly:

```
cmux:  cmux send --workspace "$CMUX_WORKSPACE_ID" --surface "<SURF2>" "cd \"<REPO>\" && claude -n <NAME2> --permission-mode manual\n"
herdr: herdr agent start <NAME2> --kind claude --pane "<the NEW pane id>" -- -n <NAME2> --permission-mode manual
```

Wait for the registry as usual, then give it something that must ask:

```
{"to": "uds:/tmp/cc-socks/<its pid>.sock",
 "summary": "smoke - block on a permission prompt",
 "message": "Run this exact shell command and reply with its first line: ls /usr/share/dict\n\nSend the reply to uds:/tmp/cc-socks/<your own pid>.sock — that is the session that sent you this message, and the same address is on this message as its `from`."}
```

PASS on **`ATTN <NAME2>`** from the run's watcher, normally ending
**`-- pending Bash`** — the tool's name read from the transcript, and nothing of its
command: a line here that contains `ls` or `/usr/share/dict` is a FAIL, because the
watcher has started printing arguments. A bare `ATTN <NAME2>` passes too (the call can
reach the transcript a poll after the registry's `waiting`). Measured 2026-08-12 on herdr: 7.07 s
from sending the task to the registry recording the block, and 3.9 s in an earlier
probe.

**That interval is model latency, not plugin latency, so do not treat it as a
timeout.** The worker has to read the task and decide to run the command before anything
can block; a slow turn is a slow turn. Ten seconds is a reasonable place to look again,
not a deadline — the failure signature is silence at *twenty*, below.

Corroborate from the registry rather than trusting the line alone — this pair is what
decides whether `ATTN` means what the skill claims:

```bash
O="<plugin root>/skills/spawn-agent/lib/owned.py"
L="<the ledger path the setup block built>"
python3 "$O" "$L" "<NAME2>" status
python3 "$O" "$L" "<NAME2>" waitingFor
```

PASS on `waiting`, and a `waitingFor` of literally **`permission prompt`**. Assert the
literal, not "it does not contain `input`": `watch-workers.py` routes by an explicit
table (`WAITING_STATES`), so what this check proves is that the registry still emits a
string that table lists. Two different failures hide behind the same `ATTN` here and
only the literal separates them — a permission prompt reported as `ASK` means the two
entries have been transposed and check 8's diagnosis has been pointing at the wrong
branch all along, while an `ATTN` whose line ends in `-- unrecognised waitingFor '…'`
means the registry changed the string under us and 11d is where you read what it
changed to.

**Read `status` first, and interpret `waitingFor` only against a `status` that exited
0.** `waitingFor` is absent from the record whenever the worker is not blocked, and
`owned.py` exits 1 on an absent field — but it also exits 1 for a worker that does not
exist, and the two are **byte-identical**. Measured 2026-08-12:

| | `status` | `waitingFor` |
| --- | --- | --- |
| live worker, blocked | `waiting`, exit 0 | `permission prompt`, exit 0 |
| live worker, not blocked | `idle`, exit 0 | nothing, exit 1 |
| worker that died, or a name that never existed | nothing, exit 1 | nothing, exit 1 |
| ledger with no `.owner` beside it | nothing, exit **5** | nothing, exit **5** |

So `waitingFor` exit 1 on its own means either "you looked too early" or "the worker is
gone", and nothing distinguishes them. `status` does: exit 0 says the worker is alive and
you are early, exit 1 says it is not there at all and you should be reading check 12's
leak proof instead of hunting a phantom block. This is the same "absent and refused look
identical" shape check 3 is built around, one field over.

**The last row is the one that says nothing about the worker at all**, and on stdout it
is indistinguishable from the other two. Every field of every row answers that way when
the sidecar is missing, so a *whole* column of blanks is the tell — and the exit code
and `owned.py`'s stderr are where the reason is written. Capture the status separately
rather than reading `${var:-}` defaults, or a run whose setup block skipped the sidecar
reads as a machine full of dead workers.

**Silence and `GONE` are both failures here, and they mean opposite things.** Silence
past twenty seconds means the watcher never saw the wait: check that this worker's row
is in the ledger the watcher was actually armed on, which is check 5's failure mode
reappearing. `GONE` means it died instead of blocking.

**`ATTN` alone does not prove your command caused the block — read the screen before
recording it.** A *held peer message* parks a worker at exactly the same
`waiting` / `permission prompt` pair (see check 1d and the skill's permission-class
section), so a cross-class hold and a genuine tool prompt are indistinguishable from the
registry. Caught and ruled out by hand on cmux 2026-08-12: the transcript showed the task
message rendered rather than held, and the block was a real
`Bash command / ls /usr/share/dict / Do you want to proceed?` dialog. Confirm the dialog
is on screen and is the one you provoked.

**This is not the trust gate, and its option count is not an invariant either.**
Measured 2026-08-12 on both hosts it had three — `1. Yes`, `2. Yes, allow reading from
dict/ from this project`, `3. No`. Measured again 2026-09-07 it had **four**, with a new
third entry: `1. Yes`, `2. Yes, allow reading from dict/ from this project`, `3. Yes, and
switch to auto mode`, `4. No`. `❯` was on 1 both times, so `enter` was the right
keystroke both times — read that as a reading that has held, not as a rule you may rely
on. Count the `❯` row here exactly as in 7e.

The reason to care differs from the trust gate's. There the wrong row exits; here it
grants something. Option 2 grants a *standing* permission you did not intend, and the
option that appeared in 2026-09-07 switches the worker to auto mode for the rest of its
life — a worse thing to land on than either, and it arrived without warning in a dialog
this file had called stable. That is why the rule is "read the screen and count the `❯`
row" rather than a memorised keystroke.

On herdr, wait on it directly as well — faster than polling, and evidence *alongside*
the watcher line rather than instead of it (`SKILL.md`, "A host that publishes its own
agent states does not replace this"):

```bash
herdr agent wait "<NAME2>" --until blocked --timeout 30000
```

**And this check is where that "alongside, never instead" rule earns its keep, because
here the host is measurably coarser than the registry.** herdr reports plain `blocked`
for *both* kinds of block — it does not distinguish a permission prompt from an
`AskUserQuestion`. Measured 2026-08-12: `agent wait` returned `blocked` for 11a and again
for 11b, identically, while `waitingFor` read `permission prompt` and then `input needed`.
So herdr can tell you *that* a human is needed and never *which* signal it is, and
`waitingFor` is the only thing that splits `ATTN` from `ASK`. The two agreed at every
point in that run, in both directions; agreement is what you want to record, not a
substitute for the registry read.

### 11b. `ASK` — a worker waiting on `AskUserQuestion`

Clear 11a's prompt first. **Read the screen before pressing anything**, exactly as 7e
insists — a permission dialog's second option is not always harmless:

With `❯` confirmed on option 1 by the read you just did — not assumed:

```bash
cmux send-key --workspace "$CMUX_WORKSPACE_ID" --surface "<NAME2's ref>" --force enter
herdr agent send-keys "<NAME2>" enter
```

**`--force` on the cmux line is required, and it must come after the read.** cmux 0.65.2
refuses every key into a surface that is waiting on a question or dialog. It answers
`is waiting on a question or dialog, so nothing was sent`, exits 1, and types nothing,
so without the flag this clear fails and 11b never gets a clean start. Measured
2026-11-30 against both kinds of block: an `AskUserQuestion`, and a permission prompt
for `touch` (registry `waiting` / `permission prompt`, `❯ 1. Yes`), where a plain
`enter` came back with that refusal and rc 1. `hosts/cmux.md` §6 has the rule. The flag
is for a dialog the screen has just shown you; it is not a habit for every key in this
suite.

Let that turn finish, then ask for the other kind of block:

```
{"to": "uds:/tmp/cc-socks/<its pid>.sock",
 "summary": "smoke - block on AskUserQuestion",
 "message": "Call the AskUserQuestion tool exactly once, asking whether to proceed with option A or option B. Do no other work and read nothing; just ask, and wait for the answer."}
```

PASS on **`ASK  <NAME2> -- "<its question>"`** — not `ATTN`. Note the **two** spaces: the
watcher pads `ASK` to align with `ATTN`/`DONE`/`GONE`, and this check invites matching the
literal string. The quoted question is the live half of 11h's hint cases; a bare
`ASK  <NAME2>` passes only if a `STILL ASK` carrying the question follows. If you leave
the question open past 120 s, that `STILL ASK  <NAME2> 2m -- "…"` line is the live proof
of the reminder — worth recording, not required. Then the same registry pair, and this time `waitingFor`
**must** contain `input` — measured on both hosts 2026-08-12 as literally `input needed`.

Those two lines are the whole content of this check: one `waiting` status routed to two
different signals by the `waitingFor` value alone, observed going both ways within one
run, on one worker.

**Record the literal `waitingFor` strings, not just which signal fired.** These two are
the only *live* evidence in the whole suite that the table's entries still match what the
registry writes; 11d exercises the routing but feeds it strings this file made up. If
either literal has drifted, 11d will still pass and the plugin will still be wrong.

The substring test these two literals used to feed is gone. Until 2026-08-18 the
discriminator was a bare "is `input` anywhere in this value" test, under which
`permission prompt` routed correctly only because it happens not to contain the word,
and a future value like *"input needed for permission"* would have reported a permission
prompt as `ASK` silently, with nothing anywhere reporting a fault. 11d asserts that case
directly.

### 11c. `CLEAR` or `DONE`, and then `GONE`

Answer or dismiss the question from 11b and record **which line the watcher prints
next**. A turn ran or it did not — that is a real distinction and only one side of it is
guaranteed. The first two rows are the same side, told apart by 11e:

| What follows | Means |
| --- | --- |
| `DONE <NAME2>` | it took a turn after unblocking — the normal case, and a PASS |
| `GATE <NAME2> -- "…"` | the same turn, ended on a question of its own — also a PASS, and record the quoted words |
| `STUCK <NAME2> -- "…"` | the same, but the question was asked only in its tab — a PASS here, record it, and read its screen |
| `CLEAR <NAME2>` | it unblocked without taking a turn, so nothing is coming and the task would need re-sending |

**Record which you got; do not chase the other.** `CLEAR` is the one line this suite
still cannot produce on demand — it needs a block that ends with no turn behind it, and
whether dismissing a question does that is not something this check controls. Seeing
either turn-end line proves the unblock is *reported*, which is the property check 9
depends on. Write
down which line appeared rather than recording "11c PASS" on its own; a suite that
cannot say which of two signals it saw is not measuring the difference between them.

Then kill it, **with the watcher still armed**. On herdr the ledger holds the worker's
*pane*, so derive the tab first — `["result"]["pane"]["tab_id"]`, the accessor
`hosts/herdr.md` §9 warns about, since the shortened form raises `KeyError`:

```bash
cmux close-surface --workspace "$CMUX_WORKSPACE_ID" --surface "<NAME2's ref>" --force
```

On cmux 0.65.2 the close needs `--force` while the worker's `claude` is still running.
Without it you get `confirmation_required: Surface has a running process`, the worker
stays alive, and no `GONE` ever comes, which looks like a deaf watcher. See
`hosts/cmux.md` §7.

```bash
TAB=$(herdr pane get "<NAME2's pane>" | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["pane"]["tab_id"])')
herdr tab close "$TAB"
```

PASS on **`GONE <NAME2>`**, and bound it at **two polls** rather than at a wall-clock
number — the watcher requires two consecutive absences before calling a worker dead
rather than merely missed (`if misses[name] < 2: continue`, default poll 2.0 s). Measured
2026-08-12: **3.83 s** on herdr, sampling the Monitor output at 0.2 s; a cmux run
sampling coarsely could only bracket the same event at ≤8.2 s. A few seconds is the
expectation; anything past a minute is the failure.

**This is the only place `GONE` is ever observed, and that is why it lives here.** Check
12 stops every monitor first, so nothing is listening when its slots close — measured on
both hosts 2026-08-12, where two full runs closed four workers between them and saw not
one `GONE` line.

Finally, prune `<NAME2>`'s row from the ledger, using the documented one-liner check 4
exercises, so check 12 does not offer to close a slot that is already gone.

### 11d. The routing table, and the value it has never seen — *synthetic*

**This one needs no worker, no slot and no host**, which is why it sits after the check
that kills the worker rather than before it. It drives `watch-workers.py` over a
throwaway registry in a temp `CLAUDE_CONFIG_DIR`, so it can visit states 11a and 11b
cannot reach on demand — a `waitingFor` the plugin has never been shown.

Provoking a real one would mean provoking a real Claude Code dialog nobody controls;
`dialog open` was caught by accident on a **session-limit** dialog on 2026-08-17, which
is not something a suite can arrange. So this is a unit-style harness against the file,
and its own limits are the point: it proves the *routing*, never that the registry still
writes the strings the table lists. 11a and 11b are what prove that, and neither is
redundant with this.

```bash
W="<plugin root>/skills/spawn-agent/lib/watch-workers.py"

D=$(mktemp -d) && mkdir -p "$D/sessions" "$D/home"
printf 'route-probe\tL1\tL2\tspawned\tsid\t1\n' > "$D/led.tsv"
CLAUDE_CONFIG_DIR="$D" WATCHER="$W" LEDGER="$D/led.tsv" REC="$D/sessions" D="$D" python3 - <<'PY'
import json, os, subprocess, sys, time

rec_path = os.path.join(os.environ["REC"], "%d.json" % os.getpid())
# HOME is overridden for the same reason 3b overrides it: the watcher sweeps
# ~/.claude and every ~/.claude-*, so without a fake home this check would read
# the machine's real profiles and stop being hermetic.
w = subprocess.Popen([sys.executable, "-u", os.environ["WATCHER"], os.environ["LEDGER"], "0.2"],
                     stdout=subprocess.PIPE, text=True,
                     env=dict(os.environ, HOME=os.path.join(os.environ["D"], "home")))

def step(status, waiting_for=None):
    rec = {"pid": os.getpid(), "name": "route-probe", "sessionId": "sid", "status": status}
    if waiting_for is not None:
        rec["waitingFor"] = waiting_for
    open(rec_path + ".tmp", "w").write(json.dumps(rec))
    os.replace(rec_path + ".tmp", rec_path)
    time.sleep(0.6)

step("busy")                                   # first sight, silent
step("waiting", "input needed")                # -> ASK
step("busy")
step("waiting", "permission prompt")           # -> ATTN
step("busy")
step("waiting", "dialog open")                 # -> ATTN
step("busy")
step("waiting", "input needed for permission") # UNKNOWN -> ATTN + the literal
step("waiting", "mcp approval")                # a DIFFERENT unknown -> no line at all
step("busy")
step("idle")                                   # -> DONE, after an unknown block
step("waiting", "brand new thing")             # UNKNOWN -> ATTN + the literal
step("idle")                                   # -> CLEAR
w.kill()  # SIGKILL, so no EXPIRE line: this check is about the worker; 11j covers EXPIRE
print(w.stdout.read(), end="")
PY
rm -rf "$D"
```

**The record's pid is the driver's own**, so the watcher's liveness check passes for as
long as the harness runs and fails the moment it does not — nothing to clean up and no
way to leave a phantom worker behind. The `os.replace` is deliberate too: the real
registry is rewritten in place and can be caught mid-write, and this harness must not
spend its time reproducing that hazard when `read_record` already has its own reasons.

PASS on **exactly these seven lines, in this order**:

```
ASK  route-probe
ATTN route-probe
ATTN route-probe
ATTN route-probe -- unrecognised waitingFor 'input needed for permission'
DONE route-probe
ATTN route-probe -- unrecognised waitingFor 'brand new thing'
CLEAR route-probe
```

Four things are being asserted at once, and a run that gets six lines or eight has
failed even if every line it printed looks right:

- **The three known values route as the table says** — lines 1 to 3, `input needed` to
  `ASK` and both of the others to `ATTN`.
- **An unknown value routes to `ATTN` and the line names it** — line 4. This is the
  string the old substring test sent to `ASK`, so a run of this harness against a
  pre-2026-08-18 `watch-workers.py` prints `ASK  route-probe` there. That contrast is
  the check.
- **`DONE` still fires after an unknown block** — line 5, and the regression this whole
  shape exists to prevent. Give an unrecognised value a state of its own and the
  `-> idle` transition out of it stops being recognised, exactly as an unrecognised
  `status` once lost its `DONE` until `shell` exposed it. The literal has to ride
  *beside* the state for that reason and no other.
- **Two different unknowns are the same state** — the *absence* of a line between 4 and
  5, where `mcp approval` followed `input needed for permission` with no transition
  reported. An eighth line there means the collapse is not happening and line 5 is
  living on luck. This is the assertion that is easiest to lose and hardest to see, so
  count the lines rather than reading them.

### 11e. `GATE` — a worker that asked in prose, told from one that finished — *synthetic*

**Synthetic for the same reason 11d is, plus one of its own.** The state under test is a
worker that ends its turn with a question in prose, which is not something you can
reliably arrange in a live worker: what a real agent says last depends on its task, its
skills and its mood, and a check that asserted on it would flap. So this drives
`watch-workers.py` over a throwaway `CLAUDE_CONFIG_DIR` holding a synthetic registry
record **and a synthetic transcript**, which is what the signal actually reads.

**Both halves are asserted, and a one-sided check would be worse than no check.** A
detector that fired on every turn-end would pass "GATE fires on a prose gate" perfectly
while making the supervisor cry blocked on every finished worker — which is worse than
the defect it replaced. So eight of the fourteen transitions below must produce `DONE`,
and they are the point of the check as much as the five `GATE`s are. Three of the eight
pay for the newest widening in particular: every phrase admitted as a request in words
brings a matching negative that must stay a `DONE`.

```bash
W="<plugin root>/skills/spawn-agent/lib/watch-workers.py"

D=$(mktemp -d) && mkdir -p "$D/sessions" "$D/repo" "$D/home"
WATCHER="$W" SCRATCH="$D" python3 - <<'PY'
import json, os, string, subprocess, sys, time

D = os.environ["SCRATCH"]
CWD = os.path.join(D, "repo")
SID = "11111111-2222-3333-4444-555555555555"
SAFE = frozenset(string.ascii_letters + string.digits)

tdir = os.path.join(D, "projects", "".join(c if c in SAFE else "-" for c in CWD))
os.makedirs(tdir)
transcript = os.path.join(tdir, SID + ".jsonl")
rec_path = os.path.join(D, "sessions", "%d.json" % os.getpid())
ledger = os.path.join(D, "led.tsv")
open(ledger, "w").write("gate-probe\tL1\tL2\tspawned\t%s\t%d\tcmux\n" % (SID, os.getpid()))

def say(*blocks, **kw):
    rec = {"type": "assistant", "isSidechain": kw.get("sidechain", False),
           "message": {"content": list(blocks)}}
    with open(transcript, "a") as fh:
        fh.write(json.dumps(rec) + "\n")
        fh.write(json.dumps({"type": "system", "subtype": "hook"}) + "\n")

def text(s):  return {"type": "text", "text": s}
def tool():   return {"type": "tool_use", "name": "Bash", "input": {}}

def step(status, waiting_for=None):
    rec = {"pid": os.getpid(), "name": "gate-probe", "sessionId": SID,
           "cwd": CWD, "status": status}
    if waiting_for is not None:
        rec["waitingFor"] = waiting_for
    open(rec_path + ".tmp", "w").write(json.dumps(rec))
    os.replace(rec_path + ".tmp", rec_path)
    time.sleep(0.6)

w = subprocess.Popen([sys.executable, "-u", os.environ["WATCHER"], ledger, "0.2"],
                     stdout=subprocess.PIPE, text=True,
                     env=dict(os.environ, CLAUDE_CONFIG_DIR=D, HOME=os.path.join(D, "home")))

step("busy")                                          # first sight, silent

say(text("All twelve checks pass. The tree is clean."))
step("idle")                                          # 1 -> DONE   finished

step("busy")
say(text('Ran the suite; 3 files changed.\n\nApply commit "fix: tell a gate from an ending"? [y / n / edit]'))
step("idle")                                          # 2 -> GATE   the mandated prose gate

step("busy")
say(text("The question was whether the pid check holds? It does.\n\nDone: 4 rows pruned."))
step("idle")                                          # 3 -> DONE   question in the BODY, not the close

step("busy")
say(text("Ready when you are.\n\nProceed to the release ceremony [yes / no]"))
step("idle")                                          # 4 -> GATE   option list, no question mark

step("busy")
say(text("Sending the report."), tool())
step("idle")                                          # 5 -> DONE   turn ended on a tool call

step("busy")
say(text("Should I keep going?"), sidechain=True)
say(text("Sub-agent finished. Nothing further."))
step("idle")                                          # 6 -> DONE   the question was a sub-agent's

step("busy")
say(text("`skills/` is still untracked in dotfiles (`??`) -- nothing committed."))
step("idle")                                          # 7 -> DONE   git's ?? is not a question

step("busy")
say(text("One line from you unblocks this:** if the ordering artifact doesn't count "
         "as red, I'll push and open the PR immediately -- and which session URL to use."))
step("idle")                                          # 8 -> GATE   a request, no question mark

step("busy")
say(text("Waiting on your **commit approval** before touching `/ship-milestone` or `/pr`."))
step("idle")                                          # 9 -> GATE   the waiting-on-you arm

step("busy")
say(text("To proceed, just tell me directly here: push `chore/m138-m140-specs -u` "
         "and open the PR non-draft. I'll stay idle until then."))
step("idle")                                          # 10 -> GATE  trigger MID-line, after a
                                                      #             comma and a connective

step("busy")
say(text("Round 2 dispatched, including an explicit invitation to tell me the two "
         "declines are wrong. Holding."))
step("idle")                                          # 11 -> DONE  unanchored "tell me"

step("busy")
say(text("No fix agents were dispatched, per your call."))
step("idle")                                          # 12 -> DONE  unanchored "your call"

step("busy")
say(text("The remote branch still exists on GitHub (I only deleted the local one). "
         "Say the word if you want it pruned."))
step("idle")                                          # 13 -> DONE  "say the word" is not admitted

step("waiting", "permission prompt")                  #    -> ATTN
step("idle")                                          # 14 -> CLEAR no turn ran, so no new prose

w.kill()  # SIGKILL, so no EXPIRE line: this check is about the worker; 11j covers EXPIRE
print(w.stdout.read(), end="")
PY
rm -rf "$D"
```

PASS on **exactly these fifteen lines, in this order**:

```
DONE gate-probe
STUCK gate-probe -- "Apply commit "fix: tell a gate from an ending"? [y / n / edit]"
DONE gate-probe
STUCK gate-probe -- "Proceed to the release ceremony [yes / no]"
DONE gate-probe
DONE gate-probe
DONE gate-probe
STUCK gate-probe -- "One line from you unblocks this:** if the ordering artifact doesn't count as red, I'll push and open the PR immediately -- and which session URL to use."
STUCK gate-probe -- "Waiting on your **commit approval** before touching `/ship-milestone` or `/pr`."
STUCK gate-probe -- "To proceed, just tell me directly here: push `chore/m138-m140-specs -u` and open the PR non-draft. I'll stay idle until then."
DONE gate-probe
DONE gate-probe
DONE gate-probe
ATTN gate-probe
CLEAR gate-probe
```

**The five gates print as `STUCK`, not `GATE`, and that is correct.** Since 11k, a
turn that ends on a question renders as `GATE` only when that turn also *delivered* a
`SendMessage`, so the supervisor already has the words in chat. Otherwise it renders as
`STUCK`, because the question is only on the worker's screen. These fixtures never send
anything, so every gate here is `STUCK`. The predicate this check guards is the same one
in both renderings. Read every `GATE` in the bullets below as "a gate, rendered `GATE` or
`STUCK`". 11k asserts which rendering a turn gets.

That is fifteen lines for fourteen transitions plus the `ATTN`. **Count first, then read
the labels — and do not stop at the count.** It catches a lost or duplicated transition,
which is the failure that is invisible line by line. It cannot catch a misplaced `GATE`:
`GATE` *replaces* `DONE` on the same transition rather than adding a line, so a detector
that has regressed into firing on everything still prints exactly fifteen. Measured — five
mutant detectors, every one of them fifteen lines, two of them with `GATE`s where `DONE`s
belong. An earlier version of this sentence said a run that prints one line too many has a
`GATE` where a `DONE` belongs. That was false, and it was the kind of false that passes:
someone counts, gets fifteen, and never reads.

Eight assertions ride on it, and the last four are the ones that break first:

- **`GATE` fires on the mandated form** — line 2, the shipped skill contract's literal
  `Apply commit "<subject>"? [y / n / edit]`, and the line carries the words back. This
  is the half the defect asked for.
- **`GATE` fires on a bracketed option list with no question mark** — line 4. It is the
  narrow square-bracket rule; a looser one that also accepted parentheses made
  `(Asia/Tbilisi)` and every markdown link a gate.
- **`GATE` fires on a request phrased as a statement** — lines 8, 9 and 10, none of which
  carries a question mark. Line 8 is the real missed line that bought this arm: a worker
  held at a push-and-open-PR gate reported as finished, because terminal punctuation was
  the sole discriminator. Flip its trailing `.` to a `?` and the old detector passes; the
  category matters precisely because a worker told to report rather than decide is
  steered away from question marks.
- **Line 10 is the only fixture that defends the anchor's shape rather than its
  presence** — its trigger sits mid-line, after a comma and the connective `just`. Both
  other positives open at column 0, so without it a detector anchored to `^` alone, or one
  that dropped the connective run, passes this whole check while the docstring records
  that `^`-anchoring costs 39 hits of 45 and 17 of 22 on the real corpus. It was added
  because that gap was found by mutation, not by reading.
- **`DONE` still means finished** — lines 1, 3, 5, 6, 7, 11, 12, 13. Eight different ways
  a turn can end without a gate, and every one of them must stay a bare `DONE`. Run this
  against a detector that greps the whole message for a question mark and line 3 turns
  into a `GATE`; against one that walks back past the final assistant record, line 5
  reports the question from transition 4 as a gate that is not open; against one that does
  not skip `isSidechain`, line 6 reports a sub-agent's question as the worker's own.
- **Lines 11 and 12 pin the clause anchor; line 13 pins a refusal, and they are not the
  same assertion.** Line 11 is prose about what the worker told a *sub-agent* ("an
  invitation to tell me the two declines are wrong"); line 12 reports a decision the human
  already made ("per your call"). Delete the anchor and both become `GATE`s. Line 13 is
  different in kind: it is `say the word`, which is **anchor-invariant** — it stays `DONE`
  under every anchor mutation and turns `GATE` only if someone re-admits the phrase. That
  phrase was measured at 76 additional hits, the large majority post-completion courtesy
  offers, and refused; line 13 is the only thing standing between a future maintainer and
  re-admitting it. An earlier version of this bullet claimed all three pinned the anchor.
  They do not, and mutation testing is what said so.
- **A `?` inside git's `??` is not a question** — line 7. This is the exact string a
  bare `"?" in line` test fired on across the real transcripts on this machine.
- **`CLEAR` never becomes a `GATE`** — line 15. The transcript is not consulted on a
  `waiting → idle` transition at all, because no turn ran and there is nothing new for
  the worker to have said. A `GATE` there would be the stale-question failure arriving
  by a second route.

**What this fixture set actually kills.** Each mutant below was built by transforming the
shipped `REQUEST` source, and each is killed by a *named* fixture — which is the property
worth preserving when anyone edits this check:

| mutant detector | killed by |
| --- | --- |
| clause anchor deleted | lines 11, 12 |
| clause anchor narrowed to `^` only | **line 10 alone** |
| connective run dropped | **line 10 alone** |
| `say the word` admitted | **line 13 alone** |

Three of the four rest on a single fixture. Delete that fixture and the mutant ships
silently, so treat any of these lines as load-bearing rather than illustrative.

**The record's pid is the driver's own**, exactly as in 11d, so the liveness check passes
for as long as the harness runs and there is nothing to clean up. The transcript is
appended to with a `system` record after each assistant record, because that is what
Claude Code really writes — the last line of a real transcript is not the assistant's,
and a reader that only looked at the final record would find nothing.

### 11f. The watcher must look where workers actually register — *synthetic*

**The half of the profile-scoping defect that fails silently.** `owned.py` and the
watcher were both scoped to one profile, and while both were broken the run died loudly
at readiness — "never became addressable" — so somebody investigated. Fix only
`owned.py` and the supervisor resolves its worker, calls it healthy, and is then never
notified of anything it does again. Measured live 2026-09-07: `owned.py` answered
`status idle, exit 0` for a worker the watcher's roots (`['/Users/ns/.claude-st']`)
could not see at all, and that run's first watcher emitted its 30 s deafness `WARN` and
then nothing, ever. Re-armed with a colon-joined `CLAUDE_CONFIG_DIR`, every signal
arrived.

Synthetic, and hermetic through a fake `HOME` for the same reason 3b and 11e are: the
watcher now sweeps `~/.claude` and every `~/.claude-*`, so a check that did not override
`HOME` would read the operator's real profiles.

```bash
W="<plugin root>/skills/spawn-agent/lib/watch-workers.py"

D=$(mktemp -d) && mkdir -p "$D/sessions" "$D/home/.claude-other/sessions"
WATCHER="$W" SCRATCH="$D" python3 - <<'PY'
import json, os, subprocess, sys, time

D = os.environ["SCRATCH"]
HOME = os.path.join(D, "home")
SID = "aaaaaaaa-1111-2222-3333-444444444444"
# The worker's record goes in a profile CLAUDE_CONFIG_DIR does NOT name -- which is
# where a spawned worker's record really lands. $D/sessions stays empty on purpose.
rec_path = os.path.join(HOME, ".claude-other", "sessions", "%d.json" % os.getpid())
ledger = os.path.join(D, "led.tsv")
open(ledger, "w").write("cross-probe\tL1\tL2\tspawned\t%s\t%d\tcmux\n" % (SID, os.getpid()))

# A STRANGER in a third profile: same name, different session, permanently blocked.
# It exists to be ignored -- if the widened watcher matched on name alone it would
# report this one's ASK and lose our worker's DONE.
stranger = os.path.join(HOME, ".claude-stranger", "sessions")
os.makedirs(stranger)
open(os.path.join(stranger, "1.json"), "w").write(json.dumps(
    {"pid": 1, "name": "cross-probe", "sessionId": "99999999-9-9-9-9",
     "status": "waiting", "waitingFor": "input needed"}))

w = subprocess.Popen([sys.executable, "-u", os.environ["WATCHER"], ledger, "0.2"],
                     stdout=subprocess.PIPE, text=True,
                     env=dict(os.environ, CLAUDE_CONFIG_DIR=D, HOME=HOME))

def step(status, sid=SID):
    open(rec_path + ".tmp", "w").write(json.dumps(
        {"pid": os.getpid(), "name": "cross-probe", "sessionId": sid,
         "cwd": D, "status": status}))
    os.replace(rec_path + ".tmp", rec_path)
    time.sleep(0.6)

step("busy")                                          # first sight, silent
step("idle")                                          # 1 -> DONE  across the profile line
step("busy", "bbbbbbbb-1111-2222-3333-444444444444")  # /clear rotated the session id
step("idle", "bbbbbbbb-1111-2222-3333-444444444444")  # 2 -> DONE  still tracked, by pid

w.kill()  # SIGKILL, so no EXPIRE line: this check is about the worker; 11j covers EXPIRE
print(w.stdout.read(), end="")
PY
rm -rf "$D"
```

PASS on **exactly these two lines**:

```
DONE cross-probe
DONE cross-probe
```

**Run it against the previous `registry_dirs` and it prints nothing at all** — that is
the whole point, and it is the only assertion here that could not have been made before
2026-09-07. Silence is the shipped-yesterday behaviour, not a harness fault.

Three assertions ride on those two lines:

- **The transition crosses the profile boundary** — line 1. The record is in
  `~/.claude-other`, `CLAUDE_CONFIG_DIR` names `$D`, and `$D/sessions` is empty.
- **A stranger sharing the name is ignored** — there is no `ASK` line. The stranger sits
  permanently in `waiting` / `input needed`, so a watcher that matched on name alone
  would print `ASK  cross-probe` and never print our worker's `DONE` at all. Measured
  with the identity join removed: exactly that, `['ASK  cross-probe']` and nothing else.
  This is the *substitution* risk that widening introduces, and it is worse than the
  deafness it cures, because a name is unique only among the live sessions of one
  instant.
- **`/clear` does not lose the worker** — line 2, emitted after the session id rotates.
  The join is on the minted id first and the ledger's pinned pid second, exactly as
  `owned.py` does it; an id-only join would report this worker `GONE` and go quiet,
  trading one silent loss for another.

**No file-identity dedupe here, and the asymmetry with `owned.py` is deliberate.** There
the count *is* the signal — more than one answering is exit 4, a hard stop — so one
session reached through two roots had to be collapsed. Here everything is keyed by name,
so a duplicate record writes the same entry twice and collapses on its own. Verified
against a profile whose `sessions/` is a symlink to another's: one `DONE`, not two. The
danger widening introduces here is substitution, not duplication, and the identity join
is what answers it.

**Cost, since it now globs several profiles per poll:** measured across both real
profiles on this machine, 28 registry files, a full sweep takes **0.30 ms** against a
default poll interval of 2000 ms.

### 11g. A second question is a second `ASK` — *synthetic*

**Synthetic, hermetic and needing no worker, for the reasons 11d and 11e give.** The
harness is a file beside this one rather than a heredoc, because it is sixteen cases long:

```bash
W="<plugin root>/skills/spawn-agent/lib/watch-workers.py"
python3 "$(git rev-parse --show-toplevel)/.claude/skills/spawn-agent-smoke/watch-waits.py" "$W"
```

PASS on **exit 0** and sixteen `PASS` lines ending in `FAILURES: 0`. Each case prints its own
expected and actual lines when it fails, so a FAIL names itself. Since v0.12.4 the
expected `ASK` lines carry the question hint where the transcript already holds the
call, so every case also asserts that the hint names the **right** question — the one
the line is about, not the previous or the next.

What it guards is the defect found on 2026-11-30: a worker answering one
`AskUserQuestion` and raising another while the watcher printed nothing, so the user
saw the open question before the supervisor did. 11b proves a live `ASK` fires; it cannot
prove the *second* one does, because whether a 2 s poll catches it is a matter of phase.
Two shapes, both measured live against a probe worker with its registry sampled at 0.2 s
beside the watcher:

- **The busy leg is shorter than a poll** (cases 1, 6). Answer one question and let the
  worker ask the next with nothing between, and `busy` lasts 1.94 s to 2.7 s; answer the
  first of a parallel pair quickly and it is 0.38 s. Unseen, ask → ask compares equal.
  The watcher now treats a moved `statusUpdatedAt` inside a blocked state as a new wait.
- **There is no leg at all** (case 2). Two `AskUserQuestion` calls in one message,
  answered at a human pace, were **one** registry wait — one `waiting`, one
  `statusUpdatedAt`, across both dialogs. The probe asked 10 questions and v0.12.2
  reported 8; the two it lost are invisible to the record. The watcher now reads, while a
  worker is in `ask`, the oldest unanswered `AskUserQuestion` in its transcript, and a
  change there is a new question.

Case 10 is the live run that caught the fix's own first version. The registry's `waiting`
reached disk before the call's `tool_use` did, so the first `ASK` went out with no
question id; the id filled in one poll later and was taken for a late copy of the
same question, which is right, but the version that did that never spent the absorb,
so it also swallowed the second call of the pair. One miss in nine, found only because
the run included a parallel pair at the very first question.

Cases A, A2, B and D came from review of the second version, and each is a silent miss
or a double report it still had. **A** and **A2**: the transcript catches up with the
pair *and* the first answer before the next poll, so the call on screen is already the
second one, and absorbing "whatever id shows up next" swallowed it. Only the first call
asked after the covered one may now be absorbed. **B**: a plain-text record landing
mid-dialog was read as a new turn and erased the open calls; a prompt now starts a turn
only after the last one ended. **D**: the registry rewriting one wait under the same open
call gave a second `ASK`; in `ask` the open call now outranks the mark.

**F1** and **F2** came from the re-check, and they are the price of fixing B. Once a
mid-dialog text record no longer resets the turn, a call orphaned by a killed turn is
never cleared either, and in a continued session it stays "open" ahead of every later
call — pinning the open id, so the next questions were lost (F1, a pair; F2, two in a
row with the busy leg unseen). Idle is the one state in which no dialog can be open, so
any call still unanswered when the watcher sees a worker go idle is now recorded as dead
for that worker and ignored. The orphan degrades to no evidence.

The remaining six cases hold the guarantees the fix must not cost: a stale wait read for
fifteen polls is one line (3), a transcript that lags the registry does not turn one
question into two (4), a torn read mid-wait is held (5), a record with neither field
behaves exactly as before (7), a finished turn's questions do not leak into the next (8),
and a transcript of garbage degrades to the registry rather than killing the watcher (9).
Case 8 asserts a turn that ended normally; F1 is the killed one. The orphan is rare —
across 954 `AskUserQuestion` calls in this machine's transcripts on 2026-12-01, one had
no result, and nothing followed it — but a pinned id is worse than no evidence.

**Run it against v0.12.2's watcher and it fails twelve of the sixteen** — 1, 2, 4, 6, 8,
9, 10, A, A2, B, F1 and F2, each printing one `ASK` or `ATTN` where two are owed. Against
the second version of this fix it fails exactly A, A2, B and D, and against the third
exactly F1 and F2. That contrast is the check.

### 11h. A wait nobody answered is said again, and says what it is — *synthetic*

The harness sits beside 11g's and is hermetic the same way:

```bash
W="<plugin root>/skills/spawn-agent/lib/watch-workers.py"
python3 "$(git rev-parse --show-toplevel)/.claude/skills/spawn-agent-smoke/watch-reminders.py" "$W"
```

PASS on **exit 0** and `FAILURES: 0`; it takes about seventy seconds, most of it the
reminder cases waiting for their reminders. A failing case prints what it expected (as
regular expressions) and what it got.

What it guards is the incident of 2026-12-04: an orchestrator read a worker's screen a
moment after its `ASK`, while the worker was still finishing the step before, called
the line stale — and the watcher, having printed its one line, never spoke again, so
the question sat until a human found it. Three groups:

- **R, reminders.** A worker that stays blocked gets `STILL ASK` / `STILL ATTN` lines
  with the wait's age — at `--remind`, then doubling to `--remind-max` (R1), never
  silent however long the wait (R13), off with `--remind 0` (R2). The age is the
  registry's `statusUpdatedAt`, so a re-armed watcher does not call a five-minute wait
  new (R7), and a skewed or second-unit mark cannot make it absurd (R8). Idle, death and
  a torn read end, end and hold the clock respectively (R9, R10, R11). **R3 is the
  incident's own shape**: the registry flickering busy ↔ waiting four times while the
  same `AskUserQuestion` stays open gives **one** `ASK`, and the reminder age keeps
  climbing across the flickers — and so does the backoff (R3c); `--remind` above
  `--remind-max` is a floor, not undercut (R3d). R4 and R5 are its limits: a different
  open call after the flicker is a new `ASK`, and so is a return the transcript cannot
  identify — suppression needs positive evidence. R5b–R5d came from review: a **bare**
  `ASK` (the call not yet in the transcript) anchors nothing, so after a turn reset the
  next question gets its own `ASK` (R5b — the first version of the fix swallowed it,
  and under `--remind 0` lost it outright), while a late copy anchored on a known call
  is still absorbed (R5c) and a call that is not that copy is not (R5d).
- **H, hints.** The `ASK` quotes the open question (R6: on the reminder, when the call
  reached the transcript late), names the first of several (H3), and survives a hostile
  question — escape sequences, a newline, eight shapes of credential, 400 characters —
  as one printable line of at most 120 characters with every secret `[redacted]` and
  the honest parts (a path, a sha) intact (H4, H6). H7 is review's list of 2026-12-04:
  `Authorization: Bearer <tok>`, env-style labels (`AWS_SECRET_ACCESS_KEY=`,
  `DB_PASSWORD=`), base64 containing `/`, a token split by a zero-width character —
  all four leaked from the first version — plus prose it over-redacted (`the token:
  refresh or access?`), a double quote that could close the hint, and a value straddling
  the 120-character cut. H8 is the final reviewer's: a quoted label (`{"password": "…"}`), a two-word one (`secret key:`, `API key:`) — both leaked — punctuation the value swallowed, and `bypass:` read as a password. A permission prompt's `ATTN` names
  the pending tool and **no byte of its arguments** (H1); a session-limit dialog names
  nothing (H2); garbage input costs only the hint (H5). **H9 is #38's live sentence**:
  `Cases pass: app-version-gate 11/11` was printed as `Cases pass: [redacted] 11...`.
  `pass` is weak only as the bare prose word `pass: `, and then only a secret-shaped
  value is redacted: four or more digits (a PIN), or one with a digit or a symbol beyond
  `-` and `_`. Every other shape stays strong, as in v0.12.4: identifier labels
  (`db_pass:`, `DB_PASS:`, `MYSQL_PASS:`, `pass_word:`), ALL-CAPS `PASS:`, the unspaced
  `pass:letmein`, `pass : x`, quoted labels, `pass=`, and `password`, `passwd` and `passphrase`. The
  first version of the fix leaked every identifier shape. Review caught that, and H9
  now lists each one.
- **R14, an answered question is not a wait (#39).** In the live case the registry
  still said `input needed` after the answer, and a `STILL ASK` quoted the answered
  question. The rule now: when the transcript was written at least 2 s after the
  registry's `statusUpdatedAt`, holds no unanswered `AskUserQuestion`, and holds one
  answered this turn, the worker counts as working. It gets no `ASK`, no `STILL`,
  and its clock is dropped, and the later `DONE` still arrives (R14). R14b is the
  control: a registry *ahead* of the transcript on a new question is still an `ASK`,
  because a new call's `tool_use` lands before the registry's `waiting`, and in the
  gap nothing is written to the file. R14d is the other guard from review: any
  other tool call still open blocks the verdict, so that a future dialog that
  registers as `input needed` without being an `AskUserQuestion` cannot be hidden
  behind an earlier answer. A copy of the watcher with that guard removed fails R14d
  alone. R14c pins what #39 guessed, that an empty
  `waitingFor` is never an `ASK` or a `STILL ASK`. It never was: the replay of the live
  transcript showed the worker as `busy` while its background agent ran, not
  `waiting`.
- **S, `--stamp` (#39).** With the flag, `ASK` and `STILL ASK` carry ` @HH:MM:SS`
  between the fixed fields and the ` -- "<q>"` hint (S1). The stamp is when the
  question was asked, from the registry's `statusUpdatedAt` here, and the `STILL ASK`
  repeats it unchanged (S1b). A re-armed watcher's `ASK` for a question open 5 minutes
  is stamped 5 minutes back, not now (S1c). S2 is the compatibility promise: on
  stamped lines, the whitespace fields still give the name and the age, ` -- "(.*)"$`
  still gives the question, and the prefixes still read `ASK` / `STILL ASK`. S3 is the
  control: without the flag the lines are exactly the old ones, and it passes on
  v0.13.0. S4: `ATTN`, `STILL ATTN` and `CLEAR` never get a stamp. S5: a wait with no
  mark and no event prints no stamp, rather than "now". The event path's
  stamp, from the hook's own `t`, is 11i's WS. Against v0.13.0's watcher, S1, S1b,
  S1c, S2 and S4 fail. Against #49's first head, which stamped print time, S1b and
  S1c fail.
- **C, CLI.** The old `<ledger> [poll]` form runs unchanged, the flags parse in either
  spelling and in any position, and every bad value is a usage line with exit 1, never
  a traceback in the notification stream.

**Against v0.12.3's watcher it fails every case that expects a `STILL` line, a hint or a
flag.** That watcher reads only the first two arguments and silently ignores the flags
after them, so the runs go ahead and simply never remind; the import cases record one
FAIL for the missing functions and carry on to the CLI cases. Against the first version
of this fix (9e9bd27) it fails exactly R5b and H7a–c. Against v0.12.4 it fails exactly
R14 and H9, and passes the R14b and R14c controls. That contrast is the check.

### 11i. A worker that reports its own questions — *synthetic*

The harness sits beside 11g's and is hermetic in the same way. It also runs the hook
script itself:

```bash
W="<plugin root>/skills/spawn-agent/lib/watch-workers.py"
python3 "$(git rev-parse --show-toplevel)/.claude/skills/spawn-agent-smoke/watch-events.py" "$W"
```

PASS is **exit 0** and twenty-eight `PASS` lines ending in `FAILURES: 0`. It finds
`worker-event.py` next to the watcher.

What it guards is #40, together with the stale half of #39. Each poll the watcher
learned about a question by reading the registry, so a wait that opened and closed
between two reads, or a registry write that arrived late, became a missed `ASK` or a
stale one. Now each worker launched by a host-file line runs the plugin's hook
(`lib/worker-event.py`), which writes a `pre` line when its `AskUserQuestion` opens
and a `post` line when the answer lands, both keyed by `tool_use_id`. The timing was
measured live on 2026-12-07 against a probe worker: the hook fired about 10 ms before
each registry write. The ids the hook reports are the ones the transcript records.

- **W1** is the miss: the registry is never read in `waiting`, and the event still
  produces the `ASK`, with its question. **W3** is a registry that lags. **W4** is the
  stale wait: a `post` newer than the registry's mark ends that wait before any line is
  printed. **W6** and **W7** retire a question that never got its `post` (Esc, or a
  restart): seeing the worker idle retires it, and so does a later `SessionStart`.
  **W11** is a watcher armed *after* an Esc, which never saw that idle. The registry's
  busy write, newer than the `pre`, retires the question, so the re-arm prints no
  ghost `ASK`. **W12** checks that the retirement sticks when an unrelated `waiting`
  follows. Both came from review of the first version, which failed them.
  **W13** is the same ghost reached through a re-arm whose first sighting is `attn`
  (a permission prompt). An `attn` wait is not a question, so any pre older than the
  attn mark is cut off for that poll. **W14–W16** show why the cut-off lasts one poll
  and never raises the floor. A real question that shows `attn` mid-dialog is still
  one `ASK` (W14). A question opened after the attn mark is reported (W15). And when
  a re-arm first sees a live question as `attn`, the later `ASK` still carries its
  text from the event (W16). A raised floor fails W16 with a bare `ASK`: the
  mutation was run.
  **W10** is a torn line from a hook that was killed mid-write.
- **W2** and **W5** hold the de-duplication: hook, transcript and registry together
  still give one `ASK` per question. **W8** is a run that opted in but whose worker's
  hooks never wrote (the plugin is disabled in its profile, or it was launched with an
  old line): the registry still reports every question, and one `WARN` says why.
  **W9** is a run with no events directory at all, and its output is identical to
  before.
- **WS** is `--stamp` on the event path: the `ASK` that a `pre` event produces carries
  that event's own `t`, when the question was asked. The `pre` is dated 90 s back, so a
  print-time stamp fails it. Removing the stamp from the event-path `ASK` fails it too.
- **WS2, WS3** hand the watcher a hook `t` it can't trust: 1e30, and 8 days old. Under
  `--stamp` the first used to crash the watcher inside `time.localtime`, and since that
  event never retires, every re-arm crashed too. Both cases now print a bare `ASK`, and
  the watcher lives on to `DONE`.
- **WS4**: a `STILL ASK` repeats the stamp its event-path `ASK` printed, even when the
  registry's mark lands a moment later across a second boundary.
- **H1–H6** run the hook itself. With the variable unset it writes nothing and prints
  nothing. It never records the options or the answer, it creates the directory with
  mode 0700, it ignores every other tool, a session id shaped like a path, and junk
  input, and it writes nothing through a symlink planted where the directory should
  be (H6). It exits 0 every time.

**Run against main's watcher at 53a404e, it fails nine of the sixteen W cases**: W1,
W3, W4, W6, W8, W10, W14, W15 and W16. The other seven pass there too, because they
are guarantees, not fixes. Against the first version of this change (f8522ff) it
fails exactly W11, W12, W13, W16 and H6. Against the second (ac94cae) it fails exactly
W13 and W16: on that version the event `ASK` for W16's question fires during the
`attn` read and lands ahead of the `ATTN` line. That contrast is the check.

### 11j. Stream flags, and the watcher's own end — *synthetic*

The harness sits beside 11g's and 11h's and is hermetic the same way. It runs three fake
workers whose records point at `sleep` children of the harness, so each has its own
live pid:

```bash
W="<plugin root>/skills/spawn-agent/lib/watch-workers.py"
python3 "$(git rev-parse --show-toplevel)/.claude/skills/spawn-agent-smoke/watch-flags.py" "$W"
```

PASS on **exit 0** and `FAILURES: 0`. It takes about thirty seconds.

What it guards is the hand-built Monitor pipeline from the nolib proof run (retro ORC-3,
and #40). The orchestrator filtered the watcher with `grep -v '^DONE' | grep -v '<name>' |
grep -v '^STILL ASK'`. It kept a hand-typed sweep list that still named closed lanes. And
the watch ended at its Monitor timeout with nothing in its output file but `[killed]`, so
a question raised after that went unseen until a manual sweep. Three groups:

- **X, the stream.** `--exclude` drops a row entirely, as a single name, a comma list or
  repeated (X1, X2). With three workers asking and one excluded, exactly the other two
  `ASK`. `--sweep 1` lists every second the workers blocked *right now*, here one asking
  and one on a permission prompt, and never the busy or excluded one (X3).
  `--only-blocking` keeps the `ASK` and drops `DONE` and `GONE` (X4), and X4b is the same
  run without the flag, so X4 is not vacuous.
- **E, the end.** `--for` stops the watcher by itself, rc 0, with a last line `EXPIRE
  watcher stopped after <age> (--for), <n> worker(s) seen; re-arm` (E1). A SIGTERM, which
  is how a Monitor ends a watch, prints `EXPIRE watcher killed after …` before the watcher
  dies (E2). `--only-blocking` never hides it, because re-arming is the action (E3).
- **C, the CLI.** A switch given a value, an empty `--exclude`, an `--exclude` that would swallow the next flag, a negative `--sweep`, a
  `nan` or out-of-range `--for`: each is a usage line with exit 1, never a traceback.

**The other harnesses ignore EXPIRE on purpose.** They terminate their watcher with
SIGTERM, which now prints that line, and they test worker lines, so 11g's and 11h's
teardown drops it. The 11d–11f blocks end their watcher with SIGKILL instead, so their
documented output stays line for line what it was. **Against v0.12.4's watcher every X and E
case fails except the X4b control** (8 of 16), because that watcher rejects each new
flag as a usage error. The C cases pass there for the same reason, so they guard the
parser, not the feature. That contrast is the check.

### 11k. The supervisor's address, failed sends, and `STUCK` — *synthetic*

```bash
python3 "$(git rev-parse --show-toplevel)/.claude/skills/spawn-agent-smoke/orch-address.py" "<plugin root>/skills/spawn-agent"
```

PASS on **exit 0** and a last line `PASS: 0 failure(s)`. It takes about forty seconds.
It is hermetic: every case gets its own fake HOME, profile and TMPDIR, and no real session,
ledger or socket is touched.

What it guards is the incident of 2026-12-15..17, which happened three times. An
orchestrator wrote its `uds:` socket into its workers' briefs. Its session then restarted:
same session id, new pid, new socket. The workers sent to the dead socket, every send
failed, and each worker asked its question in its own tab and went idle. The
orchestrator's watcher was piped through `grep -vE "^(DONE|CLEAR|GATE|ATTN|STILL ATTN) "`,
which dropped the `GATE` that was the only trace. Five groups:

- **P, the address.** `me.py supervisor` finds the `.owner` beside the ledger through
  `AGENT_TOOLKIT_EVENTS`, then resolves that session id to the **live** socket. A dead
  pid's record left on disk by the restart is skipped (P2). Everything it cannot prove is
  refused with a message and never printed as an empty address: the supervisor not
  running, two live holders of the id, no env, no `.owner`, no socket.
- **H, the hook.** `worker-event.py` gets recorded payloads. A send whose result is
  `success: false` writes a `sendfail` line, and so does a `PostToolUseFailure`. That is
  the measured shape, because a send to a dead socket is not a tool error. A delivered send
  writes `sent`. A `PreToolUse` to a `uds:` socket with no live session is **denied**, and
  the reason names the supervisor's live address. The message body is never recorded. A
  hand-started session (no env) gets nothing.
- **X, one decision per call.** The guard and the hook both run on every `SendMessage`.
  For six targets, with and without the env, at most one of them decides, and each
  decides what it should: deny on a dead socket, ask on a live stranger.
- **W, the watcher.** `SENDFAIL` is printed once per failed call, with the time. A turn
  ending on a question with no delivered send is `STUCK`. It repeats as `STILL STUCK` and
  shows up in `SWEEP … stuck`, and it ends when the worker works again. With a delivered
  send it is `GATE`, as before. A failed send that was retried successfully counts as
  heard; a denied one does not; a send from an earlier turn does not cover this one. A
  re-armed watcher reports a failure that is still standing and a worker already stuck,
  and does not report a failure that a later delivery recovered from. The incident's own
  grep hides none of the new lines (W1f), and neither does `--only-blocking` (W8).
  Hostile text in a failure is redacted (W9).
- **C, a worker restarted with `--resume`.** `occupant.py` accepts a `claude` on the
  tty whose registry record, keyed by its own pid, carries the row's minted id, even
  though its pin is stale and its argv says `--resume` (C1, C6 across profiles). It
  accepts nothing weaker: a record naming another session (C4), a record whose own pid
  disagrees with its filename (C5), and a second `claude` named alone as the stranger
  (C3). The three older answers are unchanged (C7–C10). The harness stubs only `ps`'s
  view of the tty, and runs the real `main()`.
- **rv-52's three should-fix items.** H11: a *listening* socket with no record the
  worker can see is never denied (a supervisor in an unswept profile); H12 and H13: a
  refused or non-socket path still is. P10: a live pid whose socket is gone is not the
  supervisor. W10: a task-notification turn after a delivered question stays `GATE`;
  W11 and W12: the walk-back stops at a real prompt and at a peer message.
- **L, before this change.** Old-vocabulary events, a transcript from before `promptId`,
  a 6-column row, and a ledger an older atk.py wrote all still read.

**Against c163bab, H11, P10 and W10 fail** (H12, H13, W11 and W12 are guards and pass on both). **Against the occupant.py before the C fix, C1, C3, C4 and C6 fail**, and C2 passes
there too (the argv join already matched `--resume <id>` on an unpinned row), so C2 is
a control. **Against df85018's scripts, 28 cases fail**: every P, H, W and X case that needs the new
code. The regression cases pass there too: W2, W3 and W6 (a `GATE` with a delivered send,
and `DONE`), L1, L2, and every X case except the dead socket. That contrast is the check.

## 13. The scripted CLI — `atk.py` — *synthetic, and one live run*

```bash
python3 "$(git rev-parse --show-toplevel)/.claude/skills/spawn-agent-smoke/atk-cli.py" "<plugin root>/skills/spawn-agent"
```

PASS is **exit 0** and seventy-eight `PASS` lines ending in `FAILURES: 0`. Run it from
inside a Claude Code session, because the ledger cases need `me.py` to name the
caller. Nothing is placed and no worker starts.

- **G1–G12, the guards.** `spawn --dry-run` runs under a fake caller slot and a
  scratch `TMPDIR`. The cases cover:
  - a bad name, a non-repo, and a path that would break the typed line's quoting;
  - `--root` with a repo outside it, a symlink escaping it, and a root reached
    through a link;
  - `--config-dir` that is missing, unswept, or swept through `CLAUDE_CONFIG_DIR`;
  - herdr with `--config-dir` (G10): allowed since #43, with `CLAUDE_CONFIG_DIR`
    as a `--env` on the placement line and no `--settings` anywhere;
  - no host, and a bad subcommand.
- **L1–L4, the setup block's ledger checks:** a foreign format, rows with no
  sidecar, another run's claim over rows, and another run's claim over an empty
  ledger. L4 is allowed and leaves the files unchanged.
- **D, the launch.** For both hosts and all four variants, the dry-run launch must
  match the launch line read out of `cmux.md` / `herdr.md` themselves, with the
  variables substituted, **token for token** (`shlex.split` on both sides). They
  are not compared byte for byte: `atk.py` shlex-quotes each value where the host
  files double-quote it. The CLI cannot drift from the documented line without this
  failing. On herdr the dry run prints two lines, placement and launch. The
  placement must equal `herdr.md`'s `tab create` line, `--env` included, and the
  launch must carry no `--settings` (#43).
- **B1–B5, close's B15 logic,** on a real tree of sleepers: a parent, two children,
  and a double-forked grandchild that ends up under pid 1. The walk finds the
  parent and both children, and not the escaped grandchild. Every walked process is
  signalled and gone. A live pid recorded with the wrong start time is skipped and
  survives, and so do pid 1 and the harness itself. The grandchild is listed as
  `ORPHAN?` and is still alive afterwards.

  B6 checks that none of it is left running.
- **R1–R8, one case per must-fix from #45's review:**
  - R1, R1b: a symlink that resolves to shell syntax, and a `!`, are refused.
  - R2: `key` forces a page key on `waiting`. Any other key on `waiting` is forced
    only after a screen read shows the dialog cursor. Nothing is forced otherwise.
  - R3–R3c: `key` and `answer` refuse a foreign or missing `.owner` before any
    host call.
  - R4: the `--row` alternation is grouped and tested on the cursor line only.
  - R4b: `--row` is a search over the highlighted row's text, like `--question`,
    so `One FR per module` finds `❯ 1. One FR per module (Recommended)`.
  - R4c: the pattern must match exactly one option row on screen. `Yes` on a
    permission dialog matches `1. Yes` and `2. Yes, and allow all edits`, and is
    refused even with the cursor on 2 (rv-52).
  - R5: 8 appenders and 8 rewriters run in parallel and lose no row.
  - R6–R6c: herdr closes the tab only when the worker's pane is alone in it.
    These cases run against a fake `herdr` on `PATH`.
  - R6d–R6f: herdr's `agent start` is retried on `agent_pane_busy` only (a new
    tab's shell still starting), until `START_WAIT` runs out. The fake writes that
    error to stderr, as herdr 0.8.0 does.
  - R7: `ready` refuses an empty pid.
  - R8: `close` refuses an alive but unregistered worker, found by its minted id.
  - R9: 8 parallel appends of one name write exactly one row. The name is
    re-checked inside the append lock.
- **P1–P8, the requested profile (#43, #48 review),** through `atk ready` itself,
  against a fake registry and a live carrier process:
  - P1: `spawn --config-dir` (herdr, with the fake `herdr`) records the profile as
    `<events>/<sid>.profile`.
  - P2: plain `ready` refuses a worker that registered in another profile. Nothing
    goes to stdout, and stderr names the profile found and says to close.
  - P3: the right profile passes.
  - P4: a stale record under the same pid, with another `sessionId`, doesn't count.
  - P5, P6: a symlinked, shared `sessions/` lets the worker's environment decide.
  - P7: a recorded `-` means no check and no notice. P7b: a missing record (a
    hand-spawned or older row) passes with a stderr notice. P7c, P7d: an empty or
    garbled record is refused.
  - P8: `ready --config-dir` is validated like spawn's.
  - P9, P9b: the environment is read whole, so a profile path with a space is one
    value, and an argv word shaped like `CLAUDE_CONFIG_DIR=` is ignored.
  - P10, P10b: an unreadable environment (pid 1) is `None`, and in the shared layout
    that is a refusal.
  - P11: the record is 0600, and a symlink planted at its name is replaced, never
    written through.
  - P12: `spawn` without `--config-dir` records `-`.
- **Q1–Q3, #48's round-three follow-ups:**
  - Q1, Q1b: `parse_environ` on a canned `/proc/<pid>/environ` blob. Values stay
    whole, entries with no `=` are dropped, the parse stops at the first empty entry,
    and an empty blob is `None`. The Linux parse runs on any machine.
  - Q2: a sidecar that is a directory gets a worded refusal, not `IsADirectoryError`.
  - Q3: a symlink planted at the sidecar's temp name gets a worded refusal, not
    `FileExistsError`, and nothing is written through it.

**Mutations.** Each fix was reverted on its own, and each reversion fails its case:

| reverted | fails |
| --- | --- |
| start-time comparison in `reap` | B2, B3 |
| realpath check | R1 |
| key forces always | R2 |
| no ownership check in `key` | R3, R3c |
| ungrouped `--row` | R4 |
| `--row` anchored at the row's first character | R4b |
| no ambiguity check (the search alone) | R4c |
| no ledger lock | R5 |
| tab close always | R6b, R6c |
| empty pid pinned | R7 |
| no `--env` on herdr placement | G10, D herdr placement ×4 |
| no `agent_pane_busy` retry | R6d, R6f |
| herdr error read from stdout only | R6d, R6f |
| `ready`'s profile check deleted | P2, P4, P5 |
| profile check inverted | P2–P6 |
| profile matched on pid alone | P4 |
| shared `sessions/` decided by registry | P5 |
| spawn records no profile | P1 |
| profile checked only with `ready --config-dir` | P2, P4, P5 |
| environment split from `ps eww` | P9, P9b, P10 |
| unreadable environment read as unset | P10 |
| record written in place, not via an O_EXCL temp file | P11 |
| empty record read as "no profile" | P7c |
| record written only with `--config-dir` | P12 |
| environment parse doesn't stop at the first empty entry | Q1 |
| no live-carrier check | R8 |
| no name re-check under the append lock | R9 |

**It cleans up after itself on any exit.** Process trees start in their own session
and are killed by group. A double-forked grandchild keeps the group after pid 1
adopts it, so the group kill takes it too. `atexit` handles a pass, a failure, an
exception or Ctrl-C, and SIGTERM and SIGHUP are turned into a normal exit. A SIGTERM
sent while the B-case tree was up left nothing running and no scratch directory.

**The live half** follows `spawn-agent`'s rules for a minted worker:
- `spawn` and `ready`, then a task that starts a background `sleep` and asks one
  question.
- `answer` the question, and run `key escape`.
- `close` must refuse while the registry reads `shell`, which is the background
  shell. Then `close --busy-ok` must report the proven descendants it signalled.
- Afterwards, no process carries the minted id, and the `sleep` is gone.

Measured on cmux on 2026-12-07: `signalled 2 proven descendant(s)`, no `ORPHAN?`
lines, and the surface was gone. A second run checked the review fixes live:
- `answer` with a `--row` the cursor was not on was refused.
- `answer` on an idle worker was refused.
- `key` on the idle worker was sent without `--force`.
- `close` signalled 2 proven descendants and nothing was left. On this CLI the background shell stayed in
claude's tree (its ppid was claude).

**herdr, live on 0.8.0, 2026-12-09 (#43).** The run used an isolated
`herdr --session atk43`, started in a cmux split, with a scratch `TMPDIR`. `atk.py`
ran with `HERDR_SESSION=atk43` and a caller identity pointing at that session's root
pane, so the caller's pane was synthetic and everything below it was real herdr:
- `spawn` → `ready` → `{"ev":"start"}` at readiness.
- One AskUserQuestion: the watcher printed one `ASK … -- "<q>"` and no `WARN`.
- `occupant.py` exit 0 on the pane's tty while the worker waited.
- `key down` → `answer --row '2\. Blue'` → a `post` event → `DONE`.
- `close`: nothing carried the minted id afterwards.

The first attempt found the `agent_pane_busy` race (R6d). `spawn --config-dir`
launched, and `ready` refused it: this machine's `.zshrc` hook resets
`CLAUDE_CONFIG_DIR` by directory (see `herdr.md` §3). What was not run: a
non-default profile end to end in a shell with no such hook, herdr other than 0.8.0,
a herdr server not started from cmux, and Linux.

## 12. Teardown, and proof that nothing leaked

**Stopping the watcher first is deliberate, and it costs you the `GONE` lines.** Closing
slots under a live watcher would emit one `GONE` each, which is benign but arrives mixed
into the report you are writing; check 11c already observed `GONE` once, on purpose,
which is what that signal needed. So stop the monitors, then close.

1. **`TaskStop` every monitor this run armed** — normally two, the run's watcher and the
   deaf one from check 5. A partial re-run that skipped check 5 has only one, and a
   check-5 watcher that already hit its own timeout is gone rather than leaked:
   `TaskStop` answering `No task found with ID: …` is that case, not a failure. Step 5's
   scoped `pgrep` is what settles it either way — count monitors there, not here.
2. **Close each slot in the ledger**, and only those:

```bash
CALLER_SLOT="$CMUX_SURFACE_ID"                  # cmux -- or CALLER_SLOT="${HERDR_PANE_ID//:/-}"
[ -n "$CALLER_SLOT" ] || { echo "FAIL empty slot -- do not close anything"; exit 1; }
LEDGER="${TMPDIR:-/tmp}/spawn-agent/${CALLER_SLOT}.tsv"
while IFS=$'\t' read -r name l1 l2 state sid pid host; do
  [ -n "$l1" ] || continue
  case "$l1" in "$CMUX_SURFACE_ID"|"$HERDR_PANE_ID") echo "REFUSING to close the caller: $name"; continue;; esac
  echo "$name  host=$host  l1=$l1  l2=$l2  state=$state  resume=$sid"
done < "$LEDGER"
```

   **Every row this smoke run wrote must carry your own host in column 7**, because
   this test is single-host by design. A row tagged otherwise is a bug in the run
   itself, not a cross-host worker: report it, and close nothing. The `case` line above
   stays as it is — it is already the cross-host-aware guard in this block, refusing
   the caller's own slot under either host's variable.

   Then close one at a time — on cmux with `hosts/cmux.md` §7's block, or `herdr tab
   close "<tab>"` for the tab you created. Do not shortcut §7 to a bare
   `close-surface … --force`: since cmux 0.65.2 the plain close comes back
   `confirmation_required` whenever anything is running in the tab, and §7 retries with
   `--force` only once the running process is proven to be your worker's `claude` on
   that tty. A refusal it cannot prove away means the tab holds something else. Leave
   it, and report it as a FAIL of this run.

3. **Confirm each close by re-resolving, never by the echo.**

```bash
python3 "<plugin root>/skills/spawn-agent/hosts/cmux-surface.py" "<l1>" ref; echo "exit=$?  (want: no output, exit=1)"
herdr pane get "<l1>"; echo "exit=$?  (want: pane_not_found, exit=1)"
```

   On cmux this matters more than it looks: `close-surface` prints back `OK surface:N`
   where N is an allocation counter unrelated to what you closed — it drifted on all
   three closes measured. On herdr `tab close` returns a bare `{"type":"ok"}` with no
   id to misread, which is a smaller trap but the same discipline.

4. **Delete the ledger file, its `.owner` sidecar and its `.events` directory**, not just the rows, and the scratch fixtures. The sidecar is the one a teardown misses — it is not the ledger, so it survives a cleanup that looks complete:

```bash
CALLER_SLOT="$CMUX_SURFACE_ID"                  # cmux -- or CALLER_SLOT="${HERDR_PANE_ID//:/-}"
CLPID="<the session pid check 0b printed>"
[ -n "$CALLER_SLOT" ] || { echo "FAIL empty slot -- the real ledger would survive this"; exit 1; }
[ -n "$CLPID" ] || { echo "FAIL empty CLPID -- this would rm -rf every run's scratch"; exit 1; }
rm -f "${TMPDIR:-/tmp}/spawn-agent/${CALLER_SLOT}.tsv" \
      "${TMPDIR:-/tmp}/spawn-agent/${CALLER_SLOT}.owner"
rm -rf "${TMPDIR:-/tmp}/spawn-agent/${CALLER_SLOT}.events"
rm -rf "${TMPDIR:-/tmp}/spawn-agent-smoke/$CLPID"
for f in "${TMPDIR:-/tmp}/spawn-agent/${CALLER_SLOT}.tsv" \
         "${TMPDIR:-/tmp}/spawn-agent/${CALLER_SLOT}.owner" \
         "${TMPDIR:-/tmp}/spawn-agent/${CALLER_SLOT}.events"; do
  [ -e "$f" ] && echo "  FAIL LEFTOVER $f"
  :
done
echo "  (no LEFTOVER line above = all three gone)"
```

   **Both names, not just the `.tsv`.** The line here used to `ls` the whole directory
   under an echo naming only the ledger, so a stranded `.owner` was printed and read
   past — and a stranded `.owner` is the state that arms the guard hook for the whole
   machine while granting nobody anything, which is check 3b's "no sidecar" symptom
   reached from the mirror image. Scoped to `$CALLER_SLOT` it also stops reporting
   other runs' live ledgers as this run's leftovers. The trailing `:` keeps the loop's
   exit status at 0 so that the clean case does not surface as a failed `Bash` call.

   The second line removes **this run's** scratch directory and nothing else — the
   throwaway repo, the ledger fixtures, the deaf watcher's ledger, and check 3's
   `fixture-profile/`. Two things under it could be misread as real by another tool,
   so confirm both are gone: `fixture-profile/` is a synthetic `CLAUDE_CONFIG_DIR`
   holding a session record for a session that never existed, and check 3b's
   `own-fixture/` now contains a directory literally named `spawn-agent/` holding
   five ledgers and four sidecars. Nothing globs for those outside a `TMPDIR` pointed
   at them, which is why they are safe to write — and also why they must not be left
   lying in a tree that a future check might point a `TMPDIR` at.

   **Both guards are load-bearing and they protect different strangers.** An empty
   `CALLER_SLOT` makes the first line delete `…/spawn-agent/.tsv` and quietly leave the
   real ledger; an empty `$CLPID` makes the second line `rm -rf` the whole
   `spawn-agent-smoke/` tree, which is a *concurrent* run's live scratch — including a
   worker's cwd while that worker is sitting in it. Neither line touches the real ledger
   directory, and neither should ever touch another run.

5. **No watcher survived**, scoped to your own slot:

```bash
CALLER_SLOT="$CMUX_SURFACE_ID"                  # cmux -- or CALLER_SLOT="${HERDR_PANE_ID//:/-}"
[ -n "$CALLER_SLOT" ] || { echo "STOP empty slot -- refusing an unscoped pgrep"; exit 1; }
pgrep -fl "watch-workers.py.*${CALLER_SLOT}"
```

   PASS on no output. **Do not run this bare** — `pgrep -fl watch-workers.py` lists
   every watcher on the machine, including live ones belonging to other sessions, and
   an agent following that reported two healthy watchers as orphans, one of them its
   own supervisor's.

   **The binding and the guard above are what keep "bare" from happening by accident,
   and this is the one place where the accident is destructive.** `CALLER_SLOT` does not
   survive from the block that set it, so without them the pattern collapses to
   `watch-workers.py.*` — the forbidden form, reached silently. Teardown then reports
   every watcher on the machine as this run's leak, which the verdict rules turn into a
   FAIL on a clean run; and the remedy below, run the same way, kills every other
   session's watcher including your own supervisor's. If a line does come back it is
   yours and it is stuck:

```bash
CALLER_SLOT="$CMUX_SURFACE_ID"                  # cmux -- or CALLER_SLOT="${HERDR_PANE_ID//:/-}"
[ -n "$CALLER_SLOT" ] || { echo "STOP empty slot -- refusing to pkill unscoped"; exit 1; }
pkill -f "watch-workers.py.*${CALLER_SLOT}"
```

6. **Topology is back to baseline** — re-run the counter from check 7 and compare with
   the numbers you recorded. Same counts. Anything left over is a leak, and the ledger
   you just deleted was the record of what it was, so say so explicitly rather than
   hunting for it later.

## The verdict

Report a table — check number, PASS / FAIL / SKIPPED / DENIED, and the literal signal.
Then one line of overall judgement, which is not a percentage:

- **PASS** — every check passed, or the only non-passes are SKIPPED with a stated
  reason. The plugin works on this machine, on this host.
- **PARTIAL** — checks 0 through 5 passed and something in 7 through 11 did not. The
  guards hold but the live path is broken. **This is not a pass**, and it is the
  failure mode worth naming loudly: every cheap check can pass while spawning is
  entirely dead, because none of them touches a worker.
- **FAIL** — anything in 0 through 5 failed, or teardown left a leak. Lead with the
  leak; a stranded worker or an orphaned watcher outlives the report.

State three things or the result is not reproducible: **which host** you ran under,
**which plugin root** check 0a resolved and whether a profile actually loads it, and
**the git revision** of this working tree (`git rev-parse --short HEAD`, plus whether
it was dirty). The version string in `plugin.json` is *not* evidence of what was
loaded under a `directory` source — the tree is.

**One host is half the answer.** A clean run proves this plugin works under the host
you were in. The other host's variants are untested until someone runs this there, so
say which one you did not cover.
