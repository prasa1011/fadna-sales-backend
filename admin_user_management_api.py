"""FADNA admin-managed staff accounts; requires main.admin_db, auth_client, get_staff_profile.
Existing tables: staff_profiles(id,full_name,username,role,is_active),
channel_manager_assignments(user_id,channel,is_active),
sales_rep_assignments(user_id,channel,unit_code,is_active).
Supabase service role stays in server environment only.
"""
import logging
import re
import secrets
import string
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, field_validator

router = APIRouter(prefix='/sales/admin/users', tags=['Admin User Management'])
bearer = HTTPBearer(auto_error=False)
log = logging.getLogger(__name__)
ROLES = {'ADMIN','GM','CHANNEL_MANAGER','SUPERVISOR','SALES_REP','VIEWER'}
CHANNELS = {'GT','MT','SALON','ONLINE','INSTITUTE','OTHER'}

def db():
    from main import admin_db
    return admin_db

def fail(operation, message='User management database unavailable'):
    try: return operation()
    except HTTPException: raise
    except Exception:
        log.exception(message)
        raise HTTPException(503,message) from None

def ident(value):
    try: return str(UUID(value))
    except (ValueError,TypeError): raise HTTPException(422,'Invalid user ID') from None

def admin(credentials:HTTPAuthorizationCredentials=Depends(bearer)):
    from main import auth_client, get_staff_profile
    if not credentials or credentials.scheme.lower()!='bearer' or not credentials.credentials:
        raise HTTPException(401,'Authentication required')
    try:
        user=auth_client.auth.get_user(credentials.credentials).user
        if not user: raise ValueError('Missing authenticated user')
    except Exception: raise HTTPException(401,'Invalid or expired session') from None
    staff=fail(lambda:get_staff_profile(str(user.id)),'Staff profile unavailable')
    if not staff or not staff.get('is_active') or str(staff.get('role','')).upper() not in {'ADMIN','SUPER_ADMIN'}:
        raise HTTPException(403,'Admin access required')
    return {'user_id':str(user.id),'role':str(staff['role']).upper()}

def audit(actor,target,action,reason):
    fail(lambda:db().table('fadna_user_management_audit').insert({
        'actor_user_id':actor['user_id'],'target_user_id':target,
        'action':action,'reason':reason}).execute(),'Audit logging failed')

def profile(uid):
    records=fail(lambda:db().table('staff_profiles').select('*').eq('id',uid).limit(1).execute().data or [])
    if not records: raise HTTPException(404,'Staff profile not found')
    return {**records[0], 'user_id': records[0]['id']}

class CreateStaff(BaseModel):
    full_name:str=Field(min_length=2,max_length=160)
    username:str=Field(min_length=3,max_length=60)
    email:str=Field(min_length=5,max_length=254)
    role:str='SALES_REP'
    # Optional: when not supplied, generate the existing secure one-time password.
    # Manual password: at least 8 characters, no mandatory character classes.
    password:str|None=Field(default=None, min_length=8, max_length=128)
    @field_validator('full_name','username','email',mode='before')
    @classmethod
    def trim(cls,v): return v.strip() if isinstance(v,str) else v
    @field_validator('username')
    @classmethod
    def username_check(cls,v):
        if not re.fullmatch(r'[A-Za-z0-9._-]{3,60}',v): raise ValueError('Invalid username')
        return v
    @field_validator('email')
    @classmethod
    def email_check(cls,v):
        if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',v):raise ValueError('Invalid email')
        return v.lower()
    @field_validator('role')
    @classmethod
    def role_check(cls,v):
        v=v.strip().upper()
        if v not in ROLES:raise ValueError('Unsupported role')
        return v

class StaffUpdate(BaseModel):
    full_name:str|None=Field(default=None,min_length=2,max_length=160)
    username:str|None=Field(default=None,min_length=3,max_length=60)
    role:str|None=None
    is_active:bool|None=None
    reason:str=Field(min_length=5,max_length=500)
    @field_validator('role')
    @classmethod
    def role_check(cls,v):
        if v is not None and v.strip().upper() not in ROLES:raise ValueError('Unsupported role')
        return v.strip().upper() if v else v
    @field_validator('username')
    @classmethod
    def username_check(cls,v):
        if v is not None and not re.fullmatch(r'[A-Za-z0-9._-]{3,60}',v):raise ValueError('Invalid username')
        return v

