#!/usr/bin/env python3
"""Map every task x model x round -> playable game entry (index.html) + serve_root.

Writes OUTPUT_DATA/sota_eval/artifact_index.json and coverage.md. Read-only on the results dir.
"""
import argparse
import datetime, hashlib, json, os, posixpath, re, sys

from runtime import OUTPUT_ROOT, require_directory, resolve_path

RESULTS = SPEC187 = USER_A = USER_B = None
OUT = os.fspath(OUTPUT_ROOT)
MODELS = ["gpt6", "gpt5.6", "opus5", "kimik3", "deepseek-v4-pro", "deepseek-v4-flash-vision", "qwen3.8max非0902"]
SOTA = ["gpt6", "opus5", "kimik3", "gpt5.6"]
PRUNE = {"assets", "vendor", "node_modules", "src", "conversations", "logs", "evidence", "sessions", "tests", "qa",
         "benchmarks", "seed", "reference", "evaluation", "provenance", "inputs", "source_prompts", "harness",
         "scripts", "attempt", "build", "public", "artifacts", "trace"}
SPEC_NOTES = []
RE187 = re.compile(r"^(?:\d+__)?(8\d\d)_(\d+)_(.+)$")


def argument_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-root", default=os.environ.get("SOTA_EVAL_RESULTS_ROOT"))
    parser.add_argument("--spec-187-root", default=os.environ.get("SOTA_EVAL_SPEC_187_ROOT"))
    parser.add_argument("--user-a-root", default=os.environ.get("SOTA_EVAL_USER_A_ROOT"))
    parser.add_argument("--user-b-root", default=os.environ.get("SOTA_EVAL_USER_B_ROOT"))
    parser.add_argument("--output-root", default=os.fspath(OUTPUT_ROOT))
    return parser


def configure_paths(args):
    global RESULTS, SPEC187, USER_A, USER_B, OUT
    RESULTS = os.fspath(require_directory(args.results_root, "results root"))
    SPEC187 = os.fspath(require_directory(args.spec_187_root, "187-task spec root"))
    USER_A = os.fspath(require_directory(args.user_a_root, "user task root A"))
    USER_B = os.fspath(require_directory(args.user_b_root, "user task root B"))
    OUT = os.fspath(resolve_path(args.output_root))


def pruned(name):
    low = name.lower()
    return name.startswith((".", "_")) or name in PRUNE or any(k in low for k in ("browser", "profile", "chrome"))


# ---------------------------------------------------------------- task universe
RE_HEAD = re.compile(r"^#{2,3}\s*(?:\d+(?:\.\d+)?\s*)?(?:C(\d+)\b|第\s*(\d+)\s*轮|Round\s*(\d+)\b)", re.M)


def rounds_expected(spec):
    """max(highest prompts/cK_model_input.md, highest round heading in the 供题文档*.md); T005 ships only c1 prompt."""
    if not spec:
        return None
    p = os.path.join(spec, "prompts")
    ks = [int(m.group(1)) for f in (os.listdir(p) if os.path.isdir(p) else []) for m in [re.match(r"c(\d+)_model_input\.md$", f)] if m]
    heads = []
    for f in sorted((f for f in os.listdir(spec) if "供题文档" in f and f.endswith(".md")), key=lambda f: (f != "供题文档.md", len(f))):
        heads = [int(next(g for g in t if g)) for t in RE_HEAD.findall(read(os.path.join(spec, f)))]
        if heads:
            break
    if ks and heads and max(ks) != max(heads):
        SPEC_NOTES.append(f"{os.path.basename(spec)}: prompts max c{max(ks)} vs doc headings max {max(heads)}")
    return max(ks + heads) if ks + heads else None


