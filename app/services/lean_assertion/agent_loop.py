"""An observing agent: it decides what to do next, the host decides what the evidence is.

Why this exists
---------------
The fixed pipeline writes one script, runs it blind, and hands the transcript to a judge. Three
measured failures share that shape: a controller latched the wrong key for 7,170 frames, a run
reached a terminal phase and kept pressing for the rest of its budget, and a screenshot plan
guessed the wrong frame. In all three the planner never saw what its own run did.

This module closes that loop -- but only the search half of it. The agent may decide the next
action; it may NOT decide what counts as evidence. Every observation is recorded by the host in a
ledger, and the agent's answer is accepted only if it cites ledger entries that exist AND whose
frames carry the evidence kind the atom demands. That split is the whole point: an agent that
"looks at the screen" is a narrative, while an agent that cites a host-recorded frame is evidence.

The primitives it may use, and nothing else:
    step(n)              advance n frames under the stepped clock
    keys(list, frames)   hold these keys for frames frames, then release
    screenshot(label)    capture a PNG; the host stores it and returns the ledger id
    read(fields)         read exported state; the host records the values it returned

Every call returns a ledger id. A citation that does not resolve, or whose frame does not satisfy
the atom's required evidence kinds, is refused -- see `check_citations`.
"""
from __future__ import annotations

from app.services.lean_assertion import parse_model_json
import json
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

# What the host accepts as evidence, per kind. An atom declares one or more kinds; a citation is
# only usable for a kind the ledger entry actually carries.
LEDGER_KIND = {"state": "read", "event": "read", "image": "screenshot",
               "geometry": "read", "video": "screenshot", "audio": "screenshot"}


@dataclass
class Entry:
    """One host-recorded observation. `frame` is game time, not wall time.

    ``sha256`` fixes the evidence: it hashes the recorded values, or the bytes of the image file,
    so a citation points at content rather than at a path that could later change. ``verify()``
    re-hashes and reports a mismatch, which is what makes "the agent cited frame N" checkable
    after the fact instead of merely asserted.
    """
    id: str
    kind: str            # "read" | "screenshot" | "action"
    frame: int
    payload: dict | str  # values for a read, path for a screenshot, description for an action
    sha256: str = ""
    ts: float = field(default_factory=time.time)

    def verify(self) -> bool:
        """Does the recorded content still hash to what was recorded?"""
        return bool(self.sha256) and self.sha256 == _digest(self.kind, self.payload)

    def public(self) -> dict:
        """What the agent is told about its own action -- no hidden state."""
        return {"id": self.id, "kind": self.kind, "frame": self.frame, "sha256": self.sha256,
                **({"path": self.payload} if self.kind == "screenshot" else
                   {"values": self.payload} if self.kind == "read" else
                   {"did": self.payload})}


def _digest(kind: str, payload) -> str:
    """A content hash for one ledger entry: file bytes for an image, canonical JSON otherwise."""
    import hashlib

    if kind == "screenshot":
        path = Path(payload if isinstance(payload, str) else (payload or {}).get("path", ""))
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return ""
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                     default=str).encode()).hexdigest()

class Ledger:
    """Append-only record of what the host observed, and the only thing a verdict may cite."""

    def __init__(self):
        self.entries: list[Entry] = []

    def add(self, kind: str, frame: int, payload) -> Entry:
        entry = Entry(id=f"L{len(self.entries) + 1}", kind=kind, frame=frame, payload=payload,
                      sha256=_digest(kind, payload))
        self.entries.append(entry)
        return entry

    def get(self, entry_id: str) -> Entry | None:
        for entry in self.entries:
            if entry.id == entry_id:
                return entry
        return None

    def to_json(self) -> dict:
        return {"entries": [asdict(e) for e in self.entries]}


def required_evidence_routes(atom: dict) -> list[set[str]]:
    """The evidence this atom demands, read from its FROZEN contract, as complete routes.

    Returns a list of routes, where satisfying ANY route is enough and every kind inside the
    chosen route must be present. An atom declaring {state, image} with no alternatives therefore
    yields [{state, image}]: a state reading alone is not enough, which is the same rule the
    fixed pipeline enforces and the same hole this function exists to close.

    Reading the contract rather than taking a caller-supplied list matters: passing
    required_kinds=["state"] by hand let the experiment answer a state+image atom with a state
    read, reproducing exactly the false-PASS shape fixed in recovery.merge() earlier.
    """
    contract = atom.get("contract") or {}
    common = {LEDGER_KIND.get(_kind(e), _kind(e))
              for e in (contract.get("evidence") or []) if _kind(e)}
    alternatives = contract.get("evidence_any_of") or []
    if not alternatives:
        return [common] if common else []
    routes = []
    for route in alternatives:
        kinds = {LEDGER_KIND.get(_kind(e), _kind(e)) for e in (route or []) if _kind(e)}
        if kinds:
            routes.append(kinds | common)
    return routes or ([common] if common else [])


def _kind(entry):
    if isinstance(entry, dict):
        return entry.get("kind")
    return entry if isinstance(entry, str) else None


