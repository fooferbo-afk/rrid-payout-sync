#!/usr/bin/env python3
"""
Airtable Payment Tracker Setup Script
======================================
Creates the AE Payment Tracker and Global Team Payment Tracker tables
in your RRID Airtable base via the Airtable Metadata API.

This sets up the data layer for Phase 2 of the incentive payout dashboard.

Usage:
  python setup_payment_tables.py --check       # Check if tables already exist
  python setup_payment_tables.py --create      # Create the tables
  python setup_payment_tables.py --seed        # Seed with existing data from Preprint Info ONLY

Environment variables (from .env):
  AIRTABLE_API_KEY   - Personal access token with schema:bases:write scope
  AIRTABLE_BASE_ID   - The RRID base ID
"""

import os
import sys
import json
import time
import argparse
import logging
from datetime import datetime
from typing import Dict, List, Optional
from pathlib import Path

import requests
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

load_dotenv()

AIRTABLE_API_KEY = os.getenv("AIRTABLE_API_KEY")
AIRTABLE_BASE_ID = os.getenv("AIRTABLE_BASE_ID")

AIRTABLE_META_URL = f"https://api.airtable.com/v0/meta/bases/{AIRTABLE_BASE_ID}"
AIRTABLE_BASE_URL = f"https://api.airtable.com/v0/{AIRTABLE_BASE_ID}"
AIRTABLE_HEADERS = {
    "Authorization": f"Bearer {AIRTABLE_API_KEY}",
    "Content-Type": "application/json",
}

# Table names
AE_TABLE = "AE Payment Tracker"
GLOBAL_TABLE = "Global Team Payment Tracker"

# Source tables
PREPRINT_TABLE = "Preprint Info ONLY"
REVIEWER_TABLE = "Student Reviewer Inputs"
USERS_TABLE = "All Users"

TIMESTAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
OUTPUT_DIR = Path("output")
OUTPUT_DIR.mkdir(exist_ok=True)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("payment_setup")

# ---------------------------------------------------------------------------
# Table Definitions
# ---------------------------------------------------------------------------

# UCB AE Payment Activities
AE_PAYMENT_ACTIVITIES = [
    {
        "activity": "Selected & Activated",
        "amount": 25.50,
        "trigger": "Preprint status becomes ACTIVE",
        "conditional": False,
        "condition_desc": None,
    },
    {
        "activity": "Greenlit QC",
        "amount": 2.00,
        "trigger": "Reviewer proposal status = Invite (per reviewer)",
        "conditional": False,
        "condition_desc": None,
    },
    {
        "activity": "Peer Reviewer Input",
        "amount": 2.00,
        "trigger": "New reviewer input submitted",
        "conditional": False,
        "condition_desc": None,
    },
    {
        "activity": "Solo Lead AE (Published)",
        "amount": 48.00,
        "trigger": "Preprint published on PubPub with ≥2 reviews",
        "conditional": True,
        "condition_desc": "Published on Website = true AND Review Count (Published) >= 2",
    },
    {
        "activity": "Mini-Team Lead AE (Published)",
        "amount": 96.00,
        "trigger": "Mini-team preprint published on PubPub with ≥2 reviews",
        "conditional": True,
        "condition_desc": "Published on Website = true AND Review Count (Published) >= 2 AND Mini Team Emails is not empty",
    },
    {
        "activity": "Certificate Mentorship",
        "amount": 96.00,
        "trigger": "End of semester (split among mentors)",
        "conditional": False,
        "condition_desc": "Paid at end of semester",
    },
]

# Global Team Payment Milestones
GLOBAL_MILESTONES = [
    {
        "milestone": "Pitched Preprint",
        "amount": 100.00,
        "trigger": "Preprint published on PubPub with ≥2 reviews",
        "conditional": True,
        "condition_desc": "Published on Website = true AND Review Count (Published) >= 2",
    },
    {
        "milestone": "Found Peer Reviewers",
        "amount": 100.00,
        "trigger": "Preprint published on PubPub with ≥2 reviews (can be split)",
        "conditional": True,
        "condition_desc": "Published on Website = true AND Review Count (Published) >= 2",
    },
]


