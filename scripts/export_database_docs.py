"""只读核对实际结构，生成根目录设计文档和 docs 数据字典；不读取业务行。"""
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import inspect, text
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.db import Base
from app.models import entities, memory, agents, catalog, tasks, knowledge, academic, capability_packages, access  # noqa: F401 注册完整 ORM metadata


COMMON = {
    "id": "记录主键；通常由应用 uuid4() 生成，数据库不自动生成 UUID。",
    "created_at": "创建时间；TIMESTAMPTZ，数据库按时间点保存，界面按上海时区展示。",
    "updated_at": "最近更新时间；是否更新由 ORM onupdate 或业务显式写入决定，不是数据库触发器。",
    "org_id": "组织 ID；关联 organizations.id 或含组织的组合外键。",
    "owner_id": "所属成员 ID，指 memberships.id，不能填 users.id。",
    "project_id": "同组织同成员的 writing_projects.id，组合外键强制项目所有权。",
    "user_id": "全局账号 ID，指 users.id。",
    "actor_id": "操作账号 ID，指 users.id；为空表示匿名或系统记录。",
    "request_id": "请求追踪编号；关联 API 响应 X-Request-ID 与日志。",
    "expires_at": "到期时间；可空字段为空时表示未设置到期。",
}

# table -> (分组, 用途, 每字段释义)。缺失释义或 ORM/数据库字段漂移会使导出失败。
TABLES = {
    "organizations": ("身份与权限", "组织及记忆处理模型路由", {
        "slug": "组织登录标识，全局唯一。", "name": "组织显示名称。",
        "memory_summary_model_id": "摘要与候选提取的对话模型；必须属于本组织，未配置时不自动调用默认模型。",
        "memory_embedding_model_id": "个人记忆索引与查询使用的嵌入模型；必须属于本组织。",
        "memory_allow_shared": "是否显式允许记忆处理与默认对话共享服务地址；应用负责检查模型类型与共享配置。"}),
    "users": ("身份与权限", "全局登录账号", {
        "username": "小写规范化用户名；全局唯一，数据库 CHECK 要求等于 lower(username)。",
        "password_hash": "Argon2id 密码哈希，非明文密码。", "display_name": "账号显示名称。",
        "is_active": "全局账号启用标志。", "auth_version": "凭据版本；改密递增，使旧版本登录会话失效。"}),
    "memberships": ("身份与权限", "账号在组织中的成员身份", {
        "display_name": "可空组织别名；管理读取同时返回原始别名，展示时回退全局账号姓名。",
        "execution_epoch": "持久执行代次；停用或有效权限并集减少递增，恢复权限不回退，旧运行永久失效。",
        "status": "active/disabled，控制本组织成员是否可使用系统。",
        "authz_version": "授权版本，角色变更后递增，用于使权限缓存失效。"}),
    "roles": ("身份与权限", "组织内角色", {
        "revision": "角色名称或权限实际变更时递增，编辑/删除必须携带期望版本；无变化不递增。",
        "code": "组织内唯一角色代码，如 admin/member/auditor。", "name": "角色显示名称。",
        "is_builtin": "内置角色标记，业务接口据此约束管理行为。"}),
    "permissions": ("身份与权限", "全局权限码目录", {
        "code": "权限码主键，如 chat:use、memory:use、memory:manage_self。",
        "name": "权限显示名称。", "module": "权限所属功能模块。"}),
    "role_permissions": ("身份与权限", "组织角色与权限的多对多关联", {
        "role_id": "本组织 roles.id；组合外键防止跨组织关联。", "permission_code": "permissions.code。"}),
    "membership_roles": ("身份与权限", "成员的多个角色", {
        "membership_id": "本组织 memberships.id。", "role_id": "本组织 roles.id。"}),
    "auth_sessions": ("登录会话", "可撤销的服务端登录会话", {
        "revoked_at": "撤销时间；非空时访问令牌不能继续使用。",
        "user_auth_version": "登录时的用户凭据版本；必须匹配 users.auth_version。"}),
    "refresh_tokens": ("登录会话", "刷新令牌轮换记录", {
        "session_id": "auth_sessions.id。", "token_hash": "随机刷新令牌的 SHA-256 摘要，64 字符；不保存原始令牌。",
        "consumed_at": "首次消费时间；已消费令牌复用触发整个登录会话撤销。"}),
    "model_configs": ("模型、文件与会话", "模型连接和调用参数", {
        "name": "组织内唯一显示名称。", "model_type": "chat/embedding/rerank。",
        "provider": "ollama/api，两类调用协议。", "base_url": "规范化后的服务根地址；不接受内嵌凭据、查询串或片段。",
        "model_name": "上游服务实际识别的模型名。", "api_key_encrypted": "按组织及配置 ID 加密的 API Key；接口不回显。",
        "temperature": "生成温度，数据库限制 0–2。", "max_tokens": "最大输出，数据库限制 1–131072。",
        "context_window_tokens": "保存的模型上下文容量，1024–1048576；用于输入预算和 Ollama 请求 num_ctx，不受 OLLAMA_NUM_CTX 覆盖。",
        "is_enabled": "是否允许业务选择和调用。", "is_default": "该组织该模型用途的默认配置；默认模型必须启用。"}),
    "files": ("模型、文件与会话", "私有文件元数据与存储状态", {
        "name": "原始显示文件名。", "bucket": "MinIO 桶名；应用文件使用受限业务桶。",
        "object_key": "MinIO 对象路径，全局唯一；不是免鉴权下载链接。", "size_bytes": "逻辑字节大小，数据库限制非负。",
        "content_type": "文件 MIME 类型。", "sha256": "文件内容 SHA-256；上传未完成时可空。",
        "status": "pending/ready/failed/deleting/deleted；软删除与跨存储失败补偿状态。"}),
    "conversations": ("模型、文件与会话", "成员私有会话", {
        "agent_key": "可空的绑定 Agent；以(org_id,agent_key)关联agents，与skill_id互斥。",
        "skill_id": "可空的会话所选 Skill；以(org_id,skill_id)关联同组织skills，沿用个人会话RLS；清除后恢复普通问答。",
        "chat_mode": "普通对话模式ask/plan，非空且默认ask；CHECK限制枚举，绑定Agent时仅保留ask占位，Agent流程不受普通问答模式控制。",
        "knowledge_base_ids": "Ask 会话选择的知识库 UUID 数组；每次修改、运行及检索重新检查知识库 ACL，不把此数组当作授权事实。",
        "title": "会话标题；应用默认新会话。", "archived_at": "归档时间；归档不物理删除消息。",
        "model_config_id": "选中的本组织模型配置；可空时允许仅保存备忘。"}),
    "messages": ("模型、文件与会话", "会话消息与 SSE 运行快照", {
        "feedback": "当前有效评价：like/dislike/NULL；同一私人回答的所有者只保留一项有效评价，NULL表示未评价或已取消。",
        "feedback_by_id": "最近评价操作的memberships.id；以(org_id,feedback_by_id)组合外键保证同组织，取消后保留最近操作成员。",
        "feedback_updated_at": "最近评价变化时间，重复相同请求不更新；Agent重试生成新版本时与评价、成员一并清空。",
        "conversation_id": "所属本组织会话。", "role": "user/assistant/system/tool；当前主要写入用户与助手。",
        "content": "原始消息正文，不能复制到通用日志。", "status": "complete/streaming/cancelled/failed。",
        "reply_to_id": "回复的用户消息 ID；数据库强制同组织，服务层另校验同会话与用户问题类型。",
        "client_request_id": "非空时按组织和会话唯一，防止同一次生成重复提交。",
        "run_details": "JSONB 运行快照；普通聊天存模型/耗时/记忆、公开mode与内部_mode_snapshot；Skill运行另存公开skill元数据和内部_skill_snapshot（接口过滤所有下划线键）；Agent消息存agent_key/agent_run_id；自规划消息存task_run_id，运行事实分别在agent_runs和task_runs。"}),
    "message_attachments": ("模型、文件与会话", "消息与文件的多对多关联", {
        "message_id": "本组织 messages.id；应用进一步检查个人会话归属。",
        "file_id": "本组织 files.id；关联及下载时都校验文件权限。",
        "position": "显示顺序，范围 0–9；应用限制每条消息最多 10 个附件。"}),
    "audit_logs": ("日志与统计", "关键业务审计事实", {
        "action": "业务动作代码。", "resource_type": "资源类型。", "resource_id": "资源标识文本；不强制外键，便于保留删除对象的审计。",
        "details": "白名单 JSONB 元数据，不记录聊天、文件、记忆正文或密钥。"}),
    "login_logs": ("日志与统计", "登录成功或失败记录", {
        "org_id": "可空；匿名失败或组织无法识别时没有组织归属。", "username": "尝试登录的用户名。",
        "ip": "来源 IP 文本。", "success": "登录结果。", "reason": "安全原因码。"}),
    "request_logs": ("日志与统计", "API 路由、状态与耗时事实", {
        "org_id": "可空；未认证或尚未识别身份的请求可能没有组织。", "method": "HTTP 方法。",
        "route": "路由模板，未知路由记 /unmatched；不保存带秘密的原始查询串。",
        "status_code": "HTTP 响应码；SSE HTTP 200 不等价于模型完成成功。",
        "duration_ms": "HTTP 中间件观测耗时；SSE 模型全程耗时应读取消息运行快照。"}),
    "memory_preferences": ("长短期记忆", "组织成员的长期记忆开关与代次", {
        "read_enabled": "默认 false；是否在新请求中召回个人长期记忆。", "collect_enabled": "默认 false；是否允许从完整问答中提出候选。",
        "memory_epoch": "清空时递增，阻断旧任务与旧向量回流。", "revision": "内容/偏好修订号；参与版本缓存键。"}),
    "conversation_memory_states": ("长短期记忆", "会话摘要及重置状态", {
        "conversation_id": "本组织、本成员拥有的会话 ID。", "summary_text": "当前摘要正文，空串表示无摘要。",
        "covered_until_message_id": "摘要覆盖到的用户消息 ID；组合外键确保属于此会话。",
        "covered_until_created_at": "覆盖游标时间，与消息 UUID 联合定位顺序。", "source_digest": "摘要输入来源的摘要哈希，防止过期快照写回。",
        "version": "摘要内容版本。", "epoch": "会话重置代次；与成员 memory_epoch 分开。",
        "reset_at": "重置时间边界；此前历史保留可查看，但不进入后续上下文。",
        "long_term_enabled": "本会话允许长期记忆；仍需成员总开关与权限同时满足。",
        "status": "empty/ready/pending/stale/failed。"}),
    "memory_items": ("长短期记忆", "私有个人记忆及待确认候选", {
        "category": "preference/fact/constraint/decision。", "content": "记忆正文，最多 2000 字符；忘记后擦除为空串。",
        "memory_key": "可选偏好键；同成员相同非空 key 只允许一个 active 条目。", "entity_key": "可选实体标签，用于限定匹配范围。",
        "status": "pending/active/superseded/forgotten。", "content_version": "从 1 开始的乐观锁与向量版本。",
        "memory_epoch": "成员记忆代次。", "source_kind": "manual/message/extracted。",
        "fingerprint": "带服务端密钥、按组织成员限定的内容指纹；用于去重与忘记后的再提取抑制。"}),
    "memory_sources": ("长短期记忆", "记忆来源与抑制依据", {
        "memory_id": "本组织、本成员 memory_items.id。", "conversation_id": "本组织、本成员 conversations.id。",
        "message_id": "同一会话 messages.id；应用限定为自己的纯文本用户消息。",
        "source_digest": "来源正文指纹；校验变化及已忘记来源，原始正文不复制到任务。"}),
    "memory_jobs": ("长短期记忆", "持久摘要、候选、索引和删除任务", {
        "kind": "summarize/extract/index/delete。", "target_id": "按 kind 指向会话、用户消息或记忆条目；多态引用，未设通用目标外键。",
        "target_version": "任务期望的目标版本。", "memory_epoch": "任务代次；摘要任务使用会话代次，其他任务按成员记忆代次校验。",
        "idempotency_key": "同组织唯一幂等键，抵御通知重投。", "payload": "JSONB 引用元数据，如会话 ID/代次；不保存聊天或记忆正文。",
        "status": "queued/running/succeeded/failed/cancelled。", "attempts": "已领取尝试次数；应用最多尝试 3 次。",
        "available_at": "可领取时间，用于排队与退避。", "lease_until": "运行租约到期时间，支持崩溃后的重领。",
        "lease_token": "本次领取所有权令牌，防止旧进程覆盖新租约结果。", "last_error_code": "安全错误码，不保存上游原始错误正文。"}),
}


