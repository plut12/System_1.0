"""真实 API/数据库/MinIO/Milvus/Worker 与受控本地模型 HTTP 的 RAG 浏览器验收。"""
import json
import argparse
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from app.integrations.vector import MilvusVectorStore
from app.models.knowledge import KnowledgeDocument
from app.models.entities import ModelConfig
from app.core.secrets import decrypt_api_key
from tests.conftest import environment

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--embedding-config-id', type=UUID)
parser.add_argument('--chat-config-id', type=UUID)
parser.add_argument('--rerank-config-id', type=UUID)
args = parser.parse_args()
live = bool(args.embedding_config_id or args.chat_config_id or args.rerank_config_id)
if live and not (args.embedding_config_id and args.chat_config_id):
    parser.error('真实模型验收需同时指定 embedding-config-id 和 chat-config-id')
artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / ('rag-live-integration' if live else 'rag-integration')
artifacts.mkdir(parents=True, exist_ok=True)
report = {'mode': 'real_api_storage_vector_worker_controlled_local_model_http', 'result': 'running', 'checks': []}
if live:
    report['mode'] = 'real_api_storage_vector_worker_actual_saved_models_isolated_copies'
requests, errors = [], []


# 启动检索验收使用的本地模型服务，供浏览器走完整请求链路。
@contextmanager
def provider():
    class Handler(BaseHTTPRequestHandler):
        # 屏蔽检索测试服务的默认访问日志。
        def log_message(self, *args):
            pass
        # 记录模型接口及请求体，返回检索验收所需的模型响应。
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.path, body))
            if self.path.endswith('/embeddings'):
                assert all(isinstance(value, str) for value in body['input'])
                result = {'data': [{'index': index, 'embedding': [1., .3, .5, .1]} for index, _ in enumerate(body['input'])]}
                raw = json.dumps(result).encode()
                content_type = 'application/json'
            elif self.path.endswith('/rerank'):
                raw = json.dumps({'results': [{'index': index, 'relevance_score': 1. / (index + 1)} for index, _ in enumerate(body['documents'])]}).encode()
                content_type = 'application/json'
            else:
                assert self.path.endswith('/chat/completions') and body.get('stream')
                raw = ('data: ' + json.dumps({'choices': [{'delta': {'content': '救生艇应每月进行检查，并保留检查记录[1]。'}}]}, ensure_ascii=False) + '\n\ndata: [DONE]\n\n').encode()
                content_type = 'text/event-stream'
            self.send_response(200); self.send_header('Content-Type', content_type); self.send_header('Content-Length', str(len(raw))); self.end_headers()
            self.wfile.write(raw)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}/v1'
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=3)


# 校验接口状态并返回检索验收所需的数据。
def require(response):
    response.raise_for_status()
    return response.json()


engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Rag-browser-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
env = next(fixture)
account = env.accounts['one_admin']
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=45, headers={'Origin': 'http://127.0.0.1:15173'})
try:
    with (nullcontext(None) if live else provider()) as endpoint:
        token = require(api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug}))['access_token']
        api.headers['Authorization'] = 'Bearer ' + token
        health = require(api.get('/system/health'))
        assert health['features']['rag'] and health['worker_heartbeats']['rag-worker']
        report['checks'].append('system_reports_real_rag_capability_and_worker_heartbeat')
        for kind, label in [('chat', '问答模型'), ('embedding', '入库嵌入'), ('rerank', '检索重排')]:
            body = {'name': label, 'provider': 'api', 'model_type': kind,
                'base_url': endpoint, 'model_name': kind + '-' + uuid4().hex, 'max_tokens': 512,
                'context_window_tokens': 16384, 'is_default': True}
            if live:
                ident = getattr(args, kind + '_config_id')
                if not ident:
                    continue
                with Session(engine) as db:
                    source = db.get(ModelConfig, ident)
                    if not source or not source.is_enabled or source.model_type != kind:
                        raise ValueError('需要已启用且用途匹配的模型配置')
                    body.update({key: getattr(source, key) for key in ('provider', 'base_url', 'model_name', 'temperature', 'context_window_tokens')})
                    body['max_tokens'] = min(source.max_tokens, 512)
                    if source.api_key_encrypted:
                        body['api_key'] = decrypt_api_key(source.api_key_encrypted, source.org_id, source.id)
                    report.setdefault('models', {})[kind] = {'source_config_id': str(source.id), 'provider': source.provider, 'model_name': source.model_name}
            require(api.post('/model-configs', json=body))
            body.pop('api_key', None)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
            page.on('pageerror', lambda error: errors.append(str(error)))
            # 为浏览器登录请求指定本轮检索测试组织。
            def org_login(route):
                data = route.request.post_data_json; data['org_slug'] = account.org_slug
                route.continue_(post_data=json.dumps(data))
            page.route('**/api/v1/auth/login', org_login)
            try:
                page.goto('http://127.0.0.1:15173')
                page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
                page.get_by_role('textbox', name='密码', exact=True).fill(password)
                page.get_by_role('button', name='登录', exact=True).click()
                page.wait_for_url('http://127.0.0.1:15173/')
                page.goto('http://127.0.0.1:15173/knowledge')
                page.get_by_role('button', name='新建知识库', exact=True).first.click()
                modal = page.get_by_role('dialog')
                modal.get_by_role('textbox', name='知识库名称', exact=True).fill('海工规范验收库')
                modal.get_by_label('知识库嵌入模型', exact=True).click()
                page.locator('.n-base-select-option').filter(has_text='入库嵌入').click()
                if not live or args.rerank_config_id:
                    modal.get_by_label('知识库重排模型', exact=True).click()
                    page.locator('.n-base-select-option').filter(has_text='检索重排').click()
                modal.get_by_role('button', name='保存知识库', exact=True).click()
                expect(page.get_by_role('heading', name='海工规范验收库', exact=True)).to_be_visible()
                page.get_by_label('上传知识文档', exact=True).set_input_files({'name': '海工安全规范.txt', 'mimeType': 'text/plain',
                    'buffer': '第一章 安全管理\n第一条 救生艇应每月进行检查，并保留检查记录。\n第二条 推进设备应每年进行检验。'.encode()})
                page.get_by_role('dialog').get_by_role('button', name='开始上传（1）', exact=True).click()
                expect(page.locator('tbody tr').first).to_contain_text('已就绪', timeout=90000)
                report['checks'].append('ui_create_upload_real_worker_parse_embed_vector_publish')
                page.get_by_role('textbox', name='检索知识库内容', exact=True).fill('救生艇多久检查？')
                page.get_by_role('button', name='检索', exact=True).click()
                expect(page.locator('.knowledge-evidence').first).to_contain_text('海工安全规范.txt', timeout=45000)
                if not live:
                    assert any(path.endswith('/embeddings') for path, body in requests)
                    assert any(path.endswith('/rerank') for path, body in requests)
                page.screenshot(path=str(artifacts / 'knowledge-desktop.png'), full_page=True)
                report['checks'].append('hybrid_retrieval_with_real_http_embedding_and_rerank')
                kb = require(api.get('/rag/knowledge-bases'))['items'][0]
                diagnostic = require(api.post('/rag/query', json={'query': '救生艇多久检查', 'knowledge_base_ids': [kb['id']]}))
                assert any('vector' in source['channels'] for source in diagnostic['citations'])
                report['retrieval_diagnostics'] = diagnostic['diagnostics']
                document = require(api.get(f"/rag/knowledge-bases/{kb['id']}/documents"))['items'][0]
                files = require(api.get('/files'))['items']
                assert len(files) == 1 and files[0]['knowledge_bases'][0]['id'] == kb['id']
                # 真正重新上传相同字节（同名/改名）并从文件空间加入，不能生成新索引任务。
                original_bytes = api.get('/files/' + files[0]['id'] + '/download').content
                embedding_calls = sum(path.endswith('/embeddings') for path, _ in requests)
                before_jobs = require(api.get(f"/rag/knowledge-bases/{kb['id']}/documents"))['items']
                with TemporaryDirectory(prefix='rag-folder-') as directory:
                    folder = Path(directory) / '知识资料包'
                    (folder / '子目录').mkdir(parents=True)
                    (folder / '规范复制.txt').write_bytes(original_bytes)
                    (folder / '子目录' / '规范重传.txt').write_bytes(original_bytes)
                    (folder / '不支持.exe').write_bytes(b'not-a-document')
                    with page.expect_file_chooser() as chooser:
                        page.get_by_role('button', name='上传文件夹', exact=True).click()
                    chooser.value.set_files(str(folder))
                    expect(page.get_by_role('dialog')).to_contain_text('待上传 2 份')
                    expect(page.get_by_role('dialog')).to_contain_text('跳过 1 份')
                    page.get_by_role('dialog').get_by_role('button', name='开始上传（2）', exact=True).click()
                    expect(page.locator('.knowledge-upload-result')).to_contain_text('2 份重复资料已跳过')
                    expect(page.locator('tbody tr')).to_have_count(1)
                    if not live:
                        assert sum(path.endswith('/embeddings') for path, _ in requests) == embedding_calls
                    report['checks'].append('native_folder_nested_real_upload_deduplicates_without_new_embedding_and_skips_unsupported')
                with page.expect_response(lambda response: response.url.endswith('/rag/index-jobs') and response.request.method == 'POST'):
                    page.get_by_label('上传知识文档', exact=True).set_input_files([
                        {'name': '海工安全规范.txt', 'mimeType': 'text/plain', 'buffer': original_bytes},
                        {'name': '海工安全规范副本.txt', 'mimeType': 'text/plain', 'buffer': original_bytes},
                    ])
                    page.get_by_role('dialog').get_by_role('button', name='开始上传（2）', exact=True).click()
                expect(page.get_by_text('2 份资料已存在，已跳过重复处理', exact=True)).to_be_visible()
                expect(page.locator('tbody tr')).to_have_count(1)
                page.get_by_role('button', name='从文件空间加入', exact=True).click()
                picker = page.get_by_role('dialog')
                picker.locator('.knowledge-picker label').filter(has_text='海工安全规范副本.txt').get_by_role('checkbox').click()
                picker.get_by_role('button', name='加入 1 份文件', exact=True).click()
                expect(page.get_by_text('1 份资料已存在，已跳过重复处理', exact=True)).to_be_visible()
                after_docs = require(api.get(f"/rag/knowledge-bases/{kb['id']}/documents"))['items']
                assert [(row['id'], row['active_version'], row['chunk_count']) for row in after_docs] == [
                    (row['id'], row['active_version'], row['chunk_count']) for row in before_jobs]
                if not live:
                    assert sum(path.endswith('/embeddings') for path, _ in requests) == embedding_calls
                page.screenshot(path=str(artifacts / 'knowledge-deduplicated.png'), full_page=True)
                report['checks'].append('same_name_renamed_upload_and_file_picker_reuse_published_document_without_embedding')
                page.get_by_role('button', name='重新索引', exact=True).click()
                expect(page.locator('tbody tr').first).to_contain_text('可用 v2', timeout=90000)
                if not live:
                    assert sum(path.endswith('/embeddings') for path, _ in requests) > embedding_calls
                page.reload()
                expect(page.locator('tbody tr')).to_have_count(1)
                expect(page.locator('tbody tr').first).to_contain_text('可用 v2')
                report['checks'].append('explicit_reindex_still_rebuilds_and_one_document_survives_refresh')
                page.get_by_role('checkbox', name='全选当前页文档', exact=True).check()
                page.get_by_role('button', name='批量重新索引', exact=True).click()
                page.get_by_role('dialog').get_by_role('button', name='确认重新索引', exact=True).click()
                expect(page.locator('.knowledge-batch-result')).to_contain_text('已提交重新索引 1 份')
                expect(page.locator('tbody tr').first).to_contain_text('可用 v3', timeout=90000)
                expect(page.get_by_role('region', name='文档批量操作')).to_contain_text('已选 0 份')
                report['checks'].append('bulk_reindex_uses_real_api_worker_and_publishes_next_version')
                page.goto('http://127.0.0.1:15173/files')
                expect(page.locator('tbody')).to_contain_text('海工规范验收库')
                page.screenshot(path=str(artifacts / 'files-knowledge.png'), full_page=True)
                page.goto('http://127.0.0.1:15173/')
                page.get_by_role('button', name='添加资料', exact=True).click()
                page.get_by_role('menuitem', name='使用知识库', exact=True).click()
                picker = page.get_by_role('dialog', name='选择知识库', exact=True)
                picker.get_by_role('checkbox', name='选择知识库 海工规范验收库', exact=True).check()
                picker.get_by_role('button', name='应用选择（1）', exact=True).click()
                expect(page.locator('.composer-skill-chip')).to_contain_text('海工规范验收库')
                page.get_by_role('textbox', name='输入内容', exact=True).fill('救生艇应多久检查？')
                page.get_by_role('button', name='发送消息', exact=True).click()
                expect(page.get_by_role('button', name='查看引用来源 1', exact=True)).to_be_visible(timeout=90000)
                expect(page.locator('.assistant-markdown')).to_contain_text('每月')
                conversation_id = page.url.rsplit('/', 1)[-1]
                if not live:
                    assert any('知识库参考片段 [1]' in message['content'] for path, body in requests if path.endswith('/chat/completions') for message in body['messages'])
                page.reload()
                page.get_by_role('button', name='查看引用来源 1', exact=True).click()
                expect(page.locator('.rag-source')).to_contain_text('海工安全规范.txt')
                expect(page.locator('.rag-source.is-active')).to_have_attribute('data-source-number', '1')
                with page.expect_download() as pending:
                    page.locator('.rag-source').get_by_role('button', name='下载来源原件', exact=True).click()
                assert pending.value.suggested_filename == '海工安全规范.txt'
                page.screenshot(path=str(artifacts / 'chat-citations.png'), full_page=True)
                page.keyboard.press('Escape')
                expect(page.locator('.rag-evidence-drawer')).to_have_count(0)
                report['checks'].append('ask_selection_real_sse_evidence_actual_citations_refresh_and_authorized_download')
                page.set_viewport_size({'width': 390, 'height': 844})
                page.screenshot(path=str(artifacts / 'chat-mobile.png'), full_page=True)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.goto('http://127.0.0.1:15173/knowledge')
                expect(page.get_by_role('heading', name='海工规范验收库', exact=True)).to_be_visible()
                expect(page.locator('tbody tr').first).to_contain_text('已就绪')
                page.wait_for_load_state('networkidle')
                page.screenshot(path=str(artifacts / 'knowledge-mobile.png'), full_page=True)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                report['checks'].append('desktop_and_mobile_no_horizontal_page_overflow')
                assert api.delete('/files/' + files[0]['id']).status_code == 200
                assert require(api.post('/rag/query', json={'query': '救生艇', 'knowledge_base_ids': [kb['id']]}))['hits'] == []
                assert api.get('/rag/documents/' + document['id'] + '/download').status_code == 404
                history = require(api.get(f'/conversations/{conversation_id}/messages'))['items'][-1]
                assert not history['run']['rag']['citations'] and not history['run']['rag']['candidates']
                report['checks'].append('file_delete_revokes_retrieval_download_and_history_source_text')
                # 两份独立原件经真实入库后批量移出，验证只撤销知识索引、原件仍可下载。
                before_batch_count = require(api.get(f"/rag/knowledge-bases/{kb['id']}/documents"))['total']
                batch_files = []
                for label in ('甲', '乙'):
                    content = f'批量移出验收{label}：检查记录必须独立留存。'.encode()
                    original = require(api.post('/files', files={'file': (f'批量移出样例{label}.txt', content, 'text/plain')}))
                    batch_files.append((original, content))
                require(api.post('/rag/index-jobs', json={'knowledge_base_id': kb['id'],
                    'file_ids': [original['id'] for original, _ in batch_files], 'client_request_id': str(uuid4())}))
                assert require(api.get(f"/rag/knowledge-bases/{kb['id']}/documents"))['total'] == before_batch_count + 2
                page.reload()
                for original, _ in batch_files:
                    expect(page.locator('tbody tr').filter(has_text=original['name'])).to_contain_text('已就绪', timeout=90000)
                    page.get_by_role('checkbox', name='选择文档 ' + original['name'], exact=True).check()
                page.get_by_role('button', name='批量移出', exact=True).click()
                page.get_by_role('dialog').get_by_role('button', name='确认移出', exact=True).click()
                expect(page.locator('.knowledge-batch-result')).to_contain_text('已移出 2 份')
                for original, content in batch_files:
                    expect(page.locator('tbody tr').filter(has_text=original['name'])).to_have_count(0)
                    assert api.get('/files/' + original['id'] + '/download').content == content
                assert require(api.get(f"/rag/knowledge-bases/{kb['id']}/documents"))['total'] == before_batch_count
                report['checks'].append('bulk_remove_two_real_documents_preserves_original_download_bytes')
                assert not errors, errors
                report['result'] = 'passed'
            except Exception:
                page.screenshot(path=str(artifacts / 'failure.png'), full_page=True)
                raise
            finally:
                browser.close()
finally:
    report['javascript_errors'] = errors
    report['http_calls'] = {endpoint: sum(path == endpoint for path, _ in requests) for endpoint in sorted({path for path, _ in requests})}
    (artifacts / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    api.close()
    # 等待本测试的持久任务结束，避免清理与 Worker 发布竞争。
    for _ in range(100):
        with Session(engine) as db:
            from app.models.knowledge import KnowledgeJob
            active = db.scalar(select(KnowledgeJob.id).where(KnowledgeJob.org_id.in_(env.org_ids), KnowledgeJob.status.in_(['queued', 'running'])).limit(1))
        if not active:
            break
        sleep(.1)
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose()
print(json.dumps(report, ensure_ascii=False))
