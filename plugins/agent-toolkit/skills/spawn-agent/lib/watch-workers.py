#!/usr/bin/env python3
"""Watch this run's workers in Claude Code's peer registry.

Usage: watch-workers.py <ledger.tsv> [poll_seconds] [--remind S] [--remind-max S]
                         [--exclude NAME]... [--sweep S] [--only-blocking] [--for S]

The ledger's first column is a worker's session name (`claude -n <name>`). It is
re-read every poll, so workers spawned after the watcher is armed are picked up
without re-arming.

The registry is `<config-dir>/sessions/<pid>.json`, one file per live session,
rewritten by that session whenever its status changes. Set CLAUDE_CONFIG_DIR to
watch a non-default profile; colon-separate several to watch them all at once.

One line per state change, each becoming a chat notification — and, for a
blocked worker, one per new wait even when the state string has not changed:

  ASK   <name>  suspended on AskUserQuestion — will not resolve without a human.
                Once per question: a second one raised behind the first is a
                second ASK, however briefly the worker was busy in between —
                and the SAME question seen again after a busy flicker is not.
                When the transcript already shows the call, the line ends
                `-- "<the question, trimmed and redacted>"`.
  ATTN  <name>  suspended on anything else a human must clear: a permission
                prompt, a plan approval, a held peer message, a Claude Code
                dialog — likewise. Also the default for a `waitingFor` this
                file does not recognise, and the line then carries that
                literal value so the next new one documents itself. On a
                permission prompt it may end `-- pending <Tool>`: tool NAMES
                only, never arguments.
  STILL ASK  <name> <age>   the same wait, still open — a reminder, never a new
  STILL ATTN <name> <age>   event. First after --remind seconds (default 120),
                then at doubling intervals capped at --remind-max (default
                600, and never below --remind: a smaller cap is clamped up),
                for as long as the worker stays blocked; --remind 0 turns
                reminders off. It carries the same suffix as the line it
                repeats, so a hint the transcript had not written yet when the
                ASK went out arrives here. `^ASK` / `^ATTN` filters do not
                match it, by design.
  DONE  <name>  went from working to idle, so a turn ended
  GATE  <name>  the same transition, but the last thing the worker said puts
                something to a human — a question, or a request phrased as a
                statement ("Tell me which", "Waiting on your go-ahead"). The
                statement half matters more than it looks: a worker told to stop
                and report rather than decide is steered away from question
                marks, so punctuation alone would miss exactly the workers most
                worth catching. The registry cannot see any of this: a worker
                that asks in prose and ends its turn is byte-identical to one
                that finished, so the discriminator is its transcript, and the
                line carries the closing words so a supervisor can route the
                gate without reading a screen. DONE, GATE and STUCK are the
                renderings of one transition and only one fires for it. GATE
                needs the turn to have DELIVERED a SendMessage too: the
                supervisor has heard the question.
  STUCK <name>  the same, but nothing the worker sent that turn landed -- the
                question is on its screen and nowhere else (the incident of
                2026-12-15..17: a restarted supervisor, sends to its dead
                socket, questions asked in tabs nobody watched). Sticky: STILL
                STUCK <name> <age> on the reminder clock and `SWEEP <name> stuck
                <age>` until the worker works again, and a re-armed watcher
                reports one already stuck on first sight.
  SENDFAIL <name> @HH:MM:SS -- <to> (<why>)   the worker's SendMessage failed,
                from its own hook (lib/worker-event.py). Once per call; the time
                is always printed. A re-armed watcher reports a failure no later
                delivery has recovered from, however old.
  CLEAR <name>  stopped being blocked without a turn running — nothing to collect
  GONE  <name>  its process is no longer running (clean exit, crash, or kill)
  WARN  <text>  the watcher reporting on itself, never on a worker. Two kinds,
                each emitted at most once per run: it is deaf — armed on a
                ledger that matches nothing, so it will never report anything —
                or its gate predicate raised and every GATE is degrading to a
                bare DONE until it is fixed.
  SWEEP <name> <ask|attn> <age>   with --sweep S: every S seconds, one line per
                worker blocked RIGHT NOW, whatever the transitions said. The
                safety net that does not depend on having seen a change: it
                lists every open wait the registry shows, with the same suffix
                an ASK or ATTN would carry.
  With --stamp, ASK and STILL ASK carry ` @HH:MM:SS` -- the local time the
                question was ASKED (the hook event's time, else the registry's) --
                after the fixed fields and before the ` -- "<q>"` hint. It is the
                same on every STILL ASK for that question. A reader whose line
                arrived late (a loaded machine delays delivery, #39) sees the lag
                as arrival minus stamp minus the age, and a re-armed watcher can't
                pass an old question off as fresh. No stamp when the asked time
                is unknown or out of range; never "now" in its place. Without a
                hook event the registry's mark is used, and the registry can
                rewrite it under an open question, so such a stamp may be late.
  EXPIRE <text> the watcher's own end, so it never stops silently: with --for S
                it exits after S seconds, and a SIGTERM (a Monitor timing out)
                prints one too before it dies. Re-arm on it.

Flags that shape the stream rather than the watch:
  --exclude NAME   ignore this ledger row (repeatable, or a comma list): no
                   lines, and it does not count toward a deafness WARN.
  --only-blocking  print only what a human may need to act on: ASK, ATTN,
                   STUCK, SENDFAIL, STILL, GATE, SWEEP, WARN and EXPIRE. DONE, CLEAR and GONE
                   are dropped.
  --stamp          add ` @HH:MM:SS` to ASK and STILL ASK lines (see above). Off
                   by default, so a watcher armed without it prints exactly
                   the lines it printed before.
"""

import glob
import json
import os
import re
import signal
import string
import sys
import unicodedata

# The profile list is `peer.py`'s, not a second copy of it — see `registry_dirs`.
# Imported by path because this file is run as a script from anywhere, and
# sys.path[0] is only the lib directory when the interpreter was pointed at it.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import peer  # noqa: E402
import time

USAGE = (
    "usage: watch-workers.py <ledger.tsv> [poll_seconds] "
    "[--remind SECONDS] [--remind-max SECONDS] [--exclude NAME]... "
    "[--sweep SECONDS] [--only-blocking] [--for SECONDS] [--stamp]"
)

# What --only-blocking keeps out. A prefix list rather than a keep list, so a
# line kind added later is printed by default -- silence is the failure this
# file keeps paying for, and a new kind dropped unseen would be more of it.
NON_BLOCKING = ("DONE ", "CLEAR ", "GONE ")
_ONLY_BLOCKING = False


def out(line):
    """Every line goes through here, so --only-blocking has one place to act."""
    if _ONLY_BLOCKING and line.startswith(NON_BLOCKING):
        return
    print(line, flush=True)

# --- a wait nobody answered ----------------------------------------------------
#
# Every line above is printed once, on the transition. Measured 2026-12-04: an
# orchestrator got its ASK, read the worker's screen while the worker was still
# drawing the end of its previous step, judged the line stale, and the question
# that appeared seconds later sat unanswered until a human noticed. Nothing was
# wrong with the line; it was simply the only one. So a wait that is still open
# is said again — as `STILL ...`, a distinct line, so a filter written for the
# event never mistakes a reminder for a second question.
#
# Doubling, not constant: a worker parked for an hour on a session-limit dialog
# would otherwise be thirty lines of noise. Capped, never silent: the cap is the
# promise that a forgotten question keeps surfacing for as long as it is open.
REMIND = 120.0
REMIND_MAX = 600.0

# How much of a question rides in an ASK line, and how much tool name in an ATTN.
HINT = 120
TOOL_HINT = 80

# How long a watcher may match nothing before it says so. Not zero: the ledger
# row is written *before* its worker is launched, so "no match yet" is the
# normal state for the seconds a `claude` spends booting and registering, and
# warning on the first poll would cry wolf on every healthy run.
WARN_AFTER = 30.0

# Which signal a blocked worker is due, keyed by the registry's `waitingFor`.
# Every value here was measured on this machine: `input needed` and
# `permission prompt` on 2026-08-09, `dialog open` on 2026-08-17 — that last on
# a session-limit dialog ("You've hit your session limit"), which is neither a
# tool prompt nor a question and had no entry to fall into.
#
# An explicit map rather than a substring test. The predecessor was
# `"ask" if "input" in waiting_for else "attn"`, which routed `dialog open`
# correctly only because that string happens not to contain the word: a later
# value like "input needed for permission" would have sent a permission prompt
# to ASK with nothing anywhere reporting a fault. ASK is the narrower claim —
# *this* worker is sitting on an AskUserQuestion — so it is the one that must
# never be guessed. See snapshot() for what becomes of a value absent from this
# table.
WAITING_STATES = {
    "input needed": "ask",
    "permission prompt": "attn",
    "dialog open": "attn",
}

# --- the third state: a worker that asked in prose and ended its turn ---------
#
# The registry has two states for a worker that is not working: `idle` (a turn
# ended) and `waiting` (a human is needed, and `waitingFor` says which dialog).
# It has no state for the third thing that actually happens: a worker asks its
# question **in prose** and ends its turn, which registers `idle` and is
# byte-for-byte identical on disk to a worker that finished its work. Measured
# five times in one session on 2026-09-04 — two commit gates, two release gates,
# one more commit gate — each reported as a bare DONE, each read as turn churn,
# and each discovered only by reading the worker's screen.
#
# It cannot be fixed by telling workers to raise gates through AskUserQuestion so
# that `waitingFor` fires: the gates come out of skill contracts that *mandate*
# prose, one shipped skill requiring literally `Apply commit "<subject>"? [y / n /
# edit]`. A worker obeying its skill asks in prose, so the discriminator has to be
# something the watcher can observe rather than something the worker must change.
#
# The transcript is that thing, and it is the only one: same config dir, keyed by
# the `cwd` and `sessionId` the registry record already carries, no host command
# and no terminal — which is what keeps this file host-agnostic. Read only on the
# transition, never on a poll.

# How far back from the end of a transcript to look for the final assistant
# record. Two attempts because a single tool result can be larger than the first
# window; both are cheap because this runs once per turn-end, not once per poll.
TAIL_BYTES = (1 << 20, 1 << 23)

# How much of the worker's closing line rides in the GATE line.
EXCERPT = 200

# `<config-dir>/projects/<esc-cwd>/<sessionId>.jsonl`, where esc-cwd replaces
# every non-alphanumeric character with `-`. ASCII deliberately: str.isalnum() is
# true for accented letters and would leave them in place, so a cwd outside ASCII
# would build a path that does not exist and silently lose every GATE under it.
SAFE = frozenset(string.ascii_letters + string.digits)

# The three predicates below were each measured against this machine's own
# transcripts, on 2026-09-07, across both profiles (`~/.claude` and
# `~/.claude-st`). Quote the effective numbers, not the file count: the walk
# started from 4,829 `.jsonl`, but 4,089 of those are `agent-*.jsonl` sub-agent
# transcripts that `transcript_path` can never address and `final_assistant_text`
# skips, so only **608 sessions** contributed anything. Those 608 yield **5,083
# turn-ending closing lines** — the exact strings `gate_line` is handed, and the
# denominator every rate below is over.
#
# The corpus also grows while you read it (4,829 at the start of the run, 4,845
# a few minutes later), which is why this is pinned by date. An earlier pin of
# "611 transcripts" named the per-transcript shape of the same corpus, one
# closing line per file; that shape reads 601 lines today. No count here is a
# constant. Re-measure before quoting any of them.

# A question mark that closes a word, not any question mark anywhere. The
# difference is measured: a bare `"?" in line` test also fired on git's `??`
# shorthand inside backticks and on a URL query string, and this form fires on
# neither.
QMARK = re.compile(r"[\w\"'’)\]]\?")