TABLES.update({
    'agent_runs': ('文稿 Agent', '私有持久运行与结构化写作检查点', {
        'execution_epoch': '创建时冻结所属成员执行代次；撤权后不能自动更新以恢复旧运行。',
        'conversation_id': '可空的成员私有 Agent 会话，三列组合外键强制同组织/所有者；对应助手消息ID与运行ID相同。',
        'agent_key': '所属组织的 Agent 标识；执行器可为 manuscript 或五类 academic 执行器。', 'agent_version': '本轮 Agent 定义版本；旧记录为 1。',
        'agent_id': '同组织 agents.id；迁移前运行回填内置 Agent 引用。',
        'definition_snapshot': '本轮 Agent/Skill 定义与指令、Harness 版本、标准 Skill 包正文/参考及 SHA-256 的冻结快照；旧记录首次由新版执行时补齐包信息。',
        'client_request_id': '成员范围的客户端幂等 UUID。', 'request_digest': '标准化请求 SHA-256；防止相同 UUID 换输入。',
        'model_config_id': '本组织启用的对话模型；历史运行保留引用。', 'model_snapshot': '模型名称/提供方式/版本时间戳/参数快照，不含密钥。',
        'brief': '本次写作要求和资料 JSONB；会话修订可含服务端注入的上一轮终稿 previous_manuscript。', 'title': '用户指定标题。',
        'status': 'queued/running/completed/failed/cancelled；部分唯一索引限制每成员一个活动任务。',
        'stage': '当前阶段；学术执行器含按材料和章节展开的动态节点。', 'outline': '已校验的提纲检查点。',
        'draft': '已校验的起草正文，支持失败后的步骤恢复。', 'document': '审校后的统一终稿结构，DOCX/PDF 共用。',
        'review': '模型审校与确定性篇幅检查提示。', 'cancel_requested': '持久取消标志，发布前必须复核。',
        'event_sequence': '运行事件单调序号，在持有运行行锁的事务内递增。', 'last_error_code': '安全失败码，不存原始上游错误。',
        'started_at': '首次开始时间。', 'finished_at': '最终完成、失败或取消时间。'}),
    'agent_jobs': ('文稿 Agent', '无正文的持久调度任务', {
        'run_id': '同组织、同成员 agent_runs.id，一运行对应一个调度记录。', 'status': 'queued/running/succeeded/failed/cancelled。',
        'attempts': '领取次数；崩溃恢复最多3次，显式重试重置次数。', 'available_at': '允许领取的时间。',
        'lease_until': '60秒滚动租约，执行中续期。', 'lease_token': '本次执行所有权令牌，旧进程不得写回。',
        'last_error_code': '调度或执行的安全错误码。'}),
    'agent_steps': ('文稿 Agent', '规划、起草、审校与导出步骤', {
        'run_id': '同组织、同成员 agent_runs.id。', 'name': '步骤代码。', 'position': '步骤显示顺序。',
        'status': 'pending/running/completed/failed/cancelled。', 'details': '阶段指标、Skill 名称/版本/摘要、结构化模式、尝试/纠正次数及有界 history 轨迹；failure 含安全字段路径/错误类型，不含原始模型正文或密钥。',
        'started_at': '本步骤最近一次开始时间。', 'finished_at': '本步骤结束时间。'}),
    'agent_events': ('文稿 Agent', '成员私有的按序持久事件', {
        'run_id': '同组织、同成员 agent_runs.id，与 sequence 组成主键。', 'sequence': '本运行内严格递增的事件序号，支持 after_sequence 重放。',
        'type': 'status/delta/completed/failed/cancelled 等事件类型。',
        'data': '私有阶段状态和经校验的预览正文 JSONB；不得复制到通用审计日志。'}),
    'agent_artifacts': ('文稿 Agent', '运行与 DOCX/PDF 私有文件的关联', {
        'run_id': '同组织、同成员 agent_runs.id。', 'file_id': '同组织同所有者 files.id，受三列组合外键约束。',
        'format': 'docx/pdf；每次运行每格式只发布一个文件。'})
})

