# Bulk Google Drive Video Downloader

Downloads a list of Google Drive videos in bulk from a CSV or Excel file. Filenames are pulled automatically from Google Drive metadata — no manual naming needed.

## Requirements

- Python 3.10+
- Dependencies:

```
pip install requests pandas openpyxl tqdm
```

## Usage

```
python download_videos.py <input_file> [-o OUTPUT_DIR] [--no-skip]
```

**Arguments**

| Argument | Description |
|---|---|
| `input_file` | Path to your CSV or Excel file |
| `-o`, `--output-dir` | Folder to save videos. If omitted, you'll be prompted. |
| `--no-skip` | Re-download files that already exist (default: skip them) |

**Examples**

```bash
# Prompted for output folder
python download_videos.py gdrive_links.csv

# Specify output folder directly
python download_videos.py gdrive_links.csv -o "C:\Users\you\Videos"

# Re-download everything
python download_videos.py gdrive_links.csv -o downloads --no-skip
```

## Input File Format

Your CSV or Excel file needs one column containing the Google Drive links. The column header can be any of:

`link`, `url`, `video_link`, `video_url`, `google_drive_link`

**Example CSV (`gdrive_links.csv`):**

```csv
link
https://drive.google.com/file/d/FILE_ID_1/view?usp=sharing
https://drive.google.com/file/d/FILE_ID_2/view?usp=sharing
https://drive.google.com/open?id=FILE_ID_3
```

**Supported URL formats:**
- `https://drive.google.com/file/d/{ID}/view?usp=sharing`
- `https://drive.google.com/open?id={ID}`
- `https://drive.google.com/uc?id={ID}&export=download`

> **Note:** Each file on Google Drive must be shared as **"Anyone with the link can view"**, otherwise the download will fail with a permission error.
