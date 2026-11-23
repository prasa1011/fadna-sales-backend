
import os
import logging
from contextlib import asynccontextmanager
from product_performance import router as product_performance_router
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from supabase import create_client
from sales_unit_performance import router as sales_unit_performance_router
from admin_product_mapping_api import router as admin_mapping_router
from test_google_sheets import (
    connect_to_google_sheets,
    read_monthly_targets,
)
from admin_bulk_mapping_api import router as bulk_mapping_router
from target_calculator import calculate_targets
from sales_analytics import router as sales_router
from channel_mtd_comparison import router as channel_mtd_router
from channel_manager_api import router as channel_manager_router
from channel_manager_rep_api import router as channel_manager_rep_router
from sales_rep_api import router as sales_rep_router
from admin_master_products_api import router as master_products_router
from gm_master_products_api import router as gm_master_products_router
from admin_user_management_api import router as admin_user_management_router
from supervisor_api import router as supervisor_router



# =====================================================
# 1. ENVIRONMENT CONFIGURATION
# =====================================================

load_dotenv()
log = logging.getLogger("fadna.auth")

SUPABASE_URL = os.getenv("SUPABASE_URL")
SECRET_KEY = os.getenv("SUPABASE_SECRET_KEY")
PUBLIC_KEY = os.getenv("SUPABASE_PUBLISHABLE_KEY")

if not all([SUPABASE_URL, SECRET_KEY, PUBLIC_KEY]):
    raise RuntimeError(
        "Missing Supabase settings in backend/.env"
    )


# =====================================================
# 2. SUPABASE CLIENTS
# =====================================================

# Server-side database operations.
# Never expose this key to Flutter.
admin_db = create_client(
    SUPABASE_URL,
    SECRET_KEY
)

# Supabase Auth operations.
auth_client = create_client(
    SUPABASE_URL,
    PUBLIC_KEY
)


# =====================================================
# 3. FASTAPI APPLICATION
# =====================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    print("FADNA Backend Started")
    yield
    print("FADNA Backend Stopped")


app = FastAPI(
    title="FADNA Sales Analytics API",
    description=(
        "Secure FADNA Sales Analytics, "
        "Authentication and Live Targets API"
    ),
    version="1.1.0",
    lifespan=lifespan,
)
app.include_router(sales_unit_performance_router)
app.include_router(product_performance_router)
app.include_router(channel_manager_router)
app.include_router(channel_manager_rep_router)
app.include_router(sales_rep_router)
app.include_router(admin_mapping_router)
app.include_router(bulk_mapping_router)
app.include_router(master_products_router)
app.include_router(gm_master_products_router)
app.include_router(admin_user_management_router)
app.include_router(supervisor_router)

# =====================================================
# 4. CORS CONFIGURATION
# =====================================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "http://localhost:9090",
        "http://127.0.0.1:9090",
        "http://192.168.1.122:9090",
    ],
    allow_credentials=False,
    allow_methods=[
        "GET",
        "POST",
         "PUT",
         "PATCH", 
         "DELETE",
        "OPTIONS",
    ],
    allow_headers=[
        "Authorization",
        "Content-Type",
           "Accept",
    ],
)


# =====================================================
# 5. SECURITY
# =====================================================

bearer_scheme = HTTPBearer(
    auto_error=False
)


def get_verified_staff(
    credentials: HTTPAuthorizationCredentials = Depends(
        bearer_scheme
    ),
):
    """
    Validate the Supabase JWT and resolve the
    active staff profile.

    This dependency is shared by protected APIs.
    """

    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required"
        )

    if credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=401,
            detail="Invalid authorization scheme"
        )

    token = credentials.credentials.strip()

    if not token:
        raise HTTPException(
            status_code=401,
            detail="Authentication required"
        )

    # Validate the access token with Supabase Auth.
    try:
        response = auth_client.auth.get_user(token)
        user = response.user

        if user is None:
            raise ValueError("Missing authenticated user")

    except Exception:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired session"
        )

    # Resolve the authenticated staff profile.
    try:
        staff = get_staff_profile(str(user.id))

    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Profile service unavailable"
        )

    if not staff or not staff.get("is_active"):
        raise HTTPException(
            status_code=403,
            detail="Staff account not authorized"
        )

    return staff