DEFINITION_FIELDS = {
    'package_id': '可空的同组织 capability_packages.id；导入定义关联源归档，组合外键防止跨组织引用。',
    'source_name': '包内原始角色或技能名；与 package_id 同时为空或同时非空，不作为服务器路径执行。',
    'key': '组织内唯一、创建后不可变的稳定标识；小写字母开头，2–64字符。',
    'name': '显示名称，1–64字符。', 'description': '说明文字。', 'instructions': '管理员维护的业务指令；不保存凭据，不复制到普通日志。',
    'version': '正整数修订版本；修改后递增，PATCH 使用 expected_version 防止覆盖。',
    'is_visible': '软显示开关，默认true；false 从发现目录隐藏，保留定义、关联和历史。',
    'is_enabled': '运行开关；停用阻止新的及后续执行步骤，与显示开关独立。',
    'is_builtin': '服务端管理的内置标识；内置定义不能软归档，但可隐藏或停用。',
    'created_by': '创建成员，关联本组织 memberships.id；初始化的内置定义可空。',
    'updated_by': '最后更新成员，关联本组织 memberships.id。', 'deleted_at': '软归档时间；不物理删除定义和历史。',
}
TABLES.update({
    'agents': ('Agent 与 Skill 定义', '组织内可管理的 Agent 目录', {**DEFINITION_FIELDS,
        'executor_key': '代码注册的执行器标识：manuscript、academic_* 或 workbuddy；不作为文件或类路径执行。',
        'executor_version': '代码执行器版本，当前1；独立于定义修订版本。', 'subtitle': '卡片简短介绍。',
        'category': '卡片分类。', 'icon': '图标标识，当前 file-pen。', 'tags': 'JSONB 标签数组。',
        'abilities': 'JSONB 能力说明数组。', 'examples': 'JSONB 示例问题数组。'}),
    'skills': ('Agent 与 Skill 定义', '组织内可管理的 Skill 指令和能力声明', {**DEFINITION_FIELDS,
        'stage': 'planning/drafting/reviewing/custom；内置阶段不可修改。',
        'input_schema': 'JSONB 输入结构说明对象；当前保存元数据，不动态加载验证器或远程引用。',
        'output_schema': 'JSONB 输出结构说明对象；文稿正文仍由代码中的强类型契约校验。',
        'tool_names': 'JSONB 工具声明数组；当前文稿执行器要求为空，不运行任意脚本。',
        'required_permissions': 'JSONB 权限代码数组，发布和使用时校验。'}),
    'agent_skills': ('Agent 与 Skill 定义', 'Agent 与 Skill 的有序多对多关联', {
        'agent_id': '同组织 agents.id，与org_id/skill_id组成主键。', 'skill_id': '同组织 skills.id，组合外键拒绝跨组织关联。',
        'position': '关联顺序，0–19，同一组织/Agent内唯一。'}),
    'capability_library': ('Agent 与 Skill 定义', '成员个人添加的专家与技能快捷入口', {
        'agent_id': '同组织 agents.id；与 skill_id 必须恰好一个非空。',
        'skill_id': '同组织 skills.id；与 agent_id 必须恰好一个非空。',
        'added_version': '添加时的定义版本，仅作为记录；不是执行版本锁，实际运行仍冻结当时的定义快照。'}),
    'capability_packages': ('Agent 与 Skill 定义', '组织导入的原始专家与 Skill 包及可审计来源', {
        'namespace': '组织内唯一导入命名空间；同 namespace 同 hash 幂等，不同内容冲突。',
        'name': '源插件名称。', 'version': '源插件版本字符串，独立于定义修订版本。',
        'kind': 'agent/team/skill，源包能力种类。', 'sha256': '原始归档 SHA-256，64位小写十六进制。',
        'filename': '源上传文件名；仅用于展示和管理员下载，不作磁盘目标路径。',
        'manifest': '源元数据与受控 _haigong_import 映射 JSONB；不执行其中代码。',
        'files': '有界包内相对路径到 UTF-8 文本的映射；二进制资源不进入模型上下文。',
        'warnings': '兼容性告警数组；脚本只保留为资料，不授予执行权限。',
        'blockers': '尚未接入的必要依赖数组；非空时定义只能禁用保存。',
        'archive_data': 'BYTEA 原始归档，上限16MiB；ORM延迟加载，仅管理下载接口读取。',
        'created_by': '同组织导入成员 memberships.id；包含org_id的组合外键。'}),
})


TABLES.update({
    'task_runs': ('自规划执行', '个人任务状态、批准版本与运行检查点', {
        'execution_epoch': '创建时冻结所属成员执行代次；包括人工等待，复核不匹配时终止且不可恢复同一运行。',
        'conversation_id': '本组织本成员 conversations.id，三列组合外键。',
        'model_config_id': '本组织对话模型配置，执行时复核启用状态和指纹。',
        'client_request_id': '成员内幂等请求编号；重复编号必须匹配相同会话与输入摘要。',
        'request_digest': '会话编号与原始要求的 SHA-256 摘要。',
        'model_snapshot': '模型名称、参数与更新时间指纹，不含 API Key。',
        'request': 'JSONB 目标、最近完整历史和所选 Skill 偏好，属于私有业务正文。',
        'state': 'JSONB 清单、计划/批准版本、观察、工具许可、下一动作、反思候选和产物引用。',
        'status': 'queued/running/waiting_input/waiting_plan/waiting_tool/completed/failed/cancelled。',
        'stage': '当前公开阶段；人工等待不占 Worker 执行槽。',
        'revision': '人工中断检查点版本，回应必须匹配，用于拒绝重复或过期确认。',
        'rounds': '已消耗的协调动作轮数，新任务32轮，用户批准修订计划后可延长，累计最多96轮；不包含所有子模型调用次数。',
        'event_sequence': '运行内事件序号，在运行行锁保护下递增。',
        'last_error_code': '安全错误码，不保存原始模型错误正文。',
        'finished_at': '任务完成、失败或取消的时间；等待状态为空。'}),
    'task_jobs': ('自规划执行', '后台执行、人工暂停与租约回收', {
        'run_id': '同组织同成员 task_runs.id；同一运行仅一个 job。',
        'status': 'queued/running/waiting/succeeded/failed/cancelled。',
        'attempts': '当前执行片段的领取次数，达到上限需显式重试。',
        'available_at': '可领取时间，基于数据库时钟排序。',
        'lease_until': '60秒租约到期时间，Worker执行期间续期。',
        'lease_token': '每次领取的新令牌；旧令牌或过期租约不能继续写入。'}),
    'task_actions': ('自规划执行', '真实工具、子代理和反思调用记录', {
        'run_id': '同组织同成员 task_runs.id。', 'position': '协调轮数位置，运行内唯一。',
        'kind': 'tool/delegate/reflect，由代码验证，不作为动态执行路径。',
        'name': '白名单工具名、已注册代理key或反思标识。',
        'arguments': '已验证参数及内部定义/Skill快照，公开接口过滤下划线键。',
        'status': 'pending/running/completed/failed/denied。',
        'result': '实际结果、错误或文稿阶段检查点；不会把未执行结果记作成功。',
        'finished_at': '本次动作结束时间。'}),
    'task_events': ('自规划执行', '随检查点原子提交的可恢复进度事件', {
        'run_id': '同组织同成员 task_runs.id，与sequence组成主键。',
        'sequence': '运行内单调递增序号。', 'type': '计划、提问、恢复、动作、检查点或终态事件类型。',
        'data': '公开行动摘要及动作引用，不存隐式思维链、密码或模型密钥。'}),
})


