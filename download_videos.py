"""
Bulk Google Drive Video Downloader -- OAuth / Drive API version
Reads video links from a CSV or Excel file and downloads them using the
official Google Drive API (instead of the anonymous public-link endpoint).

Required columns in your file (any of these names will work):
  - link / url / video_link / video_url / google_drive_link

ONE-TIME SETUP
--------------
1. https://console.cloud.google.com/ -> create/select a project.
2. APIs & Services -> Library -> enable the "Google Drive API".
3. APIs & Services -> OAuth consent screen -> External -> fill in app name
   + your email -> add yourself under "Test users".
4. APIs & Services -> Credentials -> Create Credentials -> OAuth client ID
   -> Application type "Desktop app" -> Create -> Download JSON.
5. Rename the downloaded file to client_secret.json and put it next to
   this script.
6. pip install google-api-python-client google-auth-httplib2 \
               google-auth-oauthlib pandas openpyxl tqdm

The first run opens a browser for a one-time login + consent. After that,
a token.json is cached next to the script and refreshed automatically --
no more logins needed. Delete token.json to re-authenticate as someone else.

WHY THIS AVOIDS THE OLD RATE-LIMITING
--------------------------------------
The public "drive.usercontent.google.com/download" URL is Google's
anonymous-link endpoint, which applies bot/abuse detection that shows up
as a silent HTML page instead of a real error. The official Drive API
(used here) is authenticated, runs against your own project's documented
quota, and returns real HTTP status codes (403/429) that can be handled
and retried properly. Files shared as "anyone with the link" are readable
through the API the same way they're readable in a browser tab -- no
extra sharing steps needed.
"""

import re
import sys
import time
import random
import threading
import argparse
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
from tqdm import tqdm

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload
from googleapiclient.errors import HttpError

SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]  # least privilege: read-only
CLIENT_SECRET_FILE = "client_secret.json"
TOKEN_FILE = "token.json"

CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB
MAX_RETRIES = 5
RETRY_DELAY = 20          # seconds, doubles each retry (capped by MAX_RETRY_DELAY)
MAX_RETRY_DELAY = 300

LINK_COLUMN_ALIASES = {"link", "url", "video_link", "video_url", "google_drive_link"}

RETRIABLE_STATUS_CODES = {403, 429, 500, 502, 503, 504}

_creds_lock = threading.Lock()
_thread_local = threading.local()


def get_credentials() -> Credentials:
    """Load cached credentials, refreshing or running the browser login flow as needed."""
    creds = None
    token_path = Path(TOKEN_FILE)
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not Path(CLIENT_SECRET_FILE).exists():
                print(f"[ERROR] {CLIENT_SECRET_FILE} not found next to this script.")
                print(f"Download your OAuth client (Desktop app) JSON from Google Cloud Console and save it as {CLIENT_SECRET_FILE}. See the setup steps in this file's docstring.")
                sys.exit(1)
            flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        token_path.write_text(creds.to_json())

    return creds


def ensure_fresh(creds: Credentials) -> None:
    """Thread-safe refresh check -- avoids multiple workers racing to refresh the same token."""
    if creds.expired and creds.refresh_token:
        with _creds_lock:
            if creds.expired:
                creds.refresh(Request())


def get_service(creds: Credentials):
    """One Drive API service object per worker thread (googleapiclient Resource objects aren't thread-safe)."""
    if not hasattr(_thread_local, "service"):
        _thread_local.service = build("drive", "v3", credentials=creds, cache_discovery=False)
    return _thread_local.service


