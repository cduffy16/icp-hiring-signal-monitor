from unittest.mock import patch

from services import salesforce as sf

VALID_ID = "001XX000003DHPh"  # 15 chars, matches SF_ID_RE
ANOTHER_VALID_ID = "006XX000003DHPh"


def test_is_valid_sf_id():
    assert sf.is_valid_sf_id(VALID_ID)
    assert sf.is_valid_sf_id(VALID_ID + "AAA")  # 18-char form
    assert not sf.is_valid_sf_id("not-an-id")
    assert not sf.is_valid_sf_id("")
    assert not sf.is_valid_sf_id(None)


def test_escape_soql_neutralizes_quotes_and_backslashes():
    assert sf.escape_soql("O'Brien") == "O\\'Brien"
    assert sf.escape_soql("back\\slash") == "back\\\\slash"


def test_clean_record_strips_attributes_and_flattens_owner():
    raw = {
        "attributes": {"type": "Account", "url": "/services/..."},
        "Id": VALID_ID,
        "Name": "Acme Corp",
        "Owner": {"attributes": {"type": "User"}, "Name": "Jane Rep"},
    }
    cleaned = sf.clean_record(raw)
    assert "attributes" not in cleaned
    assert cleaned["Owner"] == "Jane Rep"
    assert cleaned["Name"] == "Acme Corp"


def test_fetch_account_rejects_invalid_id():
    with patch("services.salesforce.sf_query") as mock_query:
        result = sf.fetch_account("not-a-real-id")
        mock_query.assert_not_called()
        assert result is None


def test_fetch_account_returns_cleaned_record():
    fake_response = {"records": [{"attributes": {}, "Id": VALID_ID, "Name": "Acme Corp"}]}
    with patch("services.salesforce.sf_query", return_value=fake_response) as mock_query:
        result = sf.fetch_account(VALID_ID)
        assert mock_query.call_count == 1
        assert VALID_ID in mock_query.call_args[0][0]
        assert result == {"Id": VALID_ID, "Name": "Acme Corp"}


def test_fetch_account_returns_none_when_not_found():
    with patch("services.salesforce.sf_query", return_value={"records": []}):
        assert sf.fetch_account(VALID_ID) is None


def test_fetch_account_swallows_query_errors():
    with patch("services.salesforce.sf_query", side_effect=RuntimeError("boom")):
        assert sf.fetch_account(VALID_ID) is None


def test_search_accounts_escapes_input_and_builds_like_query():
    with patch("services.salesforce.sf_query", return_value={"records": []}) as mock_query:
        sf.search_accounts("O'Brien Corp")
        soql = mock_query.call_args[0][0]
        assert "O\\'Brien Corp" in soql
        assert "LIKE" in soql


def test_search_accounts_empty_name_short_circuits():
    with patch("services.salesforce.sf_query") as mock_query:
        assert sf.search_accounts("") == []
        assert sf.search_accounts("   ") == []
        mock_query.assert_not_called()


def test_search_opportunities_requires_at_least_one_filter():
    with patch("services.salesforce.sf_query") as mock_query:
        result = sf.search_opportunities()
        mock_query.assert_not_called()
        assert result == []


def test_search_opportunities_rejects_invalid_account_id():
    with patch("services.salesforce.sf_query") as mock_query:
        result = sf.search_opportunities(account_id="bad-id")
        mock_query.assert_not_called()
        assert result == []


def test_search_opportunities_builds_combined_where_clause():
    with patch("services.salesforce.sf_query", return_value={"records": []}) as mock_query:
        sf.search_opportunities(account_id=ANOTHER_VALID_ID, stage="Negotiation")
        soql = mock_query.call_args[0][0]
        assert f"AccountId = '{ANOTHER_VALID_ID}'" in soql
        assert "StageName = 'Negotiation'" in soql
        assert " AND " in soql