# 转义 Markdown 表格中的竖线和换行，保留数据库表达式的可读性。
TABLES.update({
    'knowledge_bases': ('知识库与检索', '成员拥有、可组织共享的知识库', {
        'name': '知识库名称。', 'description': '知识库用途说明。', 'visibility': 'private/organization；仅所有者可写，共享库允许本组织有 rag:read 的成员读取。',
        'embedding_model_id': '本组织嵌入模型；删除库时清空；模型配置变更后需重新索引。',
        'rerank_model_id': '可选的本组织重排模型；查询使用当前配置，失败明确降级。',
        'chunk_size': '分块长度，256–3000 字符。', 'chunk_overlap': '重叠长度，小于分块长度的一半。',
        'revision': '设置的乐观并发版本；PATCH 必须匹配 expected_revision。', 'deleted_at': '软删除时间；删除库保留文件原件。'}),
    'knowledge_documents': ('知识库与检索', '知识库与不可变原件的关联及发布版本', {
        'knowledge_base_id': '同组织且同所有者的 knowledge_bases.id。', 'file_id': '同组织 files.id；原件须处于 ready 才能检索或下载。',
        'status': 'queued/running/ready/failed/deleted；重建失败不撤销已发布版本。', 'stage': '当前真实处理阶段。',
        'version': '本次索引的目标版本，重试或重建递增。', 'active_version': '当前可检索的已发布版本；0 表示未发布。',
        'embedding_snapshot': '已发布模型连接标识/profile/向量维度，不含 API Key。',
        'pending_snapshot': '目标版本冻结的模型标识与已探测维度，不含 API Key。',
        'page_count': '解析得到的最大页码或幻灯片编号；无页码格式为0。', 'chunk_count': '已发布切片数量。',
        'error_code': '安全处理错误码；错误正文由固定映射生成。'}),
    'knowledge_chunks': ('知识库与检索', '已发布且可追溯的知识切片正文', {
        'knowledge_base_id': '本组织 knowledge_bases.id，随文档组合外键校验。',
        'document_id': '同组织、同知识库的 knowledge_documents.id。', 'document_version': '来源文档发布版本。',
        'position': '文档内从0开始的切片顺序。', 'content': '提取的纯文本，按预算作为不可信参考数据提供给模型。',
        'chapter_path': '中文章/节/条路径。', 'page': '从1开始的 PDF 页或幻灯片编号，可空。', 'locator': '页、段落、表格或工作表行定位。'}),
    'knowledge_jobs': ('知识库与检索', '可恢复的入库与残留向量清理任务', {
        'document_id': '同组织同所有者的 knowledge_documents.id。', 'document_version': '任务目标版本；清理最多删除到该版本。',
        'request_id': '客户端入库幂等 UUID；与成员和文档组成唯一键，不是 HTTP X-Request-ID。',
        'request_digest': '知识库和排序后的文件 ID 摘要；防止同一幂等标识复用于不同输入。',
        'kind': 'index/purge；同一文档仅允许一个活动 index 任务。', 'options': '冻结分块参数，或待清理 profile/维度/知识库 ID。',
        'status': 'queued/running/succeeded/failed/cancelled。', 'stage': '持久处理阶段。', 'completed': '当前阶段已完成量。', 'total': '当前阶段总量，0表示未知。',
        'attempts': '租约领取次数，最多3次自动恢复；显式重试创建新任务。', 'available_at': '可被调度领取的时间。',
        'lease_until': '当前租约到期时间。', 'lease_token': '本次领取的随机令牌；进度、续租和发布均校验。',
        'error_code': '安全失败码。', 'finished_at': '完成或失败的时间。'})
})


TABLES.update({
    'academic_templates': ('学术创作', '组织级内容模板目录', {
        'key': '组织内稳定模板标识。', 'name': '模板名称。',
        'task': 'proposal/review/paper/grant/revision 五类专业场景。', 'is_enabled': '是否允许选择此模板。'}),
    'academic_template_versions': ('学术创作', '不可变的模板契约版本', {
        'template_id': '同组织 academic_templates.id。', 'version': '模板内从1开始的正整数版本。',
        'definition': '字段、章节、材料要求和版式的 JSONB 定义；更新触发器拒绝原位修改。',
        'sha256': '规范化 definition 的 SHA-256，读取与运行前校验。'}),
    'writing_projects': ('学术创作', '成员私有的长生命周期写作项目', {
        'template_version_id': '同组织 academic_template_versions.id；项目绑定固定版本。',
        'agent_id': '同组织 agents.id；执行时校验任务类型与执行器匹配。',
        'conversation_id': '同组织同成员的私有会话；一个会话只绑定一个模板项目，历史与阶段结果在会话中恢复。',
        'title': '项目题目。', 'task': '由绑定模板确定的专业场景。',
        'fields': '模板字段值；受代码验证器校验必填、长度和未知字段。',
        'target_length': '目标字数，1000–18000。', 'revision': '项目 CAS 版本，状态或内容变动递增。',
        'document_revision': '当前文档版本号；0表示尚无正文。',
        'outline_revision': '当前提纲代次，用于判断正文是否基于过期提纲。',
        'outline_confirmed': '用户是否确认当前提纲。', 'outline': '章节ID、标题、职责及材料缺口。',
        'synthesis': '主题综合、覆盖范围、有效证据ID和准备输入摘要。',
        'state': 'draft/running/awaiting_outline/outline_confirmed/review_required/accepted/ready/failed/cancelled。'}),
    'writing_document_versions': ('学术创作', '不可变正文版本及接受事实', {
        'revision': '项目内唯一的递增文档版本。',
        'document': '正文、章节锁定、证据ID、完整性及输入/提纲版本；触发器禁止更新。',
        'change_note': '此版本产生原因。', 'review': '此版本的审校发现与范围提示。',
        'accepted_at': '用户接受准确完整版本的时间；未接受为空。'}),
    'writing_project_sources': ('学术创作', '项目材料、纳排和固定原文', {
        'identity_key': 'DOI 或规范化题名的材料去重键，项目内唯一。',
        'title': '用户提供的资料题名。', 'authors': '用户提供的作者。', 'year': '用户提供的年份。',
        'doi': '规范化 DOI，未联网核验。', 'evidence_level': 'abstract/fulltext/user_provided 的用户声明。',
        'metadata_status': '当前固定 user_provided_unverified，不宣称外部核验。',
        'included': '是否纳入当前写作。', 'exclusion_reason': '排除理由，排除时必填。',
        'file_id': '原始文件ID；每个访问与执行边界按当前权限复核。',
        'file_sha256': '原始文件摘要，用于拒绝内容被替换。',
        'knowledge_base_id': '资料来源知识库，访问时复核共享或所有权。',
        'knowledge_document_id': '来源知识库文档ID，访问时复核原件和有效版本。',
        'document_version': '来源知识库固定发布版本，发布版本变化后拒绝沿用。',
        'passages': '私有原文片段与定位；粘贴资料在创建时写入，文件或KB在准备时解析。'}),
    'writing_evidence': ('学术创作', '原文可定位的研究证据', {
        'source_id': '同组织同成员同项目的 writing_project_sources.id。',
        'input_digest': '提取节点输入摘要，保留对应材料版本依据。',
        'content': '经原文匹配的引句、发现、方法、局限、主题和页/段定位。'}),
    'writing_node_runs': ('学术创作', '父任务内可恢复节点检查点', {
        'run_id': '同组织同成员 agent_runs.id。', 'node_key': '运行内唯一的材料/章节/阶段节点键。',
        'input_digest': '完整节点输入摘要；重复使用检查点前须一致。',
        'status': '当前只保存 completed 检查点；执行中进度由 agent_steps 记录。',
        'output': '经结构和业务约束验证的节点输出。', 'metrics': '模型与上下文覆盖等执行指标。',
        'lease_token': '提交节点时的父任务有效租约令牌。'}),
    'writing_exports': ('学术创作', '文档版本与私有导出文件的绑定', {
        'document_id': '同组织同成员 writing_document_versions.id。',
        'file_id': '同组织同成员 files.id。', 'format': 'docx/pdf/csv/bib/ris；每文档每格式唯一。'}),
})


# 把实际数据库目录字段转换为 Markdown 表格单元，避免破坏结构。
TABLES['files'][2].update({
    'custodian_kb_id': '可空保管知识库ID；非空原件由知识库动作控制，所有者/read_all不绕过。',
    'knowledge_dependencies': '派生文件来源文档ID/版本/usage数组；读取及导出重验，未知来源拒绝。'})
TABLES['knowledge_bases'][2].update({'visibility': 'private/restricted/organization；库grant决定组、成员或组织基线，另需系统能力。',
    'acl_version': '库授权CAS版本，实际共享变更递增。'})
TABLES['knowledge_documents'][2].update({'acl_mode': 'inherit/restricted，文档cap只收紧库动作；所有者保留。',
    'acl_version': '文档权限CAS版本。', 'created_by': '真实上传/创建成员ID，与库保管owner分开。'})
TABLES['knowledge_jobs'][2].update({'document_id': '同组织文档ID；任务owner为真实发起成员，不必等于库保管者。',
    'access_protocol': '知识执行协议2；数据库领取及发布拒绝旧协议。'})
grant_fields = {'kb_id': '同组织知识库ID。', 'member_id': '可空直接授权成员ID。', 'group_id': '可空项目组ID。',
    'is_org': '组织基线标志；主体与member/group恰好选一。', 'profile': '固定版本权限包：retriever/reader/editor/manager_v1。'}