# The other shape a prose gate takes: a trailing bracketed option list, as in
# `Apply commit "…"? [y / n / edit]`. Deliberately narrow — square brackets only,
# short word-ish tokens only. The loose first version accepted any parenthesised
# text containing a slash, which made `· resets 1pm (Asia/Tbilisi)` and every
# markdown link `](https://…)` a gate; this one fires on **3** closing lines in
# the corpus, and all 3 also match QMARK, so it has never been the reason a GATE
# was reported. It is kept for the mandated form above rather than for anything
# it has uniquely caught. (An earlier comment here claimed zero. It was wrong,
# and it survived a re-measurement of every number around it.)
CHOICE = re.compile(r"\[\s*\w[\w -]{0,11}(?:\s*[/|]\s*\w[\w -]{0,11}){1,4}\s*\]\s*$")

# The third shape, and the one neither of the above can see: a request for the
# operator's input written as a statement. Terminal punctuation was the sole
# discriminator before this — flipping the "." to a "?" on the same sentence
# turned a DONE into a GATE — and it is the wrong discriminator, because a
# worker under instruction to report rather than decide avoids question marks.
#
# Every alternative is clause-anchored: it must open a clause, after sentence
# punctuation or at the start of the line, with up to two connectives allowed
# in front. That anchor is the whole precision, and it was chosen on the corpus
# rather than by eye — unanchored, `tell me` also matches "an invitation to tell
# me the declines are wrong" and `your call` matches "per your call", both of
# which are prose *about* a decision already taken. Clause-anchoring keeps 39 of
# 45 `tell me` hits and 17 of 22 `waiting` hits while killing every one of those.
# Strict `^` anchoring was tried and rejected: it keeps only 6 of each.
#
# `[^A-Za-z0-9]{0,4}` at line start is load-bearing, not cosmetic — `gate_line`'s
# own strip does not remove a leading "-", so a bullet arrives as
# `- **Still waiting on you:`. The connectives are load-bearing too: without
# `still` the two real `Still waiting on you` gates are lost, without `or`/`just`
# so are `Or tell me plainly what's off` and `Just tell me what's on screen`.
#
# One candidate alternative was measured and **dropped outright**: `say the word`
# added 76 hits, almost all post-completion courtesy offers ("say the word and
# I'll clean it up"), and anchoring does not separate them from the genuine ones
# — 75 of the 76 survive clause-anchoring, because the offers already sit at a
# clause start. It was refused on its false-positive RATE, not on any claim that
# a wrong GATE loses a transition: hand-read, roughly three quarters of its hits
# are invitations, against roughly a quarter to a third for the arms above. That
# gap is the line. The cost of the refusal is real and worth naming — of those 76
# lines, the minority that are genuine blocks stay invisible, and no tightening
# was found that keeps them.
#
# One known gap, measured and deliberately not closed: the anchor accepts an em
# or en dash but not a spaced ASCII `--`. Across the 5,083 lines that costs
# nothing — spaced ASCII dashes appear in 3 lines, none carrying a trigger — so
# the pattern is left alone rather than widened for a case the corpus does not
# contain.
REQUEST = re.compile(
    r"(?i)"
    r"(?:^[^A-Za-z0-9]{0,4}|[.!?:;,—–]\s*)"
    r"(?:(?:or|and|but|so|then|just|still|otherwise|instead|now)\s+){0,2}"
    r"(?:tell me\b"
    r"|let me know (?:whether|which|what|when|how)\b"
    r"|your call\b"
    r"|confirm(?: and| whether| which)\b"
    r"|waiting (?:on|for) (?:you|your)\b"
    r"|I need (?:a|your) (?:decision|answer|call|ruling)\b"
    r"|(?:one line|a line|one word|a word) from you\b"
    r"|(?:one line|a line|one word|a word|your (?:word|answer|go-?ahead|call|decision|sign-?off|reply))"
    r"(?: from you)? unblocks? this\b"
    r")"
)


def registry_dirs():
    """(config dir, its sessions dir) for every profile being watched.

    Both halves are needed: the record is read out of `sessions/`, and the
    transcript that answers "was that an ending or a question" lives beside it
    under `projects/` in the same profile — which is why this cannot simply
    return `peer.roots()` the way `owned.py` does. The root list is still
    peer.py's; only the pair shape is built here, because forking the list is
    how this drifted apart in the first place.

    It used to read CLAUDE_CONFIG_DIR and fall back to `~/.claude` only when it
    was unset, so it watched ONE profile. A spawned worker does not register
    where its supervisor watches — measured 2026-09-07, supervisor under
    `~/.claude-st`, worker's record in `~/.claude/sessions/`, roots
    `['/Users/ns/.claude-st']`, worker visible to the watcher: **False**. The
    watcher armed, emitted its 30 s deafness WARN, and then nothing, ever, for a
    worker that was replying normally the whole time.

    That failure is worse than it sounds, and worse than it used to be. While
    `owned.py` was narrow too the run died loudly at readiness — "never became
    addressable" — and somebody investigated. Fix only that half and the
    supervisor resolves its worker, calls it healthy, and is then simply never
    notified again. The deafness WARN does not cover it: it fires once, around
    30 s, during exactly the window when a worker still on its trust gate
    legitimately matches nothing, which is the line an operator learns to ignore.
    """
    return [(d, os.path.join(d, "sessions")) for d in peer.roots()]


def wanted(ledger):
    """{name: (minted session id, pinned pid)} this run owns, or None.

    None when the ledger cannot be read at all. That matters: returning an empty
    mapping for an unreadable ledger makes "the path is wrong" look exactly like
    "no workers yet", and both then look like a healthy quiet watcher. Only
    main() has the context to say which, so hand it the difference.

    Missing or short lines are skipped, not fatal, and a row that carries neither
    identifier still yields an entry — the name alone is what this watched before
    ownership existed, and a legacy ledger must keep working.

    The two extra columns are carried because `registry_dirs` now sweeps every
    profile, and a name is only unique among the live sessions of one instant.
    `snapshot` joins on them; see the note there for why that is not optional.
    """
    out = {}
    try:
        with open(ledger) as fh:
            for ln in fh:
                if not ln.strip():
                    continue
                cols = ln.rstrip("\n").split("\t")
                name = cols[0].strip()
                if not name:
                    continue
                out[name] = (
                    cols[4].strip() if len(cols) >= 5 else "",
                    cols[5].strip() if len(cols) >= 6 else "",
                )
    except OSError:
        return None
    return out


def is_ours(rec, ident):
    """Does this registry record belong to the ledger row that claims the name?

    Widening `registry_dirs` to every profile made this necessary, and the risk
    it answers is *substitution*, not duplication: the watcher keys everything by
    name, so one session found twice collapses to one entry harmlessly, but a
    STRANGER session in another profile that happens to carry a worker's name
    would previously have been invisible and is now in range. Reporting its
    states as our worker's is the failure to prevent.

    So join the way `owned.py` does, on the session id this run MINTED, which
    nobody else can produce. The pid fallback is not decoration: `/clear` rotates
    a session's id in place, and without it a worker that cleared its context
    would stop matching, be reported `GONE`, and never be heard from again — a
    likelier event than a cross-profile name collision, so a strict id-only join
    would trade one silent loss for another.

    Two shapes deserve naming, because "legacy" is not one thing. The both-falsy
    branch is the FOUR-column row, which carries no identifier at all and is
    accepted on its name exactly as before. A FIVE-column row is not covered by
    it: column 5 is read as a minted id, and on those ledgers it holds a pid, so
    neither branch fires and the row matches nothing. That costs nothing here —
    column 1 of a five-column ledger holds a session uuid rather than a name, so
    it matched nothing before this join existed either, and the setup block
    refuses any ledger that is not exactly seven columns. Do not "fix" it by
    sniffing whether column 5 looks like a uuid: this join should be boring and
    TOTAL, and a heuristic about a format nobody writes any more is one nobody
    can falsify.

    Note also that `-` is TRUTHY, so an unpinned row takes the minted-id path
    rather than the legacy one and its worker stops matching if it later runs
    `/clear`. That is RARE rather than unreachable, and the difference was a
    measured mistake: this said "a row is unpinned only until its worker
    registers, and a rotation cannot precede that", which holds for every worker
    that clears readiness and for no other. A worker parked on the folder-trust
    gate registers nothing, so the pin at the end of the readiness block is
    skipped on its empty pid, and until 2026-09-16 nothing re-pinned it -- the
    rescue procedure sent a keystroke and never came back to column 6. Such a row
    carries `-` for the life of the run, and a `/clear` after that is the ordinary
    reachable case, not an impossible one.

    SKILL.md now re-pins at the end of the gate-clearing procedure, which makes it
    rare again. Do not read that as restoring the old claim: the re-pin is
    advisory by design (an unregistered worker is simply not pinned yet), so a
    row can still reach here unpinned and this join must keep handling it.
    """
    minted, pinned = ident
    if not minted and not pinned:
        return True
    if minted and (rec.get("sessionId") or "").lower() == minted.lower():
        return True
    return bool(pinned) and str(rec.get("pid")) == pinned


def alive(pid):
    # Guard the value before signalling. os.kill(-1, 0) does not mean "no such
    # process" — it addresses *every* process the user may signal, and answers
    # yes, so a record with no usable pid would read as a healthy worker forever.
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_record(path):
    """(record, torn) for one registry file.

    A record is rewritten in place — read, modify, write to the live path, no
    tmp file and no rename — so a reader can catch one mid-write. What it sees
    then depends on the runtime: bun does not pass O_TRUNC, so a *shortening*
    write leaves fresh JSON followed by a stale tail (`...}10,"waitingFor":...`,
    measured at a 0.65 us window, 563 failures in 2.07 M reads); node does pass
    it, so the file is genuinely empty for ~11 us on *every* write. Both land
    here as ValueError, and a retry microseconds later clears it.

    `torn` distinguishes the two failures that must not be treated alike: a file
    that will not parse *while its process is still alive* is a session in an
    unknown state, while a file that is not there — or one whose process is gone —
    is a session that is gone. That liveness qualifier is what keeps a permanent
    tear from reading as an immortal worker; see the comment on the fall-through.
    """
    for _ in range(2):
        try:
            with open(path) as fh:
                rec = json.load(fh)
        except OSError:
            return None, False  # deleted between the glob and the open
        except ValueError:
            continue  # caught mid-write; read it again immediately
        # A fragment can parse and still not be a record. Anything that is not
        # a mapping would reach rec.get() below and take the whole watcher down
        # with an AttributeError, so treat it as another torn read.
        if isinstance(rec, dict):
            return rec, False

    # Falling out of the loop is *no information about the state*, which is not the
    # same as evidence of life — though the two look identical while the process
    # lives. A worker killed between the O_TRUNC and its write leaves a file that
    # will never parse again, and SIGKILL skips the exit handler that would unlink
    # it, so the corpse stays torn on disk forever. Called torn, that name is held
    # by the absence loop, never counts a miss, and never gets its GONE — the one
    # signal a dead worker cannot send for itself. So resolve it against the pid,
    # which on this path lives only in the filename: the body is unparseable here
    # by definition, so there is no second source to prefer over it.
    try:
        pid = int(os.path.basename(path).split(".")[0])
    except ValueError:
        return None, True  # not a pid-named file; nothing to check it against
    # alive() answers True on PermissionError, so a pid we may not signal is held
    # rather than reported dead. Deliberate: this path wants "provably alive" while
    # the record path wants "not provably dead", and alive() spells only the second.
    # The gap needs pid reuse across a user boundary *and* a permanent tear, so it
    # is named here rather than engineered around — silence beats a false GONE.
    return (None, True) if alive(pid) else (None, False)


# A session id is joined into a filesystem path below, and it comes out of a
# registry record any local process can write. Anything that is not a uuid is
# refused rather than joined, so `../` cannot walk the path anywhere.
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def transcript_path(config_dir, cwd, session_id):
    if not config_dir or not cwd or not session_id:
        return None
    if not isinstance(session_id, str) or not UUID.fullmatch(session_id):
        return None
    esc = "".join(c if c in SAFE else "-" for c in cwd)
    return os.path.join(config_dir, "projects", esc, session_id + ".jsonl")


