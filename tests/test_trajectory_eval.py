import pytest

from app.services.trajectory_eval import compile_rounds, summarize


def fixture_rounds():
    return compile_rounds({"rounds": [
        {"entry": "cp1/index.html", "introduce": [{"id": "a"}, {"id": "b"}]},
        {"entry": "cp2/index.html", "introduce": [{"id": "c"}]},
        {"entry": "cp3/index.html", "retire": ["a"], "introduce": [{"id": "a_v2"}],
         "absence": [{"id": "absent_a", "level": "behavior"}]}]})


def judged(rounds, outcomes):
    for item, values in zip(rounds, outcomes):
        item.update(task_status="completed", run={"status": "completed", "score": 0.5,
                    "judge_results": [{"criterion_id": cid, "passed": passed, "confidence": .2,
                                       "failure_category": "incomplete"} for cid, passed in values.items()]})
    return summarize(rounds)


def test_components_events_and_replacement():
    rounds = fixture_rounds()
    result = judged(rounds, [{"a": True, "b": False}, {"a": False, "b": True, "c": True},
                             {"b": True, "c": True, "a_v2": True, "absent_a": True}])
    assert result["rounds"][1]["counts"]["reg"] == {"passed": 1, "evaluated": 2, "total": 2, "rate": .5}
    assert result["regression_events"] == [{"round": 2, "criterion_id": "a", "touched": None}]
    assert result["survival"][1]["rate"] == 0
    assert result["survival"][2]["retired"] == 1
    assert result["rounds"][2]["rem"] == 1
    assert result["rounds"][2]["counts"]["rem_field"]["rate"] is None
    assert result["tax"] is result["pass_n"] is None


def test_missing_and_infrastructure_are_not_failures():
    rounds = fixture_rounds()
    result = judged(rounds, [{"a": True}, {}, {}])
    assert result["survival"][1]["rate"] is None
    assert result["survival"][1]["total"] == 1
    rounds[0]["run"]["score"] = None
    result = summarize(rounds)
    assert result["rounds"][0]["score"] is None
    assert result["regression_events"] == []


def test_not_evaluated_and_duplicate_rows():
    rounds = fixture_rounds()
    judged(rounds, [{"a": True, "b": False}, {}, {}])
    rounds[0]["run"]["judge_results"][1]["evidence_type"] = "not_evaluated"
    rounds[0]["run"]["judge_results"].append({"criterion_id": "a", "passed": False})
    assert summarize(rounds)["rounds"][0]["counts"]["new"]["evaluated"] == 1


def test_survival_can_recover_not_absorbing():
    rounds = fixture_rounds()
    result = judged(rounds, [{"b": True}, {"b": False}, {"b": True}])
    assert [x["rate"] for x in result["survival"][:3]] == [1, 0, 1]


def test_invalid_reuse_rejected():
    with pytest.raises(ValueError):
        compile_rounds({"rounds": [{"entry": "1", "introduce": [{"id": "a"}, {"id": "a"}]}]})


def test_unmeasurable_is_terminal_and_never_zero():
    rounds = fixture_rounds()[:1]
    rounds[0].update(task_status="unmeasurable", run={"status": "unmeasurable", "score": None})
    result = summarize(rounds)
    assert result["complete"] and result["final"] is None
    assert result["rounds"][0]["counts"]["new"]["evaluated"] == 0
