"""
FADNA ERP API DATA PREVIEW
--------------------------
API 1 + API 2 -> Clean -> Map -> Validate -> Excel Reports

READ-ONLY:
Does not modify the Supabase database.
"""

from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal
from pathlib import Path
import json

from openpyxl import Workbook

from erp_data_cleaner import (
    HEADERS,
    parse_date,
    parse_decimal,
    previous_month,
)

from erp_channel_mapper import (
    load_target_units,
    build_mapping,
    map_transaction,
)

from integrations.erp_clients import (
    fetch_source,
)


# =============================================
# CONFIGURATION
# =============================================

BASE_DIR = Path(__file__).resolve().parent

OUTPUT_DIR = (
    BASE_DIR / "local_data" / "api_preview"
)

API_SOURCES = [
    "ERP_API_1",
    "ERP_API_2",
]

REQUIRED_COLUMNS = {
    "Code",
    "Product",
    "Category",
    "Region",
    "Rep",
    "Customer",
    "Route",
    "InvoiceCategory",
    "Year",
    "Month",
    "Date",
    "DocumentNo",
    "NettQty",
    "NettAmount",
}


# =============================================
# HELPERS
# =============================================

def normalize(value):
    return " ".join(
        str(value or "").upper().split()
    )


def make_workbook(filename, headers):
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Sales")
    sheet.append(headers)

    return (
        workbook,
        sheet,
        OUTPUT_DIR / filename,
    )


def valid_erp_period(row, transaction_date):
    """
    ERP API format:

    Year  = 2025
    Month = 2025/01
    Date  = 2025-01-02

    Validates Year and Month against Date.
    """

    try:
        year_value = int(
            str(row.get("Year") or "").strip()
        )

        month_value = str(
            row.get("Month") or ""
        ).strip()

        expected_month = (
            f"{transaction_date.year}/"
            f"{transaction_date.month:02d}"
        )

        return (
            year_value == transaction_date.year
            and month_value == expected_month
        )

    except (ValueError, TypeError):
        return False


def create_stats():
    return {
        source: Counter()
        for source in API_SOURCES
    }


def create_totals():
    return {
        source: {
            "cleaned_amount": Decimal("0"),
            "mapped_amount": Decimal("0"),
            "review_amount": Decimal("0"),
            "cleaned_qty": Decimal("0"),
            "mapped_qty": Decimal("0"),
            "review_qty": Decimal("0"),
        }
        for source in API_SOURCES
    }


# =============================================
# MAIN
# =============================================

