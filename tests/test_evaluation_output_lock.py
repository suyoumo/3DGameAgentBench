from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from app.services.evaluation_identity import output_lock


def test_same_output_excludes_another_writer_but_allows_nested_entry(tmp_path):
    entered, release = Event(), Event()

    def hold():
        with output_lock(tmp_path):
            with output_lock(tmp_path):
                entered.set()
                assert release.wait(timeout=5)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(hold)
        assert entered.wait(timeout=5)
        try:
            with pytest.raises(ValueError, match="already in use"):
                with output_lock(tmp_path):
                    pytest.fail("second writer entered")
        finally:
            release.set()
        future.result()
    with output_lock(tmp_path):
        pass


def test_exception_releases_output_without_deleting_the_lock_inode(tmp_path):
    with pytest.raises(RuntimeError):
        with output_lock(tmp_path):
            raise RuntimeError("interrupted")
    inode = (tmp_path / ".evaluation.lock").stat().st_ino
    with output_lock(tmp_path):
        assert (tmp_path / ".evaluation.lock").stat().st_ino == inode