# ---------------------------------------------------------------------------
# Airtable Metadata API Helpers
# ---------------------------------------------------------------------------


def check_existing_tables() -> Dict[str, Optional[str]]:
    """Check which tables already exist in the base. Returns table name -> ID mapping."""
    logger.info("Checking existing tables in Airtable base...")

    url = f"{AIRTABLE_META_URL}/tables"
    response = requests.get(url, headers=AIRTABLE_HEADERS)

    if response.status_code == 403:
        logger.warning(
            "⚠️  403 Forbidden — your token may need the 'schema.bases:read' scope.\n"
            "   Go to https://airtable.com/create/tokens and add it."
        )
        return {}

    response.raise_for_status()
    tables = response.json().get("tables", [])

    existing = {}
    for table in tables:
        existing[table["name"]] = table["id"]

    logger.info(f"Found {len(existing)} existing tables:")
    for name in sorted(existing.keys()):
        logger.info(f"  • {name}")

    return existing


def create_table_via_api(table_name: str, fields: List[Dict]) -> Optional[str]:
    """
    Create a new table using the Airtable Metadata API.
    Returns the new table ID, or None if it fails.
    """
    url = f"{AIRTABLE_META_URL}/tables"

    payload = {
        "name": table_name,
        "fields": fields,
    }

    logger.info(f"Creating table '{table_name}'...")
    logger.debug(f"Payload: {json.dumps(payload, indent=2)}")

    response = requests.post(url, headers=AIRTABLE_HEADERS, json=payload)

    if response.status_code == 200:
        table_data = response.json()
        table_id = table_data.get("id")
        logger.info(f"✅ Created table '{table_name}' (ID: {table_id})")
        return table_id
    elif response.status_code == 403:
        logger.error(
            "❌ 403 Forbidden — your token needs 'schema.bases:write' scope.\n"
            "   Go to https://airtable.com/create/tokens and add it."
        )
        return None
    elif response.status_code == 422:
        error_detail = response.json()
        if "DUPLICATE_TABLE_NAME" in str(error_detail):
            logger.warning(f"⚠️  Table '{table_name}' already exists — skipping creation")
            return "EXISTS"
        else:
            logger.error(f"❌ Validation error: {json.dumps(error_detail, indent=2)}")
            return None
    else:
        logger.error(f"❌ Error {response.status_code}: {response.text[:500]}")
        return None


# ---------------------------------------------------------------------------
# Table Creation
# ---------------------------------------------------------------------------


