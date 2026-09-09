from __future__ import annotations

import copy
import json
import re
import tempfile
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from .scoring import objective_score, score_text


BUNDLE_VERSION = "annotation-bundle-v1"
DIMENSION_LABELS = {
    "visual": "画面",
    "audio": "音频",
    "gameplay": "游戏性（功能）",
    "controls": "操作体验",
    "appeal": "吸引力",
}
VERDICT_LABELS = {"pass": "通过", "partial": "部分通过", "fail": "不通过", "unknown": "无法判断", None: "未评"}
KIND_NAMES = {
    "screenshot": ("screenshot", ".png"),
    "video": ("video", ".webm"),
    "inputlog": ("input", ".json"),
    "session_video": ("session", ".webm"),
    "session_inputlog": ("session-inputlog", ".json"),
}


def safe_segment(value: object, *, limit: int = 80) -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or ""))
    text = re.sub(r"[-_.]{2,}", "-", text).strip("-._")
    return (text[:limit].rstrip("-._") or "unnamed")


class UniqueNames:
    def __init__(self) -> None:
        self.used: set[str] = set()

    def allocate(self, value: object, *, limit: int = 80) -> str:
        base = safe_segment(value, limit=limit)
        candidate = base
        suffix = 2
        while candidate.lower() in self.used:
            marker = f"-{suffix}"
            candidate = f"{base[: max(1, limit - len(marker))].rstrip('-._')}{marker}"
            suffix += 1
        self.used.add(candidate.lower())
        return candidate


def _parse_time(value: object) -> datetime:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)


def _pair_evidence(items: list[dict]) -> list[list[dict]]:
    ordered = sorted(items, key=lambda item: (_parse_time(item.get("created_at")), item.get("id", "")))
    inputs = [item for item in ordered if item.get("kind") == "inputlog"]
    paired_inputs: set[str] = set()
    pairs: dict[str, dict] = {}
    for video in (item for item in ordered if item.get("kind") == "video"):
        candidates = []
        for input_item in inputs:
            if input_item.get("id") in paired_inputs:
                continue
            if video.get("duration_ms") != input_item.get("duration_ms"):
                continue
            distance = abs((_parse_time(video.get("created_at")) - _parse_time(input_item.get("created_at"))).total_seconds())
            if distance <= 10:
                candidates.append((distance, input_item))
        if candidates:
            _, match = min(candidates, key=lambda pair: (pair[0], _parse_time(pair[1].get("created_at"))))
            paired_inputs.add(str(match.get("id")))
            pairs[str(video.get("id"))] = match

    groups: list[list[dict]] = []
    consumed: set[str] = set()
    for item in ordered:
        item_id = str(item.get("id"))
        if item_id in consumed or item_id in paired_inputs:
            continue
        if item.get("kind") == "video" and item_id in pairs:
            match = pairs[item_id]
            groups.append([item, match])
            consumed.add(str(match.get("id")))
        else:
            groups.append([item])
        consumed.add(item_id)
    return groups


def _md(value: object) -> str:
    return str(value if value not in (None, "") else "—").replace("|", "\\|").replace("\n", "<br>")


def _substantive(note: object) -> bool:
    text = str(note or "").strip()
    return len(text) >= 10 and bool(re.sub(r"[\s\W_]+", "", text))


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")


def _write_text(archive: zipfile.ZipFile, path: PurePosixPath, text: str) -> None:
    archive.writestr(path.as_posix(), text.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)


def _copy_evidence(
    archive: zipfile.ZipFile,
    evidence: dict,
    relative_path: PurePosixPath,
    quality_issues: dict[str, set[str]],
) -> tuple[int, bool]:
    source = Path(str(evidence.pop("abs_path", evidence.get("source_abs_path", ""))))
    evidence["source_abs_path"] = str(source)
    evidence.pop("url", None)
    evidence["rel_path"] = PurePosixPath(*relative_path.parts[1:]).as_posix()
    exists = source.is_file()
    evidence["missing"] = not exists
    if not exists:
        location = PurePosixPath(*relative_path.parts[1:-1]).as_posix()
        quality_issues["严重"].add(
            f"`{location}`：证据文件缺失（数据库记录存在，但导出机器上找不到 `{relative_path.name}`）"
        )
        return 0, False
    archive.write(source, relative_path.as_posix(), compress_type=zipfile.ZIP_STORED)
    return source.stat().st_size, True


