"""原生目录选择与真实Vue页面验收；API受控，仅上传临时目录内的测试文件。"""
import hashlib
import json
from email import policy
from email.parser import BytesParser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'knowledge-folder-upload'
artifacts.mkdir(parents=True, exist_ok=True)
report = {'mode': 'real_browser_native_directory_controlled_api_no_business_data', 'result': 'running', 'checks': []}
now = '2026-10-26T02:00:00Z'
originals, documents, uploads, admissions, errors, unexpected, held = {}, {}, [], [], [], [], []
hold_next = False
can_write = True


# 构造目标知识库的标识、名称及文件夹验收所需的元数据。
def base(ident):
    return {'id': ident, 'name': '海工项目资料' if ident == 'owned' else '共享资料', 'description': '', 'visibility': 'private',
            'owner_id': 'member', 'can_manage': ident == 'owned', 'embedding_model_id': 'embedding', 'rerank_model_id': None,
            'chunk_size': 900, 'chunk_overlap': 120, 'revision': 1, 'document_count': len(documents),
            'ready_count': len(documents), 'processing_count': 0, 'created_at': now}


# 为上传文件分配测试标识，并登记原始文件供后续入库操作引用。
def uploaded(name, content):
    ident = f'file-{len(originals)}'
    original = {'id': ident, 'name': name, 'status': 'ready'}
    originals[ident] = {**original, 'content': content}
    return original


@contextmanager
def upload_receiver():
    """浏览器实际发送文件字节；CDP拦截的post_data_buffer会省略磁盘文件内容。"""
    class Handler(BaseHTTPRequestHandler):
        # 屏蔽文件夹上传测试服务的默认 HTTP 日志。
        def log_message(self, *args):
            pass

        # 解析浏览器发来的分段上传内容，使测试能核对真正提交的文件。
        def do_POST(self):
            global hold_next
            mime = BytesParser(policy=policy.default).parsebytes(
                b'Content-Type: ' + self.headers['Content-Type'].encode() + b'\r\n\r\n'
                + self.rfile.read(int(self.headers['Content-Length'])))
            part = next(mime.iter_parts())
            name, content = part.get_filename(), part.get_payload(decode=True)
            uploads.append(name)
            if hold_next:
                hold_next = False
                release = Event(); held.append(release)
                if not release.wait(30):
                    self.send_error(504); return
            failed = name == 'upload-fail.txt'
            result = {'error': {'code': 'STORAGE_UNAVAILABLE', 'message': '测试上传暂不可用'}} if failed else uploaded(name, content)
            raw = json.dumps(result).encode()
            self.send_response(503 if failed else 201)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers(); self.wfile.write(raw)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}/files'
    finally:
        for release in held: release.set()
        server.shutdown(); server.server_close(); thread.join(timeout=3)