def build_universe():
    tasks, notes = {}, []
    for d in sorted(os.listdir(SPEC187)):
        m = RE187.match(d)
        if m and os.path.isdir(os.path.join(SPEC187, d)):
            n = int(m.group(2))
            spec = os.path.join(SPEC187, d)
            tasks[f"T{n:03d}"] = {"set": "187", "num": n, "slug": m.group(3), "spec_dir": spec, "rounds_expected": rounds_expected(spec), "models": {}}
    # user set 2-38
    by_num = {}
    for d in sorted(os.listdir(USER_A)):
        m = re.match(r"^(\d+)(题)?_", d)
        if m and os.path.isdir(os.path.join(USER_A, d)):
            by_num.setdefault(int(m.group(1)), []).append(d)
    for n in range(2, 39):
        cands = by_num.get(n, [])
        main = [d for d in cands if re.match(rf"^{n}_", d) and not d.endswith("_最新供题文档")]
        spec = os.path.join(USER_A, main[0]) if main else None
        alts = [os.path.join(USER_A, d) for d in cands if not spec or os.path.join(USER_A, d) != spec]
        tasks[f"U{n:03d}"] = {"set": "user", "num": n, "slug": main[0] if main else None, "spec_dir": spec,
                              "spec_alternates": alts, "rounds_expected": rounds_expected(spec), "models": {}}
    # user set 39-53 via gpt6 folder names
    g = os.path.join(RESULTS, "gpt6", "用户提交39-53题")
    for d in sorted(os.listdir(g) if os.path.isdir(g) else []):
        m = re.match(r"^(\d+)-\d+_(.+)$", d)
        if not m:
            continue
        n, name = int(m.group(1)), m.group(2)
        spec = os.path.join(USER_B, name)
        if not os.path.isdir(spec):
            notes.append(f"U{n:03d}: spec dir {spec} not found"); spec = None
        tasks[f"U{n:03d}"] = {"set": "user", "num": n, "slug": name, "spec_dir": spec, "rounds_expected": rounds_expected(spec), "models": {}}
    return tasks, notes


# ---------------------------------------------------------------- model folder -> key
def folder_key(model, batch, folder, path):
    if "用户提交" in batch:
        m = re.match(r"^(\d+)(?:-\d+)?_", folder)
        return f"U{int(m.group(1)):03d}" if m else None
    m = RE187.match(folder)
    if m:
        return f"T{int(m.group(2)):03d}"
    if folder.isdigit():  # gpt6/101-144题/101 -> report.json "task"
        for root, dirs, files in os.walk(path):
            if root[len(path):].count(os.sep) >= 2:
                dirs[:] = []
            if "report.json" in files:
                t = json.load(open(os.path.join(root, "report.json"))).get("task", "")
                mm = RE187.match(t)
                if mm:
                    return f"T{int(mm.group(2)):03d}"
    return None


def model_folders(model):
    base = os.path.join(RESULTS, model)
    out = []
    if not os.path.isdir(base):
        return out
    for b in sorted(os.listdir(base)):
        bp = os.path.join(base, b)
        if not os.path.isdir(bp):
            continue
        if RE187.match(b):  # flat layout (deepseek, qwen)
            out.append(("", b, bp))
            continue
        for f in sorted(os.listdir(bp)):
            if os.path.isdir(os.path.join(bp, f)):
                out.append((b, f, os.path.join(bp, f)))
    return out


# ---------------------------------------------------------------- html inspection
REDIR = [re.compile(r"http-equiv=[\"']?refresh[\"']?[^>]*content=[\"'][^\"']*url=([^\"'>]+)", re.I),
         re.compile(r"location\.(?:replace|assign)\(\s*[\"']([^\"']+)", re.I),
         re.compile(r"location(?:\.href)?\s*=\s*[\"']([^\"']+)", re.I)]
REFS = re.compile(r"""(?:\bsrc|\bhref)\s*=\s*["']([^"']+)["']|\bfrom\s*["']([^"']+)["']|\bimport\s*\(\s*["']([^"']+)["']""", re.I)


def read(p, limit=None):
    with open(p, "r", encoding="utf-8", errors="ignore") as fh:
        return fh.read(limit) if limit else fh.read()


def redirect_target(p):
    if os.path.getsize(p) > 4000:
        return None
    txt = read(p)
    for rx in REDIR:
        m = rx.search(txt)
        if m:
            return os.path.normpath(os.path.join(os.path.dirname(p), m.group(1).strip().split("#")[0].split("?")[0]))
    return None


def resolve(p):
    """Follow redirect stubs. Returns (final_path, redirected_from or None, is_stub)."""
    orig, seen = p, set()
    while p not in seen:
        seen.add(p)
        t = redirect_target(p)
        if not t:
            return p, (orig if p != orig else None), False
        if os.path.isdir(t):
            t = os.path.join(t, "index.html")
        if not os.path.isfile(t):
            return p, None, True
        p = t
    return p, None, True


