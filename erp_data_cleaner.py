from pathlib import Path
from datetime import datetime, date
from collections import Counter
from decimal import Decimal, InvalidOperation
from openpyxl import load_workbook, Workbook

BASE = Path(__file__).resolve().parent / "local_data"
RAW = BASE / "raw"
CLEANED = BASE / "cleaned"
REVIEW = BASE / "review"

HEADERS = [
    "Category", "Code", "Customer", "Date",
    "DocumentNo", "InvoiceCategory", "Month",
    "NettAmount", "NettQty", "Product", "Region",
    "Rep", "Route", "Source", "Year"
]

CLEANED.mkdir(parents=True, exist_ok=True)
REVIEW.mkdir(parents=True, exist_ok=True)


def parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None

    value = value.strip()
    formats = [
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%d-%b-%Y",
        "%d-%B-%Y",
    ]

    for fmt in formats:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    return None


def parse_decimal(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        text = str(value).strip().replace(",", "")
        amount = Decimal(text)
        if not amount.is_finite():
            return None
        return amount
    except (InvalidOperation, ValueError):
        return None


def previous_month(year, month):
    return (year - 1, 12) if month == 1 else (year, month - 1)


def last_n_months(today, count=3):
    """Current calendar month and preceding count-1 calendar months."""
    year, month = today.year, today.month
    months = set()
    for _ in range(count):
        months.add((year, month))
        year, month = previous_month(year, month)
    return months


def export_rows(path, rows, headers):
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Sheet1")
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    book.save(path)


def main():
    files = sorted(
        file for file in RAW.glob("*.xlsx")
        if not file.name.startswith("~$")
    )

    if len(files) != 1:
        print("ERROR: Expected exactly one ERP XLSX file.")
        print("Detected files:", [f.name for f in files])
        return

    today = date.today()
    valid_months = last_n_months(today, count=3)

    workbook = load_workbook(
        files[0],
        read_only=True,
        data_only=True
    )

    clean_rows = []
    review_rows = []
    stats = Counter()

    try:
        for sheet in workbook.worksheets:
            iterator = sheet.iter_rows(values_only=True)
            header_row = next(iterator, None)

            if not header_row:
                continue

            headers = [
                str(v).strip() if v is not None else ""
                for v in header_row
            ]

            missing = [h for h in HEADERS if h not in headers]
            if missing:
                print(f"Skipping sheet with missing headers: {missing}")
                continue

            indices = {h: headers.index(h) for h in HEADERS}

            for excel_row, row in enumerate(iterator, start=2):
                if not any(v is not None for v in row):
                    continue

                stats["total_rows"] += 1
                record = [
                    row[indices[h]] if indices[h] < len(row) else None
                    for h in HEADERS
                ]

                data = dict(zip(HEADERS, record))
                parsed_date = parse_date(data["Date"])

                if parsed_date is None:
                    stats["invalid_date"] += 1
                    review_rows.append(
                        [sheet.title, excel_row, "Invalid Date"] + record
                    )
                    continue

                if (parsed_date.year, parsed_date.month) not in valid_months:
                    stats["outside_period"] += 1
                    continue

                rep = " ".join(str(data["Rep"] or "").upper().split())

                if rep in {"DISTRIBUTOR", "SAMPLE/ GIFTS"}:
                    stats["excluded_rep"] += 1
                    continue

                amount = parse_decimal(data["NettAmount"])

                if amount is None:
                    stats["invalid_amount"] += 1
                    review_rows.append(
                        [sheet.title, excel_row, "Invalid NettAmount"] + record
                    )
                    continue

                if amount == 0:
                    stats["zero_amount"] += 1
                    continue

                # Negative amounts are retained because they may represent returns.
                data["Date"] = parsed_date.isoformat()
                data["Month"] = parsed_date.month
                data["Year"] = parsed_date.year
                data["Rep"] = rep
                data["NettAmount"] = float(amount)

                clean_rows.append([data[h] for h in HEADERS])
                stats["cleaned_rows"] += 1

        export_rows(CLEANED / "cleaned_sales.xlsx", clean_rows, HEADERS)
        export_rows(
            REVIEW / "review_required.xlsx",
            review_rows,
            ["Sheet", "ExcelRow", "Reason"] + HEADERS
        )

        print("\n===== FADNA DATA CLEANING RESULT =====")
        print("Period:", sorted(valid_months))
        for key, value in stats.items():
            print(f"{key}: {value}")

        print("\nCleaned file: local_data/cleaned/cleaned_sales.xlsx")
        print("Review file: local_data/review/review_required.xlsx")
        print("Original ERP Excel file is unchanged.")

    finally:
        workbook.close()


if __name__ == "__main__":
    main()
