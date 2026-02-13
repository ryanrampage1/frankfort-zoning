#!/usr/bin/env python3
"""
One-time migration utility: copy Frankfort SQLite state into Supabase tables.

Expected target tables:
- processed_documents
- vote_decisions
"""

from __future__ import annotations

import argparse
import os
import sqlite3
from pathlib import Path
from typing import Any, TypeVar

import requests


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_SQLITE_PATH = SCRIPT_DIR / "frankfort_zoning.db"
SUPABASE_SCHEMA = os.environ.get("SUPABASE_SCHEMA", "public")


def supabase_request(
    method: str,
    base_url: str,
    api_key: str,
    table_name: str,
    *,
    params: dict[str, Any] | None = None,
    json_payload: Any = None,
    prefer: str | None = None,
    timeout: int = 30,
):
    endpoint = f"{base_url.rstrip('/')}/rest/v1/{table_name}"
    headers = {
        "apikey": api_key,
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "Accept-Profile": SUPABASE_SCHEMA,
        "Content-Profile": SUPABASE_SCHEMA,
    }
    if prefer:
        headers["Prefer"] = prefer

    response = requests.request(
        method=method,
        url=endpoint,
        headers=headers,
        params={k: str(v) for k, v in (params or {}).items()},
        json=json_payload,
        timeout=timeout,
    )
    if response.status_code >= 400:
        raise RuntimeError(
            f"Supabase {method} {table_name} failed ({response.status_code}): {response.text[:500]}"
        )

    if not response.text.strip():
        return None
    return response.json()


T = TypeVar("T")


def chunked(items: list[T], size: int) -> list[list[T]]:
    return [items[i:i + size] for i in range(0, len(items), size)]


def read_sqlite_rows(sqlite_path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    conn = sqlite3.connect(sqlite_path)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    cur.execute(
        """
        SELECT url, url_hash, doc_type, meeting_date, processed_at, summary
        FROM processed_documents
        ORDER BY id
        """
    )
    processed_rows = [dict(row) for row in cur.fetchall()]

    cur.execute(
        """
        SELECT source_url, meeting_date, proposal_title, outcome, vote_tally, reasoning, excerpt, model_name, analyzed_at
        FROM vote_decisions
        ORDER BY id
        """
    )
    vote_rows = [dict(row) for row in cur.fetchall()]
    conn.close()
    return processed_rows, vote_rows


def migrate_processed(
    base_url: str,
    api_key: str,
    rows: list[dict[str, Any]],
    *,
    dry_run: bool,
    batch_size: int,
) -> int:
    if not rows:
        return 0

    if dry_run:
        return len(rows)

    migrated = 0
    for batch in chunked(rows, batch_size):
        supabase_request(
            "POST",
            base_url,
            api_key,
            "processed_documents",
            params={"on_conflict": "url"},
            json_payload=batch,
            prefer="resolution=merge-duplicates,return=minimal",
        )
        migrated += len(batch)
    return migrated


def migrate_votes(
    base_url: str,
    api_key: str,
    rows: list[dict[str, Any]],
    *,
    dry_run: bool,
    batch_size: int,
) -> int:
    if not rows:
        return 0

    if dry_run:
        return len(rows)

    # Replace vote rows per source URL to keep reruns idempotent.
    source_urls = sorted({row["source_url"] for row in rows if row.get("source_url")})
    for source_url in source_urls:
        supabase_request(
            "DELETE",
            base_url,
            api_key,
            "vote_decisions",
            params={"source_url": f"eq.{source_url}"},
            prefer="return=minimal",
        )

    migrated = 0
    for batch in chunked(rows, batch_size):
        supabase_request(
            "POST",
            base_url,
            api_key,
            "vote_decisions",
            json_payload=batch,
            prefer="return=minimal",
        )
        migrated += len(batch)
    return migrated


def table_count(base_url: str, api_key: str, table_name: str) -> int:
    rows = supabase_request(
        "GET",
        base_url,
        api_key,
        table_name,
        params={"select": "id"},
    ) or []
    return len(rows)


def main():
    parser = argparse.ArgumentParser(description="Migrate Frankfort SQLite DB rows to Supabase")
    parser.add_argument(
        "--sqlite-path",
        default=str(DEFAULT_SQLITE_PATH),
        help=f"Path to source SQLite DB (default: {DEFAULT_SQLITE_PATH})",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=50,
        help="Rows per Supabase request (default: 50)",
    )
    parser.add_argument(
        "--dry-run",
        "-n",
        action="store_true",
        help="Read and count rows without writing to Supabase",
    )
    parser.add_argument(
        "--supabase-url",
        default=os.environ.get("SUPABASE_URL", ""),
        help="Supabase project URL (or set SUPABASE_URL env var)",
    )
    parser.add_argument(
        "--supabase-key",
        default=os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "") or os.environ.get("SUPABASE_KEY", ""),
        help="Supabase API key with table write access (or set SUPABASE_SERVICE_ROLE_KEY / SUPABASE_KEY)",
    )
    args = parser.parse_args()

    sqlite_path = Path(args.sqlite_path).expanduser().resolve()
    if not sqlite_path.exists():
        raise FileNotFoundError(f"SQLite file not found: {sqlite_path}")
    if not args.supabase_url or not args.supabase_key:
        raise RuntimeError(
            "Missing Supabase credentials. Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY (or SUPABASE_KEY)."
        )

    processed_rows, vote_rows = read_sqlite_rows(sqlite_path)
    print(f"Source SQLite: {sqlite_path}")
    print(f"Rows found: processed_documents={len(processed_rows)}, vote_decisions={len(vote_rows)}")

    processed_migrated = migrate_processed(
        args.supabase_url,
        args.supabase_key,
        processed_rows,
        dry_run=args.dry_run,
        batch_size=args.batch_size,
    )
    vote_migrated = migrate_votes(
        args.supabase_url,
        args.supabase_key,
        vote_rows,
        dry_run=args.dry_run,
        batch_size=args.batch_size,
    )
    print(f"Migrated: processed_documents={processed_migrated}, vote_decisions={vote_migrated}")

    if not args.dry_run:
        processed_count = table_count(args.supabase_url, args.supabase_key, "processed_documents")
        vote_count = table_count(args.supabase_url, args.supabase_key, "vote_decisions")
        print(f"Destination counts: processed_documents={processed_count}, vote_decisions={vote_count}")


if __name__ == "__main__":
    main()
