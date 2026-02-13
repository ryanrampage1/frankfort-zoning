# Frankfort Zoning Monitor

Monitors the Frankfort IL Plan Commission / Zoning Board for new agendas and meeting minutes. Uses Gemini 2.5 Flash to generate summaries.

## Setup

```bash
# Install dependencies
pip3 install requests beautifulsoup4 pdfplumber google-generativeai

# Set your Gemini API key
export GEMINI_API_KEY='your-key-here'

# Optional: Discord webhook for notifications
export DISCORD_WEBHOOK_URL='https://discord.com/api/webhooks/...'
```

## Usage

### Check for new documents
Process new agendas and minutes (skips already-processed files):

```bash
# Process new agendas + minutes (default)
python3 frankfort_zoning.py check

# Dry run - see what would be processed
python3 frankfort_zoning.py check --dry-run

# Include packets (large files, disabled by default)
python3 frankfort_zoning.py check --type all

# Process only since a specific date
python3 frankfort_zoning.py check --since 2025-01-01

# Limit number of documents
python3 frankfort_zoning.py check --limit 10

# Send notifications to Discord (or set DISCORD_WEBHOOK_URL env var)
python3 frankfort_zoning.py check --discord-webhook-url 'https://discord.com/api/webhooks/...'
```

### One-shot runner from repo root
```bash
./scripts/frankfort-zoning-check.sh check
```

### Analyze historical vote outcomes (approve vs reject)
Extract proposal-level outcomes from historical **minutes**, store them in SQLite, and print counts:

```bash
# One-shot run for rolling past year (default window)
python3 vote_analysis.py

# Explicit one-year window + CSV export
python3 vote_analysis.py \
  --since 2025-02-06 \
  --export-csv reports/vote-decisions-2026-02-06.csv

# Reanalyze already-scanned minutes
python3 vote_analysis.py --reanalyze
```

### List what's available
```bash
# Show all documents on site (no processing)
python3 frankfort_zoning.py scrape

# Show processed documents from database
python3 frankfort_zoning.py list
```

### Maintenance
```bash
# Export DB summaries to reports/ folder
python3 frankfort_zoning.py backfill

# Clear database to reprocess everything
python3 frankfort_zoning.py reset --confirm
```

## How It Works

1. Scrapes the [agendas/minutes page](https://www.frankfortil.org/government/committees_commissions/plan_commission_zoning_board/agendas_minutes.php)
2. Downloads new PDFs (checks DB to skip already-processed)
3. Extracts text with pdfplumber
4. Summarizes with Gemini 2.5 Flash
5. Saves reports to `reports/` and tracks in SQLite DB

## Output

Reports are saved to `reports/YYYY-MM-DD-{type}.md`:
- **Agendas**: TL;DR of upcoming meeting items, public hearings, projects
- **Minutes**: Decisions made, votes, public comments

Vote analysis data is stored in SQLite table `vote_decisions` and can optionally be exported as CSV.

## Database Schema

### `processed_documents`

| Column | Type | Notes |
|--------|------|-------|
| `id` | INTEGER | Primary key |
| `url` | TEXT | Unique, not null |
| `url_hash` | TEXT | Not null |
| `doc_type` | TEXT | Not null (`agenda`, `packet`, `minutes`) |
| `meeting_date` | TEXT | `YYYY-MM-DD` when detected |
| `processed_at` | TEXT | ISO timestamp, not null |
| `summary` | TEXT | Gemini summary markdown/text |

### `vote_decisions`

| Column | Type | Notes |
|--------|------|-------|
| `id` | INTEGER | Primary key |
| `source_url` | TEXT | Not null |
| `meeting_date` | TEXT | `YYYY-MM-DD` when detected |
| `proposal_title` | TEXT | Not null |
| `outcome` | TEXT | Not null (`approved`, `rejected`, `tabled`, `continued`, `other`) |
| `vote_tally` | TEXT | Optional |
| `reasoning` | TEXT | Optional |
| `excerpt` | TEXT | Optional |
| `model_name` | TEXT | Not null |
| `analyzed_at` | TEXT | ISO timestamp, not null |

Constraints/indexes on `vote_decisions`:
- `UNIQUE(source_url, proposal_title, outcome, vote_tally)`
- `INDEX idx_vote_decisions_date_outcome(meeting_date, outcome)`

## Files

| File | Purpose |
|------|---------|
| `frankfort_zoning.py` | Main CLI tool |
| `frankfort_zoning.db` | SQLite DB tracking processed docs |
| `reports/` | Generated summaries (tracked in git) |
| `requirements.txt` | Python dependencies |

## Notes

- **Packets disabled by default** - they're large (50+ pages). Use `--type all` to include.
- **Idempotent** - safe to run repeatedly, skips already-processed files
- **Reports tracked in git** - provides historical record of zoning decisions
- **Discord notifications are optional** - webhook posts are only sent when new documents (or processing errors) occur

## GitHub Actions Daily Run (3 PM)

A workflow is included at `.github/workflows/frankfort-zoning-daily.yml`.

What it does:
- Runs every day at **3:00 PM America/Chicago** (DST-safe schedule gate).
- Executes `./scripts/frankfort-zoning-check.sh check`.
- Sends updates to Discord via webhook.
- Commits updated `frankfort_zoning.db` back to the branch (typically `main`) so state persists across runs.

Required repository secrets:
- `GEMINI_API_KEY`
- `DISCORD_WEBHOOK_URL`
