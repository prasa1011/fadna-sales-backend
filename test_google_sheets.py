
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError


BASE_DIR = Path(__file__).resolve().parent

# Load backend/.env
load_dotenv(BASE_DIR / ".env")

SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "").strip()
SHEET_TAB = os.getenv(
    "GOOGLE_SHEET_TAB", "Sheet1"
).strip()

KEY_FILE = os.getenv(
    "GOOGLE_SERVICE_ACCOUNT_FILE",
    "secrets/google_service_account.json",
)

KEY_PATH = Path(KEY_FILE)

if not KEY_PATH.is_absolute():
    KEY_PATH = BASE_DIR / KEY_PATH

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets.readonly"
]


def connect_to_google_sheets():
    if not SHEET_ID:
        raise ValueError(
            "GOOGLE_SHEET_ID is missing in .env"
        )

    if not KEY_PATH.is_file():
        raise FileNotFoundError(
            "Google credential file was not found."
        )

    credentials = (
        service_account.Credentials
        .from_service_account_file(
            str(KEY_PATH),
            scopes=SCOPES,
        )
    )

    service = build(
        "sheets",
        "v4",
        credentials=credentials,
        cache_discovery=False,
    )

    return service


def read_monthly_targets(service):
    # Quote tab name to handle spaces.
    safe_tab = SHEET_TAB.replace("'", "''")
    sheet_range = f"'{safe_tab}'!A1:AZ1000"

    response = (
        service.spreadsheets()
        .values()
        .get(
            spreadsheetId=SHEET_ID,
            range=sheet_range,
            valueRenderOption="UNFORMATTED_VALUE",
        )
        .execute()
    )

    return response.get("values", [])


def main():
    try:
        print("=" * 50)
        print("FADNA GOOGLE SHEETS CONNECTION TEST")
        print("=" * 50)

        service = connect_to_google_sheets()

        rows = read_monthly_targets(service)

        if not rows:
            print("Connection: SUCCESS")
            print("Result: Sheet is empty")
            return

        print("Connection: SUCCESS")
        print("Sheet Tab:", SHEET_TAB)
        print("Total Rows:", len(rows))
        print("Columns in first row:", len(rows[0]))

        print("\nFirst 5 rows (preview):")

        for index, row in enumerate(rows[:5], 1):
            print(f"Row {index}: {row[:5]}")

        print("\nGOOGLE SHEETS API TEST: SUCCESS")

    except HttpError as error:
        print("GOOGLE SHEETS API TEST: FAILED")
        print("HTTP Status:", error.resp.status)

        if error.resp.status == 403:
            print(
                "Check Google Sheets API and "
                "Service Account Viewer access."
            )

        elif error.resp.status == 404:
            print(
                "Check Spreadsheet ID and "
                "Service Account access."
            )

        sys.exit(1)

    except Exception as error:
        print("GOOGLE SHEETS API TEST: FAILED")
        print("Error Type:", type(error).__name__)

        if isinstance(
            error,
            (FileNotFoundError, ValueError),
        ):
            print(str(error))

        sys.exit(1)


if __name__ == "__main__":
    main()