class Throttle:
    """
    Thread-safe request pacing + circuit breaker.

    The Drive API's own quotas are far more generous than the anonymous
    link endpoint, so this is lighter-weight than before -- mainly here as
    a safety net against userRateLimitExceeded/quotaExceeded errors (403)
    and transient 429/5xx errors.
    """

    def __init__(self, min_delay: float, failure_threshold: int, cooldown: float):
        self.min_delay = min_delay
        self.failure_threshold = failure_threshold
        self.cooldown = cooldown
        self._lock = threading.Lock()
        self._next_allowed = 0.0
        self._consecutive_failures = 0
        self._paused_until = 0.0

    def wait_turn(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                gate = max(self._next_allowed, self._paused_until)
                wait_for = gate - now
                if wait_for <= 0:
                    jitter = random.uniform(0, self.min_delay * 0.5)
                    self._next_allowed = now + self.min_delay + jitter
                    return
            time.sleep(wait_for)

    def report_result(self, success: bool) -> None:
        with self._lock:
            if success:
                self._consecutive_failures = 0
                return
            self._consecutive_failures += 1
            if self._consecutive_failures >= self.failure_threshold:
                self._paused_until = time.monotonic() + self.cooldown
                self._consecutive_failures = 0
                tqdm.write(
                    f"\n[THROTTLE] {self.failure_threshold} failures in a row -- "
                    f"pausing ALL downloads for {int(self.cooldown)}s before resuming.\n"
                )


def extract_file_id(url: str) -> str | None:
    """Extract the Google Drive file ID from various URL formats."""
    patterns = [
        r"/file/d/([a-zA-Z0-9_-]+)",   # /file/d/{id}/view
        r"[?&]id=([a-zA-Z0-9_-]+)",     # ?id={id} or &id={id}
        r"/d/([a-zA-Z0-9_-]+)",          # short /d/{id}
    ]
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    return None


def find_column(columns: list[str], aliases: set[str]) -> str | None:
    """Return the first column name (case-insensitive) that matches an alias."""
    lower_map = {c.lower(): c for c in columns}
    for alias in aliases:
        if alias in lower_map:
            return lower_map[alias]
    return None


def load_table(file_path: Path) -> pd.DataFrame:
    """Load a CSV or Excel file into a DataFrame."""
    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        return pd.read_csv(file_path)
    if suffix in {".xlsx", ".xls", ".xlsm"}:
        return pd.read_excel(file_path)
    raise ValueError(f"Unsupported file format: {suffix!r}. Use .csv or .xlsx/.xls.")


def _download_one(idx: int, total: int, file_id: str, output_dir: Path, skip_existing: bool, creds: Credentials, throttle: Throttle) -> bool:
    tqdm.write(f"[{idx}/{total}] Starting  (ID: {file_id})")
    delay = RETRY_DELAY

    for attempt in range(1, MAX_RETRIES + 1):
        throttle.wait_turn()
        ensure_fresh(creds)
        service = get_service(creds)
        try:
            meta = service.files().get(
                fileId=file_id, fields="name", supportsAllDrives=True
            ).execute()
            filename = meta.get("name", file_id)
            output_path = output_dir / filename

            if skip_existing and output_path.exists() and output_path.suffix.lower() == ".mp4":
                throttle.report_result(True)
                tqdm.write(f"[{idx}/{total}] Skipped   {filename} (already downloaded)")
                return True

            # acknowledgeAbuse=True is required for large files Google can't virus-scan,
            # the API equivalent of the old confirm=t parameter.
            request = service.files().get_media(
                fileId=file_id, supportsAllDrives=True, acknowledgeAbuse=True
            )
            with open(output_path, "wb") as f:
                downloader = MediaIoBaseDownload(f, request, chunksize=CHUNK_SIZE)
                done = False
                while not done:
                    _status, done = downloader.next_chunk()

            throttle.report_result(True)
            tqdm.write(f"[{idx}/{total}] Done      {filename}")
            return True

        except HttpError as exc:
            status_code = exc.resp.status if hasattr(exc, "resp") else None
            throttle.report_result(False)
            retriable = status_code in RETRIABLE_STATUS_CODES
            if retriable and attempt < MAX_RETRIES:
                retry_after = None
                try:
                    retry_after = float(exc.resp.get("retry-after"))
                except (TypeError, ValueError):
                    pass
                wait = retry_after if retry_after else delay
                tqdm.write(f"[{idx}/{total}] HTTP {status_code} (attempt {attempt}/{MAX_RETRIES}),  retrying in {wait:.0f}s...")
                time.sleep(wait)
                delay = min(delay * 2, MAX_RETRY_DELAY)
                continue
            tqdm.write(f"[{idx}/{total}] FAILED    HTTP {status_code}: {exc} (ID: {file_id})")
            return False

        except Exception as exc:
            throttle.report_result(False)
            if attempt < MAX_RETRIES:
                tqdm.write(f"[{idx}/{total}] Error (attempt {attempt}/{MAX_RETRIES}): {exc}, retrying in {delay}s...")
                time.sleep(delay)
                delay = min(delay * 2, MAX_RETRY_DELAY)
            else:
                tqdm.write(f"[{idx}/{total}] FAILED    {exc}")
    return False


def download_videos(file_path: Path, output_dir: Path, skip_existing: bool, workers: int, min_delay: float, failure_threshold: int, cooldown: float) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    df = load_table(file_path)
    columns = df.columns.tolist()

    link_col = find_column(columns, LINK_COLUMN_ALIASES)
    if link_col is None:
        print(f"[ERROR] No link column found. Rename a column to one of: {sorted(LINK_COLUMN_ALIASES)}")
        sys.exit(1)

    rows = df.dropna(subset=[link_col])

    jobs: list[tuple[int, str]] = []
    bad = 0
    for i, (_, row) in enumerate(rows.iterrows(), start=1):
        file_id = extract_file_id(str(row[link_col]).strip())
        if file_id:
            jobs.append((i, file_id))
        else:
            print(f"[SKIP] Cannot parse file ID from: {row[link_col]}")
            bad += 1

    total = len(jobs)
    print(f"Found {total} downloadable link(s) (skipped {bad} unparseable). Workers: {workers}\n")

    print("Authenticating with Google...")
    creds = get_credentials()
    print("Authenticated.\n")

    throttle = Throttle(min_delay=min_delay, failure_threshold=failure_threshold, cooldown=cooldown)

    success = 0
    failed = bad

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(_download_one, idx, total, file_id, output_dir, skip_existing, creds, throttle): idx
            for idx, file_id in jobs
        }
        with tqdm(total=total, desc="Overall", unit="file") as pbar:
            for future in as_completed(futures):
                if future.result():
                    success += 1
                else:
                    failed += 1
                pbar.update(1)

    print(f"\nDone. Success: {success} | Failed: {failed}")
    print(f"Files saved to: {output_dir.resolve()}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download Google Drive videos listed in a CSV or Excel file, via the Drive API."
    )
    parser.add_argument("input_file", type=Path, help="Path to the CSV or Excel file containing video links.")
    parser.add_argument("-o", "--output-dir", type=Path, default=None, help="Directory to save downloaded videos. Prompted interactively if not given.")
    parser.add_argument("-w", "--workers", type=int, default=2, help="Number of parallel downloads (default: 2). The Drive API's per-user quota comfortably supports a few concurrent downloads.")
    parser.add_argument("--min-delay", type=float, default=1.0, help="Minimum seconds between the start of any two requests, across all workers (default: 1.0).")
    parser.add_argument("--failure-threshold", type=int, default=5, help="Consecutive failures before pausing all downloads for a cooldown (default: 5).")
    parser.add_argument("--cooldown", type=float, default=120.0, help="Seconds to pause ALL downloads after hitting --failure-threshold (default: 120).")
    parser.add_argument("--no-skip", action="store_true", help="Re-download files that already exist (default: skip existing).")
    args = parser.parse_args()

    if not args.input_file.exists():
        print(f"[ERROR] File not found: {args.input_file}")
        sys.exit(1)

    if args.output_dir is None:
        default_dir = Path("downloads")
        answer = input(f"Save videos to [default: {default_dir.resolve()}]: ").strip()
        output_dir = Path(answer) if answer else default_dir
    else:
        output_dir = args.output_dir

    print(f"Output folder: {output_dir.resolve()}\n")

    download_videos(
        file_path=args.input_file,
        output_dir=output_dir,
        skip_existing=not args.no_skip,
        workers=args.workers,
        min_delay=args.min_delay,
        failure_threshold=args.failure_threshold,
        cooldown=args.cooldown,
    )


if __name__ == "__main__":
    main()