def require_management_role(
    staff: dict = Depends(get_verified_staff)
):
    """
    Allow only management-level users to access
    company-wide analytics and targets.
    """

    allowed_roles = {
        "SUPER_ADMIN",
        "ADMIN",
        "GM",
         'CHANNEL_MANAGER',
        'SUPERVISOR',
        'SALES_REP',
    }

    if staff.get("role") not in allowed_roles:
        raise HTTPException(
            status_code=403,
            detail="Access denied"
        )

    return staff


# =====================================================
# 6. REQUEST MODELS
# =====================================================

class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=16, max_length=4096)


class LoginRequest(BaseModel):
    username: str = Field(
        min_length=3,
        max_length=50
    )
    password: str = Field(
        min_length=1
    )


# =====================================================
# 7. STAFF PROFILE LOOKUP
# =====================================================

def get_staff_profile(user_id: str):
    """
    staff_profiles.id corresponds to
    Supabase Auth user.id.
    """

    response = (
        admin_db.table("staff_profiles")
        .select(
            "id, username, full_name, role, is_active"
        )
        .eq("id", user_id)
        .limit(1)
        .execute()
    )

    if not response.data:
        return None

    return response.data[0]


# =====================================================
# 8. GENERAL ENDPOINTS
# =====================================================

@app.get("/")
def home():
    return {
        "application": "FADNA Sales Analytics",
        "status": "running",
    }


@app.get("/health")
def health():
    return {
        "status": "healthy"
    }


# =====================================================
# 9. AUTHENTICATION - LOGIN
# =====================================================

@app.post("/auth/login")
def login(data: LoginRequest):
    """Sign in existing or newly provisioned staff without sharing mutable Auth sessions."""
    identifier = data.username.strip()
    invalid_login = HTTPException(status_code=401, detail="Invalid username or password")

    # Resolve either staff username or the email attached to its Auth account.
    # Never log incoming password, email, tokens or the resulting session.
    try:
        result = (admin_db.table("staff_profiles")
                  .select("id,username,is_active")
                  .ilike("username", identifier)
                  .limit(1).execute())
    except Exception:
        log.exception("Login: staff profile lookup failed")
        raise HTTPException(503, "Authentication service unavailable") from None

    account = None
    profile = result.data[0] if result.data else None
    if profile is None and "@" in identifier:
        # The legacy login field was username-only. For email input, the Auth
        # admin lookup is used to find the matching account, then its staff record.
        # A paginated Auth list must be exhausted to avoid missing later users.
        try:
            auth_user = None
            page = 1
            while page <= 50:
                listed = admin_db.auth.admin.list_users(page=page, per_page=100)
                users = listed if isinstance(listed, list) else getattr(listed, "users", [])
                auth_user = next((u for u in users if (u.email or "").casefold() == identifier.casefold()), None)
                if auth_user or len(users) < 100:
                    break
                page += 1
            if auth_user:
                found = (admin_db.table("staff_profiles").select("id,username,is_active")
                         .eq("id",str(auth_user.id)).limit(1).execute())
                profile = found.data[0] if found.data else None
                account = auth_user
        except Exception:
            log.exception("Login: email lookup failed")
            raise HTTPException(503,"Authentication service unavailable") from None

    if not profile:
        log.info("Login rejected: no staff profile for identifier")
        raise invalid_login
    if not profile.get("is_active"):
        log.info("Login rejected: staff account inactive (user_id=%s)",profile["id"])
        raise invalid_login

    user_id = str(profile["id"])
    if account is None:
        try:
            response = admin_db.auth.admin.get_user_by_id(user_id)
            account = response.user
        except Exception:
            log.exception("Login: Supabase Auth lookup failed (user_id=%s)",user_id)
            raise HTTPException(503,"Authentication service unavailable") from None
    if not account or not account.email:
        log.warning("Login rejected: no linked Auth email (user_id=%s)",user_id)
        raise invalid_login

    # IMPORTANT: Do not sign in using shared global auth_client. GoTrue stores
    # mutable session state in the client; every password login gets its own client.
    try:
        sign_in_client = create_client(SUPABASE_URL, PUBLIC_KEY)
        auth_response = sign_in_client.auth.sign_in_with_password({
            "email": account.email,
            "password": data.password,
        })
    except Exception as exc:
        # Only structured error metadata, never passwords, tokens or exception text.
        log.warning("Login: Supabase password authentication rejected (user_id=%s, error_type=%s, status=%s, code=%s)",
                    user_id, type(exc).__name__,getattr(exc,"status",None),getattr(exc,"code",None))
        raise invalid_login from None

    session = auth_response.session
    authenticated_user = auth_response.user
    if not session or not authenticated_user:
        log.warning("Login: no Supabase session returned (user_id=%s)", user_id)
        raise invalid_login
    if str(authenticated_user.id) != user_id:
        log.error("Login: authenticated Auth ID and staff profile ID differ (user_id=%s)",user_id)
        raise invalid_login

    try:
        staff = get_staff_profile(user_id)
    except Exception:
        log.exception("Login: staff profile retrieval failed (user_id=%s)",user_id)
        raise HTTPException(503, "Profile service unavailable") from None
    if not staff or not staff.get("is_active"):
        raise invalid_login

    return {
        "status": "success",
        "access_token": session.access_token,
        "refresh_token": session.refresh_token,
        "token_type": "bearer",
        "expires_in": session.expires_in,
        "user": {
            "id": staff["id"], "username": staff["username"],
            "full_name": staff["full_name"], "role": staff["role"],
        },
    }


