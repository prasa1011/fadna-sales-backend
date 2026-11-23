
from test_google_sheets import (
    connect_to_google_sheets,
    read_monthly_targets,
)

def main():
    service = connect_to_google_sheets()
    rows = read_monthly_targets(service)

    print("\n========== GOOGLE SHEET STRUCTURE ==========")

    for index, row in enumerate(rows, start=1):
        first_column = str(row[0]) if row else ""

        print(
            f"Row {index:02d} | "
            f"Columns: {len(row):02d} | "
            f"First Column: {first_column}"
        )

    print("\n========== HEADERS ==========")

    if rows:
        for index, value in enumerate(rows[0], start=1):
            print(f"Column {index}: {value}")

    print("\n============================================")


if __name__ == "__main__":
    main()

