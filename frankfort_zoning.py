#!/usr/bin/env python3
"""
Frankfort Plan Commission / Zoning Board Monitor

Scrapes agendas, packets, and minutes from the Frankfort IL government site.
Uses Gemini 2.0 Flash to generate summaries. Tracks processed documents in SQLite.
"""

import os
import re
import sqlite3
import hashlib
import tempfile
from datetime import datetime
import argparse

import requests
from bs4 import BeautifulSoup
import pdfplumber


PAGE_URL = "https://www.frankfortil.org/government/committees_commissions/plan_commission_zoning_board/agendas_minutes.php"
CDN_BASE = "https://cms9files.revize.com/villageoffrankfortil/"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(SCRIPT_DIR, "frankfort_zoning.db")
REPORTS_DIR = os.path.join(SCRIPT_DIR, "reports")
DISCORD_MAX_MESSAGE_LEN = 1900

os.makedirs(REPORTS_DIR, exist_ok=True)


def init_db():
    """Initialize SQLite database for tracking processed documents."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS processed_documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT UNIQUE NOT NULL,
            url_hash TEXT NOT NULL,
            doc_type TEXT NOT NULL,
            meeting_date TEXT,
            processed_at TEXT NOT NULL,
            summary TEXT
        )
    """)
    conn.commit()
    conn.close()


def is_processed(url: str) -> bool:
    """Check if a URL has already been processed."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM processed_documents WHERE url = ?", (url,))
    result = cursor.fetchone()
    conn.close()
    return result is not None


def mark_processed(url: str, doc_type: str, meeting_date: str, summary: str):
    """Mark a document as processed and store its summary."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    url_hash = hashlib.sha256(url.encode()).hexdigest()[:16]
    cursor.execute("""
        INSERT OR REPLACE INTO processed_documents
        (url, url_hash, doc_type, meeting_date, processed_at, summary)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (url, url_hash, doc_type, meeting_date, datetime.now().isoformat(), summary))
    conn.commit()
    conn.close()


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


def summarize_with_gemini(text: str, doc_type: str) -> str:
    """Use Gemini 2.0 Flash to summarize the document."""
    if doc_type in ("agenda", "packet"):
        prompt = f"""You are summarizing a government meeting agenda/packet for the Frankfort IL Plan Commission and Zoning Board.

Provide a TL;DR summary of the upcoming meeting items. Include:
- Meeting date and time if mentioned
- Key agenda items and what they concern (zoning changes, permits, developments, etc.)
- Any public hearing items
- Notable addresses or projects being discussed

Keep it concise but informative. Use bullet points.

Document text:
{text[:50000]}"""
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
{text[:50000]}"""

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

            if not text.strip():
                print(f"    [WARN] No text extracted from PDF")
                summary = "(No text could be extracted from this PDF)"
            else:
                print(f"    Extracted {len(text)} characters, summarizing with Gemini...")
                summary = summarize_with_gemini(text, doc["doc_type"])

            mark_processed(url, doc["doc_type"], doc["meeting_date"], summary)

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
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT doc_type, meeting_date, processed_at, url, summary
        FROM processed_documents
        ORDER BY processed_at DESC
        LIMIT ?
    """, (limit,))
    rows = cursor.fetchall()
    conn.close()

    if not rows:
        print("No processed documents yet.")
        return

    print(f"\nLast {len(rows)} processed documents:\n")
    for row in rows:
        doc_type, meeting_date, processed_at, url, summary = row
        print(f"[{doc_type.upper()}] Meeting: {meeting_date} | Processed: {processed_at[:10]}")
        print(f"  URL: {url}")
        if summary:
            # Show first 200 chars of summary
            preview = summary[:200].replace('\n', ' ')
            print(f"  Summary: {preview}...")
        print()


def backfill_reports():
    """Export all existing summaries from database to reports folder."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT doc_type, meeting_date, url, summary
        FROM processed_documents
        WHERE summary IS NOT NULL AND summary != ''
        ORDER BY meeting_date DESC
    """)
    rows = cursor.fetchall()
    conn.close()

    if not rows:
        print("No processed documents with summaries found.")
        return 0

    count = 0
    for row in rows:
        doc_type, meeting_date, url, summary = row
        report_path = save_report(doc_type, meeting_date, summary, url)
        print(f"[OK] {report_path}")
        count += 1

    print(f"\nBackfilled {count} reports to {REPORTS_DIR}")
    return count


def reset_db():
    """Clear the processed documents database (for reprocessing)."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM processed_documents")
    conn.commit()
    count = cursor.rowcount
    conn.close()
    print(f"Cleared {count} records from database.")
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

    content = "\n".join(lines).strip()
    if len(content) > DISCORD_MAX_MESSAGE_LEN:
        content = content[:DISCORD_MAX_MESSAGE_LEN - 40].rstrip() + "\n... (truncated)"

    response = requests.post(
        webhook_url,
        json={"content": content},
        timeout=30
    )
    response.raise_for_status()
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
    reset_parser = subparsers.add_parser("reset", help="Clear database to allow reprocessing")
    reset_parser.add_argument(
        "--confirm",
        action="store_true",
        help="Confirm database reset"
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
            print("This will clear all processed document records.")
            print("Run with --confirm to proceed.")

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