def tail_records(path, nbytes):
    """(records, whole_file) from the last nbytes of a .jsonl transcript.

    The leading fragment is dropped whenever the read started mid-file, and an
    unparseable line is skipped rather than fatal — a transcript is appended to
    while this reads it, so the last line can be half-written.
    """
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        start = max(0, fh.tell() - nbytes)
        fh.seek(start)
        blob = fh.read()
    lines = blob.decode("utf-8", "replace").split("\n")
    if start:
        lines = lines[1:]
    out = []
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out, start == 0


def final_assistant_text(records):
    """The text of the LAST thing this session said, or None if it said nothing.

    It returns at the first assistant record it meets scanning backwards and
    never walks past it, which is the whole staleness guarantee. Walk further and
    a turn that ended on a tool call — a worker whose last act was `SendMessage`
    and no prose — would be described by whatever it said in some *earlier* turn,
    and a question from ten minutes ago would be reported as a gate that is not
    open. An empty string is therefore a real answer, distinct from None: this
    turn ended without the worker saying anything.

    Sub-agent records are interleaved into the same file, so a session whose last
    act was spawning one would otherwise be described by its sub-agent's closing
    words rather than its own.
    """
    for rec in reversed(records):
        if rec.get("type") != "assistant" or rec.get("isSidechain"):
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict):
            return None
        content = msg.get("content")
        if isinstance(content, str):
            return content
        parts = []
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "text":
                    continue
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    return None


def gate_line(text):
    """The closing line, when it puts something to a human. Else None.

    Only the last non-empty line is ever tested, and the test stops there rather
    than searching upwards. A report body is full of questions it answers itself;
    a gate is the last thing on screen, and that asymmetry is the precision.

    Measured over the corpus pinned above, on 2026-09-07: `QMARK` and `CHOICE`
    together fire on 271 of 5,083 turn-ending lines (5.3%) — real questions put
    to a human ("Want me to push and open a draft PR?", "May I commit?"). Adding
    `REQUEST` brings 66 more, for 337 (6.6%). All 66 were read by hand. Every one
    is a second-person request addressed to the operator, and none is a category
    error — no prose about a sub-agent, nothing backward-looking, no line where
    the subject of "tell me" is a machine.

    A quarter to a third of them are invitations rather than live blocks, and the
    spread is the honest part, because the boundary is a judgement and not a
    measurement. Counting only lines where the worker says outright that it is not
    waiting — "not blocking yet", "I'll keep driving unless", "otherwise I'll
    relay when it lands", "tell me if you want that restored" — gives 19 of 66.
    Including lines merely parked on an event the operator will report gives 24.
    An independent hand-read of the same corpus put it at 14. Any of those is
    several times the "six" this docstring first claimed, and the error ran in the
    direction that flattered the change.

    They ship anyway. Ten candidate guards were built and scored: the best removes
    twelve of them and strands a real gate — a worker holding a PR open on
    "Tell me if you'd rather hold `d3612af` out of #86". Exactly 7 corpus lines
    are both question-mark gates and REQUEST matches, and the guards were caught
    firing inside those too; they survive today only because they happen to carry
    a question mark, which is the luck this predicate exists to stop depending on.
    A handful of extra screen-reads is the cheaper error.
    """
    for raw in reversed(text.split("\n")):
        line = raw.strip().strip("*_`> ").strip()
        if not line:
            continue
        if QMARK.search(line) or CHOICE.search(line) or REQUEST.search(line):
            return line
        return None
    return None


def excerpt(line):
    clean = " ".join("".join(c if c.isprintable() else " " for c in line).split())
    return clean if len(clean) <= EXCERPT else clean[: EXCERPT - 3].rstrip() + "..."


# --- what an ASK may say about its question -----------------------------------
#
# The hint is the worker's own words, about to become a line in somebody else's
# chat, so it is treated as hostile on three counts: terminal control (an escape
# sequence would be replayed into whatever renders the notification), secrets (a
# question quoting a token would publish it to every reader of the stream), and
# size. Escape sequences go first and whole — `isprintable` alone drops the ESC
# and leaves `[31m` behind. Redaction runs BEFORE the trim, because a trim that
# cuts a token in half can leave a prefix too short for any pattern to know.
#
# The patterns are a deny-list and therefore incomplete by construction; what
# makes that acceptable is that the alternative is the line the watcher printed
# before this existed, which said nothing at all. Err toward redacting: a hint
# with `[redacted]` in it still tells a supervisor which question is open.
ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
SECRETS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    # Vendor-prefixed tokens: OpenAI/Anthropic, GitHub, GitLab, Slack, AWS, Google.
    re.compile(r"\b(?:sk|pk|rk)[-_](?:live|test|ant|proj)?[-_]?[A-Za-z0-9_-]{12,}"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{16,})"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    # A JWT: three base64url segments, the first a JSON header.
    re.compile(r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"),
    # Credentials in a URL.
    re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),
]
# `password=hunter2`, `DB_PASSWORD=x`, `Authorization: Bearer abc` — keep the
# label, drop the value, so the hint still says what kind of thing was asked
# about. Three measured leaks shaped this (review of 2026-12-04):
#
# - The label may be an identifier, not a word: `AWS_SECRET_ACCESS_KEY=`,
#   `client_secret=`. `\b` never fires inside one (`_` is a word character), so
#   the anchor is "no letter or digit before" and the label may carry any
#   identifier prefix and suffix around its keyword.
# - The value may carry a scheme: `Authorization: Bearer <tok>` once matched the
#   word `Bearer` as the value and printed the token after it. The scheme is now
#   part of the value.
# - A weak label in prose is not a credential: `the token: refresh or access?`
#   lost the very word that said what was asked. So `token`, `auth` and
#   `session` labels written as prose (`label: value`) keep a value that does
#   not look generated; a strong label, an assignment (`=`), a quoted value or a
#   scheme always redacts. Erring here leaks only a plain dictionary word.
# - The label may be quoted or two words (the final review, same day): a JSON or
#   YAML line — `{"password": "x"}` — and `secret key: x`, `API key: x` all
#   passed verbatim. The label may now close a quote and carry ` key`.
# - The keyword must stand at a token boundary, or `bypass:` and `compass:` read
#   as passwords and lost the very word a supervisor would route on. A boundary
#   is a separator (start, `_`, `-`, space, quote), a camelCase hump
#   (`clientSecret`, `dbPassword`, `authToken`), or an ALL-CAPS identifier, where
#   any keyword counts (`PGPASSWORD=`, `MYSECRET=`). The first boundary rule alone
#   shipped for one commit and leaked all of those; the case rules restore them,
#   and their price — `BYPASS: yes` is redacted — fails safe.
_KEY = (
    r"(?:pass(?:word|wd|phrase)?|secret|token|api(?:[_-]|\s+)?key|"
    r"access(?:[_-]|\s+)?key|private(?:[_-]|\s+)?key|auth(?:orization)?|cookie|"
    r"session(?:[_-]|\s+)?id|credentials?)"
)
_KEY_ANY = re.compile(r"(?i)" + _KEY)
_SEP = "_ \t\"'-"


def _label_keys(label):
    """The credential keywords that stand at a token boundary in `label`."""
    ident = re.sub(r"[^A-Za-z]", "", label.split(":")[0].split("=")[0])
    shouting = bool(ident) and ident.isupper()
    found = []
    for k in _KEY_ANY.finditer(label):
        i, j = k.start(), k.end()
        before = label[i - 1] if i else ""
        after = label[j] if j < len(label) else ""
        starts = (
            not before or before in _SEP or shouting
            or (before.islower() and label[i].isupper())
        )
        ends = (
            not after or after in _SEP or after in ":=" or shouting
            or (after.isupper() and label[j - 1].islower())
        )
        if starts and ends:
            found.append(k.group(0))
    return found


_WEAK = re.compile(r"(?i)token|auth|session")
# `pass` is weak ONLY as the bare prose word (#38, seen live in v0.12.4): `Cases
# pass: app-version-gate 11/11` lost the module name, because "pass" written as
# a word followed by `: ` is a verb far more often than a password label. Its
# value must then look SECRET-shaped (see _secret_shaped), which is stricter than
# `_credential_like`: a hyphenated identifier is ordinary text.
#
# Anything else carrying `pass` stays strong and always redacts, as in v0.12.4:
# an identifier label (`db_pass:`, `DB_PASS:`, `MYSQL_PASS:`, `pass_word:`), a
# label written without the space (`pass:letmein`) or with one before the colon
# (`pass : x`), ALL CAPS (`PASS: x`, which in env and config style is a label,
# not a word), a quoted label, an assignment (`pass=`), and `password`, `passwd`
# and `passphrase` in every form. The first version of this fix weakened the
# keyword wherever it was found and leaked every identifier shape above (review
# of #41, 2026-12-07).
_BARE_PASS = re.compile(r"[Pp]ass:[ \t]+")
SECRET_KV = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"([A-Za-z0-9_-]*?" + _KEY + r"(?:[A-Za-z0-9_]|\s+key\b)*[\"']?\s*([:=])\s*)"
    r"((?:(?:bearer|basic|token)\s+)?(?:\"[^\"]*\"|'[^']*'|[^\s,;]+))"
)
# A bare `Bearer <tok>` / `Basic <b64>` with no label in front. The value must
# look generated, or "who is the bearer of this cert?" loses its noun.
SCHEME = re.compile(r"(?i)(?<![A-Za-z0-9])((?:bearer|basic)\s+)([A-Za-z0-9._~+/=-]+)")


def _credential_like(v):
    v = v.rstrip(".?!)]'\"")
    return len(v) >= 8 and bool(re.search(r"[0-9]|[^A-Za-z]", v))


def _secret_shaped(v):
    """A prose value after a bare `pass:` that should still be redacted: one that
    carries a digit or a symbol beyond word joiners. `hunter2x9`, `p@ss!word`
    redact; `app-version-gate`, `yes`, `11/11` read as the sentence they are --
    the last two by their length, which the password floor below rules out."""
    v = v.rstrip(".?!)]'\"")
    # Four or more digits is a PIN, however short: `pass: 1234` must not leak,
    # while `All pass: 42 tests` keeps its count.
    if re.fullmatch(r"[0-9]{4,}", v):
        return True
    # Letters AND digits together, from four characters up, is a password shape
    # (`Pa55`, `abc1`) however short -- review nit on #41. `11/11` has no letter
    # and `42` is two characters, so a count still reads as the sentence it is.
    # The price, accepted on purpose (secrets first): short IDs and units right
    # after a bare `pass:` redact too -- `KC11`, `120s`, `v1.2`, `3m12s`. A
    # three-character `C07` survives. H9 pins both sides of that line.
    if len(v) >= 4 and re.search(r"[A-Za-z]", v) and re.search(r"[0-9]", v):
        return True
    return len(v) >= 6 and bool(re.search(r"[0-9]|[^A-Za-z_-]", v))


def _kv(m):
    label, sep, value = m.group(1), m.group(2), m.group(3)
    keys = _label_keys(label)
    if not keys:
        return m.group(0)  # `bypass:` -- the keyword is inside another word
    bare_pass = bool(_BARE_PASS.fullmatch(label))
    weak_only = bare_pass or all(_WEAK.match(k) for k in keys)
    if weak_only and sep == ":" and value[:1] not in "\"'":
        shaped = _secret_shaped if bare_pass else _credential_like
        if not re.match(r"(?i)(?:bearer|basic|token)\s", value) and not shaped(value):
            return m.group(0)
    # Sentence punctuation the value swallowed goes back, so the hint still reads
    # as the question it was. A quoted value keeps its own closing quote inside.
    tail = ""
    if value[:1] not in "\"'":
        stripped = value.rstrip("?!.)")
        tail = value[len(stripped):]
    return label + "[redacted]" + tail


def _scheme(m):
    return m.group(1) + "[redacted]" if _credential_like(m.group(2)) else m.group(0)


