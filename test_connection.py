
import os
import sys

from dotenv import load_dotenv
from supabase import create_client

# Read credentials from backend/.env
load_dotenv()

supabase_url = os.getenv("SUPABASE_URL")
supabase_key = os.getenv("SUPABASE_SECRET_KEY")

if not supabase_url or not supabase_key:
    print("ERROR: Supabase credentials are missing.")
    print("Please check your .env file.")
    sys.exit(1)

try:
    supabase = create_client(
        supabase_url,
        supabase_key,
    )

    response = (
        supabase.table("sales_units")
        .select("id")
        .limit(1)
        .execute()
    )

    print("=" * 45)
    print("FADNA SALES ANALYTICS")
    print("Supabase Connection: SUCCESS")
    print("Table: sales_units")
    print("Database Query: SUCCESS")
    print("Rows fetched:", len(response.data))
    print("=" * 45)

except Exception as error:
    print("Supabase Connection: FAILED")
    print("Error type:", type(error).__name__)
    print("Details:", str(error))
    sys.exit(1)
