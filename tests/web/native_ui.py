"""Native WebView2 UI regression using a Python mock bridge; never writes power settings."""
import ctypes
import json
import os
from pathlib import Path
import sys
import threading
import time
import traceback
import uuid

import webview

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'src'))
OUT = Path(os.environ.get("PPM_NATIVE_OUTPUT", ROOT / 'tasks/T001-ui-flow/evidence/native'))
OUT.mkdir(parents=True, exist_ok=True)
SETTINGS = [dict(GroupId=str(uuid.UUID(int=i+1)), GroupName='' if i > 1 else ['显示', '睡眠'][i],
    SettingId=str(uuid.UUID(int=100+i)), Name='多行设置名称与很长的说明文字用于验证列表不重叠 ' + str(i),
    AcValue=10, DcValue=20, Min=0, Max=100, Increment=1, Choices=[],
    ReadOnlyReason='无法可靠读取范围' if i == 17 else '') for i in range(18)]
PLAN = dict(id=str(uuid.UUID(int=999)), name='原生测试计划', active=True,
    timeouts=dict(display=dict(ac=600, dc=300), sleep=dict(ac=1800, dc=900)))

class MockApi:
    def __init__(self):
        self.fail = True
        self.saves = []
    def list_plans(self): return [PLAN]
    def system_accent(self): return '#16805d'
    def mark_draft(self, pending): pass
    def operation(self, action, values):
        if action == 'appearance': return {'value': {'Mode': 'Light', 'Accent': 'Forest'}}
        if action == 'snapshot': return {'value': {'Settings': SETTINGS}}
        if action == 'visibility':
            return {'value': {'entries': [dict(Key=s['GroupId']+'/'+s['SettingId'], GroupId=s['GroupId'],
                GroupName=s['GroupName'], SettingId=s['SettingId'], Name=s['Name'], Kind='单项设置',
                Hidden=True, Attributes=1) for s in SETTINGS], 'records': {}}}
        if action == 'save':
            self.saves.append(values)
            if self.fail: raise RuntimeError('测试：已取消 Windows 授权，草稿已保留')
            s=next(s for s in SETTINGS if s['SettingId']==values['setting']['SettingId'])
            s.update(AcValue=int(values['ac']), DcValue=int(values['dc']))
            return {'value': {'AcValue': s['AcValue'], 'DcValue': s['DcValue']}}
        raise AssertionError('Unexpected write: '+action)

api=MockApi()
window=webview.create_window('T001 native regression', str(ROOT/'src/web/index.html'), js_api=api,
    width=1000,height=700,min_size=(420,460),hidden=False)
report={'checks': [], 'scenarios': [], 'system_writes': False}
exit_code=1

def js(code): return window.evaluate_js(code)
def wait_for(code, timeout=10):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if js(code): return
        time.sleep(.05)
    raise AssertionError('Timed out: '+code)
def check(code, name):
    assert js(code), name
    report['checks'].append(name)
def capture(name):
    from System import Action
    from System.IO import FileStream, FileMode, FileAccess
    from Microsoft.Web.WebView2.Core import CoreWebView2CapturePreviewImageFormat
    done=threading.Event(); errors=[]
    def start():
        try:
            stream=FileStream(str(OUT/(name+'.png')),FileMode.Create,FileAccess.Write)
            task=window.native.browser.webview.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png,stream)
            def finish():
                try: task.GetAwaiter().GetResult()
                except Exception as e: errors.append(str(e))
                finally: stream.Dispose(); done.set()
            threading.Thread(target=finish,daemon=True).start()
        except Exception as e: errors.append(str(e)); done.set()
    window.native.Invoke(Action(start))
    assert done.wait(10), 'capture timeout'
    assert not errors, errors

def layout(name):
    result=js('''(() => {
      const errors=[];
      for(const box of document.querySelectorAll('.category-nav,.setting-list')) {
        const items=[...box.children];
        for (const item of items) {
          const r=item.getBoundingClientRect();
          for(const n of item.childNodes) if(n.nodeType===3 && n.textContent.trim()) {
            const range=document.createRange(); range.selectNodeContents(n);
            const t=range.getBoundingClientRect();
            if(t.top<r.top-1 || t.bottom>r.bottom+1) errors.push(item.textContent);
          }
        }
      }
      return {errors, width:innerWidth,height:innerHeight,dpr:devicePixelRatio};
    })()''')
    assert not result['errors'],result
    js("document.querySelector('#save-setting')?.scrollIntoView({block:'nearest'})")
    check("document.querySelector('#save-setting').getBoundingClientRect().bottom <= innerHeight",name+' save reachable')
    report['scenarios'].append(dict(name=name,**result))
    capture(name)

