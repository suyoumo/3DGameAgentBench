#!/usr/bin/env python3
"""Convert supported human-return asset packs into annotation format A.

The converter streams zip extraction, skips macOS metadata and videos, hard-links
shared assets when possible, and emits a conversion-report.json with provenance.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

FORMATS = {"auto", "cafe", "l4d", "corner", "selfcontained"}
SKIP_SUFFIXES = {".mp4", ".mov", ".m4v"}
KNOWN_TASK_SLUGS = {"求生之路": "left-4-dead"}


def zip_name(info: zipfile.ZipInfo) -> str:
    if info.flag_bits & 0x800:
        return info.filename
    for encoding in ("utf-8", "gbk"):
        try:
            return info.filename.encode("cp437").decode(encoding)
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return info.filename


def ignored(path: PurePosixPath) -> bool:
    return any(part == "__MACOSX" or part == ".DS_Store" or part.startswith("._") for part in path.parts)


def extract_zip(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True)
    with zipfile.ZipFile(source) as archive:
        for info in archive.infolist():
            member = PurePosixPath(zip_name(info).replace("\\", "/"))
            if ignored(member) or member.suffix.lower() in SKIP_SUFFIXES:
                continue
            if member.is_absolute() or any(part in {"", ".", ".."} for part in member.parts):
                raise ValueError(f"Unsafe archive member: {member}")
            if stat.S_ISLNK(info.external_attr >> 16):
                raise ValueError(f"Archive symlink is not allowed: {member}")
            target = (destination / Path(*member.parts)).resolve()
            if not target.is_relative_to(destination.resolve()):
                raise ValueError(f"Unsafe archive member: {member}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as incoming, target.open("wb") as outgoing:
                    shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)


def content_root(extracted: Path) -> Path:
    children = [path for path in extracted.iterdir() if path.name != "__MACOSX"]
    return children[0] if len(children) == 1 and children[0].is_dir() else extracted


def detect_format(root: Path) -> str:
    if any(root.rglob("package.json")) and (root / "builds").is_dir():
        return "format-a"
    if (root / "validation-runs").is_dir():
        return "corner"
    if (root / "rounds").is_dir() and any(entry_html(path) for path in (root / "rounds").glob("cp*") if path.is_dir()):
        named_rounds = any(
            path.is_dir() and path.name not in {"rounds", "prompts", "supporting_materials"}
            and any(entry_html(round_dir) for round_dir in (path / "rounds").glob("cp*") if round_dir.is_dir())
            for path in root.iterdir()
        )
        has_external_assets = (root / "assets").is_dir() or any(root.rglob("*.glb"))
        if named_rounds and not has_external_assets:
            return "selfcontained"
    if (root / "models").is_dir() and (root / "rounds" / "assets").is_dir():
        return "l4d"
    if (root / "rouds").is_dir() or (root / "kimi_k3" / "rouds").is_dir():
        return "cafe"
    raise ValueError(f"Cannot detect source format under {root}")


def slug(value: str, fallback: str = "model") -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-.")
    return value or fallback


def task_slug(title: str) -> str:
    if title in KNOWN_TASK_SLUGS:
        return KNOWN_TASK_SLUGS[title]
    digest = hashlib.sha256(title.encode("utf-8")).hexdigest()[:10]
    return slug(title.lower(), fallback=f"task-{digest}")


def entry_html(round_dir: Path) -> Path | None:
    canonical = round_dir / "index.html"
    if canonical.is_file():
        return canonical
    candidates = sorted(
        (path for path in round_dir.glob("*.html") if path.is_file()),
        key=lambda path: (not path.name.lower().startswith("index"), path.name.lower()),
    )
    return candidates[0] if candidates else None


def copy_file(source: Path, target: Path, link_cache: dict[Path, Path]) -> None:
    """Materialize a source once, then hard-link all repeated references.

    Zip extraction commonly happens on a different filesystem from the output, so
    hard-linking directly from the extracted source can fail with EXDEV. The first
    reference is copied in that case; subsequent references link to that
    destination-local canonical file and therefore remain one physical entity.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    key = source.resolve()
    canonical = link_cache.get(key)
    if canonical is not None and canonical.is_file():
        try:
            target.hardlink_to(canonical)
            return
        except OSError:
            pass
    try:
        target.hardlink_to(source)
    except OSError:
        shutil.copy2(source, target)
    link_cache[key] = target


