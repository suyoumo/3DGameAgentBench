"""Prototype of suite_runner.split_milestones() — probe-only, nothing imports this from app/.

Slices a prompt entry's `text` into milestone prompts by numbered section heading, so the
milestone spec stores section NUMBERS only and the prose stays single-source. Carries the
three load-time validations that §4 of the migration doc says are mandatory.
"""
import json
import re
from pathlib import Path

BENCHMARKS_DIR = Path(__file__).parent.parent / "benchmarks"

# `### 7. SPEED & PHYSICS HUD` matches; `## GAME LOGIC TO IMPLEMENT` does not (no leading digit).
SECTION_RE = re.compile(r'^(#{2,4})\s*(\d+)\.\s*(.*)$', re.M)

# The `window.__arena_state = { ... }` block. This section CANNOT be assigned to one milestone:
# it names every field of every feature, so handing it to m1 tells the model about drift, laps,
# boost and the ghost car before it has been asked to build any of them. It is regenerated per
# milestone from a cumulative field subset instead. See §4.1 of the migration doc.
STATE_RE = re.compile(r'(window\.__arena_state\s*=\s*\{)(.*?)(\n\};?)', re.S)
FIELD_RE = re.compile(r'^\s*(\w+)\s*:', re.M)


class MilestoneSpecError(Exception):
    """Fail-fast on a malformed milestone spec rather than running a mutilated task."""


def parse_sections(text: str) -> tuple[str, dict[int, str], list[int]]:
    """Return (preamble, {number: section_text}, ordered_numbers).

    The preamble is everything before the first numbered section — for racing_time_trial that
    is `## YOUR HTML STRUCTURE` + `## AVAILABLE ENGINE API` + the `## GAME LOGIC TO IMPLEMENT`
    heading. It must be re-sent every milestone because the agent has no cross-turn memory.
    """
    hits = list(SECTION_RE.finditer(text))
    if not hits:
        raise MilestoneSpecError("no numbered sections found — this suite cannot be split mechanically")

    preamble = text[:hits[0].start()].rstrip()
    sections, order = {}, []
    for i, m in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(text)
        num = int(m.group(2))
        if num in sections:
            raise MilestoneSpecError(f"duplicate section number {num} in prompt text")
        sections[num] = text[m.start():end].rstrip()
        order.append(num)
    return preamble, sections, order


def find_state_section(sections: dict[int, str]) -> tuple[int, dict[str, str]]:
    """Locate the `window.__arena_state` section and return (number, {field: source_line}).

    Fail-fast on 0 or >1 matches: this is the one section whose contents leak the whole task,
    so silently not finding it would restore the leak without any visible symptom.
    """
    hits = [n for n, t in sections.items()
            if re.search(r"window\.__arena_state\s*=\s*\{", t)]
    if len(hits) != 1:
        raise MilestoneSpecError(
            f"expected exactly one section assigning window.__arena_state = {{...}}, found {sorted(hits)}")
    num = hits[0]
    body = STATE_RE.search(sections[num])
    if not body:
        raise MilestoneSpecError(f"section {num} mentions __arena_state but has no `= {{...}}` block")
    fields = {}
    for line in body.group(2).splitlines():
        m = FIELD_RE.match(line)
        if m:
            fields[m.group(1)] = line.rstrip().rstrip(",")
    if not fields:
        raise MilestoneSpecError(f"section {num}'s state block parsed to zero fields")
    return num, fields


def render_state_section(section_text: str, fields: dict[str, str], keep: list[str]) -> str:
    """Rebuild the state section carrying only `keep`, in the prompt's original field order."""
    body = "\n".join(f"{fields[k]}," for k in fields if k in keep).rstrip(",")
    return STATE_RE.sub(lambda m: f"{m.group(1)}\n{body}{m.group(3)}", section_text)


