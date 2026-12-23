import csv
import io
import os
import re
import urllib.request

CSV_HEADERS = [
    "id","business_name","dba_or_trade_name","lead_type","address","city","zip","is_storefront",
    "source","filing_or_permit_date","entity_or_permit_id","permit_stage","target_open_date",
    "gc_or_developer","owner_or_contact","phone","fiber_status","current_provider",
    "contract_end_date","buyout_eligible","assigned_rep","call_attempted","door_knocked",
    "lead_worked","site_survey_submitted","bridge_5g_coax_pitched","notes"
]

FEED_URL = os.environ.get("PERMIT_CSV_URL", "").strip()
DATA_FILE = "data/leads.csv"

RESIDENTIAL_NOISE = (
    "single family", "sfr", "pool", "spa", "solar", "photovoltaic",
    "roof", "patio", "fence", "wall", "garage", "casita", "shed", "res remodel"
)

def map_stage(raw_status):
    s = (raw_status or "").lower()
    if any(k in s for k in ("final", "complete", "issued c of o", "certificate of occupancy", "closed")):
        return "Final / C of O"
    if any(k in s for k in ("issued", "active", "approved", "inspection")):
        return "Active Permit"
    return "In Review"

def clean_zip(z):
    m = re.search(r"\b(\d{5})\b", str(z or ""))
    return m.group(1) if m else ""

def load_existing():
    existing = {}
    if not os.path.exists(DATA_FILE):
        return existing
    with open(DATA_FILE, mode="r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if row.get("id"):
                existing[row["id"]] = row
    return existing

def main():
    if not FEED_URL:
        print("No PERMIT_CSV_URL set. Skipping fetch.")
        return

    req = urllib.request.Request(FEED_URL, headers={"User-Agent": "AZ-B2B-Pulse/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        text = resp.read().decode("utf-8-sig", errors="replace")

    existing = load_existing()
    reader = csv.DictReader(io.StringIO(text))
    added, updated = 0, 0

    for raw in reader:
        desc = " ".join([
            str(raw.get(k, "")) for k in raw.keys()
            if any(w in k.lower() for w in ("desc", "scope", "type", "class", "work", "permit_type"))
        ]).lower()

        if any(noise in desc for noise in RESIDENTIAL_NOISE) and "commercial" not in desc and "tenant" not in desc:
            continue

        def pick(*candidates):
            for c in candidates:
                for k, v in raw.items():
                    if k.lower().strip() == c.lower() and v:
                        return str(v).strip()
            return ""

        permit_id = pick("permit_number", "permit_no", "permitnum", "permit_id", "record_id", "case_number")
        if not permit_id:
            continue

        lead_id = f"PRM-{permit_id}"
        raw_addr = pick("address", "street_address", "site_address", "location", "full_address")
        # Strip WKT POINT strings like "POINT (-111.835 33.404)"
        is_coords = bool(re.match(r"^\s*POINT\s*\(", raw_addr, re.I))
        address = "" if is_coords else raw_addr

        city = (pick("city", "municipality") or "Mesa").title()
        zip_code = clean_zip(pick("zip", "zip_code", "postal_code"))
        applicant = pick("contractor", "applicant", "company", "gc_name", "developer")
        raw_date = pick("issue_date", "issued_date", "applied_date", "filing_date", "date")[:10]
        raw_status = pick("status", "permit_status", "stage")
        notes_scope = pick("description", "work_description", "scope", "project_name")

        stage = map_stage(raw_status)
        fiber = "No Fiber — Buildout Survey" if any(w in desc for w in ("new", "shell", "ground")) else "Pending Construction"

        biz_name = pick("business_name", "tenant", "dba", "project_name")
        if not biz_name:
            if not address:
                continue  # Skip coordinate-only / nameless rows
            biz_name = f"TBD Commercial Tenant ({address})"

        if is_coords and raw_addr:
            notes_scope = f"{notes_scope} | Coords: {raw_addr}".strip(" |")

        if lead_id in existing:
            if stage:
                existing[lead_id]["permit_stage"] = stage
            if address and not existing[lead_id].get("address"):
                existing[lead_id]["address"] = address
            updated += 1
        else:
            existing[lead_id] = {
                "id": lead_id,
                "business_name": biz_name,
                "dba_or_trade_name": "",
                "lead_type": "New Construction / TI",
                "address": address,
                "city": city.title(),
                "zip": zip_code,
                "is_storefront": "Yes",
                "source": "City Permit Feed",
                "filing_or_permit_date": raw_date,
                "entity_or_permit_id": permit_id,
                "permit_stage": stage,
                "target_open_date": "",
                "gc_or_developer": applicant,
                "owner_or_contact": "",
                "phone": pick("phone", "contact_phone"),
                "fiber_status": fiber,
                "current_provider": "Unknown/New",
                "contract_end_date": "",
                "buyout_eligible": "No",
                "assigned_rep": "Unassigned",
                "call_attempted": "No",
                "door_knocked": "No",
                "lead_worked": "No",
                "site_survey_submitted": "No",
                "bridge_5g_coax_pitched": "No",
                "notes": notes_scope[:240],
            }
            added += 1

    os.makedirs("data", exist_ok=True)
    with open(DATA_FILE, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADERS)
        writer.writeheader()
        for row in existing.values():
            writer.writerow({h: row.get(h, "") for h in CSV_HEADERS})

    print(f"Done: {added} added, {updated} updated. Total rows: {len(existing)}")

if __name__ == "__main__":
    main()
