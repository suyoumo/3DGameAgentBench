# Repository Instructions

## Karpathy Guidelines

These behavioral guidelines bias toward caution over speed. Use judgment for trivial tasks.

### 1. Think Before Coding

- State assumptions explicitly and ask when a consequential ambiguity cannot be resolved from the repository.
- Surface alternative interpretations and material tradeoffs instead of choosing silently.
- Prefer the simpler approach when it satisfies the requested behavior.

### 2. Simplicity First

- Write the minimum code that solves the requested problem.
- Do not add speculative features, abstractions, configurability, or impossible-case handling.
- If an implementation is substantially longer than necessary, simplify it.

### 3. Surgical Changes

- Touch only lines that trace to the request.
- Preserve existing style and unrelated user changes.
- Remove only imports, variables, functions, and files made obsolete by the current change.
- Mention unrelated dead code or defects instead of deleting them without authorization.

### 4. Goal-Driven Execution

- Define observable success criteria before implementation.
- For bugs, reproduce the failure and verify the fix.
- For refactors, keep tests passing before and after.
- For multi-step work, state each step and its verification method.

@C:\Users\Admin\.codex\RTK.md

<!-- GSD:project-start source:PROJECT.md -->

## Project

**3DGameAgentBench**

3DGameAgentBench is a browser-based evaluation arena for measuring how model and coding-harness combinations modify playable 3D games across a sequence of changing user requests. It combines multi-round task definitions, isolated harness workspaces, playable checkpoints, browser evidence, scoring, experiment history, and comparative reporting for benchmark authors and evaluators.

The current milestone adds an interactive task-authoring workbench so authors can define each round's prompt and human-written scoring points, run the same sequence independently through multiple harnesses, play every checkpoint, record manual verdicts, and export a reviewable author-kit submission.

**Core Value:** Benchmark authors can create and verify genuinely discriminative multi-round game-editing tasks without losing provenance between prompts, generated checkpoints, playable behavior, and scoring decisions.

### Constraints

- **Architecture**: Preserve the existing router → service → SQLAlchemy layering and the separate control/preview origins so generated games never share the control application's origin
- **Task semantics**: Rounds are natural-language user requests applied sequentially to one workspace per harness; future prompts must not leak into earlier rounds
- **Rubric ownership**: Human authors write and approve scoring points; automation may validate format or gather evidence but cannot silently redefine the construct being measured
- **Harness adapters**: Binary, argument vector, prompt transport, working-directory binding, environment allowlist, and capability metadata are structured server-side data, not interpolated shell strings
- **Isolation**: Enabling custom harnesses requires OS- or container-level confinement, process-tree termination, quotas, and an explicit network policy
- **Reproducibility**: Persist harness adapter identity, executable version, model parameters, prompts, timestamps, checkpoint hashes, and verdict provenance for every run
- **Compatibility**: Retain existing benchmark, evaluator, experiment, leaderboard, and author admission workflows while the workbench is introduced
- **Scope discipline**: Deliver a vertical authoring-to-playtest-to-export loop before expanding automatic judge or collaboration features

<!-- GSD:project-end -->

<!-- GSD:stack-start source:codebase/STACK.md -->

## Technology Stack

## Languages

- Python 3.12+ - FastAPI service, evaluation orchestration, CLI runners, tests, and asset tooling (`pyproject.toml`, `app/`, `probe_longhorizon/`, `scripts/`).
- JavaScript (ES modules) - browser games and shared Three.js engine (`games/`, `benchmarks/*/arena-engine.js`).
- HTML/CSS - static dashboard, game pages, benchmark fixtures, and documentation (`app/static/`, `games/`, `docs/`).
- Shell (Bash) - experiment, smoke-test, migration, and restart helpers (`scripts/*.sh`, `probe_longhorizon/*.sh`).

## Runtime

- Python >=3.12, with async application execution through Uvicorn (`pyproject.toml`, `app/main.py`).
- Browser runtime is Chromium managed by Playwright for rendering, input, screenshots, and evidence (`app/services/browser_tool.py`, `probe_longhorizon/det_runner.py`).
- uv/pip-compatible Python packaging via `pyproject.toml` and `uv.lock`.
- Lockfile: present (`uv.lock`).

## Frameworks