TABLES.update({
    'access_groups': ('知识权限', '组织内项目/课题组', {'name': '同组织唯一组名。', 'description': '组用途说明。', 'status': 'active/disabled，停用使组路径失效。', 'version': '组与成员列表CAS版本。'}),
    'access_group_members': ('知识权限', '项目组与组织成员的多对多关系', {'group_id': '同组织项目组ID。', 'membership_id': '同组织成员ID。'}),
    'knowledge_base_grants': ('知识权限', '库级成员、项目组或组织基线授权', dict(grant_fields)),
    'knowledge_document_caps': ('知识权限', '文档范围上限；与库权限取交集', {**grant_fields, 'document_id': '同组织同库的知识文档ID。'}),
    'knowledge_policy_states': ('知识权限', '组织知识授权变化与撤销代次', {'version': '任何知识授权配置变化递增，用于前端范围刷新。', 'epoch': '潜在减权递增，恢复不回退；旧知识执行永久失效。'})
})


# 将字段值转换为可嵌入 Markdown 表格的内容，避免分隔符破坏列结构。
def cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


# 为已转义内容加行内代码标记，统一字段、约束和索引名称格式。
def code(value):
    return "`" + cell(value) + "`"


# 在只读事务中检查实际 schema，逐表比对 ORM 并生成字段、约束、索引与权限字典。
def render():
    settings = get_settings()
    engine = create_engine(settings.migration_database_url or settings.database_url, hide_parameters=True,
                           connect_args={"connect_timeout": 5})
    try:
        with engine.connect() as db:
            db.exec_driver_sql("SET TRANSACTION READ ONLY")
            inspector = inspect(db)
            names = set(inspector.get_table_names(schema="public"))
            if names != set(TABLES) | {"alembic_version"}:
                raise ValueError("表清单已变化，请先补齐 TABLES 的业务说明")
            revision = db.scalar(text("select version_num from alembic_version"))
            rls = {r["relname"]: dict(r) for r in db.execute(text("""
                select c.relname,c.relrowsecurity,c.relforcerowsecurity
                from pg_class c join pg_namespace n on n.oid=c.relnamespace
                where n.nspname='public' and c.relkind='r'
            """)).mappings()}
            policies = list(db.execute(text("select tablename,policyname,roles,cmd,qual,with_check from pg_policies where schemaname='public' order by tablename,policyname")).mappings())
            grants = list(db.execute(text("select table_name,grantee,privilege_type from information_schema.role_table_grants where table_schema='public' and grantee in ('haigong_app','haigong_memory_dispatcher','haigong_agent_dispatcher') order by table_name,grantee,privilege_type")).mappings())
            column_grants = list(db.execute(text("select table_name,column_name,grantee,privilege_type from information_schema.column_privileges where table_schema='public' and grantee in ('haigong_app','haigong_memory_dispatcher','haigong_agent_dispatcher') order by table_name,grantee,column_name,privilege_type")).mappings())
            date = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
            lines = ["# PostgreSQL 表结构与数据字典", "", f"核对日期：{date}；实际版本 `{revision}`。共 {len(TABLES)} 张业务表，另有 Alembic 版本表。", "",
                "字段类型、可空性、数据库默认值、键/约束、索引及 RLS 来自 PostgreSQL 实际目录的只读查询；用途释义根据当前 ORM 与业务代码编写。不读取业务行，不导出连接密码。DDL 原文见 [database.sql](database.sql)，代码结构见 [tree.md](../tree.md)。", "",
                "## 约定与关系", "", "- `org_id` 表示组织；`owner_id` 和 `membership_id` 均指组织成员 `memberships.id`，`user_id`/`actor_id` 指全局账号 `users.id`。",
                "- UUID 主键通常由应用 uuid4() 生成；字段无数据库默认值时，直接 SQL 插入必须显式传入。ORM default/onupdate 不等于数据库 DEFAULT/触发器。",
                "- TIMESTAMPTZ 保存时间点，界面按 Asia/Shanghai 展示；版本字段及状态 CHECK 与应用状态机共同约束写入。",
                "- 组织业务表 FORCE RLS，五张记忆表与五张 Agent 表额外按成员隔离；各表实际状态逐一列于下文。数据库策略不是完整资源授权，私有会话/文件仍经 API 校验。",
                "- organizations/users/permissions 作为目录，auth_sessions/refresh_tokens 供专门认证路径，login_logs/request_logs 允许匿名记录，以上未启用 RLS；对外接口仍按当前身份和组织限制访问。organizations 只向应用账号开放三列记忆配置的 UPDATE。",
                "- 组合外键保证组织边界；下文逐项列出实际外键。未显示 ON DELETE 规则时使用 PostgreSQL 默认 NO ACTION；归档/忘记不等于级联物理删除。", "",
                "```mermaid", "erDiagram", "  organizations ||--o{ memberships : includes", "  users ||--o{ memberships : joins",
                "  memberships ||--o{ membership_roles : assigned", "  roles ||--o{ membership_roles : grants", "  roles ||--o{ role_permissions : contains",
                "  permissions ||--o{ role_permissions : defines", "  users ||--o{ auth_sessions : logs_in", "  auth_sessions ||--o{ refresh_tokens : rotates",
                "  memberships ||--o{ conversations : owns", "  conversations ||--o{ messages : contains", "  messages ||--o{ message_attachments : attaches",
                "  memberships o|--o{ messages : feedback_by",
                "  files ||--o{ message_attachments : referenced", "  memberships ||--o{ knowledge_bases : owns", "  knowledge_bases ||--o{ knowledge_documents : contains", "  files ||--o{ knowledge_documents : referenced", "  knowledge_documents ||--o{ knowledge_chunks : publishes", "  knowledge_documents ||--o{ knowledge_jobs : indexes", "  memberships ||--o| memory_preferences : configures", "  conversations ||--o| conversation_memory_states : summarizes",
                "  memberships ||--o{ memory_items : remembers", "  memory_items ||--o{ memory_sources : traces", "  messages ||--o{ memory_sources : source",
                "  memberships ||--o{ memory_jobs : schedules", "  memberships ||--o{ agent_runs : writes", "  agent_runs ||--|| agent_jobs : dispatches",
                "  agents ||--o{ agent_skills : configures", "  skills ||--o{ agent_skills : reused", "  skills ||--o{ conversations : selected", "  agents ||--o{ conversations : summoned", "  agents ||--o{ agent_runs : executes",
                "  memberships ||--o{ capability_library : collects", "  agents o|--o{ capability_library : expert_target", "  skills o|--o{ capability_library : skill_target",
                "  model_configs o|--o{ conversations : selected_model", "  model_configs ||--o{ agent_runs : runs_with", "  memberships ||--o{ files : owns",
                "  conversations ||--o{ task_runs : plans", "  task_runs ||--|| task_jobs : dispatches", "  task_runs ||--o{ task_actions : executes", "  task_runs ||--o{ task_events : emits", "  agent_runs ||--o{ agent_steps : checkpoints", "  agent_runs ||--o{ agent_events : emits", "  agent_runs ||--o{ agent_artifacts : produces", "  files ||--o{ agent_artifacts : stores", "```", "", "此图展示主要业务关系；完整约束以下文逐表清单为准。", "",
                "## 表清单", "", "| 表 | 分组 | 用途 | RLS |", "| --- | --- | --- | --- |"]
            for name, (group, purpose, _) in TABLES.items():
                state = rls[name]
                lines.append(f"| [{name}](#{name}) | {group} | {purpose} | {'FORCE' if state['relforcerowsecurity'] else '启用' if state['relrowsecurity'] else '未启用'} |")
            state = rls['alembic_version']
            lines.append(f"| [alembic_version](#alembic_version) | 迁移管理 | 数据库迁移版本 | {'FORCE' if state['relforcerowsecurity'] else '启用' if state['relrowsecurity'] else '未启用'} |")
            for name, (group, purpose, descriptions) in TABLES.items():
                columns = inspector.get_columns(name, schema="public")
                if {c['name'] for c in columns} != set(Base.metadata.tables[name].columns.keys()):
                    raise ValueError(f"ORM/实际表字段不一致: {name}")
                lines += ["", f"## {name}", "", f"{group}：{purpose}。", "", "| 字段 | PostgreSQL 类型 | 可空 | 数据库默认 | 作用与应用写入约定 |", "| --- | --- | --- | --- | --- |"]
                for col in columns:
                    key = col["name"]
                    description = descriptions.get(key, COMMON.get(key))
                    if description is None:
                        raise ValueError(f"字段缺少人工释义: {name}.{key}")
                    orm = Base.metadata.tables[name].c[key]
                    if orm.default is not None:
                        value = orm.default.arg
                        label = getattr(value, '__name__', '') + '()' if callable(value) else repr(value)
                        description += f" ORM 默认：{label}。"
                    if orm.onupdate is not None:
                        description += f" ORM 更新表达式：{orm.onupdate.arg}。"
                    db_type = col['type'].compile(dialect=db.dialect)
                    lines.append(f"| {code(key)} | {code(db_type)} | {'是' if col['nullable'] else '否'} | {code(col['default']) if col['default'] is not None else '无'} | {cell(description)} |")
                lines += ["", "键与约束：", ""]
                pk = inspector.get_pk_constraint(name, schema="public")
                lines.append(f"- 主键 {code(pk['name'])}：{code(', '.join(pk['constrained_columns']))}。")
                for uq in inspector.get_unique_constraints(name, schema="public"):
                    lines.append(f"- 唯一约束 {code(uq['name'])}：{code(', '.join(uq['column_names']))}。")
                for fk in inspector.get_foreign_keys(name, schema="public"):
                    options = ', '.join(f'{k}={v}' for k,v in fk.get('options',{}).items())
                    lines.append(f"- 外键 {code(fk['name'])}：{code(', '.join(fk['constrained_columns']))} → {code(fk['referred_table'] + '(' + ', '.join(fk['referred_columns']) + ')')}" + (f"；{options}" if options else "") + "。")
                for ck in inspector.get_check_constraints(name, schema="public"):
                    lines.append(f"- CHECK {code(ck['name'])}：{code(ck['sqltext'])}。")
                lines += ["", "索引（主键索引已隐含；唯一约束对应索引可能重复列示）：", ""]
                indexes = inspector.get_indexes(name, schema="public")
                for index in indexes:
                    predicate = index.get("dialect_options", {}).get("postgresql_where")
                    lines.append(f"- {code(index['name'])}：{'UNIQUE ' if index['unique'] else ''}{code(', '.join(index['column_names']))}" + (f"；WHERE {code(predicate)}" if predicate else "") + "。")
                if not indexes:
                    lines.append("- 无额外索引。")
                state = rls[name]
                lines += ["", f"RLS：enabled={str(state['relrowsecurity']).lower()}，forced={str(state['relforcerowsecurity']).lower()}。", ""]
                for policy in (p for p in policies if p['tablename'] == name):
                    lines.append(f"- 策略 {code(policy['policyname'])}；角色 {code(', '.join(policy['roles']))}；操作 {code(policy['cmd'])}。")
                    if policy['qual']:
                        lines.append(f"  USING：{code(policy['qual'])}。")
                    if policy['with_check']:
                        lines.append(f"  WITH CHECK：{code(policy['with_check'])}。")
                for role in ("haigong_app", "haigong_memory_dispatcher", "haigong_agent_dispatcher"):
                    permissions = [g['privilege_type'] for g in grants if g['table_name'] == name and g['grantee'] == role]
                    cols = [g for g in column_grants if g['table_name'] == name and g['grantee'] == role and g['privilege_type'] not in permissions]
                    desc = ', '.join(permissions) or '无表级授权'
                    if cols:
                        desc += '；列级：' + ', '.join(f"{g['privilege_type']}({g['column_name']})" for g in cols)
                    lines.append(f"- {code(role)}：{cell(desc)}。")
            version_columns = inspector.get_columns('alembic_version', schema='public')
            state = rls['alembic_version']
            if {col['name'] for col in version_columns} != {'version_num'}:
                raise ValueError('Alembic 版本表字段已变化，请补充说明')
            lines += ['', '## alembic_version', '', '迁移管理表：保存已应用的迁移版本，不是业务数据。', '',
                      '| 字段 | PostgreSQL 类型 | 可空 | 数据库默认 | 用途 |', '| --- | --- | --- | --- | --- |']
            for col in version_columns:
                lines.append(f"| {code(col['name'])} | {code(col['type'].compile(dialect=db.dialect))} | {'是' if col['nullable'] else '否'} | {code(col['default']) if col['default'] is not None else '无'} | 当前迁移 head，由 Alembic 维护。 |")
            pk = inspector.get_pk_constraint('alembic_version', schema='public')
            lines += ['', f"- 主键 {code(pk['name'])}：{code(', '.join(pk['constrained_columns']))}。",
                      f"- RLS：enabled={str(state['relrowsecurity']).lower()}，forced={str(state['relforcerowsecurity']).lower()}。"]
            for role in ('haigong_app', 'haigong_memory_dispatcher', 'haigong_agent_dispatcher'):
                permissions = [g['privilege_type'] for g in grants if g['table_name'] == 'alembic_version' and g['grantee'] == role]
                lines.append(f"- {code(role)}：{', '.join(permissions) or '无表级授权'}。")
            lines += ['', '### 迁移历史', '',
                f"当前值 `{revision}`。迁移顺序：", "", "1. `d4bdc6deaad1`：初始身份、角色、文件、会话与日志。",
                "2. `a7bd2f030001`：组织隔离、组合关联与安全约束。", "3. `c31a01000001`：账号凭据版本与模型配置。",
                "4. `d42b02000001`：Ollama/API 提供方式和生成参数。", "5. `e53c03000001`：会话模型选择与附件关联。",
                "6. `f64d04000001`：SSE 消息运行状态、幂等及回复关联。", "7. `a75e05000001`：五张记忆表、上下文容量、后台路由、分发账号及成员 RLS。",
                "8. `a75e05000002`：应用账号只更新组织的三列记忆配置。", "9. `b86f06000001`：五张私有 Agent 表、独立调度账号、文件所有者外键及 agents:use。",
                "10. `c97a07000001`：会话绑定 Agent，运行绑定成员会话的外键和索引。",
                "11. `d08b08000001`：agents/skills/agent_skills 定义管理、软显示开关、管理员写入RLS与运行定义快照。",
                "12. `e19c09000001`：会话 Skill 选择、同组织组合外键、与 Agent 模式互斥和非空选择索引。",
                "13. `f20d10000001`：消息赞踩状态、最近操作成员/时间、数据约束、成员组合外键与评价统计索引。",
                "14. `a21e11000001`：个人能力库、专家/技能互斥目标、成员组合外键、幂等添加索引与成员RLS。",
                "15. `b32f12000001`：个人能力库按组织/成员/添加时间查询的完整索引。",
                "16. `c43a20000001`：普通会话ask/plan模式、默认值与模式/Agent互斥约束。", "17. `d54b21000001`：四张自规划表、成员RLS、动作检查点与受限调度授权。", "18. `g75e23000001`：四张知识库表、原件关联与发布版本、成员/共享RLS、rag权限、索引调度授权与会话知识库选择。", "19. `h86f24000001`：角色编辑版本、组织内显示名、成员与运行执行代次、定向角色 DELETE 授权和内置角色 restrictive 策略。", "",
                "20. `i97a26000001`：八张学术表、模板与专业定义种子、AgentRun项目关联、成员RLS与不可变版本触发器。",
                "21. `i97a26000002`：学术项目绑定专业Agent的组合外键、索引与已有项目回填。", "",
                "22. `i97a26000003`：项目关联私有会话、会话内唯一项目、已有项目与运行迁入历史消息。", "",
                "## 数据库与其他存储的边界", "", "- PostgreSQL 保存权限、状态、版本、来源和任务事实；Redis 保存缓存、通知、租约、取消信号，不作为业务记忆唯一副本。",
                "- Milvus 的 `hg_memories_*` 是个人记忆向量；`hg_chunks_*` 是知识库分块适配集合。向量不是 PostgreSQL 表，授权/版本最终回查关系库。",
                "- MinIO 保存原始文件，数据库只保存 bucket/object_key 等元数据；不得把对象路径当成公开 URL。",
                "- Agent/Skill 定义已使用 agents/skills/agent_skills，管理修改递增版本，运行冻结 definition_snapshot；没有独立的历史版本表。RAG 使用 knowledge_bases/knowledge_documents/knowledge_chunks/knowledge_jobs，独立 rag-worker 执行；自规划执行使用 task_runs/task_jobs/task_actions/task_events 和代码白名单工具。", "",
                "## 维护方式", "", "在项目根目录使用 venv 执行；只读目录查询，不运行 DDL：", "", "```powershell",
                ".\\backend\\venv\\Scripts\\python.exe scripts/export_database_docs.py", "```", "",
                "同一次运行同步更新根目录 `database.md` 和 `docs/database-schema.md`。脚本逐列校验人工释义覆盖，并对照 ORM 字段清单；模型变更后先添加/执行迁移，再补充脚本中的 TABLES 释义并重新生成。完整 DDL 仍用 `scripts/export_schema.py` 导出，不能修改已执行的迁移来更新数据库。", ""]
            return '\n'.join(lines)
    finally:
        engine.dispose()


