"""Apply the B2 material-cache edit to actor-vd-v1/app/services/scene_harness.py.

Anchor-based surgical text transform; every anchor must occur exactly once.
Run once from optimization-verify-dedup-v1/ (idempotence is refused).
"""
import sys
from pathlib import Path

WORK = Path(__file__).resolve().parent
TARGET = WORK / "actor-vd-v1" / "app" / "services" / "scene_harness.py"

text = TARGET.read_text()


def replace_once(haystack, old, new):
    count = haystack.count(old)
    if count != 1:
        raise SystemExit(f"anchor must occur exactly once (found {count}):\n{old[:200]}")
    return haystack.replace(old, new)


def indent(block, spaces):
    prefix = " " * spaces
    return "".join(prefix + line if line.strip() else line for line in block.splitlines(keepends=True))


# 1. imports -------------------------------------------------------------
text = replace_once(
    text,
    "from contextlib import asynccontextmanager\n",
    "from contextlib import asynccontextmanager, contextmanager\n"
    "from contextvars import ContextVar\n",
)

# 2. signature -----------------------------------------------------------
text = replace_once(
    text,
    "async def invoke_json(work: Path, prompt: str, name: str, harness_id: str, timeout: int,\n"
    "                      scenario_ids=None, *, data_only=False, data_images=None, atomic_scope=None,\n"
    "                      check_scope=None, prepare_only=False):",
    "async def invoke_json(work: Path, prompt: str, name: str, harness_id: str, timeout: int,\n"
    "                      scenario_ids=None, *, data_only=False, data_images=None, atomic_scope=None,\n"
    "                      check_scope=None, prepare_only=False, material_cache=None):",
)

# 3. module-level cache helpers -----------------------------------------
HELPERS = '''
_JUDGMENT_MATERIAL_CACHE = ContextVar("judgment_material_cache", default=None)
_MATERIAL_CACHE_MAX_ENTRIES = 96


@contextmanager
def judgment_material_cache():
    """One reusable judgment material assembly per output-locked batch (B2).

    invoke_json's request material is a deterministic pure function of the
    frozen work-directory inputs (request/plan/runtime/interventions/discovery,
    the source tree and the screenshots) and of the requested scope. Within one
    judge batch those inputs are pinned by the driver's frozen-input
    verification, so the assembled transport is cached per (input identity,
    scope) and reused across repeats and attempts of the same slice instead of
    re-reading, re-hashing and re-projecting the whole evidence tree for every
    call. Per-call wire artifacts ({name}-request.json, prompt.txt) are still
    written for every dispatch; only the assembly is shared.
    """
    cache = {}
    token = _JUDGMENT_MATERIAL_CACHE.set(cache)
    try:
        yield cache
    finally:
        _JUDGMENT_MATERIAL_CACHE.reset(token)


def judgment_scope_signature(scenario_ids, atomic_scope, check_scope):
    """Deterministic identity of one judgment call's requested evidence slice."""
    ids = tuple(scenario_ids) if scenario_ids is not None else None
    if atomic_scope is not None:
        return ("atomic", ids, tuple(atomic_scope))
    if check_scope is not None:
        return ("checks", ids, tuple(tuple(key) for key in check_scope))
    return ("scenarios", ids)


def _material_tree_stats(root: Path):
    """Cheap (path, size, mtime_ns) tree fingerprint for cache keying.

    Content itself stays pinned by the driver's batch verification: a rewrite
    that preserves these stats still fails the full content checks at batch
    start and batch end before any result is published.
    """
    if not root.is_dir():
        return ()
    rows = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        status = path.stat()
        rows.append((path.relative_to(root).as_posix(), status.st_size, status.st_mtime_ns))
    return tuple(rows)


def judgment_material_input_key(work: Path, request, harness_id):
    """Content identity of every disk input the judgment material assembly reads."""
    parts = [str(work), str(request.get("entry")), str(harness_id)]
    for filename in ("request.json", "plan.json", "runtime.json",
                     "interventions.json", "discovery.json"):
        path = work / filename
        parts.append(hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "-")
    parts.append(_material_tree_stats(work / "source"))
    parts.append(_material_tree_stats(work / "screenshots"))
    return tuple(parts)


def _material_cache_put(cache, key, value):
    """Insertion-order bounded cache; FIFO eviction keeps long batches flat."""
    cache[key] = value
    while len(cache) > _MATERIAL_CACHE_MAX_ENTRIES:
        cache.pop(next(iter(cache)))


'''
text = replace_once(
    text,
    "async def invoke_json(work: Path, prompt: str, name: str, harness_id: str, timeout: int,",
    HELPERS.lstrip("\n") + "async def invoke_json(work: Path, prompt: str, name: str, harness_id: str, timeout: int,",
)

# 4. wrap the assembly region in the cache reconstruction / else ----------
REGION_START = (
    "    if judgment_call:\n"
    "        # These are obsolete build proposals, not the reviewed adapter or captured\n"
)
PREPARE = "    if prepare_only:\n        return {\n"
start = text.find(REGION_START)
prep = text.find(PREPARE, start)
if start < 0 or prep < 0:
    raise SystemExit("assembly region anchors not found")
region = text[start:prep]

region = indent(region, 4)

