"""用受控响应验证评测管理抽屉、资源远程选择器及其交互状态。"""
import copy
import json
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from playwright.sync_api import sync_playwright, expect
ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'artifacts/ui-interaction-improvements/management'
OUT.mkdir(parents=True, exist_ok=True)
NOW = '2026-11-16T06:00:00Z'
PERMISSIONS = ['evaluations:read', 'evaluations:run', 'evaluations:review', 'chat:use']
STATE = {'permissions': PERMISSIONS.copy(), 'version': 1, 'save_count': 0}
SNAPSHOT = {'agent': {'name': '审稿专家', 'version': 1}, 'model': {'name': '验证模型'}, 'dataset_name': '论文评测题库', 'dataset_version': 1}
DATASETS = [dict(id=f'dataset-{i}', name=f'论文题库{i:02}', version=i, case_count=2, description='固定材料', manifest_hash='a'*64, created_at=NOW) for i in range(1,26)]
BASELINES = [dict(id=f'baseline-{i}', title=f'批准基线{i:02}', is_baseline=True, dataset_id='dataset-24', status='completed', verdict='pass', snapshot=SNAPSHOT, metrics={'finished':2,'planned':2}, created_at=NOW) for i in range(1,26)]
TRIALS = {f'trial-{i}': dict(id=f'trial-{i}', run_id='candidate', title=f'论文证据{i}', trial_index=1, case_id=f'case-{i}', status='completed', outcome='pending_review', error_code=None, grades=[], review_revision=0, event_sequence=0, usage={}, reviews=[], artifacts=[], output='已核对材料，建议补充基线对照。', case={'prompt':'检查论文缺陷','material':'受控论文材料','reference_notes':'对应原文证据'}) for i in (1,2)}
RUN = dict(id='candidate',title='候选评测',dataset_id='dataset-24',agent_id='agent',model_id='model',baseline_id=None,is_baseline=False,status='completed',verdict='pending_review',snapshot=SNAPSHOT,config={'trials':1},metrics={'finished':2,'planned':2,'auto_passed':2,'reviewed':0,'calls':2},created_at=NOW)
REQUESTS, ERRORS, UNEXPECTED = [], [], []
# 从路径与查询参数识别资源请求，返回相应页面的数据。
def handle(route):
    path=urlsplit(route.request.url).path.removeprefix('/api/v1'); query=parse_qs(urlsplit(route.request.url).query)
    REQUESTS.append((route.request.method,path,query))
    if path=='/auth/refresh': data={'access_token':'ui-fixture'}
    elif path=='/auth/me': data={'id':'user','membership_id':'member','username':'preview','display_name':'评测管理员','org':{'id':'org','name':'海工项目组'},'is_system_admin':True,'authz_version':STATE['version'],'permissions':STATE['permissions']}
    elif path in ('/conversations','/conversations/activity'): data={'items':[],'total':0,'page':1,'page_size':30}
    elif path=='/evaluations/options': data={'agents':[{'id':'agent','key':'paper-review','name':'审稿专家','version':1}],'models':[{'id':'model','name':'验证模型'}],'worker_online':True,'scope':'审稿评测','dimensions':[]}
    elif path in ('/evaluations/datasets','/evaluations/runs'):
        rows=DATASETS if path.endswith('datasets') else BASELINES if query.get('baseline_only')==['true'] else [RUN]+BASELINES
        q=query.get('q',[''])[0]; rows=[r for r in rows if q in r.get('name',r.get('title',''))]
        number=int(query.get('page',['1'])[0]); data={'items':rows[(number-1)*20:number*20],'total':len(rows),'page':number,'page_size':20}
    elif path.startswith('/evaluations/datasets/'):
        data=next(d for d in DATASETS if d['id']==path.split('/')[-1])
    elif path=='/evaluations/runs/candidate': data={**RUN,'trials':list(TRIALS.values())}
    elif path.startswith('/evaluations/runs/baseline-'): data=next(b for b in BASELINES if b['id']==path.split('/')[-1])
    elif path.startswith('/evaluations/trials/'):
        ident=path.split('/')[3]
        if path.endswith('/events'): data={'items':[],'last_sequence':0,'event_sequence':0}
        elif path.endswith('/reviews'):
            body=route.request.post_data_json
            assert body['expected_revision']==TRIALS[ident]['review_revision']
            STATE['save_count']+=1; TRIALS[ident]['review_revision']+=1
            TRIALS[ident]['reviews'].append({**body,'revision':TRIALS[ident]['review_revision']})
            data=TRIALS[ident]
        else: data=TRIALS[ident]
    else:
        UNEXPECTED.append(path); route.fulfill(status=500,json={'error':{'message':path}});return
    route.fulfill(json=copy.deepcopy(data))

