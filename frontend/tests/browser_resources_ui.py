"""用受控 API 检查文件和知识资源的导航、搜索、上传及移动端界面。"""
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import json
from playwright.sync_api import sync_playwright, expect
ROOT = Path(__file__).resolve().parents[2]
fixture = ROOT / 'backend/tests/browser_knowledge_batch.py'
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
original_base = ns['base']
# 为测试知识库设置统计量及有效操作，用于检查权限相关控件。
def base(identifier):
    row = original_base(identifier)
    row.update(chunk_count=528, failed_count=2, total_size_bytes=2575600,
               effective_actions=['kb.update'], is_owner=identifier != 'shared')
    if identifier == 'deep': row.update(name='跨页目标库', can_manage=True)
    return row
ns['base'] = base
for row in ns['documents']: row['effective_actions'] = ['doc.preview', 'doc.download', 'doc.update', 'doc.remove']
files = [{'id': f'file-{i}', 'name': f'规范{i+1:02}.pdf', 'owner_id': 'member', 'size_bytes': 100,
          'status':'ready','created_at':ns['now'], 'knowledge_bases':[{'id':'deep','document_id':'doc-1','name':'跨页目标库','status':'ready','stage':'ready','active_version':1}] if i==0 else []} for i in range(25)]
uploads=[]; doc_requests=[]; created=[]; errors=[]; created_bases={}
pending_queries = []
hold_query = False
wrong_library_response = False
fail_directory = False
allow_deep_edit = True
citation = dict(n=1, chunk_id='q1', document_id='doc-0', document_version=1, locator='段落1',
                filename='甲库独有资料.pdf', channels=['bm25'], text='甲库回归片段')
query_result = {'citations': [citation], 'diagnostics': {'duration_ms': 1, 'degraded': False, 'warnings': []}}
# 按路径与查询参数响应知识库页面请求。
def handle(route):
    url=urlsplit(route.request.url); path=url.path.removeprefix('/api/v1'); query=parse_qs(url.query)
    if path=='/rag/knowledge-bases' and route.request.method=='POST':
        row={**base('created-kb'),**route.request.post_data_json,'id':'created-kb','can_manage':True,'document_count':0,'ready_count':0}; created_bases[row['id']]=row; route.fulfill(json=row)
    elif path=='/rag/knowledge-bases':
        if fail_directory:
            route.fulfill(status=503,json={'error':{'message':'测试目录暂时不可用'}})
            return
        rows=list(created_bases.values())+[base('owned'),base('shared')]; route.fulfill(json={'items':rows,'total':len(rows),'page':1,'page_size':12})
    elif path=='/conversations/activity': route.fulfill(json={'items':[]})
    elif path=='/conversations' and route.request.method=='POST':
        created.append(route.request.post_data_json)
        route.fulfill(json={'id':'new','title':'新会话','chat_mode':'ask','knowledge_base_ids':created[-1]['knowledge_base_ids']})
    elif path=='/files' and route.request.method=='POST':
        uploads.append(True); route.fulfill(json={**files[0], 'id':f'uploaded-{len(uploads)}'})
    elif path=='/files':
        q=query.get('q',[''])[0]; rows=[f for f in files if q in f['name']]
        number=int(query.get('page',['1'])[0]); route.fulfill(json={'items':rows[(number-1)*20:number*20],'total':len(rows),'page':number,'page_size':20})
    elif path.startswith('/rag/knowledge-bases/') and path.endswith('/documents'):
        doc_requests.append(query)
        library = path.split('/')[3]
        rows = [] if library in created_bases else [
            {**row, 'knowledge_base_id': library} for row in ns['documents'] if row['status'] != 'deleted'
        ]
        if wrong_library_response:
            rows = [{**ns['documents'][0], 'knowledge_base_id': 'another-library'}]
        if query.get('document_id'): rows=[r for r in rows if r['id']==query['document_id'][0]]
        if query.get('q'): rows=[r for r in rows if query['q'][0] in r['name']]
        if query.get('status'): rows=[r for r in rows if r['status']==query['status'][0]]
        number=int(query.get('page',['1'])[0]); route.fulfill(json={'items':rows[(number-1)*20:number*20],'total':len(rows),'page':number,'page_size':20})
    elif path.startswith('/rag/knowledge-bases/') and len(path.split('/'))==4:
        identifier=path.split('/')[-1]
        if route.request.method=='DELETE': created_bases.pop(identifier,None); route.fulfill(json={'ok':True})
        else:
            row = created_bases.get(identifier) or base(identifier)
            if identifier == 'deep' and not allow_deep_edit:
                row = {**row, 'effective_actions': []}
            route.fulfill(json=row)
    elif path=='/rag/query':
        if hold_query: pending_queries.append(route)
        else: route.fulfill(json=query_result)
    elif path=='/rag/options':
        route.fulfill(json={'embedding_models':[{'id':'embedding','name':'默认嵌入','model_name':'test','is_default':True}], 'rerank_models':[],'formats':['.pdf'], 'worker_online':True,'ocr_available':True,'max_upload_bytes':20971520})
    elif path=='/conversations/options': route.fulfill(json={'models':[],'skills':[],'knowledge':{'available':True,'items':[]},'max_attachments':10,'generation_available':False,'chat_timeout_seconds':300})
    elif path=='/conversations/new/messages': route.fulfill(json={'items':[],'total':0,'page':1,'page_size':50})
    elif path=='/conversations/new': route.fulfill(json={'id':'new','title':'新会话','chat_mode':'ask','knowledge_base_ids':['deep'],'agent_key':None,'model_config_id':None,'selected_model':None})
    else: ns['handle'](route)
