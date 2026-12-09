---
name: gmail
description: Read and write Gmail from Kyara through the official Gmail API with OAuth 2.0 — list recent messages, search with Gmail query syntax, read a message body, create a draft, and send an email. Use whenever the user asks to check their inbox, find an email, read a message, draft a reply, or send mail. Requires a one-time Google OAuth pairing.
---

# gmail

Official Gmail API access for Kyara. Every verb is a subcommand of one CLI:

```
python scripts/gmail.py <verb> [args] [--json] [--dry-run] [--force]
```

Exit code is `0` on success and nonzero on failure. `--json` prints a machine-readable result with `ok`, `message` and verb-specific fields. `--dry-run` reports what would happen without calling the API (supported by `compose draft` and `compose send`).

## Scopes

The minimum set that covers all five operations:

| Scope | Why |
| --- | --- |
| `gmail.readonly` | list, search and read messages |
| `gmail.compose` | create drafts and send |

`gmail.compose` already includes sending, so `gmail.send` is not requested separately. No `gmail.modify`, no `mail.google.com`, no full-account scope.

## Pairing

One-time setup, in order:

1. Create an OAuth client in Google Cloud Console (type **Desktop app**), enable the Gmail API, and download the JSON.
2. Save it as `%APPDATA%/kyara/gmail/client_secret.json`, or point `KYARA_GMAIL_CLIENT` at it.
3. `python scripts/gmail.py auth start --json` returns a Google consent link.
4. Open the link, approve access. The browser lands on `http://localhost:8765/?code=...` which will not load — that is expected.
5. Copy the whole address bar and run `python scripts/gmail.py auth complete "<pasted url>" --json`.

| Verb | What it does |
| --- | --- |
| `auth start` | Build the consent URL with `access_type=offline` and `prompt=consent` so a refresh token is issued |
| `auth complete CODE_OR_URL` | Exchange the code, store the token, harden its ACL |
| `auth status` | Pairing state, token path, client path, scopes |
| `auth revoke --force` | Delete the stored token |

The token lives at `%APPDATA%/kyara/gmail/token.json`, outside the project tree, with inheritance removed and access granted only to the current user via `icacls`. It is never printed, never returned in a result, and never written to a log. Access tokens refresh automatically and the refreshed token is written back.

## Messages

| Verb | What it does |
| --- | --- |
| `messages list [--query Q] [--limit N]` | Recent messages, default 10, capped at 100, with from, to, subject, date, snippet and labels |
| `messages search QUERY [--limit N]` | Same shape using Gmail query syntax, for example `from:boss is:unread newer_than:7d` |
| `messages read MESSAGE_ID` | Full plain-text body, capped at 20000 characters with a `truncated` flag |

## Compose

| Verb | What it does |
| --- | --- |
| `compose draft --to A --subject S [--body B] [--cc C]` | Create a draft. No `--force` needed because nothing leaves the account |
| `compose send --to A --subject S [--body B] [--cc C] --force` | Send. Always needs `--force` |

Both build a plain-text `EmailMessage`, base64url-encode it, and use the caller's own address from `users.getProfile` as the `From` header.

## Unsupported

- No attachments, read or added.
- No label, filter or settings management.
- No thread-level reply chaining beyond the message id.
- No HTML body authoring; drafts and sends are plain text.
- Sending always requires `--force`.

## Self-test

```
python scripts/gate.py
```

Checks the libraries import, the scope list is exactly readonly plus compose, the token path sits outside the project tree, argument validation rejects empty input, `compose send` refuses without `--force`, `auth revoke` refuses without `--force`, and every API verb fails cleanly when unpaired. It makes no network call and needs no credentials.