with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    page=browser.new_page(viewport={'width':1440,'height':1000},reduced_motion='reduce')
    page.set_default_timeout(15000)
    page.route('**/api/v1/**',handle)
    page.on('pageerror',lambda e:ERRORS.append(str(e)))
    try:
        page.goto('http://127.0.0.1:15173/admin/evaluations/runs/candidate')
        page.get_by_role('button',name='查看证据',exact=True).first.click()
        drawer=page.locator('.n-drawer')
        expect(drawer).to_be_visible()
        expect(drawer.locator('.eval-output')).to_contain_text('已核对材料')
        drawer.locator('textarea').fill('第一题尚未提交的复核依据')
        drawer.get_by_role('button',name='下一条未复核',exact=True).click()
        expect(drawer.get_by_role('heading',name='论文证据2 · 第1次')).to_be_visible()
        drawer.locator('textarea').fill('第二题尚未提交的复核依据')
        drawer.get_by_role('button',name='下一条未复核',exact=True).click()
        expect(drawer.locator('textarea')).to_have_value('第一题尚未提交的复核依据')
        page.screenshot(path=str(OUT/'evaluation-drawer-desktop.png'),full_page=True)
        page.set_viewport_size({'width':375,'height':812})
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        assert drawer.evaluate('e=>e.scrollWidth<=e.clientWidth')
        page.screenshot(path=str(OUT/'evaluation-drawer-mobile.png'),full_page=True)
        drawer.get_by_role('button',name='保存质量复核',exact=True).click()
        expect(drawer.locator('.eval-review-navigation')).not_to_contain_text('未提交')
        assert STATE['save_count']==1
        expect(drawer.locator('form')).not_to_have_attribute('inert','')
        page.keyboard.press('Escape')
        expect(drawer).to_be_hidden()
        page.set_viewport_size({'width':1440,'height':1000})
        page.get_by_role('button',name='复制配置重新执行',exact=True).click()
        modal=page.locator('.eval-modal')
        expect(modal).to_be_visible()
        selectors=modal.locator('.evaluation-asset-select')
        expect(selectors.nth(0)).to_contain_text('论文题库24')
        selectors.nth(1).locator('.n-base-selection').click()
        page.locator('.n-base-select-menu .v-vl').evaluate('e=>e.scrollTop=e.scrollHeight')
        expect(page.get_by_text('共 25 项',exact=True)).to_be_visible()
        page.locator('.n-base-select-menu .v-vl').evaluate('e=>e.scrollTop=e.scrollHeight')
        expect(page.locator('.n-base-select-option').filter(has_text='批准基线25')).to_be_visible()
        page.locator('.n-base-select-option').filter(has_text='批准基线25').click()
        expect(selectors.nth(1)).to_contain_text('批准基线25')
        selectors.nth(0).locator('.n-base-selection').click()
        selectors.nth(0).locator('input').fill('题库25')
        expect(page.locator('.n-base-select-option').filter(has_text='论文题库25')).to_be_visible()
        page.locator('.n-base-select-option').filter(has_text='论文题库25').click()
        expect(selectors.nth(0)).to_contain_text('论文题库25')
        page.screenshot(path=str(OUT/'evaluation-remote-selectors.png'),full_page=True)
        page.keyboard.press('Escape')
        expect(modal).to_be_hidden()
        page.get_by_role('button',name='查看证据',exact=True).nth(1).click()
        expect(drawer.locator('textarea')).to_have_value('第二题尚未提交的复核依据')
        STATE['permissions']=[v for v in PERMISSIONS if v!='evaluations:review']; STATE['version']+=1
        page.evaluate("async()=>{const {useAuth}=await import('/src/stores/auth.ts');await useAuth().refreshUser()}")
        expect(drawer).to_be_hidden()
        STATE['permissions']=PERMISSIONS.copy(); STATE['version']+=1
        page.evaluate("async()=>{const {useAuth}=await import('/src/stores/auth.ts');await useAuth().refreshUser()}")
        page.get_by_role('button',name='查看证据',exact=True).nth(1).click()
        expect(drawer.locator('textarea')).to_have_value('')
        assert not ERRORS,ERRORS
        assert not UNEXPECTED,UNEXPECTED
        assert any(path=='/evaluations/runs' and q.get('baseline_only')==['true'] and q.get('page')==['2'] for _,path,q in REQUESTS)
        assert any(path=='/evaluations/datasets' and q.get('q')==['题库25'] for _,path,q in REQUESTS)
        report={'result':'passed','mode':'current Vue + controlled API; no database/model calls','checks':['drawer visible after evidence click','draft restored between trials','review save removes draft','375px drawer without horizontal overflow','remote page 2 baseline selection','remote dataset search and selected item hydration','revoked and restored review permission clears draft'],'page_errors':ERRORS,'unexpected_api':UNEXPECTED}
        (OUT/'browser-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(report,ensure_ascii=True))
    except Exception:
        page.screenshot(path=str(OUT/'failure.png'),full_page=True)
        raise
    finally: browser.close()