# 在同一份已核对数据字典前补充业务设计说明，修正根目录相对链接并保留完整表清单。
def render_design(dictionary):
    """在核对过的同一份字段字典中补充已审阅的设计依据。"""
    intro, details = dictionary.split('\n## 约定与关系\n', 1)
    intro = intro.replace('# PostgreSQL 表结构与数据字典', '# 海工智能工作台数据库表设计文档', 1)
    intro = intro.replace('(database.sql)', '(docs/database.sql)').replace('(../tree.md)', '(tree.md)')
    groups = {}
    for name, (group, _, _) in TABLES.items():
        groups.setdefault(group, []).append(name)
    sections = ['## 阅读导航', '',
        '- [设计概览](#设计概览)', '- [模块划分](#模块划分)', '- [主要业务落库流程](#主要业务落库流程)',
        '- [关键设计与边界](#关键设计与边界)', '- [设计问答](#设计问答)',
        '- [约定与关系图](#约定与关系)', '- [全部表清单与逐表字段设计](#表清单)',
        '- [迁移版本与变更历史](#alembic_version)', '- [维护方式](#维护方式)', '',
        '## 设计概览', '',
        '本文件描述当前已实现并在本机数据库中核对的 PostgreSQL `public` schema。组织隔离、成员身份、模型配置、私有会话、文件元数据、Agent/Skill 定义、运行事实、个人记忆和后台任务均由关系数据库持久化；缓存、向量与文件正文分属其他存储。', '',
        '核对依据为实际数据库目录、Alembic 迁移、SQLAlchemy ORM 和当前业务代码。字段、默认值、约束、索引、RLS 策略与三个运行账号的直接授权按实际结构列出；业务流程与设计说明按实现归纳。文档不包含账号业务数据、连接口令、API Key、聊天正文或用户文件内容。', '',
        '逐表部分同时给出数据库 DEFAULT 与 ORM default/onupdate，避免把应用写入行为误认为数据库触发器。关系图展示主要路径，完整关系和删除动作以每张表的外键清单为准。', '',
        '## 模块划分', '', '| 模块 | 业务表数 | 表 |', '| --- | --- | --- |']
    for group, names in groups.items():
        sections.append(f"| {group} | {len(names)} | " + '、'.join(f'[{name}](#{name})' for name in names) + ' |')
    sections += [f'| 合计 | {len(TABLES)} | 另有 1 张迁移管理表 [alembic_version](#alembic_version) |', '']
    rationale = """## 主要业务落库流程

### 账号、成员与权限

`users` 表示全局账号，`memberships` 表示账号加入某组织后的身份。同一账号可以拥有多个组织成员身份；`(org_id,user_id)` 唯一，避免重复加入。`membership_roles` 将成员关联到组织内角色，`role_permissions` 将角色关联到全局 `permissions` 权限码。

登录建立 `auth_sessions`，刷新凭据只在 `refresh_tokens` 保存摘要和轮换状态。改密递增 `users.auth_version`，配合会话版本与撤销时间使旧凭据失效；成员角色变化通过 `memberships.authz_version` 使权限缓存失效。登录结果、业务操作和请求指标分别进入三类日志表。

### 普通问答、模式与 Skill

`conversations` 保存所有者、模型、Ask/Plan 模式，以及可选的 Agent 或 Skill 绑定。普通问答提交时校验会话归属、所选模型、技能版本和模式一致性；在短事务内保存用户消息及状态为 `streaming` 的助手占位，再提交事务并开始 SSE 调用。

`messages.client_request_id` 的部分唯一索引防止同一会话内重复提交。回答完成、停止或失败后更新助手消息正文、终态及 `run_details`。重新生成保留旧回答，并以 `reply_to_id` 关联原问题。每次普通问答冻结模式，选用 Skill 时另冻结技能；后续切换不会重写旧回答的快照。

`conversations.chat_mode` 为 `ask/plan`；`agent_key` 与 `skill_id` 由 CHECK 保证不能同时非空。绑定 Agent 时 `chat_mode` 只能为 `ask` 占位，实际工作走独立专家流程。新规划任务走 task_runs 持久循环：补充信息、确认清单、调用工具或子 Agent、独立反思与交付；旧单次 Plan 问答作为历史兼容保留。

### 文件与附件

`files` 保存私有文件的所有者、MinIO 定位、大小、摘要和状态。`message_attachments` 连接消息与文件，`position` 保存展示顺序；应用逐个检查文件权限、可用状态和每条消息最多 10 个附件。数据库的位置 CHECK 不等于“总数最多 10 个”的完整约束，该数量限制由接口补充。

上传、保存与下载分别受权限校验。待保存附件在发送前移除只取消选择；归档会话也不会级联删除文件。文件正文在 MinIO，SQL 不保存二进制正文。消息附件路径仍用于保存与下载；原件可在文件空间或知识库中提交入库，由知识文档关联引用，无需重复存储。Ask 会话显式选择知识库后才检索，Plan 和文稿专家不隐式读取所选库。

### 专家、技能目录与个人能力库

`agents` 和 `skills` 保存组织内可管理的定义；`agent_skills` 保存有序关联，同一 Agent 的位置唯一。Agent 的 `executor_key/executor_version` 指向代码已注册的执行器，不将数据库内容当作动态 Python 路径执行。

`is_visible` 决定发现页是否展示，`is_enabled` 决定是否允许运行，`deleted_at` 表示软归档，三者含义独立。管理修改递增定义 `version`，更新请求通过预期版本防止覆盖；历史执行依靠快照保留当时指令，不另建历史定义版本表。

`capability_library` 是成员个人添加的专家/技能快捷引用，`agent_id/skill_id` 必须恰好一个非空。两个部分唯一索引保证同一成员不会重复添加同一个目标；`added_version` 只记录添加时的版本，不锁定后续执行版本。移除快捷入口不会删除定义或原有会话。

`capability_packages` 保存导入原包、摘要、文本资源和依赖检查；`agents/skills.package_id` 关联同组织源包。管理员预览并确认后导入，同命名空间内容不可静默替换。`workbuddy` 专家通过 `task_runs` 执行，冻结角色、Skill与资源，按需加载规程和有界同步委派；包内脚本、Hook、MCP配置不自动执行。

### 文稿 Agent 持久执行

`agent_runs` 保存运行所有者、请求幂等标识、标准化请求摘要、模型/定义快照、状态及提纲/正文/终稿检查点。`agent_jobs` 为每次运行保存一个持久调度记录；`agent_steps` 保存阶段状态与校验详情；`agent_events` 以 `(run_id,sequence)` 保存可按序重放的私有事件。

提交任务后由 Worker 领取执行。`available_at/lease_until/lease_token/attempts` 支持排队、租约、重领和失败恢复；执行阶段按所属组织和成员重新校验权限。完成 DOCX/PDF 导出后创建 `files` 记录，并由 `agent_artifacts` 关联运行与文件；组合外键保证产物属于同一组织、同一成员，每次运行每种格式唯一。

`uq_agent_run_active` 只对 `queued/running` 生效，限制同一组织成员同时只有一个活动文稿任务。取消请求与阶段检查点均落库，恢复执行不依赖浏览器一直保持连接。

### 长短期记忆

`conversation_memory_states` 保存会话摘要、覆盖游标、版本、状态和重置边界；它是模型上下文的压缩状态，原始历史仍在 `messages`。`memory_preferences` 保存成员级读取/候选收集开关及记忆代次，两项开关默认关闭。

`memory_items` 保存个人记忆和待确认候选；`memory_sources` 关联原始会话与消息，支持来源核对。`memory_jobs` 保存摘要、提取、索引、删除的持久任务，目标为多态引用，按 `kind` 由服务验证，不能当作有外键保障的任意 UUID。

`memory_epoch/content_version/target_version/source_digest` 分别参与清空隔离、内容乐观版本、任务目标复核与来源一致性判断。Milvus 只作候选向量召回，结果需回查 SQL 中的组织、成员、状态、有效期和版本。忘记会擦除条目正文并触发向量删除，不是只隐藏前端卡片。

## 关键设计与边界

### 租户、私有资源与数据库账号

| 层次 | 当前实现 | 边界 |
| --- | --- | --- |
| 组织业务隔离 | 多数业务表使用 `org_id`、包含组织的组合外键和 FORCE RLS | RLS 的真实启用范围、USING/WITH CHECK 逐表列出，不能假定所有表均已启用 |
| 成员私有数据 | 五张记忆表、五张 Agent 表和个人能力库进一步按成员隔离 | 普通会话、消息、文件仍需要 API 的所有者及资源权限校验；组织 RLS 本身不保证成员私有 |
| 请求作用域 | 事务内设置 `app.org_id`，成员范围另设置 `app.member_id` | 来源为认证上下文，不能直接信任客户端提交的组织或成员 ID |
| `haigong_app` | API 的按表/列最小授权账号 | `organizations` 仅允许更新三列记忆配置；凭据与授权目录仍按认证流程校验 |
| 两个 dispatcher 账号 | 分别读取自己的任务表，并只更新调度状态、次数、时间、租约和安全错误列 | 为跨成员领取任务设置专用策略，不获得记忆正文、Agent 内容或文件表访问权 |
| 迁移连接 | 执行版本化 DDL 与维护操作 | 不应把迁移凭据用于日常 API；文档列示的是三个运行账号的直接表/列授权，不含管理员或角色继承的完整有效权限推导 |

全局账号/权限目录、认证专用表及支持匿名记录的日志表存在未启用 RLS 的情况；不表示对外接口可以匿名读取。应同时结合数据库授权和 API 中的权限、组织及所有者检查理解实际访问范围。

### 一致性、索引与并发

| 设计 | 代表表或索引 | 解决的问题 |
| --- | --- | --- |
| 组合外键 | 成员角色、会话绑定、记忆来源、Agent 产物 | 防止只校验全局 UUID 而关联到其他组织或所有者的数据 |
| 复合主键 | `role_permissions`、`membership_roles`、`message_attachments`、`agent_skills` | 关联记录自然去重，明确多对多身份 |
| 业务幂等 | `uq_messages_client_request`、`uq_agent_run_request`、`uq_memory_job_key` | 防止重复提交或通知重投生成重复事实；Agent 还用请求摘要拒绝相同请求号换输入 |
| 部分唯一索引 | 默认模型、活动记忆键、活动 Agent 任务、个人能力库目标 | 只对相关状态/非空记录施加唯一规则，不妨碍保留历史 |
| 查询索引 | 组织/成员/更新时间，消息会话/创建时间，事件运行/序号 | 配合实际列表、分页、历史恢复和来源查询；逐表给出列顺序与条件 |
| 排队索引 | `memory_jobs`、`agent_jobs` 的 queued/running 部分索引 | 按可用时间领取及按租约时间恢复，不扫描所有历史任务 |
| 行锁与短事务 | 会话提交/模式切换、Agent 运行、任务领取 | 在事务中复核状态和所有权；模型网络等待在事务外完成 |
| 版本与运行快照 | Skill/Agent 定义版本、消息 `run_details`、运行 `definition_snapshot` | 修改定义或切换模式后，仍能辨认历史回答使用的配置；不提供完整历史版本表或重放保证 |

### 状态与删除策略

| 对象 | 数据库约束的状态值 | 保留与恢复方式 |
| --- | --- | --- |
| 普通消息 | `complete/streaming/cancelled/failed` | 失败/取消保留已收到的正文；重新生成新增助手消息 |
| 文件 | `pending/ready/failed/deleting/deleted` | 标记存储过程及删除补偿状态，下载要求文件仍可用 |
| Agent 运行 | `queued/running/completed/failed/cancelled` | 保留检查点、步骤及事件，支持取消与重试未完成步骤 |
| Agent 步骤 | `pending/running/completed/failed/cancelled` | 每运行每步骤名唯一，记录阶段结果与时间 |
| 后台任务 | `queued/running/succeeded/failed/cancelled` | 两类 jobs 使用租约、尝试次数与安全错误码 |
| 会话摘要 | `empty/ready/pending/stale/failed` | 重置更新边界及代次，原消息历史保留 |
| 个人记忆 | `pending/active/superseded/forgotten` | 候选确认后启用，过期/忘记不进入有效召回 |
| 会话与定义 | 会话 `archived_at`，定义 `deleted_at` 及显示/启用标志 | 软归档保留消息、关联与历史运行；外键通常 NO ACTION，特殊 CASCADE 逐表标明 |

状态枚举 CHECK 只能限制合法取值，前后转换、超时回收、权限复核和重试次数仍由业务状态机实现。不能仅凭 CHECK 推断任意两个合法状态之间都允许转换。

### JSONB 与敏感内容

| 字段 | 用途 | 使用约束 |
| --- | --- | --- |
| `agents.tags/abilities/examples` | 发现页展示元数据 | 数据库校验数组形态，业务校验具体内容 |
| `skills.input_schema/output_schema/tool_names/required_permissions` | 技能输入输出和能力声明 | 元数据不代表任意脚本或远程 Schema 已获执行能力 |
| `messages.run_details` | 模型、耗时、记忆状态、公开 mode/skill 与内部快照 | API 过滤所有下划线键；不把内部快照原样送给前端 |
| `agent_runs.definition_snapshot/model_snapshot` | 冻结本轮定义、Skill 包、版本、摘要及模型参数 | 模型快照不保存 API Key；历史可能有旧格式，兼容由执行代码处理 |
| `agent_runs.brief/outline/draft/document/review` | 私有输入与结构化检查点 | 包含业务正文，受成员隔离；不能复制进通用日志 |
| `agent_steps.details`、`agent_events.data` | 校验详情、阶段状态和私有预览 | 运行事件不是可公开的审计日志 |
| `memory_jobs.payload` | 任务引用、代次等元数据 | 不复制聊天或记忆正文，执行时按引用读取并复核 |
| `audit_logs.details` | 可审计的白名单业务元数据 | 不保存对话/文件正文、明文密码、令牌或模型密钥 |

密码只保存 Argon2id 哈希，刷新令牌只保存摘要，模型 API Key 使用绑定组织和配置 ID 的加密密文。数据库中的用户输入、参考材料和技能指令是业务数据，不改变管理权限或工具授权。

## 设计问答

### 为什么同时保留 users 和 memberships？

账号负责登录身份，成员负责组织内授权和数据归属。`owner_id` 指 `memberships.id`，`actor_id/user_id` 指 `users.id`；把二者混用会破坏租户与所有者关联。

### Agent、Skill、Tool 是否都有单独的数据表？

Agent 与 Skill 有定义表及有序关联表，运行与定义分离。导入包另存于 `capability_packages`，由定义关联；个人能力库只保存快捷引用。工具由代码注册和授权执行器调用，没有通用 `tools/tool_runs` 业务表，保存原包不代表其中脚本或连接器已获执行能力。

### Ask、Plan 和规划 Skill 为什么不新建三类表？

Ask/Plan 是普通会话的内置行为选择，存于 `conversations.chat_mode`；模式指令由服务端管理并按每次回答冻结。规划 Skill 是可管理的能力定义，存在 `skills`，可被会话选用或关联到 Agent。二者可以组合，规划模式约束优先于 Skill 的交付要求。

### 知识库、分块和向量存在哪里？

PostgreSQL 的 knowledge_bases 保存私有/组织共享范围和模型设置，knowledge_documents 关联 files 并区分目标版本与已发布版本，knowledge_chunks 保存纯文本和定位，knowledge_jobs 保存入库/清理及租约。Milvus `hg_chunks_*` 按嵌入 profile 隔离，个人记忆仍用 `hg_memories_*`。检索前后复核 SQL 权限、版本及原件状态；失败重建保留旧版本，删除原件立即排除相关召回。原件仅在 MinIO 保存一份。

### 为什么 jobs、steps、events 和 artifacts 分开？

任务负责领取与租约，步骤负责阶段检查点，事件负责按序恢复前端过程，产物负责关联可下载文件。把这些内容塞入一个运行状态字段，无法表达恢复位置、调度所有权和不同格式的文件关系。

### 软隐藏、停用、归档和个人移除有什么区别？

软隐藏改变目录展示，停用阻止后续运行，归档保留历史但退出可用目录；个人移除仅删除个人快捷引用。它们不是数据库级联删除的同义操作，也不会自动清空已有会话和产物。

### 普通聊天与 Agent 的成功状态为何不同？

普通消息用 `complete`，Agent 运行用 `completed`，调度任务用 `succeeded`。它们分别表示一次消息生成、一次业务流程和一个调度记录完成，查询和统计应按各表枚举解释，不能套用一个字符串。

"""
    return intro + '\n' + '\n'.join(sections) + '\n' + rationale + '## 约定与关系\n' + details


if __name__ == "__main__":
    dictionary = render()
    (ROOT / 'database.md').write_text(render_design(dictionary), encoding='utf-8')
    (ROOT / 'docs' / 'database-schema.md').write_text(dictionary, encoding='utf-8')
    print(f"Exported database.md and docs/database-schema.md: {len(TABLES)} business tables + alembic_version; read-only schema inspection.")
