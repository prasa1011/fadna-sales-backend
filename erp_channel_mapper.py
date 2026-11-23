
from pathlib import Path
from collections import Counter, defaultdict
import json
import os
import re

import gspread
from dotenv import load_dotenv
from google.oauth2.service_account import Credentials
from openpyxl import load_workbook, Workbook


# =====================================================
# 1. FADNA CONFIGURATION
# =====================================================

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "local_data"

CLEANED_FILE = (
    DATA_DIR / "cleaned" / "cleaned_sales.xlsx"
)

MAPPED_DIR = DATA_DIR / "mapped"
REVIEW_DIR = DATA_DIR / "review"
REPORT_DIR = DATA_DIR / "reports"

MAPPED_DIR.mkdir(parents=True, exist_ok=True)
REVIEW_DIR.mkdir(parents=True, exist_ok=True)
REPORT_DIR.mkdir(parents=True, exist_ok=True)

MAPPED_FILE = (
    MAPPED_DIR / "channel_mapped_sales.xlsx"
)

REVIEW_FILE = (
    REVIEW_DIR / "unmapped_sales.xlsx"
)

REPORT_FILE = (
    REPORT_DIR / "channel_mapping_report.json"
)


# =====================================================
# 2. CONFIRMED SPECIAL MAPPING RULES
# =====================================================

GT_REP_ALIASES = {
    "SANDUN DANANJAYA": "SUDARTHA GAYASHAN",
}

SALON_REP_ALIASES = {
    "KOLITHA SAMARAWICKRAMA": "KOLITHA",
}

MT_CUSTOMER_ALIASES = {
    "RICHARD PIERIS DISTRIBUTORS LTD": "MT-ARPICO",
    "LANKA HOSPITALS PLC": "MT-LANKA HOS",
}

ONLINE_CUSTOMERS = {
    "PROMPT EXPRESS",
    "WEB ORDERS (VISA)",
    "WEB ORDERS (CASH)",
    "CASH ON DELIVERY - CITYPACK",
}


# =====================================================
# 3. TEXT NORMALIZATION
# =====================================================

def normalize(value):
    if value is None:
        return ""

    return " ".join(str(value).upper().split())


def compact(value):
    return " ".join(
        re.findall(r"[A-Z0-9]+", normalize(value))
    )


# =====================================================
# 4. GOOGLE TARGET SHEET CONNECTION
# =====================================================

def load_target_units():

    sheet_id = os.getenv("GOOGLE_SHEET_ID")

    tab_name = os.getenv(
        "GOOGLE_SHEET_TAB",
        "Sheet1"
    )

    credential_file = os.getenv(
        "GOOGLE_SERVICE_ACCOUNT_FILE",
        "secrets/google_service_account.json"
    )

    credential_path = Path(credential_file)

    if not credential_path.is_absolute():
        credential_path = BASE_DIR / credential_path

    if not sheet_id:
        raise ValueError(
            "GOOGLE_SHEET_ID missing in .env"
        )

    credentials = Credentials.from_service_account_file(
        str(credential_path),
        scopes=[
            "https://www.googleapis.com/auth/spreadsheets.readonly"
        ]
    )

    client = gspread.authorize(credentials)

    worksheet = client.open_by_key(
        sheet_id
    ).worksheet(tab_name)

    headers = [
        normalize(value)
        for value in worksheet.row_values(1)
    ]

    if "UNIT" not in headers:
        raise ValueError(
            "Google Target Sheet must contain Unit header."
        )

    unit_column = headers.index("UNIT") + 1

    values = worksheet.col_values(unit_column)

    units = []

    for value in values[1:]:

        unit = normalize(value)

        if unit:
            units.append(unit)

    return list(dict.fromkeys(units))


# =====================================================
# 5. BUILD DYNAMIC TARGET MAPPINGS
# =====================================================

def build_mapping(units):

    gt = defaultdict(set)
    salon = defaultdict(set)
    mt = []

    all_units = set(units)

    for unit in units:

        # GT SALES REPRESENTATIVES
        if unit.startswith("REP-"):

            rep_name = normalize(unit[4:])

            if rep_name:
                gt[rep_name].add(unit)

        # SALON SALES REPRESENTATIVES
        elif unit.startswith("SL-"):

            rep_name = normalize(unit[3:])

            if rep_name:
                salon[rep_name].add(unit)

        # MODERN TRADE UNITS
        elif unit.startswith("MT-"):

            customer_key = compact(unit[3:])

            # Do not auto-match general MT-MT.
            if customer_key and customer_key != "MT":
                mt.append((unit, customer_key))

    return gt, salon, mt, all_units


# =====================================================
# 6. MT CUSTOMER PARTIAL MATCHING
# =====================================================