def copy_tree(
    source: Path | None,
    destination: Path,
    link_cache: dict[Path, Path] | None = None,
) -> None:
    if source is None or not source.is_dir():
        return
    cache = link_cache if link_cache is not None else {}
    destination.mkdir(parents=True, exist_ok=True)
    for path in source.rglob("*"):
        relative = path.relative_to(source)
        target = destination / relative
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif path.suffix.lower() not in SKIP_SUFFIXES:
            copy_file(path, target, cache)


def storage_metrics(root: Path) -> dict:
    files = [path for path in root.rglob("*") if path.is_file()]
    inode_sizes: dict[tuple[int, int], int] = {}
    inode_blocks: dict[tuple[int, int], int] = {}
    for path in files:
        info = path.stat()
        key = (info.st_dev, info.st_ino)
        inode_sizes.setdefault(key, info.st_size)
        inode_blocks.setdefault(key, info.st_blocks * 512)

    glb_files = [path for path in files if path.suffix.lower() == ".glb"]
    glb_inodes = {(path.stat().st_dev, path.stat().st_ino) for path in glb_files}
    return {
        "product_file_references": len(files),
        "product_logical_bytes": sum(path.stat().st_size for path in files),
        "product_unique_entities": len(inode_sizes),
        "product_unique_entity_bytes": sum(inode_sizes.values()),
        "product_allocated_bytes": sum(inode_blocks.values()),
        "glb_references": len(glb_files),
        "glb_unique_entities": len(glb_inodes),
        "glb_unique_entity_bytes": sum(inode_sizes[key] for key in glb_inodes),
        "deduplicated_references": len(files) - len(inode_sizes),
        "strategy": "destination-local canonical file plus hard links for repeated references",
    }


def markdown_tables(text: str) -> list[tuple[str, list[str], list[list[str]]]]:
    """Return tables with their nearest Markdown section heading."""
    tables = []
    lines = text.splitlines()
    index = 0
    heading = ""
    while index + 1 < len(lines):
        heading_match = re.match(r"^\s*#{1,6}\s+(.+?)\s*$", lines[index])
        if heading_match:
            heading = heading_match.group(1).strip()
        if lines[index].lstrip().startswith("|") and re.match(r"^\s*\|?\s*:?-{3,}", lines[index + 1]):
            header = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
            rows = []
            index += 2
            while index < len(lines) and lines[index].lstrip().startswith("|"):
                rows.append([cell.strip() for cell in lines[index].strip().strip("|").split("|")])
                index += 1
            tables.append((heading, header, rows))
            continue
        index += 1
    return tables


def _table_language(heading: str, header: list[str]) -> str | None:
    heading_folded = heading.casefold()
    if "中文" in heading or "chinese" in heading_folded:
        return "zh"
    if "english" in heading_folded or "英文" in heading:
        return "en"
    header_text = " ".join(header)
    chinese_chars = len(re.findall(r"[\u3400-\u9fff]", header_text))
    latin_words = len(re.findall(r"[A-Za-z]{3,}", header_text))
    if chinese_chars:
        return "zh"
    if latin_words:
        return "en"
    return None


def _points_from_table(header: list[str], rows: list[list[str]], round_number: int, sequence_start: int) -> list[dict]:
    lowered = [cell.lower() for cell in header]
    id_index = next((i for i, cell in enumerate(lowered) if cell in {"id", "#", "编号", "criterion"}), 0)
    type_index = next((i for i, cell in enumerate(lowered) if "类型" in cell), None)
    criterion_index = next((i for i, cell in enumerate(lowered) if cell != "criterion" and any(key in cell for key in ("评分点", "capability", "功能", "能力"))), None)
    if criterion_index is None:
        criterion_index = next((i for i, cell in enumerate(lowered) if cell == "criterion"), None)
    condition_index = next((i for i, cell in enumerate(lowered) if any(key in cell for key in ("怎么算对", "通过条件", "pass condition", "严格通过"))), None)
    if criterion_index is None and condition_index is None:
        return []
    points = []
    for row in rows:
        indices = [i for i in (id_index, criterion_index, condition_index) if i is not None]
        if len(row) <= max(indices):
            continue
        sequence = sequence_start + len(points) + 1
        raw_id = row[id_index].strip().strip("`")
        point_id = raw_id if re.match(r"(?i)^(?:r?\d+[-_.]?\d*|c\d+_[a-z0-9_]+)$", raw_id) else f"r{round_number}-{sequence:02d}"
        operation = row[criterion_index].strip() if criterion_index is not None else row[condition_index].strip()
        expected = row[condition_index].strip() if condition_index is not None else operation
        if not operation:
            operation = expected or f"检查评分点 {sequence}"
        if not expected:
            expected = operation
        raw_type = row[type_index] if type_index is not None and type_index < len(row) else ""
        category = "remove" if any(word in raw_type.lower() for word in ("移除", "remove", "不应")) else "modify" if any(word in raw_type.lower() for word in ("修改", "修订", "modify")) else "new"
        points.append({
            "id": point_id, "point_id": point_id, "position": sequence - 1,
            "category": category, "operation": operation, "expected_result": expected,
        })
    return points