# =====================================================
# 9B. REFRESH SESSION
# =====================================================

@app.post("/auth/refresh")
def refresh_session(data: RefreshRequest):
    # A separate client avoids sharing mutable auth session state
    # between simultaneous backend requests.
    try:
        refresh_auth = create_client(SUPABASE_URL, PUBLIC_KEY)
        response = refresh_auth.auth.refresh_session(data.refresh_token)
        session = response.session
        user = response.user
        if session is None or user is None:
            raise ValueError("No refreshed session")
    except Exception:
        raise HTTPException(status_code=401, detail="Session refresh failed")

    try:
        staff = get_staff_profile(str(user.id))
    except Exception:
        raise HTTPException(status_code=503, detail="Profile service unavailable")

    if not staff or not staff.get("is_active"):
        raise HTTPException(status_code=403, detail="Staff account not authorized")

    return {
        "status": "success",
        "access_token": session.access_token,
        "refresh_token": session.refresh_token,
        "expires_in": session.expires_in,
    }


# =====================================================
# 10. AUTHENTICATION - CURRENT USER
# =====================================================

@app.get("/auth/me")
def get_current_user(
    current_user: dict = Depends(get_verified_staff)
):
    """
    Return details of the authenticated user.
    """

    return {
        "id": current_user["id"],
        "username": current_user["username"],
        "full_name": current_user["full_name"],
        "role": current_user["role"],
        "is_active": current_user["is_active"],
    }


# =====================================================
# 11. LIVE GOOGLE SHEETS TARGETS API
# =====================================================

@app.get("/targets/summary")
def get_targets_summary(
    current_user: dict = Depends(
        require_management_role
    )
):
    """
    Retrieve and calculate live targets
    from the configured Google Sheet.
    """

    try:
        service = connect_to_google_sheets()

        rows = read_monthly_targets(service)

        result = calculate_targets(rows)

        return {
            "status": "success",
            "source": "Google Sheets",
            "sheet": "Sheet1",
            "fetched_at": result["fetched_at"],
            "summary": result["summary"],
            "channels": result["channels"],
            "products": result["products"],
            "units": result["units"],
            "validation": {
                "warning_count": len(
                    result["warnings"]
                ),
                "warnings": result["warnings"],
            },
        }

    except Exception as error:
        print(
            "TARGET API ERROR:",
            type(error).__name__
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "Target data is temporarily unavailable"
            )
        ) from error


# =====================================================
# 12. SALES ANALYTICS ROUTER
# =====================================================

app.include_router(sales_router)
app.include_router(channel_mtd_router)


# =====================================================
# END OF MAIN.PY
# =====================================================