def check_citations(ledger: Ledger, cites, atom: dict | None = None,
                    required_kinds=None) -> dict:
    """Is this answer supported by host-recorded evidence the atom actually demands?

    Mechanical on purpose: no model is asked whether the citation supports the claim. The claim's
    CONTENT still needs a judge; this only establishes that there is something real to judge, of
    the right kind, at a recorded moment.

    The atom's own contract decides what "the right kind" means. A citation set must cover one
    complete route -- every kind in it, not merely one of them -- and every cited entry must still
    hash to the content recorded at the time.
    """
    if not isinstance(cites, list) or not cites:
        return {"ok": False, "why": "no citations: an answer without a ledger entry is a narrative"}
    resolved, tampered = [], []
    for raw in cites:
        entry_id = raw.get("id") if isinstance(raw, dict) else raw
        entry = ledger.get(str(entry_id))
        if entry is None:
            return {"ok": False, "why": f"citation {entry_id!r} does not exist in the ledger"}
        if not entry.verify():
            tampered.append(entry.id)
        resolved.append(entry)
    if tampered:
        return {"ok": False, "why": f"cited evidence changed after it was recorded: {tampered}"}
    routes = required_evidence_routes(atom) if atom is not None else (
        [{LEDGER_KIND.get(k, k) for k in (required_kinds or [])}] if required_kinds else [])
    if not routes:
        # Nothing is declared, so nothing specific can be demanded -- but an ACTION entry is still
        # not evidence: "I pressed a key" says nothing about the game. At least one observation
        # (a read or a screenshot) must be cited even for an undeclared atom.
        have_observation = {entry.kind for entry in resolved} & {"read", "screenshot"}
        if not have_observation:
            return {"ok": False, "why": "cited only actions; an action is not an observation"}
        return {"ok": True, "why": "no evidence kind declared; an observation was cited"}
    have = {entry.kind for entry in resolved}
    if any(route <= have for route in routes):
        return {"ok": True, "why": f"cited {sorted(have)} covering {sorted(routes[0])}"}
    return {"ok": False,
            "why": f"cited {sorted(have)} but the atom requires a complete route of "
                   + " or ".join(str(sorted(r)) for r in routes)}


AGENT_SYSTEM_PROMPT = """You drive a browser game to reach a target state, then answer whether a
specific condition holds there. You act in small steps and SEE the result of every step.

You have exactly four tools. Each returns a ledger id and what the host observed:

  step(n)               advance n frames (the host owns the clock; the game only moves when you do)
  keys([...], frames)   hold these keys for that many frames, then release
  screenshot(label)     capture the screen; the host stores it and tells you the ledger id
  read([fields...])     read exported state; the host tells you the values

Reply with ONE JSON action per turn:

  {"tool": "read", "fields": ["phase"]}
  {"tool": "keys", "keys": ["k"], "frames": 60}       hold k for 60 frames, then release
  {"tool": "hold", "keys": ["k"]}                      press and KEEP holding (until unhold)
  {"tool": "unhold", "keys": ["k"]}                    release held keys
  {"tool": "unhold"}                                   release everything held
  {"tool": "step", "frames": 30}
  {"tool": "screenshot", "label": "serve_charged"}     save a frame (you do not see it)
  {"tool": "look", "label": "serve_charged"}           save a frame AND get a description of it
  {"tool": "hints"}                                    the key prompts the game displays on screen
  {"tool": "listeners"}                                which key names the game's code listens for
  {"tool": "answer", "status": "PASS" | "FAIL" | "UNKNOWN",
   "claim": "one sentence", "cites": ["L3", "L7"]}
  {"tool": "verdict", "status": "PASS" | "FAIL" | "UNKNOWN",
   "claim": "what the cited frame shows, in one sentence",
   "cites": ["L3"]}                                   answer a purely visual requirement

The atom below declares which kinds of evidence it needs. Your citations must cover ALL of them
in one route: an atom that needs a state reading AND a visible confirmation cannot be answered
with a state reading alone, however true it is. Read the contract before you plan your turns.

If the requirement is purely visual, your job is not to reach a state but to CAPTURE A FRAME THAT
ANSWERS IT: look, and if the frame does not show what the requirement names, step or press and look
again. Then use "verdict" and cite that one screenshot.

- If the frame does not show what the requirement names, DO NOT answer yet: you have turns left,
  so step or press to get a clearer view and look again. Answer UNKNOWN only when you have
  genuinely run out of ways to see it. Measured: an agent arrived at the correct spot, said the
  frame "does not clearly confirm the golden glow", and stopped with two turns unused.

Rules that decide whether your answer is accepted:
- Every answer MUST cite ledger ids. The host rejects an answer with no citations, with an
  unknown id, or whose cited entries are the wrong kind (an atom that needs a picture cannot be
  answered with a state reading).
- If you cannot reach the target state, answer UNKNOWN and cite what you DID observe. Do not
  invent a verdict, and do not claim to have seen something you did not.
- Look before you conclude: one read or one look early saves ten wasted frames.
- `hints` first if you do not know the controls. Games usually print their own key legend on
  screen ("K", "SHIFT K", "SPACE"). Guessing keys costs turns; the legend costs one.
- `listeners` reads the key names out of the game's own source, so you can see the alphabet it
  responds to even when the screen shows no legend. Measured failure: an agent spent 25 turns
  trying only Space and Enter because nothing on screen named the letter keys the game wanted.
- The keys are whatever THIS game listens for. If a key does nothing, try another; say so in your
  next read rather than pressing it again.
- HOW TO TELL "nothing happened": compare the values a read returned before and after your action.
  If the field you care about is identical, the action had no effect and repeating it will not help.
  Measured failure: an agent pressed SPACE twelve times, saw `phase` stay `ready` every time, and
  never tried another key. A game that has not started does not respond to gameplay keys: look for
  a start/confirm key first (Enter is the common one) and only then use the gameplay keys.
- The host re-evaluates the goal after every action and reports `target_reached` (true/false/null).
  Trust it: when it turns true, stop exploring and answer. When it stays false while your action
  clearly did nothing, change the action.
- You have a limited number of turns. Reading the same field repeatedly wastes them. Change one
  thing per turn, then look.
- SOME ACTIONS NEED TO BE HELD. A charge meter, a power bar, a wind-up, a jump: pressing for 2
  frames and releasing does nothing, and the state will look identical each time. Before concluding
  "that key does nothing", hold it for a few dozen frames and read the meter that should move.
  `keys` with a large `frames` holds for that long; `hold`latch keeps it down across turns.
- A value that moves (a charge from 0 to 0.4 to 1) is proof the key IS the right one, even if the
  phase has not changed yet. Read the meter, not only the phase.
"""


