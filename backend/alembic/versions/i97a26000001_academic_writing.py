"""建立版本化学术模板、私有写作项目、证据和节点检查点，并初始化内置模板。"""

from alembic import context, op
import sqlalchemy as sa
import hashlib
import json
from uuid import uuid4

revision = "i97a26000001"
down_revision = "h86f24000001"
branch_labels = None
depends_on = None

DDL = [
    "\nCREATE TABLE academic_templates (\n\torg_id UUID NOT NULL, \n\tkey TEXT NOT NULL, \n\tname TEXT NOT NULL, \n\ttask TEXT NOT NULL, \n\tis_enabled BOOLEAN DEFAULT 'true' NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id) REFERENCES organizations (id), \n\tCONSTRAINT ck_academic_template_task CHECK (task in ('proposal','review','paper','grant','revision')), \n\tCONSTRAINT uq_academic_template_org UNIQUE (org_id, id), \n\tCONSTRAINT uq_academic_template_key UNIQUE (org_id, key)\n)\n\n",
    "\nCREATE TABLE academic_template_versions (\n\torg_id UUID NOT NULL, \n\ttemplate_id UUID NOT NULL, \n\tversion INTEGER NOT NULL, \n\tdefinition JSONB NOT NULL, \n\tsha256 TEXT NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, template_id) REFERENCES academic_templates (org_id, id), \n\tCONSTRAINT uq_academic_template_version_org UNIQUE (org_id, id), \n\tCONSTRAINT uq_academic_template_version UNIQUE (org_id, template_id, version), \n\tCONSTRAINT ck_academic_template_version CHECK (version >= 1)\n)\n\n",
    "\nCREATE TABLE writing_projects (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\ttemplate_version_id UUID NOT NULL, \n\ttitle TEXT NOT NULL, \n\ttask TEXT NOT NULL, \n\tfields JSONB DEFAULT '{}'::jsonb NOT NULL, \n\ttarget_length INTEGER DEFAULT '6000' NOT NULL, \n\trevision INTEGER DEFAULT '1' NOT NULL, \n\tdocument_revision INTEGER DEFAULT '0' NOT NULL, \n\toutline_revision INTEGER DEFAULT '0' NOT NULL, \n\toutline_confirmed BOOLEAN DEFAULT 'false' NOT NULL, \n\toutline JSONB DEFAULT '{}'::jsonb NOT NULL, \n\tsynthesis JSONB DEFAULT '{}'::jsonb NOT NULL, \n\tstate TEXT DEFAULT 'draft' NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id) REFERENCES memberships (org_id, id), \n\tFOREIGN KEY(org_id, template_version_id) REFERENCES academic_template_versions (org_id, id), \n\tCONSTRAINT uq_writing_project_owner UNIQUE (org_id, owner_id, id), \n\tCONSTRAINT ck_writing_project_revision CHECK (revision >= 1 and document_revision >= 0 and outline_revision >= 0), \n\tCONSTRAINT ck_writing_project_length CHECK (target_length between 1000 and 18000), \n\tCONSTRAINT ck_writing_project_state CHECK (state in ('draft','running','awaiting_outline','outline_confirmed','review_required','accepted','ready','failed','cancelled'))\n)\n\n",
    "CREATE INDEX ix_writing_projects_owner ON writing_projects (org_id, owner_id, updated_at)",
    "CREATE INDEX ix_writing_projects_template ON writing_projects (org_id, template_version_id)",
    "\nCREATE TABLE writing_document_versions (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tproject_id UUID NOT NULL, \n\trevision INTEGER NOT NULL, \n\tdocument JSONB NOT NULL, \n\tchange_note TEXT DEFAULT '' NOT NULL, \n\treview JSONB DEFAULT '{}'::jsonb NOT NULL, \n\taccepted_at TIMESTAMP WITH TIME ZONE, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, project_id) REFERENCES writing_projects (org_id, owner_id, id), \n\tCONSTRAINT uq_writing_document_owner UNIQUE (org_id, owner_id, id), \n\tCONSTRAINT uq_writing_document_revision UNIQUE (org_id, owner_id, project_id, revision), \n\tCONSTRAINT ck_writing_document_revision CHECK (revision >= 1)\n)\n\n",
    "\nCREATE TABLE writing_project_sources (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tproject_id UUID NOT NULL, \n\tidentity_key TEXT NOT NULL, \n\ttitle TEXT NOT NULL, \n\tauthors TEXT DEFAULT '' NOT NULL, \n\tyear TEXT DEFAULT '' NOT NULL, \n\tdoi TEXT DEFAULT '' NOT NULL, \n\tevidence_level TEXT NOT NULL, \n\tmetadata_status TEXT DEFAULT 'user_provided_unverified' NOT NULL, \n\tincluded BOOLEAN DEFAULT 'true' NOT NULL, \n\texclusion_reason TEXT DEFAULT '' NOT NULL, \n\tfile_id UUID, \n\tfile_sha256 TEXT, \n\tknowledge_base_id UUID, \n\tknowledge_document_id UUID, \n\tdocument_version INTEGER, \n\tpassages JSONB DEFAULT '[]'::jsonb NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, project_id) REFERENCES writing_projects (org_id, owner_id, id), \n\tCONSTRAINT uq_writing_source_project UNIQUE (org_id, owner_id, project_id, id), \n\tCONSTRAINT uq_writing_source_identity UNIQUE (org_id, owner_id, project_id, identity_key), \n\tCONSTRAINT ck_writing_source_level CHECK (evidence_level in ('abstract','fulltext','user_provided')), \n\tFOREIGN KEY(org_id, file_id) REFERENCES files (org_id, id), \n\tFOREIGN KEY(org_id, knowledge_base_id, knowledge_document_id) REFERENCES knowledge_documents (org_id, knowledge_base_id, id)\n)\n\n",
    "CREATE INDEX ix_writing_source_file ON writing_project_sources (org_id, file_id)",
    "CREATE INDEX ix_writing_source_knowledge ON writing_project_sources (org_id, knowledge_base_id, knowledge_document_id)",
    "CREATE INDEX ix_writing_source_project ON writing_project_sources (org_id, owner_id, project_id)",
    "\nCREATE TABLE writing_evidence (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tproject_id UUID NOT NULL, \n\tsource_id UUID NOT NULL, \n\tinput_digest TEXT NOT NULL, \n\tcontent JSONB NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, project_id) REFERENCES writing_projects (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, owner_id, project_id, source_id) REFERENCES writing_project_sources (org_id, owner_id, project_id, id)\n)\n\n",
    "CREATE INDEX ix_writing_evidence_source ON writing_evidence (org_id, owner_id, project_id, source_id)",
    "\nCREATE TABLE writing_node_runs (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tproject_id UUID NOT NULL, \n\trun_id UUID NOT NULL, \n\tnode_key TEXT NOT NULL, \n\tinput_digest TEXT NOT NULL, \n\tstatus TEXT DEFAULT 'completed' NOT NULL, \n\toutput JSONB NOT NULL, \n\tmetrics JSONB DEFAULT '{}'::jsonb NOT NULL, \n\tlease_token UUID NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, project_id) REFERENCES writing_projects (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, owner_id, run_id) REFERENCES agent_runs (org_id, owner_id, id), \n\tCONSTRAINT uq_writing_node_key UNIQUE (org_id, owner_id, run_id, node_key)\n)\n\n",
    "CREATE INDEX ix_writing_nodes_project ON writing_node_runs (org_id, owner_id, project_id)",
    "\nCREATE TABLE writing_exports (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tproject_id UUID NOT NULL, \n\tdocument_id UUID NOT NULL, \n\tfile_id UUID NOT NULL, \n\tformat TEXT NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, project_id) REFERENCES writing_projects (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, owner_id, document_id) REFERENCES writing_document_versions (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, owner_id, file_id) REFERENCES files (org_id, owner_id, id), \n\tCONSTRAINT uq_writing_export_format UNIQUE (org_id, owner_id, document_id, format)\n)\n\n",
    "CREATE INDEX ix_writing_exports_file ON writing_exports (org_id, owner_id, file_id)",
    "CREATE INDEX ix_writing_exports_project ON writing_exports (org_id, owner_id, project_id)",
]