def main():

    print("\n====================================")
    print("FADNA ERP API CLEANING PIPELINE")
    print("====================================")

    # -----------------------------------------
    # 1. PERIOD SELECTION
    # -----------------------------------------

    # Match the ERP rolling sync's Asia/Colombo calendar month.
    today = datetime.now(ZoneInfo("Asia/Colombo")).date()

    previous_year, previous_month_number = previous_month(
        today.year, today.month
    )
    two_months_ago = previous_month(previous_year, previous_month_number)

    # Current month + the two preceding calendar months.
    valid_months = {
        (today.year, today.month),
        (previous_year, previous_month_number),
        two_months_ago,
    }

    print(
        "Preview periods:",
        sorted(valid_months),
    )

    # -----------------------------------------
    # 2. GOOGLE SHEETS MAPPING
    # -----------------------------------------

    print(
        "\nLoading Google Sheets target units..."
    )

    units = load_target_units()

    if not units:
        raise RuntimeError(
            "No sales units found in Google Sheets"
        )

    gt, salon, mt, all_units = build_mapping(
        units
    )

    print("Target units:", len(units))

    # -----------------------------------------
    # 3. FETCH BOTH APIs
    # -----------------------------------------

    fetched = {}

    for source in API_SOURCES:

        print(f"\nFetching {source}...")

        result = fetch_source(source)

        missing = (
            REQUIRED_COLUMNS
            - set(result["columns"])
        )

        if missing:
            raise RuntimeError(
                f"{source}: Missing columns: "
                f"{sorted(missing)}"
            )

        fetched[source] = result["records"]

        print(
            f"{source} raw records:",
            result["record_count"],
        )

    # -----------------------------------------
    # 4. PREPARE EXCEL OUTPUT
    # -----------------------------------------

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    cleaned_wb, cleaned_ws, cleaned_path = (
        make_workbook(
            "api_cleaned.xlsx",
            HEADERS + ["SourceSystem"],
        )
    )

    mapped_headers = HEADERS + [
        "SourceSystem",
        "Channel",
        "SalesUnit",
        "MappingStatus",
    ]

    mapped_wb, mapped_ws, mapped_path = (
        make_workbook(
            "api_mapped.xlsx",
            mapped_headers,
        )
    )

    review_wb, review_ws, review_path = (
        make_workbook(
            "api_review.xlsx",
            mapped_headers + ["ReviewReason"],
        )
    )

    stats = create_stats()
    totals = create_totals()

    # -----------------------------------------
    # 5. PROCESS BOTH SOURCES
    # -----------------------------------------

    for source, records in fetched.items():

        print(f"\nProcessing {source}...")

        st = stats[source]
        total = totals[source]

        for row_number, row in enumerate(
            records,
            start=2,
        ):

            st["raw"] += 1

            # -----------------------------
            # DATE CLEANING
            # -----------------------------

            transaction_date = parse_date(
                row.get("Date")
            )

            if transaction_date is None:
                st["invalid_date"] += 1
                continue

            period = (
                transaction_date.year,
                transaction_date.month,
            )

            if period not in valid_months:
                st["outside_period"] += 1
                continue

            # -----------------------------
            # YEAR / MONTH VALIDATION
            # -----------------------------

            if not valid_erp_period(
                row,
                transaction_date,
            ):
                st["year_month_mismatch"] += 1
                continue

            # -----------------------------
            # REPRESENTATIVE CLEANING
            # -----------------------------

            rep = normalize(row.get("Rep"))

            if rep in {
                "DISTRIBUTOR",
                "SAMPLE/ GIFTS",
            }:
                st["excluded_rep"] += 1
                continue

            # -----------------------------
            # FINANCIAL DATA VALIDATION
            # -----------------------------

            amount = parse_decimal(
                row.get("NettAmount")
            )

            qty = parse_decimal(
                row.get("NettQty")
            )

            if amount is None:
                st["invalid_amount"] += 1
                continue

            if qty is None:
                st["invalid_qty"] += 1
                continue

            if amount == 0:
                st["zero_amount"] += 1
                continue

            # Negative amounts and quantities
            # are retained; they may be returns.

            # -----------------------------
            # STANDARDIZED RECORD
            # -----------------------------

            data = {
                header: row.get(header, "")
                for header in HEADERS
            }

            # The API does not provide
            # the Excel Source column.
            data["Source"] = source

            data["Date"] = (
                transaction_date.isoformat()
            )

            data["Year"] = (
                transaction_date.year
            )

            data["Month"] = (
                transaction_date.month
            )

            data["Rep"] = rep

            # Excel output uses numeric cells.
            # Decimal totals are retained for
            # exact financial reconciliation.
            data["NettAmount"] = float(amount)
            data["NettQty"] = float(qty)

            values = [
                data[header]
                for header in HEADERS
            ]

            # -----------------------------
            # CLEANED OUTPUT
            # -----------------------------

            cleaned_ws.append(
                values + [source]
            )

            st["cleaned"] += 1

            total["cleaned_amount"] += amount
            total["cleaned_qty"] += qty

            # -----------------------------
            # CHANNEL / SALES UNIT MAPPING
            # -----------------------------

            channel, sales_unit, status = (
                map_transaction(
                    data,
                    gt,
                    salon,
                    mt,
                    all_units,
                )
            )

            output_row = values + [
                source,
                channel,
                sales_unit,
                status,
            ]

            # -----------------------------
            # MAPPING REVIEW
            # -----------------------------

            if channel == "REVIEW":

                review_ws.append(
                    output_row + [status]
                )

                st["review"] += 1
                st[f"review_{status}"] += 1

                total["review_amount"] += amount
                total["review_qty"] += qty

            else:

                mapped_ws.append(output_row)

                st["mapped"] += 1
                st[f"channel_{channel}"] += 1

                total["mapped_amount"] += amount
                total["mapped_qty"] += qty

        print(
            f"{source} processing completed."
        )

    # =========================================
    # 6. VALIDATION
    # =========================================

    print("\nValidating processed data...")

    failures = []
    review_issues = []

    excluded_keys = [
        "outside_period",
        "excluded_rep",
        "zero_amount",
    ]

    for source in API_SOURCES:

        st = stats[source]
        total = totals[source]

        # Reconcile raw input rows.
        classified = (
            st["cleaned"]
            + st["invalid_date"]
            + st["outside_period"]
            + st["year_month_mismatch"]
            + st["excluded_rep"]
            + st["invalid_amount"]
            + st["invalid_qty"]
            + st["zero_amount"]
        )

        if st["raw"] != classified:
            failures.append(
                f"{source}: Raw row reconciliation failed"
            )

        # Reconcile cleaned/mapped/review rows.
        if (
            st["cleaned"]
            != st["mapped"] + st["review"]
        ):
            failures.append(
                f"{source}: Row reconciliation failed"
            )

        # Exact financial reconciliation.
        if total["cleaned_amount"] != (
            total["mapped_amount"]
            + total["review_amount"]
        ):
            failures.append(
                f"{source}: Amount reconciliation failed"
            )

        if total["cleaned_qty"] != (
            total["mapped_qty"]
            + total["review_qty"]
        ):
            failures.append(
                f"{source}: Quantity reconciliation failed"
            )

        if (
            st["invalid_date"]
            or st["year_month_mismatch"]
            or st["invalid_amount"]
            or st["invalid_qty"]
        ):
            failures.append(
                f"{source}: Invalid source data detected"
            )

        if st["review"]:
            review_issues.append(
                f"{source}: {st['review']} "
                "records require channel mapping review"
            )

        # This is informational only:
        # excluded data follows existing
        # Excel cleaning rules.

        st["excluded_total"] = sum(
            st[key]
            for key in excluded_keys
        )

    if failures:
        status = "FAILED"
    elif review_issues:
        status = "REVIEW_REQUIRED"
    else:
        status = "PASS"

    # =========================================
    # 7. SAVE OUTPUT EXCEL FILES
    # =========================================

    print("\nSaving Excel reports...")

    try:
        cleaned_wb.save(cleaned_path)
        mapped_wb.save(mapped_path)
        review_wb.save(review_path)

    except PermissionError:
        print(
            "\nERROR: Cannot save Excel files."
        )
        print(
            "Close api_cleaned.xlsx, "
            "api_mapped.xlsx and api_review.xlsx."
        )
        raise

    # =========================================
    # 8. SAVE JSON VALIDATION REPORT
    # =========================================

    report = {
        "status": status,

        "periods": sorted(
            f"{year}-{month:02d}"
            for year, month in valid_months
        ),

        "sources": {
            source: {
                "counts": dict(stats[source]),

                "amounts": {
                    key: str(value)
                    for key, value
                    in totals[source].items()
                    if "amount" in key
                },

                "quantities": {
                    key: str(value)
                    for key, value
                    in totals[source].items()
                    if "qty" in key
                },
            }
            for source in API_SOURCES
        },

        "failures": failures,
        "review_issues": review_issues,
        "supabase_modified": False,
    }

    report_path = (
        OUTPUT_DIR / "api_preview_report.json"
    )

    report_path.write_text(
        json.dumps(
            report,
            indent=2,
        ),
        encoding="utf-8",
    )

    # =========================================
    # 9. PRINT SUMMARY
    # =========================================

    print("\n====================================")
    print("FADNA API CLEANING RESULT")
    print("====================================")

    for source in API_SOURCES:

        print(f"\n===== {source} =====")

        st = stats[source]
        total = totals[source]

        for key, value in sorted(st.items()):
            print(f"{key}: {value}")

        print(
            "Cleaned NettAmount:",
            total["cleaned_amount"],
        )

        print(
            "Mapped NettAmount:",
            total["mapped_amount"],
        )

        print(
            "Cleaned NettQty:",
            total["cleaned_qty"],
        )

        print(
            "Mapped NettQty:",
            total["mapped_qty"],
        )

    print("\n====================================")
    print("STATUS:", status)
    print("====================================")

    if failures:
        print("\nValidation failures:")
        for issue in failures:
            print("-", issue)

    if review_issues:
        print("\nMapping review required:")
        for issue in review_issues:
            print("-", issue)

    print("\nGenerated files:")
    print(cleaned_path)
    print(mapped_path)
    print(review_path)
    print(report_path)

    print("\nSupabase: NOT MODIFIED")


# =============================================
# EXECUTION
# =============================================

if __name__ == "__main__":
    main()
