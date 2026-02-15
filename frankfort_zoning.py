#!/usr/bin/env python3
"""
Frankfort Plan Commission / Zoning Board Monitor

Scrapes agendas, packets, and minutes from the Frankfort IL government site.
Uses Gemini 2.5 Flash to generate summaries. Tracks processed documents in Supabase.
"""

import os
import re
import hashlib
import tempfile
from datetime import datetime
import argparse
from typing import Any

import requests
from bs4 import BeautifulSoup
import pdfplumber


PAGE_URL = "https://www.frankfortil.org/government/committees_commissions/plan_commission_zoning_board/agendas_minutes.php"
CDN_BASE = "https://cms9files.revize.com/villageoffrankfortil/"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPORTS_DIR = os.path.join(SCRIPT_DIR, "reports")
DISCORD_MAX_MESSAGE_LEN = 1900
DISCORD_MAX_SUMMARY_POSTS = 25
GEMINI_TEXT_LIMIT = 50000
SUPABASE_SCHEMA = os.environ.get("SUPABASE_SCHEMA", "public")
SUPABASE_SETUP_HINT = "frankfort-zoning/supabase-schema.sql"
TABLE_PROCESSED_DOCUMENTS = "processed_documents"
_TABLE_VALIDATION_CACHE: set[str] = set()

os.makedirs(REPORTS_DIR, exist_ok=True)


def utc_now_iso() -> str:
    """Return a UTC ISO timestamp with trailing Z."""
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def _get_supabase_settings() -> tuple[str, str]:
    """Load required Supabase connection settings from environment."""
    supabase_url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    service_role_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not supabase_url or not service_role_key:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set. "
            f"See {SUPABASE_SETUP_HINT} for schema setup."
        )
    return supabase_url, service_role_key


def supabase_request(
    method: str,
    table_name: str,
    *,
    params: dict[str, Any] | None = None,
    json_payload: dict[str, Any] | list[dict[str, Any]] | None = None,
    prefer: str | None = None,
    timeout: int = 30,
):
    """Run a request against the Supabase REST API for a table."""
    supabase_url, service_role_key = _get_supabase_settings()
    endpoint = f"{supabase_url}/rest/v1/{table_name}"
    headers = {
        "apikey": service_role_key,
        "Authorization": f"Bearer {service_role_key}",
        "Accept": "application/json",
        "Accept-Profile": SUPABASE_SCHEMA,
        "Content-Profile": SUPABASE_SCHEMA,
    }
    if prefer:
        headers["Prefer"] = prefer

    normalized_params = {k: str(v) for k, v in (params or {}).items()}
    response = requests.request(
        method=method,
        url=endpoint,
        headers=headers,
        params=normalized_params,
        json=json_payload,
        timeout=timeout,
    )
    if response.status_code >= 400:
        detail = response.text.strip()
        try:
            payload = response.json()
            if isinstance(payload, dict):
                detail = payload.get("message") or payload.get("hint") or payload.get("details") or detail
        except ValueError:
            pass
        raise RuntimeError(f"Supabase {method} {table_name} failed ({response.status_code}): {detail}")

    if not response.text.strip():
        return None

    try:
        return response.json()
    except ValueError:
        return response.text


def ensure_supabase_table(table_name: str):
    """Validate table access early and provide a setup hint if missing."""
    if table_name in _TABLE_VALIDATION_CACHE:
        return
    try:
        supabase_request("GET", table_name, params={"select": "id", "limit": 1})
    except RuntimeError as exc:
        if "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set" in str(exc):
            raise
        raise RuntimeError(
            f"Supabase table '{table_name}' is missing or inaccessible. "
            f"Apply {SUPABASE_SETUP_HINT} in your Supabase project first."
        ) from exc
    _TABLE_VALIDATION_CACHE.add(table_name)