def match_mt_customer(customer, mt_units):

    customer_words = compact(customer).split()

    if not customer_words:
        return []

    matches = set()

    for unit, unit_name in mt_units:

        target_words = unit_name.split()

        if not target_words:
            continue

        length = len(target_words)

        # Match complete consecutive words.
        # Avoid arbitrary substring matching.
        for i in range(
            len(customer_words) - length + 1
        ):

            segment = customer_words[i:i + length]

            if segment == target_words:
                matches.add(unit)
                break

    return sorted(matches)


# =====================================================
# 7. CHANNEL MAPPING ENGINE
# =====================================================

def map_transaction(record, gt, salon, mt, all_units):

    rep = normalize(record.get("Rep"))

    customer = normalize(
        record.get("Customer")
    )

    category = normalize(
        record.get("Category")
    )

    invoice_category = normalize(
        record.get("InvoiceCategory")
    )

    candidates = set()
    review_reason = None

    # -------------------------------------------------
    # GT CHANNEL
    # -------------------------------------------------

    gt_rep = GT_REP_ALIASES.get(
        rep,
        rep
    )

    for unit in gt.get(gt_rep, set()):
        candidates.add(("GT", unit))

    # -------------------------------------------------
    # SALON CHANNEL
    # -------------------------------------------------

    salon_rep = SALON_REP_ALIASES.get(
        rep,
        rep
    )

    for unit in salon.get(salon_rep, set()):
        candidates.add(("SALON", unit))

    # -------------------------------------------------
    # MT CHANNEL
    # -------------------------------------------------

    if rep == "MODERN TRADE":

        if customer in MT_CUSTOMER_ALIASES:

            target_unit = MT_CUSTOMER_ALIASES[
                customer
            ]

            if target_unit in all_units:
                candidates.add(
                    ("MT", target_unit)
                )
            else:
                review_reason = (
                    "MT_ALIAS_TARGET_NOT_FOUND"
                )

        else:

            mt_matches = match_mt_customer(
                customer,
                mt
            )

            for unit in mt_matches:
                candidates.add(("MT", unit))

            if not mt_matches:
                default_mt_unit = "MT-MT"
                if default_mt_unit in all_units:
                    candidates.add(("MT", default_mt_unit))
                else:
                    review_reason = "MT_DEFAULT_UNIT_NOT_FOUND"


    # -------------------------------------------------
    # ONLINE CHANNEL
    # -------------------------------------------------

    if (
        category == "ONLINE"
        or customer in ONLINE_CUSTOMERS
    ):

        # Set prevents repeated channel candidates.
        candidates.add(
            ("ONLINE", "ONLINE")
        )

    # -------------------------------------------------
    # INSTITUTE CHANNEL
    # -------------------------------------------------

    if invoice_category == "INSTITUTE":

        candidates.add(
            ("INSTITUTE", "INSTITUTE")
        )

    # -------------------------------------------------
    # FINAL MAPPING VALIDATION
    # -------------------------------------------------

    # Multiple different matches must be reviewed.
    if len(candidates) > 1:

        return (
            "REVIEW",
            "",
            "MULTIPLE_CHANNEL_OR_UNIT_MATCHES"
        )

    # An expected MT target was not found.
    if review_reason is not None:

        return (
            "REVIEW",
            "",
            review_reason
        )

    # Exactly one valid mapping.
    if len(candidates) == 1:

        channel, sales_unit = next(iter(candidates))

        # OTHER is the only channel without
        # a required Google Target Sheet unit.
        if sales_unit not in all_units:

            return (
                "REVIEW",
                "",
                "TARGET_UNIT_NOT_FOUND"
            )

        return (
            channel,
            sales_unit,
            "MATCHED"
        )

    # -------------------------------------------------
    # OTHER CHANNEL
    # -------------------------------------------------

    # No GT, MT, SALON, ONLINE or INSTITUTE match.
    return (
        "OTHER",
        "OTHER",
        "MATCHED_OTHER"
    )


# =====================================================
# 8. PROCESS CLEANED ERP EXCEL
# =====================================================