# Any long unbroken run of token characters that looks generated: upper case,
# lower case AND digits together (base64, most vendor keys), or more hex than a
# git sha holds. `/` IS a token character, because standard base64 — an AWS
# secret key, for one — contains it, and splitting on it left every piece under
# the length floor. A run that starts with `/` is a path, though, and is judged
# segment by segment, so a long file or branch name survives unless it is itself
# generated. A uuid survives too. What this misses — an all-lowercase key with no
# label in front of it — is the deny-list's known gap.
LONG_RUN = re.compile(r"[A-Za-z0-9+/_=-]{32,}")
SEGMENT_RUN = re.compile(r"[A-Za-z0-9+_=-]{32,}")
UUID_RUN = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def _generated(s):
    if UUID_RUN.fullmatch(s):
        return False
    return bool(
        (re.search(r"[A-Z]", s) and re.search(r"[a-z]", s) and re.search(r"[0-9]", s))
        or re.fullmatch(r"[0-9a-fA-F]{41,}", s)
    )


def _long_run(m):
    s = m.group(0)
    if s.startswith("/"):
        return SEGMENT_RUN.sub(lambda n: "[redacted]" if _generated(n.group(0)) else n.group(0), s)
    return "[redacted]" if _generated(s) else s


def redact(text):
    for pat in SECRETS:
        text = pat.sub("[redacted]", text)
    text = SECRET_KV.sub(_kv, text)
    text = SCHEME.sub(_scheme, text)
    return LONG_RUN.sub(_long_run, text)


def safe_hint(text, limit=HINT):
    """Worker-written text, made fit to ride in a notification line. Or None.

    Format characters (zero-width spaces and joiners, bidi marks, a soft hyphen)
    are DELETED, not spaced: pasted into the middle of a token they would split it
    into halves no pattern recognises. Everything else unprintable becomes a
    space. A double quote becomes a single one, because the hint rides inside
    `-- "..."` and an unescaped quote would let a question close it and append
    text that reads as more of the line.
    """
    if not isinstance(text, str):
        return None
    text = ANSI.sub(" ", text)
    text = "".join(
        "" if unicodedata.category(c) == "Cf" else (c if c.isprintable() else " ")
        for c in text
    )
    text = " ".join(redact(text).split()).replace('"', "'")
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def question_hint(inp):
    """The first question of an AskUserQuestion call's input, or None.

    One call can carry several questions as tabs of one dialog — still one ASK,
    so the hint names the first and counts the rest rather than choosing among
    them. Never raises: the input is whatever the worker wrote.
    """
    if not isinstance(inp, dict):
        return None
    qs = inp.get("questions")
    if not isinstance(qs, list):
        return None
    qs = [q for q in qs if isinstance(q, dict) and isinstance(q.get("question"), str)]
    if not qs:
        return None
    more = f" (+{len(qs) - 1} more)" if len(qs) > 1 else ""
    first = safe_hint(qs[0]["question"], HINT - len(more))
    return first + more if first else None


# A tool name is all an ATTN may carry: arguments can hold anything, and a
# permission prompt is exactly where a command with a credential in it appears.
TOOL_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def tool_hint(names):
    names = [n for n in names if isinstance(n, str) and TOOL_NAME.fullmatch(n)]
    if not names:
        return None
    hint = "pending " + ", ".join(dict.fromkeys(names))
    return hint if len(hint) <= TOOL_HINT else hint[: TOOL_HINT - 3] + "..."


def _result_failed(block, rec):
    """Did this tool_result report a failed send? A send to a dead socket is NOT
    `is_error`: it returns `{"success": false, ...}` as ordinary content
    (measured on the incident's transcript, 2026-12-17). A hook deny is
    `is_error`. Either is a send that did not land."""
    if block.get("is_error"):
        return True
    tur = rec.get("toolUseResult")
    if isinstance(tur, dict) and tur.get("success") is False:
        return True
    content = block.get("content")
    if isinstance(content, list):
        content = " ".join(b.get("text", "") for b in content if isinstance(b, dict))
    if isinstance(content, str) and content.lstrip().startswith("{"):
        try:
            return json.loads(content).get("success") is False
        except (ValueError, AttributeError):
            return False
    return False


# A turn the CLI starts by itself rather than for a human or a peer: a background
# task reporting back (`task-notification`, 2,002 of them in 80 recent transcripts
# here) or an automatic continuation. A worker that sent its question, started a
# background agent and went idle is woken by the notification, and the turn that
# ends "Still waiting for your GO?" has delivered nothing of its own -- but the
# question was delivered, one turn earlier. So such a turn is read together with
# the turn it continues (rv-52, should-fix 3).
SELF_STARTED = frozenset({"task-notification", "auto-continuation"})


def turn_sent(records):
    """Did the turn that just ended deliver at least one SendMessage? True, False,
    or None when the transcript window does not show the turn's start.

    The turn is found by `promptId`: only user records carry it, and every tool
    result in a turn carries the id of the prompt that started it (measured on
    CLI 2.1.351). So the scan walks back from the end, keeps every assistant
    record, reads every tool result of the current prompt's id, and stops at that
    prompt itself or at a user record of another id. A turn whose prompt record is
    SELF_STARTED does not stop the walk: the scan carries on into the turn before
    it, and a delivered send anywhere in that span counts. A SendMessage whose
    result is a failure (see _result_failed) does not count; one with no result in
    the window does not either. Sub-agent records are skipped, as in
    final_assistant_text: a sub-agent's send is not the worker's.
    """
    prompt = None
    for rec in reversed(records):
        if rec.get("type") == "user" and not rec.get("isSidechain") and rec.get("promptId"):
            prompt = rec["promptId"]
            break
    if prompt is None:
        return None
    results = {}
    for rec in reversed(records):
        if rec.get("isSidechain"):
            continue
        kind = rec.get("type")
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        content = msg.get("content")
        if kind == "user":
            if not rec.get("promptId"):
                continue
            if prompt is None:
                prompt = rec["promptId"]  # the turn a self-started one continues
            if rec.get("promptId") != prompt:
                return False
            blocks = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"] \
                if isinstance(content, list) else []
            if not blocks:
                # The prompt that started this turn. Nothing earlier counts --
                # unless the CLI started it, in which case keep going.
                if (rec.get("origin") or {}).get("kind") in SELF_STARTED:
                    prompt = None
                    continue
                return False
            for b in blocks:
                results[b.get("tool_use_id")] = _result_failed(b, rec)
        elif kind == "assistant" and isinstance(content, list):
            for b in content:
                if (
                    isinstance(b, dict)
                    and b.get("type") == "tool_use"
                    and b.get("name") == "SendMessage"
                    and results.get(b.get("id")) is False
                ):
                    return True
    return None


def gate_reading(source):
    """(gate excerpt or None, did the turn deliver a SendMessage) for a worker
    whose turn just ended. The second value is None when unknown.

    The pair is what splits GATE from STUCK. A worker whose turn ends on a
    question it ALSO sent to its supervisor has been heard: that is a GATE, and
    the supervisor has the words in chat. A worker whose turn ends on a question
    and sent nothing that landed has been heard by nobody -- the question exists
    only on its screen. Measured 2026-12-15..17, three times: a supervisor
    restarted, its workers' sends failed, and each asked in its own tab; the
    GATE that reported it looked exactly like the routine "PLAN sent, waiting for
    GO" GATE, and a hand filter that dropped those dropped this too.
    """
    path = transcript_path(*source) if source else None
    if not path:
        return None, None
    gate = gate_excerpt(source)
    if gate is None:
        return None, None
    for nbytes in TAIL_BYTES:
        try:
            records, whole = tail_records(path, nbytes)
        except OSError:
            return gate, None
        try:
            sent = turn_sent(records)
        except Exception:
            return gate, None
        if sent is not None or whole:
            return gate, sent
    return gate, None


# Set once, by the guard in gate_excerpt, so its WARN fires on the first failure
# rather than on every transition after it.
_PREDICATE_WARNED = False


def gate_excerpt(source):
    """The GATE line's payload for a worker whose turn just ended, or None.

    None for every failure to read as well as for a genuine ending, and that is
    deliberate: a missing transcript, an unreadable one, a cwd that has moved, a
    file with no assistant record in range all fall back to exactly today's DONE.
    This can add information to a transition; it can never take a DONE away.

    That last sentence is why `gate_line` is called inside a bare `except`. It is
    the one frame here that runs a regex over arbitrary worker prose, and it sits
    on the only path that reads a transcript at all: `main` has no broad handler,
    so an exception raised here does not lose one GATE, it kills the watcher and
    with it every DONE, ASK, ATTN, CLEAR and GONE for every worker in the run.
    A predicate that throws must degrade to today's DONE, not to silence.
    """
    path = transcript_path(*source) if source else None
    if not path:
        return None
    for nbytes in TAIL_BYTES:
        try:
            records, whole = tail_records(path, nbytes)
        except OSError:
            return None
        text = final_assistant_text(records)
        if text is not None:
            try:
                line = gate_line(text)
                return excerpt(line) if line else None
            except Exception as exc:
                # Degrading to DONE is the right failure. Doing it *quietly* is
                # not: a predicate that throws on most prose would turn every
                # gate on this machine back into a completion, indefinitely, and
                # look exactly like a week in which nobody happened to ask
                # anything. So it says so once, through the line this file
                # already reserves for reporting on itself.
                global _PREDICATE_WARNED
                if not _PREDICATE_WARNED:
                    _PREDICATE_WARNED = True
                    out(
                        f"WARN gate predicate raised, GATE degrades to DONE "
                        f"until fixed: {exc!r}"
                    )
                return None
        if whole:
            break  # already read the entire file; a bigger window finds no more
    return None


# --- the same state, a new wait ----------------------------------------------
#
# Everything above compares a worker's state string between two polls, and for a
# blocked worker that is not enough: ask -> ask compares equal whether it is one
# question read twice or a second question raised behind the first. Measured
# 2026-11-30 on CLI 2.1.332 against a probe worker, with the registry sampled at
# 0.2 s beside this watcher at its default 2 s, two different ways:
#
# - The busy leg between two questions is SHORTER THAN A POLL. Answer one
#   AskUserQuestion and let the worker raise the next with nothing in between,
#   and it sits in `busy` for 1.94 s to 2.7 s; answer the first of two parallel
#   calls quickly and it is 0.38 s. Any leg that falls between two reads looks
#   like ask -> ask, and nothing is printed. That is status_mark's half.
# - Or there is NO LEG AT ALL. Two AskUserQuestion calls issued in one message
#   and answered at a human pace are ONE registry wait: `waiting`, one
#   `statusUpdatedAt`, from the first dialog until the second is answered. 2 of
#   2 pairs; the watcher reported 8 of 10 questions, and the two it lost are
#   invisible to any reading of the record. The transcript sees them — each call
#   is its own `tool_use`, and each answer's `tool_result` is written the moment
#   it is given — so the first unanswered call changes exactly when the second
#   dialog replaces the first. That is open_question's half.
#
# Neither replaces the state comparison. They only split one blocked state into
# the separate waits it really was, and each is "no evidence" whenever it cannot
# be read, which is what this watcher assumed before either existed.


def status_mark(rec):
    """The record's `statusUpdatedAt`, or None when it carries no usable one.

    The registry rewrites it on every status write: each new wait the probe
    raised carried a new value, and in 89 of the 90 distinct records sampled on
    2026-11-30 `updatedAt` equalled it — the 90th was the first write of all,
    made before the session had any status, and carried no mark. So inside a
    blocked state a changed mark is a wait that started after the last one this
    watcher reported, even when the state string matches — and an unchanged mark is the same wait, however often it
    is read, which is what keeps a stale wait from being reported twice.

    None for anything that is not a plain number — a record from a CLI that does
    not write the field, or a value this file cannot compare — and None means
    "compare states only". A field the registry does not write must cost nothing.
    """
    v = rec.get("statusUpdatedAt")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v


