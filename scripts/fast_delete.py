
import os
import requests
import time
from concurrent.futures import ThreadPoolExecutor
from dotenv import load_dotenv

load_dotenv()

AIRTABLE_API_KEY = os.getenv("AIRTABLE_API_KEY")
AIRTABLE_BASE_ID = os.getenv("AIRTABLE_BASE_ID")
HEADERS = {
    "Authorization": f"Bearer {AIRTABLE_API_KEY}",
    "Content-Type": "application/json"
}
BASE_URL = f"https://api.airtable.com/v0/{AIRTABLE_BASE_ID}"

def fetch_ids(table_name):
    print(f"Fetching IDs from {table_name}...")
    ids = []
    offset = None
    while True:
        params = {"fields": [], "pageSize": 100} # Empty fields list to get just ID (and createdTime)
        if offset: params["offset"] = offset
        try:
            resp = requests.get(f"{BASE_URL}/{requests.utils.quote(table_name)}", headers=HEADERS, params=params)
            resp.raise_for_status()
            data = resp.json()
            ids.extend([r["id"] for r in data.get("records", [])])
            offset = data.get("offset")
            if not offset: break
            time.sleep(0.1)
        except Exception as e:
            print(f"Error fetching: {e}")
            break
    print(f"Found {len(ids)} records.")
    return ids

def delete_batch(table_name, batch_ids):
    params = [("records[]", rid) for rid in batch_ids]
    try:
        resp = requests.delete(f"{BASE_URL}/{requests.utils.quote(table_name)}", headers=HEADERS, params=params)
        resp.raise_for_status()
        return len(batch_ids)
    except Exception as e:
        print(f"Delete failed: {e}")
        return 0

def clean_table(table_name):
    ids = fetch_ids(table_name)
    if not ids:
        return

    print(f"Deleting {len(ids)} records from {table_name} in parallel...")
    batches = [ids[i:i+10] for i in range(0, len(ids), 10)]
    
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = [executor.submit(delete_batch, table_name, b) for b in batches]
        completed = 0
        for f in futures:
            completed += f.result()
            if completed % 1000 == 0:
                print(f"Deleted {completed}/{len(ids)}...")
    print(f"Finished {table_name}.")

if __name__ == "__main__":
    clean_table("AE Payment Tracker")
    clean_table("Global Team Payment Tracker")