def url_target(root, d, base, ref):
    """Browser-style resolution of ref for a page at dir d served from root ('..' clamps at root)."""
    if ref.startswith("/"):
        return os.path.join(root, posixpath.normpath(ref).lstrip("/"))
    page = "/" + os.path.relpath(d, root).replace(os.sep, "/")
    if base:
        page = posixpath.normpath(base if base.startswith("/") else posixpath.join(page, base))
    return os.path.join(root, posixpath.normpath(posixpath.join(page, ref)).lstrip("/"))


def code_hash(txt, files):
    """Hash of the html plus its directly referenced local code files (vendor/three/assets excluded)."""
    h = hashlib.sha1(txt.encode("utf-8", "ignore"))
    for f in sorted(files):
        if os.path.isfile(f) and f.endswith((".js", ".mjs", ".css")) and not re.search(r"/(vendor|assets|_shared)/|three", f):
            h.update(open(f, "rb").read())
    return h.hexdigest()[:12]


def inspect(p, stop):
    txt = read(p)
    d = os.path.dirname(p)
    refs, cdn, from_refs = [], [], set()
    for m in REFS.finditer(txt):
        r = next(g for g in m.groups() if g).strip()
        if r.startswith(("http:", "https:", "//")):
            cdn.append(r); continue
        if r.startswith(("#", "data:", "blob:", "mailto:", "javascript:", "{", "$")) or "${" in r:
            continue
        if m.group(1) is None:
            if not r.startswith((".", "/")):  # bare module specifier
                continue
            from_refs.add(r.split("?")[0])
        r = r.split("?")[0].split("#")[0]
        if r and r not in refs:
            refs.append(r)
    for im in re.finditer(r'<script[^>]*type=["\']importmap["\'][^>]*>(.*?)</script>', txt, re.S | re.I):
        try:
            for v in json.loads(im.group(1)).get("imports", {}).values():
                (cdn if v.startswith("http") else refs).append(v)
        except Exception:
            pass
    bm = re.search(r"<base\s+href=[\"']([^\"']+)", txt, re.I)
    base = bm.group(1) if bm else None
    # candidate serve roots: entry dir and ancestors up to the task folder; pick the one resolving most refs (deepest on tie)
    roots, r0 = [], d
    while True:
        roots.append(r0)
        if r0 == stop or len(r0) <= len(stop):
            break
        r0 = os.path.dirname(r0)
    best = None
    for root in roots:
        ok = sum(os.path.exists(url_target(root, d, base, r)) for r in refs)
        if best is None or ok > best[0]:
            best = (ok, root)
    root = best[1]
    tgt = {r: url_target(root, d, base, r) for r in refs}
    missing = [r for r in refs if not os.path.exists(tgt[r])]
    overlay = {}
    if missing:  # e.g. gpt6 101-130: per-round checkpoints lack assets/, which live only in ws/assets
        cands = [os.path.join(stop, "ws")] + [os.path.join(stop, x, "ws") for x in os.listdir(stop) if os.path.isdir(os.path.join(stop, x))]
        for r in list(missing):
            up = os.path.relpath(tgt[r], root)
            if up.startswith(".."):
                continue
            for c in cands:
                if os.path.exists(os.path.join(c, up)):
                    top = up.split(os.sep)[0]
                    overlay[top] = os.path.join(c, top)
                    tgt[r] = os.path.join(c, up); missing.remove(r); break
    ex = lambda r: os.path.exists(tgt[r])
    needs_build = any(re.search(r"\.(ts|tsx|jsx)$", r) for r in refs) or any(r.startswith("/src/") for r in refs)
    three = "unknown"
    tl = [r for r in refs if "three" in r.lower() and not (r in from_refs and "WebGLRenderer" in txt)]
    if tl:
        three = "local" if any(ex(r) for r in tl) else "missing"
    elif any("three" in c.lower() for c in cdn):
        three = "cdn"
    elif "WebGLRenderer" in txt:
        three = "inline"
    elif re.search(r"getContext\(\s*[\"']webgl", txt):
        three = "raw_webgl"
    else:
        for r in refs:
            if r.endswith((".js", ".mjs")) and ex(r) and os.path.isfile(tgt[r]) and "WebGLRenderer" in read(tgt[r], 8_000_000):
                three = "bundled"; break
    info = {"entry": p, "serve_root": root, "bytes": os.path.getsize(p), "three": three,
            "sha1": code_hash(txt, [tgt[r] for r in refs if ex(r)])}
    if overlay:
        info["asset_overlay"] = overlay  # mount these dirs at serve_root/<key>
    if missing:
        info["missing_refs"] = missing[:8]
    if needs_build:
        info["needs_build"] = True
    return info


