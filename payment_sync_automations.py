import os
import argparse
import requests
from datetime import datetime, timedelta
import logging
from dotenv import load_dotenv
import time

# Setup Logging
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

# Load Env
load_dotenv()

# Configuration
AIRTABLE_API_KEY = os.getenv("AIRTABLE_API_KEY")
AIRTABLE_BASE_ID = os.getenv("AIRTABLE_BASE_ID")


# -----------------------------------------------------------------------
# Dynamic Semester
# -----------------------------------------------------------------------
def get_current_semester():
    now = datetime.now()
    if 1 <= now.month <= 5:
        return f"Spring {now.year}"
    elif 6 <= now.month <= 8:
        return f"Summer {now.year}"
    else:
        return f"Fall {now.year}"

SEMESTER = get_current_semester()


# -----------------------------------------------------------------------
# Airtable Client
# -----------------------------------------------------------------------
class AirtableClient:
    def __init__(self, api_key, base_id):
        self.api_key = api_key
        self.base_id = base_id
        self.headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        }
        self.base_url = f"https://api.airtable.com/v0/{base_id}"

    def get_table_url(self, table_name):
        return f"{self.base_url}/{table_name}"

    def fetch_all(self, table_name, formula=None, view=None):
        records = []
        offset = None
        url = self.get_table_url(table_name)

        while True:
            params = {}
            if formula: params["filterByFormula"] = formula
            if view: params["view"] = view
            if offset: params["offset"] = offset

            try:
                response = requests.get(url, headers=self.headers, params=params)
                response.raise_for_status()
                data = response.json()
                records.extend(data.get("records", []))
                offset = data.get("offset")
                if not offset:
                    break
                time.sleep(0.2)  # Rate limit safe
            except Exception as e:
                logger.error(f"Error fetching {table_name}: {e}")
                break
        return records

    def batch_create(self, table_name, records):
        if not records: return
        url = self.get_table_url(table_name)
        for i in range(0, len(records), 10):
            batch = records[i:i+10]
            payload = {"records": [{"fields": r} for r in batch]}
            response = requests.post(url, headers=self.headers, json=payload)
            if not response.ok:
                logger.error(f"Batch create error: {response.status_code} — {response.text}")
            response.raise_for_status()
            logger.info(f"Created batch {i}-{i+len(batch)} in {table_name}")

    def batch_update(self, table_name, updates):
        if not updates: return
        url = self.get_table_url(table_name)
        for i in range(0, len(updates), 10):
            batch = updates[i:i+10]
            payload = {"records": batch}
            response = requests.patch(url, headers=self.headers, json=payload)
            response.raise_for_status()
            logger.info(f"Updated batch {i}-{i+len(batch)} in {table_name}")

    def batch_delete(self, table_name, record_ids):
        if not record_ids: return
        url = self.get_table_url(table_name)
        for i in range(0, len(record_ids), 10):
            batch = record_ids[i:i+10]
            params = [("records[]", rid) for rid in batch]
            response = requests.delete(url, headers=self.headers, params=params)
            response.raise_for_status()
            logger.info(f"Deleted batch {i}-{i+len(batch)} in {table_name}")


# -----------------------------------------------------------------------
# Table Names
# -----------------------------------------------------------------------
PREPRINT_TABLE = "Preprint%20Info%20ONLY"
REVIEW_TABLE = "Student%20Reviewer%20Inputs"
USER_TABLE = "All%20Users"
AE_PAYMENT_TABLE = "AE%20Payment%20Tracker"
GLOBAL_PAYMENT_TABLE = "Global%20Team%20Payment%20Tracker"