def get_ae_table_fields() -> List[Dict]:
    """Define fields for the AE Payment Tracker table."""
    return [
        {
            "name": "Payment ID",
            "type": "singleLineText",
            "description": "Auto-generated unique payment identifier",
        },
        {
            "name": "AE Name",
            "type": "singleLineText",
            "description": "Name of the Associate Editor",
        },
        {
            "name": "AE Email",
            "type": "email",
            "description": "AE email for payment processing",
        },
        {
            "name": "Activity Type",
            "type": "singleSelect",
            "description": "Type of payment activity",
            "options": {
                "choices": [
                    {"name": "Selected & Activated", "color": "blueLight2"},
                    {"name": "Greenlit QC", "color": "greenLight2"},
                    {"name": "Peer Reviewer Input", "color": "greenLight2"},
                    {"name": "Solo Lead AE (Published)", "color": "purpleLight2"},
                    {"name": "Mini-Team Lead AE (Published)", "color": "purpleLight2"},
                    {"name": "Certificate Mentorship", "color": "orangeLight2"},
                ]
            },
        },
        {
            "name": "Amount",
            "type": "currency",
            "description": "Payment amount in USD",
            "options": {"precision": 2, "symbol": "$"},
        },
        {
            "name": "Preprint Title",
            "type": "singleLineText",
            "description": "Title of the associated preprint",
        },
        {
            "name": "Preprint DOI",
            "type": "singleLineText",
            "description": "DOI of the associated preprint",
        },
        {
            "name": "Payment Status",
            "type": "singleSelect",
            "description": "Current status of this payment",
            "options": {
                "choices": [
                    {"name": "Pending", "color": "yellowLight2"},
                    {"name": "Earned", "color": "greenLight2"},
                    {"name": "Conditional (Awaiting Publication)", "color": "orangeLight2"},
                    {"name": "Paid", "color": "blueLight2"},
                    {"name": "Cancelled", "color": "redLight2"},
                ]
            },
        },
        {
            "name": "Is Conditional",
            "type": "checkbox",
            "description": "Whether this payment depends on publication with ≥2 reviews",
            "options": {"icon": "check", "color": "yellowBright"},
        },
        {
            "name": "Condition Met",
            "type": "checkbox",
            "description": "Whether the publication condition has been satisfied",
            "options": {"icon": "check", "color": "greenBright"},
        },
        {
            "name": "Activity Date",
            "type": "date",
            "description": "When the payment-triggering activity occurred",
            "options": {"dateFormat": {"name": "iso"}},
        },
        {
            "name": "Semester",
            "type": "singleSelect",
            "description": "Academic semester for grouping",
            "options": {
                "choices": [
                    {"name": "Spring 2025", "color": "blueLight2"},
                    {"name": "Fall 2025", "color": "orangeLight2"},
                    {"name": "Spring 2026", "color": "greenLight2"},
                    {"name": "Fall 2026", "color": "purpleLight2"},
                ]
            },
        },
        {
            "name": "Notes",
            "type": "multilineText",
            "description": "Additional context or notes",
        },
        {
            "name": "Created By Script",
            "type": "checkbox",
            "description": "Whether this record was auto-created by the sync script",
            "options": {"icon": "check", "color": "grayBright"},
        },
    ]


def get_global_table_fields() -> List[Dict]:
    """Define fields for the Global Team Payment Tracker table."""
    return [
        {
            "name": "Payment ID",
            "type": "singleLineText",
            "description": "Auto-generated unique payment identifier",
        },
        {
            "name": "Team Name",
            "type": "singleSelect",
            "description": "Global team responsible for this milestone",
            "options": {
                "choices": [
                    {"name": "Vietnam", "color": "blueLight2"},
                    {"name": "Mexico", "color": "greenLight2"},
                    {"name": "India", "color": "orangeLight2"},
                    {"name": "Ethiopia", "color": "purpleLight2"},
                    {"name": "UC Berkeley", "color": "yellowLight2"},
                    {"name": "Other", "color": "grayLight2"},
                ]
            },
        },
        {
            "name": "Manager Name",
            "type": "singleLineText",
            "description": "Name of the Team Manager AE",
        },
        {
            "name": "Manager Email",
            "type": "email",
            "description": "Email of the Team Manager AE",
        },
        {
            "name": "Milestone Type",
            "type": "singleSelect",
            "description": "Type of team milestone payment",
            "options": {
                "choices": [
                    {"name": "Pitched Preprint", "color": "blueLight2"},
                    {"name": "Found Peer Reviewers", "color": "greenLight2"},
                ]
            },
        },
        {
            "name": "Amount",
            "type": "currency",
            "description": "Payment amount in USD",
            "options": {"precision": 2, "symbol": "$"},
        },
        {
            "name": "Preprint Title",
            "type": "singleLineText",
            "description": "Title of the associated preprint",
        },
        {
            "name": "Preprint DOI",
            "type": "singleLineText",
            "description": "DOI of the associated preprint",
        },
        {
            "name": "Payment Status",
            "type": "singleSelect",
            "description": "Current status of this payment",
            "options": {
                "choices": [
                    {"name": "Conditional (Awaiting Publication)", "color": "orangeLight2"},
                    {"name": "Earned", "color": "greenLight2"},
                    {"name": "Paid", "color": "blueLight2"},
                    {"name": "Cancelled", "color": "redLight2"},
                ]
            },
        },
        {
            "name": "Split With Team",
            "type": "singleLineText",
            "description": "If reviewer-finding was split, name of the other team",
        },
        {
            "name": "Split Amount",
            "type": "currency",
            "description": "If split, this team's share",
            "options": {"precision": 2, "symbol": "$"},
        },
        {
            "name": "Condition Met",
            "type": "checkbox",
            "description": "Whether published with ≥2 reviews",
            "options": {"icon": "check", "color": "greenBright"},
        },
        {
            "name": "Activity Date",
            "type": "date",
            "description": "When the milestone activity occurred",
            "options": {"dateFormat": {"name": "iso"}},
        },
        {
            "name": "Semester",
            "type": "singleSelect",
            "description": "Academic semester",
            "options": {
                "choices": [
                    {"name": "Spring 2025", "color": "blueLight2"},
                    {"name": "Fall 2025", "color": "orangeLight2"},
                    {"name": "Spring 2026", "color": "greenLight2"},
                    {"name": "Fall 2026", "color": "purpleLight2"},
                ]
            },
        },
        {
            "name": "Notes",
            "type": "multilineText",
            "description": "Additional context or notes",
        },
        {
            "name": "Created By Script",
            "type": "checkbox",
            "description": "Whether this record was auto-created by the sync script",
            "options": {"icon": "check", "color": "grayBright"},
        },
    ]