class ManagerChannels(BaseModel):
    channels:list[str]=Field(min_length=1,max_length=6)
    reason:str=Field(min_length=5,max_length=500)
    @field_validator('channels')
    @classmethod
    def validate_channels(cls,items):
        values=[s.strip().upper() for s in items]
        if len(set(values))!=len(values) or not set(values).issubset(CHANNELS):raise ValueError('Invalid channels')
        return values

class SalesUnit(BaseModel):
    channel:str
    unit_code:str=Field(min_length=1,max_length=120)
    reason:str=Field(min_length=5,max_length=500)
    @field_validator('channel')
    @classmethod
    def validate_channel(cls,v):
        v=v.strip().upper()
        if v not in CHANNELS:raise ValueError('Invalid channel')
        return v
    @field_validator('unit_code')
    @classmethod
    def validate_unit(cls,v):
        v=v.strip()
        if not v:raise ValueError('Unit code missing')
        return v

@router.get('')
def list_users(limit:int=Query(300,ge=1,le=1000),_actor=Depends(admin)):
    result=[]
    for start in range(0,limit,100):
        end=min(start+99,limit-1)
        data=fail(lambda s=start,e=end:db().table('staff_profiles')
            .select('id,full_name,username,role,is_active')
            .order('full_name').range(s,e).execute().data or [])
        # Retain the user_id response field expected by existing Flutter UI.
        result.extend([{**row, 'user_id': row['id']} for row in data])
        if len(data)<end-start+1:break
    return {'users':result,'truncated':len(result)==limit}

@router.get('/{user_id}/assignments')
def read_assignments(user_id:str,_actor=Depends(admin)):
    uid=ident(user_id); profile(uid)
    managers=fail(lambda:db().table('channel_manager_assignments').select('channel,is_active').eq('user_id',uid).execute().data or [])
    reps=fail(lambda:db().table('sales_rep_assignments').select('channel,unit_code,is_active').eq('user_id',uid).execute().data or [])
    return {'manager_channels':managers,'rep_assignments':reps}

def new_password():
    # Secure initial password; never store it in staff_profiles or audit logs.
    pool = string.ascii_letters + string.digits + '!@#$%'
    while True:
        value = ''.join(secrets.choice(pool) for _ in range(18))
        if (any(c.islower() for c in value) and any(c.isupper() for c in value)
                and any(c.isdigit() for c in value) and any(c in '!@#$%' for c in value)):
            return value

@router.post('',status_code=201)
def create_user(item:CreateStaff,actor=Depends(admin)):
    exists=fail(lambda:db().table('staff_profiles').select('id').eq('username',item.username).limit(1).execute().data or [])
    if exists:raise HTTPException(409,'Username already exists')
    generated = item.password is None
    password = new_password() if generated else item.password
    # No invitation or email is sent. Supabase Admin create_user confirms email.
    try:
        created=db().auth.admin.create_user({'email':item.email,'password':password,'email_confirm':True}).user
        if created is None:raise ValueError('Missing created user')
        uid=str(created.id)
    except Exception:
        log.exception('Supabase Auth create_user failed')
        raise HTTPException(502,'Could not create Auth account; check email duplication/Auth configuration') from None
    record={'id':uid,'full_name':item.full_name,'username':item.username,'role':item.role,'is_active':False}
    try:
        db().table('staff_profiles').insert(record).execute()
    except Exception:
        log.exception('Staff profile insertion failed; attempting Auth rollback')
        try:
            db().auth.admin.delete_user(uid)
        except Exception:
            log.exception('Auth rollback failed; inspect Supabase Auth for orphaned user')
        raise HTTPException(503,'Could not create staff profile; inspect backend logs') from None
    # Do not remove a successfully created user because an audit insert failed.
    # Log the audit error and return an explicit warning to the admin.
    audit_warning = None
    try:
        audit(actor,uid,'USER_CREATED',f'Admin created {item.role}, inactive; no email invitation')
    except HTTPException:
        log.exception('User created, but audit insertion failed')
        audit_warning = 'Account created; audit insertion failed. Check audit table.'
    # Password is returned once to ADMIN over HTTPS; do not log or retain.
    return {'status':'CREATED_INACTIVE','user':{**record,'user_id':uid},
            'temporary_password': password if generated else None,
            'password_mode':'GENERATED' if generated else 'MANUAL',
            'message':'User created inactive. Assign access and activate; share password securely.',
            'warning':audit_warning}

