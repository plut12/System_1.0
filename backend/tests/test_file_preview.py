"""真实私有对象预览：权限、文本边界和连接回收，不调用模型。"""
from io import BytesIO
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api import files
from app.main import app
from app.models.entities import AuditLog, FileAsset
from sqlalchemy import select


# 上传隔离测试文件，确保预览读取私有 MinIO 中的真实字节。
def upload(client, raw=b"# Report\n\nactual object bytes", name="report.md"):
    result = client.post("/api/v1/files", files={"file": (name, raw, "text/markdown")})
    assert result.status_code == 201, result.text
    return result.json()


# 中文、BOM、原始 HTML 和链接完整保留为 JSON 文本，并留下可审计读取记录。
def test_markdown_preview_real_object_authorization_and_audit(environment, owner_engine):
    member = environment.client("one_member")
    content = '# 最终报告\n\n| 项目 | 结论 |\n|---|---|\n| RAG | 已完成 |\n\n<script>alert(1)</script>\n[来源](https://example.com)'
    file = upload(member, b"\xef\xbb\xbf" + content.encode())
    path = f"/api/v1/files/{file['id']}/preview"
    response = member.get(path)
    assert response.status_code == 200, response.text
    assert response.json() == {"id": file['id'], "name": file['name'], "content": content, "size_bytes": file['size_bytes']}
    assert response.headers['cache-control'] == 'private, no-store'
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert not any(key in response.json() for key in ['object_key', 'bucket', 'url'])
    assert member.get(path.replace('/preview', '/download')).content == b"\xef\xbb\xbf" + content.encode()
    assert environment.client('one_admin').get(path).status_code == 200  # 明确授予 read_all 的管理员。
    assert environment.client('one_auditor').get(path).status_code == 403
    assert environment.client('two_admin').get(path).status_code == 404
    with TestClient(app) as anonymous:
        assert anonymous.get(path).status_code == 401
    # 同组织普通成员不能预览管理员私有文件。
    private = upload(environment.client('one_admin'))
    assert member.get(f"/api/v1/files/{private['id']}/preview").status_code == 404
    with Session(owner_engine) as db:
        assert db.scalar(select(AuditLog).where(AuditLog.org_id == environment.accounts['one_member'].org_id,
                                               AuditLog.action == 'file.preview')) is not None
    assert member.delete(f"/api/v1/files/{file['id']}").status_code == 200
    assert member.get(path).status_code == 404


# 不把其他文件、未就绪对象或非 UTF-8 二进制强制解释为 Markdown。
@pytest.mark.parametrize('raw,name,state,status,code', [
    (b'word data', 'report.docx', 'ready', 415, 'PREVIEW_TYPE'),
    (b'# report', 'report.md', 'failed', 409, 'FILE_NOT_READY'),
    (b'\xff\xfe\x00', 'report.md', 'ready', 422, 'PREVIEW_ENCODING'),
    (b'# report\x00hidden', 'report.md', 'ready', 422, 'PREVIEW_ENCODING'),
    (b'x' * (files.MARKDOWN_PREVIEW_BYTES + 1), 'report.md', 'ready', 413, 'PREVIEW_TOO_LARGE'),
], ids=['unsupported', 'not-ready', 'invalid-utf8', 'binary-nul', 'too-large'])
def test_preview_type_state_encoding_and_metadata_limit(environment, owner_engine, raw, name, state, status, code):
    client = environment.client('one_member')
    file = upload(client, raw, name)
    if state != 'ready':
        with Session(owner_engine) as db, db.begin():
            db.get(FileAsset, UUID(file['id'])).status = state
    result = client.get(f"/api/v1/files/{file['id']}/preview")
    assert result.status_code == status, result.text
    assert result.json()['error']['code'] == code


# 对象大于元数据时也必须截断读取，任何终态都回收存储连接。
def test_preview_actual_byte_limit_and_stream_cleanup(environment, monkeypatch):
    client = environment.client('one_member')
    file = upload(client)

    class Stream(BytesIO):
        released = False

        # 记录连接归还，防止大文件拒绝路径耗尽连接池。
        def release_conn(self):
            self.released = True

    stream = Stream(b'x' * (files.MARKDOWN_PREVIEW_BYTES + 2))
    monkeypatch.setattr(files, 'object_storage', lambda: type('Storage', (), {'get_object': lambda *_: stream})())
    response = client.get(f"/api/v1/files/{file['id']}/preview")
    assert response.status_code == 413
    assert stream.closed and stream.released