# ---------------------------------------------------------------------------
# Payment Calculation Engine
# ---------------------------------------------------------------------------


def fetch_all_records(table_name: str) -> List[Dict]:
    """Fetch all records from an Airtable table."""
    url = f"{AIRTABLE_BASE_URL}/{requests.utils.quote(table_name)}"
    all_records = []
    offset = None

    while True:
        params = {"pageSize": 100}
        if offset:
            params["offset"] = offset

        response = requests.get(url, headers=AIRTABLE_HEADERS, params=params)
        response.raise_for_status()
        data = response.json()
        all_records.extend(data.get("records", []))

        offset = data.get("offset")
        if not offset:
            break
        time.sleep(0.2)

    return all_records


def create_record(table_name: str, fields: Dict, dry_run: bool = True) -> Optional[str]:
    """Create a single record in an Airtable table."""
    url = f"{AIRTABLE_BASE_URL}/{requests.utils.quote(table_name)}"

    if dry_run:
        logger.info(f"  DRY RUN: Would create in '{table_name}': {json.dumps(fields, indent=4)}")
        return "dry-run-id"

    response = requests.post(
        url, headers=AIRTABLE_HEADERS, json={"fields": fields}
    )
    response.raise_for_status()
    record = response.json()
    return record.get("id")


def batch_create_records(table_name: str, records_fields: List[Dict], dry_run: bool = True) -> int:
    """
    Batch-create records using Airtable's batch API (up to 10 per request).
    Returns count of records created.
    """
    if dry_run:
        logger.info(f"  DRY RUN: Would batch-create {len(records_fields)} records in '{table_name}'")
        for i, fields in enumerate(records_fields[:3]):
            logger.info(f"    Example {i+1}: {fields.get('Payment ID', '?')} — "
                        f"{fields.get('Activity Type', fields.get('Milestone Type', '?'))} "
                        f"${fields.get('Amount', 0):.2f}")
        if len(records_fields) > 3:
            logger.info(f"    ... and {len(records_fields) - 3} more")
        return len(records_fields)

    url = f"{AIRTABLE_BASE_URL}/{requests.utils.quote(table_name)}"
    created = 0
    skipped = 0
    total = len(records_fields)

    # Airtable allows max 10 records per batch request
    for i in range(0, total, 10):
        batch = records_fields[i:i+10]
        # Strip None values — Airtable rejects null field values
        cleaned_batch = [
            {k: v for k, v in fields.items() if v is not None}
            for fields in batch
        ]
        payload = {"records": [{"fields": f} for f in cleaned_batch]}

        try:
            response = requests.post(url, headers=AIRTABLE_HEADERS, json=payload)
            response.raise_for_status()
            result = response.json()
            created += len(result.get("records", []))
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 422:
                # Try records one-by-one to skip only the bad ones
                logger.warning(f"  ⚠️  Batch {i//10} failed (422), trying one-by-one...")
                for single in cleaned_batch:
                    try:
                        resp = requests.post(url, headers=AIRTABLE_HEADERS,
                                             json={"fields": single})
                        resp.raise_for_status()
                        created += 1
                        time.sleep(0.2)
                    except requests.exceptions.HTTPError:
                        skipped += 1
                        logger.warning(f"    ⚠️  Skipped: {single.get('Payment ID', '?')}")
            else:
                logger.error(f"  ❌ Batch error: {e}")
                raise

        # Progress logging every 100 records
        if created % 100 < 10 or (created + skipped) >= total:
            logger.info(f"  ✏️  Created {created}/{total} records in '{table_name}'...")

        time.sleep(0.25)  # Rate limit: ~4 batch requests/sec = ~40 records/sec

    if skipped:
        logger.warning(f"  ⚠️  Skipped {skipped} problematic records")

    return created


