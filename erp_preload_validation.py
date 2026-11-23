
from pathlib import Path
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
import math

from openpyxl import load_workbook


# =====================================================
# FADNA ERP PRELOAD VALIDATION
# No Supabase connection.
# No modification of source files.
# =====================================================

BASE = Path(__file__).resolve().parent / "local_data"

CLEANED_FILE = BASE / "cleaned" / "cleaned_sales.xlsx"
MAPPED_FILE = BASE / "mapped" / "channel_mapped_sales.xlsx"
REVIEW_FILE = BASE / "review" / "unmapped_sales.xlsx"

REPORT_DIR = BASE / "reports"
REPORT_FILE = REPORT_DIR / "data_validation_report.json"

REPORT_DIR.mkdir(parents=True, exist_ok=True)

ERP_COLUMNS = [
    "Category",
    "Code",
    "Customer",
    "Date",
    "DocumentNo",
    "InvoiceCategory",
    "Month",
    "NettAmount",
    "NettQty",
    "Product",
    "Region",
    "Rep",
    "Route",
    "Source",
    "Year",
]

CHANNELS = {
    "GT",
    "MT",
    "SALON",
    "ONLINE",
    "INSTITUTE",
    "OTHER",
}


# =====================================================
# HELPERS
# =====================================================

def normalize(value):
    if value is None:
        return ""
    return " ".join(str(value).upper().split())


def parse_number(value):
    if value is None or isinstance(value, bool):
        return None

    try:
        cleaned = str(value).replace(",", "").strip()
        number = Decimal(cleaned)

        if not number.is_finite():
            return None

        return number

    except (InvalidOperation, ValueError):
        return None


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


def month_periods():
    today = date.today()

    current = (today.year, today.month)

    if today.month == 1:
        previous = (today.year - 1, 12)
    else:
        previous = (today.year, today.month - 1)

    return {current, previous}


def canonical(value):
    """Stable comparison of values across output files."""

    if value is None:
        return ""

    if isinstance(value, datetime):
        return value.isoformat()

    if isinstance(value, date):
        return value.isoformat()

    if isinstance(value, bool):
        return str(value)

    if isinstance(value, (float, int, Decimal)):
        number = parse_number(value)

        if number is not None:
            return str(number.normalize())

    return str(value).strip()


def read_data_file(path):
    """
    Read a workbook with no modifications.

    Returns:
      records: Counter of ERP row contents
      stats: validated totals and error counters
    """

    if not path.exists():
        raise FileNotFoundError(
            f"File not found: {path}"
        )

    workbook = load_workbook(
        path,
        read_only=True,
        data_only=True
    )

    records = Counter()
    channels = Counter()
    errors = Counter()

    row_count = 0
    total_amount = Decimal("0")
    total_qty = Decimal("0")

    valid_months = month_periods()

    try:
        for sheet in workbook.worksheets:

            iterator = sheet.iter_rows(values_only=True)
            first_row = next(iterator, None)

            if first_row is None:
                continue

            headers = [
                str(value).strip()
                if value is not None else ""
                for value in first_row
            ]

            missing = [
                col for col in ERP_COLUMNS
                if col not in headers
            ]

            if missing:
                raise ValueError(
                    f"{path.name}: missing columns: {missing}"
                )

            index = {
                col: headers.index(col)
                for col in headers
                if col
            }

            for row in iterator:

                if not any(
                    value is not None
                    and str(value).strip()
                    for value in row
                ):
                    continue

                row_count += 1

                def get(col):
                    position = index.get(col)

                    if position is None:
                        return None

                    if position >= len(row):
                        return None

                    return row[position]

                # --------------------------------
                # Record identity for reconciliation
                # --------------------------------

                record_key = tuple(
                    canonical(get(col))
                    for col in ERP_COLUMNS
                )

                records[record_key] += 1

                # --------------------------------
                # Validate date
                # --------------------------------

                transaction_date = parse_date(
                    get("Date")
                )

                if transaction_date is None:
                    errors["invalid_date"] += 1

                else:
                    period = (
                        transaction_date.year,
                        transaction_date.month
                    )

                    if period not in valid_months:
                        errors["outside_two_month_period"] += 1

                    month = parse_number(
                        get("Month")
                    )

                    year = parse_number(
                        get("Year")
                    )

                    if month != Decimal(
                        transaction_date.month
                    ):
                        errors["month_mismatch"] += 1

                    if year != Decimal(
                        transaction_date.year
                    ):
                        errors["year_mismatch"] += 1

                # --------------------------------
                # Validate amount
                # --------------------------------

                amount = parse_number(
                    get("NettAmount")
                )

                if amount is None:
                    errors["invalid_nett_amount"] += 1

                else:
                    total_amount += amount

                    if amount == 0:
                        errors["zero_nett_amount"] += 1

                # --------------------------------
                # Validate quantity
                # --------------------------------

                qty = parse_number(
                    get("NettQty")
                )

                if qty is None:
                    errors["invalid_nett_qty"] += 1

                else:
                    total_qty += qty

                # --------------------------------
                # Validate cleaning rules
                # --------------------------------

                rep = normalize(get("Rep"))

                if rep in {
                    "DISTRIBUTOR",
                    "SAMPLE/ GIFTS"
                }:
                    errors["excluded_rep_found"] += 1

                # --------------------------------
                # Validate mapped channel
                # --------------------------------

                if "Channel" in index:
                    channel = normalize(
                        get("Channel")
                    )

                    channels[channel] += 1

                    if path == MAPPED_FILE:
                        if channel not in CHANNELS:
                            errors["invalid_channel"] += 1

                        sales_unit = normalize(
                            get("SalesUnit")
                        )

                        if not sales_unit:
                            errors["missing_sales_unit"] += 1

    finally:
        workbook.close()

    duplicate_groups = sum(
        1 for count in records.values()
        if count > 1
    )

    duplicate_extra_rows = sum(
        count - 1 for count in records.values()
        if count > 1
    )

    return {
        "rows": row_count,
        "nett_amount": total_amount,
        "nett_qty": total_qty,
        "records": records,
        "channels": channels,
        "errors": errors,
        "duplicate_groups": duplicate_groups,
        "duplicate_extra_rows": duplicate_extra_rows,
    }


