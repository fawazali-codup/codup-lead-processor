import re
import json
import requests
import streamlit as st
import anthropic
from datetime import date, datetime
from google.oauth2 import service_account
from googleapiclient.discovery import build

SHEET_ID = "1ba-6WyYlkttNuzUQHzFj6GgQD8j2_gyyPIN-tE46Bzs"
SHEET_TAB = "Master List"
HUBSPOT_PORTAL_ID = "21169439"
SDR_OWNER_IDS = {"Jawwad": "79357033", "Mohsin": "79357044"}
SDR_ROTATION = ["Jawwad", "Mohsin"]

FORM_FIELDS = ["customer_name", "contact_name", "email", "phone", "website", "date", "notes", "source"]


def today_str():
    return date.today().strftime("%d/%m/%Y")


@st.cache_resource
def get_sheets_service():
    info = {k: v for k, v in st.secrets["gcp_service_account"].items()}
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets"]
    )
    return build("sheets", "v4", credentials=creds)


def next_sdr(svc):
    result = svc.spreadsheets().values().get(
        spreadsheetId=SHEET_ID, range=f"'{SHEET_TAB}'!G2:G"
    ).execute()
    last = None
    for row in result.get("values", []):
        if row and row[0] in SDR_ROTATION:
            last = row[0]
    if last is None:
        return SDR_ROTATION[0]
    return SDR_ROTATION[(SDR_ROTATION.index(last) + 1) % len(SDR_ROTATION)]


def find_or_create_contact(token, lead, sdr):
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if lead.get("email"):
        r = requests.post(
            "https://api.hubapi.com/crm/v3/objects/contacts/search",
            headers=headers,
            json={"filterGroups": [{"filters": [
                {"propertyName": "email", "operator": "EQ", "value": lead["email"]}
            ]}]},
        )
        r.raise_for_status()
        results = r.json().get("results", [])
        if results:
            return results[0]["id"], False

    name_parts = (lead.get("contact_name") or "").split(" ", 1)
    props = {
        "firstname": name_parts[0] if name_parts else "",
        "lastname": name_parts[1] if len(name_parts) > 1 else "",
        "sdr": SDR_OWNER_IDS[sdr],
    }
    for field in ["email", "phone", "website"]:
        if lead.get(field):
            props[field] = lead[field]
    if lead.get("customer_name"):
        props["company"] = lead["customer_name"]

    r = requests.post(
        "https://api.hubapi.com/crm/v3/objects/contacts",
        headers=headers,
        json={"properties": props},
    )
    r.raise_for_status()
    return r.json()["id"], True


def find_existing_row(svc, hubspot_link):
    result = svc.spreadsheets().values().get(
        spreadsheetId=SHEET_ID, range=f"'{SHEET_TAB}'!A1:J"
    ).execute()
    for i, row in enumerate(result.get("values", []), start=1):
        if len(row) > 4 and row[4] == hubspot_link:
            return i
    return None


def append_row(svc, lead, sdr, hubspot_link):
    row = [
        lead.get("date", ""),
        lead.get("customer_name", ""),
        lead.get("contact_name", ""),
        lead.get("website", ""),
        hubspot_link,
        lead.get("source", "hello@ email"),
        sdr,
        "", "", "",                      # H: Calls, I: Emails, J: Voicemail
        "", "",                          # K: Text, L: L-in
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


def process_lead(lead):
    token = st.secrets["HUBSPOT_TOKEN"]
    svc = get_sheets_service()
    sdr = next_sdr(svc)
    contact_id, created = find_or_create_contact(token, lead, sdr)
    hubspot_link = f"https://app.hubspot.com/contacts/{HUBSPOT_PORTAL_ID}/record/0-1/{contact_id}"
    existing_row = find_existing_row(svc, hubspot_link)
    if existing_row:
        return {"duplicate": True, "row": existing_row, "hubspot_link": hubspot_link, "created": created}
    append_row(svc, lead, sdr, hubspot_link)
    return {"duplicate": False, "sdr": sdr, "hubspot_link": hubspot_link, "created": created}


def extract_from_email(email_text):
    client = anthropic.Anthropic(api_key=st.secrets["ANTHROPIC_API_KEY"])
    today = today_str()
    msg = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=1024,
        messages=[{"role": "user", "content": f"""Extract lead information from this email. Return only valid JSON with these exact fields:
{{
  "customer_name": "company or organisation name of the prospect",
  "contact_name": "full name of the sender",
  "email": "sender email address",
  "phone": "phone number or empty string",
  "website": "website domain or empty string",
  "date": "date email was sent in DD/MM/YYYY format, use {today} if not found",
  "notes": "one or two sentence summary of what they want built or done"
}}

Email:
{email_text}"""}],
    )
    raw = msg.content[0].text.strip()
    # Strip markdown code fences if present
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    return json.loads(raw)


