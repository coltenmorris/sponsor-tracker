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


def write_sheet(creds, sheet_id: str, tab: str, rows: list[list]) -> None:
    from googleapiclient.discovery import build

    svc = build("sheets", "v4", credentials=creds, cache_discovery=False)
    meta = svc.spreadsheets().get(spreadsheetId=sheet_id).execute()
    if tab not in [s["properties"]["title"] for s in meta["sheets"]]:
        svc.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={
            "requests": [{"addSheet": {"properties": {"title": tab}}}]}).execute()
    svc.spreadsheets().values().clear(spreadsheetId=sheet_id, range=f"'{tab}'").execute()
    svc.spreadsheets().values().update(
        spreadsheetId=sheet_id, range=f"'{tab}'!A1", valueInputOption="RAW",
        body={"values": [[("" if c is None else c) for c in r] for r in rows]}).execute()