# 模拟文件夹导入过程中读取知识库、上传结果及操作文档的接口。
def handle(route):
    path, method = urlsplit(route.request.url).path.removeprefix('/api/v1'), route.request.method
    if path in ('/auth/refresh', '/auth/login'): result = {'access_token': 'folder-fixture'}
    elif path == '/auth/me':
        result = {'id': 'user', 'membership_id': 'member', 'username': 'fixture', 'display_name': '工作台管理员', 'authz_version': 1,
                  'org': {'id': 'org', 'name': '海工项目组'}, 'is_system_admin': False,
                  'permissions': ['chat:use', 'rag:read', 'rag:write', 'files:read'] + (['files:write'] if can_write else [])}
    elif path == '/conversations': result = {'items': [], 'total': 0, 'page': 1, 'page_size': 30}
    elif path == '/rag/options':
        result = {'embedding_models': [], 'rerank_models': [], 'worker_online': True, 'ocr_available': True,
                  'formats': ['.txt', '.md', '.pdf'], 'max_upload_bytes': 1024}
    elif path == '/rag/knowledge-bases': result = {'items': [base('owned'), base('shared')], 'total': 2, 'page': 1, 'page_size': 12}
    elif path.startswith('/rag/knowledge-bases/') and path.endswith('/documents'):
        result = {'items': list(documents.values()), 'total': len(documents), 'page': 1, 'page_size': 20}
    elif path == '/files' and method == 'POST':
        route.continue_(url=upload_endpoint); return
    elif path == '/rag/index-jobs':
        ident = route.request.post_data_json['file_ids'][0]
        original = originals[ident]
        admissions.append(original['name'])
        if original['name'] == 'index-fail.txt':
            route.fulfill(status=503, json={'error': {'code': 'RAG_UNAVAILABLE', 'message': '测试入库暂不可用'}}); return
        digest = hashlib.sha256(original['content']).hexdigest()
        reused = digest in documents
        if not reused:
            documents[digest] = {'id': digest, 'knowledge_base_id': 'owned', 'file_id': ident, 'name': original['name'], 'file_status': 'ready',
                                'size_bytes': len(original['content']), 'status': 'ready', 'stage': 'ready', 'version': 1, 'active_version': 1,
                                'chunk_count': 1, 'page_count': 1, 'error_code': None, 'error_message': None, 'updated_at': now, 'progress': None}
        result = {'job_id': digest, 'status': 'succeeded', 'job_ids': [digest], 'document_ids': [digest], 'queued_count': int(not reused), 'reused_count': int(reused)}
    else:
        unexpected.append(path); route.fulfill(status=500, json={'error': {'message': path}}); return
    route.fulfill(json=result)


