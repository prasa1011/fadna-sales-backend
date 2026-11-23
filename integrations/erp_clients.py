
import os
import csv
import io
import httpx

from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

API_SOURCES = {
    "ERP_API_1": "ERP_API_1_URL",
    "ERP_API_2": "ERP_API_2_URL",
}


def fetch_source(source_name):
    if source_name not in API_SOURCES:
        raise ValueError("Unknown ERP source")

    url = os.getenv(API_SOURCES[source_name], "").strip()

    if not url:
        raise RuntimeError("ERP API URL missing")

    with httpx.Client(timeout=120.0) as client:
        response = client.get(
            url,
            headers={"Accept": "text/csv"},
            follow_redirects=False,
        )
        response.raise_for_status()

        if response.is_redirect:
            raise RuntimeError("Unexpected API redirect")

        content_type = response.headers.get(
            "content-type", ""
        ).lower()

        if "csv" not in content_type:
            raise RuntimeError("ERP API did not return CSV")

        # Decode CSV using declared encoding, otherwise UTF-8
        encoding = response.encoding or "utf-8-sig"
        text = response.content.decode(encoding, errors="strict")

        reader = csv.DictReader(io.StringIO(text))

        if not reader.fieldnames:
            raise RuntimeError("CSV headers missing")

        records = list(reader)

        return {
            "source": source_name,
            "columns": reader.fieldnames,
            "record_count": len(records),
            "records": records,
        }