def fetch_hubspot_contact(url):
    m = re.search(r"/record/0-1/(\d+)", url)
    if not m:
        return None
    contact_id = m.group(1)
    token = st.secrets["HUBSPOT_TOKEN"]
    r = requests.get(
        f"https://api.hubapi.com/crm/v3/objects/contacts/{contact_id}",
        headers={"Authorization": f"Bearer {token}"},
        params={"properties": "firstname,lastname,email,phone,company,website,createdate"},
    )
    r.raise_for_status()
    p = r.json()["properties"]
    name = f"{p.get('firstname', '')} {p.get('lastname', '')}".strip()
    cd = p.get("createdate", "")
    date_str = datetime.fromisoformat(cd.replace("Z", "+00:00")).strftime("%d/%m/%Y") if cd else today_str()
    return {
        "customer_name": p.get("company", "") or "",
        "contact_name": name,
        "email": p.get("email", "") or "",
        "phone": p.get("phone", "") or "",
        "website": p.get("website", "") or "",
        "date": date_str,
        "notes": "",
        "source": "HubSpot direct",
    }


def init_state(prefix, defaults=None):
    defaults = defaults or {}
    for f in FORM_FIELDS:
        key = f"{prefix}_{f}"
        if defaults:
            st.session_state[key] = defaults.get(f, "" if f != "date" else today_str())
        elif key not in st.session_state:
            st.session_state[key] = "" if f != "date" else today_str()


def show_result(result):
    if result["duplicate"]:
        st.warning(f"Already in sheet (row {result['row']}). HubSpot contact {'created' if result['created'] else 'already existed'}.")
    else:
        st.success(f"✓ Lead processed — assigned to **{result['sdr']}**")
        if result["created"]:
            st.caption("New HubSpot contact created.")
        else:
            st.caption("Existing HubSpot contact reused.")
    st.markdown(f"[Open in HubSpot ↗]({result['hubspot_link']})")


def render_form(prefix):
    col1, col2 = st.columns(2)
    with col1:
        st.text_input("Company / Customer Name", key=f"{prefix}_customer_name")
        st.text_input("Contact Name", key=f"{prefix}_contact_name")
        st.text_input("Email", key=f"{prefix}_email")
    with col2:
        st.text_input("Phone", key=f"{prefix}_phone")
        st.text_input("Website", key=f"{prefix}_website")
        st.text_input("Date (DD/MM/YYYY)", key=f"{prefix}_date")
    st.text_area("Notes", key=f"{prefix}_notes", height=100)

    if st.button("Process Lead", type="primary", use_container_width=True, key=f"{prefix}_submit"):
        lead = {f: st.session_state[f"{prefix}_{f}"] for f in FORM_FIELDS}
        if not any([lead["customer_name"], lead["contact_name"], lead["email"]]):
            st.error("Fill in at least a company name, contact name, or email.")
            return
        with st.spinner("Processing…"):
            try:
                result = process_lead(lead)
                show_result(result)
            except Exception as e:
                st.error(f"Error: {e}")


# ── App ──────────────────────────────────────────────────────────────────────

st.set_page_config(page_title="Codup Lead Processor", page_icon="⚡", layout="centered")
st.title("Codup Lead Processor")

tab_email, tab_hubspot = st.tabs(["📧 From Email", "🔗 From HubSpot URL"])

with tab_email:
    init_state("email")
    st.markdown("Paste the email below, click **Extract**, then review and submit.")
    email_text = st.text_area("Email content", height=200, placeholder="Paste the full email here…", label_visibility="collapsed")

    if st.button("⟳ Extract Lead Info", disabled=not (email_text or "").strip()):
        with st.spinner("Extracting…"):
            try:
                extracted = extract_from_email(email_text)
                extracted.setdefault("source", "hello@ email")
                init_state("email", extracted)
                st.rerun()
            except Exception as e:
                st.error(f"Extraction failed: {e}")

    st.divider()
    render_form("email")

with tab_hubspot:
    init_state("hs")
    st.markdown("Paste a HubSpot contact URL — contact info will be fetched automatically.")
    hs_url = st.text_input("HubSpot URL", placeholder="https://app.hubspot.com/contacts/21169439/record/0-1/…", label_visibility="collapsed")

    if st.button("⟳ Fetch Contact", disabled=not (hs_url or "").strip()):
        with st.spinner("Fetching from HubSpot…"):
            try:
                fetched = fetch_hubspot_contact(hs_url)
                if fetched:
                    init_state("hs", fetched)
                    st.rerun()
                else:
                    st.error("Could not find a contact ID in that URL.")
            except Exception as e:
                st.error(f"HubSpot fetch failed: {e}")

    st.divider()
    render_form("hs")
