# RRID Pay-For-Performance (PFP) Automation Context

This document provides a comprehensive overview of the RRID Payout Sync project. It is designed to be fed into any LLM to immediately provide full context on the architecture, business logic, data models, and scripts involved in automating payments for the UCB AE and Global Team models.

## 1. Project Overview & Business Logic
The RRID team uses Airtable to track preprints and peer reviewers. They have two distinct incentive models to pay students and teams for processing these preprints. This automation suite replaces manual tracking with Python scripts that calculate payments based on real-time Airtable data.

### Model A: UC Berkeley (UCB) AE Model
Payments to individual Associate Editors (AEs).
*   **Immediate Payments (Earned instantly when logged):**
    *   **$25.50**: When a preprint is "Selected & Activated" (meaning it has at least 1 proposed/greenlit reviewer).
    *   **$2.00**: For every "Greenlit QC" (payable to the Finder) AND another **$2.00** payable to the Checker.
*   **Conditional Payments (Earned ONLY when preprint is published with ≥2 reviews):**
    *   **$48.00**: For a Solo Lead AE.
    *   **$96.00**: For a Lead AE + Mini-Team.
    *   *Note: If a preprint is selected but not yet published with ≥2 reviews, these records are generated as **$0.00 (Pending)**.*

### Model B: Global / Non-UCB Team Model
Milestone-based flat payments to geographic teams (e.g., Vietnam, Mexico). These are strictly conditional — teams earn $0 until the preprint is published on the website with ≥2 reviews.
*   **$100.00**: Team Pitched a Preprint.
*   **$50.00**: Team Found Reviewers.
*   **$50.00**: Team QC'd Reviewers (Quality Check).
*   *Note: Like the UCB conditional model, these 3 milestones are generated as **$0.00 (Pending)** until the ≥2 published reviews threshold is met.*

---

## 2. Core Scripts

### `payment_sync_automations.py` (The Core Ledger)
This is the primary script that calculates who is owed what. It is idempotent (safe to run multiple times) and utilizes multi-threading/batching.
*   **Behavior**: It scans the `Preprint Info ONLY` and `Student Reviewer Inputs` tables, applies the business logic above, and upserts rows into two destination tables: `AE Payment Tracker` and `Global Team Payment Tracker`.
*   **Key Logic**:
    *   Filters for recent activity (Rolling 3 months) to optimize Airtable API calls.
    *   Maps AE emails from the `All Users` table to ensure canonical naming.
    *   Checks the `Published on Website` (Checkbox) and `Review Count (Published)` (Number) fields to unlock Conditional and Global payouts from $0 to their earned amounts.

### `pubpub_publication_sync.py` (The Trigger)
This script bridges the gap between the external publication platform (PubPub) and Airtable.
*   **Behavior**: It hits the PubPub API, looks for published reviews, follows the `pubEdge` reference back to the original preprint DOI, and finds the matching DOI in Airtable.
*   **Key Logic**: It directly populates `Published on Website` = `True` and `Review Count (Published)` = `N` in Airtable. **If this script does not run, all conditional and global payments will remain stuck at $0.**

### `fast_delete.py`
A developer utility to instantly wipe the `AE Payment Tracker` and `Global Team Payment Tracker` tables. Uses parallel batch API calls. Should never be automated.

---

## 3. Airtable Data Model

### Source Tables (Read-Only)
1.  **`Preprint Info ONLY`**: Contains one row per preprint. Key fields: `Preprint Status`, `DOI`, `Date Selected`, `Team (from Selected)`, `Published on Website`, `Review Count (Published)`, `Graduate Assignee` (Mini-team lead), `AE Assignee Email`.
2.  **`Student Reviewer Inputs`**: Contains one row per potential reviewer found. Key fields: `Preprint Info ONLY` (Link), `Status` (e.g., "Invite"), `Quality Check`, `Date of Quality Check`, `Student Email` (Finder), `Email of Quality Checker`.
3.  **`All Users`**: Master directory of names and emails.

### Destination Tables (Write-Only)
1.  **`AE Payment Tracker`**: Tracks individual AE payouts. Key fields: `Payment ID`, `AE Name`, `AE Email`, `Activity Type`, `Amount`, `Payment Status` (Pending/Earned).
2.  **`Global Team Payment Tracker`**: Tracks team milestones. Key fields: `Payment ID`, `Team Name`, `Milestone Type`, `Amount`, `Payment Status` (Pending/Earned).

---

## 4. Nuances & Known Edge Cases
*   **Dual QC Payments**: The system explicitly pays both the student who *found* the reviewer (Status = "Invite") AND the student who *checked* the reviewer (Quality Check = "Greenlit") $2.00 each for the same reviewer record.
*   **Canonical Lookups**: Do not trust the name fields typed by students in the Reviewer table. The sync script always maps the `Student Email` against the `All Users` table to get the true `AE Name` for grouping on the dashboard.
*   **Idempotency / Payment IDs**: The system relies on string concatenation to create unique Payment IDs (e.g., `AE-ACT-rec12345` or `GT-FND-rec98765`). Do not change these ID generation patterns, or the script will duplicate payments.
*   **Dashboard Visualization**: The Airtable Interface Designer directly queries the destination tables. It relies heavily on filtering the `Payment Status` ("Earned" vs "Pending") and summing the `Amount` column. $0 records must exist to populate the "Pending Activities" views.