def check_ok(answer, ledger, atom, required_kinds) -> bool:
    return check_citations(ledger, answer.get("cites") or [], atom=atom,
                           required_kinds=required_kinds)["ok"]

AUDIT_PROMPT = """You check whether a cited screenshot actually supports a claimed verdict.

You are given the requirement, the claim that was made, and the screenshot(s) the claim cites.
Answer only from what is visible in the image(s). Do not infer behaviour or motion.

Reply with JSON only:
{"supported": "yes" | "no" | "unclear",
 "what_is_visible": "one sentence",
 "why": "why the claim does or does not follow from this frame (one sentence)"}"""


async def _audit_submission(*, model_call, harness_id, timeout, atom, ledger, answer) -> dict:
    """Re-examine the frames the answer cites, with the claim in hand.

    A claim that cites a screenshot the agent captured but never looked at cannot be supported:
    that is refused mechanically, with no model call. When the cited frames WERE looked at, the
    deciding model is shown them together with the claim and must agree it is supported.
    """
    import json as _json

    cites = answer.get("cites") or []
    shots, looked = [], set()
    for entry in ledger.entries:
        if entry.kind != "screenshot":
            continue
        payload = entry.payload
        path = payload.get("path") if isinstance(payload, dict) else payload
        if isinstance(payload, dict) and payload.get("caption"):
            looked.add(entry.id)
        for cited in cites:
            cid = cited.get("id") if isinstance(cited, dict) else cited
            if str(cid) == entry.id and path:
                shots.append((entry.id, path))
    if not shots:
        # A state-only atom: nothing visual to audit.
        return {"ok": True, "why": "no screenshot cited"}
    unseen = [sid for sid, _ in shots if sid not in looked]
    if unseen:
        return {"ok": False,
                "why": (f"the answer cites {unseen} but the agent never looked at those frames; "
                        f"a screenshot it did not examine cannot support a claim")}
    requirement = (atom.get("check") or atom.get("expect") or "")[:1500]
    prompt = (AUDIT_PROMPT + "\n\n=== REQUIREMENT ===\n" + requirement
              + "\n\n=== CLAIM ===\n" + str(answer.get("claim") or "")[:800]
              + "\n\n=== CITED FRAMES ===\n" + ", ".join(sid for sid, _ in shots))
    try:
        reply = await model_call({"system": AUDIT_PROMPT,
                                  "messages": [{"role": "user", "content": prompt}]},
                                 harness_id, timeout, images=[p for _, p in shots][:4])
        verdict = parse_model_json(reply, "evidence audit")
    except Exception as error:  # noqa: BLE001 - an audit that cannot run must not pass a claim
        return {"ok": False, "why": f"the evidence audit could not run: {type(error).__name__}: "
                                    f"{error}"[:200]}
    supported = str(verdict.get("supported") or "").lower()
    if supported != "yes":
        return {"ok": False,
                "why": f"the cited frame(s) do not support the claim: "
                       f"{str(verdict.get('why') or verdict.get('what_is_visible') or supported)[:300]}"}
    return {"ok": True, "why": str(verdict.get("why") or "claim supported by the cited frame")[:300]}

def _answer_from_ledger(ledger: Ledger, atom: dict | None, required_kinds) -> dict | None:
    """Build UNKNOWN-with-citations from what the ledger already holds, when the agent did not.

    This does NOT decide anything: the status is UNKNOWN unless the goal predicate was evaluated
    by the host and found true, which `run_agent` reports separately. What it recovers is the
    citations, so an exploration that ran out of turns still leaves an auditable record instead of
    "the agent never answered".
    """
    observation = next((e for e in reversed(ledger.entries)
                        if e.kind in {"read", "screenshot"}), None)
    if observation is None:
        return None
    cites = [observation.id]
    # Try to also cover the other half of the evidence route, so the record is complete.
    for entry in reversed(ledger.entries):
        if entry.kind != observation.kind and entry.kind in {"read", "screenshot"}:
            cites.append(entry.id)
            break
    return {"status": "UNKNOWN", "cites": cites,
            "claim": "the agent ran out of turns without answering; this records what it observed"}

