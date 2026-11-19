import json
from pathlib import Path

from app.services.deprecated.judge import _read_verdict_file


def test_utf8_bom_verdict_is_independent_of_windows_locale(tmp_path, monkeypatch):
    path = tmp_path / "verdict.json"
    path.write_text(json.dumps([{"criterion_id": "c", "passed": True, "reasoning": "护盾恢复正确"}],
                               ensure_ascii=False), encoding="utf-8-sig")
    read = Path.read_text
    def legacy_read(self, encoding=None, **kwargs):
        return read(self, encoding=encoding or "cp1252", **kwargs)
    monkeypatch.setattr(Path, "read_text", legacy_read)
    assert _read_verdict_file(path, [{"id": "c"}])[0]["judge_reasoning"] == "护盾恢复正确"


def test_invalid_utf8_verdict_is_unusable_not_uncaught_exception(tmp_path):
    path = tmp_path / "verdict.json"
    path.write_bytes(b'[{"reasoning":"\xff"}]')
    assert _read_verdict_file(path, [{"id": "c"}]) is None