def open_questions(records, dead=frozenset()):
    """(id of the oldest unanswered AskUserQuestion, every AskUserQuestion id this
    turn in the order asked, every one of them still unanswered, the oldest's
    question_hint or None, the NAMES of every other tool call still unanswered,
    whether any AskUserQuestion this turn already has its answer).

    The last field is what lets main() refuse a registry `input needed` that the
    transcript has already moved past; see STALE_MARGIN_MS.

    The last two are what an ASK or ATTN line may say about the wait; see
    question_hint and tool_hint for what each is allowed to carry.

    The OLDEST, not the newest: parallel calls are shown one at a time in the
    order they were made, so the oldest open call is the dialog on screen, and
    it is the one that changes when an answer lands while the rest wait. The
    full order rides along for new_wait, which needs "the call after this one".

    "This turn": a prompt starts a new turn and drops whatever was asked before
    it — but only a prompt that follows a turn's END, meaning nothing is pending
    or the last thing the session said was not a tool call. A text record that
    lands while calls are still open (a message arriving mid-dialog) is not a
    new turn, and resetting on it would erase the very call on screen. That was
    the first version of this rule, and it lost the second call of a pair.

    The rule cannot also clear a call orphaned by a killed session — it reads
    exactly like a call still open — so `dead` does: the ids the watcher saw
    still unanswered when the worker was idle, which no dialog can be (see
    main). They are dropped as if never made, so an orphan in a continued
    session degrades to no evidence instead of pinning the open id and hiding
    every later question behind it. Rare — across 954 AskUserQuestion calls in
    this machine's transcripts on 2026-12-01 one had no `tool_result`, the last
    record of a session never resumed; interrupts write a result like any
    answer — but pinned is worse than unknown, so it is handled.
    A record marked `isMeta` is context the CLI injected and starts nothing.
    Sub-agent records are skipped for the reason final_assistant_text gives.
    """
    asked = []
    answered = set()
    pending = set()  # every tool call this turn still without a result
    called = {}  # id -> tool name, in call order, this turn
    hints = {}  # AskUserQuestion id -> its question_hint
    last_was_call = False
    for rec in records:
        if rec.get("isSidechain"):
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        kind = rec.get("type")
        if kind == "user":
            blocks = content if isinstance(content, list) else []
            results = [
                b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"
            ]
            if not results:
                if content and not rec.get("isMeta") and (not pending or not last_was_call):
                    asked, answered, pending, called = [], set(), set(), {}
                continue
            for b in results:
                answered.add(b.get("tool_use_id"))
                pending.discard(b.get("tool_use_id"))
        elif kind == "assistant" and isinstance(content, list):
            calls = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
            last_was_call = bool(calls)
            for b in calls:
                if b.get("id") in dead:
                    continue
                if b.get("id") and b.get("id") not in answered:
                    pending.add(b["id"])
                    called[b["id"]] = b.get("name")
                if b.get("name") == "AskUserQuestion" and b.get("id"):
                    asked.append(b["id"])
                    if b["id"] not in hints:
                        hints[b["id"]] = question_hint(b.get("input"))
    still = tuple(q for q in asked if q not in answered)
    tools = tuple(
        n for i, n in called.items() if i in pending and n != "AskUserQuestion"
    )
    oldest = still[0] if still else None
    answered_ask = any(q in answered for q in asked)
    return oldest, tuple(asked), still, hints.get(oldest), tools, answered_ask


# open_question() adds one field to open_questions(): the transcript's mtime in
# epoch milliseconds, or None.
NO_EVIDENCE = (None, (), (), None, (), False, None)

# --- a wait the transcript has already answered (#39) ------------------------
#
# The registry's `input needed` is a claim about the moment it was written, and
# the transcript is the record of what happened since. When the transcript was
# written to well AFTER the registry's wait began, holds no unanswered
# AskUserQuestion, and holds one that was answered this turn, then the question
# that wait was about has its answer and the worker has moved on: an ASK or a
# STILL ASK for it would put an answered question in front of a supervisor.
# Such a worker is counted as working, and its reminder clock is dropped.
#
# Positive evidence only, as everywhere else here. The margin is what keeps the
# opposite race safe: a NEW question's `tool_use` reaches the transcript 12 ms to
# 36 ms BEFORE the registry's `waiting` (39 of 39, 2026-11-30), and it is open,
# so it can never satisfy "nothing unanswered". The case the margin covers is a
# poll landing in the gap where the registry is ahead of the file: nothing is
# written to the transcript in that gap, so its mtime is not 2 s past the mark.
# A record with no `statusUpdatedAt`, or a transcript that cannot be read, is
# no evidence and changes nothing.
STALE_MARGIN_MS = 2000

# transcript path -> ((size, mtime_ns, dead ids), open_questions result). One
# entry per worker ever read, so it stays as small as the run.
_OPEN_CACHE = {}


def open_question(source, dead=frozenset()):
    """open_questions() for a worker's transcript, or NO_EVIDENCE for no
    evidence. `dead` is passed straight through.

    Read on every poll while a worker is in `ask`, and once when it is first
    seen idle — the one place this file reads a transcript outside a turn-end
    transition, bounded by how many
    workers are waiting on a human at once — and skipped outright while the file's
    size and mtime are unchanged, which is the normal state of a waiting worker.

    Every failure is None, including an exception from the parse: like
    gate_excerpt, this runs on worker-written bytes with no handler above it, and
    an escape would kill the watcher and every signal with it. None costs only
    what this function adds.
    """
    try:
        path = transcript_path(*source) if source else None
        if not path:
            return NO_EVIDENCE
        st = os.stat(path)
        key = (st.st_size, st.st_mtime_ns, frozenset(dead))
        hit = _OPEN_CACHE.get(path)
        if hit and hit[0] == key:
            return hit[1]
        records, _ = tail_records(path, TAIL_BYTES[0])
        found = open_questions(records, dead) + (st.st_mtime_ns / 1e6,)
        _OPEN_CACHE[path] = (key, found)
        return found
    except Exception:
        return NO_EVIDENCE


def snapshot(names, paths):
    """(name -> state, torn names, next poll's memo, unknown-value notes, sources,
    marks, name -> raw waitingFor of every blocked worker).

    `paths` maps a registry file to the wanted name last read out of it. It is
    what makes a torn read attributable at all: the file is named for the pid,
    so the name lives *inside* the bytes that failed to parse, and under node
    there are none left to salvage it from.

    It is rebuilt from this poll's glob rather than added to, so a watcher armed
    for hours cannot accumulate an entry for every session file that has ever
    existed on the machine — it holds at most one per wanted, live worker.

    `notes` carries the literal `waitingFor` of any worker blocked on a value
    WAITING_STATES does not list. It is a *fourth* return rather than a richer
    state because the state is what gets compared between polls; see the
    routing below.

    `sources` carries what it takes to find a worker's transcript — its profile,
    its `cwd` and its `sessionId`, all three straight off the record this poll has
    already read. It is collected for every live worker and *used* for none of
    them here: the read happens in main(), once, on the transition, because doing
    it in this loop would open a transcript for every idle worker on every poll.

    `kinds` carries the raw `waitingFor` of every blocked worker, known or not,
    because two ATTN routes differ in what may be said about them: a permission
    prompt sits on a tool call the transcript can name, a session-limit dialog
    sits on nothing, and naming the last tool called would mislead.

    `marks` carries each live worker's `statusUpdatedAt` (see status_mark), beside
    the state for the same reason `notes` is: the state is what compares between
    polls, and folding a timestamp into it would make every poll a change. A torn
    worker gets no mark, so main() keeps the one it had.
    """
    out = {}
    marks = {}
    torn = set()
    fresh = {}
    notes = {}
    sources = {}
    kinds = {}
    for config_dir, d in registry_dirs():
        for path in glob.glob(os.path.join(d, "*.json")):
            rec, was_torn = read_record(path)
            if rec is None:
                # Neither a state nor an absence. Keep the name so the caller can
                # leave its prior state standing, and keep the memo entry with it —
                # dropping it here would strand the name on a second torn poll. A
                # file never yet read has no name to keep, so it is skipped entirely
                # and picked up whole on the next poll. The `in names` re-check is
                # against the *current* ledger: a name dropped from it since the memo
                # was written must not ride a further poll on a stale entry.
                name = paths.get(path)
                if was_torn and name in names:
                    fresh[path] = name
                    torn.add(name)
                continue
            name = rec.get("name")
            if name not in names or not alive(rec.get("pid")):
                continue
            if not is_ours(rec, names[name]):
                continue  # same name, another profile, not our session
            fresh[path] = name
            sources[name] = (config_dir, rec.get("cwd"), rec.get("sessionId"))
            marks[name] = status_mark(rec)
            status = rec.get("status")
            if status == "waiting":
                waiting_for = rec.get("waitingFor") or ""
                kinds[name] = waiting_for
                state = WAITING_STATES.get(waiting_for)
                if state is None:
                    # The same collapse as the `status` tail below, for the same
                    # reason: an unrecognised value must not become a state of
                    # its own, or the transition *out* of it goes unrecognised
                    # and the DONE is lost. `attn` is the honest default — it
                    # claims only "a human is needed", which is true of every
                    # blocked state — and it is where a value with no entry
                    # belongs whether it is new, empty, or missing entirely.
                    #
                    # The literal rides in `notes`, *beside* the state and never
                    # inside it, so two different unknown values still compare
                    # equal poll to poll while the line reporting the first one
                    # still names it. Fold it into the state instead and the
                    # collapse above is undone the moment a second unknown value
                    # exists.
                    state = "attn"
                    notes[name] = waiting_for
                out[name] = state
            elif status == "idle":
                out[name] = "idle"
            else:
                # Everything that is not idle and not waiting means working.
                # Collapse rather than pass through: the registry emits at least
                # `busy` and `shell`, and a value this file has not seen would
                # otherwise become a state of its own, so the -> idle transition
                # out of it would not be recognised and the DONE would be lost.
                out[name] = "busy"
    return out, torn, fresh, notes, sources, marks, kinds


def new_wait(waits, name, state, mark, qid, asked):
    """Is this blocked worker, in the same state as last poll, on a NEW wait?

    Yes when the registry has written its status since the last report (the
    mark moved), or when the question on screen is a different call (the open
    id moved). Each needs both sides known: a missing field is no evidence, never
    a change, so a CLI that writes neither behaves exactly as before.

    In `ask`, the open id outranks the mark when both are known: the same call
    still open is the same question, so a mark that moves under it is the
    registry rewriting one wait, not a second one.

    One exception, `absorb`, and it exists to keep "exactly once" true. A report
    made on the mark alone, while the transcript still showed the previous
    question or nothing, will see the open id appear or move a poll later — the
    same question, arriving late. Live, not insurance: the records' timestamps
    put each `tool_use` 12 ms to 36 ms ahead of the registry's `waiting` (39 of
    39), but the file is not written in timestamp order, and on 2026-11-30 a poll
    landed in the gap.

    What may be absorbed is exactly ONE id: the first call asked after the one
    the last report covered — the question that report was about. If that call
    has already been answered and a later one is open, the later one is a new
    question, however quickly it arrived. Absorbing "whatever id shows up next"
    instead, as the first two versions did, swallowed the second call of a pair
    whenever the first was answered before the transcript caught up (11g cases
    10, A and A2).

    Otherwise this only fills in what the last report lacked, quietly.
    """
    w = waits.setdefault(name, {"mark": None, "qid": None, "absorb": False})
    same_call = state == "ask" and qid is not None and qid == w["qid"]
    mark_moved = (
        mark is not None and w["mark"] is not None and mark != w["mark"] and not same_call
    )
    if w["absorb"] and qid is not None and not mark_moved and qid != w["qid"]:
        prev = w["qid"]
        k = asked.index(prev) + 1 if prev in asked else 0
        late = asked[k] if k < len(asked) else None
        if qid != late:
            return True  # the late call is answered already; this one is new
        w["qid"], w["absorb"] = qid, False
        if w["mark"] is None:
            w["mark"] = mark
        return False
    qid_moved = qid is not None and w["qid"] is not None and qid != w["qid"]
    if mark_moved or qid_moved:
        return True
    if w["mark"] is None and mark is not None:
        w["mark"] = mark
    if w["mark"] is not None and mark is not None and same_call:
        w["mark"] = mark  # the registry rewrote this same wait; follow it
    if w["qid"] is None and qid is not None:
        w["qid"] = qid
    return False


