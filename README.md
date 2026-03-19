# RRID Payout Sync

Automates payment attribution for Academic Editors (AEs) and Global Teams working on the RRID preprint peer review platform.

This automation suite replaces manual tracking with Python scripts that calculate payments based on real-time Airtable data and cross-references it with PubPub publication data.

## 📁 Folder Structure & Documentation on Where Things Are

```
rrid-payout-sync/
├── payment_sync_automations.py   # Main payment sync script (The Core Ledger)
├── pubpub_publication_sync.py    # Syncs PubPub publication data → Airtable (The Trigger)
├── llm_context.md                # Comprehensive system manual & edge cases
├── requirements.txt              # Python dependencies
├── .env                          # API keys (never commit)
├── .env.example                  # Template for .env
├── scripts/
│   ├── fast_delete.py            # Wipes AE + Global payment tables (use before full rebuild)
│   └── setup_payment_tables.py   # One-time schema setup for payment tables
├── logs/                         # Auto-generated sync logs
└── output/                       # Auto-generated output CSVs
```

## 🚀 Setup

1. **Install dependencies:**
    ```bash
    pip install -r requirements.txt
    ```
2. **Setup environment variables:**
    ```bash
    cp .env.example .env
    ```
    *Fill in `AIRTABLE_API_KEY`, `AIRTABLE_BASE_ID`, and `PUBPUB_AUTH_TOKEN` in the `.env` file.*

## ⚙️ Running the Sync (Steps)

**Full rebuild (wipe + repopulate):**
Use this when you need a completely clean slate (e.g., after fixing bugs in historical data).
```bash
python3 scripts/fast_delete.py
python3 pubpub_publication_sync.py --live
python3 payment_sync_automations.py --live
```

**Incremental update (idempotent — safe to run anytime):**
This is the standard way to run the script. It updates existing records and adds new ones.
```bash
python3 pubpub_publication_sync.py --live
python3 payment_sync_automations.py --live
```

**Dry run (no writes, just preview):**
```bash
python3 payment_sync_automations.py
```

## 🧠 Business Logic

### Model A: UC Berkeley (UCB) AE Model
Payments to individual Associate Editors (AEs).
*   **Immediate Payments (Earned instantly when logged):**
    *   **$25.50**: When a preprint is "Selected & Activated" (has at least 1 proposed/greenlit reviewer).
    *   **$2.00**: For every "Greenlit QC" (payable to the Finder) AND another **$2.00** payable to the Checker.
*   **Conditional Payments (Earned ONLY when preprint is published with ≥2 reviews):**
    *   **$48.00**: For a Solo Lead AE.
    *   **$96.00**: For a Lead AE + Mini-Team.
    *   *Note: If selected but not yet published with ≥2 reviews, these records are generated as **$0.00 (Pending)**.*

### Model B: Global / Non-UCB Team Model
Milestone-based flat payments to geographic teams. These are strictly conditional — teams earn $0 until the preprint is published on the website with ≥2 reviews.
*   **$100.00**: Team Pitched a Preprint.
*   **$50.00**: Team Found Reviewers.
*   **$50.00**: Team QC'd Reviewers (Quality Check).

*Global payments are attributed to the **Manager AE** of the team, not the preprint's AE.*

## 🗄️ Data Sources (Airtable)

| Table | Used For |
|---|---|
| `_payout test Preprint only` | Preprint status, publication data (`Published on Website`, `Review Count (Published)`) |
| `Student Reviewer Inputs` | Reviewer activity, QC status, Student Finder/Checker emails |
| `All Users` | AE/student lookup, canonical name mapping, team assignments |
| `AE Payment Tracker` | Destination — per-AE payout records |
| `Global Team Payment Tracker` | Destination — per-team milestone payout records |

## 📝 Recent Code Changes to Key Files

Recent updates to standardise and fix the payout data integrity:

*   **`payment_sync_automations.py`**:
    *   **[Bugfix] Preprint Title Formatting:** Fixed a bug where preprint titles were being displayed incorrectly (as single characters) in payment records. Extracted and formatted titles cleanly.
    *   **Logic Refinement:** Improved date filtering logic and DOI extraction regex to ensure accurate captures especially for end-of-month and batch runs.
    *   **Robustness:** Handled edge cases regarding manual user deletions in the `All Users` table to prevent script crashes and guarantee accurate payout mappings.
*   **`pubpub_publication_sync.py`**:
    *   Ensured reliable triggers for moving condition pavements from `$0 (Pending)` to `Earned` via correct threshold calculations (≥2 published reviews detection).
