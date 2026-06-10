# ICP Hiring Signal Monitor

Checks target accounts for ML/AI hiring activity, scores them with Claude, and routes alerts to Slack + Salesforce. Useful for catching high-intent accounts before they're already in a vendor evaluation.

There's also `hiring_signals_mntn.py` which does the same thing but for CTV/paid media buying signals — same pipeline, different query and rubric.

## How it works

Pulls ML/AI job postings from JSearch (RapidAPI) for a given company, scans the descriptions for signals like training data pain, fine-tuning work, or LLM development, then passes that to Claude to get a HIGH/MEDIUM/LOW score and a suggested outreach angle. HIGH and MEDIUM fire a Slack alert with a direct SF link; everything gets written back to the Account object either way.

## Setup

```bash
pip install -r requirements.txt
playwright install chromium
cp .env.example .env
```

Fill in your keys in `.env`, then run against a single account:

```python
from hiring_signals import run_hiring_signal_check
result = run_hiring_signal_check("Acme Corp", "001XXXXXXXXXXXXXXXXX")
```

Or loop through a list from Salesforce:

```python
from simple_salesforce import Salesforce
from hiring_signals import run_hiring_signal_check
import os

sf = Salesforce(
    username=os.getenv("SF_USERNAME"),
    password=os.getenv("SF_PASSWORD"),
    security_token=os.getenv("SF_SECURITY_TOKEN")
)
accounts = sf.query("SELECT Id, Name FROM Account WHERE Type = 'Prospect' AND ICP_Hiring_Signal__c = null")
for acct in accounts["records"]:
    run_hiring_signal_check(acct["Name"], acct["Id"])
```

## Salesforce fields

Add these custom fields to the Account object:

| Field | Type |
|-------|------|
| `ICP_Hiring_Signal__c` | Text |
| `ICP_Open_ML_Roles__c` | Number |
| `ICP_Open_Marketing_Roles__c` | Number |
| `ICP_Key_Signals__c` | Long Text (255) |
| `ICP_Last_Scored__c` | DateTime |

`ICP_Open_ML_Roles__c` is written by `hiring_signals.py`, `ICP_Open_Marketing_Roles__c` by `hiring_signals_mntn.py`.

## API (app.py)

- `POST /enrich` — scrapes a company website and returns a sales briefing
- `POST /check-hiring` — ML/AI signal pipeline
- `POST /check-hiring-mntn` — CTV/marketing signal pipeline

Both hiring endpoints take `{"company_name": "...", "account_id": "..."}`.

## Stack

Python 3.11, Flask, Claude claude-opus-4-5, JSearch via RapidAPI, simple-salesforce, slack-sdk, httpx/BeautifulSoup/Playwright
