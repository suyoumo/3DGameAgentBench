"""Regression tests verifying default result/log paths live on Desktop, never /tmp."""
from __future__ import annotations

from pathlib import Path

from scripts import (
    batch_health,
    calibrate_mutant_recall,
    hardbench_results,
    launch_eval_from_pack,
    rejudge_all,
    run_batch_supervisor,
)


def _is_under_tmp(path: Path) -> bool:
    resolved = path.expanduser().resolve()
    return any(
        resolved.is_relative_to(root)
        for root in (Path("/tmp").resolve(), Path("/private/tmp").resolve())
    )


def test_default_result_and_log_paths_are_on_desktop_not_tmp():
    desktop = (Path.home() / "Desktop").resolve()

    assert not _is_under_tmp(hardbench_results.DEFAULT_OUTPUT_DIR)
    assert hardbench_results.DEFAULT_OUTPUT_DIR.resolve().is_relative_to(desktop)

    assert not _is_under_tmp(launch_eval_from_pack.DEFAULT_RESULTS_ROOT)
    assert launch_eval_from_pack.DEFAULT_RESULTS_ROOT.resolve().is_relative_to(desktop)
    default_eval_dir = launch_eval_from_pack._default_output_dir("codex")
    assert default_eval_dir.resolve().is_relative_to(desktop)

    assert not _is_under_tmp(rejudge_all.BASELINE)
    assert not _is_under_tmp(rejudge_all.OUT)
    assert rejudge_all.OUT.resolve().is_relative_to(desktop)

    assert not _is_under_tmp(run_batch_supervisor.CONFIG)
    assert run_batch_supervisor.CONFIG.resolve().is_relative_to(desktop)
    for prov in run_batch_supervisor.PROVIDERS:
        assert not _is_under_tmp(Path(prov["env"]))


def test_launch_eval_from_pack_output_dir_is_optional_with_desktop_default():
    parser = launch_eval_from_pack.build_parser()
    args = parser.parse_args(["--runs-dir", "/var/empty", "--pack-dir", "/var/empty"])
    assert args.output_dir is None


def test_batch_health_reads_spec_root_supervisor_logs(tmp_path):
    log_dir = tmp_path / "_supervisor_logs"
    log_dir.mkdir()
    (log_dir / "drv-testp.log").write_text(
        '{"provider": "testp", "status": "completed", "seconds": 42}\n',
        encoding="utf-8",
    )
    stats = batch_health.driver_stats(tmp_path)
    assert "testp" in stats
    assert stats["testp"]["completed"] == 1
    assert stats["testp"]["median_seconds"] == 42


def test_calibrate_mutant_recall_has_desktop_default_output():
    # Ensure calibrate_mutant_recall imports cleanly and references Desktop default
    src = Path(calibrate_mutant_recall.__file__).read_text(encoding="utf-8")
    assert "3DGameAgentBench_Results" in src
    assert 'Path("/tmp' not in src
