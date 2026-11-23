
from pathlib import Path
from datetime import datetime, date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from collections import Counter
from hashlib import sha256
import argparse
import json
import os

from dotenv import load_dotenv
from openpyxl import load_workbook
from supabase import create_client
from decimal import ROUND_HALF_UP

# =====================================================
# FADNA ERP - SUPABASE STAGING LOADER
# Stage only. Does NOT promote or delete live data.
# =====================================================

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "local_data"

MAPPED_FILE = (
    DATA_DIR / "mapped" / "channel_mapped_sales.xlsx"
)

PREVIEW_FILE = (
    DATA_DIR / "reports" / "supabase_load_preview.json"
)

BATCH_INFO_FILE = (
    DATA_DIR / "reports" / "staging_batch_info.json"
)

CHUNK_SIZE = 250

VALID_CHANNELS = {
    "GT", "MT", "SALON",
    "ONLINE", "INSTITUTE", "OTHER"
}

FIELD_MAPPING = {
    "DocumentNo": "document_no",
    "Code": "product_code",
    "Product": "product",
    "Category": "category",
    "Customer": "customer",
    "Rep": "rep",
    "Region": "region",
    "Route": "route",
    "Source": "source",
    "InvoiceCategory": "invoice_category",
    "Channel": "channel",
    "SalesUnit": "sales_unit",
}

