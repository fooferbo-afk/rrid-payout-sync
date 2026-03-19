#!/usr/bin/env python3
"""
PubPub (v7/Community) → Airtable Publication Sync Script
========================================================
Pulls published reviews from the RRID PubPub Community (https://rrid.mitpress.mit.edu)
and updates Airtable's "Preprint Info ONLY" table with publication status.

DATA MODEL (PubPub v7):
  - In this community, all "pubs" are REVIEWS.
  - Reviews are linked to PREPRINTS (hosted externally) via `outboundEdges`.
  - The edge relationType is "review".
  - The edge contains an `externalPublicationId`.
  - We fetch the edge details to get the `externalPublication` object,
    which contains the preprint DOI in the `url` field.

Data Flow:
  1. Fetch all pubs from `rrid.mitpress.mit.edu/api/pubs` (with `include=["outboundEdges"]`)
  2. Filter for pubs that are reviews (have `outboundEdges` with `relationType="review"`)
  3. For each review:
     a. Get the edge ID connecting it to the preprint.
     b. Fetch edge details to get the preprint DOI URL.
     c. Extract reviewer names from the review pub's `attributions`.
     d. Extract review publication date.
  4. Aggregate reviews by Preprint DOI.
  5. Match to Airtable "Preprint Info ONLY" records by DOI.
  6. Update Airtable records with:
     - Published on Website = True
     - Review Count (Published) = N
     - Publication Date (Website) = Earliest review date
     - Published Reviewer Names = List of all reviewers
"""

import os
import sys
import json
import time
import argparse
import logging
import re
from datetime import datetime
from typing import Dict, List, Optional, Any, Tuple
from pathlib import Path
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

load_dotenv()

# Authentication
# Uses the permanent Bearer token we generated (never expires)
PUBPUB_AUTH_TOKEN = os.getenv("PUBPUB_AUTH_TOKEN")
PUBPUB_COMMUNITY_URL = os.getenv("PUBPUB_COMMUNITY_URL", "https://rrid.mitpress.mit.edu")

AIRTABLE_API_KEY = os.getenv("AIRTABLE_API_KEY")
AIRTABLE_BASE_ID = os.getenv("AIRTABLE_BASE_ID")

# PubPub API (Community V7)
PUBPUB_BASE_URL = f"{PUBPUB_COMMUNITY_URL}/api"
PUBPUB_HEADERS = {
    "Authorization": f"Bearer {PUBPUB_AUTH_TOKEN}",
    "Accept": "application/json",
    "User-Agent": "RRID-Payout-Sync/1.0",
}

# Airtable API
AIRTABLE_BASE_URL = f"https://api.airtable.com/v0/{AIRTABLE_BASE_ID}"
AIRTABLE_HEADERS = {
    "Authorization": f"Bearer {AIRTABLE_API_KEY}",
    "Content-Type": "application/json",
}

# The Airtable table where preprints live
PREPRINT_TABLE_NAME = "Preprint Info ONLY"

# Output directory for logs and reports
OUTPUT_DIR = Path("output")
OUTPUT_DIR.mkdir(exist_ok=True)
LOGS_DIR = Path("logs")
LOGS_DIR.mkdir(exist_ok=True)

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

TIMESTAMP = datetime.now().strftime("%Y%m%d_%H%M%S")


def setup_logging(verbose: bool = False) -> logging.Logger:
    """Configure logging with both file and console handlers."""
    logger = logging.getLogger("pubpub_sync")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)

    # Console handler
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    logger.addHandler(console)

    # File handler
    log_file = LOGS_DIR / f"publication_sync_{TIMESTAMP}.log"
    file_handler = logging.FileHandler(log_file)
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    )
    logger.addHandler(file_handler)

    return logger


# ---------------------------------------------------------------------------
# PubPub Client (v7 Community API)
# ---------------------------------------------------------------------------


