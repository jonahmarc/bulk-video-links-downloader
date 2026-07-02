"""
Bulk Google Drive Video Downloader
Reads video links from a CSV or Excel file and downloads them.
Filenames are taken automatically from Google Drive response headers.

Required columns in your file (any of these names will work):
  - link / url / video_link / video_url / google_drive_link

Install dependencies:
  pip install requests pandas openpyxl tqdm
"""

import re
import sys
import argparse
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import pandas as pd
from tqdm import tqdm

CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB


LINK_COLUMN_ALIASES = {"link", "url", "video_link", "video_url", "google_drive_link"}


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


def _download_one(idx: int, total: int, file_id: str, output_dir: Path) -> bool:
    # confirm=t bypasses Google's large-file virus-scan warning page
    url = (
        "https://drive.usercontent.google.com/download"
        f"?id={file_id}&export=download&authuser=0&confirm=t"
    )
    tqdm.write(f"[{idx}/{total}] Starting  (ID: {file_id})")
    try:
        with requests.Session() as session:
            resp = session.get(url, stream=True, timeout=60,
                               headers={"User-Agent": "Mozilla/5.0"})
            resp.raise_for_status()

            # Extract filename from Content-Disposition header
            cd = resp.headers.get("Content-Disposition", "")
            match = re.search(r'filename\*?=(?:UTF-8\'\')?["\']?([^"\';\r\n]+)', cd, re.IGNORECASE)
            filename = match.group(1).strip().strip('"') if match else file_id

            output_path = output_dir / filename
            with open(output_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                    if chunk:
                        f.write(chunk)

        tqdm.write(f"[{idx}/{total}] Done      {filename}")
        return True
    except Exception as exc:
        tqdm.write(f"[{idx}/{total}] FAILED    {exc}")
        return False


def download_videos(file_path: Path, output_dir: Path, skip_existing: bool, workers: int) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    df = load_table(file_path)
    columns = df.columns.tolist()

    link_col = find_column(columns, LINK_COLUMN_ALIASES)
    if link_col is None:
        print(f"[ERROR] No link column found. Rename a column to one of: {sorted(LINK_COLUMN_ALIASES)}")
        sys.exit(1)

    rows = df.dropna(subset=[link_col])

    # Build list of (idx, file_id), skipping unparseable URLs up front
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

    success = 0
    failed = bad

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(_download_one, idx, total, file_id, output_dir): idx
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
        description="Download Google Drive videos listed in a CSV or Excel file."
    )
    parser.add_argument(
        "input_file",
        type=Path,
        help="Path to the CSV or Excel file containing video links.",
    )
    parser.add_argument(
        "-o", "--output-dir",
        type=Path,
        default=None,
        help="Directory to save downloaded videos. Prompted interactively if not given.",
    )
    parser.add_argument(
        "-w", "--workers",
        type=int,
        default=5,
        help="Number of parallel downloads (default: 5).",
    )
    parser.add_argument(
        "--no-skip",
        action="store_true",
        help="Re-download files that already exist (default: skip existing).",
    )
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
    )


if __name__ == "__main__":
    main()
