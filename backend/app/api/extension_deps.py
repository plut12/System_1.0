"""把已认证身份映射为扩展作用域，不允许请求正文指定组织和执行成员。"""
from typing import Annotated

from fastapi import Depends, Request

from app.api.deps import CTX, require
from app.modules.base import ExecutionScope


# 把已认证身份封装为扩展调用作用域；保留请求追踪号及实际权限。
def extension_scope(ctx: CTX, request: Request) -> ExecutionScope:
    # 占位阶段只允许已有会话用户访问。功能落地前必须补独立权限和资源 ACL。
    require(ctx, "chat:use")
    return ExecutionScope(org_id=ctx.org_id, member_id=ctx.member.id, user_id=ctx.user.id,
                          request_id=request.state.request_id, permissions=frozenset(ctx.permissions))


SCOPE = Annotated[ExecutionScope, Depends(extension_scope)]
