"""离线检查评测选择器查询，验证所有者范围和搜索条件在分页前生效。"""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from app.api import evaluations


class Queries:
    # 初始化用于收集选择器查询的语句列表。
    def __init__(self):
        self.statements = []

    # 保存计数查询并返回固定总数，供核对筛选与分页。
    def scalar(self, statement):
        self.statements.append(statement)
        return 25

    # 收集列表查询并返回空结果，供测试检查生成的查询条件。
    def scalars(self, statement):
        self.statements.append(statement)
        return []


# 验证选择器在所有者范围内搜索，并按筛选条件计算总数。
@pytest.mark.parametrize('kind', ['datasets', 'runs'])
def test_selector_search_keeps_owner_scope_and_filtered_total(kind):
    db = Queries()
    org_id, owner_id = uuid4(), uuid4()
    ctx = SimpleNamespace(org_id=org_id, member=SimpleNamespace(id=owner_id), permissions={'evaluations:read'})
    arguments = dict(db=db, ctx=ctx, page=2, page_size=20, q='  audit_100%  ')
    if kind == 'runs':
        arguments['baseline_only'] = True
    result = getattr(evaluations, kind)(**arguments)
    assert result == {'items': [], 'total': 25, 'page': 2, 'page_size': 20}
    compiled = [statement.compile(dialect=postgresql.dialect()) for statement in db.statements]
    for query in compiled:
        assert org_id in query.params.values() and owner_id in query.params.values()
        assert 'audit/_100/%' in query.params.values(), 'LIKE metacharacters must be searched literally'
        if kind == 'runs':
            assert 'eval_runs.is_baseline IS true' in str(query)
    assert 'LIMIT' not in str(compiled[0]), 'total must count the filtered catalogue before pagination'
    assert 'LIMIT' in str(compiled[1]) and 'OFFSET' in str(compiled[1])


# 验证缺少读取权限时在访问数据库前就已拒绝请求。
def test_selector_without_read_permission_never_queries_database():
    db = Queries()
    ctx = SimpleNamespace(permissions=set())
    with pytest.raises(HTTPException) as failure:
        evaluations.runs(db=db, ctx=ctx, page=1, page_size=20, q='', baseline_only=True)
    assert failure.value.status_code == 403
    assert not db.statements