# ---------------------------------------------------------------- per-folder round discovery
PATS = [  # (regex on relative posix path, priority; lower wins)
    (re.compile(r"^(?P<b>.*?)/?checkpoints/cp(?P<n>\d+)/game/index\.html$"), 0),
    (re.compile(r"^(?P<b>.*?)/?checkpoints/cp(?P<n>\d+)/game/dist/index\.html$"), 1),
    (re.compile(r"^(?P<b>.*?)/?checkpoints/cp\d+/game/rounds/cp(?P<n>\d+)/index\.html$"), 2),
    (re.compile(r"^(?P<b>.*?)/?checkpoints/cp(?P<n>\d+)/index\.html$"), 5),
    (re.compile(r"^(?P<b>.*?)/?round-(?P<n>\d+)/index\.html$"), 0),                       # deepseek
    (re.compile(r"^(?P<b>.*?)/?round-(?P<n>\d+)/artifact/rounds/cp(?P<m>\d+)/index\.html$"), 0),  # qwen
    (re.compile(r"^(?P<b>.*?)/?round-(?P<n>\d+)/artifact/dist/index\.html$"), 1),
    (re.compile(r"^(?P<b>.*?)/?round-(?P<n>\d+)/artifact/index\.html$"), 3),
    (re.compile(r"^(?P<b>.*?)/?round_workspaces/cp(?P<n>\d+)/index\.html$"), 0),          # kimi official
]
FINAL_PATS = [re.compile(r"^(?:.*/)?final/index\.html$"), re.compile(r"^(?:.*/)?ws/index\.html$")]


def walk_index(folder):
    out = []
    for root, dirs, files in os.walk(folder):
        rel = os.path.relpath(root, folder)
        # keep the per-round src/qa etc. pruned, but 'rounds' and 'round-N' dirs are fine
        dirs[:] = [x for x in dirs if not pruned(x)]
        if "index.html" in files:
            out.append("index.html" if rel == "." else f"{rel}/index.html".replace(os.sep, "/"))
    return out


def pick(cands, stop):
    """cands: list of (prio, path). Resolve redirects; choose best playable."""
    best = None
    for prio, p in sorted(set(cands)):
        final, red, stub = resolve(p)
        info = inspect(final, stop)
        info["redirect_stub"] = stub
        if red:
            info["redirected_from"] = red
        score = (stub, info.get("needs_build", False), info["three"] == "missing", bool(info.get("missing_refs")), prio)
        if best is None or score < best[0]:
            best = (score, info)
    return best[1]


def discover(folder):
    """Returns {build_rel: {round: [(prio, abspath)]}}, finals, round_map."""
    builds, finals = {}, []
    for rel in walk_index(folder):
        if any(p.match(rel) for p in FINAL_PATS):
            finals.append(os.path.join(folder, rel)); continue
        for rx, prio in PATS:
            m = rx.match(rel)
            if not m:
                continue
            if m.groupdict().get("m") and int(m.group("m")) != int(m.group("n")):
                break
            b = m.group("b")
            if "/artifact/" in rel or rx.pattern.startswith("^(?P<b>.*?)/?round-"):
                b = b or "."
            builds.setdefault(b or ".", {}).setdefault(int(m.group("n")), []).append((prio, os.path.join(folder, rel)))
            break
    rm = None
    rmp = os.path.join(folder, "round-map.json")
    if os.path.isfile(rmp):
        rm = {}
        for r in json.load(open(rmp)).get("rounds", []):
            cp = (r.get("checkpoint") or {}).get("path")
            if cp and os.path.isfile(os.path.join(folder, cp, "index.html")):
                rm[int(r["round"])] = [(0, os.path.join(folder, cp, "index.html"))]
    return builds, finals, rm


