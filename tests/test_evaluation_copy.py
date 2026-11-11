"""A storage optimization must preserve independent artifacts and source bytes."""
import shutil
import stat
from types import SimpleNamespace

import pytest

from app.services import evaluation_copy as copies
from app.services.folder_eval import snapshot, web_files


@pytest.mark.parametrize("clone_available", [False, True])
def test_copies_have_independent_writes_in_both_directions(tmp_path, monkeypatch, clone_available):
    if clone_available and copies._clonefile is None:
        pytest.skip("Native clonefile is unavailable")
    if not clone_available:
        monkeypatch.setattr(copies, "_clonefile", None)
    original = b"retained evidence\n" * 4096
    source, target = tmp_path / "source", tmp_path / "target"
    source.write_bytes(original)
    copies.copy_evaluation_file(source, target)
    assert target.read_bytes() == original
    assert source.stat().st_ino != target.stat().st_ino
    assert source.stat().st_nlink == target.stat().st_nlink == 1
    with target.open("r+b") as handle:
        handle.write(b"edited")
    assert source.read_bytes() == original
    target_bytes = target.read_bytes()
    with source.open("r+b") as handle:
        handle.write(b"source")
    assert target.read_bytes() == target_bytes


def test_unsupported_volume_falls_back_to_independent_copy(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(copies, "_clonefile", lambda *args: calls.append(args) or -1)
    source, target = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"complete bytes")
    copies.copy_evaluation_file(source, target)
    assert len(calls) == 1
    assert target.read_bytes() == source.read_bytes()
    assert target.stat().st_ino != source.stat().st_ino


def test_existing_destination_and_same_file_keep_copyfile_semantics(tmp_path, monkeypatch):
    monkeypatch.setattr(copies, "_clonefile", lambda *args: pytest.fail("Must not clone over a file"))
    source, target = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"new")
    target.write_bytes(b"old bytes")
    copies.copy_evaluation_file(source, target)
    assert target.read_bytes() == b"new"
    with pytest.raises(shutil.SameFileError):
        copies.copy_evaluation_file(source, source)


def test_readonly_source_uses_normal_writable_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(copies, "_clonefile", lambda *args: pytest.fail("Readonly metadata must not be cloned"))
    source, target = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"readonly source")
    source.chmod(0o400)
    copies.copy_evaluation_file(source, target)
    with target.open("r+b") as handle:
        handle.write(b"edit")
    assert source.read_bytes() == b"readonly source"


@pytest.mark.parametrize("flags,expect_clone", [(0x20, True), (0x22, False)])
def test_compression_flag_allows_clone_but_immutable_flag_does_not(
        tmp_path, monkeypatch, flags, expect_clone):
    source, target = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"compressed evidence bytes")
    original_lstat = type(source).lstat
    calls = []

    def lstat(path):
        result = original_lstat(path)
        if path == source:
            return SimpleNamespace(st_mode=result.st_mode, st_flags=flags)
        return result

    def clone(origin, destination, options):
        calls.append((origin, destination, options))
        shutil.copyfile(origin, destination)
        return 0

    monkeypatch.setattr(stat, "UF_COMPRESSED", 0x20, raising=False)
    monkeypatch.setattr(type(source), "lstat", lstat)
    monkeypatch.setattr(copies, "_clonefile", clone)
    copies.copy_evaluation_file(source, target)
    assert bool(calls) is expect_clone
    assert target.read_bytes() == source.read_bytes()
    assert target.stat().st_ino != source.stat().st_ino


def test_game_insertions_do_not_change_original_snapshot(tmp_path):
    original = tmp_path / "original"
    original.mkdir()
    (original / "index.html").write_text("<script>window.count=0;</script>")
    source, game = tmp_path / "source", tmp_path / "game"
    snapshot(original, web_files(original), source)
    snapshot(source, web_files(source), game)
    with (game / "index.html").open("r+b") as handle:
        handle.write(b"<script>window.count=1;</script>")
    assert (source / "index.html").read_bytes() == (original / "index.html").read_bytes()
    assert (game / "index.html").read_bytes() != (source / "index.html").read_bytes()