def _timecode(value: object) -> str:
    seconds = max(0, int(value or 0) // 1000)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _round_markdown(round_data: dict) -> str:
    lines = [
        f"# 第 {round_data['number']} 轮评分",
        "",
        f"- 轮次类型：{_md(round_data.get('turn_type'))}",
        f"- 原始需求：见 [`_prompt.md`](./_prompt.md)",
        f"- 本轮分数：**{score_text(round_data.get('score') or objective_score(point.get('verdict') for point in round_data['scoring_points']))}**",
        "",
    ]
    for index, point in enumerate(round_data["scoring_points"], 1):
        evidence_items = [item for item in point.get("evidence", []) if item.get("rel_path")]
        evidence_links = []
        for item in evidence_items:
            path = PurePosixPath(item["rel_path"])
            evidence_links.append(
                f"`{path.name}`（缺失）" if item.get("missing")
                else f"[`{path.name}`](./{path.parent.name}/{path.name})"
            )
        for clip in point.get("clips", []):
            round_source = str(clip.get("source_rel_path") or "").removeprefix("../")
            evidence_links.append(
                f"整场录像 [`{round_source}`](./{round_source}) "
                f"的 {_timecode(clip.get('start_ms'))}–{_timecode(clip.get('end_ms'))}"
            )
        lines.extend([
            f"## {index:02d}. `{point['point_id']}`",
            "",
            f"- 类别：{_md(point.get('category'))}",
            f"- 怎么测：{_md(point.get('operation'))}",
            f"- 通过标准：{_md(point.get('expected_result'))}",
            f"- 判定：**{VERDICT_LABELS.get(point.get('verdict'), '未评')}**",
            f"- 备注：{_md(point.get('note'))}",
            f"- 原因类别：{_md(point.get('note_category'))}",
            "- 证据：" + ("、".join(evidence_links) if evidence_links else "无"),
            "",
        ])
    if round_data.get("unbound_evidence"):
        lines.extend(["## 游离证据", "", "以下文件未绑定到当前评分点，请人工核对："])
        lines.extend(f"- `{item.get('rel_path')}`" for item in round_data["unbound_evidence"])
        lines.append("")
    return "\n".join(lines)


def _model_markdown(model: dict) -> str:
    lines = [
        f"# 模型 `{model['model_build']}`",
        "",
        f"- 显示名称：{_md(model.get('adapter_id'))}",
        "",
        "| 轮次 | 分数 | 通过 | 部分通过 | 不通过 | 无法判断 | 未评/待补充 |",
        "|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for round_data in model["rounds"]:
        counts = Counter(point.get("verdict") for point in round_data["scoring_points"])
        pending = sum(bool(point.get("bundle_issues")) or point.get("verdict") is None for point in round_data["scoring_points"])
        score = round_data.get("score") or objective_score(point.get("verdict") for point in round_data["scoring_points"])
        lines.append(f"| cp{round_data['number']} | {score_text(score)} | {counts['pass']} | {counts['partial']} | {counts['fail']} | {counts['unknown']} | {pending} |")
    model_score = model.get("score") or objective_score(point.get("verdict") for item in model["rounds"] for point in item["scoring_points"])
    lines.extend(["", f"**模型总分：{score_text(model_score)}**", ""])
    return "\n".join(lines)


def _task_markdown(task: dict) -> str:
    subjective = task.get("subjective") or {}
    summary = {row["model_build"]: row for row in subjective.get("summary", [])}
    dimensions = subjective.get("dimensions", {})
    lines = [
        f"# {task.get('title') or task['task_id']}",
        "",
        f"- 原始 task_id：`{task['task_id']}`",
        f"- 模型数：{len(task['models'])}",
        f"- 模型清单：{', '.join(f'`{model["model_build"]}`（{model.get("adapter_id", "")}）' for model in task['models'])}",
        "",
        "## 客观评分汇总",
        "",
        f"- 本题总分：**{score_text(task.get('score') or objective_score(point.get('verdict') for model in task['models'] for item in model['rounds'] for point in item['scoring_points']))}**",
        "",
        "| 模型 | 分数 | 通过 | 部分通过 | 不通过 | 无法判断 | 未评 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for model in task["models"]:
        points = [point for round_data in model["rounds"] for point in round_data["scoring_points"]]
        counts = Counter(point.get("verdict") for point in points)
        score = model.get("score") or objective_score(point.get("verdict") for point in points)
        lines.append(f"| `{model['model_build']}` | {score_text(score)} | {counts['pass']} | {counts['partial']} | {counts['fail']} | {counts['unknown']} | {counts[None]} |")
    lines.extend(["", "## 主观评分", "", "| 模型 | 画面 | 音频 | 游戏性 | 操作体验 | 吸引力 | 均分 | 排名 |", "|---|---:|---:|---:|---:|---:|---:|---:|"])
    for model in task["models"]:
        row = summary.get(model["model_build"], {})
        scores = row.get("scores", {})
        lines.append("| " + " | ".join([
            f"`{model['model_build']}`",
            *[_md(scores.get(key)) for key in DIMENSION_LABELS],
            _md(row.get("average")),
            _md(row.get("rank")),
        ]) + " |")
    lines.extend(["", "### 横向理由", ""])
    for key, label in DIMENSION_LABELS.items():
        lines.append(f"- **{label}**：{_md(dimensions.get(key, {}).get('reason'))}")
    conclusion = subjective.get("conclusion", {})
    lines.extend([
        "", "### 最终结论", "",
        f"- 最佳模型：{_md(conclusion.get('best_model'))}",
        f"- 一句话原因：{_md(conclusion.get('best_reason'))}",
        f"- 其他模型主要不足：{_md(conclusion.get('other_weaknesses'))}",
        f"- 客观评分未体现差异：{_md(conclusion.get('objective_gap'))}",
        f"- 其他备注：{_md(conclusion.get('other_notes'))}",
        "",
    ])
    return "\n".join(lines)


def create_annotation_bundle(payload: dict, *, output_dir: Path) -> tuple[Path, str, dict]:
    document = copy.deepcopy(payload)
    exported_at = datetime.now(timezone.utc)
    pack_id = str(document["pack"]["id"])
    annotator = str(document["annotator"])
    scope = document.get("scope") or {
        "selected_tasks": [task["task_id"] for task in document["tasks"]],
        "omitted_tasks": [],
        "total_tasks_in_pack": len(document["tasks"]),
        "partial": False,
    }
    scope_name = (
        f"-{len(scope['selected_tasks'])}of{scope['total_tasks_in_pack']}tasks"
        if scope.get("partial") else ""
    )
    root_name = f"annotation-{safe_segment(pack_id)}-{safe_segment(annotator)}{scope_name}-{exported_at.astimezone().strftime('%Y%m%d-%H%M')}"
    output_dir.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(prefix=f"{root_name}-", suffix=".zip", dir=output_dir, delete=False)
    handle.close()
    archive_path = Path(handle.name)
    quality_issues: dict[str, set[str]] = {"严重": set(), "提示": set()}
    completion_rows: list[dict] = []
    unrated_paths: list[str] = []
    evidence_bytes = 0
    evidence_count = 0
    video_count = 0
    missing_count = 0
    verdict_counts: Counter = Counter()
    excluded_session_count = 0
    excluded_session_bytes = 0

    document["bundle_version"] = BUNDLE_VERSION
    document["exported_at"] = exported_at.isoformat()
    document["source_pack_root"] = document.pop("pack_root", None)
    document["source_evidence_root"] = document.pop("evidence_root", None)
    unbound_map: dict[tuple[str, str, int], list[dict]] = {}
    for item in document.pop("unbound_evidence", []):
        key = (str(item.get("task_id")), str(item.get("model_build")), int(item.get("round_position", -1)))
        unbound_map.setdefault(key, []).append(item)

    try:
        with zipfile.ZipFile(archive_path, "w", allowZip64=True) as archive:
            root = PurePosixPath(root_name)
            task_names = UniqueNames()
            for task in document["tasks"]:
                task_dir = root / task_names.allocate(task["task_id"])
                model_names = UniqueNames()
                model_dirs: dict[str, PurePosixPath] = {}
                for model in task["models"]:
                    model_dir = task_dir / model_names.allocate(model["model_build"])
                    model_dirs[model["model_build"]] = model_dir
                    for round_data in model["rounds"]:
                        excluded_session_count += int(round_data.get("excluded_unreferenced_sessions", 0))
                        excluded_session_bytes += int(round_data.get("excluded_unreferenced_session_bytes", 0))
                        round_dir = model_dir / f"cp{round_data['number']}"
                        _write_text(archive, round_dir / "_prompt.md", f"# 第 {round_data['number']} 轮原始需求\n\n{round_data.get('prompt') or '（未提供原始需求文本）'}\n")
                        session_dir = round_dir / "_session"
                        session_map: dict[str, dict] = {}
                        session_videos = [item for item in round_data.get("session_evidence", []) if item.get("kind") == "session_video"]
                        session_logs = [item for item in round_data.get("session_evidence", []) if item.get("kind") == "session_inputlog"]
                        for session_index, video in enumerate(sorted(session_videos, key=lambda item: (_parse_time(item.get("created_at")), item.get("id", ""))), 1):
                            video_relative = session_dir / f"session-{session_index:02d}.webm"
                            size, exists = _copy_evidence(archive, video, video_relative, quality_issues)
                            evidence_bytes += size
                            evidence_count += int(exists)
                            missing_count += int(not exists)
                            video_count += int(exists)
                            video["session_rel_path"] = PurePosixPath(*video_relative.parts[1:]).as_posix()
                            session_map[str(video.get("id"))] = video
                            matching_logs = [item for item in session_logs if item.get("duration_ms") == video.get("duration_ms") and abs((_parse_time(item.get("created_at")) - _parse_time(video.get("created_at"))).total_seconds()) <= 10]
                            if matching_logs:
                                session_log = min(matching_logs, key=lambda item: abs((_parse_time(item.get("created_at")) - _parse_time(video.get("created_at"))).total_seconds()))
                                log_relative = session_dir / f"session-{session_index:02d}-inputlog.json"
                                log_size, log_exists = _copy_evidence(archive, session_log, log_relative, quality_issues)
                                evidence_bytes += log_size
                                evidence_count += int(log_exists)
                                missing_count += int(not log_exists)
                                session_logs.remove(session_log)
                        point_names = UniqueNames()
                        evaluated_in_round = 0
                        for point_index, point in enumerate(round_data["scoring_points"], 1):
                            verdict_counts[point.get("verdict")] += 1
                            point_slug = point_names.allocate(f"{point_index:02d}-{point['point_id']}")
                            point_dir = round_dir / point_slug
                            point_ref = PurePosixPath(*point_dir.parts[1:]).as_posix()
                            point_issues: list[str] = []
                            original_evidence = point.get("evidence", [])
                            has_available_evidence = False
                            if point.get("verdict") is None:
                                point_issues.append("未评")
                                unrated_paths.append(point_ref)
                            else:
                                evaluated_in_round += 1
                            if point.get("verdict") in {"partial", "fail", "unknown"} and not _substantive(point.get("note")):
                                point_issues.append("备注不合格")
                                quality_issues["严重"].add(f"`{point_ref}`：备注疑似过短或敷衍")
                            if point.get("verdict") in {"partial", "fail"} and not original_evidence and not point.get("clips"):
                                label = VERDICT_LABELS[point.get("verdict")]
                                point_issues.append(f"{label}但无证据")
                                quality_issues["严重"].add(f"`{point_ref}`：{label}但无证据")
                            if point.get("verdict") == "unknown" and point.get("note_category") == "其他" and len(str(point.get("note") or "").strip()) < 20:
                                point_issues.append("其他原因说明单薄")
                                quality_issues["提示"].add(f"`{point_ref}`：无法判断选择“其他”，但说明较单薄")
                            for item in original_evidence:
                                if item.get("kind") == "video" and (item.get("duration_ms") or 0) < 3000:
                                    point_issues.append("录屏短于 3 秒")
                                    quality_issues["提示"].add(f"`{point_ref}`：录屏短于 3 秒")
                            point["bundle_issues"] = sorted(set(point_issues))
                            if original_evidence:
                                for evidence_index, group in enumerate(_pair_evidence(original_evidence), 1):
                                    for item in group:
                                        name, suffix = KIND_NAMES.get(item.get("kind"), (safe_segment(item.get("kind")), Path(str(item.get("file_path", ""))).suffix or ".bin"))
                                        if item.get("kind") == "screenshot":
                                            suffix = Path(str(item.get("file_path", ""))).suffix.lower() or ".png"
                                        relative = point_dir / f"{evidence_index:02d}-{name}{suffix}"
                                        size, exists = _copy_evidence(archive, item, relative, quality_issues)
                                        evidence_bytes += size
                                        evidence_count += int(exists)
                                        missing_count += int(not exists)
                                        video_count += int(exists and item.get("kind") == "video")
                                        has_available_evidence = has_available_evidence or exists
                            for clip_index, clip in enumerate(point.get("clips", []), 1):
                                source = session_map.get(str(clip.get("source_evidence_id")))
                                if source:
                                    source_path = PurePosixPath(source["session_rel_path"])
                                    clip["source_rel_path"] = PurePosixPath("..", source_path.parent.name, source_path.name).as_posix()
                                else:
                                    clip["source_rel_path"] = "../_session/missing-session.webm"
                                    quality_issues["严重"].add(f"`{point_ref}`：片段引用的整场录像缺失")
                                clip["inputlog_rel_path"] = f"{clip_index:02d}-clip-input.json"
                                clip["frame_rel_path"] = f"{clip_index:02d}-clip-frame.png" if clip.get("frame_abs_path") else None
                                clip_input = {
                                    "abs_path": clip.get("inputlog_abs_path"),
                                    "source_abs_path": clip.get("inputlog_abs_path"),
                                }
                                input_size, input_exists = _copy_evidence(archive, clip_input, point_dir / clip["inputlog_rel_path"], quality_issues)
                                evidence_bytes += input_size
                                evidence_count += int(input_exists)
                                missing_count += int(not input_exists)
                                has_available_evidence = has_available_evidence or input_exists
                                if clip.get("frame_abs_path"):
                                    clip_frame = {"abs_path": clip.get("frame_abs_path"), "source_abs_path": clip.get("frame_abs_path")}
                                    frame_size, frame_exists = _copy_evidence(archive, clip_frame, point_dir / clip["frame_rel_path"], quality_issues)
                                    evidence_bytes += frame_size
                                    evidence_count += int(frame_exists)
                                    missing_count += int(not frame_exists)
                            if point.get("verdict") is not None or original_evidence or point.get("clips"):
                                _write_text(archive, point_dir / "verdict.json", json.dumps({key: value for key, value in point.items() if key != "evidence"}, ensure_ascii=False, indent=2))
                            if point.get("verdict") in {"partial", "fail"} and (original_evidence or point.get("clips")) and not has_available_evidence:
                                quality_issues["严重"].add(f"`{point_ref}`：{VERDICT_LABELS[point.get('verdict')]}的证据文件全部缺失")
                                point["bundle_issues"] = sorted(set(point["bundle_issues"] + ["证据文件全部缺失"]))
                        completion_rows.append({
                            "task": PurePosixPath(*task_dir.parts[1:]).as_posix(),
                            "model": model_dir.name,
                            "round": round_data["number"],
                            "evaluated": evaluated_in_round,
                            "total": len(round_data["scoring_points"]),
                        })
                        unbound = unbound_map.pop(
                            (task["task_id"], model["model_build"], round_data["position"]), []
                        )
                        round_data["unbound_evidence"] = unbound
                        for evidence_index, group in enumerate(_pair_evidence(unbound), 1):
                            for item in group:
                                name, suffix = KIND_NAMES.get(
                                    item.get("kind"),
                                    (safe_segment(item.get("kind")), Path(str(item.get("file_path", ""))).suffix or ".bin"),
                                )
                                relative = round_dir / "_unbound" / f"{evidence_index:02d}-{name}{suffix}"
                                size, exists = _copy_evidence(archive, item, relative, quality_issues)
                                evidence_bytes += size
                                evidence_count += int(exists)
                                missing_count += int(not exists)
                                video_count += int(exists and item.get("kind") == "video")
                        _write_text(archive, round_dir / "_round.md", _round_markdown(round_data))
                    _write_text(archive, model_dir / "_model.md", _model_markdown(model))

                subjective = task.get("subjective") or {}
                screenshots = subjective.get("screenshots", {})
                subject_dir = task_dir / "_subjective"
                for model_build, item in screenshots.items():
                    model_name = model_dirs.get(model_build, task_dir / safe_segment(model_build)).name
                    suffix = Path(str(item.get("abs_path") or item.get("source_abs_path") or "")).suffix.lower()
                    relative = subject_dir / f"{model_name}{suffix if suffix in {'.png', '.jpg', '.jpeg', '.webp', '.gif'} else '.png'}"
                    size, exists = _copy_evidence(archive, item, relative, quality_issues)
                    evidence_bytes += size
                    evidence_count += int(exists)
                    missing_count += int(not exists)
                _write_text(archive, subject_dir / "subjective.json", json.dumps(subjective, ensure_ascii=False, indent=2))
                _write_text(archive, task_dir / "_task.md", _task_markdown(task))

            remaining_unbound: list[dict] = []
            for items in unbound_map.values():
                remaining_unbound.extend(items)
            document["unbound_evidence"] = remaining_unbound
            for evidence_index, group in enumerate(_pair_evidence(remaining_unbound), 1):
                for item in group:
                    name, suffix = KIND_NAMES.get(
                        item.get("kind"),
                        (safe_segment(item.get("kind")), Path(str(item.get("file_path", ""))).suffix or ".bin"),
                    )
                    relative = root / "_unbound" / f"{evidence_index:02d}-{name}{suffix}"
                    size, exists = _copy_evidence(archive, item, relative, quality_issues)
                    evidence_bytes += size
                    evidence_count += int(exists)
                    missing_count += int(not exists)
                    video_count += int(exists and item.get("kind") == "video")

            document["bundle_stats"] = {
                "evidence_files": evidence_count,
                "evidence_bytes": evidence_bytes,
                "video_files": video_count,
                "missing_evidence_files": missing_count,
                "excluded_unreferenced_sessions": excluded_session_count,
                "excluded_unreferenced_session_bytes": excluded_session_bytes,
                "warning_over_500mb": evidence_bytes > 500 * 1024 * 1024,
            }
            document["bundle_issues"] = {
                "severe": sorted(quality_issues["严重"]),
                "hints": sorted(quality_issues["提示"]),
            }
            document["bundle_completion"] = {
                "rounds": completion_rows,
                "unrated_paths": unrated_paths if len(unrated_paths) <= 20 else [],
            }
            README = _recipient_readme(document, root_name)
            SUMMARY = _summary_markdown(document, verdict_counts, quality_issues, completion_rows, unrated_paths)
            _write_text(archive, root / "README.md", README)
            _write_text(archive, root / "SUMMARY.md", SUMMARY)
            _write_text(archive, root / "annotation.json", json.dumps(document, ensure_ascii=False, indent=2))
    except Exception:
        archive_path.unlink(missing_ok=True)
        raise
    return archive_path, f"{root_name}.zip", document


def _scope_lines(document: dict) -> list[str]:
    scope = document.get("scope") or {}
    selected = scope.get("selected_tasks", [])
    total = int(scope.get("total_tasks_in_pack", len(selected)))
    if scope.get("partial"):
        omitted = scope.get("omitted_tasks", [])
        return [
            f"- 导出范围：本次导出 **{len(selected)} 题**（数据包共 {total} 题，选择性导出）。",
            "- 未包含题目：" + ("、".join(f"`{task_id}`" for task_id in omitted) or "无") + "。未包含的题目不在本次交付范围内。",
        ]
    return [f"- 导出范围：**全部 {total} 题**。"]


def _recipient_readme(document: dict, root_name: str) -> str:
    tasks = document["tasks"]
    lines = [
        f"# 人工标注产物：{document['pack']['id']}",
        "",
        f"这是 **{document['annotator']}** 同学对数据包 **{document['pack']['id']}** 的人工标注产物；解压后可直接审核，无需安装或运行标注器，也不需要数据库、原始题目包或导出机器。",
        "",
        "## 本次交付范围",
        "",
        *_scope_lines(document),
        "",
        "## 从哪里开始",
        "",
        "1. 先看 [`SUMMARY.md`](./SUMMARY.md) 的覆盖率、判定分布和“需要注意”。",
        "2. 进入题目目录阅读 `_task.md`，比较模型客观与主观结果。",
        "3. 进入模型的 `cpN/_round.md`；有问题的评分点可继续打开对应评分点目录查看证据。",
        "",
        "## 判定含义",
        "",
        "- **通过**：满足该评分点的通过标准，计 1 分。",
        "- **部分通过**：只满足部分标准，计 0.5 分；须有具体备注及截图或合格录屏。",
        "- **不通过**：不满足标准，计 0 分；须有具体备注及截图或合格录屏。",
        "- **无法判断**：评分点设计、可人评性或资源加载等原因导致无法判断。",
        "- **未评**：该评分点尚无判定，仍保留在分母中。",
        "- **计分**：分子 = 通过数 + 部分通过数 × 0.5；分母 = 总评分点数 − 无法判断数。每个分数同时列出未评数和无法判断数；全部无法判断时显示无法计算。",
        "",
        "## 证据类型",
        "",
        "- `*-screenshot.png`：截图，可直接用图片查看器打开。",
        "- `*-video.webm`：原始录屏，可用现代浏览器或支持 WebM 的播放器打开，未转码。",
        "- `*-input.json`：与同序号录屏配对的键鼠操作日志；未配对时使用独立序号。",
        "- `cpN/_session/session-NN.webm`：本轮被片段引用的整场录像，每条只存一份；未被任何片段引用的整场录像默认不导出。",
        "- 评分点内的 `*-clip-input.json` / `*-clip-frame.png`：该时间片段真正切出的输入日志与起点截图。",
        "- `verdict.json`：单评分点的机读判定详情；`clips` 中的 `source_rel_path + start_ms + end_ms` 指向应查看的整场录像区间。",
        "",
        "所有审核所需文字和证据均在本目录内，以相对路径引用；整个目录可移动到任意机器。`annotation.json` 中的 `source_abs_path`、`source_pack_root`、`source_evidence_root` 仅记录导出机器来源，跨机器无效，也不是审核依赖；实际证据一律使用 `rel_path`。包内不含标注器代码、游戏 HTML 或 GLB 资产。如需复现游戏，请向出题方索取原始题目包。",
        "",
        "## 对应内容",
        "",
        f"- pack id：`{document['pack']['id']}`",
        f"- 原始包名：{document['pack'].get('filename') or '—'}",
        f"- 导出根目录：`{root_name}/`",
    ]
    for task in tasks:
        lines.append(f"- 题目：{task.get('title') or task['task_id']}（`{task['task_id']}`）")
        for model in task["models"]:
            lines.append(f"  - 模型：`{model['model_build']}`（{model.get('adapter_id') or '—'}），{len(model['rounds'])} 轮")
    lines.append("")
    return "\n".join(lines)


def _summary_markdown(
    document: dict,
    verdict_counts: Counter,
    quality_issues: dict[str, set[str]],
    completion_rows: list[dict],
    unrated_paths: list[str],
) -> str:
    stats = document["bundle_stats"]
    total = sum(verdict_counts.values())
    evaluated = total - verdict_counts[None]
    lines = [
        "# 标注总览",
        "",
        f"- 标注员：**{document['annotator']}**",
        f"- 导出时间：{document['exported_at']}",
        f"- 数据包：`{document['pack']['id']}`",
        *_scope_lines(document),
        f"- 题目数：{len(document['tasks'])}",
        f"- 模型数：{sum(len(task['models']) for task in document['tasks'])}",
        f"- 覆盖率：{round(evaluated / total * 100, 1) if total else 0.0}%（共 {total} 个评分点，已评 {evaluated} 个）",
        f"- 整体分数：**{score_text(document.get('score') or objective_score(point.get('verdict') for task in document['tasks'] for model in task['models'] for item in model['rounds'] for point in item['scoring_points']))}**",
        f"- 证据总大小：{stats['evidence_bytes'] / 1024 / 1024:.2f} MiB；视频数量：{stats['video_files']}；缺失证据：{stats['missing_evidence_files']}",
    ]
    if stats["excluded_unreferenced_sessions"]:
        lines.append(
            f"- 未被任何片段引用的整场录像：**{stats['excluded_unreferenced_sessions']} 条**，"
            f"默认已从导出包排除（节省 {stats['excluded_unreferenced_session_bytes'] / 1024 / 1024:.2f} MiB）。"
        )
    if stats["warning_over_500mb"]:
        lines.append("- **体积提醒：包内证据超过 500 MiB，下载和传输可能较慢。**")
    lines.extend([
        "", "## 各题模型客观分数", "",
        "| 题目 | 模型 | 分数 |",
        "|---|---|---:|",
    ])
    for task in document["tasks"]:
        for model in task["models"]:
            score = model.get("score") or objective_score(point.get("verdict") for item in model["rounds"] for point in item["scoring_points"])
            lines.append(f"| {_md(task.get('title') or task['task_id'])} | `{model['model_build']}` | {score_text(score)} |")
    lines.extend([
        "", "## 判定分布", "",
        "| 通过 | 部分通过 | 不通过 | 无法判断 | 未评 |",
        "|---:|---:|---:|---:|---:|",
        f"| {verdict_counts['pass']} | {verdict_counts['partial']} | {verdict_counts['fail']} | {verdict_counts['unknown']} | {verdict_counts[None]} |",
        "", "## 需要注意", "",
    ])
    if not any(quality_issues.values()):
        lines.append("- 未发现需要注意的问题。")
    else:
        for severity in ("严重", "提示"):
            grouped = sorted(quality_issues[severity])
            if not grouped:
                continue
            lines.extend([f"### {severity}", ""])
            lines.extend(f"- {issue}" for issue in grouped)
            lines.append("")
    lines.extend([
        "", "## 未完成", "",
        f"- 未评评分点：**{len(unrated_paths)}** 个。",
        "", "| 题目 | 模型 | 轮次 | 已评 / 总数 |",
        "|---|---|---:|---:|",
    ])
    for row in completion_rows:
        lines.append(
            f"| `{row['task']}` | `{row['model']}` | cp{row['round']} | {row['evaluated']} / {row['total']} |"
        )
    if 0 < len(unrated_paths) <= 20:
        lines.extend(["", "### 未评明细", ""])
        lines.extend(f"- `{path}`" for path in sorted(set(unrated_paths)))
    lines.append("")
    return "\n".join(lines)
