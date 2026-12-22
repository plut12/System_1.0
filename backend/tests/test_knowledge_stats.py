"""验证知识库统计按授权汇总已发布的数据，并在索引重建期间保持正确。"""
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.entities import FileAsset
from app.models.knowledge import KnowledgeDocument
from tests.test_rag_pipeline import setup_rag as setup_rag, submit
from tests.test_knowledge_access import share


# 验证知识库统计只包含可见范围，并正确反映重建。
def test_knowledge_totals_scope_and_rebuilds(setup_rag, owner_engine):
    env, admin, owner, kb, original, _ = setup_rag
    # 读取知识库清单并核对状态，供比较各阶段统计使用。
    def stats(client=owner):
        response = client.get('/api/v1/rag/knowledge-bases')
        assert response.status_code == 200, response.text
        return next(row for row in response.json()['items'] if row['id'] == kb['id'])

    empty = stats()
    assert [empty[key] for key in ('document_count', 'ready_count', 'processing_count', 'failed_count', 'chunk_count', 'total_size_bytes')] == [0] * 6
    first = submit(owner, kb, original)['document_ids'][0]
    upload = owner.post('/api/v1/files', files={'file': ('second.txt', b'new distinct text', 'text/plain')})
    assert upload.status_code == 201
    second = submit(owner, kb, upload.json())['document_ids'][0]
    # 构建新版本期间或构建失败后，旧的已发布版本仍可使用。
    with Session(owner_engine) as db, db.begin():
        a, b = db.get(KnowledgeDocument, UUID(first)), db.get(KnowledgeDocument, UUID(second))
        a.status, a.version, a.active_version, a.chunk_count = 'running', 2, 1, 1234
        b.status, b.version, b.active_version, b.chunk_count = 'failed', 2, 1, 23
    value = stats()
    assert (value['document_count'], value['ready_count'], value['processing_count'], value['failed_count'], value['chunk_count']) == (2, 2, 1, 1, 1257)
    assert value['total_size_bytes'] == original['size_bytes'] + upload.json()['size_bytes']
    share(owner, kb, [{'subject_type': 'member', 'subject_id': str(env.accounts['one_admin'].member_id), 'profile': 'reader_v1'}])
    assert stats(admin)['chunk_count'] == 1257
    restriction = owner.put(f'/api/v1/rag/access/documents/{second}/restriction', json={'expected_acl_version': 1, 'acl_mode': 'restricted', 'grants': []})
    assert restriction.status_code == 200, restriction.text
    visible = stats(admin)
    assert (visible['document_count'], visible['chunk_count'], visible['failed_count'], visible['total_size_bytes']) == (1, 1234, 0, original['size_bytes'])
    # 尚未发布的计数不计入可用分块总数。
    with Session(owner_engine) as db, db.begin():
        db.get(KnowledgeDocument, UUID(first)).active_version = 0
        db.get(FileAsset, UUID(upload.json()['id'])).status = 'deleted'
    value = stats()
    assert (value['document_count'], value['ready_count'], value['chunk_count'], value['total_size_bytes']) == (1, 0, 0, original['size_bytes'])
    with Session(owner_engine) as db, db.begin():
        db.get(KnowledgeDocument, UUID(first)).status = 'deleted'
    assert stats()['document_count'] == stats()['chunk_count'] == stats()['total_size_bytes'] == 0