def run():
    global exit_code
    try:
        wait_for("document.querySelector('#source').textContent==='本机' && document.querySelector('#name').textContent==='原生测试计划'")
        report['renderer']=webview.guilib.renderer
        report['dpi']=int(window.native.DeviceDpi)
        from System import Action
        window.native.Invoke(Action(lambda: report.update(runtime=str(window.native.browser.webview.CoreWebView2.Environment.BrowserVersionString))))
        check("document.documentElement.dataset.mode==='normal'",'first launch starts in normal workspace')
        js("document.querySelector('#mode-pro').click()")
        wait_for("document.querySelector('#workspace-nav [data-workspace=plans]').getClientRects().length > 0")
        js("document.querySelector('#workspace-nav [data-workspace=plans]').click()")
        capture('home')
        js("document.querySelector('[data-tool=advanced]').click()")
        wait_for("document.querySelectorAll('.setting-choice').length===18 && !working")
        for width,height,name in [(1000,700,'1000x700'),(940,620,'940x620'),(420,460,'420x460')]:
            window.resize(width,height); time.sleep(.3); layout(name)
        window.resize(1000,700)
        from System import Action
        for factor in [1.25,1.5,2.0]:
            window.native.Invoke(Action(lambda: setattr(window.native.browser.webview,'ZoomFactor',factor)))
            time.sleep(.3); layout('webview-zoom-'+str(factor))
        window.native.Invoke(Action(lambda: setattr(window.native.browser.webview,'ZoomFactor',1.0)))
        js("document.querySelectorAll('.setting-choice')[0].click(); document.querySelector('#ac-field input').value=11; document.querySelector('#ac-field input').dispatchEvent(new Event('input'))")
        js("document.querySelectorAll('.setting-choice')[1].click(); document.querySelector('#dc-field input').value=22; document.querySelector('#dc-field input').dispatchEvent(new Event('input'))")
        check("draftCount===2",'two drafts with independent AC/DC')
        js("document.querySelector('#search').value='no-such-setting';document.querySelector('#search').dispatchEvent(new Event('input'))")
        check("document.querySelector('#save-setting').disabled && !document.querySelector('.setting-choice') && draftCount===2",'empty search disables writes and retains drafts')
        js("document.querySelector('#search').value='';document.querySelector('#search').dispatchEvent(new Event('input'));document.querySelectorAll('.setting-choice')[1].click();document.querySelector('#visibility').click()")
        wait_for("document.querySelectorAll('#vis-list button').length===18 && !working")
        capture('visibility')
        js("document.querySelector('#close-panel').click()")
        check("draftCount===2 && document.querySelector('#dc-field input').value==='22'",'return from visibility retains drafts')
        js("window.confirm=()=>true;document.querySelector('#save-setting').click()")
        wait_for("!working && document.querySelector('#panel-message').textContent.includes('测试')")
        check("draftCount===2 && !document.querySelector('#panel-body').inert",'cancelled authorization retains drafts and unlocks UI')
        api.fail=False
        js("document.querySelector('#save-setting').click()")
        wait_for('!working && draftCount===1')
        assert api.saves[-1]['ac']=='10' and api.saves[-1]['dc']=='22',api.saves
        report['checks'].append('save current item only with correct AC/DC')
        js("document.querySelector('#search').focus()")
        check("document.activeElement.id==='search' && getComputedStyle(document.activeElement).outlineStyle!=='none'",'visible keyboard focus')
        report['passed']=True; exit_code=0
    except Exception:
        report['passed']=False; report['error']=traceback.format_exc()
    finally:
        (OUT/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(report,ensure_ascii=False),flush=True)
        js('setDirty(false);working=false')
        window.destroy()

if __name__=='__main__':
    watchdog=threading.Timer(90,lambda: os._exit(124)); watchdog.daemon=True; watchdog.start()
    try:
        webview.start(run,gui='edgechromium',storage_path=str(OUT/'native-webview-cache'))
    except Exception as error:
        report.update(passed=False,error=str(error),stage='native startup')
        (OUT/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(report,ensure_ascii=False),flush=True)
    finally:
        watchdog.cancel()
    raise SystemExit(exit_code)