def render_observation(atom: dict, target: str, ledger: Ledger, budget_left: dict,
                       last_results: list[dict]) -> str:
    """The per-turn user message: the goal, the budget, and what the last actions produced."""
    routes = required_evidence_routes(atom) if atom else []
    needed = " or ".join(" + ".join(sorted(r)) for r in routes) if routes else "(any observation)"
    parts = [f"=== EVIDENCE YOU MUST CITE: {needed} ===",
             "=== ATOM (what must be established) ===",
             json.dumps({k: atom.get(k) for k in
                         ("atom_id", "check", "do", "expect", "when", "tolerance")},
                        ensure_ascii=False),
             "", "=== TARGET STATE ===", target or "(none declared)",
             "", "=== BUDGET LEFT ===", json.dumps(budget_left),
             ""]
    turns_left = (budget_left or {}).get("turns")
    if isinstance(turns_left, int) and turns_left <= 3:
        parts.insert(0, f"!! ONLY {turns_left} TURNS LEFT. Answer now with what you have, citing "
                        f"the ledger. UNKNOWN with citations is a valid, useful answer; running "
                        f"out of turns without answering is not.")
    if last_results:
        parts.append("=== RESULTS OF YOUR LAST ACTIONS ===")
        for row in last_results:
            parts.append(json.dumps(row, ensure_ascii=False)[:1200])
        # Spell out whether anything moved: an agent that has to infer "still nothing" from two
        # JSON blobs tends to keep doing the same thing, which is exactly what happened.
        seen = [e.payload for e in ledger.entries if e.kind == "read"]
        if len(seen) >= 2 and seen[-1] == seen[-2]:
            parts.append("NOTE: the exported state did not change at all since your previous "
                         "read. Whatever you just did had no effect; try a DIFFERENT key.")
        parts.append("")
    recent = ledger.entries[-8:]
    if recent:
        parts.append("=== RECENT LEDGER ENTRIES (cite these ids) ===")
        for entry in recent:
            parts.append(json.dumps(entry.public(), ensure_ascii=False)[:600])
    parts += ["", "Reply with ONE JSON action."]
    return "\n".join(parts)


__all__ = ["Entry", "Ledger", "check_citations", "render_observation", "AGENT_SYSTEM_PROMPT",
           "LEDGER_KIND"]


# --------------------------------------------------------------------------------------------
# The executor. One page, hard budgets, every action through the ledger.
# --------------------------------------------------------------------------------------------
VISIBLE_HINTS_JS = r"""
(() => {
  const out = [];
  for (const el of document.querySelectorAll('body *')) {
    if (el.children.length) continue;
    const txt = (el.textContent || '').trim();
    if (!txt || txt.length > 60) continue;
    if (/^(shift\s*)?(k|j|r|space|enter|w|a|s|d)$/i.test(txt) || /press|按/i.test(txt)) out.push(txt);
  }
  return [...new Set(out)].slice(0, 20);
})()
"""


async def _visible_hints(page):
    try:
        return await page.evaluate(VISIBLE_HINTS_JS)
    except Exception:  # noqa: BLE001 - a page that cannot report hints is not an error
        return []


async def _goal_reached(page, target):
    """Evaluate the goal predicate in the page; None when it cannot be evaluated."""
    if not target:
        return None
    try:
        return await page.evaluate("(expr) => { try { return !!(new Function('S', "
                                   "'return (' + expr + ')')(window.__arena_state)); } "
                                   "catch (e) { return null; } }", target)
    except Exception:  # noqa: BLE001
        return None

LISTENER_SCAN_JS = r"""
(async () => {
  // The game's own source names the keys it listens for. Fetching the entry document is enough:
  // a single-file artifact carries its listener code inline, and this reads only, never executes.
  // The patterns are one-liners on purpose: a multi-line regex literal in a template string is
  // exactly the mistake that made the first version of this scan return an empty list.
  try {
    const html = await (await fetch(location.pathname, {cache: 'no-store'})).text();
    const found = new Set();
    const named = /['"](Key[A-Z]|Digit[0-9]|Arrow(?:Up|Down|Left|Right)|Enter|Space|Escape|Tab|Shift(?:Left|Right)?|Control(?:Left|Right)?|Alt)['"]/g;
    for (const m of html.matchAll(named)) found.add(m[1]);
    const single = /key\s*===?\s*['"]([a-zA-Z0-9])['"]/g;
    for (const m of html.matchAll(single)) found.add(m[1].toLowerCase());
    const listy = /(?:codes|keys)\s*[=:]\s*\[([^\]]{0,300})\]/g;
    for (const m of html.matchAll(listy))
      for (const s of m[1].matchAll(/['"]([^'"]{1,12})['"]/g)) found.add(s[1]);
    return [...found].slice(0, 40);
  } catch (e) { return []; }
})()
"""


