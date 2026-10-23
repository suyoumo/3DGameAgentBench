import pytest

from app.services.model_json_envelope import parse_model_object


def test_actual_plain_preface_preserves_all_rejection_issues_and_raw_identity():
    raw = 'I’ll review each scenario against the original source.\n{"issues":["unsafe"],"approved":false}'
    data, record = parse_model_object(raw)
    assert data == {'issues': ['unsafe'], 'approved': False}
    assert record['schema_or_semantics_modified'] is False
    assert record['prefix'].startswith('I’ll review')


@pytest.mark.parametrize('raw', ['note\n{}\n{}', 'note\n{} trailing', 'a' * 501 + '{}',
                                  'prefix [x]\n{}', '{broken}\n{"approved":true}', 'note\n[]'])
def test_ambiguous_or_partial_json_never_selected_as_success(raw):
    with pytest.raises(ValueError):
        parse_model_object(raw)