class PubPubClient:
    """Client for reading published data from PubPub Community API."""

    def __init__(self, logger: logging.Logger):
        self.logger = logger
        self._validate_config()
        # Cache for resolved external publications to avoid redundant calls
        self._external_pub_cache = {}

    def _validate_config(self):
        if not PUBPUB_AUTH_TOKEN:
            self.logger.error("PUBPUB_AUTH_TOKEN not set in .env")
            raise ValueError("PUBPUB_AUTH_TOKEN not set. checks .env")

    def fetch_all_pubs(self) -> List[Dict]:
        """Fetch all pubs from the community, including their outbound edges."""
        self.logger.info("Fetching all pubs from PubPub...")
        
        # We need outboundEdges to find the link to the preprint
        # URL encoding [ "outboundEdges" ] -> %5B%22outboundEdges%22%5D
        url = f"{PUBPUB_BASE_URL}/pubs?include=%5B%22outboundEdges%22%5D"
        base_url = f"{PUBPUB_BASE_URL}/pubs?include=%5B%22outboundEdges%22%5D"
        
        all_pubs = []
        offset = 0
        limit = 50  # Default page size
        
        while True:
            batch_url = f"{base_url}&limit={limit}&offset={offset}"
            
            response = None
            for attempt in range(5): # Retry up to 5 times
                try:
                    response = requests.get(batch_url, headers=PUBPUB_HEADERS)
                    if response.status_code == 429:
                        wait = 2 ** attempt
                        self.logger.warning(f"429 Too Many Requests. Waiting {wait}s before retrying {batch_url}...")
                        time.sleep(wait)
                        continue # Retry
                    response.raise_for_status() # Raise for other HTTP errors
                    break # Success, break out of retry loop
                except requests.exceptions.HTTPError as e:
                    if attempt == 4: # Last attempt failed
                        self.logger.error(f"PubPub API error after 5 attempts for {batch_url}: {e}")
                        raise # Re-raise the exception
                    self.logger.warning(f"HTTP error on attempt {attempt+1} for {batch_url}: {e}. Retrying...")
                    time.sleep(2 ** attempt) # Exponential backoff for other errors
                except requests.exceptions.RequestException as e:
                    if attempt == 4:
                        self.logger.error(f"Network error after 5 attempts for {batch_url}: {e}")
                        raise
                    self.logger.warning(f"Network error on attempt {attempt+1} for {batch_url}: {e}. Retrying...")
                    time.sleep(2 ** attempt)

            if response is None: # All retries failed and exception was not raised (shouldn't happen with raise_for_status)
                self.logger.error(f"Failed to fetch {batch_url} after multiple attempts.")
                break

            try:
                data = response.json()
                
                if not data:
                    break
                    
                all_pubs.extend(data)
                
                # Check pagination (if less than limit returned, we are done)
                if len(data) < limit:
                    break
                
                offset += limit
                time.sleep(0.2)  # Be nice to the API
                
            except json.JSONDecodeError as e:
                self.logger.error(f"Failed to decode JSON from response for {batch_url}: {e}")
                break # Cannot proceed if JSON is malformed
            except Exception as e:
                self.logger.error(f"An unexpected error occurred while processing response for {batch_url}: {e}")
                break
                
        self.logger.info(f"Found {len(all_pubs)} total pubs")
        return all_pubs

    def resolve_preprint_doi_from_edge(self, edge_id: str) -> Optional[str]:
        """
        Given a pubEdge ID, fetch the edge details to get the externalPublication URL (DOI).
        Retries up to 3 times with exponential backoff on 429 rate limit errors.
        """
        if edge_id in self._external_pub_cache:
            return self._external_pub_cache[edge_id]

        url = f"{PUBPUB_BASE_URL}/pubEdges/{edge_id}"
        for attempt in range(3):
            try:
                response = requests.get(url, headers=PUBPUB_HEADERS)
                if response.status_code == 404:
                    return None
                if response.status_code == 429:
                    wait = 2 ** attempt  # 1s, 2s, 4s
                    time.sleep(wait)
                    continue
                response.raise_for_status()
                edge_data = response.json()

                # The preprint is the 'externalPublication'
                ext_pub = edge_data.get("externalPublication")
                if not ext_pub:
                    return None

                # The URL field usually contains the DOI link
                # e.g. "https://doi.org/10.1101/2023.05.05.539560"
                preprint_url = ext_pub.get("url")
                if preprint_url:
                    doi = self._clean_doi(preprint_url)
                    self._external_pub_cache[edge_id] = doi
                    return doi
                return None

            except Exception as e:
                if attempt < 2:
                    time.sleep(2 ** attempt)
                    continue
                self.logger.warning(f"Failed to resolve edge {edge_id}: {e}")

        return None

    def _clean_doi(self, url_or_doi: str) -> str:
        """Extract clean DOI from a URL or string."""
        import re
        s = url_or_doi.strip()
        # Remove doi.org prefixes
        for prefix in ["https://doi.org/", "http://doi.org/", "doi:"]:
            if s.lower().startswith(prefix):
                return s[len(prefix):].lower()
        # Handle medrxiv/biorxiv full URLs like:
        # https://www.medrxiv.org/content/10.1101/2025.10.27.25338874v1
        m = re.search(r"(10\.\d{4,}/[\w./-]+)", s)
        if m:
            doi = m.group(1)
            # Strip trailing version suffixes like v1, v2
            doi = re.sub(r'v\d+(\.\w+)?$', '', doi)
            return doi.lower()
        return s.lower()

    def get_reviews_by_preprint(self, limit: int = None) -> List[Dict]:
        """
        Main method.
        1. Fetch all pubs (reviews).
        2. Resolve their preprint DOIs via edges (in parallel).
        3. Aggregate reviews by preprint DOI.
        
        Returns list of objects:
        {
          "preprint_doi": "10.1101/...",
          "review_count": 2,
          "reviews": [ ...details... ]
        }
        """
        pubs = self.fetch_all_pubs()
        
        if limit and limit > 0:
            self.logger.info(f"Limiting to first {limit} pubs for testing.")
            pubs = pubs[:limit]
        
        preprint_reviews = {} # DOI -> data
        
        self.logger.info(f"Resolving links to preprints for {len(pubs)} pubs (parallel)...")
        
        # Prepare tasks for parallel execution
        # We need to map pub -> (review_edge, pub_details)
        tasks = []
        for pub in pubs:
            outbound = pub.get("outboundEdges", [])
            review_edge = next((e for e in outbound if e.get("relationType") == "review"), None)
            
            if review_edge:
                tasks.append((pub, review_edge))
                
        # Helper function for the thread pool
        def process_pub(task):
            pub, review_edge = task
            edge_id = review_edge.get("id")
            preprint_doi = self.resolve_preprint_doi_from_edge(edge_id)
            return pub, preprint_doi

        from concurrent.futures import ThreadPoolExecutor, as_completed
        
        # Use a thread pool to fetch edges
        # 20 workers should be safe for the API (it's mostly I/O wait)
        with ThreadPoolExecutor(max_workers=5) as executor:
            future_to_pub = {executor.submit(process_pub, task): task for task in tasks}
            
            completed = 0
            total = len(tasks)
            
            for future in as_completed(future_to_pub):
                completed += 1
                if completed % 100 == 0:
                    self.logger.info(f"Processed {completed}/{total} reviews...")
                    
                try:
                    pub, preprint_doi = future.result()
                    
                    if not preprint_doi:
                        continue
                        
                    # Extract review metadata
                    review_data = {
                        "pubpub_id": pub.get("id"),
                        "title": pub.get("title"),
                        "slug": pub.get("slug"),
                        "doi": pub.get("doi"), 
                        "date": pub.get("firstPublishedAt") or pub.get("publishedAt") or pub.get("createdAt"),
                        "reviewers": self._extract_reviewers(pub)
                    }
                    
                    # Aggregate (thread-safe because we are in the main thread loop here)
                    if preprint_doi not in preprint_reviews:
                        preprint_reviews[preprint_doi] = {
                            "preprint_doi": preprint_doi,
                            "reviews": [],
                        }
                    
                    preprint_reviews[preprint_doi]["reviews"].append(review_data)
                    
                except Exception as e:
                    self.logger.error(f"Error processing pub: {e}")

        # Convert to list and calculate counts
        results = []
        for doi, data in preprint_reviews.items():
            data["review_count"] = len(data["reviews"])
            results.append(data)
            
        self.logger.info(f"Found {len(results)} preprints with published reviews.")
        processed_count = sum(len(r["reviews"]) for r in results)
        self.logger.info(f"Total processed reviews: {processed_count}")
            
        return results

    def _extract_reviewers(self, pub: Dict) -> List[str]:
        """Extract reviewer names from attributions."""
        names = []
        attributions = pub.get("attributions", []) or []
        for attr in attributions:
            # We want actual people, usually isAuthor=true or specific roles
            # But simpler: just take the name if it exists
            name = attr.get("name")
            if not name and attr.get("user"):
                # If linked to a PubPub user
                u = attr.get("user")
                name = f"{u.get('firstName','')} {u.get('lastName','')}".strip()
            
            if name:
                names.append(name)
        return names


