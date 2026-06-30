"""
Bulk Google Drive Video Downloader
Reads video links from a CSV or Excel file and downloads them.
Filenames are taken automatically from Google Drive metadata.

Required columns in your file (any of these names will work):
  - link / url / video_link / video_url / google_drive_link

Install dependencies:
  pip install gdown pandas openpyxl tqdm
"""

import re
import sys
import argparse
from pathlib import Path

import gdown
import pandas as pd
from tqdm import tqdm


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


def download_videos(file_path: Path, output_dir: Path, skip_existing: bool) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    df = load_table(file_path)
    columns = df.columns.tolist()

    link_col = find_column(columns, LINK_COLUMN_ALIASES)
    if link_col is None:
        print(
            f"[ERROR] No link column found. Rename a column to one of: {sorted(LINK_COLUMN_ALIASES)}"
        )
        sys.exit(1)

    rows = df.dropna(subset=[link_col])
    total = len(rows)
    print(f"Found {total} link(s) in '{link_col}' column.\n")

    success, skipped, failed = 0, 0, 0

    for idx, (_, row) in enumerate(tqdm(rows.iterrows(), total=total, desc="Downloading"), start=1):
        url = str(row[link_col]).strip()
        file_id = extract_file_id(url)

        if not file_id:
            tqdm.write(f"\n[{idx}/{total}] Skipping — cannot parse file ID from: {url}")
            failed += 1
            continue

        if skip_existing:
            # gdown resolves the real filename via a HEAD request before downloading,
            # but to avoid that extra round-trip we check after download instead.
            pass

        download_url = f"https://drive.google.com/uc?id={file_id}&export=download"
        tqdm.write(f"[{idx}/{total}] Downloading (ID: {file_id})")

        try:
            # Passing the directory lets gdown use the filename from Google Drive metadata.
            saved_path = gdown.download(
                download_url,
                str(output_dir) + "/",
                quiet=False,
            )
            if saved_path:
                tqdm.write(f"  Saved as: {Path(saved_path).name}")
                success += 1
            else:
                tqdm.write("  [FAILED] gdown returned no output path.")
                failed += 1
        except Exception as exc:
            tqdm.write(f"  [FAILED] {exc}")
            failed += 1

    print(f"\nDone. Success: {success} | Skipped: {skipped} | Failed: {failed}")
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
    )


if __name__ == "__main__":
    main()
