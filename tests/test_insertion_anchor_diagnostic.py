import pytest

from app.services.scene_harness import Insertion, InvalidAttempt, insert_bytes


def insertion(before):
    return Insertion(path="index.html", before=before, code="console.log(1);", rationale="probe")


def test_a_duplicate_anchor_reports_how_often_it_occurs():
    page = b"<body>\nloop();\n</body>\nloop();\n"
    with pytest.raises(InvalidAttempt) as error:
        insert_bytes(page, insertion("loop();"))
    message = str(error.value)
    assert "occurs 2 times" in message
    assert "longer anchor" in message


def test_a_unique_anchor_still_inserts():
    page = b"<body>\nstart();\n</body>\n"
    result = insert_bytes(page, insertion("start();"))
    assert result.count(b"console.log(1);") == 1