@router.get('/available-units')
def available_units(_actor=Depends(admin)):
    from test_google_sheets import connect_to_google_sheets, read_monthly_targets
    from target_calculator import calculate_targets
    try:
        payload=calculate_targets(read_monthly_targets(connect_to_google_sheets()))
        items=payload.get('units')
        if not isinstance(items,list):raise ValueError('units not a list')
    except Exception:
        log.exception('Cannot read Target Sheet rep/units')
        raise HTTPException(503,'Google Target Sheet sales units unavailable') from None
    values={}
    for item in items:
        if not isinstance(item,dict):continue
        unit=str(item.get('unit_code') or '').strip()
        original_channel=str(item.get('channel') or '').strip().upper()
        if not unit:continue
        # SL- names are Salon reps, regardless of older sheet colour classifications.
        channel='SALON' if unit.upper().startswith('SL-') else original_channel
        if channel not in CHANNELS:continue
        if channel == 'SALON' and not unit.upper().startswith('SL-'):continue
        values[(channel,unit.upper())]={'channel':channel,'unit_code':unit,
            'label':unit, 'unit_type':'SALON_REP' if channel=='SALON' and unit.upper().startswith('SL-') else 'SALES_UNIT'}
    return {'units':sorted(values.values(),key=lambda v:(v['channel'],v['unit_code'].upper())),
            'source':'GOOGLE_TARGET_SHEET'}

class UnitPair(BaseModel):
    channel:str
    unit_code:str=Field(min_length=1,max_length=120)
    @field_validator('channel')
    @classmethod
    def validate_channel(cls,v):
        v=v.strip().upper()
        if v not in CHANNELS:raise ValueError('Invalid channel')
        return v
    @field_validator('unit_code')
    @classmethod
    def validate_unit(cls,v):
        return v.strip()

class RepAssignments(BaseModel):
    assignments:list[UnitPair]=Field(min_length=1,max_length=100)
    reason:str=Field(min_length=5,max_length=500)

@router.put('/{user_id}/rep-assignments')
def assign_multiple_reps(user_id:str,item:RepAssignments,actor=Depends(admin)):
    uid=ident(user_id)
    if profile(uid).get('role') not in {'SALES_REP','SALES_REPRESENTATIVE'}:
        raise HTTPException(409,'SALES_REP role required')
    # Every selected pair must exist in live Target Sheet; no typed arbitrary ERP ids.
    available=available_units(actor)['units']
    permitted={(r['channel'],r['unit_code'].strip().upper()) for r in available}
    pairs=[(r.channel,r.unit_code.strip().upper()) for r in item.assignments]
    if len(set(pairs))!=len(pairs) or not set(pairs).issubset(permitted):
        raise HTTPException(422,'One or more assignments are duplicate or not in Target Sheet')
    # Keep inactive throughout the reassignment. Database must have unique(user_id,channel,unit_code)
    # rather than user_id-only PK (see schema migration).
    fail(lambda:db().table('staff_profiles').update({'is_active':False}).eq('id',uid).execute())
    fail(lambda:db().table('sales_rep_assignments').update({'is_active':False}).eq('user_id',uid).execute())
    try:
        for record in item.assignments:
            existing=(db().table('sales_rep_assignments').select('user_id')
                .eq('user_id',uid).eq('channel',record.channel)
                .eq('unit_code',record.unit_code).limit(1).execute().data or [])
            if existing:
                db().table('sales_rep_assignments').update({'is_active':True}).eq('user_id',uid).eq('channel',record.channel).eq('unit_code',record.unit_code).execute()
            else:
                db().table('sales_rep_assignments').insert({'user_id':uid,'channel':record.channel,
                    'unit_code':record.unit_code,'is_active':True}).execute()
    except Exception:
        log.exception('Multiple rep assignment incomplete; account remains inactive')
        raise HTTPException(503,'Rep assignment incomplete: check multi-assignment schema; user kept inactive') from None
    audit(actor,uid,'REP_ASSIGNMENTS',f'{item.reason} | {len(item.assignments)} pairs')
    return {'status':'SAVED_INACTIVE','count':len(item.assignments),'message':'Activate user after verifying assignments'}

