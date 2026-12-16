"""Thin wrappers over the Gmail and Sheets APIs using a stored OAuth refresh token."""
from __future__ import annotations

import os

GMAIL_READ = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_MODIFY = "https://www.googleapis.com/auth/gmail.modify"
SHEETS = "https://www.googleapis.com/auth/spreadsheets"


def credentials_from_env():
    from google.oauth2.credentials import Credentials

    creds = Credentials(
        token=None,
        refresh_token=os.environ["GMAIL_REFRESH_TOKEN"],
        client_id=os.environ["GMAIL_CLIENT_ID"],
        client_secret=os.environ["GMAIL_CLIENT_SECRET"],
        token_uri="https://oauth2.googleapis.com/token",
    )
    from google.auth.transport.requests import Request

    creds.refresh(Request())
    return creds


class Gmail:
    def __init__(self, creds):
        from googleapiclient.discovery import build

        self.svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
        self._labels: dict[str, str] | None = None

    def my_address(self) -> str:
        return self.svc.users().getProfile(userId="me").execute()["emailAddress"].lower()

    def list_thread_ids(self, query: str, limit: int = 2000) -> list[str]:
        """Thread ids for messages matching query, newest activity first, de-duplicated."""
        seen, out, token = set(), [], None
        while len(out) < limit:
            resp = self.svc.users().messages().list(userId="me", q=query, maxResults=500,
                                                    pageToken=token, includeSpamTrash=False).execute()
            for m in resp.get("messages", []):
                if m["threadId"] not in seen:
                    seen.add(m["threadId"])
                    out.append(m["threadId"])
            token = resp.get("nextPageToken")
            if not token:
                break
        return out[:limit]

    def get_thread(self, thread_id: str) -> dict:
        return self.svc.users().threads().get(userId="me", id=thread_id, format="full").execute()

    def get_attachment(self, message_id: str, attachment_id: str) -> str:
        """An attachment's contents, base64url encoded (same scope as reading mail)."""
        return self.svc.users().messages().attachments().get(
            userId="me", messageId=message_id, id=attachment_id).execute().get("data", "")

    # --- optional labelling (needs gmail.modify scope) ---------------------
    def _label_id(self, name: str) -> str:
        if self._labels is None:
            res = self.svc.users().labels().list(userId="me").execute()
            self._labels = {l["name"]: l["id"] for l in res.get("labels", [])}
        if name not in self._labels:
            lab = self.svc.users().labels().create(
                userId="me", body={"name": name, "labelListVisibility": "labelShow",
                                   "messageListVisibility": "show"}).execute()
            self._labels[name] = lab["id"]
        return self._labels[name]

    def set_thread_label(self, thread_id: str, label: str, family: list[str]) -> None:
        """Apply `label`, removing any sibling labels from `family` (e.g. old score buckets)."""
        add = self._label_id(label)
        remove = [self._labels[n] for n in family if n != label and n in (self._labels or {})]
        self.svc.users().threads().modify(userId="me", id=thread_id,
                                          body={"addLabelIds": [add], "removeLabelIds": remove}).execute()


class Sheet:
    """A Google Sheet used as both the visible tracker and private state storage."""

    STATE_TAB = "_tracker_state"
    CHUNK = 40000  # stay under the 50,000-character cell limit

    def __init__(self, creds, sheet_id: str):
        from googleapiclient.discovery import build

        self.id = sheet_id
        self.svc = build("sheets", "v4", credentials=creds, cache_discovery=False).spreadsheets()
        self._tabs: dict[str, int] | None = None

    def _tab_ids(self) -> dict[str, int]:
        if self._tabs is None:
            meta = self.svc.get(spreadsheetId=self.id, fields="sheets.properties").execute()
            self._tabs = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta["sheets"]}
        return self._tabs

    def _ensure_tab(self, title: str, hidden: bool = False) -> None:
        if title in self._tab_ids():
            return
        res = self.svc.batchUpdate(spreadsheetId=self.id, body={"requests": [
            {"addSheet": {"properties": {"title": title, "hidden": hidden}}}]}).execute()
        self._tabs[title] = res["replies"][0]["addSheet"]["properties"]["sheetId"]

    def write_rows(self, tab: str, rows: list[list], hidden: bool = False) -> None:
        self._ensure_tab(tab, hidden)
        self.svc.values().clear(spreadsheetId=self.id, range=f"'{tab}'").execute()
        if rows:
            self.svc.values().update(
                spreadsheetId=self.id, range=f"'{tab}'!A1", valueInputOption="RAW",
                body={"values": [[("" if c is None else c) for c in r] for r in rows]}).execute()

    def format_header(self, tab: str) -> None:
        """Bold, frozen header row. Cosmetic, so failures are ignored."""
        try:
            sid = self._tab_ids()[tab]
            self.svc.batchUpdate(spreadsheetId=self.id, body={"requests": [
                {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1}},
                                           "fields": "gridProperties.frozenRowCount"}},
                {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1},
                                "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                                "fields": "userEnteredFormat.textFormat.bold"}},
            ]}).execute()
        except Exception:  # noqa: BLE001
            pass

    def read_state(self) -> dict | None:
        import json

        if self.STATE_TAB not in self._tab_ids():
            return None
        res = self.svc.values().get(spreadsheetId=self.id, range=f"'{self.STATE_TAB}'!A:A").execute()
        text = "".join(r[0] for r in res.get("values", []) if r)
        return json.loads(text) if text else None

    def write_state(self, text: str) -> None:
        """Overwrite in place, then trim leftovers, so a failed call never leaves the tab empty."""
        chunks = [[text[i:i + self.CHUNK]] for i in range(0, len(text), self.CHUNK)] or [[""]]
        self._ensure_tab(self.STATE_TAB, hidden=True)
        self.svc.values().update(spreadsheetId=self.id, range=f"'{self.STATE_TAB}'!A1",
                                 valueInputOption="RAW", body={"values": chunks}).execute()
        self.svc.values().clear(spreadsheetId=self.id,
                                range=f"'{self.STATE_TAB}'!A{len(chunks) + 1}:A").execute()
