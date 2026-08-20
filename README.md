# Bulk Google Drive Video Downloader

Downloads a list of Google Drive videos in bulk from a CSV or Excel file using the **official Google Drive API**. Filenames are pulled automatically from Drive metadata — no manual naming needed.

## Why the Drive API?

The old approach used the anonymous public-link endpoint (`drive.usercontent.google.com/download`), which applies bot/abuse detection that silently returns an HTML page instead of a real error. The Drive API is authenticated, runs against your own project's documented quota, and returns proper HTTP status codes (403/429) that can be retried. Files shared as "Anyone with the link" work exactly the same through the API as they do in a browser.

## Requirements

- Python 3.10+
- A Google Cloud project with the Drive API enabled (see [One-Time Setup](#one-time-setup) below)

```bash
pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib pandas openpyxl tqdm
```

## One-Time Setup

1. Go to [console.cloud.google.com](https://console.cloud.google.com/) and create or select a project.
2. **APIs & Services → Library** → search for **Google Drive API** → Enable it.
3. **APIs & Services → OAuth consent screen** → External → fill in an app name and your email → add yourself under **Test users**.
4. **APIs & Services → Credentials** → **Create Credentials → OAuth client ID** → Application type **Desktop app** → Create → **Download JSON**.
5. Rename the downloaded file to `client_secret.json` and place it next to `download_videos.py`.

The first run will open a browser for a one-time login and consent. After that, credentials are cached in `token.json` and refreshed automatically — no further logins needed. Delete `token.json` to re-authenticate as a different account.

## Usage

```bash
python download_videos.py <input_file> [options]
```

**Arguments**

| Argument | Default | Description |
|---|---|---|
| `input_file` | *(required)* | Path to your CSV or Excel file |
| `-o`, `--output-dir` | *(prompted)* | Folder to save downloaded videos |
| `-w`, `--workers` | `2` | Number of parallel downloads |
| `--min-delay` | `1.0` | Minimum seconds between any two API requests across all workers |
| `--failure-threshold` | `5` | Consecutive failures before triggering a cooldown pause |
| `--cooldown` | `120` | Seconds to pause all downloads after hitting the failure threshold |
| `--no-skip` | *(off)* | Re-download files that already exist (default: skip them) |

**Examples**

```bash
# Prompted for output folder
python download_videos.py gdrive_links.csv

# Specify output folder and use 4 parallel workers
python download_videos.py gdrive_links.csv -o "C:\Users\you\Videos" -w 4

# Re-download everything
python download_videos.py gdrive_links.csv -o downloads --no-skip
```

## Input File Format

Your CSV or Excel file needs one column containing the Google Drive links. The column header can be any of:

`link`, `url`, `video_link`, `video_url`, `google_drive_link`

**Example CSV (`sample_links.csv`):**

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

## How It Works

- **Parallel downloads** — workers run concurrently (controlled by `--workers`). Each worker gets its own Drive API service object since the client library is not thread-safe.
- **Token refresh** — a thread-safe lock ensures only one worker refreshes the OAuth token at a time.
- **Throttle + circuit breaker** — a global throttle paces requests across all workers. After `--failure-threshold` consecutive failures, all downloads pause for `--cooldown` seconds before resuming.
- **Automatic retry** — transient errors (HTTP 403, 429, 500–504) are retried up to 5 times with exponential backoff, honoring `Retry-After` headers when present.
- **Skip existing** — already-downloaded `.mp4` files are skipped by default; use `--no-skip` to override.
