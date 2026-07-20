"""
Processes one hello@ lead: round-robins the SDR, finds-or-creates the HubSpot
contact, and appends a row to the Master List sheet.

Usage: py process_lead.py lead.json
lead.json fields: customer_name, contact_name, email, phone, website, notes
"""
import json
import sys
from pathlib import Path

import requests
from google.oauth2 import service_account
from googleapiclient.discovery import build

AUTOMATION_DIR = Path(__file__).parent
SHEET_ID = "1ba-6WyYlkttNuzUQHzFj6GgQD8j2_gyyPIN-tE46Bzs"
SHEET_TAB = "Master List"
HUBSPOT_PORTAL_ID = "21169439"

SDR_OWNER_IDS = {"Jawwad": "79357033", "Mohsin": "79357044"}
SDR_ROTATION = ["Jawwad", "Mohsin"]


def load_env():
    env = {}
    for line in (AUTOMATION_DIR / ".env").read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def sheets_service():
    creds = service_account.Credentials.from_service_account_file(
        str(AUTOMATION_DIR / "gcp-service-account.json"),
        scopes=["https://www.googleapis.com/auth/spreadsheets"],
    )
    return build("sheets", "v4", credentials=creds)


def next_sdr(svc):
    result = svc.spreadsheets().values().get(
        spreadsheetId=SHEET_ID, range=f"'{SHEET_TAB}'!G2:G"
    ).execute()
    rows = result.get("values", [])
    last_rotation_sdr = None
    for row in rows:
        if row and row[0] in SDR_ROTATION:
            last_rotation_sdr = row[0]
    if last_rotation_sdr is None:
        return SDR_ROTATION[0]
    idx = SDR_ROTATION.index(last_rotation_sdr)
    return SDR_ROTATION[(idx + 1) % len(SDR_ROTATION)]


def find_or_create_contact(token, lead, sdr):
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    if lead.get("email"):
        search_body = {
            "filterGroups": [{"filters": [
                {"propertyName": "email", "operator": "EQ", "value": lead["email"]}
            ]}]
        }
        r = requests.post(
            "https://api.hubapi.com/crm/v3/objects/contacts/search",
            headers=headers, json=search_body,
        )
        r.raise_for_status()
        results = r.json().get("results", [])
        if results:
            return results[0]["id"], False

    name_parts = (lead.get("contact_name") or "").split(" ", 1)
    firstname = name_parts[0] if name_parts else ""
    lastname = name_parts[1] if len(name_parts) > 1 else ""

    properties = {
        "firstname": firstname,
        "lastname": lastname,
        "sdr": SDR_OWNER_IDS[sdr],
    }
    if lead.get("email"):
        properties["email"] = lead["email"]
    if lead.get("phone"):
        properties["phone"] = lead["phone"]
    if lead.get("customer_name"):
        properties["company"] = lead["customer_name"]
    if lead.get("website"):
        properties["website"] = lead["website"]

    r = requests.post(
        "https://api.hubapi.com/crm/v3/objects/contacts",
        headers=headers, json={"properties": properties},
    )
    r.raise_for_status()
    return r.json()["id"], True


def find_existing_row(svc, hubspot_link):
    result = svc.spreadsheets().values().get(
        spreadsheetId=SHEET_ID, range=f"'{SHEET_TAB}'!A1:J"
    ).execute()
    rows = result.get("values", [])
    for i, row in enumerate(rows, start=1):
        if len(row) > 4 and row[4] == hubspot_link:
            return i, row
    return None, None


def append_row(svc, lead, sdr, hubspot_link):
    row = [
        lead.get("date", ""),            # A: Date (email received date)
        lead.get("customer_name", ""),   # B: Customer Name
        lead.get("contact_name", ""),    # C: Contact Name
        lead.get("website", ""),         # D: Website
        hubspot_link,                    # E: HubSpot Link
        lead.get("source", "hello@ email"),  # F: Source
        sdr,                             # G: SDR
        "",                              # H: Calls
        "",                              # I: Emails (personal/Zoe)
        "",                              # J: Voicemail
        "",                              # K: Text
        "",                              # L: L-in
        "",                              # M: Collaterals
        lead.get("notes", ""),           # N: Notes
        "",                              # O: SDR Notes
    ]
    svc.spreadsheets().values().append(
        spreadsheetId=SHEET_ID,
        range=f"'{SHEET_TAB}'!A2:O",
        valueInputOption="RAW",
        insertDataOption="INSERT_ROWS",
        body={"values": [row]},
    ).execute()


def main():
    lead = json.loads(Path(sys.argv[1]).read_text())
    env = load_env()
    svc = sheets_service()

    sdr = next_sdr(svc)
    contact_id, created = find_or_create_contact(env["HUBSPOT_TOKEN"], lead, sdr)
    hubspot_link = f"https://app.hubspot.com/contacts/{HUBSPOT_PORTAL_ID}/record/0-1/{contact_id}"

    existing_row_num, existing_row = find_existing_row(svc, hubspot_link)
    if existing_row is not None:
        print(json.dumps({
            "skipped_duplicate_row": True,
            "existing_row_number": existing_row_num,
            "existing_row": existing_row,
            "hubspot_contact_id": contact_id,
            "hubspot_contact_created": created,
            "hubspot_link": hubspot_link,
        }, indent=2))
        return

    append_row(svc, lead, sdr, hubspot_link)

    print(json.dumps({
        "skipped_duplicate_row": False,
        "sdr_assigned": sdr,
        "hubspot_contact_id": contact_id,
        "hubspot_contact_created": created,
        "hubspot_link": hubspot_link,
    }, indent=2))


if __name__ == "__main__":
    main()