def ensure_unique_point_ids(points: list[dict], warnings: list[str], context: str) -> list[dict]:
    counts: dict[str, int] = {}
    renamed: list[str] = []
    for position, point in enumerate(points):
        original = str(point["point_id"])
        counts[original] = counts.get(original, 0) + 1
        if counts[original] > 1:
            replacement = f"{original}#{counts[original]}"
            while replacement in counts:
                counts[original] += 1
                replacement = f"{original}#{counts[original]}"
            point["point_id"] = replacement
            point["id"] = replacement
            renamed.append(f"{original}->{replacement}")
        counts[str(point["point_id"])] = 1
        point["position"] = position
    if renamed:
        warnings.append(f"{context}: duplicate point_id values were disambiguated ({', '.join(renamed)})")
    return points


def score_points_from_markdown(
    text: str,
    round_number: int,
    warnings: list[str] | None = None,
) -> list[dict]:
    notices = warnings if warnings is not None else []
    candidates: list[tuple[str | None, str, list[dict]]] = []
    sequence = 0
    for heading, header, rows in markdown_tables(text):
        table_points = _points_from_table(header, rows, round_number, sequence)
        if not table_points:
            continue
        candidates.append((_table_language(heading, header), heading, table_points))
        sequence += len(table_points)

    chinese = [item for language, _, points in candidates if language == "zh" for item in points]
    english = [item for language, _, points in candidates if language == "en" for item in points]
    chinese_ids = [str(point["point_id"]) for point in chinese]
    english_ids = [str(point["point_id"]) for point in english]
    if chinese and english and chinese_ids == english_ids:
        english_by_id = {str(point["point_id"]): point for point in english}
        for point in chinese:
            translated = english_by_id[str(point["point_id"])]
            point["operation_en"] = translated["operation"]
            point["expected_result_en"] = translated["expected_result"]
        notices.append(
            f"round {round_number}: matching bilingual scoring tables detected; selected Chinese criteria "
            f"({len(chinese)} points) and preserved English text"
        )
        points = chinese
    else:
        points = [point for _, _, table_points in candidates for point in table_points]
        if chinese and english:
            notices.append(
                f"round {round_number}: Chinese/English scoring tables did not share the same ordered IDs; "
                "retained all criteria before point_id disambiguation"
            )
    return ensure_unique_point_ids(points, notices, f"round {round_number}")


def section_for_round(text: str, round_number: int) -> str:
    pattern = re.compile(rf"(?im)^##+\s*(?:第\s*{round_number}\s*轮|Round\s*{round_number}\b).*?$(.*?)(?=^##+\s*(?:第\s*\d+\s*轮|Round\s*\d+\b)|\Z)", re.S)
    match = pattern.search(text)
    return match.group(0) if match else text


def prompt_text(root: Path, number: int) -> str:
    candidates = list(root.glob(f"prompts/c{number}*"))
    if not candidates:
        return f"Round {number}"
    return candidates[0].read_text(encoding="utf-8", errors="replace")


def scoring_for(
    root: Path,
    fmt: str,
    round_number: int,
    warnings: list[str] | None = None,
) -> tuple[list[dict], str, str]:
    notices = warnings if warnings is not None else []
    if fmt in {"cafe", "selfcontained"}:
        if fmt == "selfcontained":
            cumulative = next(iter(root.glob("final_cumulative_evaluation*.md")), None)
            if cumulative:
                all_points = score_points_from_markdown(
                    cumulative.read_text(encoding="utf-8", errors="replace"), round_number, notices,
                )
                points = [point for point in all_points if point["point_id"].lower().startswith(f"c{round_number}_")]
                if points:
                    for position, point in enumerate(points):
                        point["position"] = position
                    return points, str(cumulative.relative_to(root)), "high-cumulative"
        paths = list(root.glob(f"c{round_number}_evaluation*.md"))
        source = paths[0] if paths else None
        text = source.read_text(encoding="utf-8", errors="replace") if source else ""
    elif fmt == "corner":
        source = root / "evaluation" / "ROUND_RUBRICS_V4.md"
        text = section_for_round(source.read_text(encoding="utf-8", errors="replace"), round_number)
    else:
        paths = sorted((root / "scores").glob("score_*.md"))
        source = paths[0] if paths else None
        text = section_for_round(source.read_text(encoding="utf-8", errors="replace"), round_number) if source else ""
    points = score_points_from_markdown(text, round_number, notices)
    if not points:
        points = [{
            "id": f"r{round_number}-01", "point_id": f"r{round_number}-01", "position": 0,
            "category": "source-missing",
            "operation": f"⚠ 第 {round_number} 轮评分点来源缺失，仅提供占位检查",
            "expected_result": "请对照本轮 prompt 人工补充检查；转换报告已标记来源缺失",
            "source_missing": True,
        }]
        confidence = "fallback"
    else:
        confidence = "high" if fmt == "corner" else "medium"
    return points, str(source.relative_to(root)) if source else "generated", confidence