def supabase_select_all(
    table_name: str,
    *,
    select: str,
    order: str | None = None,
    filters: dict[str, Any] | None = None,
    page_size: int = 1000,
    max_rows: int = 20000,
) -> list[dict[str, Any]]:
    """Page through Supabase REST results and return rows as dictionaries."""
    all_rows: list[dict[str, Any]] = []
    offset = 0

    while True:
        params: dict[str, Any] = {
            "select": select,
            "limit": page_size,
            "offset": offset,
        }
        if order:
            params["order"] = order
        if filters:
            params.update(filters)

        batch = supabase_request("GET", table_name, params=params) or []
        if not isinstance(batch, list):
            raise RuntimeError(f"Unexpected Supabase response type for {table_name}: {type(batch)}")

        all_rows.extend(batch)
        if len(batch) < page_size or len(all_rows) >= max_rows:
            break
        offset += page_size

    return all_rows


def init_db():
    """Validate Supabase table access for tracking processed documents."""
    ensure_supabase_table(TABLE_PROCESSED_DOCUMENTS)


def is_processed(url: str) -> bool:
    """Check if a URL has already been processed."""
    init_db()
    rows = supabase_request(
        "GET",
        TABLE_PROCESSED_DOCUMENTS,
        params={"select": "url", "url": f"eq.{url}", "limit": 1},
    ) or []
    return bool(rows)


def mark_processed(url: str, doc_type: str, meeting_date: str, summary: str, raw_text: str | None = None):
    """Mark a document as processed and store summary/raw input text in Supabase."""
    init_db()
    url_hash = hashlib.sha256(url.encode()).hexdigest()[:16]
    payload = [{
        "url": url,
        "url_hash": url_hash,
        "doc_type": doc_type,
        "meeting_date": meeting_date,
        "processed_at": utc_now_iso(),
        "summary": summary,
        "raw_text": raw_text,
    }]
    supabase_request(
        "POST",
        TABLE_PROCESSED_DOCUMENTS,
        params={"on_conflict": "url"},
        json_payload=payload,
        prefer="resolution=merge-duplicates,return=minimal",
    )


def save_report(doc_type: str, meeting_date: str, summary: str, url: str):
    """Save a summary report to the reports directory."""
    if meeting_date == "unknown":
        filename = f"{doc_type}-unknown-{hashlib.sha256(url.encode()).hexdigest()[:8]}.md"
    else:
        filename = f"{meeting_date}-{doc_type}.md"

    filepath = os.path.join(REPORTS_DIR, filename)

    content = f"""# Frankfort Zoning - {doc_type.title()}

**Meeting Date:** {meeting_date}
**Source:** {url}
**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M')}

---

{summary}
"""

    with open(filepath, 'w') as f:
        f.write(content)

    return filepath


def scrape_documents() -> list[dict]:
    """
    Scrape the agendas/minutes page and extract all PDF links.
    Returns list of dicts with: url, doc_type (agenda/packet/minutes), meeting_date
    """
    response = requests.get(PAGE_URL, timeout=30)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")

    documents = []

    # Find all PDF links
    for link in soup.find_all("a", href=True):
        href = link["href"]
        text = link.get_text(strip=True).lower()

        if not href.lower().endswith(".pdf") and ".pdf?" not in href.lower():
            continue

        # Determine document type
        doc_type = None
        if "packet" in text:
            doc_type = "packet"
        elif "agenda" in text:
            doc_type = "agenda"
        elif "minutes" in text:
            doc_type = "minutes"
        else:
            continue  # Skip unknown document types

        # Build full URL - go directly to CDN, stripping query params for cleaner URLs
        # The href is relative like "Documents/PCZBA/Agenda.pdf?t=..."
        pdf_path = href.split('?')[0]  # Remove query string
        full_url = CDN_BASE + pdf_path

        # Try to extract meeting date from URL or surrounding context
        meeting_date = extract_meeting_date(href, link)

        documents.append({
            "url": full_url,
            "doc_type": doc_type,
            "meeting_date": meeting_date,
            "link_text": link.get_text(strip=True)
        })

    return documents


