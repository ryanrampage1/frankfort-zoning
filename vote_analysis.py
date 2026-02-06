#!/usr/bin/env python3
"""
Frankfort Plan Commission / Zoning Board vote outcome analyzer.

Uses frankfort_zoning.py for scraping and PDF extraction, then extracts
proposal-level outcomes from minutes and stores them in SQLite.
"""

import argparse
import csv
import json
import re
import sqlite3
from datetime import datetime, timedelta

import google.generativeai as genai

from frankfort_zoning import DB_PATH, PAGE_URL, download_pdf, init_db, scrape_documents


def init_vote_db():
    """Ensure vote_decisions table exists."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS vote_decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_url TEXT NOT NULL,
            meeting_date TEXT,
            proposal_title TEXT NOT NULL,
            outcome TEXT NOT NULL,
            vote_tally TEXT,
            reasoning TEXT,
            excerpt TEXT,
            model_name TEXT NOT NULL,
            analyzed_at TEXT NOT NULL,
            UNIQUE(source_url, proposal_title, outcome, vote_tally)
        )
        """
    )
    cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_vote_decisions_date_outcome
        ON vote_decisions(meeting_date, outcome)
        """
    )
    conn.commit()
    conn.close()


def _extract_json_payload(raw_text: str):
    """Extract JSON payload from model output that may include markdown fences."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    match = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", cleaned)
    if not match:
        raise ValueError("No JSON object found in model response")
    return json.loads(match.group(1))


def extract_vote_decisions_with_gemini(text: str) -> list[dict]:
    """Extract per-proposal vote decisions from minutes text using Gemini."""
    import os

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY environment variable not set")

    genai.configure(api_key=api_key)
    model_name = "gemini-2.5-flash"
    model = genai.GenerativeModel(model_name)

    prompt = f"""You analyze municipal zoning meeting minutes.

Extract each proposal/agenda item that has a final disposition and return JSON only.
Use this exact schema:
{{
  "decisions": [
    {{
      "proposal_title": "string",
      "outcome": "approved|rejected|tabled|continued|other",
      "vote_tally": "string or null",
      "reasoning": "short reason from minutes or null",
      "excerpt": "short supporting quote or null"
    }}
  ]
}}

Rules:
- Include only concrete outcomes, not discussion-only items.
- Normalize outcomes strictly to the allowed values.
- If no decisions appear, return {{"decisions": []}}.
- Output valid JSON and nothing else.

Minutes text:
{text[:60000]}
"""

    last_error = None
    payload = None
    for attempt in range(1, 4):
        try:
            response = model.generate_content(prompt)
            payload = _extract_json_payload(response.text)
            break
        except Exception as e:
            last_error = e
            if attempt == 3:
                raise ValueError(f"Failed to parse Gemini JSON after 3 attempts: {e}") from e

    raw_decisions = payload.get("decisions", []) if isinstance(payload, dict) else payload
    if not isinstance(raw_decisions, list):
        raise ValueError("Model returned invalid decisions payload")

    valid_outcomes = {"approved", "rejected", "tabled", "continued", "other"}
    decisions = []
    for item in raw_decisions:
        if not isinstance(item, dict):
            continue
        title = str(item.get("proposal_title", "")).strip()
        if not title:
            continue
        outcome = str(item.get("outcome", "other")).strip().lower()
        if outcome not in valid_outcomes:
            outcome = "other"
        decisions.append(
            {
                "proposal_title": title,
                "outcome": outcome,
                "vote_tally": (item.get("vote_tally") or None),
                "reasoning": (item.get("reasoning") or None),
                "excerpt": (item.get("excerpt") or None),
            }
        )

    return decisions