def playable_rounds(rounds_dir: Path) -> list[Path]:
    return sorted(
        (path for path in rounds_dir.glob("cp*") if path.is_dir() and entry_html(path)),
        key=lambda path: int(path.name[2:]),
    )


def infer_root_model(root: Path) -> str:
    candidates = list((root / "supporting_materials").glob("*")) if (root / "supporting_materials").is_dir() else []
    candidates += list(root.glob("README*")) + list(root.glob("*evaluation*.md"))
    text = "\n".join(path.name + "\n" + path.read_text(encoding="utf-8", errors="replace")[:20000] for path in candidates if path.is_file())
    if re.search(r"GPT[- ]?5\.6[- ]?Sol", text, re.I):
        return "gpt-5.6-sol"
    return "model-01-root"


def models_and_rounds(root: Path, fmt: str) -> list[tuple[str, Path, list[Path], Path | None]]:
    result = []
    if fmt == "cafe":
        specs = [("gpt-5.6-sol", root / "rouds", root / "assets"), ("kimi-k3", root / "kimi_k3" / "rouds", None)]
        for name, rounds_dir, assets in specs:
            rounds = playable_rounds(rounds_dir)
            if rounds:
                result.append((name, rounds_dir, rounds, assets))
    elif fmt == "selfcontained":
        root_rounds = root / "rounds"
        rounds = playable_rounds(root_rounds)
        if rounds:
            result.append((infer_root_model(root), root_rounds, rounds, None))
        for model in sorted(
            path for path in root.iterdir()
            if path.is_dir() and path.name not in {"rounds", "prompts", "supporting_materials"}
        ):
            model_rounds = model / "rounds"
            rounds = playable_rounds(model_rounds)
            if rounds:
                result.append((model.name, model_rounds, rounds, None))
    elif fmt == "l4d":
        for model in sorted(path for path in (root / "models").iterdir() if path.is_dir()):
            rounds = playable_rounds(model)
            if rounds:
                result.append((model.name, model, rounds, root / "rounds" / "assets"))
    else:
        for model in sorted(path for path in (root / "validation-runs").iterdir() if path.is_dir()):
            rounds_dir = model / "rounds"
            rounds = playable_rounds(rounds_dir)
            if rounds:
                result.append((model.name, rounds_dir, rounds, model / "assets"))
    return result