def extract_meeting_date(href: str, link_element) -> str:
    """Extract meeting date from URL filename or surrounding HTML context."""
    # Try to find date pattern in URL (e.g., 1.22, 11.13.25, 12.11.25)
    # Pattern: M.DD or MM.DD or M.DD.YY or MM.DD.YY
    date_patterns = [
        r'(\d{1,2})\.(\d{1,2})\.(\d{2,4})',  # M.DD.YY or MM.DD.YYYY
        r'(\d{1,2})\.(\d{1,2})\s',            # M.DD followed by space
        r'(\d{1,2})\.(\d{1,2})(?=[^\d])',     # M.DD followed by non-digit
    ]

    for pattern in date_patterns:
        match = re.search(pattern, href)
        if match:
            groups = match.groups()
            month = groups[0]
            day = groups[1]
            year = groups[2] if len(groups) > 2 else str(datetime.now().year)[-2:]

            # Normalize year
            if len(year) == 2:
                year = "20" + year

            return f"{year}-{month.zfill(2)}-{day.zfill(2)}"

    # Try parent element text for date context
    parent = link_element.find_parent(["tr", "li", "div", "p"])
    if parent:
        parent_text = parent.get_text()
        # Look for date patterns like "January 22, 2026"
        month_pattern = r'(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),?\s*(\d{4})'
        match = re.search(month_pattern, parent_text, re.IGNORECASE)
        if match:
            month_name = match.group(1)
            day = match.group(2)
            year = match.group(3)
            month_num = datetime.strptime(month_name, "%B").month
            return f"{year}-{str(month_num).zfill(2)}-{day.zfill(2)}"

    return "unknown"


def download_pdf(url: str) -> str:
    """Download PDF and return extracted text."""
    response = requests.get(url, timeout=60)
    response.raise_for_status()

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(response.content)
        tmp_path = tmp.name

    try:
        text = ""
        with pdfplumber.open(tmp_path) as pdf:
            for page in pdf.pages:
                page_text = page.extract_text()
                if page_text:
                    text += page_text + "\n\n"
        return text.strip()
    finally:
        os.unlink(tmp_path)


def _extract_gemini_text(response) -> str:
    """Extract text from a google-genai response object."""
    direct_text = getattr(response, "text", None)
    if direct_text:
        return direct_text.strip()

    text_parts = []
    candidates = getattr(response, "candidates", None) or []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        if not content:
            continue
        for part in getattr(content, "parts", None) or []:
            part_text = getattr(part, "text", None)
            if part_text:
                text_parts.append(part_text)

    fallback_text = "\n".join(text_parts).strip()
    if fallback_text:
        return fallback_text

    raise ValueError("Gemini returned an empty response")


def generate_gemini_content(prompt: str, model_name: str = "gemini-2.5-flash") -> str:
    """Generate text from Gemini using the google-genai SDK."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY environment variable not set")

    try:
        from google import genai
    except ImportError as exc:
        raise RuntimeError(
            "google-genai is required for summaries. Install dependencies from frankfort-zoning/requirements.txt."
        ) from exc

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(model=model_name, contents=prompt)
    return _extract_gemini_text(response)


def text_sent_to_gemini(text: str) -> str:
    """Return the exact text slice used in Gemini prompts."""
    return text[:GEMINI_TEXT_LIMIT]


def summarize_with_gemini(text: str, doc_type: str) -> str:
    """Use Gemini 2.5 Flash to summarize the document."""
    prompt_text = text_sent_to_gemini(text)

    if doc_type in ("agenda", "packet"):
        prompt = f"""You are summarizing a government meeting agenda/packet for the Frankfort IL Plan Commission and Zoning Board.

Provide a TL;DR summary of the upcoming meeting items. Include:
- Meeting date and time if mentioned
- Key agenda items and what they concern (zoning changes, permits, developments, etc.)
- Any public hearing items
- Notable addresses or projects being discussed

Keep it concise but informative. Use bullet points.

Document text:
{prompt_text}"""
    else:  # minutes
        prompt = f"""You are summarizing official meeting minutes for the Frankfort IL Plan Commission and Zoning Board.

Provide a digest of what happened at the meeting. Include:
- Meeting date and attendees (if listed)
- Key decisions made
- Final votes on each item (approved/denied/tabled, vote counts if available)
- Any notable public comments or concerns raised
- Items continued to future meetings