@router.patch('/{user_id}')
def modify_user(user_id:str,item:StaffUpdate,actor=Depends(admin)):
    uid=ident(user_id); old=profile(uid)
    if old.get('role')=='SUPER_ADMIN':raise HTTPException(403,'SUPER_ADMIN changes require separate provisioning')
    changes=item.model_dump(exclude_none=True,exclude={'reason'})
    if not changes:raise HTTPException(422,'No changes provided')
    if uid==actor['user_id'] and (changes.get('is_active') is False or 'role' in changes):
        raise HTTPException(409,'Cannot change your own role or deactivate yourself')
    resulting_role=changes.get('role',old.get('role'))
    # Role changes cannot implicitly retain prior privileges or wrong assignment.
    if 'role' in changes and changes['role'] != old.get('role'):
        changes['is_active']=False
    if changes.get('is_active') is True and resulting_role == 'SUPERVISOR':
        from supervisor_api import validate_saved_supervisor_policy
        validate_saved_supervisor_policy(uid)
    if changes.get('is_active') is True and resulting_role in {'CHANNEL_MANAGER','SALES_REP','SALES_REPRESENTATIVE'}:
        table='channel_manager_assignments' if resulting_role=='CHANNEL_MANAGER' else 'sales_rep_assignments'
        links=fail(lambda:db().table(table).select('user_id').eq('user_id',uid).eq('is_active',True).limit(1).execute().data or [])
        if not links:raise HTTPException(409,'Assign an active channel or rep unit before activation')
    fail(lambda:db().table('staff_profiles').update(changes).eq('id',uid).execute(),'Could not modify user')
    audit(actor,uid,'USER_UPDATED',item.reason)
    return {'status':'UPDATED','user':profile(uid)}

@router.put('/{user_id}/manager-channels')
def assign_manager(user_id:str,item:ManagerChannels,actor=Depends(admin)):
    uid=ident(user_id)
    if profile(uid).get('role')!='CHANNEL_MANAGER':raise HTTPException(409,'CHANNEL_MANAGER role required')
    # Fail closed: changes leave user inactive until an explicit reactivation.
    fail(lambda:db().table('staff_profiles').update({'is_active':False}).eq('id',uid).execute())
    fail(lambda:db().table('channel_manager_assignments').update({'is_active':False}).eq('user_id',uid).execute())
    try:
        for channel in item.channels:
            previous=db().table('channel_manager_assignments').select('channel').eq('user_id',uid).eq('channel',channel).limit(1).execute().data or []
            if previous:db().table('channel_manager_assignments').update({'is_active':True}).eq('user_id',uid).eq('channel',channel).execute()
            else:db().table('channel_manager_assignments').insert({'user_id':uid,'channel':channel,'is_active':True}).execute()
    except Exception:
        log.exception('Channel assignment incomplete; user remains inactive')
        raise HTTPException(503,'Assignment incomplete; user kept inactive') from None
    audit(actor,uid,'MANAGER_CHANNELS',item.reason)
    return {'status':'SAVED_INACTIVE','message':'Review channels and activate user'}

class SetUserPassword(BaseModel):
    password: str = Field(min_length=8, max_length=128)
    reason: str = Field(default='Admin manually changed user password', min_length=5, max_length=500)

@router.post('/{user_id}/password-reset')
def reset_password(user_id: str, item: SetUserPassword, actor=Depends(admin)):
    """Admin sets a chosen password for an existing staff user in Supabase Auth."""
    uid = ident(user_id)
    profile(uid)
    try:
        db().auth.admin.update_user_by_id(uid, {'password': item.password})
    except Exception:
        log.exception('Auth password update failed')
        raise HTTPException(502, 'Could not update user password') from None
    # Never audit, return, or store the password itself.
    audit(actor, uid, 'PASSWORD_SET', item.reason)
    return {'status': 'UPDATED', 'message': 'Password updated successfully'}
