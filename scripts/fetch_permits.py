import csv
import io
import os
import re
import time
import urllib.error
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
FEED_URLS = os.environ.get("PERMIT_CSV_URLS", "").strip()
DATA_FILE = "data/leads.csv"
MANUAL_FILE = "data/manual_leads.csv"
STEP_SUMMARY_FILE = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
PRUNE_EXISTING = os.environ.get("PRUNE_EXISTING", "true").strip().lower() in ("1", "true", "yes")
DROP_SAMPLE_ROWS = os.environ.get("DROP_SAMPLE_ROWS", "true").strip().lower() in ("1", "true", "yes")

POINT_RE = re.compile(r"^\s*POINT\s*\(", re.IGNORECASE)
AZ_ZIP_RE = re.compile(r"\b(85\d{3}|86\d{3})\b")
ID_PREFIX_RE = re.compile(r"^(?:PRM|MESA|CITY|TMPE|PHX)-", re.IGNORECASE)
STANDALONE_FA_RE = re.compile(r"^\s*FA\s*$", re.IGNORECASE)

SKIP_KEYWORDS = (
    "solar panel", "maintenence", "maintenance", "roof replacement",
    "rooftop unit", "direct replacement", "ses replacement", "400a ses",
    "storage racks", "supply rack", "city of mesa", "multifamily",
    "apartment", "apartments", "electrical", "panel upgrade", "demolition",
    "demo only", "fire alarm", "fire suppression", "hood fire", "backflow",
    "gas line", "power shutdown", "temp power", "temporary power",
    "construction trailer", "paving", "washer", "dryer",
    "duplicate certificate", "funeral", "uninstall", "playground",
    "shade structure", "park renovation", "parking lot", "rail expansion",
    "ammo testing", "propane tank", "water line", "cul de sac",
    "warmer combo", "install fp", "data center",
    "cell tower", "antenna", "facp", "sprinkler monitoring",
    "annual facility permit", "tmo -", "ahu",
)

PLACEHOLDER_SCOPES = {"", "n/a", "na", "none", "tbd", "null"}


def map_stage(raw_status, cofo_date=""):
    if cofo_date:
        return "Final / C of O"
    s = (raw_status or "").lower()
    if any(k in s for k in ("final", "complete", "c of o", "certificate of occupancy", "closed")):
        return "Final / C of O"
    if any(k in s for k in ("issued", "active", "approved", "inspection")):
        return "Active Permit"
    return "In Review"


def classify_lead_type(desc_lower):
    if any(w in desc_lower for w in ("tenant improvement", "buildout", "finish out", "interior")) or re.search(
        r"\bti\b", desc_lower
    ):
        return "Tenant Improvement"
    if any(w in desc_lower for w in ("new", "shell", "ground up")):
        return "New Construction"
    return "Commercial Permit"


def clean_az_zip(z):
    m = AZ_ZIP_RE.search(str(z or ""))
    return m.group(1) if m else ""


def clean_unit(u):
    s = str(u or "").strip().rstrip("+")
    if s.endswith(".0"):
        s = s[:-2]
    return s


def clean_biz_name(name):
    s = re.sub(r"\*+", "", str(name or "")).strip()
    return re.sub(r"\s+", " ", s)


def slug_code(label):
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", (label or "").upper())
    return cleaned[:4] or "CITY"


def canonical_key(lead_id, address="", permit_id=""):
    raw_id = ID_PREFIX_RE.sub("", (lead_id or "").strip()).upper()
    if raw_id:
        return f"ID:{raw_id}"
    norm_addr = re.sub(r"\s+", " ", (address or "").strip().lower())
    return f"ADDR:{norm_addr}|PID:{(permit_id or '').strip().upper()}"


def is_noise_text(text, biz_name=""):
    if STANDALONE_FA_RE.match(biz_name or ""):
        return True
    if DROP_SAMPLE_ROWS and (biz_name or "").strip().lower().startswith("sample "):
        return True
    t = (text or "").lower()
    return any(k in t for k in SKIP_KEYWORDS)