# =====================================================
# MAIN VALIDATION
# =====================================================

def main():

    print("\n==================================")
    print("FADNA ERP PRELOAD VALIDATION")
    print("==================================")

    print("\nReading cleaned Excel...")
    cleaned = read_data_file(CLEANED_FILE)

    print("Reading channel-mapped Excel...")
    mapped = read_data_file(MAPPED_FILE)

    print("Reading review Excel...")
    review = read_data_file(REVIEW_FILE)

    # --------------------------------
    # Row reconciliation
    # --------------------------------

    combined_rows = (
        mapped["rows"] + review["rows"]
    )

    rows_match = (
        cleaned["rows"] == combined_rows
    )

    # --------------------------------
    # Financial reconciliation
    # --------------------------------

    combined_amount = (
        mapped["nett_amount"]
        + review["nett_amount"]
    )

    amount_match = (
        cleaned["nett_amount"]
        == combined_amount
    )

    combined_qty = (
        mapped["nett_qty"]
        + review["nett_qty"]
    )

    qty_match = (
        cleaned["nett_qty"]
        == combined_qty
    )

    # --------------------------------
    # Exact ERP record reconciliation
    # --------------------------------

    combined_records = (
        mapped["records"]
        + review["records"]
    )

    records_match = (
        cleaned["records"]
        == combined_records
    )

    # --------------------------------
    # Validation errors
    # --------------------------------

    all_errors = {}

    for name, data in [
        ("cleaned", cleaned),
        ("mapped", mapped),
        ("review", review)
    ]:
        all_errors[name] = dict(
            data["errors"]
        )

    has_data_errors = any(
        any(count > 0 for count in data["errors"].values())
        for data in [cleaned, mapped, review]
    )

    reconciled = all([
        rows_match,
        amount_match,
        qty_match,
        records_match,
    ])

    if not reconciled or has_data_errors:
        status = "FAILED"

    elif review["rows"] > 0:
        status = "REVIEW_REQUIRED"

    else:
        status = "PASS"

    # --------------------------------
    # Report
    # --------------------------------

    report = {
        "status": status,

        "periods": [
            f"{year}-{month:02d}"
            for year, month in sorted(month_periods())
        ],

        "rows": {
            "cleaned": cleaned["rows"],
            "mapped": mapped["rows"],
            "review": review["rows"],
            "mapped_plus_review": combined_rows,
            "reconciled": rows_match,
        },

        "nett_amount": {
            "cleaned": str(cleaned["nett_amount"]),
            "mapped": str(mapped["nett_amount"]),
            "review": str(review["nett_amount"]),
            "reconciled": amount_match,
        },

        "nett_qty": {
            "cleaned": str(cleaned["nett_qty"]),
            "mapped": str(mapped["nett_qty"]),
            "review": str(review["nett_qty"]),
            "reconciled": qty_match,
        },

        "record_reconciliation": records_match,

        "channels": dict(mapped["channels"]),

        "errors": all_errors,

        "exact_duplicate_candidates": {
            "groups": cleaned["duplicate_groups"],
            "extra_rows": cleaned["duplicate_extra_rows"],
        },
    }

    REPORT_FILE.write_text(
        json.dumps(report, indent=2),
        encoding="utf-8"
    )

    print("\n===== VALIDATION RESULT =====")

    print("STATUS:", status)

    print("\nRow Count")
    print("Cleaned:", cleaned["rows"])
    print("Mapped:", mapped["rows"])
    print("Review:", review["rows"])
    print("Rows Reconciled:", rows_match)

    print("\nFinancial Reconciliation")
    print("NettAmount Match:", amount_match)
    print("NettQty Match:", qty_match)
    print("ERP Records Match:", records_match)

    print("\nChannel Counts")
    for channel, count in sorted(
        mapped["channels"].items()
    ):
        print(f"{channel}: {count}")

    print("\nValidation Errors")
    print(json.dumps(all_errors, indent=2))

    print("\nExact Duplicate Candidates:")
    print(
        cleaned["duplicate_extra_rows"]
    )

    print("\nReport saved:")
    print(REPORT_FILE)

    if status == "PASS":
        print("\nVALIDATION PASSED")

    elif status == "REVIEW_REQUIRED":
        print(
            "\nRECONCILIATION PASSED, "
            "BUT REVIEW RECORDS REMAIN"
        )

    else:
        print(
            "\nVALIDATION FAILED - "
            "DO NOT LOAD TO SUPABASE"
        )


if __name__ == "__main__":
    main()