with TemporaryDirectory(prefix='knowledge-folder-') as temporary, upload_receiver() as upload_endpoint, sync_playwright() as playwright:
    folder = Path(temporary) / '项目资料'
    (folder / '子目录甲').mkdir(parents=True); (folder / '子目录乙').mkdir()
    (folder / '规范.txt').write_text('海工平台安全检查要求。', encoding='utf-8')
    (folder / '子目录甲' / '同名.md').write_text('甲设备应每月检查。', encoding='utf-8')
    (folder / '子目录乙' / '同名.md').write_text('乙设备应每年检查。', encoding='utf-8')
    (folder / '说明.exe').write_bytes(b'unsupported')
    (folder / '空白.txt').touch(); (folder / '过大.pdf').write_bytes(b'x' * 1025)
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
    page.route('**/api/v1/**', handle)
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        page.goto('http://127.0.0.1:15173/knowledge')
        expect(page.get_by_role('heading', name='海工项目资料', exact=True)).to_be_visible()
        page.get_by_role('button', name='上传并处理', exact=True).click()
        modal = page.get_by_role('dialog')
        expect(modal).to_contain_text('选择一个或多个文件')
        expect(modal.get_by_role('button', name='开始上传', exact=True)).to_be_disabled()
        page.screenshot(path=str(artifacts / 'upload-dialog.png'), full_page=True)
        with page.expect_file_chooser() as chooser:
            modal.get_by_role('button', name='选择文件夹', exact=True).click()
        assert chooser.value.element.evaluate('(input) => input.webkitdirectory')
        chooser.value.set_files(str(folder))
        expect(modal).to_contain_text('待上传 3 份')
        expect(modal).to_contain_text('跳过 3 份')
        expect(modal).to_contain_text('项目资料/子目录甲/同名.md')
        expect(modal).to_contain_text('项目资料/子目录乙/同名.md')
        modal.get_by_text('查看跳过的文件', exact=True).click()
        expect(modal).to_contain_text('不支持的文件格式')
        expect(modal).to_contain_text('空文件')
        expect(modal).to_contain_text('超过单文件大小上限')
        assert not uploads
        page.screenshot(path=str(artifacts / 'folder-preview.png'), full_page=True)
        report['checks'].append('native_directory_picker_nested_paths_preview_filters_before_any_upload')

        modal.get_by_role('button', name='开始上传（3）', exact=True).click()
        expect(page.locator('.knowledge-upload-result')).to_contain_text('3 份资料已加入处理队列')
        expect(page.locator('tbody tr')).to_have_count(3)
        assert len(uploads) == len(admissions) == 3
        assert uploads.count('同名.md') == 2
        assert all('/' not in name and '\\' not in name for name in uploads)
        assert {original['content'] for original in originals.values()} == {
            path.read_bytes() for path in folder.rglob('*') if path.suffix in ('.txt', '.md') and path.stat().st_size}
        report['checks'].append('nested_documents_upload_as_real_files_with_distinct_same_basename_content')

        with page.expect_file_chooser() as chooser:
            page.get_by_role('button', name='上传文件夹', exact=True).click()
        chooser.value.set_files(str(folder))
        modal.get_by_role('button', name='开始上传（3）', exact=True).click()
        expect(page.locator('.knowledge-upload-result')).to_contain_text('3 份重复资料已跳过')
        expect(page.locator('tbody tr')).to_have_count(3)
        report['checks'].append('toolbar_folder_entry_and_repeat_folder_reuse_content_deduplication')

        page.get_by_label('上传知识文档', exact=True).set_input_files([
            {'name': 'upload-fail.txt', 'mimeType': 'text/plain', 'buffer': b'upload fail'},
            {'name': 'index-fail.txt', 'mimeType': 'text/plain', 'buffer': b'index fail'},
            {'name': 'continue.txt', 'mimeType': 'text/plain', 'buffer': b'continue after failures'},
        ])
        modal.get_by_role('button', name='开始上传（3）', exact=True).click()
        expect(page.locator('.knowledge-upload-result')).to_contain_text('2 份未完成')
        expect(page.locator('.knowledge-upload-result')).to_contain_text('原件已保存在文件空间')
        expect(page.locator('tbody')).to_contain_text('continue.txt')
        report['checks'].append('multiple_file_upload_continues_after_upload_or_admission_failure_and_keeps_saved_original')

        hold_next = True
        page.get_by_label('上传知识文档', exact=True).set_input_files([
            {'name': 'stop-first.txt', 'mimeType': 'text/plain', 'buffer': b'finish current'},
            {'name': 'stop-second.txt', 'mimeType': 'text/plain', 'buffer': b'never upload'},
        ])
        with page.expect_request(lambda request: request.method == 'POST' and request.url.endswith('/api/v1/files')):
            modal.get_by_role('button', name='开始上传（2）', exact=True).click()
        page.get_by_role('button', name='停止上传', exact=True).click()
        expect(page.get_by_role('button', name='上传文件夹', exact=True)).to_be_disabled()
        assert held, '浏览器应已将当前文件发送到测试接收器'
        held.pop().set()
        expect(page.locator('.knowledge-upload-result')).to_contain_text('1 份未提交')
        assert 'stop-first.txt' in admissions and 'stop-second.txt' not in uploads
        report['checks'].append('stop_finishes_current_file_and_prevents_remaining_uploads')

        page.get_by_role('button', name='上传并处理', exact=True).click()
        for width in (390, 320):
            page.set_viewport_size({'width': width, 'height': 844})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            expect(modal.get_by_role('button', name='选择文件夹', exact=True)).to_be_in_viewport()
            page.screenshot(path=str(artifacts / f'upload-mobile-{width}.png'), full_page=True)
        modal.get_by_role('button', name='取消', exact=True).click()
        page.set_viewport_size({'width': 1440, 'height': 1000})
        report['checks'].append('unified_light_dialog_and_both_selection_buttons_fit_390_and_320_pixels')

        page.locator('.knowledge-choice').filter(has_text='共享资料').click()
        expect(page.get_by_role('button', name='上传文件夹', exact=True)).to_have_count(0)
        can_write = False
        page.reload()
        expect(page.get_by_role('button', name='上传文件夹', exact=True)).to_have_count(0)
        assert not errors, errors
        assert not unexpected, unexpected
        report['checks'].append('read_only_library_and_missing_upload_permission_have_no_upload_entry')
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'; page.screenshot(path=str(artifacts / 'failure.png'), full_page=True); raise
    finally:
        report.update(page_errors=errors, unexpected_requests=unexpected)
        (artifacts / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close()
        print(json.dumps(report, ensure_ascii=True))
