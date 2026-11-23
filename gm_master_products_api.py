"""Read-only Master Product list for authorized management dashboards.

Does not expose admin mapping rules or any write operations.
Register in main.py: app.include_router(gm_master_products_router)
"""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

router = APIRouter(prefix='/sales/management', tags=['Management Read Only'])
_bearer = HTTPBearer(auto_error=False)


def _management(credentials: HTTPAuthorizationCredentials = Depends(_bearer)):
    from main import auth_client, get_staff_profile
    if credentials is None or credentials.scheme.lower() != 'bearer':
        raise HTTPException(status_code=401, detail='Authentication required')
    try:
        result = auth_client.auth.get_user(credentials.credentials)
        user = result.user
        if user is None:
            raise ValueError('Missing user')
    except Exception:
        raise HTTPException(status_code=401, detail='Invalid session') from None
    try:
        staff = get_staff_profile(str(user.id))
    except Exception:
        raise HTTPException(status_code=503, detail='Staff profile service unavailable') from None
    if not staff or not staff.get('is_active') or staff.get('role') not in {'ADMIN', 'SUPER_ADMIN', 'GM'}:
        raise HTTPException(status_code=403, detail='Management role required')
    return staff


@router.get('/master-products')
def management_master_products(_staff=Depends(_management)):
    from main import admin_db
    try:
        result = (admin_db.table('fadna_master_products')
                  .select('product_key,display_name,is_active')
                  .eq('is_active', True)
                  .order('product_key')
                  .execute())
    except Exception:
        raise HTTPException(status_code=503, detail='Master products temporarily unavailable') from None
    return {'products': result.data or []}