out=ROOT/'artifacts/ui-interaction-improvements/resources'; out.mkdir(parents=True,exist_ok=True)
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    page=browser.new_page(viewport={'width':1366,'height':768},reduced_motion='reduce')
    page.route('**/api/v1/**',handle); page.on('pageerror',lambda e:errors.append(str(e)))
    page.goto('http://127.0.0.1:15173/files')
    expect(page.locator('tbody tr')).to_have_count(20)
    page.get_by_role('textbox',name='搜索文件名称').fill('规范02')
    page.get_by_role('button',name='搜索',exact=True).click()
    expect(page.locator('tbody tr')).to_have_count(1)
    expect(page.locator('tbody')).to_contain_text('规范02')
    page.locator('input[type=file]').set_input_files([{'name':'one.pdf','mimeType':'application/pdf','buffer':b'one'},{'name':'two.pdf','mimeType':'application/pdf','buffer':b'two'}])
    expect(page.locator('.file-results')).to_contain_text('2 份完成')
    assert len(uploads)==2
    page.get_by_role('textbox',name='搜索文件名称').fill('')
    page.get_by_role('button',name='搜索',exact=True).click()
    expect(page.locator('tbody tr')).to_have_count(20)
    page.set_viewport_size({'width':375,'height':812})
    download=page.get_by_role('button',name='下载 规范01.pdf',exact=True)
    download.scroll_into_view_if_needed()
    box=download.bounding_box(); assert box['x']>=0 and box['x']+box['width']<=375
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.screenshot(path=str(out/'files-mobile.png'))
    page.set_viewport_size({'width':1366,'height':768})
    page.locator('a[href*="kb=deep"]').first.click()
    expect(page.get_by_role('heading',name='跨页目标库',exact=True)).to_be_visible()
    expect(page.locator('tbody tr')).to_have_count(1)
    assert doc_requests[-1]['document_id']==['doc-1']
    page.reload()
    expect(page.get_by_role('heading',name='跨页目标库',exact=True)).to_be_visible()
    expect(page.locator('tbody tr')).to_have_count(1)
    page.get_by_role('button',name='查看库内全部文档').click()
    expect(page.locator('tbody tr')).to_have_count(20)
    page.get_by_role('button',name='查看处理失败的文档').click()
    expect(page.locator('tbody tr')).to_have_count(2)
    page.get_by_role('tab',name='检索验证',exact=True).click()
    expect(page.get_by_role('textbox',name='检索知识库内容')).to_be_visible()
    page.get_by_role('tab',name='知识文档',exact=True).click()
    page.locator('.knowledge-summary').scroll_into_view_if_needed()
    page.screenshot(path=str(out/'knowledge-desktop.png'))
    first_y=page.locator('tbody tr').first.bounding_box()['y']
    assert first_y + page.locator('tbody tr').first.bounding_box()['height'] < 768, first_y
    page.set_viewport_size({'width':375,'height':812})
    expect(page.locator('.knowledge-mobile-select')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.screenshot(path=str(out/'knowledge-mobile.png'))
    page.set_viewport_size({'width':1366,'height':768})
    # 已返回的命中和晚到的命中都不得越过创建新库的边界。
    for hold_query in (False, True):
        page.locator('tbody tr').first.get_by_role('checkbox').click()
        expect(page.locator('.knowledge-batch')).to_contain_text('已选 1 份')
        page.get_by_role('tab', name='检索验证').click()
        page.get_by_role('textbox', name='检索知识库内容').fill('甲库资料')
        with page.expect_request('**/rag/query'):
            page.get_by_role('button', name='检索', exact=True).click()
        if not hold_query:
            expect(page.locator('.knowledge-evidence')).to_contain_text('甲库独有资料')
        page.get_by_role('button',name='新建知识库',exact=True).click()
        expect(page.get_by_role('button',name='保存知识库',exact=True)).to_be_enabled()
        assert not page.locator('.knowledge-advanced').get_attribute('open')
        page.get_by_role('textbox',name='知识库名称',exact=True).fill('新建导航回归库')
        page.get_by_role('button',name='保存知识库',exact=True).click()
        expect(page.get_by_role('heading',name='新建导航回归库',exact=True)).to_be_visible()
        assert 'kb=created-kb' in page.url
        if hold_query:
            with page.expect_request_finished(lambda req: req.url.endswith('/rag/query')):
                pending_queries.pop().fulfill(json=query_result)
        expect(page.get_by_role('tab', name='知识文档')).to_have_attribute('aria-selected', 'true')
        expect(page.locator('.knowledge-documents tbody tr')).to_have_count(0)
        expect(page.get_by_role('button', name='批量移出')).not_to_be_visible()
        page.get_by_role('tab', name='检索验证').click()
        expect(page.get_by_role('textbox', name='检索知识库内容')).to_have_value('')
        expect(page.locator('.knowledge-evidence')).to_have_count(0)
        page.get_by_role('button',name='删除知识库',exact=True).click()
        page.get_by_role('button',name='删除',exact=True).click()
        expect(page.get_by_role('heading',name='海工资料库',exact=True)).to_be_visible()
        assert 'kb=owned' in page.url and not created_bases
    wrong_library_response = True
    page.get_by_role('button', name='刷新', exact=True).click()
    expect(page.get_by_role('alert')).to_contain_text('文档列表与当前知识库不一致')
    expect(page.locator('tbody tr')).to_have_count(0)
    expect(page.get_by_role('button', name='批量移出')).not_to_be_visible()
    wrong_library_response = False
    page.get_by_role('button', name='刷新', exact=True).click()
    page.locator('tbody tr').first.get_by_role('checkbox').click()
    page.get_by_role('button', name='批量移出', exact=True).click()
    expect(page.get_by_role('dialog').get_by_text('确认移出',exact=True)).to_be_visible()
    before = list(ns['mutations'])
    page.evaluate("""() => {
      history.pushState(history.state, '', '/knowledge?kb=shared')
      window.dispatchEvent(new PopStateEvent('popstate', {state: history.state}))
    }""")
    expect(page.get_by_role('heading', name='共享只读库', exact=True)).to_be_visible()
    expect(page.get_by_role('dialog')).not_to_be_visible()
    assert ns['mutations'] == before
    page.goto('http://127.0.0.1:15173/knowledge?kb=deep')
    expect(page.get_by_role('heading',name='跨页目标库',exact=True)).to_be_visible()
    for open_label in ('新建知识库', '知识库设置'):
        page.get_by_role('button',name=open_label,exact=True).click()
        draft = page.get_by_role('textbox',name='知识库名称',exact=True)
        draft.fill('未提交的库名')
        fail_directory = True
        expect(page.get_by_text('测试目录暂时不可用',exact=True)).to_be_attached(timeout=10000)
        expect(draft).to_have_value('未提交的库名')
        fail_directory = False
        expect(page.locator('.knowledge-title h2')).to_have_text('跨页目标库', timeout=10000)
        expect(draft).to_have_value('未提交的库名')
        if open_label == '知识库设置':
            allow_deep_edit = False
            expect(draft).not_to_be_visible(timeout=10000)
        else:
            page.get_by_role('button',name='取消',exact=True).click()
    page.get_by_role('button',name='基于此库提问',exact=True).click()
    page.wait_for_url('**/chat/new')
    assert created[-1]['knowledge_base_ids']==['deep']
    # 重试成功后，第 2 页的唯一记录将从失败筛选结果中移除。
    for i, row in enumerate(ns['documents']):
        row.update(status='failed' if i < 21 else 'ready', stage='failed' if i < 21 else 'ready', file_status='ready')
    page.goto('http://127.0.0.1:15173/knowledge?kb=owned')
    page.get_by_role('button',name='查看处理失败的文档').click()
    expect(page.locator('tbody tr')).to_have_count(20)
    pagination=page.locator('.knowledge-documents .n-pagination')
    pagination.locator('.n-pagination-item--button').last.click()
    expect(page.locator('tbody tr')).to_have_count(1)
    page.locator('tbody').get_by_role('button',name='重试',exact=True).click()
    expect(page.locator('tbody tr')).to_have_count(20)
    assert doc_requests[-1]['page']==['1'] and doc_requests[-1]['status']==['failed']
    # 删除末页唯一匹配项时，也应恢复到仍有效的页码。
    ns['documents'][20].update(status='failed', stage='failed')
    page.get_by_role('button',name='刷新',exact=True).click()
    pagination.locator('.n-pagination-item--button').last.click()
    expect(page.locator('tbody tr')).to_have_count(1)
    page.locator('tbody').get_by_role('button',name='移出',exact=True).click()
    page.get_by_role('dialog').get_by_role('button',name='移出',exact=True).click()
    expect(page.locator('tbody tr')).to_have_count(20)
    assert doc_requests[-1]['page']==['1'] and doc_requests[-1]['status']==['failed']
    assert not errors, errors
    print(json.dumps({'result':'PASS','checks':['file search across pages','multiple uploads','mobile actions visible','deep KB/document route + refresh','failure filter','document/search tabs','default advanced settings','contextual chat creation','create resets selection and prior search hits','late search cannot repopulate new library','wrong-library response has no actionable rows','history navigation closes pending destructive dialog','new form draft survives directory 503 and recovery','edit form draft survives directory 503 and recovery','revoked edit permission closes edit form','delete returns to existing library','filtered retry recovers final page','filtered removal recovers final page'],'first_document_y':first_y},ensure_ascii=False))
    browser.close()