# 4a. base-material guard around the pre-scope assembly -------------------
MAT_START = '        material = {"request.json": request}\n'
LOOP_END = (
    "            if (work / filename).is_file():\n"
    '                material[filename] = json.loads((work / filename).read_text(encoding="utf-8"))\n'
)
mat = region.find(MAT_START)
loop_end = region.find(LOOP_END)
if mat < 0 or loop_end < 0 or loop_end < mat:
    raise SystemExit("base-material anchors not found")
inner = region[mat + len(MAT_START):loop_end + len(LOOP_END)]
guarded = (
    '        base_material = cache.get(("material-base", input_key)) if cache is not None else None\n'
    "        assembly_prompt = prompt\n"
    "        if base_material is not None:\n"
    "            material = base_material\n"
    "        else:\n"
    + indent('material = {"request.json": request}\n', 12)
    + indent(inner, 4)
    + "            if cache is not None:\n"
    '                _material_cache_put(cache, ("material-base", input_key), material)\n'
)
region = region[:mat] + guarded + region[loop_end + len(LOOP_END):]

# 4b. never mutate the cached base: judgment_scope goes on a shallow copy --
text_scope = replace_once(
    region,
    "                material[\"judgment_scope\"] = scenario_ids\n"
    "                # [probe-2026-10-10] Each judge call only returns its scoped scenarios;\n"
    "                # ship only their runtime rows so one batch cannot exceed the input budget.\n"
    "                material = scope_judgment_material(material, scenario_ids)\n",
    "                # [probe-2026-10-10] Each judge call only returns its scoped scenarios;\n"
    "                # ship only their runtime rows so one batch cannot exceed the input budget.\n"
    "                # The scope marker rides a shallow copy: the cached base material is\n"
    "                # shared by every slice of the batch and is never mutated in place.\n"
    "                material = scope_judgment_material(\n"
    "                    {**material, \"judgment_scope\": scenario_ids}, scenario_ids)\n",
)
region = text_scope

# 4c. capture the transport (notes + encodings + image args) --------------
region = replace_once(
    region,
    "        encoded = json.dumps(material, ensure_ascii=False, separators=(\",\", \":\"))\n"
    "        if len(prompt) + len(encoded) > 950_000 and judgment_call:\n"
    "            material = remove_source_display_labels(material)\n"
    "            encoded = json.dumps(material, ensure_ascii=False, separators=(\",\", \":\"))\n"
    "        prompt += encoded\n",
    "        transport_notes = prompt[len(assembly_prompt):]\n"
    "        encoded = json.dumps(material, ensure_ascii=False, separators=(\",\", \":\"))\n"
    "        full_encoded = encoded\n"
    "        stripped_encoded = None\n"
    "        if len(prompt) + len(encoded) > 950_000 and judgment_call:\n"
    "            material = remove_source_display_labels(material)\n"
    "            encoded = stripped_encoded = json.dumps(\n"
    "                material, ensure_ascii=False, separators=(\",\", \":\"))\n"
    "        prompt += encoded\n"
    "        if cache is not None:\n"
    "            if stripped_encoded is None and material.get(\n"
    "                    \"source_line_references\", {}).get(\"encoding\") == \"original_lines_v1\":\n"
    "                stripped_encoded = json.dumps(\n"
    "                    remove_source_display_labels(material), ensure_ascii=False,\n"
    "                    separators=(\",\", \":\"))\n"
    "            _material_cache_put(cache, (\"judgment-transport\", input_key,\n"
    "                                        judgment_scope_signature(\n"
    "                                            scenario_ids, atomic_scope, check_scope)), {\n"
    "                \"notes\": transport_notes, \"encoded\": full_encoded,\n"
    "                \"stripped\": stripped_encoded if stripped_encoded is not None else full_encoded,\n"
    "                \"image_args\": list(image_args)})\n",
)

CACHE_BLOCK = (
    "    cache = None\n"
    "    if judgment_call and not data_only and name != \"judgment\" and data_images is None:\n"
    "        cache = material_cache if material_cache is not None else _JUDGMENT_MATERIAL_CACHE.get()\n"
    "    cached_transport = input_key = None\n"
    "    if cache is not None:\n"
    "        input_key = judgment_material_input_key(work, request, harness_id)\n"
    "        cached_transport = cache.get(\n"
    "            (\"judgment-transport\", input_key,\n"
    "             judgment_scope_signature(scenario_ids, atomic_scope, check_scope)))\n"
    "    if cached_transport is not None:\n"
    "        # Cached transport for this exact frozen-input/scope slice: the notes,\n"
    "        # encoded material and image arguments are byte-identical to a fresh\n"
    "        # assembly; only the caller-supplied prompt (retry feedback) differs.\n"
    "        prompt += cached_transport[\"notes\"]\n"
    "        encoded = cached_transport[\"encoded\"]\n"
    "        if judgment_call and len(prompt) + len(encoded) > 950_000:\n"
    "            encoded = cached_transport[\"stripped\"]\n"
    "        prompt += encoded\n"
    "        image_args = list(cached_transport[\"image_args\"])\n"
    "    else:\n"
)
text = text[:start] + CACHE_BLOCK + region + text[prep:]
TARGET.write_text(text)
print("patched", TARGET)
print("bytes", len(text))