def fetch_csv_text(url, retries=3, backoff=2):
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AZ-B2B-Pulse/1.4"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read().decode("utf-8-sig", errors="replace")
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            last_err = err
            if attempt < retries:
                time.sleep(backoff * attempt)
    raise last_err


def load_csv_rows(path):
    rows = {}
    if not os.path.exists(path):
        return rows
    with open(path, mode="r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            lead_id = (row.get("id") or "").strip()
            if not lead_id:
                continue
            cleaned = {h: (row.get(h) or "").strip() for h in CSV_HEADERS}
            cleaned["zip"] = clean_az_zip(cleaned.get("zip", ""))
            cleaned["business_name"] = clean_biz_name(cleaned.get("business_name", ""))
            key = canonical_key(lead_id, cleaned.get("address", ""), cleaned.get("entity_or_permit_id", ""))
            if key not in rows or (rows[key]["id"].startswith("PRM-") and not lead_id.startswith("PRM-")):
                rows[key] = cleaned
    return rows


def parse_feeds():
    feeds = []
    raw_lines = [line.strip() for line in FEED_URLS.splitlines() if line.strip()]
    if not raw_lines and FEED_URL:
        raw_lines = [f"MESA|Mesa|{FEED_URL}"]

    for line in raw_lines:
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 3:
            code, city, url = slug_code(parts[0]), parts[1], "|".join(parts[2:])
        elif len(parts) == 2:
            city, url = parts[0], parts[1]
            code = slug_code(city)
        else:
            code, city, url = "MESA", "Mesa", parts[0]
        feeds.append((code, city, url))
    return feeds


def write_step_summary(lines):
    if not STEP_SUMMARY_FILE:
        return
    try:
        with open(STEP_SUMMARY_FILE, mode="a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError as err:
        print(f"Warning: could not write GITHUB_STEP_SUMMARY: {err}")


def main():
    feeds = parse_feeds()
    existing = load_csv_rows(DATA_FILE)
    manual_rows = load_csv_rows(MANUAL_FILE)

    for key, mrow in manual_rows.items():
        if key not in existing:
            existing[key] = mrow

    pruned = 0
    if PRUNE_EXISTING and existing:
        kept = {}
        for key, row in existing.items():
            lead_id = row.get("id", "")
            biz_name = row.get("business_name", "")
            if lead_id.startswith(("PRM-TEST-", "ACC-L", "MAN-")):
                kept[key] = row
                continue
            combined = f"{biz_name} {row.get('notes', '')} {row.get('address', '')}"
            if POINT_RE.match(row.get("address", "")) or is_noise_text(combined, biz_name):
                pruned += 1
                continue
            kept[key] = row
        existing = kept

    added, updated, skipped = 0, 0, 0
    schema_warnings = []

    if not feeds:
        print("No PERMIT_CSV_URL or PERMIT_CSV_URLS set. Skipping remote fetch.")
    else:
        for code, default_city, url in feeds:
            text = fetch_csv_text(url)
            reader = csv.DictReader(io.StringIO(text))
            header_set = {str(c).lower().strip() for c in (reader.fieldnames or []) if c}
            expected_cols = {"permit_number", "property_address", "permit_type"}
            missing_cols = sorted(expected_cols - header_set)
            if missing_cols and code == "MESA":
                msg = f"{default_city} feed missing expected columns: {', '.join(missing_cols)}"
                schema_warnings.append(msg)
                print(f"Warning: {msg}")

            for raw in reader:
                normalized = {
                    str(k).lower().strip(): ("" if v is None else str(v).strip())
                    for k, v in raw.items() if k
                }

                def pick(*candidates):
                    for c in candidates:
                        val = normalized.get(c.lower(), "")
                        if val:
                            return val
                    return ""

                permit_type = pick("permit_type").upper()
                is_new_res = pick("new_residential_permit").upper()
                if permit_type == "RES" or is_new_res == "Y":
                    skipped += 1
                    continue

                permit_id = pick("permit_number", "permit_no", "permitnum", "permit_id", "record_id")
                if not permit_id:
                    skipped += 1
                    continue

                address = pick("property_address", "address", "street_address", "site_address", "full_address")
                if not address or POINT_RE.match(address):
                    skipped += 1
                    continue

                unit = clean_unit(pick("unit_num"))
                if unit:
                    has_unit = re.search(
                        rf"(?:\b(?:ste|suite|unit|#)\s*{re.escape(unit)}\b|\s+{re.escape(unit)}\+?$)",
                        address,
                        re.I,
                    )
                    if not has_unit:
                        address = f"{address} Ste {unit}"

                lead_id = f"{code}-{permit_id}"
                key = canonical_key(lead_id, address, permit_id)
                raw_city = pick("city", "municipality")
                city = raw_city.title() if raw_city else default_city
                zip_code = clean_az_zip(pick("zip", "zip_code", "postal_code"))
                contractor = pick("contractor_name", "contractor", "applicant", "gc_name", "developer")
                phone = pick("contractor_phone", "phone", "contact_phone")
                raw_date = pick("issued_date", "opened_date", "applied_date", "filing_date")[:10]
                cofo_date = pick("cofo_date")[:10]
                raw_status = pick("status", "permit_status", "stage")
                type_of_work = pick("type_of_work")
                notes_scope = pick("description_of_work", "short_notes", "description", "work_description", "scope")
                raw_biz = clean_biz_name(pick("business_name", "application_name", "tenant", "dba", "project_name"))

                if notes_scope.lower() in PLACEHOLDER_SCOPES and not contractor and not raw_biz:
                    skipped += 1
                    continue

                if is_noise_text(f"{raw_biz} {notes_scope} {type_of_work}", raw_biz):
                    skipped += 1
                    continue

                stage = map_stage(raw_status, cofo_date)
                desc_lower = f"{notes_scope} {type_of_work}".lower()
                lead_type = classify_lead_type(desc_lower)
                fiber = (
                    "No Fiber — Buildout Survey"
                    if any(w in desc_lower for w in ("new", "shell", "ground"))
                    else "Pending Construction"
                )
                biz_name = raw_biz if raw_biz and not POINT_RE.match(raw_biz) else f"TBD Commercial Tenant ({address})"

                if key in existing:
                    row = existing[key]
                    row["id"] = lead_id
                    row["business_name"] = biz_name
                    row["lead_type"] = lead_type
                    if stage:
                        row["permit_stage"] = stage
                    if raw_date and not row.get("filing_or_permit_date"):
                        row["filing_or_permit_date"] = raw_date
                    if address:
                        row["address"] = address
                    if raw_city and row.get("city") == default_city:
                        row["city"] = city
                    if zip_code:
                        row["zip"] = zip_code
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
                        "lead_type": lead_type,
                        "address": address,
                        "city": city,
                        "zip": zip_code,
                        "is_storefront": "Yes",
                        "source": f"City of {default_city} Permits",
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
                    existing[key] = new_row
                    added += 1

    ordered_rows = sorted(
        existing.values(),
        key=lambda r: (r.get("filing_or_permit_date", ""), r.get("id", "")),
        reverse=True,
    )

    os.makedirs("data", exist_ok=True)
    with open(DATA_FILE, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADERS)
        writer.writeheader()
        for row in ordered_rows:
            writer.writerow({h: row.get(h, "") for h in CSV_HEADERS})

    summary_msg = (
        f"Done: {added} added, {updated} updated, {skipped} skipped, "
        f"{pruned} pruned. Total rows: {len(ordered_rows)}"
    )
    print(summary_msg)

    summary_lines = [
        "### AZ B2B Pulse Permit Refresh",
        "",
        "| Metric | Count |",
        "| --- | ---: |",
        f"| Feeds Processed | {len(feeds)} |",
        f"| Added | {added} |",
        f"| Updated | {updated} |",
        f"| Skipped | {skipped} |",
        f"| Pruned | {pruned} |",
        f"| Total Leads | {len(ordered_rows)} |",
    ]
    for warn in schema_warnings:
        summary_lines.extend(["", f"> **Schema Warning:** {warn}"])
    write_step_summary(summary_lines)


if __name__ == "__main__":
    main()
