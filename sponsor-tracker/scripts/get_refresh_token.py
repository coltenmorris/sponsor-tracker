"""One-time helper: sign in to the Gmail account you want tracked and print a refresh token.

Usage (on your own computer, not in GitHub):
    pip install google-auth-oauthlib
    python scripts/get_refresh_token.py path/to/client_secret.json [--sheets] [--labels]

--sheets  also allow writing to a Google Sheet (needed only if you set GOOGLE_SHEET_ID)
--labels  allow applying Gmail labels (needed only if apply_gmail_labels: true)

A browser window opens; sign in with the Gmail account to monitor.
Copy the three printed values into your GitHub repo secrets.
"""
import json
import sys

from google_auth_oauthlib.flow import InstalledAppFlow

READ = "https://www.googleapis.com/auth/gmail.readonly"
MODIFY = "https://www.googleapis.com/auth/gmail.modify"
SHEETS = "https://www.googleapis.com/auth/spreadsheets"


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    scopes = [MODIFY if "--labels" in sys.argv else READ]
    if "--sheets" in sys.argv:
        scopes.append(SHEETS)

    flow = InstalledAppFlow.from_client_secrets_file(args[0], scopes=scopes)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    info = json.load(open(args[0]))
    info = info.get("installed") or info.get("web")

    print("\nAdd these as GitHub repository secrets (Settings > Secrets and variables > Actions):\n")
    print(f"GMAIL_CLIENT_ID      = {info['client_id']}")
    print(f"GMAIL_CLIENT_SECRET  = {info['client_secret']}")
    print(f"GMAIL_REFRESH_TOKEN  = {creds.refresh_token}")
    print(f"\nScopes granted: {', '.join(scopes)}")


if __name__ == "__main__":
    main()
