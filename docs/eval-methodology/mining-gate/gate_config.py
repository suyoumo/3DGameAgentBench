"""简洁配置：JSON 兼容 YAML、默认值、覆盖值和严格校验。"""

from __future__ import annotations

import copy
import hashlib
import os
import json
import math
from pathlib import Path
from typing import Any, Mapping

CONFIG_FILENAME = "gate.yaml"

DEFAULTS: dict[str, Any] = {
    # 不写死路径：由 --dataset-root / 配置 / MINING_GATE_DATASET_ROOT 提供
    "dataset_root": None,
    "suggestions_path": None,
    "count_tolerance": {"minus": 1, "plus": 2},
    "duplicate_threshold": 0.85,
    "effective_min": 0.60,
    "delta_min": 0.10,
    # SOTA 参照组：末轮按逐个模型计数判定
    "sota_models": ["opus5.5", "opus5"],
    "sota_required_below": 2,
    "stretch_max": 0.65,
    "target_max": 0.75,
    "warning_max": 0.80,
    "min_mined_parents": 1,
    # 诊断：overall 不再作为判定锚
    "sota_max": 0.75,
    "mined_absolute_max": 0.60,
    "target_mined_count": 10,
    "unverifiable_sensitivity": 0.5,
    "validator_enabled": False,
}

_UNIT_KEYS = (
    "duplicate_threshold",
    "effective_min",
    "delta_min",
    "stretch_max",
    "target_max",
    "warning_max",
    "sota_max",
    "mined_absolute_max",
    "unverifiable_sensitivity",
)

_ALIASES = {
    "dataset": "dataset_root",
    "suggestions": "suggestions_path",
    "similarity_threshold": "duplicate_threshold",
    "effective_rate_min": "effective_min",
    "min_effective_rate": "effective_min",
    "delta_point_min": "delta_min",
    "unverifiable_score": "unverifiable_sensitivity",
    "final_target_max": "target_max",
    "final_max": "target_max",
    "final_warning_max": "warning_max",
    "final_warn_max": "warning_max",
    "sota_model_set": "sota_models",
    "sota_model_names": "sota_models",
    "required_below": "sota_required_below",
    "sota_min_below": "sota_required_below",
}


class ConfigError(ValueError):
    """配置无法读取、含有未知键或取值非法。"""


def _read(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"配置文件不存在或不是文件：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"配置必须是 JSON 兼容 YAML：{path}：{exc}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"配置顶层必须是对象：{path}")
    return data


def _check_keys(data: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(str(key) for key in data if key not in allowed)
    if unknown:
        raise ConfigError(f"{where}含未知配置键：{', '.join(unknown)}")


def _merge(base: dict[str, Any], patch: Mapping[str, Any], where: str) -> dict[str, Any]:
    patch = {_ALIASES.get(key, key): value for key, value in patch.items()}
    _check_keys(patch, set(DEFAULTS), where)
    merged = copy.deepcopy(base)
    for key, value in patch.items():
        if key == "count_tolerance":
            if not isinstance(value, Mapping):
                raise ConfigError("count_tolerance 必须是 {minus, plus} 对象")
            _check_keys(value, {"minus", "plus"}, "count_tolerance ")
            merged[key].update(value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _number(config: Mapping[str, Any], key: str) -> None:
    value = config[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{key} 必须是数字")
    if not math.isfinite(value) or not 0 <= float(value) <= 1:
        raise ConfigError(f"{key} 必须在 0 到 1 之间")


def _validate(config: Mapping[str, Any]) -> None:
    for key in ("dataset_root", "suggestions_path"):
        value = config[key]
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{key} 必须是非空路径字符串或 null")
    for key in _UNIT_KEYS:
        _number(config, key)
    target = config["target_mined_count"]
    if isinstance(target, bool) or not isinstance(target, int) or target <= 0:
        raise ConfigError("target_mined_count 必须是正整数")
    warning_max = config["warning_max"]
    target_max = config["target_max"]
    stretch_max = config["stretch_max"]
    if not (float(stretch_max) <= float(target_max) <= float(warning_max)):
        raise ConfigError("阈值必须满足 stretch_max <= target_max <= warning_max")
    for key in ("sota_required_below", "min_mined_parents"):
        value = config[key]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ConfigError(f"{key} 必须是正整数")
    models = config["sota_models"]
    if not isinstance(models, list) or not models:
        raise ConfigError("sota_models 必须是非空模型名列表")
    for name in models:
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("sota_models 只能包含非空字符串")
    if config["sota_required_below"] > len(models):
        raise ConfigError(
            f"sota_required_below={config['sota_required_below']} 超过 sota_models 数量 {len(models)}"
        )
    tolerance = config["count_tolerance"]
    for key in ("minus", "plus"):
        value = tolerance[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ConfigError(f"count_tolerance.{key} 必须是非负整数")
    if not isinstance(config["validator_enabled"], bool):
        raise ConfigError("validator_enabled 必须是布尔值")


def _add_stage_aliases(config: dict[str, Any]) -> None:
    """只注入现有 stage 模块需要的同义键，不接受旧统计配置。"""
    tolerance = config["count_tolerance"]
    config.update(
        {
            "count_min_delta": -tolerance["minus"],
            "count_max_delta": tolerance["plus"],
            "count_tolerance_min": -tolerance["minus"],
            "count_tolerance_max": tolerance["plus"],
            "similarity_threshold": config["duplicate_threshold"],
            "effective_rate_min": config["effective_min"],
            "unverifiable_score": config["unverifiable_sensitivity"],
            "final_target_max": config["target_max"],
            "final_warning_max": config["warning_max"],
        }
    )


def load_config(
    path: str | Path | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    config = copy.deepcopy(DEFAULTS)
    for key in ("dataset_root", "suggestions_path"):
        if config[key] is None:
            env = os.environ.get(
                "MINING_GATE_DATASET_ROOT"
                if key == "dataset_root"
                else "MINING_GATE_SUGGESTIONS"
            )
            if env:
                config[key] = env
    if path is not None:
        config = _merge(config, _read(Path(path).expanduser()), "配置文件 ")
    if overrides:
        config = _merge(config, {k: v for k, v in overrides.items() if v is not None}, "覆盖项 ")
    _validate(config)
    _add_stage_aliases(config)
    return config


def canonical_values(config: Mapping[str, Any]) -> dict[str, Any]:
    return copy.deepcopy({key: config[key] for key in DEFAULTS})


def config_sha256(config: Mapping[str, Any]) -> str:
    text = json.dumps(canonical_values(config), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


__all__ = [
    "CONFIG_FILENAME",
    "DEFAULTS",
    "ConfigError",
    "canonical_values",
    "config_sha256",
    "load_config",
]
