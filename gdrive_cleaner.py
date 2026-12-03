#!/usr/bin/env python3
"""Find and delete 'unorganized' Google Drive files that you own.

Equivalent to the Drive web search `is:unorganized owner:me`: items you own that have no parent folder.

By default this only lists. Pass --delete to move the items to the trash, and add --permanent to delete them permanently instead.
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from pathlib import Path

SCOPES = ["https://www.googleapis.com/auth/drive"]
FOLDER_MIME = "application/vnd.google-apps.folder"
MAX_BATCH_SIZE = 100  # hard limit of the Drive batch endpoint
RETRYABLE_STATUSES = {403, 429, 500, 502, 503, 504}
MAX_ATTEMPTS = 5
LIST_FIELDS = "nextPageToken, files(id, name, mimeType, parents, size, quotaBytesUsed, modifiedTime, webViewLink)"


def get_service(credentials_path: Path, token_path: Path):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not credentials_path.exists():
                sys.exit(f"OAuth client file not found: {credentials_path}\nSee the README for how to create it.")
            flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), SCOPES)
            creds = flow.run_local_server(port=0)
        fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(creds.to_json())
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def find_unorganized(service, include_folders: bool = False, progress=None) -> list[dict]:
    """Return every non-trashed item owned by the user that has no parent folder.

    The Drive API has no query term for 'no parents', so this pages through everything the user owns and filters locally.
    """
    found: list[dict] = []
    scanned = 0
    page_token = None
    while True:
        response = (
            service.files()
            .list(
                q="'me' in owners and trashed = false",
                corpora="user",
                spaces="drive",
                fields=LIST_FIELDS,
                pageSize=1000,
                pageToken=page_token,
            )
            .execute(num_retries=5)
        )
        files = response.get("files", [])
        scanned += len(files)
        for item in files:
            if item.get("parents"):
                continue
            if item.get("mimeType") == FOLDER_MIME and not include_folders:
                continue
            found.append(item)
        if progress:
            progress(scanned, len(found))
        page_token = response.get("nextPageToken")
        if not page_token:
            break
    return found


def item_bytes(item: dict) -> int:
    return int(item.get("quotaBytesUsed") or item.get("size") or 0)


def human_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} TB"


def short_type(mime: str) -> str:
    if mime == FOLDER_MIME:
        return "folder"
    if mime.startswith("application/vnd.google-apps."):
        return "g-" + mime.rsplit(".", 1)[-1]
    return mime.split("/")[-1][:20]


def print_listing(items: list[dict]) -> None:
    for number, item in enumerate(items, 1):
        modified = (item.get("modifiedTime") or "")[:10]
        print(f"{number}\t{human_size(item_bytes(item))}\t{modified}\t{short_type(item.get('mimeType', ''))}\t{item['id']}\t{item.get('name', '')}")


def export_csv(items: list[dict], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["id", "name", "mimeType", "bytes", "modifiedTime", "webViewLink"])
        for item in items:
            writer.writerow([item["id"], item.get("name", ""), item.get("mimeType", ""), item_bytes(item), item.get("modifiedTime", ""), item.get("webViewLink", "")])


def chunks(seq: list, size: int):
    for start in range(0, len(seq), size):
        yield seq[start : start + size]


def delete_batch(service, items: list[dict], permanent: bool) -> tuple[list[dict], list[tuple[dict, str]]]:
    """Delete one batch, retrying rate-limited or transient failures. Returns (succeeded, failed-with-reason)."""
    by_id = {item["id"]: item for item in items}
    succeeded: list[dict] = []
    failed: list[tuple[dict, str]] = []
    pending = list(items)

    for attempt in range(1, MAX_ATTEMPTS + 1):
        retry: list[dict] = []

        def callback(request_id, _response, exception):
            item = by_id[request_id]
            if exception is None:
                succeeded.append(item)
                return
            status = getattr(getattr(exception, "resp", None), "status", None)
            if status == 404:
                succeeded.append(item)  # already gone
            elif status in RETRYABLE_STATUSES and attempt < MAX_ATTEMPTS:
                retry.append(item)
            else:
                failed.append((item, f"HTTP {status}: {exception}" if status else str(exception)))

        batch = service.new_batch_http_request(callback=callback)
        for item in pending:
            if permanent:
                request = service.files().delete(fileId=item["id"])
            else:
                request = service.files().update(fileId=item["id"], body={"trashed": True}, fields="id")
            batch.add(request, request_id=item["id"])
        try:
            batch.execute()
        except Exception as exc:  # the whole batch call failed (network, 5xx on the batch endpoint)
            done = {entry["id"] for entry in succeeded} | {entry["id"] for entry, _ in failed}
            retry = [item for item in pending if item["id"] not in done]
            if attempt == MAX_ATTEMPTS:
                failed.extend((item, f"batch request failed: {exc}") for item in retry)
                retry = []

        if not retry:
            break
        pending = retry
        delay = 2**attempt
        print(f"  {len(pending)} item(s) hit a temporary error, retrying in {delay}s (attempt {attempt + 1}/{MAX_ATTEMPTS})")
        time.sleep(delay)

    return succeeded, failed


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="List and delete unorganized Google Drive files you own (the web search 'is:unorganized owner:me').")
    parser.add_argument("--delete", action="store_true", help="delete the listed items (moves them to the trash unless --permanent is given)")
    parser.add_argument("--dry-run", action="store_true", help="with --delete: show exactly what each batch would delete without changing anything")
    parser.add_argument("--permanent", action="store_true", help="with --delete: delete permanently, bypassing the trash (cannot be undone)")
    parser.add_argument("--batch-size", type=int, default=50, help=f"items per batch, 1-{MAX_BATCH_SIZE} (default: 50)")
    parser.add_argument("--batch-pause", type=float, default=1.0, help="seconds to wait between batches (default: 1.0)")
    parser.add_argument("--limit", type=int, help="act on at most this many items")
    parser.add_argument("--include-folders", action="store_true", help="also include unorganized folders; deleting a folder deletes everything inside it")
    parser.add_argument("--export", type=Path, metavar="FILE.csv", help="also write the list to a CSV file")
    parser.add_argument("--quiet", action="store_true", help="do not print the per-item listing")
    parser.add_argument("-y", "--yes", action="store_true", help="skip the confirmation prompt")
    parser.add_argument("--credentials", type=Path, default=Path("credentials.json"), help="OAuth client file (default: credentials.json)")
    parser.add_argument("--token", type=Path, default=Path("token.json"), help="where the login token is cached (default: token.json)")
    args = parser.parse_args(argv)
    if not 1 <= args.batch_size <= MAX_BATCH_SIZE:
        parser.error(f"--batch-size must be between 1 and {MAX_BATCH_SIZE}")
    if (args.dry_run or args.permanent) and not args.delete:
        parser.error("--dry-run and --permanent only make sense together with --delete")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")
    return args


def run(service, args: argparse.Namespace) -> int:
    def progress(scanned, matched):
        print(f"\rScanned {scanned} owned items, {matched} unorganized", end="", file=sys.stderr, flush=True)

    items = find_unorganized(service, include_folders=args.include_folders, progress=progress)
    print(file=sys.stderr)

    if args.limit:
        items = items[: args.limit]
    if not items:
        print("No unorganized items found.")
        return 0

    if not args.quiet:
        print_listing(items)
    total = sum(item_bytes(item) for item in items)
    print(f"\n{len(items)} unorganized item(s), {human_size(total)} in total.")
    if args.export:
        export_csv(items, args.export)
        print(f"List written to {args.export}")

    if not args.delete:
        print("Nothing was deleted. Re-run with --delete (add --dry-run to rehearse first).")
        return 0

    action = "permanently delete" if args.permanent else "move to trash"
    batches = list(chunks(items, args.batch_size))

    if args.dry_run:
        for number, batch in enumerate(batches, 1):
            print(f"[dry run] batch {number}/{len(batches)}: would {action} {len(batch)} item(s), {human_size(sum(item_bytes(i) for i in batch))}")
        print(f"[dry run] Nothing was changed. {len(items)} item(s) would be affected.")
        return 0

    if not args.yes:
        expected = "DELETE" if args.permanent else "yes"
        warning = " This cannot be undone." if args.permanent else ""
        answer = input(f"About to {action} {len(items)} item(s) in {len(batches)} batch(es).{warning} Type '{expected}' to continue: ")
        if answer.strip() != expected:
            print("Aborted. Nothing was changed.")
            return 1

    done_count = 0
    freed = 0
    failures: list[tuple[dict, str]] = []
    for number, batch in enumerate(batches, 1):
        succeeded, failed = delete_batch(service, batch, args.permanent)
        done_count += len(succeeded)
        freed += sum(item_bytes(i) for i in succeeded)
        failures.extend(failed)
        print(f"batch {number}/{len(batches)}: {len(succeeded)} ok, {len(failed)} failed ({done_count}/{len(items)} done)")
        if number < len(batches) and args.batch_pause > 0:
            time.sleep(args.batch_pause)

    verb = "Permanently deleted" if args.permanent else "Moved to trash"
    print(f"\n{verb}: {done_count} item(s), {human_size(freed)}.")
    if failures:
        print(f"Failed: {len(failures)} item(s):")
        for item, reason in failures:
            print(f"  {item['id']}\t{item.get('name', '')}\t{reason}")
        return 2
    return 0


def main(argv=None) -> int:
    args = parse_args(argv)
    service = get_service(args.credentials, args.token)
    try:
        return run(service, args)
    except KeyboardInterrupt:
        print("\nInterrupted. Batches already reported above were applied; the rest were not.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