async def _game_listeners(page):
    try:
        return await page.evaluate(LISTENER_SCAN_JS)
    except Exception:  # noqa: BLE001 - an artifact that cannot be scanned simply reports none
        return []

def _watch_fields(target: str, action: dict) -> list[str]:
    """The fields worth reading after an action: those the goal names, plus a phase-like field."""
    import re as _re
    found = _re.findall(r"S[.]([A-Za-z_$][0-9A-Za-z_$]*)", target or "")
    fields = []
    for name in found + ["phase", "rally_state"]:
        if name not in fields:
            fields.append(name)
    return fields[:8]

# Playwright accepts exactly one spelling per key ("Enter", not "ENTER"/"enter"/"Return") and
# raises "Unknown key" otherwise. Measured: an agent wrote ENTER, every press threw, and because
# the failure was reported as a generic error it kept writing ENTER for seventeen turns.
_KEY_ALIASES = {
    "enter": "Enter", "return": "Enter", "numpadenter": "Enter",
    "space": " ", "spacebar": " ", " ": " ",
    "shift": "Shift", "shiftleft": "Shift", "shiftright": "Shift",
    "control": "Control", "ctrl": "Control", "alt": "Alt", "tab": "Tab", "escape": "Escape",
    "esc": "Escape", "backspace": "Backspace",
    "arrowup": "ArrowUp", "arrowdown": "ArrowDown", "arrowleft": "ArrowLeft",
    "arrowright": "ArrowRight", "up": "ArrowUp", "down": "ArrowDown",
    "left": "ArrowLeft", "right": "ArrowRight",
}


def normalise_key(raw: str) -> str:
    """Map the many ways a key gets written onto the one spelling Playwright accepts."""
    # A bare space IS the spacebar: stripping it would turn a legitimate key into nothing.
    text = " " if str(raw) == " " else str(raw).strip()
    if not text:
        return text
    low = text.lower().replace("-", "").replace("_", "").replace(" ", "")
    if low in _KEY_ALIASES:
        return _KEY_ALIASES[low]
    if len(text) == 1:
        return text            # a bare character: 'k', 'j', 's'
    if low.startswith("key") and len(text) == 4:
        return text[3].lower()  # KeyK -> k
    if low.startswith("digit") and len(text) == 6:
        return text[5]          # Digit1 -> 1
    return text

DEFAULT_BUDGET = {"max_turns": 20, "max_frames": 3000, "max_screenshots": 6}


