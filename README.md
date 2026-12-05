# Accounts-management-software

TallyPrime ledger sync in a single file, [tally_sync.py](tally_sync.py). It reads ledgers from
TallyPrime over its XML interface, stores them in SQLite, and shows them on a web page. It never
writes to Tally. Needs Python 3.8+ and no extra packages.

## Quick start (no Tally needed)

```
python tally_sync.py demo
```

Open http://127.0.0.1:8000. The demo uses a built-in pretend Tally with made-up data.

## Commands

| Command                       | What it does                                        |
| ----------------------------- | --------------------------------------------------- |
| `python tally_sync.py demo`   | Run with the pretend Tally                          |
| `python tally_sync.py button` | Create `sync_button.tdl` to load in TallyPrime      |
| `python tally_sync.py`        | Run the real app (auto-sync every 30 s + web page)  |
| `python tally_sync.py sync`   | Sync once and exit                                  |

## Settings

Set these as environment variables (or edit the top of `tally_sync.py`, but do not commit secrets).

| Variable          | Meaning                                                   | Default                  |
| ----------------- | --------------------------------------------------------- | ------------------------ |
| `TALLY_URL`       | Tally PC address, with Tally's XML port enabled           | `http://192.168.1.10:9000` |
| `TALLY_COMPANY`   | Exact company name; empty means the currently open one    | empty                    |
| `APP_IP`          | IP of the machine running this app (as seen from Tally)   | `192.168.1.20`           |
| `SYNC_TOKEN`      | Secret, 12+ characters (letters, digits, `-`, `_`)        | empty                    |
| `AUTO_SYNC_SECONDS` | Auto-sync interval, `0` = off                           | `30`                     |

PowerShell example:

```
$env:TALLY_URL = "http://192.168.1.10:9000"
$env:APP_IP = "192.168.1.20"
$env:SYNC_TOKEN = "pick-a-long-secret-here"
python tally_sync.py button   # then load sync_button.tdl in TallyPrime
python tally_sync.py
```

## Notes

- The web page only answers requests from `127.0.0.1` (there is no login). Only the Tally button
  endpoint accepts the Tally PC, and only with the correct token.
- `sync_button.tdl` contains your secret token. It is git-ignored; do not share it.
- Open the Windows firewall for `APP_PORT` (default 8000) so the Tally PC can reach the app.
- The "Sync to App" button has been tested against the pretend Tally only, not in real TallyPrime.