REQUIRED_COLUMNS = set(FIELD_MAPPING) | {
    "Date", "NettAmount", "NettQty", "MappingStatus"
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
        return date.fromisoformat(value.strip())

    raise ValueError("Invalid transaction date")


def parse_decimal(value):
    if value is None or isinstance(value, bool):
        raise ValueError("Missing or invalid numeric value")

    try:
        result = Decimal(
            str(value).replace(",", "").strip()
        )
    except (InvalidOperation, ValueError):
        raise ValueError("Invalid numeric value")

    if not result.is_finite():
        raise ValueError("Non-finite numeric value")

    return result


def file_hash(path):
    digest = sha256()

    with open(path, "rb") as source:
        for chunk in iter(
            lambda: source.read(1024 * 1024),
            b""
        ):
            digest.update(chunk)

    return digest.hexdigest()


def get_allowed_months():
    today = date.today()

    current = (today.year, today.month)

    if today.month == 1:
        previous = (today.year - 1, 12)
    else:
        previous = (today.year, today.month - 1)

    return {current, previous}


def check_preview():
    if not MAPPED_FILE.exists():
        raise FileNotFoundError(
            "channel_mapped_sales.xlsx not found"
        )

    if not PREVIEW_FILE.exists():
        raise FileNotFoundError(
            "Run erp_supabase_loader.py first"
        )

    report = json.loads(
        PREVIEW_FILE.read_text(encoding="utf-8")
    )

    if report.get("status") != "READY":
        raise RuntimeError(
            "DRY RUN is not READY"
        )

    if report.get("mode") != "DRY_RUN":
        raise RuntimeError(
            "Unexpected preview mode"
        )

    expected_hash = report.get("source_file_sha256")
    actual_hash = file_hash(MAPPED_FILE)

    if actual_hash != expected_hash:
        raise RuntimeError(
            "Excel file changed after DRY RUN. "
            "Run validation and DRY RUN again."
        )

    if report.get("errors"):
        raise RuntimeError(
            "DRY RUN reported errors"
        )

    return report


def build_record(row, index, row_number, batch_id):
    def get(column):
        i = index[column]
        return row[i] if i < len(row) else None

    transaction_date = parse_date(get("Date"))

    if (
        transaction_date.year,
        transaction_date.month
    ) not in get_allowed_months():
        raise ValueError(
            "Date outside current/previous month"
        )

    amount = parse_decimal(get("NettAmount"))
    quantity = parse_decimal(get("NettQty"))

    if amount == 0:
        raise ValueError("Zero NettAmount")

    # Match precision of Supabase NUMERIC(20,4)
    # and NUMERIC(18,4) columns.
    amount = amount.quantize(
    Decimal("0.0001"),
    rounding=ROUND_HALF_UP
)

    quantity = quantity.quantize(
    Decimal("0.0001"),
    rounding=ROUND_HALF_UP
)

    channel = normalize(get("Channel"))
    sales_unit = normalize(get("SalesUnit"))
    status = normalize(get("MappingStatus"))

    if channel not in VALID_CHANNELS:
        raise ValueError("Invalid channel")

    if not sales_unit:
        raise ValueError("Missing sales unit")

    if status not in {"MATCHED", "MATCHED_OTHER"}:
        raise ValueError("Mapping status not approved")

    result = {
        "import_batch_id": batch_id,
        "source_row_number": row_number,
        "transaction_date": transaction_date.isoformat(),
        "nett_amount": str(amount),
        "nett_qty": str(quantity),
    }

    for excel_name, db_name in FIELD_MAPPING.items():
        value = get(excel_name)

        # Preserve original text values.
        if value is None:
            result[db_name] = None
        else:
            result[db_name] = str(value).strip()

    result["channel"] = channel
    result["sales_unit"] = sales_unit

    return result, amount, quantity


def upload_chunk(supabase, rows):
    if not rows:
        return

    supabase.table(
        "sales_transactions_staging"
    ).insert(rows).execute()


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--stage",
        action="store_true",
        help="Actually upload data to staging"
    )

    args = parser.parse_args()

    preview = check_preview()

    expected_rows = preview["valid_rows"]

    if not args.stage:
        print("\nFADNA STAGING LOADER")
        print("Excel preview verified.")
        print("Expected rows:", expected_rows)
        print("No data uploaded.")
        print(
            "Use --stage for actual staging upload."
        )
        return

    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")

    if not url or not key:
        raise RuntimeError(
            "SUPABASE_URL or "
            "SUPABASE_SERVICE_ROLE_KEY missing"
        )

    if BATCH_INFO_FILE.exists():
        raise RuntimeError(
            "A local staging batch record already exists. "
            "Review it before starting another upload: "
            + str(BATCH_INFO_FILE)
        )

    supabase = create_client(url, key)

    # Create batch only after preview checks.
    batch_response = supabase.table(
        "erp_import_batches"
    ).insert({
        "source_system": "ERP_XLSX",
        "source_reference": "manual_xlsx_import",
        "source_file_hash": file_hash(MAPPED_FILE),
        "status": "RUNNING",
        "total_rows": expected_rows,
        "imported_rows": 0,
        "rejected_rows": 0,
    }).execute()

    if not batch_response.data:
        raise RuntimeError("Could not create import batch")

    batch_id = batch_response.data[0]["id"]

    # Save batch ID locally immediately, allowing
    # recovery after a partial upload or interruption.
    BATCH_INFO_FILE.parent.mkdir(
        parents=True, exist_ok=True
    )

    BATCH_INFO_FILE.write_text(
        json.dumps({
            "batch_id": batch_id,
            "state": "UPLOAD_STARTED",
            "source_file_hash": file_hash(MAPPED_FILE),
            "expected_rows": expected_rows,
        }, indent=2),
        encoding="utf-8"
    )

    print("\nImport batch created.")
    print("Batch ID:", batch_id)

    workbook = load_workbook(
        MAPPED_FILE,
        read_only=True,
        data_only=True
    )

    total_rows = 0
    uploaded_rows = 0
    total_amount = Decimal("0")
    total_qty = Decimal("0")
    channel_counts = Counter()
    month_counts = Counter()

    chunk = []

    try:
        for sheet in workbook.worksheets:
            iterator = sheet.iter_rows(values_only=True)
            first = next(iterator, None)

            if first is None:
                continue

            headers = [
                str(v).strip() if v is not None else ""
                for v in first
            ]

            missing = REQUIRED_COLUMNS - set(headers)

            if missing:
                raise ValueError(
                    "Missing columns: "
                    + ", ".join(sorted(missing))
                )

            index = {
                name: position
                for position, name in enumerate(headers)
                if name
            }

            for row in iterator:
                if not any(
                    v is not None and str(v).strip()
                    for v in row
                ):
                    continue

                total_rows += 1

                record, amount, qty = build_record(
                    row, index, total_rows, batch_id
                )

                chunk.append(record)

                total_amount += amount
                total_qty += qty

                channel_counts[record["channel"]] += 1
                month_counts[
                    record["transaction_date"][:7]
                ] += 1

                if len(chunk) >= CHUNK_SIZE:
                    upload_chunk(supabase, chunk)
                    uploaded_rows += len(chunk)
                    chunk = []

                    print(
                        f"Uploaded {uploaded_rows}/{expected_rows}"
                    )

        if chunk:
            upload_chunk(supabase, chunk)
            uploaded_rows += len(chunk)

        if total_rows != expected_rows:
            raise RuntimeError(
                "Source rows differ from DRY RUN"
            )

        if uploaded_rows != expected_rows:
            raise RuntimeError(
                "Uploaded row count mismatch"
            )

        # Store only aggregates in the local report.
        info = {
            "batch_id": batch_id,
            "state": "STAGED_PENDING_DB_VERIFICATION",
            "source_file_hash": file_hash(MAPPED_FILE),
            "expected_rows": expected_rows,
            "uploaded_rows": uploaded_rows,
            "nett_amount": str(total_amount),
            "nett_qty": str(total_qty),
            "channel_counts": dict(channel_counts),
            "month_counts": dict(month_counts),
        }

        BATCH_INFO_FILE.write_text(
            json.dumps(info, indent=2),
            encoding="utf-8"
        )

        print("\n===== STAGING UPLOAD RESULT =====")
        print("Batch ID:", batch_id)
        print("Uploaded Rows:", uploaded_rows)
        print("Status: PENDING DATABASE VERIFICATION")
        print("Live sales table: NOT CHANGED")
        print("Local report:", BATCH_INFO_FILE)

    except Exception:
        print("\nSTAGING UPLOAD FAILED OR INTERRUPTED")
        print("Batch ID:", batch_id)
        print("Existing live sales data was not replaced.")
        print(
            "Do not rerun --stage until the partial "
            "batch has been reviewed."
        )
        raise

    finally:
        workbook.close()


if __name__ == "__main__":
    main()