async def run_agent(*, entry, atom, target, model_call, harness_id, timeout=600,
                    shot_dir=None, budget=None, required_kinds=None, log=None):
    """Let the agent act, then validate its answer against the host's own record.

    Returns ``{"status", "claim", "cites", "ledger", "budget_used", "turns", "error",
    "transcript"}``. ``status`` is UNKNOWN whenever the host cannot substantiate the answer, which
    is the only safe default: an agent that says PASS with no record gets nothing.
    """
    import tempfile

    from playwright.async_api import async_playwright

    from app.config import browser_launch_args
    from app.services.lean_assertion import STEPPED_CLOCK_JS
    from app.services.lean_assertion.state_pass import PROJECTED_SNAPSHOT_JS, _serve, settle

    budget = {**DEFAULT_BUDGET, **(budget or {})}
    shot_dir = Path(shot_dir) if shot_dir else Path(tempfile.mkdtemp(prefix="agent-shots-"))
    shot_dir.mkdir(parents=True, exist_ok=True)
    ledger = Ledger()
    held: set[str] = set()   # latched keys, survive across turns
    used = {"turns": 0, "frames": 0, "screenshots": 0}
    transcript, last_results = [], []
    answer = {"status": "UNKNOWN", "claim": "the agent never answered", "cites": []}
    error = None

    entry_path = Path(entry).resolve()
    server, url = _serve(entry_path)
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            context = await browser.new_context(viewport={"width": 1280, "height": 720})
            await context.add_init_script(STEPPED_CLOCK_JS)
            page = await context.new_page()
            await page.goto(url, wait_until="load", timeout=30000)
            await settle(page)
            await page.evaluate("window.__step(20)")
            frame = 20

            async def do_read(fields):
                nonlocal frame
                values = await page.evaluate(PROJECTED_SNAPSHOT_JS.strip() + "([%s])" %
                                             ",".join(json.dumps(f) for f in fields))
                entry = ledger.add("read", frame, values or {})
                return entry

            while used["turns"] < budget["max_turns"]:
                used["turns"] += 1
                left = {"turns": budget["max_turns"] - used["turns"],
                        "frames": budget["max_frames"] - used["frames"],
                        "screenshots": budget["max_screenshots"] - used["screenshots"]}
                # The host evaluates the goal itself and shows the answer every turn. An agent
                # that has to remember to read the goal field, and to interpret it, spends its
                # turns guessing: measured, a run pressed Enter six times and never read
                # rally_state once, then answered from a stale impression.
                arrived = await _goal_reached(page, target)
                if arrived is not None:
                    left["target_reached"] = arrived
                prompt = render_observation(atom, target, ledger, left, last_results)
                try:
                    reply = await model_call(
                        {"system": AGENT_SYSTEM_PROMPT,
                         "messages": [{"role": "user", "content": prompt}]},
                        harness_id, timeout)
                except Exception as exc:  # noqa: BLE001
                    error = f"{type(exc).__name__}: {exc}"[:400]
                    break
                try:
                    action = reply if isinstance(reply, dict) else _loads(reply)
                except Exception as exc:  # noqa: BLE001 - an unusable reply is a turn, not a crash
                    error = f"{type(exc).__name__}: {exc}"[:400]
                    transcript.append({"turn": used["turns"], "action": {"tool": "(unparseable)",
                                                                        "error": error}})
                    last_results = [{"rejected": "your last reply was not a JSON action: "
                                                 + error[:200]}]
                    continue
                transcript.append({"turn": used["turns"], "action": action})
                tool = str(action.get("tool") or "")

                if tool in {"answer", "verdict"}:
                    submission = {"status": str(action.get("status") or "UNKNOWN").upper(),
                                  "claim": str(action.get("claim") or "")[:1000],
                                  "cites": action.get("cites") or []}
                    # An UNKNOWN that names what it could not see is a request for more work, not
                    # a final answer -- as long as turns remain. Measured on T023: the agent said
                    # "the cited frame does not clearly confirm the required golden glow" and
                    # stopped with two of ten turns unused.
                    unclear_unknown = (
                        submission["status"] == "UNKNOWN"
                        and submission["cites"]
                        and used["turns"] < budget["max_turns"]
                        and any(word in submission["claim"].lower()
                                for word in ("not clearly", "unclear", "cannot see",
                                             "does not show", "not visible", "misses")))
                    if unclear_unknown:
                        last_results = [{"retry": "you answered UNKNOWN because the evidence was not "
                                                  "clear enough. You still have turns: take more "
                                                  "actions and cite a clearer frame."}]
                        transcript.append({"turn": used["turns"], "action": submission,
                                           "refused": "unclear_evidence_retry"})
                        continue
                    # The host checks the cited frames ITSELF before accepting the answer.
                    # Measured by an independent review of this channel: every PASS it produced
                    # contradicted its own cited frame, because the answer path never showed the
                    # deciding model the image -- the model was answering from the caption text or
                    # from nothing at all. "The agent decides what to do, the host decides what
                    # counts as evidence" had a hole exactly here.
                    audit = await _audit_submission(
                        model_call=model_call, harness_id=harness_id, timeout=timeout,
                        atom=atom, ledger=ledger, answer=submission)
                    if not audit["ok"]:
                        transcript.append({"turn": used["turns"], "action": submission,
                                           "refused": "evidence_audit",
                                           "why": audit["why"]})
                        last_results = [{"rejected": "your answer was not accepted: "
                                                     + audit["why"]}]
                        if used["turns"] < budget["max_turns"]:
                            continue
                        answer = {**submission, "status": "UNKNOWN",
                                  "claim": f"[answer refused by the host audit: {audit['why']}] "
                                           + submission["claim"]}
                        break
                    answer = submission
                    break
                last_results = []
                try:
                    if tool == "read":
                        fields = [str(f) for f in (action.get("fields") or [])][:20]
                        entry = await do_read(fields)
                        last_results.append(entry.public())
                    elif tool == "step":
                        frames = min(int(action.get("frames") or 1), max(0, left["frames"]))
                        await page.evaluate(f"window.__step({frames})")
                        frame += frames
                        used["frames"] += frames
                        entry = ledger.add("action", frame, {"step": frames})
                        last_results.append(entry.public())
                    elif tool == "keys":
                        keys = [normalise_key(k) for k in (action.get("keys") or [])][:4]
                        frames = min(int(action.get("frames") or 2), max(0, left["frames"]))
                        for key in keys:
                            if key not in held:
                                await page.keyboard.down(key)
                        await page.evaluate(f"window.__step({frames})")
                        for key in reversed(keys):
                            if key not in held:
                                await page.keyboard.up(key)
                        frame += frames
                        used["frames"] += frames
                        entry = ledger.add("action", frame, {"keys": keys, "frames": frames})
                        last_results.append(entry.public())
                    elif tool == "hold":
                        keys = [normalise_key(k) for k in (action.get("keys") or [])][:4]
                        for key in keys:
                            if key not in held:
                                await page.keyboard.down(key)
                                held.add(key)
                        entry = ledger.add("action", frame, {"holding": sorted(held)})
                        last_results.append(entry.public())
                    elif tool == "unhold":
                        keys = ([normalise_key(k) for k in action.get("keys")] if action.get("keys")
                                else list(held))
                        for key in keys:
                            if key in held:
                                await page.keyboard.up(key)
                                held.discard(key)
                        entry = ledger.add("action", frame, {"holding": sorted(held)})
                        last_results.append(entry.public())
                    elif tool == "hints":
                        hints = await _visible_hints(page)
                        entry = ledger.add("read", frame, {"visible_key_hints": hints})
                        last_results.append(entry.public())
                    elif tool == "listeners":
                        names = await _game_listeners(page)
                        entry = ledger.add("read", frame, {"source_key_names": names})
                        last_results.append(entry.public())
                    elif tool == "look":
                        if used["screenshots"] >= budget["max_screenshots"]:
                            last_results.append({"rejected": "screenshot budget exhausted"})
                        else:
                            label = str(action.get("label") or f"look{used['screenshots']}")
                            path = shot_dir / f"{used['screenshots']:02d}-{_safe(label)}.png"
                            await page.screenshot(path=str(path), type="png")
                            used["screenshots"] += 1
                            captioned = {"caption": None}
                            try:
                                # The agent has no eyes of its own; the model must be shown the
                                # frame. Without this the agent was blind to the key legend the
                                # game prints on screen ("K", "SHIFT K", "SPACE") and guessed keys
                                # for twenty turns.
                                described = await model_call(
                                    {"system": "Describe only what is visible in this screenshot, "
                                               "including any key prompts or instructions printed "
                                               "on screen. One short paragraph, no guesses.",
                                     "messages": [{"role": "user", "content": "What is on screen?"}]},
                                    harness_id, timeout, images=[str(path)])
                                captioned["caption"] = str(described)[:800]
                            except Exception as exc:  # noqa: BLE001
                                captioned["caption_error"] = f"{type(exc).__name__}: {exc}"[:200]
                            entry = ledger.add("screenshot", frame, {**captioned, "path": str(path)})
                            last_results.append(entry.public())
                    elif tool == "screenshot":
                        if used["screenshots"] >= budget["max_screenshots"]:
                            last_results.append({"rejected": "screenshot budget exhausted"})
                        else:
                            label = str(action.get("label") or f"shot{used['screenshots']}")
                            path = shot_dir / f"{used['screenshots']:02d}-{_safe(label)}.png"
                            await page.screenshot(path=str(path), type="png")
                            used["screenshots"] += 1
                            entry = ledger.add("screenshot", frame, str(path))
                            last_results.append(entry.public())
                    else:
                        last_results.append({"rejected": f"unknown tool {tool!r}; "
                                                        f"use read/step/keys/screenshot/answer"})
                except Exception as exc:  # noqa: BLE001 - a bad action is a data point
                    last_results.append({"error": f"{type(exc).__name__}: {exc}"[:300]})
                if tool != "answer":
                    # Every action's result includes what the state looks like now. An agent that
                    # must remember to ask will not ask: measured, it pressed Enter twenty times
                    # with no visible feedback between presses.
                    try:
                        probe_fields = _watch_fields(target, action)
                        observed = await do_read(probe_fields)
                        last_results.append({"after_action": observed.public()})
                    except Exception as exc:  # noqa: BLE001
                        last_results.append({"after_action_error": f"{type(exc).__name__}: {exc}"[:200]})
            for key in list(held):
                try:
                    await page.keyboard.up(key)
                except Exception:  # noqa: BLE001 - a page that is already gone is fine
                    pass
            await browser.close()
    finally:
        server.shutdown()
        server.server_close()

    # The atom's frozen contract decides what evidence is required; `required_kinds` remains for
    # callers that have an atom-free budget probe.
    if not answer["cites"]:
        # The agent spent its turns exploring and never submitted. Its ledger still holds whatever
        # it observed, so answer from that rather than reporting nothing: measured, three of five
        # visual atoms did exactly this and were counted as failures even though their ledger
        # already contained the evidence their contract asked for.
        fallback = _answer_from_ledger(ledger, atom, required_kinds)
        if fallback is not None:
            answer = fallback
    check = check_citations(ledger, answer["cites"], atom=atom, required_kinds=required_kinds)
    return {"status": answer["status"] if check["ok"] else "UNKNOWN",
            "claim": answer["claim"], "cites": answer["cites"],
            "substantiated": check["ok"], "unsubstantiated_because": None if check["ok"] else check["why"],
            "ledger": ledger.to_json(), "budget_used": used, "budget": budget,
            "turns": used["turns"], "error": error, "transcript": transcript,
            "screenshots": [e.payload for e in ledger.entries if e.kind == "screenshot"]}