def main():

    if not CLEANED_FILE.exists():

        raise FileNotFoundError(
            f"Cleaned Excel not found: {CLEANED_FILE}"
        )

    print("\n===================================")
    print("FADNA CHANNEL MAPPING ENGINE")
    print("===================================")

    print("\nReading Google Target Sheet...")

    units = load_target_units()

    gt, salon, mt, all_units = build_mapping(
        units
    )

    print("Total Target Units:", len(units))
    print("GT Units:", sum(len(x) for x in gt.values()))
    print("SALON Units:", sum(len(x) for x in salon.values()))
    print("MT Matchable Units:", len(mt))

    print("\nReading cleaned ERP Excel...")

    source_book = load_workbook(
        CLEANED_FILE,
        read_only=True,
        data_only=True
    )

    mapped_book = Workbook(write_only=True)

    review_book = Workbook(write_only=True)

    mapped_sheet = mapped_book.create_sheet(
        "MappedSales"
    )

    review_sheet = review_book.create_sheet(
        "ReviewSales"
    )

    stats = Counter()
    reasons = Counter()

    required_columns = {
        "Category",
        "Rep",
        "Customer",
        "InvoiceCategory",
        "Date",
        "NettAmount",
        "NettQty",
    }

    headers_written = False

    try:

        for sheet in source_book.worksheets:

            rows = sheet.iter_rows(
                values_only=True
            )

            first_row = next(
                rows,
                None
            )

            if first_row is None:
                continue

            headers = [
                str(value).strip()
                if value is not None else ""
                for value in first_row
            ]

            missing = (
                required_columns - set(headers)
            )

            if missing:

                raise ValueError(
                    "Missing ERP Excel Columns: "
                    + ", ".join(sorted(missing))
                )

            output_headers = headers + [
                "Channel",
                "SalesUnit",
                "MappingStatus"
            ]

            if not headers_written:

                mapped_sheet.append(
                    output_headers
                )

                review_sheet.append(
                    output_headers + [
                        "ReviewReason"
                    ]
                )

                headers_written = True

            # -------------------------------------
            # PROCESS EACH SALES TRANSACTION
            # -------------------------------------

            for row in rows:

                if not any(
                    value is not None
                    and str(value).strip()
                    for value in row
                ):
                    continue

                values = list(
                    row[:len(headers)]
                )

                if len(values) < len(headers):

                    values.extend(
                        [None] * (
                            len(headers) - len(values)
                        )
                    )

                record = dict(
                    zip(headers, values)
                )

                channel, sales_unit, status = (
                    map_transaction(
                        record,
                        gt,
                        salon,
                        mt,
                        all_units
                    )
                )

                stats["total_rows"] += 1
                stats[channel] += 1

                output_row = values + [
                    channel,
                    sales_unit,
                    status
                ]

                # ---------------------------------
                # REVIEW RECORDS
                # ---------------------------------

                if channel == "REVIEW":

                    reasons[status] += 1

                    review_sheet.append(
                        output_row + [
                            status
                        ]
                    )

                # ---------------------------------
                # VALID MAPPED RECORDS
                # INCLUDING OTHER
                # ---------------------------------

                else:

                    mapped_sheet.append(
                        output_row
                    )

        if not headers_written:

            raise ValueError(
                "No valid ERP worksheet found."
            )

        # -------------------------------------
        # SAVE OUTPUT EXCEL FILES
        # -------------------------------------

        mapped_book.save(
            MAPPED_FILE
        )

        review_book.save(
            REVIEW_FILE
        )

        # -------------------------------------
        # CREATE QUALITY REPORT
        # -------------------------------------

        channels = [
            "GT",
            "MT",
            "SALON",
            "ONLINE",
            "INSTITUTE",
            "OTHER",
            "REVIEW"
        ]

        report = {

            "total_rows": stats["total_rows"],

            "mapped_rows": (
                stats["total_rows"]
                - stats["REVIEW"]
            ),

            "review_rows": stats["REVIEW"],

            "channels": {
                channel: stats[channel]
                for channel in channels
            },

            "review_reasons": dict(reasons),

            "files": {
                "mapped": str(MAPPED_FILE),
                "review": str(REVIEW_FILE)
            }
        }

        REPORT_FILE.write_text(
            json.dumps(
                report,
                indent=2
            ),
            encoding="utf-8"
        )

        # -------------------------------------
        # PRINT FINAL SUMMARY
        # -------------------------------------

        print("\n===================================")
        print("FADNA CHANNEL MAPPING RESULT")
        print("===================================")

        print(
            "Total Records:",
            stats["total_rows"]
        )

        for channel in channels:

            print(
                f"{channel}: {stats[channel]}"
            )

        print("\nMapped Records:",
              report["mapped_rows"])

        print("Review Records:",
              report["review_rows"])

        print("\nReview Reasons:")

        for reason, count in reasons.items():

            print(
                f"{reason}: {count}"
            )

        print("\nGenerated Files:")

        print(
            "Mapped Sales:",
            MAPPED_FILE
        )

        print(
            "Review Sales:",
            REVIEW_FILE
        )

        print(
            "Mapping Report:",
            REPORT_FILE
        )

        print("\nCHANNEL MAPPING COMPLETED")

    finally:
        source_book.close()


# =====================================================
# 9. RUN PROGRAM
# =====================================================

if __name__ == "__main__":
    main()