def convert(root: Path, output: Path, fmt: str) -> Path:
    detected = detect_format(root) if fmt == "auto" else fmt
    link_cache: dict[Path, Path] = {}
    if detected == "format-a":
        copy_tree(root, output, link_cache)
        return output
    if detected not in FORMATS - {"auto"}:
        raise ValueError(f"Unsupported format: {detected}")
    specs = models_and_rounds(root, detected)
    if not specs:
        raise ValueError(f"No playable models found for {detected}")
    task_id = task_slug(root.name)
    task_dir = output / task_id
    task_dir.mkdir(parents=True, exist_ok=False)
    round_numbers = sorted({int(round_dir.name[2:]) for _, _, rounds, _ in specs for round_dir in rounds})
    rounds_doc = []
    report_rounds = []
    warnings: list[str] = []
    for position, number in enumerate(round_numbers):
        round_warnings: list[str] = []
        points, scoring_source, confidence = scoring_for(root, detected, number, round_warnings)
        warnings.extend(round_warnings)
        rounds_doc.append({
            "id": f"round-{number}", "position": position,
            "turn_type": "build" if number == 1 else "modify",
            "prompt": prompt_text(root, number), "scoring_points": points,
        })
        report_rounds.append({
            "round": number, "source": scoring_source, "confidence": confidence,
            "points": len(points),
            "source_missing": confidence == "fallback",
            "warnings": round_warnings,
            "warning": "Source scoring points missing; generated one placeholder" if confidence == "fallback" else ("; ".join(round_warnings) or None),
        })
    builds = []
    entry_fallbacks = []
    model_round_sets = {model_name: [int(path.name[2:]) for path in rounds] for model_name, _, rounds, _ in specs}
    unique_round_sets = {tuple(numbers) for numbers in model_round_sets.values()}
    if len(unique_round_sets) != 1:
        warnings.append(f"Cross-model round mismatch: {model_round_sets}")
    for build_number, (model_name, _, source_rounds, shared_assets) in enumerate(specs, 1):
        model_slug = f"{build_number:03d}-{slug(model_name)}"
        build_root = task_dir / "builds" / model_slug
        available = []
        for source_round in source_rounds:
            number = int(source_round.name[2:])
            checkpoint = build_root / "checkpoints" / f"cp{number}"
            game = checkpoint / "game"
            target_round = game / "rounds" / f"cp{number}"
            copy_tree(source_round, target_round, link_cache)
            source_entry = entry_html(source_round)
            if source_entry is None:
                raise ValueError(f"Missing HTML entry in {source_round}")
            if source_entry.name != "index.html":
                shutil.copy2(source_entry, target_round / "index.html")
                entry_fallbacks.append({
                    "model": model_name, "round": number,
                    "source_entry": source_entry.name, "normalized_entry": "index.html",
                })
            if detected == "cafe":
                own_assets = source_round / "assets"
                assets_source = own_assets if own_assets.is_dir() else shared_assets
                copy_tree(assets_source, game / "assets", link_cache)
                copy_tree(assets_source, target_round / "assets", link_cache)
                copy_tree(assets_source, target_round, link_cache)
            elif detected in {"l4d", "corner"}:
                # Source HTML uses ../../assets/... from the round directory,
                # which resolves to game/assets after conversion. A second copy
                # inside target_round was redundant and doubled every GLB ref.
                copy_tree(shared_assets, game / "assets", link_cache)
            if detected == "l4d":
                for filename in ("three.min.js", "GLTFLoader.js"):
                    source_file = root / "models" / filename
                    if source_file.is_file():
                        copy_file(source_file, game / filename, link_cache)
            checkpoint.mkdir(parents=True, exist_ok=True)
            (checkpoint / "checkpoint.json").write_text(json.dumps({
                "entry_path": f"rounds/cp{number}/index.html",
                "round_position": number,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            available.append(number)
        builds.append({
            "adapter_id": model_name, "number": build_number,
            "path": f"builds/{model_slug}", "rounds": len(available), "checkpoints": len(available),
        })
    (task_dir / "package.json").write_text(json.dumps({
        "format": "arena-authoring-task-package", "version": 1, "builds": builds,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (task_dir / "task.json").write_text(json.dumps({
        "id": task_id, "title": root.name,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (task_dir / "rounds-and-scoring.json").write_text(json.dumps({
        "rounds": rounds_doc,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = task_dir / "conversion-report.json"
    report = {
        "source_format": detected,
        "asset_strategy": "destination-local canonical file with hard-linked repeated references",
        "network_requirement": "cafe keeps source CDN importmaps; l4d/corner/selfcontained are local",
        "models": [name for name, *_ in specs],
        "model_round_sets": model_round_sets,
        "round_sets_consistent": len(unique_round_sets) == 1,
        "warnings": warnings,
        "entry_fallbacks": entry_fallbacks,
        "rounds": report_rounds,
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["storage"] = storage_metrics(task_dir)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return task_dir


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Source zip or extracted directory")
    parser.add_argument("output", type=Path, help="New output directory")
    parser.add_argument("--format", choices=sorted(FORMATS), default="auto")
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit(f"Output already exists: {args.output}")
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if args.source.is_dir():
        result = convert(args.source.resolve(), output, args.format)
    else:
        # Keep extraction beside the output so direct hard links are possible.
        # Repeated output references still use a destination-local canonical
        # hard link when the source is on another filesystem.
        with tempfile.TemporaryDirectory(prefix="asset-pack-", dir=output.parent) as temp:
            extracted = Path(temp) / "source"
            extract_zip(args.source.resolve(), extracted)
            result = convert(content_root(extracted), output, args.format)
    report = json.loads((result / "conversion-report.json").read_text()) if (result / "conversion-report.json").is_file() else {}
    print(json.dumps({"output": str(result), "format": report.get("source_format", args.format), "report": report}, ensure_ascii=False))


if __name__ == "__main__":
    main()
