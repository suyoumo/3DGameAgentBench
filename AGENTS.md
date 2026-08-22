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