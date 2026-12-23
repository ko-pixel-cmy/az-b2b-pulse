import csv
import io
import os
import re
import urllib.request

CSV_HEADERS = [
    "id", "business_name", "dba_or_trade_name", "lead_type", "address", "city", "zip",
    "is_storefront", "source", "filing_or_permit_date", "entity_or_permit_id", "permit_stage",
    "target_open_date", "gc_or_developer", "owner_or_contact", "phone", "fiber_status",
    "current_provider", "contract_end_date", "buyout_eligible", "assigned_rep",
    "call_attempted", "door_knocked", "lead_worked", "site_survey_submitted",
    "bridge_5g_coax_pitched", "notes",
]

PRESERVED_FIELDS = [
    "assigned_rep", "call_attempted", "door_knocked", "lead_worked",
    "site_survey_submitted", "bridge_5g_coax_pitched", "current_provider",
    "contract_end_date", "buyout_eligible", "notes",
]

FEED_URL = os.environ.get("PERMIT_CSV_URL", "").strip()
DATA_FILE = "data/leads.csv"

POINT_RE = re.compile(r"^\s*POINT\s*\(", re.IGNORECASE)

SKIP_KEYWORDS = (
    "solar panel", "roof replacement", "ses replacement",
    "storage racks", "city of mesa", "multifamily",
    "electrical", "panel upgrade", "demolition",
)


def map_stage(raw_status, cofo_date=""):
    if cofo_date:
        return "Final / C of O"
    s = (raw_status or "").lower()
    if any(k in s for k in ("final", "complete", "c of o", "certificate of occupancy", "closed")):
        return "Final / C of O"
    if any(k in s for k in ("issued", "active", "approved", "inspection")):
        return "Active Permit"
    return "In Review"


def clean_zip(z):
    m = re.search(r"\b(\d{5})\b", str(z or ""))
    return m.group(1) if m else ""


def clean_unit(u):
    s = str(u or "").strip()
    if s.endswith(".0"):
        s = s[:-2]
    return s


def load_existing():
    existing = {}
    if not os.path.exists(DATA_FILE):
        return existing
    with open(DATA_FILE, mode="r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            lead_id = (row.get("id") or "").strip()
            if lead_id:
                existing[lead_id] = {h: (row.get(h) or "").strip() for h in CSV_HEADERS}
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
    added, updated, skipped = 0, 0, 0

    for raw in reader:
        normalized = {str(k).lower().strip(): ("" if v is None else str(v).strip()) for k, v in raw.items() if k}

        def pick(*candidates):
            for c in candidates:
                val = normalized.get(c.lower(), "")
                if val:
                    return val
            return ""

        # Skip residential permits using Mesa's permit_type field
        permit_type = pick("permit_type").upper()
        is_new_res = pick("new_residential_permit").upper()
        if permit_type == "RES" or is_new_res == "Y":
            skipped += 1
            continue

        permit_id = pick("permit_number", "permit_no", "permitnum", "permit_id", "record_id")
        if not permit_id:
            skipped += 1
            continue

        # Grab real street address first (NOT 'location', which holds POINT coords)
        address = pick("property_address", "address", "street_address", "site_address", "full_address")
        if not address or POINT_RE.match(address):
            skipped += 1
            continue

        unit = clean_unit(pick("unit_num"))
        if unit:
            address = f"{address} Ste {unit}"

        lead_id = f"PRM-{permit_id}"
        city = (pick("city", "municipality") or "Mesa").title()
        zip_code = clean_zip(pick("zip", "zip_code", "postal_code"))
        contractor = pick("contractor_name", "contractor", "applicant", "gc_name", "developer")
        phone = pick("contractor_phone", "phone", "contact_phone")
        raw_date = pick("issued_date", "opened_date", "applied_date", "filing_date")[:10]
        cofo_date = pick("cofo_date")[:10]
        raw_status = pick("status", "permit_status", "stage")
        notes_scope = pick("description_of_work", "short_notes", "description", "work_description", "scope")
        raw_biz = pick("business_name", "application_name", "tenant", "dba", "project_name")

        # Skip non-door-knock maintenance, utility, municipal, and multifamily entries
        check_text = f"{raw_biz} {notes_scope}".lower()
        if any(k in check_text for k in SKIP_KEYWORDS):
            skipped += 1
            continue

        stage = map_stage(raw_status, cofo_date)
        desc_lower = f"{notes_scope} {pick('type_of_work')}".lower()
        fiber = "No Fiber — Buildout Survey" if any(w in desc_lower for w in ("new", "shell", "ground")) else "Pending Construction"
        biz_name = raw_biz if raw_biz and not POINT_RE.match(raw_biz) else f"TBD Commercial Tenant ({address})"

        if lead_id in existing:
            row = existing[lead_id]
            if stage:
                row["permit_stage"] = stage
            if raw_date and not row.get("filing_or_permit_date"):
                row["filing_or_permit_date"] = raw_date
            if address and not row.get("address"):
                row["address"] = address
            if contractor and not row.get("gc_or_developer"):
                row["gc_or_developer"] = contractor
            if phone and not row.get("phone"):
                row["phone"] = phone
            updated += 1
        else:
            new_row = {
                "id": lead_id,
                "business_name": biz_name,
                "dba_or_trade_name": "",
                "lead_type": "New Construction / TI",
                "address": address,
                "city": city,
                "zip": zip_code,
                "is_storefront": "Yes",
                "source": "City of Mesa Permits",
                "filing_or_permit_date": raw_date,
                "entity_or_permit_id": permit_id,
                "permit_stage": stage,
                "target_open_date": cofo_date,
                "gc_or_developer": contractor,
                "owner_or_contact": pick("applicant"),
                "phone": phone,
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
            for field in PRESERVED_FIELDS:
                new_row.setdefault(field, "")
            existing[lead_id] = new_row
            added += 1

    os.makedirs("data", exist_ok=True)
    with open(DATA_FILE, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADERS)
        writer.writeheader()
        for row in existing.values():
            writer.writerow({h: row.get(h, "") for h in CSV_HEADERS})

    print(f"Done: {added} added, {updated} updated, {skipped} skipped. Total rows: {len(existing)}")


if __name__ == "__main__":
    main()
