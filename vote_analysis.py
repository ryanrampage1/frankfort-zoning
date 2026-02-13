#!/usr/bin/env python3
"""
Frankfort Plan Commission / Zoning Board vote outcome analyzer.

Uses frankfort_zoning.py for scraping and PDF extraction, then extracts
proposal-level outcomes from minutes and stores them in Supabase.
"""

import argparse
import csv
import json
import re
from datetime import datetime, timedelta

from frankfort_zoning import (
    PAGE_URL,
    download_pdf,
    ensure_supabase_table,
    generate_gemini_content,
    init_db,
    scrape_documents,
    supabase_select_all,
    supabase_request,
    utc_now_iso,
)

TABLE_VOTE_DECISIONS = "vote_decisions"


def init_vote_db():
    """Ensure vote_decisions table exists in Supabase."""
    init_db()
    ensure_supabase_table(TABLE_VOTE_DECISIONS)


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
    model_name = "gemini-2.5-flash"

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
            response_text = generate_gemini_content(prompt, model_name=model_name)
            payload = _extract_json_payload(response_text)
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
    rows = supabase_request(
        "GET",
        TABLE_VOTE_DECISIONS,
        params={"select": "id", "source_url": f"eq.{url}", "limit": 1},
    ) or []
    return bool(rows)


def save_vote_decisions(url: str, meeting_date: str, decisions: list[dict], model_name: str):
    """Persist extracted vote decisions to Supabase."""
    supabase_request(
        "DELETE",
        TABLE_VOTE_DECISIONS,
        params={"source_url": f"eq.{url}"},
        prefer="return=minimal",
    )

    if not decisions:
        return

    analyzed_at = utc_now_iso()
    payload = []
    for decision in decisions:
        payload.append(
            {
                "source_url": url,
                "meeting_date": meeting_date,
                "proposal_title": decision["proposal_title"],
                "outcome": decision["outcome"],
                "vote_tally": decision.get("vote_tally"),
                "reasoning": decision.get("reasoning"),
                "excerpt": decision.get("excerpt"),
                "model_name": model_name,
                "analyzed_at": analyzed_at,
            }
        )

    supabase_request(
        "POST",
        TABLE_VOTE_DECISIONS,
        json_payload=payload,
        prefer="return=minimal",
    )


def get_vote_outcome_counts(since: str) -> dict:
    """Return aggregate vote counts by outcome since a date (inclusive)."""
    rows = supabase_select_all(
        TABLE_VOTE_DECISIONS,
        select="meeting_date,outcome,source_url",
        order="meeting_date.desc",
    )
    filtered = [
        row for row in rows
        if row.get("meeting_date")
        and row.get("meeting_date") != "unknown"
        and row.get("meeting_date") >= since
    ]

    counts: dict[str, int] = {}
    for row in filtered:
        outcome = str(row.get("outcome") or "other")
        counts[outcome] = counts.get(outcome, 0) + 1
    counts["meetings"] = len({row.get("source_url") for row in filtered if row.get("source_url")})
    counts["total"] = len(filtered)
    return counts


def export_vote_decisions_csv(since: str, output_path: str):
    """Export vote decisions since a date to CSV."""
    rows = supabase_select_all(
        TABLE_VOTE_DECISIONS,
        select="meeting_date,proposal_title,outcome,vote_tally,reasoning,excerpt,source_url,analyzed_at",
        order="meeting_date.desc,proposal_title.asc",
    )
    filtered_rows = [
        (
            row.get("meeting_date"),
            row.get("proposal_title"),
            row.get("outcome"),
            row.get("vote_tally"),
            row.get("reasoning"),
            row.get("excerpt"),
            row.get("source_url"),
            row.get("analyzed_at"),
        )
        for row in rows
        if row.get("meeting_date")
        and row.get("meeting_date") != "unknown"
        and row.get("meeting_date") >= since
    ]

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
        writer.writerows(filtered_rows)

    return len(filtered_rows)


def get_rejected_projects(since: str) -> list[tuple]:
    """Return rejected projects since date."""
    rows = supabase_select_all(
        TABLE_VOTE_DECISIONS,
        select="meeting_date,proposal_title,vote_tally,source_url,outcome",
        order="meeting_date.desc,proposal_title.asc",
    )
    filtered_rows = [
        (
            row.get("meeting_date"),
            row.get("proposal_title"),
            row.get("vote_tally") or "",
            row.get("source_url"),
        )
        for row in rows
        if row.get("meeting_date")
        and row.get("meeting_date") != "unknown"
        and row.get("meeting_date") >= since
        and row.get("outcome") == "rejected"
    ]
    return filtered_rows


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
