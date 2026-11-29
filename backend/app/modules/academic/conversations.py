"""将学术项目绑定到个人会话，并把写作运行进度同步到助手消息。"""

from datetime import UTC, datetime

from sqlalchemy import select

from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.academic import WritingProject
from app.models.entities import Conversation, Message
from app.modules.agents.manuscript.contracts import Manuscript, markdown
from app.services import message_feedback


# 先验证个人会话归属，再在同一组织和成员下查找对应的写作项目。
def project_for_conversation(db, ctx, conversation_id):
    from app.api.chat import own_conversation

    conversation = own_conversation(db, ctx, conversation_id)
    project = db.scalar(
        select(WritingProject).where(
            WritingProject.org_id == ctx.org_id,
            WritingProject.owner_id == ctx.member.id,
            WritingProject.conversation_id == conversation.id,
        )
    )
    return conversation, project


# 将持久运行投影到助手消息，根据终态写入正文或错误并处理旧反馈，供历史会话恢复展示。
def sync_message(db, run):
    project = db.get(WritingProject, run.project_id)
    if (
        project
        and project.revision == run.brief.get("project_revision")
        and run.status != "completed"
    ):
        project.state = (
            run.status if run.status in ("failed", "cancelled") else "running"
        )
    if not run.conversation_id:
        return
    message = db.get(Message, run.id)
    if (
        not message
        or message.org_id != run.org_id
        or message.conversation_id != run.conversation_id
    ):
        raise ModelCallError("AGENT_FAILED", "会话消息关联已失效")
    command = run.brief["command"]
    if run.status == "completed":
        if run.document:
            message.content = markdown(Manuscript.model_validate(run.document))
        elif command == "prepare":
            headings = (run.outline or {}).get("sections", [])
            message.content = (
                "资料与证据已整理，建议按以下提纲撰写：\n\n"
                + "\n".join(
                    f"{index}. {heading}" for index, heading in enumerate(headings, 1)
                )
                + "\n\n请核对材料范围和提纲，确认后开始撰写。"
            )
        elif command == "export":
            message.content = "已导出接受版本的 DOCX、PDF、证据矩阵 CSV、BibTeX 和 RIS，可在本会话下载。"
    elif run.status in ("failed", "cancelled"):
        message.content = "此次写作未完成，已保留完成的步骤。可以查看运行记录后继续。"
    else:
        message.content = ""
    status = {
        "completed": "complete",
        "failed": "failed",
        "cancelled": "cancelled",
    }.get(run.status, "streaming")
    if status == "streaming" and message.status != "streaming":
        message_feedback.clear(message)
    message.status = status
    message.run_details = {
        "agent_key": run.agent_key,
        "agent_run_id": str(run.id),
        "academic_project_id": str(run.project_id),
        "academic_command": command,
        "model_label": run.model_snapshot["name"],
        "stage": run.stage,
        "error_code": run.last_error_code,
    }
    conversation = db.get(Conversation, run.conversation_id)
    if conversation:
        conversation.updated_at = datetime.now(UTC)


# 校验写作项目已有会话绑定，再按当前身份读取；旧数据缺少绑定时明确报错。
def ensure_conversation(db, ctx, project):
    from app.api.chat import own_conversation

    if not project.conversation_id:
        fail(
            409,
            "ACADEMIC_CONVERSATION_MISSING",
            "该项目尚未关联会话，请先执行最新数据库迁移",
        )
    return own_conversation(db, ctx, project.conversation_id)
