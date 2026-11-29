# 将业务操作及其执行身份写入审计记录，供管理后台追踪变更。
from fastapi import Request
from sqlalchemy.orm import Session

from app.api.deps import Context
from app.models.entities import AuditLog


# 向当前业务事务追加带账号和请求号的审计事实，调用方只传白名单元数据。
def audit(db: Session, ctx: Context, request: Request, action: str, resource: str, resource_id, details=None):
    db.add(AuditLog(org_id=ctx.org_id, actor_id=ctx.user.id, action=action,
                    resource_type=resource, resource_id=str(resource_id),
                    details=details or {}, request_id=request.state.request_id))