def covered(waits, name, state, mark, qid):
    """Record what the ASK or ATTN just printed for this worker covered."""
    prev = waits.get(name, {}).get("qid")
    # An ASK whose open id is unknown, or is still the id the PREVIOUS report
    # covered, was made on the registry alone; the transcript has not caught up,
    # and the id it moves to next is this same question. See new_wait.
    absorb = state == "ask" and (qid is None or qid == prev)
    waits[name] = {"mark": mark, "qid": qid if qid is not None else prev, "absorb": absorb}


def same_question(waits, name, qid, asked):
    """Is a worker re-entering `ask` after a non-blocked poll still on the
    question the last ASK covered?

    The registry can leave `waiting` for a poll while the dialog stays on screen
    — a status write between the question and its render, or a flicker — and the
    state machine would print a fresh ASK for it every time it came back. That is
    exactly the noise that teaches a supervisor to dismiss an ASK, which is how
    the question this reminder machinery exists for was missed. So: the same open
    call is the same question, and so is the one call new_wait would absorb as a
    late copy of a bare ASK. Only POSITIVE evidence suppresses: an unknown id
    reports, as it did before this existed.
    """
    w = waits.get(name)
    if qid is None or not w:
        return False
    if qid == w["qid"]:
        return True
    # A late copy of the last ASK's question is the one call asked right after
    # the call that ASK covered — and only when that call is KNOWN and still in
    # this turn's list. A bare ASK (no id at all) anchors nothing: after a turn
    # reset the first call of the new turn is a new question, and absorbing it
    # here lost its ASK outright under --remind 0 (review of 2026-12-04). So a
    # bare ASK followed by a flicker reports again, with its hint: one extra line
    # is the price of never vouching for a dialog nobody saw.
    prev = w["qid"]
    if w["absorb"] and prev is not None and prev in asked:
        k = asked.index(prev) + 1
        if k < len(asked) and asked[k] == qid:
            w["qid"], w["absorb"] = qid, False
            return True
    return False


def answer_landed(mark, still, answered_ask, tx_ms, pending=()):
    """Is this `input needed` wait one the transcript shows already answered?

    `pending` is every other tool call still without a result. Any one of them
    blocks the verdict: every `input needed` measured so far is an
    AskUserQuestion, but a future dialog registering the same way (an MCP
    elicitation, say) would sit on a call of its own, and a mid-wait transcript
    write must not be able to hide it behind an earlier answered question.
    """
    if mark is None or tx_ms is None or still or pending or not answered_ask:
        return False
    mark_ms = mark if mark > 1e11 else mark * 1000.0
    # The same plausibility rule wait_age applies: a mark in the future or more
    # than a week old is a skewed clock or a foreign unit, not a fact, and a
    # comparison against it would suppress a real question.
    if not 0 <= time.time() * 1000.0 - mark_ms <= 7 * 86400 * 1000.0:
        return False
    return tx_ms - mark_ms >= STALE_MARGIN_MS


# --------------------------------------------------------------------------
# Worker-side question events (B11, #40).
#
# lib/worker-event.py, run by the plugin's own hooks inside each worker the
# spawn launched with AGENT_TOOLKIT_EVENTS, appends one line per question event
# to <ledger minus .tsv>.events/<sessionId>.jsonl: "pre" as the dialog opens
# (about 10 ms BEFORE the registry's `waiting`), "post" as the answer lands, and
# "start" on every SessionStart. The registry stays the fallback and the only
# source for everything else -- ATTN, DONE, GATE, GONE. What the events add is
# that a question is no longer something a 2 s poll can sample past: an id still
# open at a poll is reported once, whatever the registry said in between, and an
# id that was answered ends that wait even while the registry still says
# `waiting`. (An id opened AND answered between two polls gets no ASK: nobody is
# being waited on any more. Same as before the events.)
EVENT_TAIL = 256 * 1024
# How much later than a "pre" a non-waiting registry write must be to prove the
# dialog closed. The pre precedes its `waiting` by ~10 ms (measured 2026-12-07);
# a second covers that race many times over, and a question interrupted within
# it is still retired by the idle sighting that follows.
EVENT_SETTLE_S = 1.0


def events_dir(ledger):
    """The run's event directory: the ledger path with .tsv replaced, the same
    derivation as the .owner sidecar. Never configured separately, so the launch
    line and the watcher cannot point at two different places."""
    return os.path.splitext(ledger)[0] + ".events"


def read_events(root, sids, cache):
    """{"pre": {id: (t, hint)}, "post": {id: t}, "start": [t...], "seen": bool}
    from this worker's event log(s), or None when the run has no event dir.

    `sids` is every session id the worker is known by -- the registry's (which
    /clear rotates) and the minted one -- and a log under either counts. `cache`
    maps a path to (mtime_ns, size, parsed) so an unchanged log costs one stat
    per poll. A line that does not parse is skipped: the file is appended by a
    hook that can be killed mid-write, and one torn line must not hide the rest.
    """
    if not os.path.isdir(root):
        return None
    ev = {"pre": {}, "post": {}, "start": [], "seen": False, "fail": {}, "sent": 0.0}
    for sid in {s.lower() for s in sids if s}:
        path = os.path.join(root, sid + ".jsonl")
        try:
            st = os.stat(path)
        except OSError:
            continue
        hit = cache.get(path)
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            lines = hit[2]
        else:
            lines = []
            try:
                with open(path, "rb") as fh:
                    if st.st_size > EVENT_TAIL:
                        fh.seek(st.st_size - EVENT_TAIL)
                        fh.readline()
                    raw = fh.read()
            except OSError:
                continue
            for ln in raw.decode("utf-8", "replace").splitlines():
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(r, dict) and isinstance(r.get("t"), (int, float)):
                    lines.append(r)
            cache[path] = (st.st_mtime_ns, st.st_size, lines)
        ev["seen"] = True
        for r in lines:
            kind, tid = r.get("ev"), r.get("id")
            if kind == "start":
                ev["start"].append(r["t"])
            elif kind == "pre" and isinstance(tid, str):
                ev["pre"][tid] = (r["t"], question_hint({"questions": r.get("q")}))
            elif kind == "post" and isinstance(tid, str):
                ev["post"][tid] = r["t"]
            elif kind == "sendfail":
                # Keyed by tool_use_id, so the PreToolUse line and a Post line
                # for the same call are one failure; by time when there is none.
                key = tid if isinstance(tid, str) and tid else "t%r" % r["t"]
                ev["fail"].setdefault(key, (r["t"], r.get("to"), r.get("why")))
            elif kind == "sent":
                ev["sent"] = max(ev["sent"], r["t"])
    return ev


def open_sendfails(ev, floor):
    """{key: (t, to, why)} of failed sends worth a SENDFAIL line: newer than
    `floor` (what this watcher already printed past), and newer than the
    worker's last DELIVERED send -- a worker that failed and then got through
    has recovered, and a re-armed watcher must not replay that. A failure with
    no later delivery is reported by a re-armed watcher whatever its age: the
    incident's failures happened while the supervisor (and so its watcher) was
    down, so a floor at the re-arm would have hidden exactly them."""
    if not ev:
        return {}
    return {k: v for k, v in ev["fail"].items() if v[0] > ev["sent"] and v[0] > floor}


def sendfail_line(name, t, to, why):
    """`SENDFAIL <name> @HH:MM:SS -- <to> (<why>)`. The time is always printed:
    a re-armed watcher reports old failures, and the line must say they are old.
    `to` and `why` are worker-side text, so they go through safe_hint."""
    try:
        when = time.strftime(" @%H:%M:%S", time.localtime(float(t)))
    except Exception:
        when = ""
    target = safe_hint(str(to or ""), TOOL_HINT) or "?"
    reason = safe_hint(str(why or ""), HINT)
    return f"SENDFAIL {name}{when}", f" -- {target}" + (f" ({reason})" if reason else "")


def live_event_asks(ev, floor_t):
    """{id: (t, hint)} of questions the events say are open right now.

    Open means a "pre" with no "post". An interrupted question never gets its
    PostToolUse, so two things retire one without it. `floor_t` is the first:
    the latest moment this watcher has proof no dialog was open -- the worker
    seen idle, or a registry write of a non-waiting status from after the pre
    (see event_floor). The second is a SessionStart after it (a resume, /clear
    or /compact starts the session over).
    """
    if not ev:
        return {}
    last_start = max(ev["start"], default=0)
    return {
        i: v
        for i, v in ev["pre"].items()
        if i not in ev["post"] and v[0] > floor_t and v[0] > last_start
    }


def event_floor(state, mark, prev):
    """Raise a worker's retirement floor from this poll's registry read.

    A registry record in a non-blocked state whose statusUpdatedAt is newer
    than a pre (plus EVENT_SETTLE_S) means that dialog closed, answered or not.
    Reading the mark rather than relying on an idle sighting matters to a
    re-armed watcher, which has seen nothing: without it, a question
    interrupted by Esc before the re-arm was reported as a fresh ASK every
    time (#44 review, P1). Kept as a running maximum, so a later unrelated
    `waiting` cannot bring a retired pre back.
    """
    if state in ("ask", "attn") or mark is None:
        return prev
    mark_s = mark / 1000.0 if mark > 1e11 else float(mark)
    return max(prev, mark_s - EVENT_SETTLE_S)


def attn_cutoff(state, mark, floor):
    """The floor for THIS poll only, while the registry says `attn`.

    An attn wait is a dialog that is not a question, so a pre older than the
    attn mark (minus EVENT_SETTLE_S) is not the dialog on screen; reporting it
    would be the re-arm ghost again, through a first sighting of `attn` (#44
    re-check, R1). Not folded into the running floor: whether the registry can
    read `attn` while a question is genuinely open is unmeasured (step 0 saw a
    permission_prompt Notification ~6 s into one), so the next `ask` read must
    still see that question as open.
    """
    if state != "attn" or mark is None:
        return floor
    mark_s = mark / 1000.0 if mark > 1e11 else float(mark)
    return max(floor, mark_s - EVENT_SETTLE_S)


def event_answered(ev, mark):
    """Did an answer land after this registry wait was written, with nothing
    open since? Then the `waiting` being read is the one that answer ended."""
    if not ev or mark is None or not ev["post"]:
        return False
    mark_s = mark / 1000.0 if mark > 1e11 else float(mark)
    return max(ev["post"].values()) > mark_s


def age_text(seconds):
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


def wait_age(mark):
    """How long ago the registry says this wait began, from its statusUpdatedAt
    (epoch ms; seconds accepted), or 0 when that cannot be trusted.

    Read once, when the wait is first reported, and from then on the age runs on
    the monotonic clock — so a wall-clock jump mid-wait shifts nothing, and only
    the starting offset is exposed to it. A mark in the future or more than a week
    old is a skewed clock or a foreign unit, not a fact, and counts as 0: an age
    that is too young costs nothing, an absurd one costs the line its credibility.
    """
    if mark is None:
        return 0.0
    started = mark / 1000.0 if mark > 1e11 else float(mark)
    age = time.time() - started
    return age if 0 <= age <= 7 * 86400 else 0.0