TEMPLATE_SEEDS = [
    {
        "key": "proposal-bachelor",
        "name": "本科毕业论文开题报告",
        "task": "proposal",
        "version": 1,
        "description": "明确研究问题，依据材料规划提纲，逐章撰写开题与研究方案。",
        "language": "zh-CN",
        "format": "docx",
        "layout": "通用学术排版",
        "official_format": False,
        "fields": [
            {
                "key": "research_question",
                "label": "研究问题",
                "required": True,
                "hint": "说明研究对象、拟解决的问题和适用边界。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "requirements",
                "label": "补充要求",
                "required": False,
                "hint": "说明篇幅、读者、重点和不希望改动的内容。",
                "multiline": True,
                "max_length": 6000,
            },
        ],
        "sections": [
            {"id": "background", "heading": "研究背景与意义", "required": True},
            {"id": "related_work", "heading": "研究现状与研究缺口", "required": True},
            {"id": "objectives", "heading": "研究目标与内容", "required": True},
            {"id": "methods", "heading": "研究方法与技术路线", "required": True},
            {"id": "validation", "heading": "验证方案", "required": True},
            {"id": "novelty", "heading": "预期创新点", "required": True},
            {"id": "feasibility", "heading": "可行性与风险", "required": True},
            {"id": "schedule", "heading": "研究进度", "required": True},
        ],
        "requires_sources": False,
        "target_length": 6000,
        "provenance": "本系统维护的内容模板，使用前请核对机构要求。",
    },
    {
        "key": "proposal-master",
        "name": "硕士学位论文开题报告",
        "task": "proposal",
        "version": 1,
        "description": "明确研究问题，依据材料规划提纲，逐章撰写开题与研究方案。",
        "language": "zh-CN",
        "format": "docx",
        "layout": "通用学术排版",
        "official_format": False,
        "fields": [
            {
                "key": "research_question",
                "label": "研究问题",
                "required": True,
                "hint": "说明研究对象、拟解决的问题和适用边界。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "requirements",
                "label": "补充要求",
                "required": False,
                "hint": "说明篇幅、读者、重点和不希望改动的内容。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "research_basis",
                "label": "研究基础",
                "required": False,
                "hint": "填写已完成工作；没有时明确说明尚未开展。",
                "multiline": True,
                "max_length": 6000,
            },
        ],
        "sections": [
            {"id": "background", "heading": "研究背景与意义", "required": True},
            {"id": "related_work", "heading": "研究现状与研究缺口", "required": True},
            {"id": "objectives", "heading": "研究目标与内容", "required": True},
            {"id": "methods", "heading": "研究方法与技术路线", "required": True},
            {"id": "validation", "heading": "验证方案", "required": True},
            {"id": "novelty", "heading": "预期创新点", "required": True},
            {"id": "feasibility", "heading": "可行性与风险", "required": True},
            {"id": "schedule", "heading": "研究进度", "required": True},
        ],
        "requires_sources": False,
        "target_length": 6000,
        "provenance": "本系统维护的内容模板，使用前请核对机构要求。",
    },
    {
        "key": "proposal-doctor",
        "name": "博士学位论文开题报告",
        "task": "proposal",
        "version": 1,
        "description": "明确研究问题，依据材料规划提纲，逐章撰写开题与研究方案。",
        "language": "zh-CN",
        "format": "docx",
        "layout": "通用学术排版",
        "official_format": False,
        "fields": [
            {
                "key": "research_question",
                "label": "研究问题",
                "required": True,
                "hint": "说明研究对象、拟解决的问题和适用边界。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "requirements",
                "label": "补充要求",
                "required": False,
                "hint": "说明篇幅、读者、重点和不希望改动的内容。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "research_basis",
                "label": "研究基础",
                "required": False,
                "hint": "",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "theoretical_contribution",
                "label": "拟研究的理论问题",
                "required": True,
                "hint": "",
                "multiline": True,
                "max_length": 6000,
            },
        ],
        "sections": [
            {"id": "background", "heading": "研究背景与意义", "required": True},
            {"id": "related_work", "heading": "研究现状与研究缺口", "required": True},
            {"id": "objectives", "heading": "研究目标与内容", "required": True},
            {"id": "methods", "heading": "研究方法与技术路线", "required": True},
            {"id": "validation", "heading": "验证方案", "required": True},
            {"id": "novelty", "heading": "预期创新点", "required": True},
            {"id": "feasibility", "heading": "可行性与风险", "required": True},
            {"id": "schedule", "heading": "研究进度", "required": True},
        ],
        "requires_sources": False,
        "target_length": 6000,
        "provenance": "本系统维护的内容模板，使用前请核对机构要求。",
    },
    {
        "key": "marine-report",
        "name": "海工研究与技术报告",
        "task": "proposal",
        "version": 1,
        "description": "明确研究问题，依据材料规划提纲，逐章撰写开题与研究方案。",
        "language": "zh-CN",
        "format": "docx",
        "layout": "通用学术排版",
        "official_format": False,
        "fields": [
            {
                "key": "research_question",
                "label": "研究问题",
                "required": True,
                "hint": "说明研究对象、拟解决的问题和适用边界。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "requirements",
                "label": "补充要求",
                "required": False,
                "hint": "说明篇幅、读者、重点和不希望改动的内容。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "conditions",
                "label": "对象与海况条件",
                "required": True,
                "hint": "",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "research_basis",
                "label": "已有结果与验证材料",
                "required": False,
                "hint": "",
                "multiline": True,
                "max_length": 6000,
            },
        ],
        "sections": [
            {"id": "scope", "heading": "工程背景与研究范围", "required": True},
            {"id": "conditions", "heading": "研究对象与海况条件", "required": True},
            {"id": "methods", "heading": "方法与技术路线", "required": True},
            {"id": "results", "heading": "已有结果与验证依据", "required": True},
            {"id": "limitations", "heading": "风险与适用边界", "required": True},
            {"id": "recommendations", "heading": "后续工作建议", "required": True},
        ],
        "requires_sources": False,
        "target_length": 6000,
        "provenance": "本系统维护的内容模板，使用前请核对机构要求。",
    },
    {
        "key": "literature-narrative",
        "name": "指定文献主题综述",
        "task": "review",
        "version": 1,
        "description": "基于指定文献筛选、提取证据并按主题综合撰写。",
        "language": "zh-CN",
        "format": "docx",
        "layout": "通用学术排版",
        "official_format": False,
        "fields": [
            {
                "key": "research_question",
                "label": "研究问题",
                "required": True,
                "hint": "说明研究对象、拟解决的问题和适用边界。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "requirements",
                "label": "补充要求",
                "required": False,
                "hint": "说明篇幅、读者、重点和不希望改动的内容。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "scope",
                "label": "文献范围与纳入标准",
                "required": True,
                "hint": "填写年份、语言、研究对象和排除条件；本流程基于你指定的文献。",
                "multiline": True,
                "max_length": 6000,
            },
        ],
        "sections": [
            {"id": "introduction", "heading": "问题、范围与资料来源", "required": True},
            {"id": "taxonomy", "heading": "研究路线与主题分类", "required": True},
            {"id": "comparison", "heading": "主要方法与证据比较", "required": True},
            {"id": "debates", "heading": "共识、争议与适用条件", "required": True},
            {"id": "gaps", "heading": "研究不足与未来方向", "required": True},
            {"id": "conclusion", "heading": "结论与综述局限", "required": True},
        ],
        "requires_sources": True,
        "target_length": 6000,
        "provenance": "本系统维护的内容模板，使用前请核对机构要求。",
    },
    {
        "key": "paper-research",
        "name": "研究论文初稿",
        "task": "paper",
        "version": 1,
        "description": "围绕真实方法、结果和图表组织论文，核查贡献与证据。",
        "language": "zh-CN",
        "format": "docx",
        "layout": "通用学术排版",
        "official_format": False,
        "fields": [
            {
                "key": "research_question",
                "label": "研究问题",
                "required": True,
                "hint": "说明研究对象、拟解决的问题和适用边界。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "requirements",
                "label": "补充要求",
                "required": False,
                "hint": "说明篇幅、读者、重点和不希望改动的内容。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "methods",
                "label": "真实研究方法",
                "required": True,
                "hint": "",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "results",
                "label": "真实结果与图表说明",
                "required": True,
                "hint": "",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "contribution",
                "label": "拟主张的贡献",
                "required": True,
                "hint": "",
                "multiline": True,
                "max_length": 6000,
            },
        ],
        "sections": [
            {"id": "abstract", "heading": "摘要", "required": True},
            {"id": "introduction", "heading": "引言", "required": True},
            {"id": "related_work", "heading": "相关研究", "required": True},
            {"id": "methods", "heading": "研究方法", "required": True},
            {"id": "results", "heading": "结果", "required": True},
            {"id": "discussion", "heading": "讨论与局限", "required": True},
            {"id": "conclusion", "heading": "结论", "required": True},
        ],
        "requires_sources": False,
        "target_length": 6000,
        "provenance": "本系统维护的内容模板，使用前请核对机构要求。",
    },
    {
        "key": "grant-research",
        "name": "科研基金申请书草稿",
        "task": "grant",
        "version": 1,
        "description": "梳理科学问题、研究内容与研究基础，形成申请书草稿。",
        "language": "zh-CN",
        "format": "docx",
        "layout": "通用学术排版",
        "official_format": False,
        "fields": [
            {
                "key": "research_question",
                "label": "研究问题",
                "required": True,
                "hint": "说明研究对象、拟解决的问题和适用边界。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "requirements",
                "label": "补充要求",
                "required": False,
                "hint": "说明篇幅、读者、重点和不希望改动的内容。",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "grant_category",
                "label": "申请类别与年度",
                "required": True,
                "hint": "",
                "multiline": False,
                "max_length": 6000,
            },
            {
                "key": "research_basis",
                "label": "真实研究基础与条件",
                "required": True,
                "hint": "",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "research_plan",
                "label": "拟开展的研究",
                "required": True,
                "hint": "",
                "multiline": True,
                "max_length": 6000,
            },
        ],
        "sections": [
            {"id": "rationale", "heading": "立项依据", "required": True},
            {"id": "question", "heading": "科学问题与研究目标", "required": True},
            {"id": "content", "heading": "研究内容与技术路线", "required": True},
            {"id": "innovation", "heading": "预期创新点", "required": True},
            {"id": "basis", "heading": "研究基础与条件", "required": True},
            {"id": "plan", "heading": "进度安排与预期成果", "required": True},
            {"id": "risk", "heading": "风险与替代方案", "required": True},
        ],
        "requires_sources": False,
        "target_length": 6000,
        "provenance": "本系统维护的内容模板，使用前请核对机构要求。",
    },
    {
        "key": "academic-revision",
        "name": "学术原稿结构与表达修订",
        "task": "revision",
        "version": 1,
        "description": "依据原稿和修改目标逐节修订，保留证据与版本差异。",
        "language": "zh-CN",
        "format": "docx",
        "layout": "通用学术排版",
        "official_format": False,
        "fields": [
            {
                "key": "original_text",
                "label": "待修订原稿",
                "required": True,
                "hint": "",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "revision_goal",
                "label": "修改目标",
                "required": True,
                "hint": "",
                "multiline": True,
                "max_length": 6000,
            },
            {
                "key": "protected_facts",
                "label": "必须保留的数据、术语和表述",
                "required": False,
                "hint": "",
                "multiline": True,
                "max_length": 6000,
            },
        ],
        "sections": [
            {"id": "revised_text", "heading": "修订正文", "required": True},
            {"id": "changes", "heading": "修改说明", "required": True},
            {"id": "open_issues", "heading": "待核查事项", "required": True},
        ],
        "requires_sources": False,
        "target_length": 6000,
        "provenance": "本系统维护的内容模板，使用前请核对机构要求。",
    },
]
ROLE_SEEDS = {
    "academic-planner": (
        "学术写作规划",
        "明确目标、材料缺口与章节职责，严格遵守模板章节，不补造研究事实。",
    ),
    "academic-evidence": (
        "文献证据提取",
        "只从提供的原文提取研究对象、方法、结论和局限，引用原文必须逐字可定位。",
    ),
    "academic-synthesis": (
        "文献主题综合",
        "围绕研究问题比较共识、争议与适用条件，输出论点与证据ID关联。",
    ),
    "academic-writer": (
        "学术章节撰写",
        "只使用给定证据和用户材料；区分已完成工作与计划，保持引用ID稳定。",
    ),
    "academic-reviewer": (
        "学术证据审校",
        "分别检查引文存在与论点支持度，识别数值、边界和结论强度问题；不得凭空添加事实。",
    ),
}
AGENT_SEEDS = [
    {
        "key": "academic-proposal",
        "name": "开题与研究方案",
        "executor_key": "academic_proposal",
        "executor_version": 1,
        "subtitle": "模板、材料与证据驱动的学术创作",
        "category": "学术创作",
        "icon": "file-pen",
        "description": "明确研究问题，依据材料规划提纲，逐章撰写开题与研究方案。",
        "instructions": "明确研究问题，依据材料规划提纲，逐章撰写开题与研究方案。缺少的证据明确标记，不能编造数据或引文。",
        "tags": ["学术创作", "版本化模板", "证据核查"],
        "abilities": [
            "明确研究问题，依据材料规划提纲，逐章撰写开题与研究方案。",
            "确认提纲后逐章生成，可锁定、修改并导出版本",
        ],
        "examples": ["基于我提供的真实资料，帮助我完成学术写作。"],
    },
    {
        "key": "academic-review",
        "name": "文献综述",
        "executor_key": "academic_review",
        "executor_version": 1,
        "subtitle": "模板、材料与证据驱动的学术创作",
        "category": "学术创作",
        "icon": "file-pen",
        "description": "基于指定文献筛选、提取证据并按主题综合撰写。",
        "instructions": "基于指定文献筛选、提取证据并按主题综合撰写。缺少的证据明确标记，不能编造数据或引文。",
        "tags": ["学术创作", "版本化模板", "证据核查"],
        "abilities": [
            "基于指定文献筛选、提取证据并按主题综合撰写。",
            "确认提纲后逐章生成，可锁定、修改并导出版本",
        ],
        "examples": ["基于我提供的真实资料，帮助我完成学术写作。"],
    },
    {
        "key": "academic-paper",
        "name": "期刊论文",
        "executor_key": "academic_paper",
        "executor_version": 1,
        "subtitle": "模板、材料与证据驱动的学术创作",
        "category": "学术创作",
        "icon": "file-pen",
        "description": "围绕真实方法、结果和图表组织论文，核查贡献与证据。",
        "instructions": "围绕真实方法、结果和图表组织论文，核查贡献与证据。缺少的证据明确标记，不能编造数据或引文。",
        "tags": ["学术创作", "版本化模板", "证据核查"],
        "abilities": [
            "围绕真实方法、结果和图表组织论文，核查贡献与证据。",
            "确认提纲后逐章生成，可锁定、修改并导出版本",
        ],
        "examples": ["基于我提供的真实资料，帮助我完成学术写作。"],
    },
    {
        "key": "academic-grant",
        "name": "基金申请",
        "executor_key": "academic_grant",
        "executor_version": 1,
        "subtitle": "模板、材料与证据驱动的学术创作",
        "category": "学术创作",
        "icon": "file-pen",
        "description": "梳理科学问题、研究内容与研究基础，形成申请书草稿。",
        "instructions": "梳理科学问题、研究内容与研究基础，形成申请书草稿。缺少的证据明确标记，不能编造数据或引文。",
        "tags": ["学术创作", "版本化模板", "证据核查"],
        "abilities": [
            "梳理科学问题、研究内容与研究基础，形成申请书草稿。",
            "确认提纲后逐章生成，可锁定、修改并导出版本",
        ],
        "examples": ["基于我提供的真实资料，帮助我完成学术写作。"],
    },
    {
        "key": "academic-revision",
        "name": "修改润色",
        "executor_key": "academic_revision",
        "executor_version": 1,
        "subtitle": "模板、材料与证据驱动的学术创作",
        "category": "学术创作",
        "icon": "file-pen",
        "description": "依据原稿和修改目标逐节修订，保留证据与版本差异。",
        "instructions": "依据原稿和修改目标逐节修订，保留证据与版本差异。缺少的证据明确标记，不能编造数据或引文。",
        "tags": ["学术创作", "版本化模板", "证据核查"],
        "abilities": [
            "依据原稿和修改目标逐节修订，保留证据与版本差异。",
            "确认提纲后逐章生成，可锁定、修改并导出版本",
        ],
        "examples": ["基于我提供的真实资料，帮助我完成学术写作。"],
    },
]


