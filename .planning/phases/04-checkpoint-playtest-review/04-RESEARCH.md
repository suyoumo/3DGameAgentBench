# Phase 4: Checkpoint Playtest & Review - Research

**Researched:** 2026-08-14
**Domain:** Provenance-bound manual review of immutable checkpoints
**Confidence:** HIGH

<user_constraints>
## User Constraints (from CONTEXT.md)

### Locked Decisions

- **D-01:** Manual review is a new authoring aggregate, never a JudgeResult or ModelRun. Manual, deterministic, and model-judge evidence remain typed, separately persisted channels.
- **D-02:** Every saved manual verdict snapshots the author display name, server timestamp, draft/lane-set revision, scoring-point ID and content hash, originating round, lane ID, checkpoint ID, manifest/artifact hash, verdict, and optional note.
- **D-03:** The MVP has no authenticated account system. The author enters a nonblank reviewer display name once for the review workspace; the server validates and snapshots it on every write. The UI labels this as attribution, not verified identity.
- **D-04:** Scoring text is resolved from the lane set's frozen draft revision. Later draft edits never rewrite or silently reuse an old verdict; a different scoring-point content hash is a new review version, while older records stay audit-visible.
- **D-05:** Each scoring-point/checkpoint/lane cell starts untested. The author chooses pass, fail, or untested, may add a note, then explicitly saves that cell. One request atomically records verdict plus note.
- **D-06:** Saves are append-only revisions with an optimistic expected generation. The comparison projection shows the latest revision and keeps prior revisions available as read-only history; stale/duplicate held responses are inert.
- **D-07:** untested is a deliberate saved verdict as well as the default display state. Unsaved default and saved untested are visually distinct so export validation can later detect genuinely unreviewed cells.
- **D-08:** Notes are plain text, bounded server-side, rendered with textContent, and never used as judge prompts or scoring inputs.
- **D-09:** Reuse Phase 3 checkpoint-specific, server-issued preview_url values. The control origin never serves generated checkpoint files and never constructs a path from browser input.
- **D-10:** Only one playable iframe loads at a time. Selecting another lane/round/checkpoint unloads the old iframe before a deliberate Load preview action, preventing cross-lane audio/input/artifact confusion.
- **D-11:** The active review key is (draft, lane-set, frozen revision, lane, round, checkpoint, artifact hash). Every fetch/save response must match it before adoption; dirty verdict cells trigger the existing navigation guard before switching.
- **D-12:** The preview header always shows lane, round, checkpoint ordinal/short hash, frozen adapter/version, and separate-origin status. Opening in a new tab uses noopener and the same server URL.
- **D-13:** Desktop uses one scoring row per human-written point with one or two lane columns; each column contains verdict, note, save state, and checkpoint identity. A single-lane task retains the same row shape without a phantom second lane.
- **D-14:** Round navigation is task-order first. A round displays only its own scoring points for ordinary review. On the final round, an explicit regression section repeats every prior-round point against the final checkpoint in each lane.
- **D-15:** Prior-round regression verdicts are separate records keyed to the final checkpoint and the original scoring-point version; they do not overwrite the point's original-round verdict.
- **D-16:** Automated/deterministic/model-judge evidence may be shown in a collapsed read-only evidence drawer next to a manual cell, but never preselects, overwrites, or changes the denominator of manual verdicts.
- **D-17:** Missing/invalid/non-ready checkpoints have no preview request and no writable verdict cells. The UI explains the blocking provenance fact and offers only refresh or return-to-execution actions.
- **D-18:** A failed verdict save keeps the dirty local choice/note, shows a retry action, and never pretends it is persisted. A stale save reloads server truth and requires an explicit re-apply.
- **D-19:** The review grid is keyboard-operable; tri-state controls use a radiogroup, notes have persistent labels, save status uses an atomic live region, and preview focus returns to the load control on unload.
- **D-20:** Responsive behavior follows the existing 1280/1024/800/680 contract: two lane columns at wide widths, horizontally aligned evidence rows at 1024/800, and stacked lane cells below 680 with no page-level horizontal overflow and 44px targets.