# ---------------------------------------------------------------- main
def main(args):
    configure_paths(args)
    tasks, notes = build_universe()
    unmapped = []
    for model in MODELS:
        groups = {}
        for batch, folder, path in model_folders(model):
            key = folder_key(model, batch, folder, path)
            if key not in tasks:
                unmapped.append(f"{model}/{batch}/{folder} -> {key}"); continue
            groups.setdefault(key, []).append((batch, folder, path))
        for key, folders in groups.items():
            if tasks[key]["rounds_expected"] is None:  # fallback: harness rounds-and-scoring.json
                for _, _, path in folders:
                    rs = os.path.join(path, "rounds-and-scoring.json")
                    if os.path.isfile(rs) and json.load(open(rs)).get("rounds"):
                        tasks[key]["rounds_expected"] = len(json.load(open(rs))["rounds"])
                        tasks[key]["rounds_expected_source"] = rs
                        break
            exp = tasks[key]["rounds_expected"]
            options = []  # (score, task_dir, build_rel, rounds_cands, finals, note)
            for batch, folder, path in folders:
                builds, finals, rm = discover(path)
                demo = "演示" in batch
                if rm:
                    options.append(((1, len(rm), 1, "round-map"), path, "round-map.json", rm, finals, "rounds from round-map.json (mixed builds)"))
                for b, rounds in builds.items():
                    inrange = [n for n in rounds if exp is None or 1 <= n <= exp]
                    options.append(((0 if demo else 1, len(inrange), 0, b), path, b, rounds, finals, "demo batch" if demo else ""))
                if not builds and not rm and finals:
                    options.append(((1, 0, 0, ""), path, None, {}, finals, "only final/ws entry"))
            if not options:
                tasks[key]["models"][model] = {"task_dir": folders[0][2], "build": None, "rounds": {}, "missing_rounds": list(range(1, (exp or 0) + 1)),
                                               "alternates": [], "notes": "no index.html found"}
                continue
            options.sort(key=lambda o: o[0], reverse=True)
            _, tdir, brel, rcands, finals, note = options[0]
            rounds = {str(n): pick(c, tdir) for n, c in sorted(rcands.items())}
            notes_l = [note] if note else []
            last = exp or (max(map(int, rounds)) if rounds else None)
            if last and str(last) not in rounds and finals:
                info = pick([(0, f) for f in finals], tdir)
                info["source"] = "final/ws fallback"
                rounds[str(last)] = info
                notes_l.append(f"round {last} taken from {os.path.relpath(info['entry'], tdir)}")
            elif finals:
                notes_l.append("also has final/ws entry: " + ", ".join(os.path.relpath(f, tdir) for f in finals))
            if exp:
                extra = sorted(int(n) for n in rounds if int(n) > exp)
                if extra:
                    notes_l.append(f"rounds beyond expected {exp}: {extra}")
            ks = sorted(rounds, key=int)
            same = [b for a, b in zip(ks, ks[1:]) if rounds[a]["sha1"] == rounds[b]["sha1"]]
            if same:
                notes_l.append(f"code identical to previous round (html + referenced local JS; likely carried-over/failed round): {same}")
            if "缺" in os.path.basename(tdir):
                notes_l.append(f"folder name flags missing rounds: {os.path.basename(tdir)}")
            bad = [n for n, r in rounds.items() if r["redirect_stub"] or r.get("needs_build") or r["three"] == "missing"]
            if bad:
                notes_l.append(f"problem entries (stub/needs_build/three missing): {bad}")
            rng = range(1, (exp or (max(map(int, rounds)) if rounds else 0)) + 1)
            alts = [{"task_dir": o[1], "build": (os.path.join(o[1], o[2]) if o[2] not in (None, ".", "round-map.json") else o[1]) if o[2] != "round-map.json" else os.path.join(o[1], "round-map.json"),
                     "n_rounds": o[0][1]} for o in options[1:]]
            tasks[key]["models"][model] = {
                "task_dir": tdir,
                "build": os.path.join(tdir, brel) if brel not in (None, ".", "round-map.json") else (os.path.join(tdir, brel) if brel else tdir),
                "rounds": rounds,
                "missing_rounds": [n for n in rng if str(n) not in rounds],
                "alternates": alts, "notes": "; ".join(notes_l)}

    os.makedirs(OUT, exist_ok=True)
    out = {"generated_at": datetime.datetime.now().isoformat(timespec="seconds"), "results_root": RESULTS,
           "universe_notes": notes + SPEC_NOTES, "unmapped_folders": unmapped, "tasks": dict(sorted(tasks.items()))}
    json.dump(out, open(os.path.join(OUT, "artifact_index.json"), "w"), ensure_ascii=False, indent=1)
    write_coverage(tasks, unmapped, notes + SPEC_NOTES)


