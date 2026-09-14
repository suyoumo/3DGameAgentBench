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

## Archive Evaluation Runs

- `app/services/executor.py` is deprecated legacy implementation code, not an evaluation entry point. Use the `authoring_module` runner for formal long-horizon runs; keep the root archive runner only for prompt-only archive tasks.
- Run prompt-only archive tasks only through `scripts/run_archive_tasks.py` and run `--preflight-only` first.
- Always select `--session-mode same` or `--session-mode fresh` explicitly. The canonical Qoder 1M condition is `--harness qodercli+qwen3.8-max-1m --session-mode same`.
- Resume interrupted runs with the same task list, budgets, and output root plus runner `--resume`; never invoke Qoder `--session-id` or `-r` manually.
- Model execution requires `--allow-unsafe-local-agent`; use it only after confirming every archive prompt is trusted.
- Do not mutate `HARNESS_PRESETS`, replace global prompt templates, reuse an old-schema output directory, or mix session modes within one result set.