def is_vote_analyzed(url: str) -> bool:
    """Check if vote decisions were already extracted for a document URL."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM vote_decisions WHERE source_url = ? LIMIT 1", (url,))
    found = cursor.fetchone() is not None
    conn.close()
    return found


def save_vote_decisions(url: str, meeting_date: str, decisions: list[dict], model_name: str):
    """Persist extracted vote decisions to SQLite."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM vote_decisions WHERE source_url = ?", (url,))

    for decision in decisions:
        cursor.execute(
            """
            INSERT OR IGNORE INTO vote_decisions
            (source_url, meeting_date, proposal_title, outcome, vote_tally, reasoning, excerpt, model_name, analyzed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                url,
                meeting_date,
                decision["proposal_title"],
                decision["outcome"],
                decision.get("vote_tally"),
                decision.get("reasoning"),
                decision.get("excerpt"),
                model_name,
                datetime.now().isoformat(),
            ),
        )

    conn.commit()
    conn.close()


def get_vote_outcome_counts(since: str) -> dict:
    """Return aggregate vote counts by outcome since a date (inclusive)."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT outcome, COUNT(*)
        FROM vote_decisions
        WHERE meeting_date IS NOT NULL
          AND meeting_date != 'unknown'
          AND meeting_date >= ?
        GROUP BY outcome
        """,
        (since,),
    )
    rows = cursor.fetchall()

    cursor.execute(
        """
        SELECT COUNT(DISTINCT source_url)
        FROM vote_decisions
        WHERE meeting_date IS NOT NULL
          AND meeting_date != 'unknown'
          AND meeting_date >= ?
        """,
        (since,),
    )
    meetings = cursor.fetchone()[0] or 0
    conn.close()

    counts = {outcome: count for outcome, count in rows}
    counts["meetings"] = meetings
    counts["total"] = sum(count for _, count in rows)
    return counts


def export_vote_decisions_csv(since: str, output_path: str):
    """Export vote decisions since a date to CSV."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT meeting_date, proposal_title, outcome, vote_tally, reasoning, excerpt, source_url, analyzed_at
        FROM vote_decisions
        WHERE meeting_date IS NOT NULL
          AND meeting_date != 'unknown'
          AND meeting_date >= ?
        ORDER BY meeting_date DESC, proposal_title ASC
        """,
        (since,),
    )
    rows = cursor.fetchall()
    conn.close()

    with open(output_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "meeting_date",
                "proposal_title",
                "outcome",
                "vote_tally",
                "reasoning",
                "excerpt",
                "source_url",
                "analyzed_at",
            ]
        )
        writer.writerows(rows)

    return len(rows)


def get_rejected_projects(since: str) -> list[tuple]:
    """Return rejected projects since date."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT meeting_date, proposal_title, COALESCE(vote_tally, ''), source_url
        FROM vote_decisions
        WHERE meeting_date IS NOT NULL
          AND meeting_date != 'unknown'
          AND meeting_date >= ?
          AND outcome = 'rejected'
        ORDER BY meeting_date DESC, proposal_title ASC
        """,
        (since,),
    )
    rows = cursor.fetchall()
    conn.close()
    return rows


def analyze_votes(since: str = None, limit: int = None, reanalyze: bool = False, dry_run: bool = False) -> dict:
    """Analyze historical minutes and extract proposal outcomes."""
    init_vote_db()

    if since is None:
        since = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d")

    print(f"Scraping minutes from {PAGE_URL}...")
    docs = [d for d in scrape_documents() if d["doc_type"] == "minutes"]
    docs = [d for d in docs if d["meeting_date"] != "unknown" and d["meeting_date"] >= since]
    docs = sorted(docs, key=lambda d: d["meeting_date"], reverse=True)

    print(f"Found {len(docs)} minute documents since {since}")
    processed_docs = 0
    skipped_docs = 0
    extracted_decisions = 0
    errors = 0

    for doc in docs:
        if limit and processed_docs >= limit:
            print(f"\nReached limit of {limit} documents")
            break

        url = doc["url"]
        if not reanalyze and is_vote_analyzed(url):
            print(f"  [SKIP] Already analyzed votes: {doc['link_text']}")
            skipped_docs += 1
            continue

        print(f"  [ANALYZE] {doc['meeting_date']} - {doc['link_text']}")
        if dry_run:
            processed_docs += 1
            continue

        try:
            text = download_pdf(url)
            if not text.strip():
                print("    [WARN] No extractable text in PDF")
                skipped_docs += 1
                continue

            decisions = extract_vote_decisions_with_gemini(text)
            save_vote_decisions(
                url=url,
                meeting_date=doc["meeting_date"],
                decisions=decisions,
                model_name="gemini-2.5-flash",
            )
            extracted_decisions += len(decisions)
            processed_docs += 1
            print(f"    [OK] Extracted {len(decisions)} decision(s)")
        except Exception as e:
            print(f"    [ERROR] Vote analysis failed: {e}")
            errors += 1

    counts = get_vote_outcome_counts(since=since) if not dry_run else {}
    return {
        "since": since,
        "processed_docs": processed_docs,
        "skipped_docs": skipped_docs,
        "extracted_decisions": extracted_decisions,
        "errors": errors,
        "counts": counts,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Analyze Frankfort zoning minutes for approve vs reject outcomes"
    )
    parser.add_argument(
        "--since",
        type=str,
        help="Analyze meetings on/after YYYY-MM-DD (default: rolling past year)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Maximum number of minute documents to analyze",
    )
    parser.add_argument(
        "--reanalyze",
        action="store_true",
        help="Re-run analysis for documents that were already analyzed",
    )
    parser.add_argument(
        "--dry-run",
        "-n",
        action="store_true",
        help="Show which documents would be analyzed without calling Gemini",
    )
    parser.add_argument(
        "--export-csv",
        type=str,
        default=None,
        help="Optional CSV output path for extracted decisions",
    )
    args = parser.parse_args()

    results = analyze_votes(
        since=args.since,
        limit=args.limit,
        reanalyze=args.reanalyze,
        dry_run=args.dry_run,
    )

    print("\n" + "=" * 60)
    print("VOTE ANALYSIS RESULTS")
    print("=" * 60)
    print(f"Window start: {results['since']}")
    print(f"Minutes analyzed this run: {results['processed_docs']}")
    print(f"Minutes skipped: {results['skipped_docs']}")
    print(f"Decisions extracted this run: {results['extracted_decisions']}")
    print(f"Errors: {results['errors']}")

    if args.dry_run:
        print("\nDry run complete. No vote data persisted.")
        return

    counts = results["counts"]
    print("\nPast-year outcomes (from stored vote log):")
    print(f"  Approved: {counts.get('approved', 0)}")
    print(f"  Rejected: {counts.get('rejected', 0)}")
    print(f"  Tabled: {counts.get('tabled', 0)}")
    print(f"  Continued: {counts.get('continued', 0)}")
    print(f"  Other: {counts.get('other', 0)}")
    print(f"  Total decisions: {counts.get('total', 0)}")
    print(f"  Meetings represented: {counts.get('meetings', 0)}")

    rejected = get_rejected_projects(results["since"])
    print(f"\nRejected projects ({len(rejected)}):")
    if not rejected:
        print("  None")
    else:
        for meeting_date, proposal_title, vote_tally, source_url in rejected:
            tally_display = f" | vote: {vote_tally}" if vote_tally else ""
            print(f"  - {meeting_date}: {proposal_title}{tally_display}")
            print(f"    {source_url}")

    if args.export_csv:
        csv_count = export_vote_decisions_csv(results["since"], args.export_csv)
        print(f"\n[OK] Exported {csv_count} rows to {args.export_csv}")


if __name__ == "__main__":
    main()