def parse_args(argv):
    """The parsed command line as a dict, or exit with USAGE.

    The two positionals keep their old meaning and position, so every armed
    Monitor command stays valid. Flags may sit anywhere after the script name,
    in either `--flag value` or `--flag=value` spelling. Keys: ledger, poll,
    remind, remind_max, exclude (a set of names), sweep (0 = off),
    only_blocking (bool), expire (seconds, 0 = never), stamp (bool).
    """
    pos = []
    opts = {"--remind": REMIND, "--remind-max": REMIND_MAX, "--sweep": 0.0, "--for": 0.0}
    exclude = set()
    only_blocking = False
    stamp = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            key, eq, val = a.partition("=")
            if key in ("--only-blocking", "--stamp"):
                if eq:
                    sys.exit(USAGE)  # a switch takes no value
                if key == "--stamp":
                    stamp = True
                else:
                    only_blocking = True
                i += 1
                continue
            if key not in opts and key != "--exclude":
                sys.exit(USAGE)
            if not eq:
                i += 1
                if i >= len(argv):
                    sys.exit(USAGE)
                val = argv[i]
            if key == "--exclude":
                # A value that looks like a flag is a flag whose name went
                # missing: `--exclude --sweep 600` would otherwise exclude a
                # worker called `--sweep`, read 600 as the poll interval and
                # switch the sweep off, all without a word.
                if val.startswith("-"):
                    sys.exit(USAGE)
                names = [n.strip() for n in val.split(",") if n.strip()]
                if not names:
                    sys.exit(USAGE)
                exclude.update(names)
            else:
                try:
                    opts[key] = float(val)
                except ValueError:
                    sys.exit(USAGE)
        else:
            pos.append(a)
        i += 1
    if not 1 <= len(pos) <= 2:
        sys.exit(USAGE)
    # Parsed here, not at import: as a module-level `float(sys.argv[2])` this
    # ran sixty lines before the check above could reject it, so the usage
    # message was unreachable and a bad interval was a ValueError traceback in
    # the supervisor's notification stream instead. Non-positive is rejected for
    # the same reason — it reaches time.sleep and dies there.
    poll = 2.0
    if len(pos) > 1:
        try:
            poll = float(pos[1])
        except ValueError:
            sys.exit(USAGE)
        if not 0 < poll < 86400:  # excludes nan and inf, which sleep rejects
            sys.exit(USAGE)
    remind, remind_max = opts["--remind"], opts["--remind-max"]
    # 0 is the one way to turn reminders off, and it has to be said explicitly.
    if not 0 <= remind < 86400 or not 0 < remind_max < 7 * 86400:
        sys.exit(USAGE)
    # 0 means off for both, and they are bounded like everything else: a sweep
    # or an expiry that cannot be reached is a typo, not a choice.
    sweep, expire = opts["--sweep"], opts["--for"]
    if not 0 <= sweep < 86400 or not 0 <= expire < 7 * 86400:
        sys.exit(USAGE)
    return {
        "ledger": pos[0], "poll": poll, "remind": remind,
        "remind_max": max(remind, remind_max), "exclude": exclude,
        "sweep": sweep, "only_blocking": only_blocking, "expire": expire,
        "stamp": stamp,
    }


_STAMP = False


def stamp(asked):
    """` @HH:MM:SS` under --stamp, else nothing: the local time the question was
    ASKED (epoch seconds), not the time the line is printed. Every STILL ASK for
    one question carries the same stamp, so a reader gets the delivery lag as
    arrival minus stamp minus the line's age, and a re-armed watcher's ASK for a
    question open twenty minutes says so instead of passing as fresh.

    No stamp at all when the time is unknown (None) or untrustworthy: outside the
    week window wait_age uses, or anything time.localtime rejects. A hook event's
    `t` is data from another process; one out-of-range value (1e30) used to raise
    here, outside emit's net, and kill the watcher -- and since that event never
    retires, every re-arm died the same way (#49 review). The line still prints."""
    if not _STAMP or asked is None:
        return ""
    try:
        age = time.time() - float(asked)
        if not -5 <= age <= 7 * 86400:  # a few seconds ahead is clock jitter, not a fact
            return ""
        return time.strftime(" @%H:%M:%S", time.localtime(float(asked)))
    except Exception:
        return ""


def asked_at(qid, ev_open, mark):
    """When the question behind this wait was asked, in epoch seconds, or None when
    nothing says: the hook's own `t` for that call when the events saw it (exact,
    about 10 ms before the registry's `waiting`), else the registry's
    statusUpdatedAt. Never "now", which would pass for a fact. There is no
    "oldest open event" fallback: an interrupted question's pre that has not been
    retired yet would date a new question by the old one (#49 review)."""
    if qid is not None and qid in ev_open:
        return ev_open[qid][0]
    age = wait_age(mark)
    return time.time() - age if age > 0 else None


def reminder_asked(qid, ev_open, mark, printed):
    """The asked time a wait's reminders repeat. When the events printed this
    wait's ASK before the transcript showed the call (qid unknown), that ASK's
    own stamp, still open: re-deriving it from the registry's mark, written about
    10 ms after the hook, can land a second later than the ASK (#49 review)."""
    if qid is None and printed and printed[0] in ev_open:
        return printed[1]
    return asked_at(qid, ev_open, mark)


def emit(line, suffix):
    """Print a line and its worker-derived suffix — or, if the suffix cannot be
    printed, the line alone. The same net GATE has: a hint may add to a line,
    never cost one."""
    try:
        out(line + suffix)
    except Exception:
        out(line)