def scan_for_ae_payments(dry_run: bool = True, skip_reviewers: bool = False) -> Dict:
    """
    Scan existing Airtable data and generate AE payment records.

    Looks at:
    - Preprint Info ONLY: for activated preprints → $25.50 each
    - Student Reviewer Inputs: for greenlit QC → $2.00 each (skip with skip_reviewers)
    - Preprint Info ONLY: for published preprints with ≥2 reviews → $48/$96 conditional
    """
    logger.info("\n🔍 Scanning for AE payment activities...")
    stats = {"activation": 0, "greenlit": 0, "conditional": 0, "total_amount": 0}
    all_payment_records: List[Dict] = []

    # --- Activation payments ($25.50) ---
    logger.info("\n  📋 Checking for preprint activations...")
    preprints = fetch_all_records(PREPRINT_TABLE)
    logger.info(f"  Found {len(preprints)} preprints")

    for record in preprints:
        fields = record.get("fields", {})
        status = fields.get("Preprint Status", "")

        # Preprint has been activated if status is ACTIVE or beyond
        if status and status.upper() in ["ACTIVE", "COMPLETE", "ON HOLD", "DORMANT"]:
            # Extract AE info from lookup fields
            assignee_list = fields.get("Assignee (from Selected)", [])
            ae_name = assignee_list[0] if assignee_list else ""
            ae_email_list = fields.get("AE Assignee Email (from Selected)", [])
            ae_email = ae_email_list[0] if ae_email_list else ""
            title_list = fields.get("Title (from Selected)", [])
            title = title_list[0] if title_list else fields.get("Title", "Unknown")

            payment_fields = {
                "Payment ID": f"AE-ACT-{record['id'][:8]}",
                "AE Name": ae_name,
                "AE Email": ae_email,
                "Activity Type": "Selected & Activated",
                "Amount": 25.50,
                "Preprint Title": title,
                "Preprint DOI": fields.get("DOI", ""),
                "Payment Status": "Earned",
                "Is Conditional": False,
                "Activity Date": fields.get("Date Selected", None),
                "Semester": "Spring 2026",
                "Created By Script": True,
            }
            all_payment_records.append(payment_fields)
            stats["activation"] += 1
            stats["total_amount"] += 25.50

    # --- Greenlit QC payments ($2.00 per greenlit reviewer) ---
    if skip_reviewers:
        logger.info("\n  ⏭️  Skipping QC scan (--seed-quick mode)")
    else:
        logger.info("\n  📋 Checking for greenlit QC activities (filtering for Invite status)...")
        try:
            # Use filterByFormula to only fetch Invite/Invite Backup records
            # instead of downloading all 33K+ records
            url = f"{AIRTABLE_BASE_URL}/{requests.utils.quote(REVIEWER_TABLE)}"
            reviewers = []
            offset = None
            while True:
                params = {
                    'pageSize': 100,
                    'filterByFormula': 'OR({Status}="Invite", {Status}="Invite Backup")',
                }
                if offset:
                    params['offset'] = offset
                response = requests.get(url, headers=AIRTABLE_HEADERS, params=params)
                response.raise_for_status()
                data = response.json()
                reviewers.extend(data.get('records', []))
                offset = data.get('offset')
                if not offset:
                    break
                time.sleep(0.2)
            logger.info(f"  Found {len(reviewers)} greenlit reviewer records")

            for record in reviewers:
                fields = record.get("fields", {})
                # Get AE info from the QC checker
                qc_team = fields.get("Team (from All Users AE Quality Check)", [])
                preprint_title = fields.get("Preprint Title", [])
                title_str = preprint_title[0] if preprint_title else "Unknown"

                payment_fields = {
                    "Payment ID": f"AE-QC-{record['id'][:8]}",
                    "Activity Type": "Greenlit QC",
                    "Amount": 2.00,
                    "Preprint Title": title_str,
                    "Payment Status": "Earned",
                    "Is Conditional": False,
                    "Activity Date": fields.get("Date of Quality Check", None),
                    "Semester": "Spring 2026",
                    "Created By Script": True,
                }
                all_payment_records.append(payment_fields)
                stats["greenlit"] += 1
                stats["total_amount"] += 2.00
        except Exception as e:
            logger.warning(f"  ⚠️  Could not scan reviewer table: {e}")

    # --- Conditional payments ($48/$96 for published preprints) ---
    logger.info("\n  📋 Checking for publication-conditional payments...")
    for record in preprints:
        fields = record.get("fields", {})
        published = fields.get("Published on Website", False)
        review_count = fields.get("Review Count (Published)", 0)

        if published and review_count >= 2:
            # Derive mini-team status from Mini Team Emails field
            mini_team_emails = fields.get("Mini Team Emails", "")
            # Handle both string and list formats
            if isinstance(mini_team_emails, list):
                mini_team_emails = ", ".join(mini_team_emails)
            is_mini_team = bool(mini_team_emails and mini_team_emails.strip())

            activity_type = (
                "Mini-Team Lead AE (Published)" if is_mini_team
                else "Solo Lead AE (Published)"
            )
            amount = 96.00 if is_mini_team else 48.00

            assignee_list = fields.get("Assignee (from Selected)", [])
            ae_name = assignee_list[0] if assignee_list else ""
            ae_email_list = fields.get("AE Assignee Email (from Selected)", [])
            ae_email = ae_email_list[0] if ae_email_list else ""
            title_list = fields.get("Title (from Selected)", [])
            title = title_list[0] if title_list else fields.get("Title", "Unknown")

            payment_fields = {
                "Payment ID": f"AE-PUB-{record['id'][:8]}",
                "AE Name": ae_name,
                "AE Email": ae_email,
                "Activity Type": activity_type,
                "Amount": amount,
                "Preprint Title": title,
                "Preprint DOI": fields.get("DOI", ""),
                "Payment Status": "Earned",
                "Is Conditional": True,
                "Condition Met": True,
                "Semester": "Spring 2026",
                "Created By Script": True,
            }
            if is_mini_team:
                payment_fields["Notes"] = f"Mini-team: {mini_team_emails[:100]}"
            all_payment_records.append(payment_fields)
            stats["conditional"] += 1
            stats["total_amount"] += amount

    logger.info(f"\n  📊 AE Payment Summary:")
    logger.info(f"     Activations: {stats['activation']} × $25.50 = ${stats['activation'] * 25.50:.2f}")
    logger.info(f"     Greenlit QC: {stats['greenlit']} × $2.00 = ${stats['greenlit'] * 2.00:.2f}")
    logger.info(f"     Conditional: {stats['conditional']} (various amounts)")
    logger.info(f"     Total: ${stats['total_amount']:.2f}")

    # Batch-write all collected records
    if all_payment_records:
        logger.info(f"\n  ✏️  Writing {len(all_payment_records)} AE payment records...")
        batch_create_records(AE_TABLE, all_payment_records, dry_run=dry_run)

    return stats