# -----------------------------------------------------------------------
# Main Sync
# -----------------------------------------------------------------------
def run_sync(dry_run=True, verbose=False, wipe=False):
    if verbose:
        logger.setLevel(logging.DEBUG)

    logger.info(f"Starting Payment Sync... (Dry Run: {dry_run}, Wipe: {wipe}, Semester: {SEMESTER})")

    client = AirtableClient(AIRTABLE_API_KEY, AIRTABLE_BASE_ID)

    # 0. WIPE MODE (Danger Zone)
    if wipe and not dry_run:
        logger.warning("WIPING ALL PAYMENT RECORDS...")
        ae_records = client.fetch_all(AE_PAYMENT_TABLE)
        ae_ids = [r["id"] for r in ae_records]
        if ae_ids:
            logger.info(f"Deleting {len(ae_ids)} AE records...")
            client.batch_delete(AE_PAYMENT_TABLE, ae_ids)

        global_records = client.fetch_all(GLOBAL_PAYMENT_TABLE)
        global_ids = [r["id"] for r in global_records]
        if global_ids:
            logger.info(f"Deleting {len(global_ids)} Global records...")
            client.batch_delete(GLOBAL_PAYMENT_TABLE, global_ids)
        logger.info("Wipe Complete.")

    # 1. Fetch Data
    logger.info("Fetching User Map...")
    users = client.fetch_all(USER_TABLE)

    # Email → Name
    user_map = {
        u["fields"].get("Email", "").lower().strip(): u["fields"].get("Name", "Unknown")
        for u in users if u["fields"].get("Email")
    }
    # Email → Team
    user_team_map = {
        u["fields"].get("Email", "").lower().strip(): (
            u["fields"].get("Team", ["Unknown Team"])[0]
            if u["fields"].get("Team") else "Unknown Team"
        )
        for u in users if u["fields"].get("Email")
    }
    # Name → Email (for fallback lookups)
    user_name_to_email_map = {
        name.lower().strip(): email
        for email, name in user_map.items()
    }

    # Team → Team Lead/Manager AE (one AE per global team)
    team_lead_map = {}  # team_name → (ae_email, ae_name)
    for u in users:
        email = u["fields"].get("Email", "").lower().strip()
        if not email:
            continue
        role = u["fields"].get("Role- Reviewer Selection", "")
        if role == "Manager":
            team_field = u["fields"].get("Team")
            if team_field:
                team_name = (team_field[0] if isinstance(team_field, list) else team_field).strip()
                ae_name = u["fields"].get("Name", "Unknown Manager")
                team_lead_map[team_name] = (email, ae_name)
    logger.info(f"Found {len(team_lead_map)} team leads: {list(team_lead_map.keys())}")

    # Date Filter: Rolling 3 months (90 days)
    CUTOFF_DATE = (datetime.now() - timedelta(days=90)).strftime("%Y-%m-%d")
    logger.info(f"Filtering for activity after {CUTOFF_DATE}...")

    def extract_title(fields):
        val = fields.get("Title (from Selected)")
        if val:
            if isinstance(val, list) and len(val) > 0:
                return str(val[0])
            elif isinstance(val, str):
                return val
        val = fields.get("Title", "Unknown Title")
        if isinstance(val, list) and len(val) > 0:
            return str(val[0])
        return str(val)

    def get_payee(fields, ae_payment_map=None):
        """Returns (email, name, team) of the AE responsible for this preprint."""
        ae_emails = fields.get("AE Assignee Email (from Selected)")
        ae_email = (ae_emails or [""])[0].lower().strip()

        if not ae_email:
            # Fallback 1: Modified By (from Selected)
            modified_by = fields.get("Modified By (from Selected)")
            if modified_by and isinstance(modified_by, list):
                mod_name = modified_by[0].strip().lower()
                ae_email = user_name_to_email_map.get(mod_name, "")

        if ae_email:
            name = user_map.get(ae_email)
            if not name and ae_payment_map:
                # Fallback: if user was deleted from All Users, try to recover their name from an existing payment
                for existing in ae_payment_map.values():
                    if existing["fields"].get("AE Email", "").lower().strip() == ae_email:
                        name = existing["fields"].get("AE Name")
                        if name:
                            break
            
            if not name:
                name = "Unknown AE"
                
            team = user_team_map.get(ae_email, "Unknown Team")
            return ae_email, name, team

        return "", "Unknown AE", "Unknown Team"

    logger.info("Fetching Preprints...")
    preprints = client.fetch_all(PREPRINT_TABLE)
    logger.info(f"Fetched {len(preprints)} preprints.")

    logger.info("Fetching Reviews...")
    reviews = client.fetch_all(REVIEW_TABLE, formula=f"IS_AFTER({{Date of Proposal}}, '{CUTOFF_DATE}')")
    logger.info(f"Fetched {len(reviews)} reviews (last 90 days).")

    logger.info("Fetching Existing Payments...")
    existing_ae = client.fetch_all(AE_PAYMENT_TABLE)
    ae_payment_map = {r["fields"].get("Payment ID"): r for r in existing_ae if "Payment ID" in r["fields"]}

    existing_global = client.fetch_all(GLOBAL_PAYMENT_TABLE)
    global_payment_map = {r["fields"].get("Payment ID"): r for r in existing_global if "Payment ID" in r["fields"]}

    # Fast lookup: preprint_id → list of review records
    reviews_by_preprint = {}
    for r in reviews:
        for pid in r["fields"].get("Preprint Info ONLY", []):
            reviews_by_preprint.setdefault(pid, []).append(r)

    # -----------------------------------------------------------------------
    # PHASE A: AE Payments
    # -----------------------------------------------------------------------
    ae_creates = []
    ae_updates = []
    ae_deletes = []
    stats = {"activations": 0, "greenlit": 0, "greenlit_deleted": 0, "conditional_creates": 0, "conditional_unlocks": 0, "unassigned_preprints": 0}

    preprint_map = {p["id"]: p for p in preprints}

    # A.1 Activations
    for p in preprints:
        fields = p["fields"]
        status = fields.get("Preprint Status", "")
        if status not in ["ACTIVE", "COMPLETE", "ON HOLD", "DORMANT"]:
            continue

        proposed_count = fields.get("Proposed Count", 0) or 0
        invite_count = fields.get("Invite Count", 0) or 0

        if not (proposed_count > 0 or invite_count > 0):
            continue

        payment_id = f"AE-ACT-{p['id']}"
        if payment_id not in ae_payment_map:
            payee_email, payee_name, _ = get_payee(fields, ae_payment_map)
            if not payee_email:
                stats["unassigned_preprints"] += 1
                continue

            ae_creates.append({
                "Payment ID": payment_id,
                "AE Name": payee_name,
                "AE Email": payee_email,
                "Activity Type": "Selected & Activated",
                "Amount": 25.50,
                "Preprint Title": extract_title(fields),
                "Preprint DOI": fields.get("DOI", ""),
                "Payment Status": "Earned",
                "Is Conditional": False,
                "Activity Date": fields.get("Date Selected"),
                "Semester": SEMESTER,
                "Created By Script": True,
                "Notes": f"Reviewers Assigned: {proposed_count}"
            })
            stats["activations"] += 1

    # A.2 Greenlit Reviews (Finder + Checker)
    for r in reviews:
        fields = r["fields"]
        activity_date = fields.get("Date of Quality Check") or fields.get("Date of Proposal", "1900-01-01")[:10]

        if activity_date < CUTOFF_DATE:
            continue

        linked_preprints = fields.get("Preprint Info ONLY", [])
        if not linked_preprints:
            continue

        preprint_id = linked_preprints[0]
        if preprint_id not in preprint_map:
            continue

        target_preprint = preprint_map[preprint_id]
        payee_email, payee_name, _ = get_payee(target_preprint["fields"], ae_payment_map)
        if not payee_email:
            continue

        preprint_title = extract_title(target_preprint["fields"])

        srip_status = fields.get("Status", "")
        is_greenlit = "Invite" in srip_status

        qc_status = fields.get("Quality Check", "")
        is_qc_greenlit = (qc_status == "Greenlit")

        # Finder Payment
        student_email = fields.get("Student Email", "Unknown Student")
        finder_payment_id = f"AE-QC-{r['id']}-FINDER"
        
        if is_greenlit:
            if finder_payment_id not in ae_payment_map:
                ae_creates.append({
                    "Payment ID": finder_payment_id,
                    "Activity Type": "Greenlit QC (Finder Rollup)",
                    "AE Name": payee_name,
                    "AE Email": payee_email,
                    "Amount": 2.00,
                    "Preprint Title": preprint_title,
                    "Payment Status": "Earned",
                    "Is Conditional": False,
                    "Activity Date": activity_date,
                    "Semester": SEMESTER,
                    "Created By Script": True,
                    "Notes": f"Finder: {student_email}"
                })
                stats["greenlit"] += 1
        else:
            # If it's NOT greenlit but a payment exists, we need to delete it
            if finder_payment_id in ae_payment_map:
                existing = ae_payment_map[finder_payment_id]
                # Only delete if it hasn't been paid yet and was created by script
                if existing["fields"].get("Payment Status") != "Paid" and existing["fields"].get("Created By Script"):
                    ae_deletes.append(existing["id"])
                    stats["greenlit_deleted"] += 1

        # Checker Payment
        checker_email = fields.get("Email of Quality Checker", "").strip()
        checker_payment_id = f"AE-QC-{r['id']}-CHECKER"
        
        if checker_email and is_qc_greenlit:
            if checker_payment_id not in ae_payment_map:
                ae_creates.append({
                    "Payment ID": checker_payment_id,
                    "Activity Type": "Greenlit QC (Checker Rollup)",
                    "AE Name": payee_name,
                    "AE Email": payee_email,
                    "Amount": 2.00,
                    "Preprint Title": preprint_title,
                    "Payment Status": "Earned",
                    "Is Conditional": False,
                    "Activity Date": activity_date,
                    "Semester": SEMESTER,
                    "Created By Script": True,
                    "Notes": f"Checker: {checker_email}"
                })
                stats["greenlit"] += 1
        else:
            # If it's NOT greenlit but a payment exists, we need to delete it
            if checker_payment_id in ae_payment_map:
                existing = ae_payment_map[checker_payment_id]
                if existing["fields"].get("Payment Status") != "Paid" and existing["fields"].get("Created By Script"):
                    ae_deletes.append(existing["id"])
                    stats["greenlit_deleted"] += 1

    # A.3 Conditional Payments (Published with >=2 reviews)
    for p in preprints:
        fields = p["fields"]
        status = fields.get("Preprint Status", "")
        if status not in ["ACTIVE", "COMPLETE", "ON HOLD", "DORMANT"]:
            continue

        proposed_count = fields.get("# Proposed AI Reviewers", 0) or 0
        greenlit_count = fields.get("# Greenlit AI Reviewers", 0) or 0
        if not (proposed_count > 0 or greenlit_count > 0):
            continue

        payment_id = f"AE-PUB-{p['id']}"

        is_published = fields.get("Published on Website", False)
        review_count = fields.get("Review Count (Published)", 0)
        condition_met = (is_published and review_count >= 2)

        mini_team_emails = fields.get("Mini Team Emails", "")
        is_mini_team = (
            (isinstance(mini_team_emails, list) and len(mini_team_emails) > 0) or
            (isinstance(mini_team_emails, str) and mini_team_emails)
        )

        activity_type = "Mini-Team Lead AE (Published)" if is_mini_team else "Solo Lead AE (Published)"
        amount = 96.00 if is_mini_team else 48.00

        payee_email, payee_name, _ = get_payee(fields, ae_payment_map)
        if not payee_email:
            continue

        if payment_id in ae_payment_map:
            existing = ae_payment_map[payment_id]
            current_status = existing["fields"].get("Payment Status")
            current_met = existing["fields"].get("Condition Met", False)
            if condition_met and (current_status in ["Conditional (Awaiting Publication)", "Pending"] or not current_met):
                ae_updates.append({
                    "id": existing["id"],
                    "fields": {
                        "Payment Status": "Earned",
                        "Condition Met": True,
                        "Activity Type": activity_type,
                        "Amount": amount,
                        "AE Name": payee_name,
                        "AE Email": payee_email
                    }
                })
                stats["conditional_unlocks"] += 1
        else:
            ae_creates.append({
                "Payment ID": payment_id,
                "AE Name": payee_name,
                "AE Email": payee_email,
                "Activity Type": activity_type,
                "Amount": amount if condition_met else 0.00,
                "Preprint Title": extract_title(fields),
                "Preprint DOI": fields.get("DOI", ""),
                "Payment Status": "Earned" if condition_met else "Pending",
                "Is Conditional": True,
                "Condition Met": condition_met,
                "Activity Date": fields.get("Publication Date (Website)") if condition_met else None,
                "Semester": SEMESTER,
                "Created By Script": True,
                "Notes": f"Mini-team: {mini_team_emails}" if is_mini_team else ""
            })
            stats["conditional_creates"] += 1

    # -----------------------------------------------------------------------
    # PHASE B: Global Team Payments
    # Records always go against the AE. Team Name is a label.
    # -----------------------------------------------------------------------
    global_creates = []
    global_updates = []
    stats_global = {"pitched": 0, "found": 0, "qcd": 0}

    for p in preprints:
        fields = p["fields"]
        status = fields.get("Preprint Status", "")
        if status not in ["ACTIVE", "COMPLETE", "ON HOLD", "DORMANT"]:
            continue

        is_published = fields.get("Published on Website", False)
        review_count = fields.get("Review Count (Published)", 0)
        condition_met = (is_published and review_count >= 2)
        payment_status = "Earned" if condition_met else "Pending"

        # The AE for this preprint
        payee_email, payee_name, pitcher_team = get_payee(fields, ae_payment_map)
        if not payee_email:
            continue

        preprint_title = extract_title(fields)
        preprint_doi = fields.get("DOI", "")

        # B.1 Pitched Preprint ($100) — AE on the preprint gets credit
        pitch_pid = f"GT-PITCH-{p['id']}"
        if pitch_pid in global_payment_map:
            existing = global_payment_map[pitch_pid]
            current_status = existing["fields"].get("Payment Status")
            current_met = existing["fields"].get("Condition Met", False)
            if condition_met and (current_status == "Pending" or not current_met):
                manager_email = team_lead_map.get(pitcher_team, ("Unknown Manager", ""))
                global_updates.append({
                    "id": existing["id"],
                    "fields": {
                        "Payment Status": "Earned", 
                        "Condition Met": True, 
                        "Amount": 100.00,
                        "Manager Name": manager_email[0],
                        "Manager Email": manager_email[1]
                    }
                })
                stats_global["pitched"] += 1
        else:
            manager_email = team_lead_map.get(pitcher_team, ("Unknown Manager", ""))
            rec = {
                "Payment ID": pitch_pid,
                "Milestone Type": "Pitched Preprint",
                "Team Name": pitcher_team,
                "Manager Name": manager_email[0],
                "Manager Email": manager_email[1],
                "Amount": 100.00 if condition_met else 0.00,
                "Preprint Title": preprint_title,
                "Preprint DOI": preprint_doi,
                "Payment Status": payment_status,
                "Semester": SEMESTER,
                "Created By Script": True
            }
            if condition_met:
                rec["Condition Met"] = True
                rec["Notes"] = f"Preprint AE: {payee_name} ({payee_email})"
            else:
                # Help dashboard readers understand why this is pending
                if preprint_doi:
                    rec["Notes"] = f"Preprint AE: {payee_name} ({payee_email}) | Awaiting publication on PubPub (DOI: {preprint_doi})"
                else:
                    rec["Notes"] = f"Preprint AE: {payee_name} ({payee_email}) | No DOI — cannot match to PubPub"
            global_creates.append(rec)
            stats_global["pitched"] += 1


        # B.2 Found Reviewers ($50) — Credit the team's Manager AE
        finder_teams = set()
        for r in reviews_by_preprint.get(p["id"], []):
            if "Invite" in r["fields"].get("Status", ""):
                student_email = r["fields"].get("Student Email", "").lower().strip()
                if student_email:
                    student_team = user_team_map.get(student_email, "Unknown Team")
                    if student_team != "Unknown Team" and student_team in team_lead_map:
                        finder_teams.add(student_team)
                    elif student_team != "Unknown Team":
                        logger.warning(f"Team '{student_team}' has no Manager assigned — skipping Global Found credit")

        for team in finder_teams:
            team_ae_email, team_ae_name = team_lead_map[team]
            found_pid = f"GT-FND-{p['id']}-{team.replace(' ', '_')}"
            if found_pid in global_payment_map:
                existing = global_payment_map[found_pid]
                current_status = existing["fields"].get("Payment Status")
                current_met = existing["fields"].get("Condition Met", False)
                if condition_met and (current_status == "Pending" or not current_met):
                    manager_email = team_lead_map.get(team, ("Unknown Manager", ""))
                    global_updates.append({
                        "id": existing["id"],
                        "fields": {
                            "Payment Status": "Earned",
                            "Condition Met": True,
                            "Amount": 50.00,
                            "Manager Name": manager_email[0],
                            "Manager Email": manager_email[1]
                        }
                    })
                    stats_global["found"] += 1
            else:
                manager_email = team_lead_map.get(team, ("Unknown Manager", ""))
                rec = {
                    "Payment ID": found_pid,
                    "Milestone Type": "Found Reviewers",
                    "Team Name": team,
                    "Manager Name": manager_email[0],
                    "Manager Email": manager_email[1],
                    "Amount": 50.00 if condition_met else 0.00,
                    "Preprint Title": preprint_title,
                    "Preprint DOI": preprint_doi,
                    "Payment Status": payment_status,
                    "Semester": SEMESTER,
                    # "Notes": f"AE: {team_ae_name} ({team_ae_email})", # This line is replaced by Manager Name/Email
                    "Created By Script": True
                }
                if condition_met:
                    rec["Condition Met"] = True
                if len(finder_teams) > 1:
                    other_teams = [t for t in finder_teams if t != team]
                    rec["Split With Team"] = ", ".join(other_teams)
                global_creates.append(rec)
                stats_global["found"] += 1

        # B.3 QC'd Reviewers ($50) — Credit the team's Manager AE
        checker_teams = set()
        for r in reviews_by_preprint.get(p["id"], []):
            if r["fields"].get("Quality Check", "") == "Greenlit":
                checker_email = r["fields"].get("Email of Quality Checker", "").lower().strip()
                if checker_email:
                    checker_team = user_team_map.get(checker_email, "Unknown Team")
                    if checker_team != "Unknown Team" and checker_team in team_lead_map:
                        checker_teams.add(checker_team)
                    elif checker_team != "Unknown Team":
                        logger.warning(f"Team '{checker_team}' has no Manager assigned — skipping Global QC credit")

        for team in checker_teams:
            # team_ae_email, team_ae_name = team_lead_map[team] # This line is no longer needed
            qcd_pid = f"GT-QCD-{p['id']}-{team.replace(' ', '_')}"
            if qcd_pid in global_payment_map:
                existing = global_payment_map[qcd_pid]
                current_status = existing["fields"].get("Payment Status")
                current_met = existing["fields"].get("Condition Met", False)
                if condition_met and (current_status == "Pending" or not current_met):
                    manager_email = team_lead_map.get(team, ("Unknown Manager", ""))
                    global_updates.append({
                        "id": existing["id"],
                        "fields": {
                            "Payment Status": "Earned",
                            "Condition Met": True,
                            "Amount": 50.00,
                            "Manager Name": manager_email[0],
                            "Manager Email": manager_email[1]
                        }
                    })
                    stats_global["qcd"] += 1
            else:
                manager_email = team_lead_map.get(team, ("Unknown Manager", ""))
                rec = {
                    "Payment ID": qcd_pid,
                    "Milestone Type": "QC'd Reviewers",
                    "Team Name": team,
                    "Manager Name": manager_email[0],
                    "Manager Email": manager_email[1],
                    "Amount": 50.00 if condition_met else 0.00,
                    "Preprint Title": preprint_title,
                    "Preprint DOI": preprint_doi,
                    "Payment Status": payment_status,
                    "Semester": SEMESTER,
                    # "Notes": f"AE: {team_ae_name} ({team_ae_email})", # This line is replaced by Manager Name/Email
                    "Created By Script": True
                }
                if condition_met:
                    rec["Condition Met"] = True
                if len(checker_teams) > 1:
                    other_teams = [t for t in checker_teams if t != team]
                    rec["Split With Team"] = ", ".join(other_teams)
                global_creates.append(rec)
                stats_global["qcd"] += 1

    # -----------------------------------------------------------------------
    # SUMMARY
    # -----------------------------------------------------------------------
    logger.info("-" * 40)
    logger.info("SYNC SUMMARY")
    logger.info("-" * 40)
    logger.info(f"Semester:        {SEMESTER}")
    logger.info(f"AE New Records:  {len(ae_creates)}")
    logger.info(f"AE Updates:      {len(ae_updates)}")
    logger.info(f"AE Deletes:      {len(ae_deletes)}")
    logger.info(f"  - Activations: {stats['activations']}")
    logger.info(f"  - QC Greenlit: {stats['greenlit']}")
    logger.info(f"  - QC Deleted:  {stats['greenlit_deleted']}")
    logger.info(f"  - Cond Create: {stats['conditional_creates']}")
    logger.info(f"  - Cond Unlock: {stats['conditional_unlocks']}")
    logger.info(f"  - Unassigned Preprints: {stats['unassigned_preprints']}")
    logger.info(f"Global New:      {len(global_creates)}")
    logger.info(f"Global Updates:  {len(global_updates)}")
    logger.info(f"  - Pitched:     {stats_global['pitched']}")
    logger.info(f"  - Found:       {stats_global['found']}")
    logger.info(f"  - QC'd:        {stats_global['qcd']}")

    if dry_run:
        logger.info("DRY RUN — no changes written.")
    else:
        logger.info("Writing to Airtable...")
        try:
            client.batch_create(AE_PAYMENT_TABLE, ae_creates)
            client.batch_update(AE_PAYMENT_TABLE, ae_updates)
            if ae_deletes:
                client.batch_delete(AE_PAYMENT_TABLE, ae_deletes)
            client.batch_create(GLOBAL_PAYMENT_TABLE, global_creates)
            client.batch_update(GLOBAL_PAYMENT_TABLE, global_updates)
            logger.info("All records written successfully.")
        except Exception as e:
            logger.error(f"Write failed mid-sync: {e}. Script is idempotent — safe to re-run.")
            raise

    logger.info("Done.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="Execute writes to Airtable")
    parser.add_argument("--verbose", action="store_true", help="Debug logging")
    parser.add_argument("--wipe", action="store_true", help="Wipe all payment records before syncing")
    args = parser.parse_args()

    run_sync(dry_run=not args.live, verbose=args.verbose, wipe=args.wipe)