Keep it concise but capture all important outcomes. Use bullet points.

Document text:
{prompt_text}"""

    return generate_gemini_content(prompt, model_name="gemini-2.5-flash")


def process_new_documents(doc_types: list[str] = None, dry_run: bool = False,
                          limit: int = None, since: str = None) -> list[dict]:
    """
    Main function to find and process new documents.

    Args:
        doc_types: List of document types to process ('agenda', 'packet', 'minutes')
                   If None, process all types.
        dry_run: If True, don't mark as processed or generate summaries.
        limit: Maximum number of documents to process.
        since: Only process documents from this date onwards (YYYY-MM-DD).

    Returns:
        List of processed document results.
    """
    init_db()

    if doc_types is None:
        doc_types = ["agenda", "minutes"]  # packets excluded by default (too large)

    print(f"Scraping documents from {PAGE_URL}...")
    all_docs = scrape_documents()
    print(f"Found {len(all_docs)} total documents")

    # Filter by requested types
    docs = [d for d in all_docs if d["doc_type"] in doc_types]
    print(f"Filtered to {len(docs)} documents of types: {doc_types}")

    # Filter by date if specified
    if since:
        docs = [d for d in docs if d["meeting_date"] != "unknown" and d["meeting_date"] >= since]
        print(f"Filtered to {len(docs)} documents since {since}")

    results = []
    processed_count = 0

    for doc in docs:
        # Check limit
        if limit and processed_count >= limit:
            print(f"\nReached limit of {limit} documents")
            break
        url = doc["url"]

        if is_processed(url):
            print(f"  [SKIP] Already processed: {doc['link_text']}")
            continue

        print(f"  [NEW] {doc['doc_type'].upper()}: {doc['link_text']} ({doc['meeting_date']})")

        if dry_run:
            results.append({
                "url": url,
                "doc_type": doc["doc_type"],
                "meeting_date": doc["meeting_date"],
                "summary": "(dry run - no summary generated)",
                "status": "would_process"
            })
            processed_count += 1
            continue

        try:
            print(f"    Downloading PDF...")
            text = download_pdf(url)
            raw_text = None

            if not text.strip():
                print(f"    [WARN] No text extracted from PDF")
                summary = "(No text could be extracted from this PDF)"
            else:
                print(f"    Extracted {len(text)} characters, summarizing with Gemini...")
                raw_text = text_sent_to_gemini(text)
                summary = summarize_with_gemini(text, doc["doc_type"])

            mark_processed(url, doc["doc_type"], doc["meeting_date"], summary, raw_text=raw_text)

            # Save report to file
            report_path = save_report(doc["doc_type"], doc["meeting_date"], summary, url)

            results.append({
                "url": url,
                "doc_type": doc["doc_type"],
                "meeting_date": doc["meeting_date"],
                "summary": summary,
                "report_path": report_path,
                "status": "processed"
            })

            print(f"    [OK] Processed successfully")
            print(f"    [OK] Report saved to {report_path}")
            processed_count += 1

        except Exception as e:
            print(f"    [ERROR] Failed to process: {e}")
            results.append({
                "url": url,
                "doc_type": doc["doc_type"],
                "meeting_date": doc["meeting_date"],
                "summary": None,
                "error": str(e),
                "status": "error"
            })

    return results


def list_processed(limit: int = 20):
    """List recently processed documents."""
    init_db()
    rows = supabase_request(
        "GET",
        TABLE_PROCESSED_DOCUMENTS,
        params={
            "select": "doc_type,meeting_date,processed_at,url,summary",
            "order": "processed_at.desc",
            "limit": limit,
        },
    ) or []

    if not isinstance(rows, list) or not rows:
        print("No processed documents yet.")
        return

    print(f"\nLast {len(rows)} processed documents:\n")
    for row in rows:
        doc_type = row.get("doc_type", "")
        meeting_date = row.get("meeting_date", "unknown")
        processed_at = row.get("processed_at", "")
        url = row.get("url", "")
        summary = row.get("summary", "")
        print(f"[{doc_type.upper()}] Meeting: {meeting_date} | Processed: {processed_at[:10]}")
        print(f"  URL: {url}")
        if summary:
            # Show first 200 chars of summary
            preview = summary[:200].replace('\n', ' ')
            print(f"  Summary: {preview}...")
        print()


def backfill_reports():
    """Export all existing summaries from Supabase to reports folder."""
    init_db()
    rows = supabase_select_all(
        TABLE_PROCESSED_DOCUMENTS,
        select="doc_type,meeting_date,url,summary",
        order="meeting_date.desc",
    )
    filtered_rows = [r for r in rows if (r.get("summary") or "").strip()]

    if not filtered_rows:
        print("No processed documents with summaries found.")
        return 0

    count = 0
    for row in filtered_rows:
        doc_type = row.get("doc_type", "unknown")
        meeting_date = row.get("meeting_date", "unknown")
        url = row.get("url", "")
        summary = row.get("summary", "")
        report_path = save_report(doc_type, meeting_date, summary, url)
        print(f"[OK] {report_path}")
        count += 1

    print(f"\nBackfilled {count} reports to {REPORTS_DIR}")
    return count


def reset_db():
    """Clear the processed documents table (for reprocessing)."""
    init_db()
    existing_rows = supabase_select_all(TABLE_PROCESSED_DOCUMENTS, select="id")
    count = len(existing_rows)
    if count == 0:
        print("Cleared 0 records from Supabase.")
        return 0

    supabase_request(
        "DELETE",
        TABLE_PROCESSED_DOCUMENTS,
        params={"id": "gt.0"},
        prefer="return=minimal",
    )
    print(f"Cleared {count} records from Supabase.")
    return count


def send_discord_update(results: list[dict], webhook_url: str) -> bool:
    """Send a Discord webhook message for new documents or processing errors."""
    processed = [r for r in results if r.get("status") == "processed"]
    errors = [r for r in results if r.get("status") == "error"]

    if not processed and not errors:
        print("No new documents/errors; skipping Discord notification.")
        return False

    lines = [
        f"Frankfort Zoning monitor update ({datetime.now().strftime('%Y-%m-%d %H:%M')})",
        f"New documents: {len(processed)} | Errors: {len(errors)}",
        ""
    ]

    for item in processed[:25]:
        lines.append(
            f"- [{item['doc_type'].upper()}] {item['meeting_date']} | <{item['url']}>"
        )

    if len(processed) > 25:
        lines.append(f"- ... and {len(processed) - 25} more new documents")

    if errors:
        lines.append("")
        lines.append("Errors:")
        for item in errors[:10]:
            lines.append(
                f"- [{item['doc_type'].upper()}] {item['meeting_date']} | {item['error'][:120]}"
            )
        if len(errors) > 10:
            lines.append(f"- ... and {len(errors) - 10} more errors")

    def post_message(content: str):
        if len(content) > DISCORD_MAX_MESSAGE_LEN:
            content = content[:DISCORD_MAX_MESSAGE_LEN - 40].rstrip() + "\n... (truncated)"
        response = requests.post(
            webhook_url,
            json={"content": content},
            timeout=30
        )
        response.raise_for_status()

    status_content = "\n".join(lines).strip()
    post_message(status_content)

    for item in processed[:DISCORD_MAX_SUMMARY_POSTS]:
        doc_type = (item.get("doc_type") or "unknown").upper()
        meeting_date = item.get("meeting_date") or "unknown"
        url = item.get("url") or ""
        summary = (item.get("summary") or "").strip() or "(No summary generated)"

        header = "\n".join([
            "============================================================",
            "NEW DOCUMENT SUMMARIES",
            "============================================================",
            "",
            f"[{doc_type}] Meeting Date: {meeting_date}",
            f"URL: <{url}>",
            "----------------------------------------",
            "",
        ])
        available_for_summary = DISCORD_MAX_MESSAGE_LEN - len(header)
        if available_for_summary <= 0:
            content = header
        elif len(summary) > available_for_summary:
            truncated = summary[:max(1, available_for_summary - 18)].rstrip()
            content = f"{header}{truncated}\n... (truncated)"
        else:
            content = f"{header}{summary}"

        post_message(content)

    if len(processed) > DISCORD_MAX_SUMMARY_POSTS:
        post_message(
            f"Additional new document summaries omitted: {len(processed) - DISCORD_MAX_SUMMARY_POSTS}"
        )

    print("[OK] Discord notification sent")
    return True


def main():
    parser = argparse.ArgumentParser(
        description="Frankfort Plan Commission / Zoning Board document monitor"
    )
    subparsers = parser.add_subparsers(dest="command", help="Command to run")

    # Check command
    check_parser = subparsers.add_parser("check", help="Check for and process new documents")
    check_parser.add_argument(
        "--type", "-t",
        choices=["agenda", "packet", "minutes", "all"],
        default=None,
        help="Document type to process (default: agenda+minutes, use 'all' to include packets)"
    )
    check_parser.add_argument(
        "--dry-run", "-n",
        action="store_true",
        help="Show what would be processed without actually processing"
    )
    check_parser.add_argument(
        "--limit",
        type=int,
        help="Maximum number of documents to process"
    )
    check_parser.add_argument(
        "--since",
        type=str,
        help="Only process documents from this date onwards (YYYY-MM-DD)"
    )
    check_parser.add_argument(
        "--discord-webhook-url",
        type=str,
        default=os.environ.get("DISCORD_WEBHOOK_URL"),
        help="Discord webhook URL for notifications (or set DISCORD_WEBHOOK_URL env var)"
    )

    # List command
    list_parser = subparsers.add_parser("list", help="List processed documents")
    list_parser.add_argument(
        "--limit", "-l",
        type=int,
        default=20,
        help="Number of documents to show (default: 20)"
    )

    # Scrape command (just show what's on the page)
    scrape_parser = subparsers.add_parser("scrape", help="Scrape and list all documents (no processing)")

    # Backfill command
    backfill_parser = subparsers.add_parser("backfill", help="Export existing summaries to reports folder")

    # Reset command
    reset_parser = subparsers.add_parser("reset", help="Clear Supabase state to allow reprocessing")
    reset_parser.add_argument(
        "--confirm",
        action="store_true",
        help="Confirm Supabase state reset"
    )

    args = parser.parse_args()

    if args.command == "check":
        if args.type == "all":
            doc_types = ["agenda", "packet", "minutes"]
        elif args.type:
            doc_types = [args.type]
        else:
            doc_types = None  # uses default: agenda + minutes
        results = process_new_documents(
            doc_types=doc_types,
            dry_run=args.dry_run,
            limit=args.limit,
            since=args.since
        )

        # Print summaries for newly processed docs
        processed = [r for r in results if r["status"] == "processed"]
        if processed:
            print("\n" + "="*60)
            print("NEW DOCUMENT SUMMARIES")
            print("="*60)
            for r in processed:
                print(f"\n[{r['doc_type'].upper()}] Meeting Date: {r['meeting_date']}")
                print(f"URL: {r['url']}")
                print("-"*40)
                print(r["summary"])
                print()
        else:
            print("\nNo new documents to process.")

        if not args.dry_run and args.discord_webhook_url:
            try:
                send_discord_update(results, args.discord_webhook_url)
            except Exception as e:
                print(f"[WARN] Failed to send Discord notification: {e}")

    elif args.command == "list":
        list_processed(limit=args.limit)

    elif args.command == "scrape":
        init_db()
        docs = scrape_documents()
        print(f"\nFound {len(docs)} documents:\n")
        for doc in docs:
            status = "[DONE]" if is_processed(doc["url"]) else "[NEW]"
            print(f"{status} [{doc['doc_type'].upper():7}] {doc['meeting_date']:12} {doc['link_text']}")

    elif args.command == "backfill":
        backfill_reports()

    elif args.command == "reset":
        if args.confirm:
            reset_db()
        else:
            print("This will clear all processed document records in Supabase.")
            print("Run with --confirm to proceed.")

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