def main():
    # Monitor closes the pipe when it stops reading, and CPython turns that into
    # a BrokenPipeError plus an "Exception ignored in: <stdout>" dump at
    # interpreter shutdown. Nothing is lost — the watcher was being torn down
    # anyway — but the tail of a Monitor ends on what reads as a crash. Dying
    # from SIGPIPE like any other filter says the same thing silently.
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)

    # Every line this file prints can carry text it did not write — a GATE
    # excerpt is the worker's own prose, an ATTN carries a registry value, a WARN
    # carries a path — and on a stdout that cannot encode it, `print` raises.
    # There is no handler above the poll loop, so that is not a mangled line, it
    # is a dead watcher, and a dead watcher is indistinguishable from a healthy
    # quiet one: there is no mid-run liveness check. Reproduced with
    # PYTHONIOENCODING=ascii and a real GATE excerpt carrying an em-dash —
    # UnicodeEncodeError at the GATE print, rc=1, and every later transition for
    # every worker lost. A replacement character costs a supervisor nothing.
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, OSError):
        pass  # a stdout that is not a reconfigurable text stream

    args = parse_args(sys.argv[1:])
    ledger, poll = args["ledger"], args["poll"]
    remind, remind_max = args["remind"], args["remind_max"]
    exclude, sweep, expire = args["exclude"], args["sweep"], args["expire"]
    global _ONLY_BLOCKING, _STAMP
    _ONLY_BLOCKING = args["only_blocking"]
    _STAMP = args["stamp"]

    # --- the watcher's own end ------------------------------------------------
    # Measured 2026-12-05 (#40): a Monitor ran this for its full 30 minutes and
    # its output file held only `[killed]` -- nothing said the watch had ended,
    # so a question raised after it went unseen until a manual sweep. A Monitor
    # kills with SIGTERM, so say so on the way out; and --for lets the watcher
    # end itself first, a little under the Monitor's own timeout, where the line
    # is certain to be read. Either way the last line is an EXPIRE, never
    # silence. Not filtered by --only-blocking: re-arming IS the action.
    armed = time.monotonic()

    def watched_text():
        return f"{len(seen_ever)} worker(s) seen"

    def on_term(signum, frame):
        # os.write, not print: a SIGTERM that lands while the main thread is
        # inside print would make this a reentrant buffered write, which raises
        # and loses the line. Flush what is buffered first, best effort, so the
        # EXPIRE line still comes last.
        try:
            try:
                sys.stdout.flush()
            except Exception:
                pass
            line = (
                f"EXPIRE watcher killed after {age_text(time.monotonic() - armed)}, "
                f"{watched_text()}; re-arm\n"
            )
            os.write(sys.stdout.fileno(), line.encode("utf-8", "replace"))
        finally:
            os._exit(0)

    seen_ever = set()  # before the handler, which reads it
    signal.signal(signal.SIGTERM, on_term)
    next_sweep = time.monotonic() + sweep if sweep else None

    seen = {}
    # name -> the reminder clock of the wait its last ASK/ATTN reported:
    # {"state", "start", "next", "step"}, all monotonic. Kept through a `busy`
    # poll — a flicker that returns to the same question must not restart it —
    # and dropped on idle and GONE, the two states that end every wait. Kept even
    # with --remind 0, because same-question suppression reads its "state".
    reminders = {}
    # name -> what the last ASK/ATTN for it covered: {"mark", "qid", "absorb"}.
    # Kept across non-blocked states on purpose — `qid` is compared against the
    # NEXT question to tell a stale transcript from a new call.
    waits = {}
    # name -> AskUserQuestion ids found unanswered while that worker was idle.
    # Kept through GONE on purpose: a session resumed under the same name
    # continues the same transcript, orphan and all, and ids never repeat.
    dead_asks = {}
    # Worker-side events (see read_events). `ev_said` holds the question ids
    # each worker already has an ASK for, from either source, so the registry's
    # later `waiting` for the same call is silent. `ev_idle` is each worker's
    # retirement floor (wall time): the last idle sighting, or a non-waiting
    # registry write newer than a pre (event_floor). A pre older than it is dead.
    ev_root = events_dir(ledger)
    ev_cache, ev_said, ev_idle = {}, {}, {}
    # name -> (id, t) of the last ASK the events printed, so the reminder for that
    # wait repeats the stamp the ASK carried (see the reminders block).
    ev_asked = {}
    # name -> sendfail keys already printed (see open_sendfails).
    fail_said = {}
    # name -> the clock of a worker STUCK on a question nobody was sent:
    # {"start", "next", "step", "suffix"}. Dropped the moment it is not idle.
    stuck = {}
    warned_hookless = False
    misses = {}
    paths = {}  # registry file -> its name, so a torn read is still attributable
    # A watcher that matches nothing *would* print nothing forever, which is
    # exactly what a healthy watcher with busy workers looks like — that is the
    # problem this clock exists to solve, not the behaviour still in effect. It
    # is reachable today: the ledger path is keyed by the caller's slot (a cmux
    # surface, a herdr pane), which outlives any one `claude`, so a restarted
    # session inherits the old rows.
    # Say it once. None once anything has matched, which also makes the warning
    # one-shot without a second flag.
    deaf_since = time.monotonic()

    while True:
        if expire and time.monotonic() - armed >= expire:
            print(
                f"EXPIRE watcher stopped after {age_text(time.monotonic() - armed)} "
                f"(--for), {watched_text()}; re-arm",
                flush=True,
            )
            return
        names = wanted(ledger)
        excluded = 0
        if names and exclude:
            # Dropped before anything reads them, so an excluded row is exactly a
            # row that is not in the ledger: no lines, no state, and no credit
            # toward "something matched" -- a watcher whose every row is excluded
            # is deaf, and says so like any other.
            kept = {n: v for n, v in names.items() if n not in exclude}
            excluded = len(names) - len(kept)
            names = kept
        if names:
            now, torn, paths, notes, sources, marks, kinds = snapshot(names, paths)
        else:
            now, torn, notes, sources, marks, kinds = {}, set(), {}, {}, {}, {}

        if now or torn:
            deaf_since = None
        elif deaf_since is not None and time.monotonic() - deaf_since >= WARN_AFTER:
            if names is None:
                out(f"WARN ledger unreadable, watching nothing: {ledger}")
            elif not names and excluded:
                out(f"WARN all {excluded} row(s) excluded, watching nothing: {ledger}")
            elif not names:
                # Zero rows is its own case: "none match" reads as a mismatch,
                # and there is nothing here to mismatch.
                out(f"WARN ledger is empty, watching nothing: {ledger}")
            else:
                out(
                    f"WARN ledger has {len(names)} row(s), none match a live "
                    f"session name: {ledger}"
                )
            deaf_since = None

        seen_ever.update(now)
        sweep_due = next_sweep is not None and time.monotonic() >= next_sweep
        if sweep_due:
            next_sweep = time.monotonic() + sweep
        for name, state in now.items():
            misses.pop(name, None)
            was = seen.get(name)
            mark = marks.get(name)
            if state == "idle" and was != "idle":
                # Idle means no dialog is open, so any AskUserQuestion still
                # unanswered now is an orphan (a killed turn, a crash) and can
                # never be the question on screen. Record it once per entry
                # into idle; open_questions drops it from then on.
                dead = dead_asks.setdefault(name, set())
                dead.update(open_question(sources.get(name), dead)[2])
            if state == "idle":
                reminders.pop(name, None)  # idle ends every wait
                ev_idle[name] = time.time()
            ev_idle[name] = event_floor(state, mark, ev_idle.get(name, 0.0))
            src = sources.get(name) or (None, None, None)
            ev = read_events(ev_root, (src[2], names.get(name, ("",))[0]), ev_cache)
            ev_open = live_event_asks(ev, attn_cutoff(state, mark, ev_idle.get(name, 0.0)))
            # A send the worker could not deliver. Reported whatever the worker's
            # state, because a worker that cannot reach its supervisor is the
            # one thing it cannot report about itself.
            fsaid = fail_said.setdefault(name, set())
            for key, (ft, fto, fwhy) in sorted(open_sendfails(ev, 0.0).items(), key=lambda kv: kv[1][0]):
                if key not in fsaid:
                    fsaid.add(key)
                    emit(*sendfail_line(name, ft, fto, fwhy))
            if state != "idle":
                stuck.pop(name, None)  # it is working again: someone answered
            said = ev_said.setdefault(name, set())
            fresh_ids = [i for i in sorted(ev_open, key=lambda i: ev_open[i][0]) if i not in said]
            if fresh_ids and state != "idle":
                # A question the hooks saw open that has no ASK yet: report it
                # now, whatever the registry says this poll. That is the line a
                # poll could sample past (#40). One per id, never again.
                said.update(fresh_ids)
                h = ev_open[fresh_ids[0]][1]
                ev_asked[name] = (fresh_ids[0], ev_open[fresh_ids[0]][0])
                emit(f"ASK  {name}{stamp(ev_open[fresh_ids[0]][0])}", f' -- "{h}"' if h else "")
            qid, asked, hint, tools = None, (), None, ()
            if state == "ask":
                qid, asked, still, hint, pending, answered_ask, tx_ms = open_question(
                    sources.get(name), dead_asks.get(name, ())
                )
                if answer_landed(mark, still, answered_ask, tx_ms, pending) or (
                    not ev_open and not still and not pending and event_answered(ev, mark)
                ):
                    # The transcript moved on past an answered question; see
                    # STALE_MARGIN_MS. Or the hooks saw the answer land after
                    # this wait was written, with nothing open since. No ASK, no
                    # STILL ASK, no clock.
                    state = "busy"
                    reminders.pop(name, None)
            elif state == "attn" and kinds.get(name) == "permission prompt":
                tools = open_question(sources.get(name), dead_asks.get(name, ()))[4]
            # What the line may say about the wait, beyond its name. ASK: the
            # question. ATTN: an unrecognised `waitingFor` is reported as itself
            # — the state was collapsed to keep DONE working, so this line is the
            # only place a new registry value can surface — and otherwise, on a
            # permission prompt only, the NAMES of the tools still pending.
            if state == "ask":
                suffix = f' -- "{hint}"' if hint else ""
            elif state == "attn" and name in notes:
                suffix = f" -- unrecognised waitingFor {notes[name]!r}"
            elif state == "attn":
                th = tool_hint(tools)
                suffix = f" -- {th}" if th else ""
            else:
                suffix = ""
            tick = time.monotonic()
            if sweep_due and state in ("ask", "attn"):
                # Read off this poll's registry, not off the transition history:
                # a wait whose ASK was lost, filtered, or printed into a Monitor
                # that has since died is listed here all the same.
                r = reminders.get(name)
                if r and r.get("state") != state:
                    r = None  # a clock left by the other kind of wait
                started = r["start"] if r else tick - wait_age(mark)
                emit(f"SWEEP {name} {state} {age_text(tick - started)}", suffix)
            if state == "idle" and name in stuck:
                st = stuck[name]
                if sweep_due:
                    emit(f"SWEEP {name} stuck {age_text(tick - st['start'])}", st["suffix"])
                if remind and tick >= st["next"]:
                    emit(f"STILL STUCK {name} {age_text(tick - st['start'])}", st["suffix"])
                    st["step"] = min(st["step"] * 2, remind_max)
                    st["next"] = tick + st["step"]
            if state == "idle" and was is None:
                # First sight of an idle worker is silent -- except one stuck on a
                # question nobody was sent. A re-armed watcher (and the incident's
                # supervisor had just restarted, so its watcher was a re-armed one)
                # must report that, or it is lost for good.
                gate, sent = gate_reading(sources.get(name))
                if gate and sent is not True:
                    stuck[name] = {"start": tick - wait_age(mark), "next": tick + remind,
                                   "step": remind, "suffix": f' -- "{gate}"'}
                    emit(f"STUCK {name}", stuck[name]["suffix"])
            if was == state:
                blocked = state in ("ask", "attn")
                if not blocked:
                    continue
                if not new_wait(waits, name, state, mark, qid, asked):
                    r = reminders.get(name)
                    if remind and r and tick >= r["next"]:
                        tag = "ASK " if state == "ask" else "ATTN"
                        age = age_text(tick - r["start"])
                        emit(f"STILL {tag} {name} {age}{stamp(r['asked']) if state == 'ask' else ''}", suffix)
                        r["step"] = min(r["step"] * 2, remind_max)
                        r["next"] = tick + r["step"]
                    continue
                was = None  # a new wait: report it exactly like a first sighting
            elif (
                state == "ask"
                and was == "busy"
                and reminders.get(name, {}).get("state") == "ask"
                and same_question(waits, name, qid, asked)
            ):
                # The registry flickered out of `waiting` and back while the
                # same dialog stayed open. Not a new question: no ASK, and the
                # reminder clock runs on from where it was.
                seen[name] = state
                continue
            # A worker already blocked when first seen still needs a human, so
            # report it. A worker merely busy or idle at that point does not.
            if state == "ask":
                if qid is not None and qid in said or qid is None and ev_open and set(ev_open) <= said:
                    pass  # the events already reported this call; bookkeeping only
                else:
                    emit(f"ASK  {name}{stamp(asked_at(qid, ev_open, mark))}", suffix)
                    if qid is not None:
                        said.add(qid)
                    if (
                        ev is not None
                        and not warned_hookless
                        and (qid is None and not ev["seen"] or qid is not None and qid not in ev["pre"])
                    ):
                        # The run opted into events (its directory exists) and
                        # this question reached us from the registry alone. Said
                        # once: the fallback is working, but every ASK for this
                        # worker is back to poll-sampled.
                        warned_hookless = True
                        out(
                            f"WARN ASK {name} came from the registry with no hook "
                            f"event -- worker hooks inactive (plugin disabled, or launched "
                            f"without AGENT_TOOLKIT_EVENTS); questions are poll-sampled"
                        )
            elif state == "attn":
                emit(f"ATTN {name}", suffix)
            elif state == "idle" and was == "busy":
                # One transition, two renderings. The registry says only that a
                # turn ended; the transcript says whether the worker ended it by
                # asking a human something, which is the case a bare DONE has
                # been reporting as a completion. GATE is that DONE with the
                # question attached, never a second line about the same event —
                # so a supervisor that sees GATE has been told the turn ended
                # too, and a wrong reading costs it no transition. What a wrong
                # reading does cost is spent in aggregate: enough false GATEs and
                # the line stops discriminating at all. That is why the
                # predicates are graded on their false-positive rate rather than
                # on the price of any single line.
                gate, sent = gate_reading(sources.get(name))
                if gate and sent is not True:
                    # STUCK: the same turn end, but nothing the worker sent this
                    # turn landed -- the question is on its screen and nowhere
                    # else. Sticky, unlike GATE: STILL STUCK on the reminder
                    # clock and `SWEEP <name> stuck` until the worker works again.
                    # Unknown (`sent is None`) counts as not sent: the failure to
                    # be loud about is the one that hides a question.
                    stuck[name] = {"start": tick, "next": tick + remind, "step": remind,
                                   "suffix": f' -- "{gate}"'}
                    emit(f"STUCK {name}", stuck[name]["suffix"])
                elif gate:
                    # The last-resort net under the reconfigure above. "It can
                    # never take a DONE away" is a claim about this line, so it
                    # is enforced on this line: whatever stops the excerpt from
                    # reaching stdout, the transition is still reported.
                    try:
                        out(f'GATE {name} -- "{gate}"')
                    except Exception:
                        out(f"DONE {name}")
                else:
                    out(f"DONE {name}")
            elif state == "idle" and was in ("ask", "attn"):
                # Unblocked with no working state in between, so no turn ran.
                # A terminal UI overlay opening and closing over an already-idle
                # worker lands here, and so does a held peer message that was
                # denied. Reporting DONE for either would hand a supervisor a
                # completion for a worker that did nothing, which is worse than
                # saying less: DONE is the one line it is told to trust as an
                # ending. Observed 2026-08-09 as a spurious ATTN->DONE pair.
                out(f"CLEAR {name}")
            if state in ("ask", "attn"):
                # Every path that reaches here in a blocked state has just
                # printed its ASK or ATTN, so this is what that line covered.
                covered(waits, name, state, mark, qid)
                reminders[name] = {
                    "state": state,
                    "start": tick - wait_age(mark),
                    "asked": reminder_asked(qid, ev_open, mark, ev_asked.get(name)),
                    "next": tick + remind,
                    "step": remind,
                }
            seen[name] = state

        for name in [n for n in seen if n not in now]:
            # Only ever for a worker seen alive at least once, so a name in the
            # ledger before its `claude` has registered is not reported dead.
            if name in torn:
                # Its file is right there, it just could not be parsed this
                # tick, which says nothing about the worker. Hold the last known
                # state and say nothing. The state is what matters: dropping the
                # name here would `del seen[name]` below, and the sighting after
                # that would count as a *first* sighting — first sight of idle
                # is silent by design, so a worker that finished during the gap
                # would lose its DONE and never get another. That is the one
                # line a supervisor is told to treat as an ending, for the one
                # worker that cannot report itself. And the transitions this
                # window can eat are exactly the ones worth keeping: a torn read
                # only happens on a *shortening* write, so busy->idle (same
                # length) is safe, but shell->idle is a DONE and waiting->idle
                # is a CLEAR, and both shrink.
                # `continue` also leaves any pending miss count standing rather
                # than resetting it. Holding and resetting are indistinguishable
                # in practice — nothing writes a dead session's file, so a worker
                # cannot tear repeatedly on its way out — and the torn hazard that
                # is actually reachable is the *permanent* tear, which read_record
                # now resolves to an absence rather than leaving to this loop.
                continue
            # Two consecutive absences, not one. Insurance rather than a fix for
            # something observed — 8.8 M reads produced no transient absence,
            # and no code path makes one — so it costs a real death one poll
            # (~2 s) of latency to cover a glob/stat race nobody has measured.
            # Cheap in the right direction: a GONE worker is already dead and
            # nothing races on it. Strictly consecutive, reset on every sighting
            # above, because a cumulative count would eventually reach 2 on a
            # name that merely missed twice over a long run and kill it.
            misses[name] = misses.get(name, 0) + 1
            if misses[name] < 2:
                continue
            out(f"GONE {name}")
            del seen[name]
            waits.pop(name, None)
            reminders.pop(name, None)
            stuck.pop(name, None)
            del misses[name]

        # Never sleep past --for: with a long poll the EXPIRE line would land
        # after the Monitor's own timeout, where nobody reads it.
        time.sleep(min(poll, max(0.0, expire - (time.monotonic() - armed))) if expire else poll)


if __name__ == "__main__":
    main()
