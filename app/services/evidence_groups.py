"""Attach auditable rubric links to screenshots without changing judge artifacts."""
import re


def _screenshot_names(result):
    if isinstance(result, dict):
        if isinstance(result.get("path"), str):
            yield result["path"].replace("\\", "/").rsplit("/", 1)[-1]
        for value in result.values():
            yield from _screenshot_names(value)
    elif isinstance(result, list):
        for value in result:
            yield from _screenshot_names(value)


def annotate_screenshots(screenshots, commands, criteria):
    ids = [c["id"] for c in criteria]
    captures = {}
    for index, command in enumerate(commands):
        if command.get("cmd") not in {"screenshot", "play_sequence"}:
            continue
        for name in set(_screenshot_names(command.get("result"))):
            # A reused filename contains only the last capture, not every prior image.
            captures[name] = (index, command, captures.get(name, (None, None, 0))[2] + 1)

    annotated = []
    for screenshot in screenshots:
        shot = dict(screenshot)
        index, command, count = captures.get(shot["name"], (None, {}, 0))
        recorded_ids = command.get("criteria") or []
        marked = [cid for cid in ids if isinstance(recorded_ids, list) and cid in recorded_ids]
        global_mark = len(ids) > 1 and len(marked) == len(ids)
        named = [cid for cid in ids if re.match(r"^" + re.escape(cid) + r"(?=[_. -]|$)", shot["name"])]
        if marked and not global_mark:
            linked, source = marked, "judge_mark"
        elif named:
            # A literal filename ID is a labelled fallback, not a judge-confirmed mapping.
            linked, source = [max(named, key=len)], "filename_id"
        else:
            linked, source = [], "global_mark" if global_mark else "unassigned"
        shot.update(criterion_ids=linked, association_source=source, command_index=index,
                    t_ms=command.get("t_ms"), capture_count=count)
        annotated.append(shot)
    return sorted(annotated, key=lambda s: (s["t_ms"] is not None, s["t_ms"] or 0, s["name"]))