def offline_seeds():
    """离线导出 SQL 时生成面向各组织的初始化语句，无需查询现有记录。"""

    # 将迁移种子值编码为 SQL 字符串字面量，成对转义值中的单引号。
    def literal(value):
        return "'" + str(value).replace("'", "''") + "'"

    for key, (name, instructions) in ROLE_SEEDS.items():
        op.execute(
            "INSERT INTO skills (id,org_id,key,name,description,instructions,stage,is_builtin,is_enabled,is_visible) "
            f"SELECT gen_random_uuid(),id,{literal(key)},{literal(name)},{literal(instructions)},{literal(instructions)},'custom',true,true,false FROM organizations "
            "ON CONFLICT (org_id,key) DO NOTHING"
        )
    for value in TEMPLATE_SEEDS:
        encoded = json.dumps(value, ensure_ascii=False)
        sha = hashlib.sha256(
            json.dumps(
                value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()
        op.execute(
            "INSERT INTO academic_templates (id,org_id,key,name,task) "
            f"SELECT gen_random_uuid(),id,{literal(value['key'])},{literal(value['name'])},{literal(value['task'])} FROM organizations "
            "ON CONFLICT (org_id,key) DO NOTHING"
        )
        op.execute(
            "INSERT INTO academic_template_versions (id,org_id,template_id,version,definition,sha256) "
            f"SELECT gen_random_uuid(),org_id,id,{value['version']},{literal(encoded)}::jsonb,{literal(sha)} FROM academic_templates WHERE key={literal(value['key'])} "
            "ON CONFLICT (org_id,template_id,version) DO NOTHING"
        )
    roles = ",".join(
        f"({literal(key)},{position})" for position, key in enumerate(ROLE_SEEDS)
    )
    for value in AGENT_SEEDS:
        fields = list(value)
        values = [
            literal(json.dumps(value[key], ensure_ascii=False)) + "::jsonb"
            if key in ("tags", "abilities", "examples")
            else literal(value[key])
            for key in fields
        ]
        op.execute(
            f"WITH inserted AS (INSERT INTO agents (id,org_id,{','.join(fields)},is_builtin,is_enabled,is_visible) "
            f"SELECT gen_random_uuid(),id,{','.join(values)},true,true,true FROM organizations ON CONFLICT (org_id,key) DO NOTHING RETURNING id,org_id) "
            "INSERT INTO agent_skills (org_id,agent_id,skill_id,position) "
            f"SELECT a.org_id,a.id,s.id,r.position FROM inserted a CROSS JOIN (VALUES {roles}) AS r(key,position) JOIN skills s ON s.org_id=a.org_id AND s.key=r.key"
        )


# 创建学术写作所需的数据结构，将执行记录关联到项目并初始化模板数据。
def upgrade():
    for statement in DDL:
        op.execute(statement)
    op.add_column("agent_runs", sa.Column("project_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_agent_run_project",
        "agent_runs",
        "writing_projects",
        ["org_id", "owner_id", "project_id"],
        ["org_id", "owner_id", "id"],
    )
    op.create_index(
        "ix_agent_runs_project",
        "agent_runs",
        ["org_id", "owner_id", "project_id", "created_at"],
    )
    for name in (
        "academic_templates",
        "academic_template_versions",
        "writing_projects",
        "writing_document_versions",
        "writing_project_sources",
        "writing_evidence",
        "writing_node_runs",
        "writing_exports",
    ):
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
        private = name not in ("academic_templates", "academic_template_versions")
        grant = "SELECT,INSERT,UPDATE,DELETE" if private else "SELECT"
        op.execute(f"GRANT {grant} ON {name} TO haigong_app")
        expression = "org_id=nullif(current_setting('app.org_id',true),'')::uuid"
        if private:
            expression += (
                " AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid"
            )
        op.execute(
            f"CREATE POLICY academic_scope ON {name} TO haigong_app USING ({expression}) WITH CHECK ({expression})"
        )
    op.execute(
        "CREATE FUNCTION academic_template_immutable() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN RAISE EXCEPTION 'Published academic template versions are immutable'; END $$"
    )
    op.execute("REVOKE ALL ON FUNCTION academic_template_immutable() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER academic_template_immutable BEFORE UPDATE ON academic_template_versions FOR EACH ROW EXECUTE FUNCTION academic_template_immutable()"
    )
    op.execute(
        "CREATE FUNCTION academic_document_immutable() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN IF NEW.document IS DISTINCT FROM OLD.document OR NEW.revision IS DISTINCT FROM OLD.revision OR NEW.project_id IS DISTINCT FROM OLD.project_id OR NEW.org_id IS DISTINCT FROM OLD.org_id OR NEW.owner_id IS DISTINCT FROM OLD.owner_id THEN RAISE EXCEPTION 'Published document content is immutable'; END IF; RETURN NEW; END $$"
    )
    op.execute("REVOKE ALL ON FUNCTION academic_document_immutable() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER academic_document_immutable BEFORE UPDATE ON writing_document_versions FOR EACH ROW EXECUTE FUNCTION academic_document_immutable()"
    )
    if context.is_offline_mode():
        offline_seeds()
        return
    connection = op.get_bind()
    for org in (
        connection.execute(sa.text("SELECT id FROM organizations")).scalars().all()
    ):
        skills = []
        for key, (name, instructions) in ROLE_SEEDS.items():
            connection.execute(
                sa.text(
                    "INSERT INTO skills (id,org_id,key,name,description,instructions,stage,is_builtin,is_enabled,is_visible) VALUES (:id,:org,:key,:name,:instructions,:instructions,'custom',true,true,false) ON CONFLICT (org_id,key) DO NOTHING"
                ),
                dict(
                    id=uuid4(), org=org, key=key, name=name, instructions=instructions
                ),
            )
            skills.append(
                connection.execute(
                    sa.text("SELECT id FROM skills WHERE org_id=:org AND key=:key"),
                    dict(org=org, key=key),
                ).scalar_one()
            )
        for value in TEMPLATE_SEEDS:
            connection.execute(
                sa.text(
                    "INSERT INTO academic_templates (id,org_id,key,name,task) VALUES (:id,:org,:key,:name,:task) ON CONFLICT (org_id,key) DO NOTHING"
                ),
                dict(
                    id=uuid4(),
                    org=org,
                    key=value["key"],
                    name=value["name"],
                    task=value["task"],
                ),
            )
            ident = connection.execute(
                sa.text(
                    "SELECT id FROM academic_templates WHERE org_id=:org AND key=:key"
                ),
                dict(org=org, key=value["key"]),
            ).scalar_one()
            digest = hashlib.sha256(
                json.dumps(
                    value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode()
            ).hexdigest()
            connection.execute(
                sa.text(
                    "INSERT INTO academic_template_versions (id,org_id,template_id,version,definition,sha256) VALUES (:id,:org,:template,:version,CAST(:definition AS jsonb),:sha) ON CONFLICT (org_id,template_id,version) DO NOTHING"
                ),
                dict(
                    id=uuid4(),
                    org=org,
                    template=ident,
                    version=value["version"],
                    definition=json.dumps(value, ensure_ascii=False),
                    sha=digest,
                ),
            )
        for value in AGENT_SEEDS:
            params = {**value, "id": uuid4(), "org": org}
            for field in ("tags", "abilities", "examples"):
                params[field] = json.dumps(params[field], ensure_ascii=False)
            ident = connection.execute(
                sa.text(
                    "INSERT INTO agents (id,org_id,key,name,executor_key,executor_version,subtitle,category,icon,description,instructions,tags,abilities,examples,is_builtin,is_enabled,is_visible) VALUES (:id,:org,:key,:name,:executor_key,:executor_version,:subtitle,:category,:icon,:description,:instructions,CAST(:tags AS jsonb),CAST(:abilities AS jsonb),CAST(:examples AS jsonb),true,true,true) ON CONFLICT (org_id,key) DO NOTHING RETURNING id"
                ),
                params,
            ).scalar_one_or_none()
            if ident:
                for position, skill in enumerate(skills):
                    connection.execute(
                        sa.text(
                            "INSERT INTO agent_skills (org_id,agent_id,skill_id,position) VALUES (:org,:agent,:skill,:position)"
                        ),
                        dict(org=org, agent=ident, skill=skill, position=position),
                    )


# 先解除运行记录与项目的关联，再移除本版本创建的写作数据结构。
def downgrade():
    op.drop_index("ix_agent_runs_project", table_name="agent_runs")
    op.drop_constraint("fk_agent_run_project", "agent_runs", type_="foreignkey")
    op.drop_column("agent_runs", "project_id")
    connection = op.get_bind()
    keys = [value["key"] for value in AGENT_SEEDS]
    # 历史运行可能仍引用这些定义，因此回滚时将其停用并保留记录。
    for key in keys:
        connection.execute(
            sa.text(
                "UPDATE agents SET is_enabled=false,is_visible=false WHERE key=:key AND is_builtin"
            ),
            dict(key=key),
        )
    for name in (
        "writing_exports",
        "writing_node_runs",
        "writing_evidence",
        "writing_project_sources",
        "writing_document_versions",
        "writing_projects",
        "academic_template_versions",
        "academic_templates",
    ):
        op.drop_table(name)
    op.execute("DROP FUNCTION academic_template_immutable()")
    op.execute("DROP FUNCTION academic_document_immutable()")
