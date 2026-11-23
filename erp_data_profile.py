
from pathlib import Path
from collections import Counter
from openpyxl import load_workbook

BASE_DIR = Path(__file__).resolve().parent
RAW_DIR = BASE_DIR / "local_data" / "raw"

REQUIRED_COLUMNS = [
    "Category", "Code", "Customer", "Date",
    "DocumentNo", "InvoiceCategory", "Month",
    "NettAmount", "NettQty", "Product",
    "Region", "Rep", "Route", "Source", "Year",
]


def main():
    files = sorted(RAW_DIR.glob("*.xlsx"))

    if not files:
        print("ERROR: No XLSX file found.")
        return

    if len(files) > 1:
        print("Multiple files found. Inspecting first file.")

    workbook = load_workbook(
        files[0],
        read_only=True,
        data_only=True,
    )

    try:
        for sheet in workbook.worksheets:
            print("\n=================================")
            print("SHEET:", sheet.title)
            print("=================================")

            rows = sheet.iter_rows(values_only=True)
            first_row = next(rows, None)

            if first_row is None:
                print("Empty worksheet.")
                continue

            headers = [
                str(value).strip() if value is not None
                else ""
                for value in first_row
            ]

            missing = [
                column for column in REQUIRED_COLUMNS
                if column not in headers
            ]

            if missing:
                print("Missing Headers:", missing)
                print("Check whether headers start on row 1.")
                continue

            indices = {
                name: headers.index(name)
                for name in REQUIRED_COLUMNS
            }

            total_rows = 0
            empty_counts = Counter()
            invoice_types = Counter()
            sources = Counter()
            date_types = Counter()
            negative_amounts = 0
            negative_quantities = 0

            for row in rows:
                if not any(
                    value is not None and str(value).strip()
                    for value in row
                ):
                    continue

                total_rows += 1

                def get_value(column):
                    index = indices[column]
                    return row[index] if index < len(row) else None

                for column in REQUIRED_COLUMNS:
                    value = get_value(column)

                    if value is None or str(value).strip() == "":
                        empty_counts[column] += 1

                invoice_types[
                    str(get_value("InvoiceCategory")).strip()
                ] += 1

                sources[
                    str(get_value("Source")).strip()
                ] += 1

                date_types[
                    type(get_value("Date")).__name__
                ] += 1

                for column in ["NettAmount", "NettQty"]:
                    value = get_value(column)

                    try:
                        if isinstance(value, bool):
                            continue

                        numeric = float(
                            str(value).replace(",", "").strip()
                        )

                        if numeric < 0:
                            if column == "NettAmount":
                                negative_amounts += 1
                            else:
                                negative_quantities += 1

                    except (TypeError, ValueError):
                        pass

            print("Total Data Rows:", total_rows)
            print("Missing Values:", dict(empty_counts))
            print("Invoice Categories:", dict(invoice_types))
            print("Sources:", dict(sources))
            print("Date Types:", dict(date_types))
            print("Negative Amount Rows:", negative_amounts)
            print("Negative Quantity Rows:", negative_quantities)

    finally:
        workbook.close()


if __name__ == "__main__":
    main()