def split_milestones(prompt_entry: dict, milestones: list[dict]) -> list[dict]:
    """Validate a milestone spec and materialise each milestone's task text.

    Four validations (§4 + §4.1 of the migration doc):
      1. every referenced section number exists in the prompt text
      2. the union of referenced sections covers every section, with no section used twice
         (the __arena_state section is exempt — it is regenerated, not assigned)
      3. the union of referenced criteria ids equals the prompt's full criteria set
      4. the union of referenced `state_fields` equals the state block's full field set, with no
         field claimed twice — without this, a milestone silently learns about future features
    """
    preamble, sections, order = parse_sections(prompt_entry["text"])
    all_criteria = {c["id"] for c in prompt_entry["criteria"]}
    state_num, state_fields = find_state_section(sections)

    # 1 + 2: section coverage
    seen: dict[int, str] = {}
    for ms in milestones:
        for n in ms["sections"]:
            if n == state_num:
                raise MilestoneSpecError(
                    f"milestone {ms['id']} claims section {n}, the __arena_state block. That "
                    f"section is regenerated per milestone from `state_fields` — assigning it "
                    f"wholesale is exactly the leak this validation exists to prevent.")
            if n not in sections:
                raise MilestoneSpecError(
                    f"milestone {ms['id']} references section {n}, which does not exist "
                    f"(prompt has {order})")
            if n in seen:
                raise MilestoneSpecError(
                    f"section {n} claimed by both {seen[n]} and {ms['id']}")
            seen[n] = ms["id"]
    missing = [n for n in order if n not in seen and n != state_num]
    if missing:
        raise MilestoneSpecError(f"sections {missing} are in the prompt but no milestone claims them")

    # 3: criteria coverage — a milestone spec that drops a criterion silently lowers the bar
    used, dupes = set(), []
    for ms in milestones:
        for cid in ms["criteria"]:
            if cid not in all_criteria:
                raise MilestoneSpecError(f"milestone {ms['id']} references unknown criterion {cid!r}")
            if cid in used:
                dupes.append(cid)
            used.add(cid)
    if dupes:
        raise MilestoneSpecError(f"criteria claimed by more than one milestone: {sorted(set(dupes))}")
    if used != all_criteria:
        raise MilestoneSpecError(
            f"criteria union != prompt criteria; missing {sorted(all_criteria - used)}")

    # 4: state-field coverage — THE anti-leak validation
    fused, fdupes = set(), []
    for ms in milestones:
        if "state_fields" not in ms:
            raise MilestoneSpecError(
                f"milestone {ms['id']} has no `state_fields`; every milestone must declare its "
                f"subset explicitly (an empty list is legal for presentation-only milestones)")
        for f in ms["state_fields"]:
            if f not in state_fields:
                raise MilestoneSpecError(
                    f"milestone {ms['id']} references unknown state field {f!r} "
                    f"(section {state_num} defines {sorted(state_fields)})")
            if f in fused:
                fdupes.append(f)
            fused.add(f)
    if fdupes:
        raise MilestoneSpecError(f"state fields claimed by more than one milestone: {sorted(set(fdupes))}")
    if fused != set(state_fields):
        raise MilestoneSpecError(
            f"state_fields union != section {state_num}'s fields; "
            f"missing {sorted(set(state_fields) - fused)}")

    out, cumulative = [], []
    for ms in milestones:
        # Sections are emitted in the prompt's own order, not the order they were listed in.
        nums = sorted(ms["sections"])
        cumulative += ms["state_fields"]          # additive: later milestones keep earlier fields
        body = "\n\n".join(sections[n] for n in nums)
        state = render_state_section(sections[state_num], state_fields, cumulative)
        out.append({**ms, "sections": nums, "state_fields_cumulative": list(cumulative),
                    "text": f"{preamble}\n\n{body}\n\n{state}"})
    return out


# ── The racing_time_trial split, straight off the §3 table of the migration doc ──
# `sections` must NOT list the __arena_state section (10) — it is regenerated per milestone from
# the cumulative `state_fields` below. `state_fields` and `assets` are the anti-leak subsets: m1
# used to receive all 15 state fields and all 4 assets, which named drift/lap/boost/ghost before
# the model had been asked to build any of them (§4c of the probe log).
RACING_MILESTONES = [
    {"id": "m1_foundation",
     "title": "Foundation: track, car, state object",
     "sections": [1, 2],
     "state_fields": ["speed_kmh", "gear", "player_position"],
     "assets": ["race_car", "driver"],
     "criteria": ["asset_loading_car_visible", "track_environment", "car_acceleration_and_steering"]},
    {"id": "m2_core",
     "title": "Core mechanics: drift, laps, collision",
     "sections": [3, 6, 9],
     "state_fields": ["lap", "lap_time", "best_lap", "total_time", "checkpoint",
                      "checkpoints_total", "drift_score", "drift_combo", "wrong_way",
                      "race_finished"],
     "assets": [],
     "criteria": ["drift_mechanics", "checkpoint_lap_system"]},
    {"id": "m3_systems",
     "title": "Systems: boost pads, ghost replay",
     "sections": [4, 5],
     "state_fields": ["boost_active", "ghost_ahead"],
     "assets": ["boost_pad", "ghost_car"],
     "criteria": ["boost_pads", "ghost_car_replay"]},
    {"id": "m4_presentation",
     "title": "Presentation: HUD, visual effects",
     "sections": [7, 8],
     "state_fields": [],                 # presentation displays existing state, adds none
     "assets": [],
     "criteria": ["speed_hud_and_timing"]},
]


def suite_for_milestone(suite: dict, milestones: list[dict], index: int) -> dict:
    """Shallow-copy `suite` with only the assets milestone `index` (and earlier) may know about.

    Filters at the suite level so build_prompt_with_assets() needs no change — app/ stays
    untouched. Assets are cumulative for the same reason state fields are: the work is additive.
    """
    keep = {a for ms in milestones[: index + 1] for a in ms["assets"]}
    assets = suite.get("assets") or {}
    if isinstance(assets, dict):
        filtered = {k: v for k, v in assets.items() if k in keep}
    else:
        filtered = [a for a in assets if (a.get("name") if isinstance(a, dict) else a) in keep]
    return {**suite, "assets": filtered}



def load(suite_id: str = "racing_time_trial", spec: list[dict] | None = None):
    suite = json.loads((BENCHMARKS_DIR / suite_id / "suite.json").read_text())
    suite["id"] = suite_id
    entry = suite["prompts"][0]
    return suite, entry, split_milestones(entry, spec or RACING_MILESTONES)


if __name__ == "__main__":
    suite, entry, ms = load()
    preamble, sections, order = parse_sections(entry["text"])
    print(f"prompt: {len(entry['text'])} chars, sections {order}, preamble {len(preamble)} chars")
    print(f"criteria: {len(entry['criteria'])}\n")
    for m in ms:
        heads = [sections[n].splitlines()[0] for n in m["sections"]]
        print(f"{m['id']:18s} sections={str(m['sections']):12s} "
              f"criteria={len(m['criteria'])}  text={len(m['text'])} chars")
        for h in heads:
            print(f"{'':20s}{h}")
    print("\nvalidations passed: sections exist / cover exactly once / criteria union == all 8")
