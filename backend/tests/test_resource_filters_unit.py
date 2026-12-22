"""离线检查文件和知识文档查询，确保筛选在分页前执行并保留权限条件。"""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from app.api import files
from app.modules.rag import catalog


class QueryRecorder:
    # 初始化查询收集器，用于检查筛选和授权条件。
    def __init__(self):
        self.queries = []

    # 记录计数查询并返回零，使测试专注于生成的 SQL。
    def scalar(self, query):
        self.queries.append(query)
        return 0

    # 记录列表查询并返回空行。
    def scalars(self, query):
        self.queries.append(query)
        return []

    # 记录执行的语句并提供空结果的行读取接口。
    def execute(self, query):
        self.queries.append(query)
        return SimpleNamespace(all=lambda: [])


# 按 PostgreSQL 方言编译语句，供测试核对条件与参数。
def compile_sql(query):
    return query.compile(dialect=postgresql.dialect())


# 验证文件筛选同时应用于总数和当前页，且保留访问范围。
def test_file_filters_apply_to_total_and_page_without_removing_scope(monkeypatch):
    db = QueryRecorder()
    ctx = SimpleNamespace(org_id=uuid4(), member=SimpleNamespace(id=uuid4()), permissions={'files:read'})
    monkeypatch.setattr(catalog, 'file_links', lambda *args: {})
    result = files.list_files(db, ctx, page=2, page_size=20, q='  %_  ', status='ready', file_type='pdf')
    assert result['total'] == 0 and result['page'] == 2
    for query in db.queries:
        compiled = compile_sql(query)
        sql = str(compiled)
        assert 'kg_file' in sql and 'org_id =' in sql and 'owner_id =' in sql
        values = list(compiled.params.values())
        assert '/%/_' in values
        assert 'ready' in values and '.pdf' in values
    assert 'LIMIT' not in str(compile_sql(db.queries[0]))
    assert 'LIMIT' in str(compile_sql(db.queries[1]))


# 验证文档计数前已经应用目标筛选与访问控制。
def test_document_filters_retain_acl_and_target_before_count(monkeypatch):
    db = QueryRecorder()
    scope = SimpleNamespace(org_id=uuid4())
    kb_id, document_id = uuid4(), uuid4()
    checked = []

    # 提供测试数据库会话，以便捕获实际生成的筛选语句。
    @contextmanager
    def scoped(_scope):
        yield db

    monkeypatch.setattr(catalog, 'scoped', scoped)
    monkeypatch.setattr(catalog, 'base', lambda _db, _scope, ident: checked.append(ident))
    catalog.list_documents(scope, kb_id, 2, 20, '%_', 'processing', document_id)
    assert checked == [kb_id]
    for query in db.queries[:2]:
        compiled = compile_sql(query)
        sql = str(compiled)
        values = list(compiled.params.values())
        assert 'kg_doc' in sql and 'knowledge_base_id =' in sql and 'org_id =' in sql
        assert kb_id in values and document_id in values and '/%/_' in values
        assert ('queued', 'running') in values or ['queued', 'running'] in values
    assert 'LIMIT' not in str(compile_sql(db.queries[0]))
    assert 'LIMIT' in str(compile_sql(db.queries[1]))


# 验证深链接仍通过授权后的知识库查找入口。
def test_deep_link_uses_authorized_base_lookup(monkeypatch):
    db, scope, ident, row = object(), object(), uuid4(), object()

    # 核对传入的身份范围后提供同一测试会话。
    @contextmanager
    def scoped(current_scope):
        assert current_scope is scope
        yield db

    # 核对授权查找收到预期会话、访问范围及标识，再返回目标记录。
    def authorized_base(current_db, current_scope, current_id):
        assert (current_db, current_scope, current_id) == (db, scope, ident)
        return row

    monkeypatch.setattr(catalog, 'scoped', scoped)
    monkeypatch.setattr(catalog, 'base', authorized_base)
    monkeypatch.setattr(catalog, 'base_dict', lambda current_db, current_scope, current_row: {'id': ident} if current_row is row else None)
    assert catalog.get_base(scope, ident) == {'id': ident}