### the agent's Discretion

- Exact table/route names, reviewer-name length, note length, revision event naming, color tokens, and compact history presentation may follow repository conventions.
- Prefer a literal generic UI4 browser matrix plus dedicated API/provenance tests. Do not duplicate the Phase 3 execution state machine or the legacy judge score model.

### Deferred Ideas (OUT OF SCOPE)

- Export validation, merged comparison documents, ZIP packaging, task freezing, demonstration-lane selection, and New Eval handoff are Phase 5.
- Authentication, multi-author locking, review assignment, automated judge execution, and collaborative comments remain v2.
</user_constraints>

<phase_requirements>
## Phase Requirements

| ID | Description | Research Support |
|----|-------------|------------------|
| PLAY-01 | Open any successful checkpoint in isolated preview. | Reuse server-issued ready-checkpoint preview URL; preview app alone serves generated content. [VERIFIED: app/services/authoring_execution.py:730-739; app/main.py:207-248] |
| PLAY-02 | Switch lanes/rounds without wrong artifacts. | Active-key and request-generation guards plus workspace-level single iframe. [VERIFIED: 04-CONTEXT.md D-10/D-11; app/static/app.js:888-901] |
| PLAY-03 | Persist pass, fail, or untested plus note. | New review-head and append-only revision ledger. [VERIFIED: 04-CONTEXT.md D-05/D-07/D-08] |
| PLAY-04 | Snapshot reviewer, timestamp, rubric version, lane, checkpoint, artifact. | Resolve from frozen lane set and ready checkpoint in the service. [VERIFIED: 04-CONTEXT.md D-02/D-04; app/models.py:182-238,316-337] |
| PLAY-05 | Compare one/two lanes by round scoring point. | One read projection and aligned native review rows in existing lane workspace. [VERIFIED: 04-CONTEXT.md D-13/D-14] |
| PLAY-06 | Final regression checklist. | Separate final-checkpoint review scope for every earlier frozen point. [VERIFIED: 04-CONTEXT.md D-14/D-15] |
| PLAY-07 | Separate manual and automated evidence. | Do not write JudgeResult, ModelRun, or score_run. [VERIFIED: 04-CONTEXT.md D-01/D-16; app/services/scoring.py:1-17] |
</phase_requirements>

## Project Constraints (from AGENTS.md)

- Preserve router -> service -> SQLAlchemy layering and separate control/preview origins. [VERIFIED: AGENTS.md]
- Make the minimum surgical change; do not refactor evaluator behavior. [VERIFIED: AGENTS.md]
- Preserve unrelated data/arena.db and .gsd artifacts. [VERIFIED: task assignment; git status --short, 2026-08-14]
- Native HTML/CSS/JavaScript only: no React, component library, registry, external font, or UI package. [VERIFIED: 04-UI-SPEC.md]
- Existing project skill arena-task-admission is not applicable because it governs benchmark-suite admission, not authoring review. [VERIFIED: .agents/skills/arena-task-admission/SKILL.md; 04-CONTEXT.md]

## Summary

Implement Phase 4 as a dedicated authoring-review service and aggregate beside AuthoringCheckpoint, not as a JudgeResult or ModelRun extension. The lane set already persists frozen_snapshot_json and Phase 3 emits a preview URL only after a ready manifest validates; review eligibility must reuse both facts. [VERIFIED: app/models.py:182-238,316-337; app/services/authoring_execution.py:714-740]

