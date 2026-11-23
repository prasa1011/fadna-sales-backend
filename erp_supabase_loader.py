
from pathlib import Path
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json

from openpyxl import load_workbook


# =====================================================
# FADNA ERP - SUPABASE PRE-LOAD DRY RUN
# =====================================================
# This version does NOT upload to Supabase.
# It verifies that the mapped workbook is ready.
# =====================================================

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "local_data"

MAPPED_FILE = (
    DATA_DIR / "mapped" / "channel_mapped_sales.xlsx"
)

VALIDATION_FILE = (
    DATA_DIR / "reports" / "data_validation_report.json"
)

REPORT_FILE = (
    DATA_DIR / "reports" / "supabase_load_preview.json"
)

REQUIRED_COLUMNS = {
    "Date",
    "DocumentNo",
    "Code",
    "Product",
    "NettAmount",
    "NettQty",
    "Channel",
    "SalesUnit",
    "MappingStatus",
}

VALID_CHANNELS = {
    "GT",
    "MT",
    "SALON",
    "ONLINE",
    "INSTITUTE",
    "OTHER",
}


def normalize(value):
    if value is None:
        return ""
    return " ".join(str(value).upper().split())


def parse_date(value):
    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return None

    return None


def parse_decimal(value):
    if value is None or isinstance(value, bool):
        return None

    try:
        amount = Decimal(
            str(value).replace(",", "").strip()
        )

        if not amount.is_finite():
            return None

        return amount

    except (InvalidOperation, ValueError):
        return None


def allowed_months():
    today = date.today()

    current = (today.year, today.month)

    if today.month == 1:
        previous = (today.year - 1, 12)
    else:
        previous = (today.year, today.month - 1)

    return {current, previous}


def calculate_file_hash(path):
    hasher = sha256()

    with open(path, "rb") as file:
        while True:
            chunk = file.read(1024 * 1024)

            if not chunk:
                break

            hasher.update(chunk)

    return hasher.hexdigest()


def main():
    print("\n====================================")
    print("FADNA SUPABASE LOADER - DRY RUN")
    print("====================================")

    if not MAPPED_FILE.exists():
        raise FileNotFoundError(
            f"Mapped Excel not found: {MAPPED_FILE}"
        )

    if not VALIDATION_FILE.exists():
        raise FileNotFoundError(
            "Validation report missing. "
            "Run erp_preload_validation.py first."
        )

    validation = json.loads(
        VALIDATION_FILE.read_text(encoding="utf-8")
    )

    if validation.get("status") != "PASS":
        raise RuntimeError(
            "Preload validation is not PASS. "
            "Do not upload."
        )

    print("\nPrevious validation: PASS")

    workbook = load_workbook(
        MAPPED_FILE,
        read_only=True,
        data_only=True
    )

    counts = Counter()
    errors = Counter()
    months = Counter()

    total_rows = 0
    valid_rows = 0

    permitted = allowed_months()

    try:
        for worksheet in workbook.worksheets:
            iterator = worksheet.iter_rows(
                values_only=True
            )

            first_row = next(iterator, None)

            if first_row is None:
                continue

            headers = [
                str(value).strip()
                if value is not None else ""
                for value in first_row
            ]

            missing = REQUIRED_COLUMNS - set(headers)

            if missing:
                raise ValueError(
                    "Missing columns: "
                    + ", ".join(sorted(missing))
                )

            indices = {
                column: position
                for position, column in enumerate(headers)
                if column
            }

            for row in iterator:
                if not any(
                    value is not None
                    and str(value).strip()
                    for value in row
                ):
                    continue

                total_rows += 1

                def get(column):
                    index = indices.get(column)

                    if index is None or index >= len(row):
                        return None

                    return row[index]

                transaction_date = parse_date(
                    get("Date")
                )

                amount = parse_decimal(
                    get("NettAmount")
                )

                quantity = parse_decimal(
                    get("NettQty")
                )

                channel = normalize(
                    get("Channel")
                )

                sales_unit = normalize(
                    get("SalesUnit")
                )

                mapping_status = normalize(
                    get("MappingStatus")
                )

                row_valid = True

                if transaction_date is None:
                    errors["INVALID_DATE"] += 1
                    row_valid = False

                elif (
                    transaction_date.year,
                    transaction_date.month
                ) not in permitted:
                    errors["OUTSIDE_ALLOWED_PERIOD"] += 1
                    row_valid = False

                if amount is None:
                    errors["INVALID_AMOUNT"] += 1
                    row_valid = False

                elif amount == 0:
                    errors["ZERO_AMOUNT"] += 1
                    row_valid = False

                if quantity is None:
                    errors["INVALID_QUANTITY"] += 1
                    row_valid = False

                if channel not in VALID_CHANNELS:
                    errors["INVALID_CHANNEL"] += 1
                    row_valid = False

                if not sales_unit:
                    errors["MISSING_SALES_UNIT"] += 1
                    row_valid = False

                if mapping_status not in {
                    "MATCHED",
                    "MATCHED_OTHER"
                }:
                    errors["INVALID_MAPPING_STATUS"] += 1
                    row_valid = False

                if row_valid:
                    valid_rows += 1
                    counts[channel] += 1

                    period = transaction_date.strftime("%Y-%m")
                    months[period] += 1

    finally:
        workbook.close()

    # Validate against the previous reconciliation.
    expected_rows = validation["rows"]["mapped"]

    if total_rows != expected_rows:
        errors["VALIDATION_ROW_COUNT_CHANGED"] += 1

    status = "READY" if not errors else "BLOCKED"

    report = {
        "status": status,
        "mode": "DRY_RUN",
        "uploaded_rows": 0,
        "source_file_sha256": calculate_file_hash(
            MAPPED_FILE
        ),
        "source_rows": total_rows,
        "valid_rows": valid_rows,
        "expected_mapped_rows": expected_rows,
        "channel_counts": dict(counts),
        "month_counts": dict(months),
        "errors": dict(errors),
        "notes": [
            "No data has been uploaded.",
            "Source document-line identity still requires "
            "a safe repeat-import strategy.",
            "A new XLSX export must not be blindly "
            "appended to existing sales transactions.",
        ],
    }

    REPORT_FILE.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    REPORT_FILE.write_text(
        json.dumps(report, indent=2),
        encoding="utf-8"
    )

    print("\n========== LOAD PREVIEW ==========")
    print("STATUS:", status)
    print("MODE: DRY_RUN")
    print("Source Rows:", total_rows)
    print("Valid Rows:", valid_rows)
    print("Uploaded Rows: 0")

    print("\nChannel Counts:")
    for channel in sorted(VALID_CHANNELS):
        print(f"{channel}: {counts[channel]}")

    print("\nMonth Counts:")
    for period, count in sorted(months.items()):
        print(f"{period}: {count}")

    print("\nErrors:", dict(errors))
    print("\nReport:", REPORT_FILE)

    if status == "READY":
        print("\nDRY RUN SUCCESSFUL")
    else:
        print("\nDRY RUN BLOCKED - CHECK ERRORS")


if __name__ == "__main__":
    main()
