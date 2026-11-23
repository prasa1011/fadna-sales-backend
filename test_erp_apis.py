
from integrations.erp_clients import (
    API_SOURCES,
    fetch_source,
)

for source_name in API_SOURCES:
    print(f"\n===== {source_name} =====")

    try:
        result = fetch_source(source_name)

        print("Connection: SUCCESS")
        print("Records:", result["record_count"])
        print("Columns:", result["columns"])

    except Exception as error:
        print("Connection: FAILED")
        print("Error Type:", type(error).__name__)
        print("Reason:", str(error))
