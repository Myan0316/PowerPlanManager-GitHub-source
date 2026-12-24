"""Opt-in real writes to newly created, inactive plans only; keeps original plans unchanged."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'src'))
from core.power import plans, power_plans, settings


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--allow-system-writes',action='store_true',required=True)
    parser.add_argument('--output-dir',required=True)
    args=parser.parse_args()
    output=Path(args.output_dir).resolve(); output.mkdir(parents=True,exist_ok=True)
    backups=output/'backups'
    baseline=power_plans.list_plans()
    baseline_ids={p['id'] for p in baseline}
    active=next(p['id'] for p in baseline if p['active'])
    originals={p['id']:settings.snapshot(p['id'],True)['RawOutput'] for p in baseline}
    report={'baseline':baseline,'created':[],'checks':[],'errors':[],'system_writes':True}
    tracked={}
    def persist():
        (output/'live-plan-flow.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    def guard():
        if power_plans.get_active_plan_id()!=active: raise RuntimeError('Active plan changed externally; stopped.')
        for plan in power_plans.list_plans():
            if plan['id'] in baseline_ids and plan not in baseline: raise RuntimeError('Original plan changed externally; stopped.')
    def track(plan):
        if plan['id'] in baseline_ids or plan['active']: raise RuntimeError('Refusing non-test or active plan')
        tracked[plan['id']]=plan['name']; report['created'].append(plan['id']); persist()
    persist()
    try:
        guard()
        name='Codex-T004-'+datetime.now().strftime('%Y%m%d-%H%M%S')
        copied=plans.copy_plan(active,name); track(copied)
        report['checks'].append('copy to new inactive GUID')
        guard()
        renamed,backup=plans.rename_plan(copied['id'],name+'-renamed',name,backups)
        tracked[renamed['id']]=renamed['name']
        assert backup and Path(backup).stat().st_size>0
        report['checks'].append('rename with nonempty backup')
        guard()
        setting=settings.get_managed_setting(copied['id'],'7516b95f-f776-4464-8c53-06167f40cc99','3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e')
        ac=601 if setting['AcValue']!=601 else 602
        dc=301 if setting['DcValue']!=301 else 302
        settings.save_setting(copied['id'],setting,ac,dc,backups)
        actual=settings.get_managed_setting(copied['id'],setting['GroupId'],setting['SettingId'])
        assert (actual['AcValue'],actual['DcValue'])==(ac,dc)
        report['checks'].append('distinct AC/DC written and read back on inactive plan')
        guard()
        exported=plans.export_plan(copied['id'],str(output/'临时计划 导出.pow'))
        imported=plans.import_plan(exported); track(imported)
        actual=settings.get_managed_setting(imported['id'],setting['GroupId'],setting['SettingId'])
        assert (actual['AcValue'],actual['DcValue'])==(ac,dc)
        report['checks'].append('export/import to new inactive GUID preserves AC/DC')
    except Exception as error:
        report['errors'].append(str(error))
    finally:
        for identifier,name in reversed(list(tracked.items())):
            try:
                guard()
                plan=plans.get_managed_plan(identifier,name)
                if plan['active'] or identifier in baseline_ids: raise RuntimeError('Refusing deletion')
                backup=plans.delete_plan(identifier,name,backups)
                assert Path(backup).stat().st_size>0
                report['checks'].append('deleted test plan with backup: '+identifier)
            except Exception as error:
                report['errors'].append('Cleanup '+identifier+': '+str(error))
        final=power_plans.list_plans()
        report['remaining_new_ids']=[p['id'] for p in final if p['id'] not in baseline_ids]
        report['original_plans_unchanged']=final==baseline and all(settings.snapshot(p['id'],True)['RawOutput']==originals[p['id']] for p in baseline)
        report['passed']=not report['errors'] and not report['remaining_new_ids'] and report['original_plans_unchanged']
        persist()
    print(json.dumps(report,ensure_ascii=False))
    return 0 if report['passed'] else 1

if __name__=='__main__': raise SystemExit(main())
