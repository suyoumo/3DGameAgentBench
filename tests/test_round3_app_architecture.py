"""Architecture guards ensuring app/ stays decoupled from top-level scripts/."""
from __future__ import annotations

import ast
import importlib
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = REPO_ROOT / "app"


def test_app_has_zero_imports_from_scripts():
    offenders: list[str] = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(REPO_ROOT).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "scripts" or alias.name.startswith("scripts."):
                        offenders.append(f"{rel}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module == "scripts" or module.startswith("scripts."):
                    names = ", ".join(alias.name for alias in node.names)
                    offenders.append(f"{rel}:{node.lineno}: from {module} import {names}")
    assert offenders == [], "app/ must not import from scripts/:\n" + "\n".join(offenders)


def test_app_services_import_cleanly_with_scripts_blocked():
    modules = (
        "app.services.evidence_routing",
        "app.services.plan_evaluation",
        "app.services.plan_visual_actions",
        "app.services.evidence_contract",
        "app.services.atomic_scene",
        "app.services.release_artifacts",
        "app.services.diagnostic_coverage",
    )
    code = (
        "import importlib, sys\n"
        "sys.modules['scripts'] = None\n"
        f"for name in {modules!r}:\n"
        "    importlib.import_module(name)\n"
        "assert all(not (k == 'scripts' or k.startswith('scripts.')) or v is None "
        "for k, v in sys.modules.items())\n"
    )
    env = dict(os.environ)
    extra_paths = [
        str(REPO_ROOT),
        str(REPO_ROOT / "runtime_module"),
        str(REPO_ROOT / "authoring_module"),
    ]
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(extra_paths + ([existing] if existing else []))
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"Isolated import failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"


@pytest.mark.parametrize(
    ("service_mod", "shim_mod", "extra_symbols"),
    [
        ("app.services.evidence_routing", "scripts.evidence_routing", ("_kinds", "_UNSET")),
        ("app.services.plan_evaluation", "scripts.plan_evaluation", ("_plan_summary",)),
        ("app.services.plan_visual_actions", "scripts.plan_visual_actions", ("_key_mentions",)),
    ],
)
def test_scripts_shims_reexport_exact_service_symbols(service_mod, shim_mod, extra_symbols):
    service = importlib.import_module(service_mod)
    shim = importlib.import_module(shim_mod)
    for name in service.__all__:
        assert hasattr(shim, name), f"{shim_mod} missing public symbol {name}"
        assert getattr(shim, name) is getattr(service, name), f"{shim_mod}.{name} is not identical to {service_mod}.{name}"
    for name in extra_symbols:
        assert hasattr(shim, name), f"{shim_mod} missing helper symbol {name}"
        assert getattr(shim, name) is getattr(service, name), f"{shim_mod}.{name} is not identical to {service_mod}.{name}"


def test_evaluator_files_include_both_service_and_shim_paths():
    from app.services.evidence_contract import EVALUATOR_FILES

    expected = {
        "app/services/evidence_routing.py",
        "app/services/plan_evaluation.py",
        "app/services/plan_visual_actions.py",
        "scripts/evidence_routing.py",
        "scripts/plan_evaluation.py",
        "scripts/plan_visual_actions.py",
    }
    assert expected <= set(EVALUATOR_FILES)
