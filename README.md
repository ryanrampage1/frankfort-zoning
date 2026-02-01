# Frankfort Zoning Monitor

Monitors the Frankfort IL Plan Commission / Zoning Board for new agendas, packets, and meeting minutes. Uses Gemini 2.0 Flash to generate summaries.

## Setup

```bash
# One-time setup
./setup.sh

# Set your Gemini API key
export GEMINI_API_KEY='your-key-here'
```

## Commands

### Scrape (no API calls)
List all documents on the page and show which have been processed:

```bash
./frankfort_zoning.py scrape
```

### Check for new documents
Process new documents and generate summaries:

```bash
# Dry run - see what would be processed
./frankfort_zoning.py check --dry-run

# Process all new documents
./frankfort_zoning.py check

# Process only agendas
./frankfort_zoning.py check --type agenda

# Process only minutes
./frankfort_zoning.py check --type minutes
```

### List processed documents
View previously processed documents and their summaries:

```bash
./frankfort_zoning.py list
./frankfort_zoning.py list --limit 50
```

## How It Works

1. **Scrapes** the [agendas/minutes page](https://www.frankfortil.org/government/committees_commissions/plan_commission_zoning_board/agendas_minutes.php) for PDF links
2. **Categorizes** each document as agenda, packet, or minutes
3. **Tracks** processed URLs in SQLite (`frankfort_zoning.db`) to avoid duplicates
4. **Downloads** new PDFs and extracts text
5. **Summarizes** using Gemini 2.0 Flash with prompts tailored to document type:
   - **Agendas/Packets**: TL;DR of upcoming meeting items, public hearings, projects
   - **Minutes**: Digest of decisions, final votes, notable comments

## Output

The `check` command returns structured results:

```python
{
    "url": "https://...",
    "doc_type": "minutes",
    "meeting_date": "2026-01-08",
    "summary": "...",
    "status": "processed"
}
```

## Files

| File | Purpose |
|------|---------|
| `frankfort_zoning.py` | Main CLI tool |
| `frankfort_zoning.db` | SQLite database tracking processed docs |
| `requirements.txt` | Python dependencies |
| `setup.sh` | One-shot setup script |