def _safe(label: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in label)[:40]


def _loads(text):
    return parse_model_json(text, "agent reply")


# --------------------------------------------------------------------------------------------
# Freeze and replay: the agent runs once, the verdict is reproduced without it.
#
# This is what makes an uncertain search usable inside a benchmark that demands repeatability.
# The agent's ledger already records every action WITH the frame it happened at, so the transcript
# is itself a deterministic plan: replaying it under the stepped clock touches no random source
# and calls no model. The only thing kept from the exploration is the action sequence -- the
# verdict is re-derived from fresh observations each time, so a replay cannot inherit a
# foregone conclusion.
# --------------------------------------------------------------------------------------------
def freeze(transcript: list[dict], *, meta: dict | None = None) -> dict:
    """Turn an agent transcript into a deterministic replayable plan.

    Only actions are kept. Reads and screenshots are dropped because replay re-observes; keeping
    them would let a stale payload stand in for a fresh measurement.
    """
    steps = []
    for row in transcript or []:
        action = row.get("action") or {}
        tool = str(action.get("tool") or "")
        if tool == "step":
            steps.append({"tool": "step", "frames": int(action.get("frames") or 1)})
        elif tool == "keys":
            steps.append({"tool": "keys", "keys": list(action.get("keys") or []),
                          "frames": int(action.get("frames") or 2)})
        elif tool == "hold":
            steps.append({"tool": "hold", "keys": list(action.get("keys") or [])})
        elif tool == "unhold":
            steps.append({"tool": "unhold", "keys": list(action.get("keys") or [])})
        # screenshot / look / hints / read / answer contribute nothing to a replayable plan:
        # they are observations, and a replay takes its own.
    return {"version": 1, "steps": steps, **(meta or {})}


