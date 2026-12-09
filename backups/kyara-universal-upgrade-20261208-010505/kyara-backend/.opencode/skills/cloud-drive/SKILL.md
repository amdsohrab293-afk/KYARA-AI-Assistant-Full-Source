---
name: cloud-drive
description: Drive cloud storage from Kyara through rclone — list, create and remove remotes, read quota, list folders, make directories, copy files up and down, read a file as text, measure folder size, delete or purge with --force, pair a Google Drive account by pasting an OAuth token, and export a Google Sheet to csv or xlsx or upload csv or xlsx into Drive. Use whenever the user asks about Google Drive, cloud storage, uploading or downloading files to a drive, checking drive quota, or converting a Sheet to csv or xlsx. Not for email.
---

# cloud-drive

rclone-backed cloud storage for Kyara. Every verb is a subcommand of one CLI:

```
python scripts/cloud.py <verb> [args] [--json] [--dry-run] [--force]
```

Run it from the skill folder, or from anywhere with an absolute path — `scripts/` is added to `sys.path` by the dispatcher. Exit code is `0` on success and nonzero on failure. `--json` prints a machine-readable result object with `ok`, `message` and verb-specific fields. `--dry-run` reports what would happen without touching the remote (supported by `mkdir`, `copy`, `delete`, `purge`, `remotes create`, `remotes delete`, `pair start`, `pair complete`).

`--config` is always passed explicitly, so the CLI never depends on rclone's default lookup. The binary is resolved by globbing the winget package folder, then `PATH`, then `KYARA_RCLONE_BIN`.

## Remotes

| Verb | What it does |
| --- | --- |
| `remotes list` | Every configured remote with its backend type, the config path and the rclone version |
| `remotes create NAME TYPE [key value ...]` | Create a remote. Name must match `^[A-Za-z0-9_.-]+$` and must not end with a colon. `local` needs no login |
| `remotes delete NAME --force` | Remove a remote from the config. Always needs `--force` |
| `remotes about REMOTE:` | Quota as JSON. Backend-dependent: `local` reports no quota and that is an expected failure |

## Files

| Verb | What it does |
| --- | --- |
| `files ls REMOTE:PATH` | One level of entries with name, path, size, `is_dir`, modified time and mime type |
| `files mkdir REMOTE:PATH` | Create a directory |
| `files copy SOURCE DEST` | Copy a file or tree in either direction. Extra rclone flags are passed through |
| `files cat REMOTE:PATH [--max-bytes N]` | File contents as text, default cap 65536 bytes, with a `truncated` flag |
| `files size REMOTE:PATH` | Object count and total bytes |
| `files delete REMOTE:PATH [--force]` | A single object needs no flag; a directory needs `--force` and is emptied |
| `files purge REMOTE:PATH --force` | Remove a directory and everything in it. Always needs `--force` |

## Pairing

| Verb | What it does |
| --- | --- |
| `pair start [TYPE] [--keep]` | Spawn `rclone authorize TYPE --auth-no-open-browser`, scrape the `127.0.0.1:53682` login link from stderr and return it. The process is stopped on exit unless `--keep` |
| `pair complete NAME [--token-file PATH] [--type TYPE]` | Read the token from a file or stdin, validate it, then `rclone config create NAME TYPE token ...`. The token is never taken from argv |

The token is the JSON block rclone prints between `Paste the following into your remote machine --->` and `<---End paste`. It is never echoed back in the result.

## Sheets

| Verb | What it does |
| --- | --- |
| `sheets export REMOTE:SHEET DEST [--format csv\|xlsx]` | Copy a Google Sheet out as csv or xlsx via `--drive-export-formats` |
| `sheets upload SOURCE REMOTE:DEST [--convert]` | Copy csv or xlsx in; `--convert` adds `--drive-import-formats csv,xlsx` |
| `sheets list-sheets REMOTE:PATH` | Entries filtered to `application/vnd.google-apps.spreadsheet` |

## Windows and rclone notes

- rclone v1.76.0 installed by winget is not on `PATH` in every shell; the resolver globs `C:/Users/HP/AppData/Local/Microsoft/WinGet/Packages/Rclone.Rclone_*/rclone-*/rclone.exe` first.
- The config path defaults to `%APPDATA%/rclone/rclone.conf` and is overridden by `KYARA_RCLONE_CONFIG`.
- Every subprocess runs with `CREATE_NO_WINDOW`, so no console flashes.
- `rclone authorize` binds `127.0.0.1:53682`, which is single-use: only one pairing can be pending at a time.
- Error text is mapped to a fixed vocabulary: missing path, unconfigured remote, expired token, permission or quota refusal, rate limit, non-empty folder, otherwise the last stderr line clipped to 500 characters.

## Unsupported

- No email. rclone has no Gmail backend, so this skill cannot read, send or search mail.
- No native Google Sheet authoring. Export and import are format conversion only: no formatting, no formulas, no charts, no cell edits.
- OAuth needs the user's own browser login. The skill prints a link and never sees the password.
- `about` is backend-dependent. Some backends report no quota at all.
- `copy` does not hash-verify. A successful exit means rclone finished, not that the bytes were compared.

## Self-test

```
python scripts/gate.py
```

Creates a `local` remote named `kyara-gate`, runs mkdir, copy, ls, cat, size, delete and purge under `$TEMP`, asserts that delete and purge without `--force` exit nonzero, deletes the remote in a `finally`, prints `NOT COVERED` and exits nonzero on any failure. It never touches a Google remote.
