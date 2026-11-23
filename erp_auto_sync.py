"""FADNA cautious ERP sync: default dry-run, optional atomic additions-only promotion.
Only supports Sep-Oct 2026 snapshot. Fail closed on changed/deleted row versions.
Uses existing api_preview_pipeline.py and stage_erp_sales.py. Never expose credentials.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path
from decimal import Decimal

import httpx
from dotenv import load_dotenv
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT / 'local_data' / 'api_preview'
load_dotenv(ROOT / '.env')
SOURCES = ('ERP_API_1','ERP_API_2')
BATCH_RE = re.compile(r'Batch ID:\s*([0-9a-f-]{36})',re.I)

def run_script(name, input_text=None):
    p = subprocess.run([sys.executable, '-u', str(ROOT/name)], cwd=ROOT,
                       input=input_text, text=True, capture_output=True)
    out = p.stdout + ('\n'+p.stderr if p.stderr else '')
    # Do not print responses with possible sensitive HTTP payloads.
    if p.returncode:
        raise RuntimeError(f'{name} exited {p.returncode}; review terminal logs locally')
    return out

def load_preview():
    p = PREVIEW / 'api_preview_report.json'
    r = json.loads(p.read_text(encoding='utf-8'))
    if r.get('status') != 'PASS':
        raise RuntimeError('Preview is not PASS')
    counts = {s:int(r['sources'][s]['counts'].get('mapped',0)) for s in SOURCES}
    if any(x < 1 for x in counts.values()):
        raise RuntimeError('One ERP source returned no mapped records')
    if sum(counts.values()) < 10000:
        raise RuntimeError('Unexpectedly small preview; refusing sync')
    if r.get('periods') != ['2026-09','2026-10']:
        raise RuntimeError('Unexpected period: requires Sep-Oct 2026 snapshot')
    wb = load_workbook(PREVIEW/'api_mapped.xlsx',read_only=True,data_only=True)
    try:
        sheet=wb.active; rows=sheet.iter_rows(values_only=True)
        header=list(next(rows)); ix={name:header.index(name) for name in ('Date','SourceSystem')}
        observed= {s:0 for s in SOURCES}; dates=[]
        for row in rows:
            s=str(row[ix['SourceSystem']] or '')
            if s not in observed: raise RuntimeError('Unrecognized source')
            observed[s]+=1
            d=row[ix['Date']]; d=d.date() if hasattr(d,'date') else d
            d=date.fromisoformat(str(d)[:10])
            dates.append(d)
            if not date(2026,9,1) <= d <= date(2026,10,31):
                raise RuntimeError('Snapshot contains out-of-scope date')
        if observed != counts:
            raise RuntimeError('Excel and JSON preview row counts differ')
        if not any(d.month == 9 for d in dates) or not any(d.month==10 for d in dates):
            raise RuntimeError('Both months must be present')
    finally: wb.close()
    return counts

def api_client():
    url=os.getenv('SUPABASE_URL','').rstrip('/')
    key=os.getenv('SUPABASE_SERVICE_ROLE_KEY','')
    if not (url.startswith('https://') and key):
        raise RuntimeError('Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in backend/.env')
    return url, {'apikey':key,'Authorization':'Bearer '+key,'Content-Type':'application/json'}

def production_counts(client,url,headers):
    output={}
    for s in SOURCES:
        res=client.get(url+'/rest/v1/sales_transactions',headers={**headers,'Prefer':'count=exact'},params={
            'select':'id','source_system':'eq.'+s,'transaction_date':'gte.2026-09-01',
            'and':'(transaction_date.lte.2026-10-31)', 'limit':'0'})
        res.raise_for_status()
        range_header=res.headers.get('content-range','')
        if '/' not in range_header or range_header.endswith('*'):
            raise RuntimeError('Could not count production rows')
        output[s]=int(range_header.rsplit('/',1)[1])
    return output

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--apply',action='store_true',help='Stage and promote additions-only; default dry-run')
    args=ap.parse_args()
    # Prevent a stale rolling-window snapshot from replacing older history after October.
    if date.today() > date(2026,10,31):
        raise RuntimeError('This guarded sync covers Sep-Oct 2026 only; requires scope redesign after Oct 31')
    print('FADNA ERP SYNC', 'APPLY (ADDITIONS ONLY)' if args.apply else 'DRY RUN (READ ONLY)')
    print('Refreshing ERP preview...')
    run_script('api_preview_pipeline.py')
    counts=load_preview()
    url,headers=api_client()
    with httpx.Client(timeout=120) as client:
        before=production_counts(client,url,headers)
        print('Current production row counts:', before)
        print('Latest preview row counts:',counts)
        print('Count deltas:',{s:counts[s]-before[s] for s in SOURCES})
        if any(counts[s]<before[s] for s in SOURCES):
            raise RuntimeError('Source row count dropped; delete safety block')
        if not args.apply:
            print('STATUS: DRY_RUN_COMPLETED; PRODUCTION MODIFIED: NO')
            return
        print('Uploading validated preview into a new staging batch...')
        out=run_script('stage_erp_sales.py', input_text='STAGE\n')
        if 'STATUS: STAGING_VERIFIED' not in out:
            raise RuntimeError('Staging verification was not successful')
        m=BATCH_RE.search(out)
        if not m: raise RuntimeError('Staging Batch ID missing')
        batch=m.group(1)
        print('STAGING_VERIFIED; submitting guarded atomic promotion...')
        r=client.post(url+'/rest/v1/rpc/promote_erp_snapshot_additions_only',headers=headers,json={
            'p_batch':batch,'p_expected_api1':counts['ERP_API_1'],
            'p_expected_api2':counts['ERP_API_2'],
            'p_expected_previous':sum(before.values())})
        if r.status_code >= 400:
            # Keep sensitive server error contents out of shared logs
            raise RuntimeError(f'Atomic promotion rejected (HTTP {r.status_code}); inspect Supabase logs locally')
        result=r.json()
        print('STATUS:',result.get('status'))
        print('Promoted records:',result.get('rows'))
        print('Backup ID:',result.get('backup_id'))
        print('Batch ID:',batch)

if __name__=='__main__':
    try: main()
    except Exception as e:
        print('STATUS: BLOCKED',str(e)); sys.exit(1)