async def replay(*, entry, plan: dict, check, repeats: int = 3, shot_dir=None,
                 budget=None, fields=None, shot_every: int = 0) -> dict:
    """Execute a frozen plan `repeats` times and report whether the observations agree.

    ``check`` receives each run's observations ({"reads": [...], "screenshots": [...]}) and returns
    the verdict for that run, so the caller decides what "same conclusion" means. The result
    reports every run and whether they all agree; a disagreement is reported, never averaged.

    Determinism is the whole point: the stepped clock, real keyboard events, host-captured PNGs.
    If two runs disagree, either the artifact reads something external (network, wall clock) or
    the plan's timing is not actually pinned -- both are worth knowing before publishing.
    """
    import tempfile

    from playwright.async_api import async_playwright

    from app.config import browser_launch_args
    from app.services.lean_assertion import STEPPED_CLOCK_JS
    from app.services.lean_assertion.state_pass import (PROJECTED_SNAPSHOT_JS, _serve,
                                                       normalise_key, settle)

    shot_dir = Path(shot_dir) if shot_dir else Path(tempfile.mkdtemp(prefix="replay-shots-"))
    shot_dir.mkdir(parents=True, exist_ok=True)
    budget = {**DEFAULT_BUDGET, **(budget or {})}
    runs = []
    entry_path = Path(entry).resolve()
    server, url = _serve(entry_path)
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            for attempt in range(repeats):
                context = await browser.new_context(viewport={"width": 1280, "height": 720})
                await context.add_init_script(STEPPED_CLOCK_JS)
                page = await context.new_page()
                await page.goto(url, wait_until="load", timeout=30000)
                await settle(page)
                await page.evaluate("window.__step(20)")
                frame, held = 20, set()
                reads, shots = [], []
                counter = {"frames": 0, "screenshots": 0}
                try:
                    for step in plan.get("steps") or []:
                        tool = step.get("tool")
                        frames = int(step.get("frames") or 0)
                        room = max(0, budget["max_frames"] - counter["frames"])
                        frames = min(frames, room)
                        if tool == "step":
                            await page.evaluate(f"window.__step({frames})")
                            frame += frames
                            counter["frames"] += frames
                        elif tool == "keys":
                            keys = [normalise_key(k) for k in (step.get("keys") or [])][:4]
                            for key in keys:
                                if key not in held:
                                    await page.keyboard.down(key)
                            await page.evaluate(f"window.__step({frames})")
                            for key in reversed(keys):
                                if key not in held:
                                    await page.keyboard.up(key)
                            frame += frames
                            counter["frames"] += frames
                        elif tool == "hold":
                            for key in [normalise_key(k) for k in (step.get("keys") or [])][:4]:
                                if key not in held:
                                    await page.keyboard.down(key)
                                    held.add(key)
                        elif tool == "unhold":
                            targets = ([normalise_key(k) for k in step["keys"]]
                                       if step.get("keys") else list(held))
                            for key in targets:
                                if key in held:
                                    await page.keyboard.up(key)
                                    held.discard(key)
                        if fields:
                            reads.append({"frame": frame,
                                          "values": await page.evaluate(
                                              PROJECTED_SNAPSHOT_JS.strip() + "([%s])"
                                              % ",".join(json.dumps(f) for f in fields))})
                        if shot_every and counter["screenshots"] < budget["max_screenshots"]:
                            path = shot_dir / f"r{attempt:02d}-{counter['screenshots']:02d}.png"
                            await page.screenshot(path=str(path), type="png")
                            counter["screenshots"] += 1
                            shots.append({"frame": frame, "path": str(path),
                                          "sha256": _digest("screenshot", str(path))})
                    verdict = check({"reads": reads, "screenshots": shots, "frame": frame})
                except Exception as error:  # noqa: BLE001 - a broken replay is a data point
                    verdict = {"status": "ERROR", "error": f"{type(error).__name__}: {error}"[:300]}
                finally:
                    await context.close()
                runs.append({"attempt": attempt + 1, "verdict": verdict,
                             "frames": counter["frames"],
                             "screenshots": counter["screenshots"],
                             "final_read": reads[-1]["values"] if reads else None})
            await browser.close()
    finally:
        server.shutdown()
        server.server_close()

    signatures = [json.dumps(run["verdict"], sort_keys=True, ensure_ascii=False) for run in runs]
    finals = [json.dumps(run["final_read"], sort_keys=True, ensure_ascii=False) for run in runs]
    return {"repeats": repeats, "runs": runs,
            "verdicts": [run["verdict"].get("status") for run in runs],
            "verdict_agreement": len(set(signatures)) == 1,
            "final_state_agreement": len(set(finals)) == 1,
            "plan": plan}


__all__ += ["freeze", "replay"]

