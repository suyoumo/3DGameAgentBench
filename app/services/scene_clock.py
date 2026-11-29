"""Host control of the page clock between a scene's preparation and its first action,
and, under freeze_clock=decisions, between an adaptive scene's decisions.

The clock is Playwright's page clock, installed before navigation. Once the prepared state has
been published, page time stops: requestAnimationFrame, timers, Date and performance.now do not
advance, so the prepared observation and screenshot show the state the first action starts from.
Host operations (evaluate, screenshot, input) still work. Page time runs again immediately before
the first action of any kind (a wait counts: scene_harness resumes before whichever action comes
first). Under the native_prefix policy a scene's leading prepare_after_actions actions run before
its preparation, with page time running; the stop then lasts from preparation until the next
action. Everything the host did to the clock is recorded in the scenario's runtime row and
disclosed to the judge.
"""
from __future__ import annotations

import asyncio
import datetime as dt

SOURCE = "playwright_page_clock"
FRAME_MS = 16             # one native frame of page time per publication step
PUBLICATION_STEPS = 60    # the existing one-second bound on publishing the prepared state
PAST = "Cannot fast-forward to the past"
NO_PREPARATION = frozenset({"null", "void 0", "undefined"})


def prepares_state(scenario):
    """Whether the scene's prepare_js does anything: a real preparation, not a null expression."""
    return scenario.prepare_js.strip() not in NO_PREPARATION


def freezes_preparation(scenario):
    """Whether the host may stop this scene's page clock after its preparation.

    Only a scene that prepares state and then acts on it qualifies. A reload starts a new
    document whose time origin equals the old one, which the reload evidence forbids, so a scene
    containing one keeps a running clock.
    """
    return (prepares_state(scenario)
            and scenario.acquisition_mode != "source"
            and not any(action.kind == "reload" for action in scenario.actions))


def freezes_decisions(scenario):
    """Whether, under freeze_clock=decisions, the host also stops page time between this scene's
    adaptive decisions: from the end of each fragment until the next fragment's first action.

    It applies to every adaptive scene, with or without preparation. Such a scene's actor cannot
    reload (scene_adaptive.RELOAD_UNAVAILABLE), for the reason freezes_preparation gives.
    """
    return scenario.acquisition_mode == "adaptive"


async def page_date(page):
    return await page.evaluate("Date.now()")


async def pause_page_clock(page):
    """Stop page time and return what happened, for the runtime row."""
    for _ in range(3):
        before = await page_date(page)
        target = dt.datetime.fromtimestamp(before / 1000, dt.timezone.utc) + dt.timedelta(milliseconds=FRAME_MS)
        try:
            await asyncio.wait_for(page.clock.pause_at(target), timeout=30)
            return {"outcome": "stopped_one_frame_ahead", "page_date_before_ms": before,
                    "page_date_stopped_ms": await page_date(page)}
        except Exception as error:
            if PAST not in str(error):
                raise
            # pause_at stops the clock first and advances it afterwards. Under load the call can
            # land after the target; the clock is then already stopped at the moment of the call.
            # Verify that instead of assuming it.
            first = await page_date(page)
            await asyncio.sleep(3 * FRAME_MS / 1000)
            if first == await page_date(page):
                return {"outcome": "stopped_at_call_target_already_past",
                        "page_date_before_ms": before, "page_date_stopped_ms": first}
            await page.clock.resume()  # Not stopped after all: leave it running and try again.
    raise RuntimeError("The page clock could not be stopped")


async def step_page_clock(page):
    """Run one native frame of page time while the clock stays stopped."""
    await page.clock.run_for(FRAME_MS)


async def resume_page_clock(page):
    """Run page time again and return the page time it resumes from."""
    stopped = await page_date(page)
    await page.clock.resume()
    return {"page_date_stopped_ms": stopped}
