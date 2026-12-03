# gDriveCleaner

A command-line tool that finds the "unorganized" files you own in Google Drive, lists them, and deletes them in batches. It targets the same items as this search in the Drive web interface:

```
is:unorganized owner:me
```

## What are unorganized files?

Every item in Google Drive normally lives inside a folder (its "parent"), even if that folder is just the top level of My Drive. An unorganized file, sometimes called an orphaned file, is one that has no parent folder at all. It still exists, you still own it, and it still counts against your storage quota, but it does not appear anywhere when you browse My Drive. You can only reach it through search, the Recent view, or a direct link.

Files usually become unorganized in one of these ways:

- You created or uploaded a file inside a folder owned by someone else, and they later deleted that folder or removed your file from it. The file stays yours but loses its home.
- You were removed from a shared folder that contained files you owned.
- A third-party app or script created the file through the Drive API without placing it in a folder.
- An old sync client or migration left files detached from their folders.

Because nothing in the normal folder view points at them, these files tend to pile up unnoticed and quietly use storage.

## How the tool finds them

The Drive API has no equivalent of the `is:unorganized` search term, so the tool pages through every non-trashed item you own and keeps the ones that have no parent folder. On a large Drive the scan can take a minute or two; a progress counter is shown while it runs.

Unorganized folders are skipped by default, because deleting a folder also deletes everything inside it, including files that are perfectly well organized within that folder. Pass `--include-folders` if you want them included. For this reason the count can differ slightly from what the web search shows.

## Setup

You need Python 3.9 or newer and a Google OAuth client, which is a one-time setup.

### 1. Install the dependencies

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install -r requirements.txt
```

### 2. Create an OAuth client

1. Open the [Google Cloud Console](https://console.cloud.google.com/) and create a project (any name).
2. Under "APIs & Services" > "Library", enable the Google Drive API.
3. Under "APIs & Services" > "OAuth consent screen", configure the app as External and add your own Google account as a test user.
4. Under "APIs & Services" > "Credentials", choose "Create credentials" > "OAuth client ID", with application type "Desktop app".
5. Download the JSON file and save it in this folder as `credentials.json`.

The first run opens a browser window asking you to grant access. The resulting login is cached in `token.json` so later runs do not prompt again. The tool requests the full `drive` scope, since it has to see and delete files it did not create. Both `credentials.json` and `token.json` grant access to your Drive, so keep them private; they are already in `.gitignore`.

While the OAuth app is in "Testing" status, Google expires the login after 7 days. If you get an authentication error, delete `token.json` and run the tool again.

## Usage

### List the unorganized files

```bash
python gdrive_cleaner.py
```

This changes nothing. It prints one line per item (number, size, last modified date, type, file ID, name) followed by a total count and size. Add `--export unorganized.csv` to save the list, including a link to each file, so you can review it in a spreadsheet first.

### Dry run

```bash
python gdrive_cleaner.py --delete --dry-run
```

Lists the files and then shows exactly how they would be split into batches and what each batch would remove, without touching anything.

### Delete (move to trash)

```bash
python gdrive_cleaner.py --delete
```

Moves the files to the Drive trash in batches, after asking you to type `yes`. Trashed files can be restored from the trash for 30 days, after which Google removes them permanently. They continue to count against your storage until the trash is emptied.

### Delete permanently

```bash
python gdrive_cleaner.py --delete --permanent
```

Bypasses the trash. This cannot be undone, and the tool asks you to type `DELETE` to confirm.

### Options

| Option | Meaning |
| --- | --- |
| `--delete` | Delete the listed items (to trash unless `--permanent` is given). |
| `--dry-run` | With `--delete`: show what each batch would do, change nothing. |
| `--permanent` | With `--delete`: delete permanently instead of trashing. |
| `--batch-size N` | Items per batch, 1 to 100 (default 50). 100 is the Drive API limit. |
| `--batch-pause SECONDS` | Wait between batches (default 1.0). Raise it if you hit rate limits. |
| `--limit N` | Act on at most N items. Useful for a cautious first run. |
| `--include-folders` | Also include unorganized folders. Deleting a folder deletes its contents. |
| `--export FILE.csv` | Also write the list to a CSV file. |
| `--quiet` | Skip the per-item listing and show only totals and batch progress. |
| `-y`, `--yes` | Skip the confirmation prompt. |
| `--credentials PATH` | OAuth client file (default `credentials.json`). |
| `--token PATH` | Cached login file (default `token.json`). |

### Suggested first run

```bash
python gdrive_cleaner.py --export unorganized.csv
```

```bash
python gdrive_cleaner.py --delete --dry-run
```

```bash
python gdrive_cleaner.py --delete --limit 10
```

```bash
python gdrive_cleaner.py --delete
```

## Behaviour during deletion

- Each batch is sent as a single Drive batch request and reports how many items succeeded and failed.
- Items that hit rate limits or temporary server errors are retried automatically with increasing delays, up to 5 attempts.
- Items that fail for good are listed at the end with the reason, and the exit code is 2.
- Pressing Ctrl+C stops between requests. Batches already reported as done stay done; the rest are untouched, and re-running the tool picks up whatever is left.