def scan_for_global_payments(dry_run: bool = True) -> Dict:
    """
    Scan existing data and generate Global Team payment records.

    Looks at published preprints with ≥2 reviews:
    - $100 for team that pitched
    - $100 for team that found reviewers (can be split)
    """
    logger.info("\n🔍 Scanning for Global Team milestone payments...")
    stats = {"pitched": 0, "reviewers": 0, "total_amount": 0}
    all_payment_records: List[Dict] = []

    preprints = fetch_all_records(PREPRINT_TABLE)

    for record in preprints:
        fields = record.get("fields", {})
        published = fields.get("Published on Website", False)
        review_count = fields.get("Review Count (Published)", 0)

        if not (published and review_count >= 2):
            continue

        preprint_title = fields.get("Title", "Unknown")
        preprint_doi = fields.get("DOI", "")

        # Extract team from lookup field
        team_list = fields.get("Team (from Selected)", [])
        team_name = team_list[0] if team_list else None

        # Pitch milestone ($100)
        pitch_fields = {
            "Payment ID": f"GT-PITCH-{record['id'][:8]}",
            "Milestone Type": "Pitched Preprint",
            "Amount": 100.00,
            "Preprint Title": preprint_title,
            "Preprint DOI": preprint_doi,
            "Payment Status": "Earned",
            "Condition Met": True,
            "Semester": "Spring 2026",
            "Created By Script": True,
        }
        if team_name:
            pitch_fields["Team Name"] = team_name
        else:
            pitch_fields["Notes"] = "Team name needs manual assignment"
        all_payment_records.append(pitch_fields)
        stats["pitched"] += 1
        stats["total_amount"] += 100.00

        # Reviewer-finding milestone ($100)
        reviewer_fields = {
            "Payment ID": f"GT-REV-{record['id'][:8]}",
            "Milestone Type": "Found Peer Reviewers",
            "Amount": 100.00,
            "Preprint Title": preprint_title,
            "Preprint DOI": preprint_doi,
            "Payment Status": "Earned",
            "Condition Met": True,
            "Semester": "Spring 2026",
            "Notes": "Check if reviewer-finding was split between teams",
            "Created By Script": True,
        }
        if team_name:
            reviewer_fields["Team Name"] = team_name
        all_payment_records.append(reviewer_fields)
        stats["reviewers"] += 1
        stats["total_amount"] += 100.00

    logger.info(f"\n  📊 Global Team Payment Summary:")
    logger.info(f"     Pitch milestones: {stats['pitched']} × $100 = ${stats['pitched'] * 100:.2f}")
    logger.info(f"     Reviewer milestones: {stats['reviewers']} × $100 = ${stats['reviewers'] * 100:.2f}")
    logger.info(f"     Total: ${stats['total_amount']:.2f}")

    # Batch-write all collected records
    if all_payment_records:
        logger.info(f"\n  ✏️  Writing {len(all_payment_records)} Global payment records...")
        batch_create_records(GLOBAL_TABLE, all_payment_records, dry_run=dry_run)

    return stats


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(
        description="Set up payment tracker tables in Airtable"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--check", action="store_true",
        help="Check which tables exist in your Airtable base"
    )
    group.add_argument(
        "--create", action="store_true",
        help="Create the AE and Global payment tracker tables"
    )
    group.add_argument(
        "--seed", action="store_true",
        help="Scan existing data and create initial payment records (dry run)"
    )
    group.add_argument(
        "--seed-quick", action="store_true",
        help="Quick dry-run seed — skips the large reviewer table, preprints only"
    )
    group.add_argument(
        "--seed-live", action="store_true",
        help="Scan existing data and create payment records (LIVE — writes to Airtable)"
    )
    group.add_argument(
        "--reference", action="store_true",
        help="Print the payment model reference (amounts, triggers, conditions)"
    )

    args = parser.parse_args()

    if not AIRTABLE_API_KEY or not AIRTABLE_BASE_ID:
        logger.error("Missing AIRTABLE_API_KEY or AIRTABLE_BASE_ID in .env")
        sys.exit(1)

    if args.check:
        existing = check_existing_tables()
        ae_exists = AE_TABLE in existing
        global_exists = GLOBAL_TABLE in existing
        logger.info(f"\n{'✅' if ae_exists else '❌'} {AE_TABLE}")
        logger.info(f"{'✅' if global_exists else '❌'} {GLOBAL_TABLE}")

    elif args.create:
        logger.info("=" * 60)
        logger.info("Creating Payment Tracker Tables")
        logger.info("=" * 60)

        # Check existing
        existing = check_existing_tables()

        # Create AE table
        if AE_TABLE not in existing:
            ae_id = create_table_via_api(AE_TABLE, get_ae_table_fields())
        else:
            logger.info(f"⚠️  '{AE_TABLE}' already exists — skipping")

        time.sleep(1)

        # Create Global table
        if GLOBAL_TABLE not in existing:
            global_id = create_table_via_api(GLOBAL_TABLE, get_global_table_fields())
        else:
            logger.info(f"⚠️  '{GLOBAL_TABLE}' already exists — skipping")

        logger.info("\n✅ Done! Check your Airtable base for the new tables.")

    elif args.seed or args.seed_quick or args.seed_live:
        dry_run = not args.seed_live
        skip_reviewers = args.seed_quick if hasattr(args, 'seed_quick') else False
        mode = "DRY RUN (QUICK)" if args.seed_quick else ("DRY RUN" if dry_run else "LIVE")

        logger.info("=" * 60)
        logger.info(f"Seeding Payment Records ({mode})")
        logger.info("=" * 60)

        ae_stats = scan_for_ae_payments(dry_run=dry_run, skip_reviewers=skip_reviewers)
        global_stats = scan_for_global_payments(dry_run=dry_run)

        # Save report
        report = {
            "timestamp": TIMESTAMP,
            "mode": mode,
            "ae_payments": ae_stats,
            "global_payments": global_stats,
            "total_amount": ae_stats["total_amount"] + global_stats["total_amount"],
        }
        report_file = OUTPUT_DIR / f"payment_seed_report_{TIMESTAMP}.json"
        with open(report_file, "w") as f:
            json.dump(report, f, indent=2)
        logger.info(f"\nReport saved to {report_file}")

        if dry_run:
            logger.info("\n⚠️  This was a DRY RUN. Run with --seed-live to write records.")

    elif args.reference:
        logger.info("=" * 60)
        logger.info("RRID INCENTIVE PAYMENT MODEL REFERENCE")
        logger.info("=" * 60)

        logger.info("\n📋 UCB AE Model (Individual Activity-Based):")
        logger.info("-" * 50)
        for act in AE_PAYMENT_ACTIVITIES:
            cond = " ⚡CONDITIONAL" if act["conditional"] else ""
            logger.info(f"  ${act['amount']:>6.2f}  {act['activity']}{cond}")
            logger.info(f"          Trigger: {act['trigger']}")

        logger.info("\n📋 Global Team Model (Milestone-Based):")
        logger.info("-" * 50)
        for m in GLOBAL_MILESTONES:
            logger.info(f"  ${m['amount']:>6.2f}  {m['milestone']} ⚡CONDITIONAL")
            logger.info(f"          Trigger: {m['trigger']}")

        logger.info("\n⚡ CONDITIONAL = payment earned only when preprint is")
        logger.info("   published on PubPub with ≥2 reviews")


if __name__ == "__main__":
    main()
