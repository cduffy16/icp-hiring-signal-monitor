from unittest.mock import patch

from services import gong

VALID_OPP_ID = "006XX000003DHPh"
VALID_ACCOUNT_ID = "001XX000003DHPh"


def _raw_call(title="Discovery call", brief="Talked about pricing objections"):
    return {
        "attributes": {},
        "Id": "a01XX000003DHPh",
        gong.GONG_TITLE_FIELD: title,
        gong.GONG_STARTED_FIELD: "2026-06-15T10:00:00.000+0000",
        gong.GONG_BRIEF_FIELD: brief,
        gong.GONG_KEYPOINTS_FIELD: "Key points here",
        gong.GONG_NEXTSTEPS_FIELD: "Send follow-up deck",
    }


def test_fetch_gong_conversations_prefers_opportunity_over_account():
    with patch("services.gong.sf_query", return_value={"records": [_raw_call()]}) as mock_query:
        results = gong.fetch_gong_conversations(account_id=VALID_ACCOUNT_ID, opp_id=VALID_OPP_ID)
        assert mock_query.call_count == 1
        soql = mock_query.call_args[0][0]
        assert gong.GONG_OPP_FIELD in soql
        assert len(results) == 1


def test_fetch_gong_conversations_falls_back_to_account_when_opp_empty():
    responses = [{"records": []}, {"records": [_raw_call()]}]
    with patch("services.gong.sf_query", side_effect=responses) as mock_query:
        results = gong.fetch_gong_conversations(account_id=VALID_ACCOUNT_ID, opp_id=VALID_OPP_ID)
        assert mock_query.call_count == 2
        second_soql = mock_query.call_args_list[1][0][0]
        assert gong.GONG_ACCOUNT_FIELD in second_soql
        assert len(results) == 1


def test_fetch_gong_conversations_no_ids_returns_empty():
    with patch("services.gong.sf_query") as mock_query:
        assert gong.fetch_gong_conversations() == []
        mock_query.assert_not_called()


def test_get_gong_call_rejects_invalid_id():
    with patch("services.gong.sf_query") as mock_query:
        assert gong.get_gong_call("not-an-id") is None
        mock_query.assert_not_called()


def test_search_gong_calls_scopes_to_opportunity_and_escapes_keyword():
    with patch("services.gong.sf_query", return_value={"records": []}) as mock_query:
        gong.search_gong_calls("O'Brien pricing", opp_id=VALID_OPP_ID)
        soql = mock_query.call_args[0][0]
        assert "O\\'Brien pricing" in soql
        assert f"{gong.GONG_OPP_FIELD} = '{VALID_OPP_ID}'" in soql
        assert gong.GONG_BRIEF_FIELD in soql


def test_search_gong_calls_empty_keyword_short_circuits():
    with patch("services.gong.sf_query") as mock_query:
        assert gong.search_gong_calls("") == []
        mock_query.assert_not_called()


def test_search_gong_calls_rejects_invalid_scoping_id():
    with patch("services.gong.sf_query") as mock_query:
        assert gong.search_gong_calls("pricing", opp_id="bad-id") == []
        mock_query.assert_not_called()


def test_format_call_truncates_by_default():
    raw = _raw_call(brief="x" * 1000)
    formatted = gong.format_call(raw)
    assert len(formatted["brief"]) == 600
    assert formatted["title"] == "Discovery call"
    assert formatted["date"] == "2026-06-15"


def test_format_call_no_truncation_when_requested():
    raw = _raw_call(brief="x" * 1000)
    formatted = gong.format_call(raw, truncate=None)
    assert len(formatted["brief"]) == 1000