# ---------------------------------------------------------------------------
# Airtable Client
# ---------------------------------------------------------------------------


class AirtableClient:
    """Client for reading/writing to Airtable."""

    def __init__(self, logger: logging.Logger):
        self.logger = logger
        self._validate_config()

    def _validate_config(self):
        if not AIRTABLE_API_KEY:
            raise ValueError("AIRTABLE_API_KEY not set.")
        if not AIRTABLE_BASE_ID:
            raise ValueError("AIRTABLE_BASE_ID not set.")

    def get_preprints_by_doi(self) -> Dict[str, Dict]:
        """
        Fetch all records from 'Preprint Info ONLY' and index by DOI.
        Returns: { doi_normalized: { "record_id": ..., "fields": {...} } }
        """
        self.logger.info("Fetching preprints from Airtable...")
        table_url = f"{AIRTABLE_BASE_URL}/{requests.utils.quote(PREPRINT_TABLE_NAME)}"
        
        all_records = []
        offset = None
        
        while True:
            params = {"pageSize": 100}
            if offset:
                params["offset"] = offset
                
            try:
                response = requests.get(table_url, headers=AIRTABLE_HEADERS, params=params)
                response.raise_for_status()
                data = response.json()
                all_records.extend(data.get("records", []))
                offset = data.get("offset")
                if not offset:
                    break
                time.sleep(0.2)
            except requests.exceptions.HTTPError as e:
                self.logger.error(f"Airtable fetch error: {e}")
                break

        self.logger.info(f"Fetched {len(all_records)} records from Airtable")
        
        # Index by DOI
        doi_index = {}
        # Possible DOI field names (based on schema, primary targets)
        doi_field_candidates = ["Link/DOI", "DOI", "Link/DOI (from Selected)", "Link", "Preprint DOI"]
        
        for record in all_records:
            fields = record.get("fields", {})
            found_doi = None
            
            # 1. Try primary known DOI candidates first
            for fname in doi_field_candidates:
                val = fields.get(fname)
                if val and isinstance(val, str) and val.strip():
                    # Quick heuristic to ensure it looks like a DOI or URL
                    if "10." in val or "doi.org" in val or "http" in val:
                        found_doi = val.strip()
                        break
            
            # 2. If not found in primary fields, fallback to regex searching specific secondary URL fields
            if not found_doi:
                fallback_fields = ["URL", "Link to Preprint", "Preprint URL", "Website", "Link to Paper", "Paper URL"]
                for fname in fallback_fields:
                    v = fields.get(fname)
                    if isinstance(v, str) and ("10." in v or "doi.org" in v or "medrxiv" in v or "biorxiv" in v or "researchsquare" in v):
                        # Simple regex to see if a DOI pattern exists in the string
                        import re
                        m = re.search(r"(10\.\d{4,}/[\w./-]+)", v)
                        if m:
                            found_doi = m.group(1)
                            break
                        elif "http" in v and "10." in v:
                            found_doi = v.strip()
                            break
                    if found_doi:
                        break
            
            if found_doi:
                norm_doi = self._clean_doi(found_doi)
                if norm_doi: # Ensure it didn't clean to empty
                    doi_index[norm_doi] = {
                        "record_id": record["id"],
                        "fields": fields,
                        "original_doi": found_doi
                    }
                
        self.logger.info(f"Indexed {len(doi_index)} unique preprints by DOI")
        return doi_index

    def _clean_doi(self, doi: str) -> str:
        """Normalize DOI string."""
        import re
        s = doi.strip()
        for prefix in ["https://doi.org/", "http://doi.org/", "doi:"]:
            if s.lower().startswith(prefix):
                return s[len(prefix):].lower()
        # Handle medrxiv/biorxiv full URLs
        m = re.search(r"(10\.\d{4,}/[\w./-]+)", s)
        if m:
            doi_val = m.group(1)
            doi_val = re.sub(r'v\d+(\.\w+)?$', '', doi_val)
            return doi_val.lower()
        return s.lower()

    def update_record(self, record_id: str, updates: Dict, dry_run: bool) -> bool:
        """Update a record in Airtable."""
        if dry_run:
            self.logger.info(f"[DRY RUN] Would update {record_id} with: {json.dumps(updates)}")
            return True
            
        url = f"{AIRTABLE_BASE_URL}/{requests.utils.quote(PREPRINT_TABLE_NAME)}/{record_id}"
        try:
            response = requests.patch(url, headers=AIRTABLE_HEADERS, json={"fields": updates})
            response.raise_for_status()
            self.logger.info(f"Updated record {record_id}")
            return True
        except Exception as e:
            self.logger.error(f"Failed to update {record_id}: {e}")
            return False