- FastAPI >=0.115 - API/control server and preview server (`app/main.py`, `app/routers/`).
- SQLAlchemy >=2.0 async - ORM and schema access (`app/database.py`, `app/models.py`).
- Three.js r185 (vendored) - WebGL 3D rendering and loaders (`benchmarks/_shared/three/`, `games/engine/`).
- pytest - repository tests (`tests/`).
- Playwright >=1.45 - browser checks and visual/evidence probes (`app/services/visual_floor.py`, `games/tools/check.py`).
- Uvicorn >=0.30 - ASGI server and reload entry point (`app/main.py`).
- Python `http.server` - dependency-light standalone game server (`games/serve.py`).

## Key Dependencies

- `pydantic-settings` >=2.0 - typed `ARENA_` environment configuration (`app/config.py`).
- `httpx` >=0.27 - asynchronous HTTP client used by service/evaluation code (`pyproject.toml`, `app/services/`).
- `sse-starlette` >=2.0 - server-sent event responses for streaming run progress (`pyproject.toml`, `app/routers/`).
- `playwright` >=1.45 - Chromium automation and WebGL evidence collection.
- `aiosqlite` >=0.20 - SQLite async driver (`app/database.py`).
- `fastapi`/`uvicorn` - API and static preview hosting.
- Vendored Three.js addons and assets, including GLB/GLTF and Draco resources (`benchmarks/_shared/three/`, `benchmarks/*/assets/`).

## Configuration

- `Settings` in `app/config.py` reads `ARENA_`-prefixed variables; defaults cover server ports, sandbox/data paths, judge limits, Playwright viewport/GPU, and preview hosting.
- `.env`-style files may exist; values are not part of this map.
- `pyproject.toml` defines metadata, dependencies, Python requirement, and the `arena = app.main:cli` script.
- `uv.lock` pins resolved Python dependencies; browser assets are vendored under `benchmarks/_shared/three/`.

## Platform Requirements

- Python 3.12+, uv (or pip), installed Playwright Chromium, and a WebGL-capable machine for GPU-backed browser probes.
- Optional external agent CLI binaries configured in `HARNESS_PRESETS` (`app/config.py`) such as `qwen`, `opencode`, `qodercli`, `codex`, and `kimi`.
- ASGI host capable of running FastAPI/Uvicorn, writable `sandbox/` and `data/` directories, and Chromium if browser evaluation is enabled.

<!-- GSD:stack-end -->

<!-- GSD:conventions-start source:CONVENTIONS.md -->

## Conventions

## Naming Patterns

- Python modules use lowercase snake_case (`app/services/suite_runner.py`, `probe_longhorizon/change_scoring.py`); tests use `test_*.py` (`tests/test_suite_results.py`).
- Functions and methods use snake_case (`app/main.py:_safe_path`, `app/services/criteria.py:_validate_criteria`). Private helpers use a leading underscore.
- Local variables and constants use snake_case or upper snake case for module constants (`CRITERIA_PROMPT`, `GAMES_MEDIA_TYPES`).
- Type names use PascalCase when defined; modern built-in generics and unions are used (`list[dict]`, `Path | None`).

## Code Style

- No formatter configuration is detected. Python follows PEP 8-like four-space indentation, trailing commas in multiline calls, and descriptive docstrings.
- No dedicated lint config is detected. Repository validation is implemented by executable checks such as `probe_longhorizon/flake_check.py` and tests such as `tests/test_flake_check.py`.

## Import Organization

- No import aliases are configured. `tests/conftest.py` inserts the repository root into `sys.path` so namespace-package modules under `probe_longhorizon/` can be imported.

## Error Handling

- Raise typed exceptions for invalid domain or external responses (`ValueError` in `app/services/criteria.py`, `RuntimeError` during startup in `app/main.py`).
- FastAPI route handlers return explicit status responses for forbidden, missing, or invalid paths (`app/main.py`); use `response.raise_for_status()` for HTTP clients.
- Validate and normalize untrusted model data before use (`_extract_json_array` and `_validate_criteria` in `app/services/criteria.py`).

## Logging

- Define a module logger with `logging.getLogger(__name__)`; log parse failures and operational summaries at warning/info levels (`app/services/criteria.py`). Configure application-wide formatting in `app/main.py`.

## Comments

- Explain security boundaries, protocol rules, compatibility behavior, and non-obvious test fixtures. Avoid comments that merely restate code.
- Python docstrings are used for public helpers and route-serving functions (`app/main.py`, `app/services/criteria.py`). JavaScript game modules use section comments rather than a formal documentation generator.

## Function Design

## Module Design

<!-- GSD:conventions-end -->

<!-- GSD:architecture-start source:ARCHITECTURE.md -->

## Architecture

## System Overview

```text

```

## Component Responsibilities

