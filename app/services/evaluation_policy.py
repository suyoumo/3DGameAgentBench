"""Evaluation-method policy: which optional evaluator behaviours a task runs with.

A policy is part of a run's identity. scripts/hardbench_results.py resolves one per task, binds it
into the run ID and sends it with every Arena task; the Arena applies exactly the settings it
received and republishes them with the result. A run without a policy keeps the behaviour that
preceded policies, so no caller changes until it names one.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

SCHEMA = "hardbench-evaluation-policy/v1"
TABLE_SCHEMA = "hardbench-evaluation-policies/v1"
TABLE = Path(__file__).with_name("evaluation_policies.json")
DEFAULT = "default"
SOURCES = ("command_line", "package", "task_rule", "default")
# The behaviour of a run that carries no policy.
LEGACY = {"advisory_model_rounds": 2, "withhold_scope": "scenario", "freeze_clock": "never",
          "shared_trigger_scope": False}
RANGES = {"advisory_model_rounds": range(1, 6)}
CHOICES = {"withhold_scope": ("scenario", "atom"), "freeze_clock": ("never", "preparation")}
FLAGS = ("shared_trigger_scope",)


def _check_settings(settings):
    if not isinstance(settings, dict) or set(settings) != set(LEGACY):
        raise ValueError(f"Evaluation policy settings must be exactly {sorted(LEGACY)}")
    for name, allowed in RANGES.items():
        if type(settings[name]) is not int or settings[name] not in allowed:
            raise ValueError(f"Evaluation policy {name} must be an integer from {allowed.start} to {allowed.stop - 1}")
    for name, allowed in CHOICES.items():
        if settings[name] not in allowed:
            raise ValueError(f"Evaluation policy {name} must be one of {list(allowed)}")
    for name in FLAGS:
        if type(settings[name]) is not bool:
            raise ValueError(f"Evaluation policy {name} must be a boolean")
    return {name: copy.deepcopy(settings[name]) for name in LEGACY}


def validate_policy(policy):
    """Return a checked copy; only a complete policy can be bound to a run or sent to the Arena."""
    if not isinstance(policy, dict) or set(policy) != {"schema", "name", "settings"}:
        raise ValueError("An evaluation policy has exactly schema, name and settings")
    if policy["schema"] != SCHEMA:
        raise ValueError(f"Unsupported evaluation policy schema: {policy['schema']}")
    if not isinstance(policy["name"], str) or not policy["name"].strip():
        raise ValueError("An evaluation policy needs a name")
    return {**policy, "settings": _check_settings(policy["settings"])}


def bindable(policy):
    """The policy as it is bound and sent: where it came from is provenance, not identity.

    Naming the default on the command line is therefore the same run as not naming any policy.
    """
    if not isinstance(policy, dict) or policy.get("source") not in SOURCES:
        raise ValueError(f"Unknown evaluation policy source: {policy if not isinstance(policy, dict) else policy.get('source')}")
    return validate_policy({key: policy[key] for key in ("schema", "name", "settings")})


def _merge(name, policies, seen=()):
    """Resolve one policy's `extends` chain. The table is small, so it is read on every use."""
    if name in seen:
        raise ValueError(f"{TABLE.name}: circular extends at {name}")
    entry = policies.get(name)
    if (not isinstance(entry, dict) or not {"description", "settings"} <= set(entry)
            or set(entry) - {"description", "extends", "settings"}):
        raise ValueError(f"{TABLE.name}: invalid policy {name}")
    settings = entry["settings"]
    if not isinstance(settings, dict) or set(settings) - set(LEGACY):
        raise ValueError(f"{TABLE.name}: policy {name} has unknown settings")
    base = {} if "extends" not in entry else _merge(entry["extends"], policies, (*seen, name))
    try:
        return _check_settings({**base, **settings})
    except ValueError as error:
        raise ValueError(f"{TABLE.name}: policy {name}: {error}") from error


def _table():
    table = json.loads(TABLE.read_text(encoding="utf-8"))
    try:
        if table["schema"] != TABLE_SCHEMA:
            raise ValueError(f"{TABLE.name}: unsupported schema")
        policies, rules = table["policies"], table["task_rules"]
        if not isinstance(policies, dict) or DEFAULT not in policies or not isinstance(rules, list):
            raise ValueError(f"{TABLE.name}: needs policies.{DEFAULT} and a task_rules list")
        resolved = {name: _merge(name, policies) for name in policies}
        owners = set()
        for rule in rules:
            if (not isinstance(rule, dict) or not {"policy", "tasks"} <= set(rule)
                    or set(rule) - {"policy", "reason", "tasks"}):
                raise ValueError(f"{TABLE.name}: invalid task rule")
            if rule["policy"] not in resolved:
                raise ValueError(f"{TABLE.name}: task rule names unknown policy {rule['policy']!r}")
            tasks = rule["tasks"]
            if (not isinstance(tasks, list) or not tasks
                    or any(not isinstance(task, str) or not task.strip() for task in tasks)):
                raise ValueError(f"{TABLE.name}: a task rule needs a nonempty list of task numbers")
            if len(set(tasks)) != len(tasks) or owners & set(tasks):
                raise ValueError(f"{TABLE.name}: each task number belongs to at most one rule")
            owners.update(tasks)
        return resolved, rules
    except (KeyError, TypeError) as error:
        raise ValueError(f"{TABLE.name}: invalid table ({error})") from error


def resolve(task=None, *, package=None, requested=None):
    """The effective policy of one task and where it came from.

    Order: a requested name, the task's own package marker, the package marker, the task-number
    rules, then the default. A requested name always wins, so any task can be run under any policy.
    """
    resolved, rules = _table()
    tasks = (package or {}).get("tasks") or {}

    def named(source, name):
        if name is None:
            return None
        if not isinstance(name, str) or name not in resolved:
            raise ValueError(f"Unknown evaluation policy {name!r}; known: {sorted(resolved)}")
        return {"schema": SCHEMA, "name": name, "source": source, "settings": resolved[name]}
    for source, name in (
            ("command_line", requested),
            ("package", (tasks[task] or {}).get("evaluation_policy") if task in tasks else None),
            ("package", (package or {}).get("evaluation_policy")),
            *(("task_rule", rule["policy"]) for rule in rules if task in rule["tasks"])):
        policy = named(source, name)
        if policy is not None:
            return policy
    return {"schema": SCHEMA, "name": DEFAULT, "source": DEFAULT, "settings": resolved[DEFAULT]}


def policy_settings(policy):
    """Validated settings, or the pre-policy behaviour when a run carries no policy."""
    return _check_settings(LEGACY) if policy is None else validate_policy(policy)["settings"]