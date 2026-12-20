# MailMate 2.2 Render setup

The GitHub Actions workflow calls `POST /api/hourly/process` with the `X-API-Key`
header. Set the same randomly generated value as GitHub Actions secret
`MAILMATE_API_KEY` and Render environment variable `MAILMATE_API_KEY`.

## Render environment variables

Set all of these in the Render service environment. Do not commit actual values.
The current Render names `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`,
`GOOGLE_REFRESH_TOKEN`, `GOOGLE_SHEETS_ID`, `GOOGLE_SHEET_NAME`, and
`KNOWLEDGE_BASE_PATH` are also accepted as aliases for the corresponding names
below. If both names in a pair are set, the name in this table takes precedence.

| Variable | Value |
| --- | --- |
| `MAILMATE_API_KEY` | Random API authentication key, also configured in GitHub Actions |
| `GOOGLE_OAUTH_CLIENT_ID` | OAuth Desktop client ID from Google Cloud |
| `GOOGLE_OAUTH_CLIENT_SECRET` | OAuth client secret |
| `GOOGLE_OAUTH_REFRESH_TOKEN` | Refresh token for the MailMate Google account with the listed scopes |
| `GEMINI_API_KEY` | Gemini API key |
| `MAILMATE_GMAIL_ACCOUNT` | `events_ecell@smail.iitm.ac.in` |
| `MAILMATE_SPREADSHEET_ID` | Existing Google Sheet ID |
| `MAILMATE_SHEET_NAME` | Existing tab name, normally `Sheet1` |
| `MAILMATE_LABEL_NAME` | `Cross Roads Automation` |
| `MAILMATE_MODEL_NAME` | `gemini-3.5-flash-lite` |
| `MAILMATE_EMBEDDING_MODEL` | `gemini-embedding-001` |
| `MAILMATE_SIGNATURE` | Exact multiline suffix shown below |
| `MAILMATE_INTERNAL_EMAILS` | JSON address array shown below |
| `MAILMATE_AUTOMATED_SENDER_PATTERNS` | JSON regex array shown below |
| `MAILMATE_CHUNK_SIZE` | `1800` |
| `MAILMATE_CHUNK_OVERLAP` | `250` |
| `MAILMATE_TOP_K` | `5` |
| `MAILMATE_DRY_RUN` | Optional; omit or set to `true` for previews. Set to `false` only to permit sends for rows explicitly approved in Column G. |
| `MAILMATE_KNOWLEDGE_PDF` | Optional path override; defaults to the tracked BootCamp PDF |

These are Render environment value examples recovered from the original
notebook. They are configuration values, not application-code defaults.
Paste the `MAILMATE_SIGNATURE` value with the two leading newline characters
preserved:

```text


Best,
E-Cell Startup Success Team
```

Set `MAILMATE_INTERNAL_EMAILS` to this JSON array:

```json
["wmo_ecell@smail.iitm.ac.in","events_ecell@iitm.ac.in","events_ecell@smail.iitm.ac.in"]
```

Set `MAILMATE_AUTOMATED_SENDER_PATTERNS` to this JSON array (preserve the
backslashes):

```json
["no[-_.]?reply","do[-_.]?not[-_.]?reply","mailer[-_.]?daemon","notifications?@","unstop\\.com","\\bunstop\\b","google-noreply","calendar-notification","automated","support@unstop\\.com"]
```

The refresh token is the only persisted OAuth token. Access tokens are refreshed
in memory. Google OAuth consent remains in Testing mode as requested. **Refresh
tokens issued while an external OAuth consent screen is in Testing expire after
7 days for these Gmail/Sheets scopes.** Regenerate and update
`GOOGLE_OAUTH_REFRESH_TOKEN` when it expires, or unattended processing will fail.
See [Google's OAuth documentation](https://developers.google.com/identity/protocols/oauth2).

Set `MAILMATE_MODEL_NAME` to `gemini-3.5-flash-lite`. The code also maps a
configured legacy value of `gemini-2.5-flash` to this replacement, so an existing
Render value will not keep selecting the deprecated model ID. The Gemini API
`generate_content` call and MailMate prompt/response handling are unchanged.
Google lists this model's Free tier availability and separate paid rates; confirm
your project has access and quota before enabling the workflow. See Google's
[model deprecations](https://ai.google.dev/gemini-api/docs/deprecations#gemini-2.5-flash-models)
and [pricing](https://ai.google.dev/gemini-api/docs/pricing).

The RAG embedding configuration remains `gemini-embedding-001` with 768 output
dimensions.

The Google Sheet remains the durable processing and send ledger. Column G is
checked again immediately before sending; Column F, processing status, source
sender, recipient, required greeting/signature, and latest thread participant
are also checked. A row left `SENDING` or `SEND STATUS UNKNOWN` is never retried
automatically and must be reconciled by a person against Gmail Sent.

## Local checks

Install `requirements.txt`, then run `python -m unittest discover -s tests -v`.
Tests use mocked Gmail and Sheets services and do not send email or call Google.
