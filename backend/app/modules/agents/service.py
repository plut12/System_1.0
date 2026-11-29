"""内置文稿 Agent 协议适配；运行事实由 services.agent_runs 维护。"""
import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from sqlalchemy import select
from app.core.db import SessionFactory, set_memory_scope
from app.core.errors import fail
from app.models.agents import AgentEvent as StoredEvent
from app.models.entities import AuthSession, Conversation, ModelConfig, User, Membership
from app.models.catalog import Agent
from app.services import definition_catalog as definitions
from app.modules.agents.contracts import AgentEvent, AgentRunRef
from app.modules.agents.manuscript.contracts import ManuscriptRequest, VERSION_ID
from app.services import agent_runs as runs


# 把扩展调用作用域转换为运行服务使用的组织、成员和权限上下文。
def context(scope, db):
    if not scope.session_id:
        fail(401, 'SESSION_REQUIRED', '执行需要完整登录上下文')
    member, user, session = db.get(Membership, scope.member_id), db.get(User, scope.user_id), db.get(AuthSession, scope.session_id)
    if not member or not user or not session:
        fail(401, 'SESSION_REQUIRED', '登录上下文已失效')
    return SimpleNamespace(org_id=scope.org_id, member=member, user=user, session=session, permissions=set(scope.permissions))


# 在本人运行范围读取指定序号后的持久事件，返回事件批次和当前终态。
def load_events(scope, run_id, after, session_id=None):
    with SessionFactory.begin() as db:
        set_memory_scope(db, scope.org_id, scope.member_id)
        if 'agents:use' not in runs.permissions(db, scope.org_id, scope.member_id):
            fail(403, 'FORBIDDEN', 'Agent 访问权限已失效')
        if session_id:
            session, user = db.get(AuthSession, session_id), db.get(User, scope.user_id)
            if not session or not user or session.revoked_at or session.expires_at <= datetime.now(UTC) or session.user_auth_version != user.auth_version:
                fail(401, 'SESSION_REVOKED', '登录会话已失效')
        row = runs.own(db, scope.org_id, scope.member_id, run_id)
        events = list(db.scalars(select(StoredEvent).where(StoredEvent.run_id == run_id, StoredEvent.sequence > after).order_by(StoredEvent.sequence).limit(50)))
        return row.status, [AgentEvent(run_id=e.run_id, sequence=e.sequence, type=e.type, data=e.data) for e in events]


class BuiltinAgentService:
    # 适配扩展创建接口，在短数据库事务中建立经授权的持久任务。
    async def create_run(self, scope, body):
        # 在线程侧建立成员 RLS 上下文并调用运行创建服务，网络执行由 Worker 接手。
        def create():
            with SessionFactory.begin() as db:
                set_memory_scope(db, scope.org_id, scope.member_id)
                if not runs.NEEDED.issubset(runs.permissions(db, scope.org_id, scope.member_id)):
                    fail(403, 'FORBIDDEN', '文稿生成需要 Agent 及文件读写权限')
                definition = definitions.by_key(db, scope.org_id, 'manuscript', enabled=False) if body.agent_version_id == VERSION_ID else db.get(Agent, body.agent_version_id)
                if not definition or definition.org_id != scope.org_id or definition.deleted_at:
                    fail(404, 'AGENT_VERSION_NOT_FOUND', 'Agent 版本不存在')
                if len(body.prompt) > 6000:
                    fail(422, 'AGENT_CONTEXT_TOO_LARGE', '简化写作入口要求不超过6000字符，请缩短输入')
                if body.conversation_id:
                    conv = db.get(Conversation, body.conversation_id)
                    if not conv or conv.owner_id != scope.member_id:
                        fail(404, 'NOT_FOUND', '会话不存在')
                model_id = body.model_config_id or db.scalar(select(ModelConfig.id).where(ModelConfig.org_id == scope.org_id,
                    ModelConfig.model_type == 'chat', ModelConfig.is_enabled, ModelConfig.is_default))
                if not model_id:
                    fail(422, 'AGENT_MODEL_UNAVAILABLE', '请指定已启用的对话模型或配置默认模型')
                request = ManuscriptRequest(client_request_id=body.client_request_id, model_config_id=model_id,
                    expected_permission_revision=body.expected_permission_revision,
                    title=body.prompt[:80], requirements=body.prompt, conversation_id=body.conversation_id, agent_key=definition.key)
                row = runs.create(db, context(scope, db), request)
                return AgentRunRef(run_id=row.id, status=row.status)
        return await asyncio.to_thread(create)

    # 把异步取消请求转到同步事务执行，不在事件循环中持有阻塞数据库操作。
    async def cancel(self, scope, run_id):
        # 在成员范围锁定并标记运行取消，返回最新公开运行状态。
        def stop():
            with SessionFactory.begin() as db:
                set_memory_scope(db, scope.org_id, scope.member_id)
                row = runs.cancel(db, context(scope, db), run_id)
                return AgentRunRef(run_id=row.id, status=row.status)
        return await asyncio.to_thread(stop)

    # 轮询持久事件并按序异步输出，运行终态后排空可见事件再结束。
    async def events(self, scope, run_id, after_sequence=0, session_id=None):
        while True:
            status, values = await asyncio.to_thread(load_events, scope, run_id, after_sequence, session_id)
            for item in values:
                after_sequence = item.sequence
                yield item
            if not values and status in runs.TERMINAL:
                return
            if not values:
                yield None
                await asyncio.sleep(1)


service = BuiltinAgentService()