| Component | Responsibility | File |
|-----------|----------------|------|
| FastAPI application | Lifespan, routing, static files, safe preview/file serving | `app/main.py` |
| Configuration | Settings, harness presets, paths and ports | `app/config.py` |
| Persistence | Async SQLite engine/session and schema initialization | `app/database.py` |
| ORM model | Eval tasks, model runs, criterion verdicts and relationships | `app/models.py` |
| API contracts | Pydantic request/response validation and criterion aliases | `app/schemas.py` |
| Routers | Evaluation, suite, experiment, leaderboard and harness endpoints | `app/routers/*.py` |
| Orchestration | Background evaluation lifecycle, SSE events, concurrency and recovery | `app/services/orchestrator.py` |
| Execution | Build/launch harness commands and capture generated workspaces | `app/services/executor.py` |
| Browser evidence | Playwright/browser-tool probing and screenshots | `app/services/judge.py`, `app/services/browser_tool.py` |
| Scoring | Deduplication, measurable/unmeasurable status and score calculation | `app/services/scoring.py` |
| Suite loading | Read `suite.json`, resolve asset URLs and compose prompts | `app/services/suite_runner.py` |

## Pattern Overview

- Routers translate HTTP requests into service calls and database queries.
- Services own process execution, browser judging, criteria generation, scoring and suite composition.
- SQLAlchemy async models are the durable source for tasks, runs and judge results; filesystem sandboxes hold generated artifacts and evidence.
- A separate preview FastAPI app serves untrusted/generated content and benchmark assets, while the control app serves UI and API routes.

## Layers

- Purpose: HTTP contracts, static UI and safe file endpoints.
- Location: `app/main.py`, `app/routers/`, `app/static/`
- Depends on: schemas, services, database session dependency.
- Purpose: Coordinate evaluation workflows and domain operations.
- Location: `app/services/`
- Contains: process execution, criteria, orchestration, browser evidence, scoring and suite utilities.
- Used by: routers and background tasks.
- Purpose: Store durable evaluation state and relationships.
- Location: `app/models.py`, `app/database.py`
- Contains: `EvalTask`, `ModelRun`, `JudgeResult` and indexed/unique constraints.
- Purpose: Suite definitions, golden checkpoints, assets and runnable games.
- Location: `benchmarks/<suite>/`, `benchmarks/_shared/`, `games/`

## Data Flow

### Primary Evaluation Path

### Suite/Experiment Path

## Key Abstractions

## Entry Points

## Architectural Constraints

- **Concurrency:** Async FastAPI/SQLAlchemy and asyncio orchestration; harnesses and preview Uvicorn run in subprocesses/threads.
- **Filesystem isolation:** Generated content is addressed by task/run IDs and served through `_safe_path` checks in `app/main.py`.
- **Scoring invariant:** Every score write must pass through `score_run()`; duplicate/invented criteria cannot affect denominators.
- **Content contract:** Benchmark suites are JSON contracts; each suite may have `assets`, `prompts`, constraints, golden/reference/shots and source/tools directories.
- **Global state:** Event queues and approval events are process-local in `app/services/orchestrator.py`.

## Error Handling

## Cross-Cutting Concerns

<!-- GSD:architecture-end -->

<!-- GSD:skills-start source:skills/ -->

## Project Skills

| Skill | Description | Path |
|-------|-------------|------|
| arena-task-admission | 把一道人造好的 threejs-arena 题（benchmarks/<id>/suite.json，含需求轮次与评分点）改造到符合接入/准入要求。当用户说"把这道题推到准入链全绿 / 让题目符合接入要求 / 完成准入改造"时使用。人负责设计题目与评分点，本 skill 负责其后的合规化改造：修结构、写 golden、跑准入链。 | `.agents/skills/arena-task-admission/SKILL.md` |
<!-- GSD:skills-end -->

<!-- GSD:workflow-start source:GSD defaults -->

## GSD Workflow Enforcement

Before using Edit, Write, or other file-changing tools, start work through a GSD command so planning artifacts and execution context stay in sync.

Use these entry points:

- `/gsd-quick` for small fixes, doc updates, and ad-hoc tasks
- `/gsd-debug` for investigation and bug fixing
- `/gsd-execute-phase` for planned phase work

Do not make direct repo edits outside a GSD workflow unless the user explicitly asks to bypass it.
<!-- GSD:workflow-end -->

<!-- GSD:profile-start -->

## Developer Profile

> Profile not yet configured. Run `/gsd-profile-user` to generate your developer profile.
> This section is managed by `generate-claude-profile` -- do not edit manually.
<!-- GSD:profile-end -->