# ---------------------------------------------------------------------------
# Main Logic
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(description="PubPub (v7) -> Airtable Sync")
    parser.add_argument("--live", action="store_true", help="Execute writes to Airtable")
    parser.add_argument("--verbose", action="store_true", help="Debug logging")
    parser.add_argument("--limit", type=int, default=0, help="Limit number of pubs to process (for testing)")
    args = parser.parse_args()
    
    logger = setup_logging(args.verbose)
    dry_run = not args.live
    
    logger.info(f"Starting Sync (Mode: {'LIVE' if args.live else 'DRY RUN'})")
    
    try:
        # 1. PubPub
        pub_client = PubPubClient(logger)
        pub_data = pub_client.get_reviews_by_preprint(limit=args.limit) # List of {preprint_doi, review_count, ...}
        
        # 2. Airtable
        at_client = AirtableClient(logger)
        at_data = at_client.get_preprints_by_doi() # Dict of doi -> record
        
        # 3. Match and Update
        logger.info("Matching records...")
        stats = {"matched": 0, "updated": 0, "skipped": 0, "unmatched_pubpub": 0}
        
        for pdata in pub_data:
            doi = pdata["preprint_doi"]
            if doi in at_data:
                stats["matched"] += 1
                record = at_data[doi]
                
                # Prepare updates
                updates = {}
                fields = record["fields"]
                
                # Check 1: Published boolean
                if not fields.get("Published on Website"):
                    updates["Published on Website"] = True
                    
                # Check 2: Review Count
                current_count = fields.get("Review Count (Published)", 0)
                new_count = pdata["review_count"]
                if new_count != current_count:
                    updates["Review Count (Published)"] = new_count
                
                # Check 3: Reviewers
                # Collect all unique reviewer names
                all_reviewers = set()
                for rv in pdata["reviews"]:
                    for name in rv["reviewers"]:
                        all_reviewers.add(name)
                
                reviewer_str = ", ".join(sorted(all_reviewers))
                if reviewer_str and fields.get("Published Reviewer Names") != reviewer_str:
                    updates["Published Reviewer Names"] = reviewer_str
                    
                # Check 4: Date (earliest review date)
                dates = [r["date"] for r in pdata["reviews"] if r["date"]]
                if dates:
                    dates.sort()
                    earliest = dates[0]
                    # Format as YYYY-MM-DD for Airtable
                    if "T" in earliest:
                        earliest = earliest.split("T")[0]
                    
                    if fields.get("Publication Date (Website)") != earliest:
                        updates["Publication Date (Website)"] = earliest

                # EXECUTE
                if updates:
                    success = at_client.update_record(record["record_id"], updates, dry_run)
                    if success:
                        stats["updated"] += 1
                else:
                    stats["skipped"] += 1
                    logger.debug(f"Record {doi} already up to date.")
            else:
                stats["unmatched_pubpub"] += 1
                logger.debug(f"Preprint DOI {doi} found in PubPub but NOT in Airtable.")
        
        logger.info("="*40)
        logger.info("SYNC COMPLETE")
        logger.info(f"Matched DOIs: {stats['matched']}")
        logger.info(f"Records Updated: {stats['updated']}")
        logger.info(f"Already Current: {stats['skipped']}")
        logger.info(f"Unmatched (PubPub > Airtable): {stats['unmatched_pubpub']}")
        logger.info("="*40)
        
    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        sys.exit(1)

if __name__ == "__main__":
    main()