def has_final(t, model):
    m = t["models"].get(model)
    exp = t["rounds_expected"]
    if not m or not exp:
        return False
    r = m["rounds"].get(str(exp))
    return bool(r) and not r["redirect_stub"] and not r.get("needs_build")


def final_suspect(t, model):
    """Final round present but its code hash equals the previous round's (carried-over, likely failed final round)."""
    exp, r = t["rounds_expected"], t["models"].get(model, {}).get("rounds", {})
    return has_final(t, model) and str(exp - 1) in r and r[str(exp)]["sha1"] == r[str(exp - 1)]["sha1"]


def write_coverage(tasks, unmapped, notes):
    L = ["# SOTA eval artifact coverage", "", f"generated {datetime.datetime.now().isoformat(timespec='seconds')}; index: artifact_index.json", "",
         "\"final\" = an entry exists for round == rounds_expected (not a redirect stub, no build step needed).",
         "\"suspect\" = that final entry's code (html + referenced local JS) is identical to the previous round's.", ""]
    sets = {"187": [k for k in tasks if k[0] == "T"], "user": [k for k in tasks if k[0] == "U"]}
    L += ["| model | 187-set final | user-set final (U002-U053) | final but suspect | tasks with any entry |", "|---|---|---|---|---|"]
    for m in MODELS:
        a = sum(has_final(tasks[k], m) for k in sets["187"]); b = sum(has_final(tasks[k], m) for k in sets["user"])
        sus = [k for k in tasks if final_suspect(tasks[k], m)]
        c = sum(bool(tasks[k]["models"].get(m, {}).get("rounds")) for k in tasks)
        L.append(f"| {m} | {a}/{len(sets['187'])} | {b}/{len(sets['user'])} | {len(sus)}{' (' + ', '.join(sus) + ')' if sus and m in SOTA else ''} | {c}/{len(tasks)} |")
    n_any = sum(any(has_final(t, m) for m in SOTA) for t in tasks.values())
    L += ["", f"Tasks with a final round from at least one of {'/'.join(SOTA)}: {n_any}/{len(tasks)}", "",
          "## Tasks where none of gpt6/opus5/kimik3/gpt5.6 has the final round", ""]
    for k, t in tasks.items():
        if not any(has_final(t, m) for m in SOTA):
            others = [m for m in MODELS if m not in SOTA and has_final(t, m)]
            partial = {m: max(map(int, t["models"][m]["rounds"])) for m in SOTA if t["models"].get(m, {}).get("rounds")}
            L.append(f"- {k} ({t['slug']}, expected {t['rounds_expected']}): final from {others or 'nobody'}; SOTA max round reached {partial or '-'}")
    L += ["", "## SOTA model folders present but final round missing", ""]
    for k, t in tasks.items():
        for m in SOTA:
            v = t["models"].get(m)
            if v and not has_final(t, m):
                L.append(f"- {k} {m}: rounds {sorted(map(int, v['rounds'])) or 'none'} of {t['rounds_expected']} ({v['notes'] or v['task_dir']})")
    null = [k for k, t in tasks.items() if not t["rounds_expected"]]
    if null:
        L += ["", f"rounds_expected unknown: {null}"]
    if unmapped or notes:
        L += ["", "## Unmapped / notes", ""] + [f"- {x}" for x in unmapped + notes]
    txt = "\n".join(L) + "\n"
    open(os.path.join(OUT, "coverage.md"), "w").write(txt)
    print(txt)


if __name__ == "__main__":
    sys.exit(main(argument_parser().parse_args()))
