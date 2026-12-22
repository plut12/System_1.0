"""验证工具目录反映已注册导出器的实际状态，并检查目录接口的访问权限。"""
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import current_context
from app.api.tools import router
from app.modules.tools import service
from app.modules.agents.loop_tools import TOOL_PERMISSIONS


# 验证工具目录仅报告已注册导出器，并明确显示缺失依赖。
def test_catalog_reports_only_registered_exporters_and_dependency_failures(monkeypatch):
    # 以受控已注册执行器替代实际实现，验证目录能力判断。
    monkeypatch.setattr(service, 'find_spec', lambda name: object())
    # 固定导出依赖已就绪，独立检查权限过滤。
    monkeypatch.setattr(service, 'export_ready', lambda: True)
    items = service.catalog()
    assert {item.key for item in items} == {'export-docx', 'export-pdf'}
    assert all(item.available and item.invocation_mode == 'agent' for item in items)
    assert all(item.agent_key == 'manuscript' for item in items)
    # 模拟导出依赖未就绪，确认工具目录显示真实不可用状态。
    monkeypatch.setattr(service, 'export_ready', lambda: False)
    items = {item.key: item for item in service.catalog()}
    assert items['export-docx'].available
    assert not items['export-pdf'].available and items['export-pdf'].unavailable_reason
    # 模拟执行器未注册，目录不能把预留工具标记为可执行。
    monkeypatch.setattr(service, 'find_spec', lambda name: None)
    assert all(not item.available and item.unavailable_reason for item in service.catalog())


# 验证工具目录需要 Agent 权限，读取目录不产生业务执行记录。
def test_tool_route_requires_agent_permission_and_is_read_only(monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix='/api/v1')
    permissions = set()
    # 构造仅具有本用例指定权限的作用域，隔离测试目录授权。
    from app.services import execution_policy
    from app.modules.agents import code_tasks
    from app.services import team_runs
    from uuid import uuid4
    org = uuid4()
    app.dependency_overrides[current_context] = lambda: SimpleNamespace(permissions=permissions, org_id=org)
    monkeypatch.setattr(execution_policy, 'org_policy', lambda db, oid: (None, execution_policy.OrganizationPolicy()))
    monkeypatch.setattr(code_tasks, 'available', lambda db, ctx: False)
    # 为权限分支提供已注册执行器，避免依赖检测干扰断言。
    monkeypatch.setattr(service, 'find_spec', lambda name: object())
    # 固定依赖就绪，让用例只验证权限不足时的结果。
    monkeypatch.setattr(service, 'export_ready', lambda: True)
    with TestClient(app) as client:
        assert client.get('/api/v1/tools').status_code == 403
        permissions.add('agents:use')
        response = client.get('/api/v1/tools')
        assert response.status_code == 200
        assert {item['key'] for item in response.json()} == {'export-docx', 'export-pdf', *TOOL_PERMISSIONS} - {team_runs.TOOL}
        assert all(item['available'] for item in response.json() if item['invocation_mode'] == 'agent')
        assert all(not item['available'] for item in response.json() if item['invocation_mode'] == 'planner')
        assert client.post('/api/v1/tools', json={}).status_code == 405
        assert client.post('/api/v1/tools/export-docx/invoke', json={}).status_code == 404
