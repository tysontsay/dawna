"""One-time Google sign-in for the direct Calendar API path.

Run this once per machine, by hand:

    .venv\\Scripts\\python.exe scripts\\google_calendar_auth.py

It opens a browser, asks you to grant READ-ONLY access to your calendar, and
writes the resulting token to token.json in the repo root (gitignored, along
with credentials.json).

**This is deliberately a separate script and not part of the assistant.** The
OAuth flow opens a browser and blocks until a human clicks something. Inside
the voice loop that would be indistinguishable from a hang, so
google_calendar.py only ever *loads* a token - obtaining one happens here.

Before running, credentials.json must exist in the repo root:
  1. Google Cloud console -> create a project, enable the Google Calendar API
  2. OAuth consent screen -> External, add your own address as a test user
  3. **Publish the app.** While it sits in "Testing", Google expires the
     refresh token after 7 days, so Dawna would quietly stop reading the
     calendar every week. Publishing an unverified app is fine for personal
     use - you click through a "Google hasn't verified this app" warning once.
  4. Credentials -> Create OAuth client ID -> **Desktop app** (not Web: the
     flow below uses a localhost redirect, which Web clients reject)
  5. Download the JSON, rename it to credentials.json, put it in the repo root
"""

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from assistant.google_calendar import SCOPES  # noqa: E402

CREDENTIALS = ROOT / "credentials.json"
TOKEN = ROOT / "token.json"


def main() -> int:
    if not CREDENTIALS.exists():
        print(f"credentials.json not found at {CREDENTIALS}")
        print("Follow the steps in this file's docstring to create it first.")
        return 1

    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        print("Missing dependency. Install with:")
        print("  .venv\\Scripts\\pip install google-api-python-client "
              "google-auth-httplib2 google-auth-oauthlib python-dateutil")
        return 1

    if TOKEN.exists():
        answer = input(f"{TOKEN.name} already exists. Replace it? [y/N]: ")
        if answer.strip().lower() not in ("y", "yes"):
            print("Left the existing token alone.")
            return 0

    print(f"Requesting these scopes:\n  " + "\n  ".join(SCOPES))
    print("A browser window will open. Sign in as the account whose calendar "
          "Dawna should read.\n")

    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS), SCOPES)
    # port=0 lets the OS pick a free localhost port, so this works even if
    # something else is already sitting on the usual one.
    creds = flow.run_local_server(port=0)
    TOKEN.write_text(creds.to_json(), encoding="utf-8")
    print(f"\nSaved {TOKEN}")

    # Prove the token actually works before declaring success - a saved file is
    # not the same as a working grant, and finding that out here beats finding
    # it out mid-question.
    from assistant import google_calendar as G

    G.reset()
    calendar = G.GoogleCalendar(CREDENTIALS, TOKEN)
    try:
        zone = calendar.timezone()
        ids = calendar.calendar_ids()
    except Exception as exc:  # noqa: BLE001 - report anything, this is a CLI
        print(f"\nThe token saved, but reading the calendar failed: {exc}")
        return 1

    print(f"Calendar time zone: {zone}")
    print(f"Reading {len(ids)} calendar(s):")
    for calendar_id in ids:
        print(f"  {calendar_id}")

    if "refresh_token" not in TOKEN.read_text(encoding="utf-8"):
        print("\nWARNING: no refresh token was issued, so this sign-in will "
              "stop working within the hour. Revoke Dawna's access at "
              "https://myaccount.google.com/permissions and run this again.")
        return 1

    print("\nDone. Dawna will now read the calendar directly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
