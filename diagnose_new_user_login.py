"""Run inside the backend folder with the existing .env. No password is printed or saved."""
import os
from getpass import getpass
from dotenv import load_dotenv
from supabase import create_client

load_dotenv()
url = os.getenv('SUPABASE_URL')
public_key = os.getenv('SUPABASE_PUBLISHABLE_KEY')
if not url or not public_key:
    raise SystemExit('Missing SUPABASE_URL or SUPABASE_PUBLISHABLE_KEY in backend/.env')

email = input('Supabase Auth email for newly created account: ').strip()
password = getpass('Password (input hidden): ')
if not email or not password:
    raise SystemExit('Email and password required')

try:
    client = create_client(url, public_key)
    result = client.auth.sign_in_with_password({'email':email,'password':password})
    if result.user and result.session:
        print('PASS: Supabase Auth accepted the password. If FADNA login still fails, inspect username mapping/login code.')
    else:
        print('FAIL: Supabase returned no authenticated session.')
except Exception as exc:
    print('FAIL: Supabase Auth rejected this sign-in.')
    print('Error class:',type(exc).__name__)
    print('Status:',getattr(exc,'status',None))
    print('Code:',getattr(exc,'code',None))
    # Intentionally do not expose password, token, or raw exception contents.
