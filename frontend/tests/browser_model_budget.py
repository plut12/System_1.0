"""在浏览器操作模型编辑器，验证上下文与输出预算的前端校验。

校验仅针对编辑器交互，不修改已有模型配置。
"""
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect
ROOT=Path(__file__).resolve().parents[2]
model={'id':'test','name':'预算验证','model_name':'test','model_type':'chat','provider':'ollama','base_url':'http://localhost:11434','temperature':0.3,'max_tokens':131072,'context_window_tokens':131072,'is_enabled':True,'is_default':True,'has_api_key':False}
saves=[]
# 分派身份及知识库接口请求，返回渲染场景所需的数据。
def handle(route):
    path=urlsplit(route.request.url).path.removeprefix('/api/v1')
    if path=='/auth/refresh': result={'access_token':'fixture'}
    elif path=='/auth/me': result={'id':'user','membership_id':'member','username':'test','display_name':'测试用户','org':{'id':'org','name':'测试项目组'},'permissions':['models:manage','chat:use'],'is_system_admin':False}
    elif path=='/model-configs': result={'items':[model]}
    elif path=='/model-configs/test':
        saves.append(route.request.post_data_json); result={**model,**saves[-1]}
    else: result={'items':[],'total':0,'page':1,'page_size':30}
    route.fulfill(json=result)
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    page=browser.new_page(viewport={'width':1280,'height':900})
    page.route('**/api/v1/**',handle)
    page.goto('http://127.0.0.1:15173/models')
    page.get_by_role('button',name='编辑',exact=True).click()
    expect(page.get_by_role('status')).to_contain_text('1280')
    page.get_by_role('button',name='保存',exact=True).click()
    assert saves==[]
    page.get_by_label('最大输出',exact=True).fill('8192')
    page.get_by_label('最大输出',exact=True).press('Tab')
    expect(page.get_by_role('status')).to_contain_text('121,856')
    page.screenshot(path=str(ROOT/'artifacts/rag-context-repair/model-editor.png'))
    page.get_by_role('button',name='保存',exact=True).click()
    expect(page.get_by_role('dialog')).not_to_be_visible()
    assert saves[0]['max_tokens']==8192 and saves[0]['context_window_tokens']==131072
    print('PASS: invalid budget prevents submission; corrected budget displays and saves')
    browser.close()