Use a stable review-cell head containing a state generation and an append-only child revision ledger. A transaction conditionally claims the expected generation, inserts a complete server-resolved snapshot revision, advances the head, and commits. The existing draft write uses exactly this conditional-update-before-mutation CAS shape. [VERIFIED: app/services/task_authoring.py:377-460; CITED: https://docs.sqlalchemy.org/en/20/orm/session_basics.html]

Phase 4 makes no AI, model, judge, or external API calls. Automated/deterministic/model-judge material remains optional, source-labelled, collapsed, and read-only; it never selects, merges into, or changes manual verdicts or score denominators. [VERIFIED: 04-CONTEXT.md D-01/D-08/D-16; .planning/REQUIREMENTS.md PLAY-07]

**Primary recommendation:** Add authoring_review projection/write logic and two new test modules first, then extend the current initialized-lane workspace with a central lazy preview and literal UI4-01..UI4-22 browser matrix. [VERIFIED: 04-CONTEXT.md; app/static/app.js:983-986]

## Architectural Responsibility Map

| Capability | Primary Tier | Secondary Tier | Rationale |
|------------|-------------|----------------|-----------|
| Eligibility and provenance resolution | API / Backend | Database / Storage | Server, not browser, resolves frozen snapshot, ready checkpoint, lane, and artifact. [VERIFIED: 04-CONTEXT.md D-02/D-09/D-17] |
| Review CAS/history | Database / Storage | API / Backend | One transaction owns head generation and immutable revision insertion. [CITED: https://docs.sqlalchemy.org/en/20/orm/session_basics.html] |
| Checkpoint game serving | Frontend Server | Browser / Client | preview_app alone owns manifest-scoped checkpoint files. [VERIFIED: app/main.py:207-248] |
| Selector, grid, dirty recovery, accessibility | Browser / Client | API / Backend | Browser has disposable local drafts but adopts matching server truth only. [VERIFIED: 04-CONTEXT.md D-11/D-18/D-19/D-20] |
| Evidence drawer | API / Backend | Browser / Client | Typed read-only projection must remain non-scoring. [VERIFIED: 04-CONTEXT.md D-01/D-16] |

## Standard Stack

| Library | Version | Purpose | Why Standard |
|---------|---------|---------|--------------|
| FastAPI | existing >=0.115 | Strict review routes and conflict responses. | Existing authoring router uses the same error boundary. [VERIFIED: pyproject.toml:5-14; app/routers/authoring_router.py:32-42] |
| SQLAlchemy async + aiosqlite | existing >=2.0 / >=0.20 | Atomic review head/revision persistence. | Existing AsyncSession authoring aggregate. [VERIFIED: pyproject.toml:5-14; app/database.py:1-29] |
| Pydantic | existing FastAPI dependency | Extra-forbid write DTOs and bounded fields. | Current authoring schemas use strict models. [VERIFIED: app/schemas.py:212-253,269-381] |
| Native HTML/CSS/JS | existing static app | Radios, note, history, iframe and responsive comparison grid. | UI4 forbids a new UI stack. [VERIFIED: 04-UI-SPEC.md] |
| Playwright | existing >=1.45 | Real Chromium UI4 proof. | Existing Phase 3 browser-contract style. [VERIFIED: pyproject.toml:5-14; tests/test_authoring_execution_browser.py:1-23] |

**Installation:** None. This phase installs no packages, so a Package Legitimacy Audit is not applicable. [VERIFIED: 04-UI-SPEC.md; pyproject.toml:5-14]

## Architecture Patterns

### System Architecture Diagram

    selector -> GET review projection -> router -> authoring_review service
                                              |-> frozen lane-set snapshot
                                              |-> ready verified checkpoint
                                              |-> review head + revisions
                                              |-> typed read-only evidence
    deliberate Load preview -> server preview_url -> preview-origin singleton iframe
    Save(expected generation, reviewer, verdict, note) -> CAS transaction
                                                    |-> stale: reload truth, explicit re-apply
                                                    |-> success: append revision + advance head

### Recommended Project Structure

    app/models.py                       review head/revision ORM relationships
    app/schemas.py                      strict review DTOs
    app/routers/authoring_router.py     thin projection/history/write endpoints
    app/services/authoring_review.py    eligibility, frozen snapshot, CAS, regression
    app/static/app.js                   review state/currentness/single iframe
    app/static/style.css                UI4 layout and focus/overflow states
    tests/test_authoring_review.py      API/service/provenance tests
    tests/test_authoring_review_browser.py UI4 real-Chromium tests

### Pattern 1: frozen scoring snapshot

Resolve review scoring points from AuthoringLaneSet.frozen_snapshot_json rather than mutable DraftTask rows. Every inserted revision snapshots the original scoring-point identity/content digest and origin round, frozen revision, reviewer, server timestamp, lane, checkpoint, manifest/artifact hashes, verdict, and note. A changed content hash is a new review version; old revisions remain visible. [VERIFIED: 04-CONTEXT.md D-02/D-04/D-15; app/services/authoring_lanes.py:322-332]

### Pattern 2: aggregate head plus append-only revision

Create a stable cell head keyed by lane set/frozen revision, lane, checkpoint/artifact, original point version, and scope (ordinary or final regression). Its only mutable truth is latest generation/reference; each successful save inserts an immutable child revision. Use one AsyncSession per task and a conditional SQL update; SQLAlchemy documents AsyncSession as mutable task-local state. [VERIFIED: 04-CONTEXT.md D-06/D-15; CITED: https://docs.sqlalchemy.org/en/20/orm/session_basics.html]

### Pattern 3: authoritative projection and stale recovery

The review projection returns only ready verified checkpoints, frozen points, latest manual revision/generation/history, and optional typed evidence. Every browser response must match the complete active key and request sequence before paint. Failed saves retain local dirty value/note; stale writes reload server truth and require explicit re-apply. [VERIFIED: 04-CONTEXT.md D-11/D-17/D-18; app/static/app.js:1107-1130]

### Pattern 4: singleton lazy preview

Do not reuse Phase 3 preview mounting unchanged: it removes iframe elements only inside the selected lane card. Phase 4 must clear the central preview host before selection changes, restore focus to the former Load control, and create one sandboxed frame only after explicit Load and exact origin/checkpoint validation. [VERIFIED: app/static/app.js:888-897,973-980; 04-CONTEXT.md D-09/D-10/D-19]

### Pattern 5: explicit final regression scope

Ordinary review projects only selected-round points. Final-round view adds an ordered regression section of each earlier frozen point per lane against that lane final checkpoint. Those revisions have a distinct scope and never replace original-round verdicts. [VERIFIED: 04-CONTEXT.md D-14/D-15; 04-UI-SPEC.md UI4-13]

### Pattern 6: native accessible manual cell

Use labelled fieldset/legend and native radios, persistent note label, explicit Save/Retry/Re-apply, atomic live state, read-only newest-first history, and collapsed source-labelled evidence. Use textContent for all review, provenance and evidence data. At 1280 align one/two lane cells; at 1024/800 use a local scroller; below 680 stack lane cells with 44px controls and no document overflow. [VERIFIED: 04-CONTEXT.md D-08/D-19/D-20; 04-UI-SPEC.md UI4-17..UI4-22]

## Don't Hand-Roll

| Problem | Do not build | Use instead | Why |
|---------|--------------|-------------|-----|
| Checkpoint path resolution | Browser-built URL/path | Existing server-issued preview URL and manifest resolver. | Maintains separate origin and membership checks. [VERIFIED: app/main.py:214-248; app/services/authoring_execution.py:730-739] |
| Manual scoring | New score denominator / score reconciliation | No score_run call or evaluator write. | Manual review is authoring evidence only. [VERIFIED: 04-CONTEXT.md D-01/D-16; app/services/scoring.py:1-17] |
| Tri-state UI | Clickable ARIA cards | Native radio group and labels. | Correct keyboard behavior is binding UI4. [VERIFIED: 04-UI-SPEC.md UI4-21] |
| Revision overwrite | In-place verdict update | Head generation plus immutable child ledger. | Required audit and CAS behavior. [VERIFIED: 04-CONTEXT.md D-06] |
| Dirty dialog | A second modal system | Existing guarded-navigation dialog pattern. | Existing focus-preserving explicit guard. [VERIFIED: app/static/app.js:1304-1314] |

## Common Pitfalls

1. **Mutable rubric drift:** displaying current draft text for a frozen lane set destroys provenance. Resolve frozen_snapshot_json and snapshot every write. [VERIFIED: 04-CONTEXT.md D-04; app/models.py:182-199]
2. **Last-write-wins:** a held save must not overwrite a newer cell. Require expected generation, return 409 on failed claim, reload truth, and make re-apply explicit. [VERIFIED: 04-CONTEXT.md D-06/D-18; app/services/task_authoring.py:377-460; CITED: https://fastapi.tiangolo.com/tutorial/handling-errors/]
3. **Cross-lane iframe:** Phase 3 local card removal is insufficient. Centralize unload/load and reject non-current URLs. [VERIFIED: app/static/app.js:973-980; 04-CONTEXT.md D-10/D-11]
4. **Evidence prefill:** never initialize a manual radio from deterministic/model result or invoke a judge/model call. [VERIFIED: 04-CONTEXT.md D-01/D-16]
5. **Invalid write target:** verify checkpoint readiness/manifest membership in service for reads and writes, not only UI. [VERIFIED: 04-CONTEXT.md D-17; tests/test_authoring_checkpoint_preview.py:43-66]
6. **Unsaved versus saved untested:** no revision is unsaved default; a saved untested is an ordinary attributed revision. [VERIFIED: 04-CONTEXT.md D-05/D-07]

## Assumptions Log

| # | Claim | Section | Risk if Wrong |
|---|-------|---------|---------------|
| A1 | Names ManualReviewCell, ManualReviewRevision, authoring_review.py, and stale_review_generation are recommended names only. | Structure/CAS | Planner must choose final names. |
| A2 | Head rows should be created lazily at first save; no head/revision represents unsaved default. | Persistence | If eager rows are preferred, export/read projection must preserve D-07 distinction. |
| A3 | Reviewer/note bounds should follow existing text-length conventions; exact numbers remain discretionary. | DTO | Tests need final bounds. |
| A4 | Authoring checkpoint-compatible automated evidence may initially be empty. | Drawer | UI must truthfully render empty read-only state, not manufacture evidence. |

## Resolved Planning Decisions

1. **Automated evidence join:** JudgeResult is linked to ModelRun, while inspected authoring checkpoint rows do not expose an evaluator-evidence foreign key. Phase 4 implements the typed read-only drawer with a truthful empty state (`暂无已关联证据`) unless evidence can be joined by the exact checkpoint `artifact_sha256`; it never guesses, cross-run joins, preselects, or mutates a manual verdict. [VERIFIED: app/models.py:58-104,202-337; 04-CONTEXT.md D-01/D-16]
2. **Exact text limits:** `reviewer_display_name` is trimmed, nonblank, and limited to 120 Unicode code points; `note` is plain text limited to 2000 Unicode code points and may be empty. The database uses text columns while Pydantic and the service enforce the same boundaries. Boundary tests cover 0/1/120/121 for reviewer attribution and 0/2000/2001 for notes. [RESOLVED: repository naming sizes plus Phase 4's bounded-input requirement]

## Environment Availability

| Dependency | Required By | Available | Version | Fallback |
|------------|-------------|-----------|---------|----------|
| Python | service/tests | yes | 3.14.6; project requires >=3.12. [VERIFIED: local command, 2026-08-14; pyproject.toml:5] | — |
| uv | locked setup | yes | 0.11.24. [VERIFIED: local command, 2026-08-14] | existing environment |
| Node | static syntax check | yes | v24.18.0. [VERIFIED: local command, 2026-08-14] | — |
| Playwright CLI | UI4 Chromium proof | yes | 1.62.1. [VERIFIED: local command, 2026-08-14] | no substitute |
| Separate preview app | isolated playtest | yes in application | preview port must differ from control port. [VERIFIED: app/main.py:44-79] | no control-origin fallback |

The pre-existing broad Phase 3 test invocation exceeded the 60-second research tool limit, so no baseline-suite pass is claimed. This does not block planning; run focused Phase 4 commands and the full suite during execution. [VERIFIED: local command, 2026-08-14]

## Validation Architecture

### Test Framework

| Property | Value |
|----------|-------|
| Framework | unittest with temporary SQLite/filesystem fixtures; Playwright Chromium for browser contracts. [VERIFIED: tests/test_authoring_execution.py:1-72; tests/test_authoring_execution_browser.py:1-23] |
| Config file | none; discovery is tests/test_*.py. [VERIFIED: pyproject.toml:1-14] |
| Quick run command | python -m unittest -v tests.test_authoring_review tests.test_authoring_review_browser [ASSUMED: Wave 0 files] |
| Full suite command | python -m unittest discover -s tests -p test_*.py. [VERIFIED: 03-RESEARCH.md:374-377] |

### Phase Requirements -> Test Map

| Req ID | Behavior | Test Type | Automated Command | File Exists? |
|--------|----------|-----------|-------------------|-------------|
| PLAY-01 | Ready checkpoint has one lazy separate-origin preview; invalid has no frame/write. | API + Chromium | python -m unittest -v tests.test_authoring_review.AuthoringReviewEligibilityTests tests.test_authoring_review_browser.AuthoringReviewBrowserTests.test_preview_singleton | No - Wave 0 |
| PLAY-02 | Switch unloads old frame and mismatched held response is inert. | Chromium race | python -m unittest -v tests.test_authoring_review_browser.AuthoringReviewBrowserTests.test_switch_and_late_projection | No - Wave 0 |
| PLAY-03 | Pass/fail/saved-untested/note and failed-save dirty retention. | service/API/browser | python -m unittest -v tests.test_authoring_review.AuthoringManualVerdictTests tests.test_authoring_review_browser.AuthoringReviewBrowserTests.test_dirty_retry | No - Wave 0 |
| PLAY-04 | Revision snapshots attribution/frozen-point/lane/checkpoint/artifact/time. | service provenance | python -m unittest -v tests.test_authoring_review.AuthoringReviewProvenanceTests | No - Wave 0 |
| PLAY-05 | One/two-lane ordered comparison and newest-first history. | projection + Chromium | python -m unittest -v tests.test_authoring_review.AuthoringReviewProjectionTests tests.test_authoring_review_browser.AuthoringReviewBrowserTests.test_comparison | No - Wave 0 |
| PLAY-06 | Final view repeats prior points against final checkpoint as separate scope. | service + Chromium | python -m unittest -v tests.test_authoring_review.AuthoringRegressionChecklistTests tests.test_authoring_review_browser.AuthoringReviewBrowserTests.test_final_regression | No - Wave 0 |
| PLAY-07 | Manual write does not mutate JudgeResult/ModelRun/score; evidence is read-only. | integration + Chromium | python -m unittest -v tests.test_authoring_review.AuthoringEvidenceSeparationTests tests.test_authoring_review_browser.AuthoringReviewBrowserTests.test_evidence_never_prefills | No - Wave 0 |

### Required browser matrix

Create the literal UI4-01 through UI4-22 matrix in tests/test_authoring_review_browser.py: zero/one/two lanes; loading/read error; valid/invalid preview; dirty/stale/retry/re-apply; manual/evidence separation; final regression; 0/1/many history; 1280/1024/800/680/679 containment; keyboard/live-region focus order; reduced motion. Reuse real-Chromium fixture style, not DOM-only assertions. [VERIFIED: 04-UI-SPEC.md UI4-01..UI4-22; tests/test_authoring_execution_browser.py:1-23]

### Sampling Rate

- Per task commit: quick review test command, py_compile changed Python modules, node --check app/static/app.js, and git diff --check. [VERIFIED: 03-VERIFICATION.md:76-80]
- Per wave merge: Phase 4 focused review tests. [ASSUMED]
- Phase gate: full unittest discovery green and UI4 matrix complete. [VERIFIED: .planning/config.json; 04-UI-SPEC.md]

### Wave 0 Gaps

- [ ] tests/test_authoring_review.py - ORM/DTO/API, eligibility, CAS/history, provenance, regression, evidence separation.
- [ ] tests/test_authoring_review_browser.py - UI4 literal real-Chromium matrix and preview/focus/race tests.
- [ ] No package/framework installation. [VERIFIED: pyproject.toml:5-14]

## Security Domain

| ASVS Category | Applies | Standard Control |
|---------------|---------|-----------------|
| V2 Authentication | No | Attribution is not verified identity; do not add pseudo-auth. [VERIFIED: 04-CONTEXT.md D-03] |
| V3 Session Management | Yes | Server validates IDs/active key/generation for every request; local storage stays opaque binding only. [VERIFIED: app/static/app.js:739-788; 04-CONTEXT.md D-11] |
| V4 Access Control | Yes | Server resolves frozen lane/checkpoint; control origin has no checkpoint-file route. [VERIFIED: app/main.py:207-248; 04-CONTEXT.md D-09] |
| V5 Input Validation | Yes | Extra-forbid DTOs, bounded plain text, server-owned hashes/time/URL/path. [VERIFIED: app/schemas.py:212-253; 04-CONTEXT.md D-02/D-08/D-09] |
| V6 Cryptography | Yes | Reuse Phase 3 SHA-256 provenance; never custom hash. [VERIFIED: app/models.py:323-334; 04-CONTEXT.md D-02] |

| Threat | STRIDE | Mitigation |
|--------|--------|------------|
| Forged lane/checkpoint/artifact/scoring identity | Tampering | Server-resolve immutable review snapshot; browser submits only manual input and expected generation. [VERIFIED: 04-CONTEXT.md D-02/D-09/D-11] |
| Stale/duplicate save | Tampering / repudiation | CAS, append-only revision, 409, reload truth, explicit re-apply. [VERIFIED: 04-CONTEXT.md D-06/D-18] |
| Note/name/evidence injection | Tampering / disclosure | Plain bounded textContent only; never HTML/URL/selector/shell/judge prompt. [VERIFIED: 04-CONTEXT.md D-08; 04-UI-SPEC.md] |
| Preview-origin confusion | Elevation / disclosure | Exact URL/origin guard, no same-origin sandbox token, noopener, preview-only route. [VERIFIED: 04-CONTEXT.md D-09/D-10/D-12; app/main.py:207-248] |
| Automated evidence alters human verdict | Integrity | Separate aggregate and typed read-only drawer; dedicated negative tests. [VERIFIED: 04-CONTEXT.md D-01/D-16] |

## Sources

### Primary (HIGH confidence)

- 04-CONTEXT.md and 04-UI-SPEC.md - binding Phase 4 decisions and UI4 matrix.
- app/models.py:107-337 - authoring aggregate boundaries.
- app/services/authoring_execution.py:714-740 and app/main.py:207-248 - checkpoint and preview boundary.
- app/services/task_authoring.py:377-460 - existing conditional CAS pattern.
- app/static/app.js:694-980,1304-1314 - currentness, preview, dirty navigation.
- tests/test_authoring_checkpoint_preview.py and tests/test_authoring_execution_browser.py - real checkpoint/browser patterns.

### Secondary (MEDIUM confidence)

- https://fastapi.tiangolo.com/tutorial/handling-errors/ - structured route errors.
- https://docs.sqlalchemy.org/en/20/orm/session_basics.html - task-local session/concurrency.

## Metadata

**Confidence breakdown:**

- Standard stack: HIGH - no new dependencies. [VERIFIED: pyproject.toml:5-14]
- Architecture: HIGH - direct upstream code seams plus locked context. [VERIFIED: app/models.py:182-337; 04-CONTEXT.md]
- Pitfalls: HIGH - explicit locked/UI states and existing preview tests. [VERIFIED: 04-CONTEXT.md; 04-UI-SPEC.md]

**Research date:** 2026-08-14
**Valid until:** 2026-09-13. [ASSUMED]
