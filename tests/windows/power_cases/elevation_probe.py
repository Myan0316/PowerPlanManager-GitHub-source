"""Manual UAC transport probe. Sends only a deliberately invalid command; no system writes.
Run with --expect success (approve UAC) or --expect cancel (cancel UAC).
"""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'src'))
from core.platform import elevation
from core.power import power_plans

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--expect',choices=['success','cancel'],required=True)
p.add_argument('--output',required=True)
p.add_argument('--verify-export',action='store_true',help='Read a backup of the active plan via the helper; no setting writes')
p.add_argument('--exe',help='Use this built EXE as the helper')
args=p.parse_args()
if args.exe:
    helper_exe=Path(args.exe).resolve(strict=True)
    original_command=elevation._helper_command
    def frozen_command(*pos,**kw):
        from unittest.mock import patch
        with patch.object(sys,'frozen',True,create=True), patch.object(sys,'executable',str(helper_exe)):
            return original_command(*pos,**kw)
    elevation._helper_command=frozen_command
plans=power_plans.list_plans()
config=elevation.SessionConfig(operation='export' if args.verify_export else 'activate',plan_id=next(p['id'] for p in plans if p['active']))
result={'system_writes':False,'expected':args.expect,'helper_exe':args.exe}
try:
    with elevation.ElevationClient(config,ttl=90) as client:
        if args.verify_export:
            from core.power.backup_export import decode_data
            data=decode_data(client.request('export',{'PlanId':config.plan_id}))
            result.update(passed=args.expect=='success',outcome='export decoded',bytes=len(data))
        else:
            try: client.request('deliberately-invalid-probe',{})
            except elevation.ElevationValidationError:
                result.update(passed=args.expect=='success',outcome='connected; invalid command rejected')
            else: result.update(passed=False,outcome='unexpected acceptance')
except elevation.ElevationCancelled:
    result.update(passed=args.expect=='cancel',outcome='cancelled')
except Exception as error:
    result.update(passed=False,error=str(error))
result['plans_unchanged']=power_plans.list_plans()==plans
result['passed']=result.get('passed',False) and result['plans_unchanged']
Path(args.output).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(result,ensure_ascii=False))
raise SystemExit(0 if result['passed'] else 1)
