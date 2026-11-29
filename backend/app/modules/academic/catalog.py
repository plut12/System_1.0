"""定义内置学术任务的字段和工作流配置，将模板选择映射到对应执行任务。

执行路径由代码登记，模板仅用于选择数据。
"""

from copy import deepcopy

TASKS = {
    "proposal": {
        "name": "开题与研究方案",
        "executor": "academic_proposal",
        "description": "明确研究问题，依据材料规划提纲，逐章撰写开题与研究方案。",
    },
    "review": {
        "name": "文献综述",
        "executor": "academic_review",
        "description": "基于指定文献筛选、提取证据并按主题综合撰写。",
    },
    "paper": {
        "name": "期刊论文",
        "executor": "academic_paper",
        "description": "围绕真实方法、结果和图表组织论文，核查贡献与证据。",
    },
    "grant": {
        "name": "基金申请",
        "executor": "academic_grant",
        "description": "梳理科学问题、研究内容与研究基础，形成申请书草稿。",
    },
    "revision": {
        "name": "修改润色",
        "executor": "academic_revision",
        "description": "依据原稿和修改目标逐节修订，保留证据与版本差异。",
    },
}
ROLES = {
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
LABELS = {
    "materials": "解析与核对材料",
    "evidence": "提取文献证据",
    "synthesis": "综合研究脉络",
    "planning": "规划写作提纲",
    "drafting": "逐章撰写",
    "reviewing": "学术证据审校",
    "exporting": "校验与导出",
    "completed": "已完成",
    "queued": "等待执行",
}


# 定义模板字段的键、标签、必填状态和输入提示，供表单及字段校验共用。
def field(
    key: str,
    label: str,
    *,
    required: bool = False,
    hint: str = "",
    multiline: bool = True,
) -> dict:
    return {
        "key": key,
        "label": label,
        "required": required,
        "hint": hint,
        "multiline": multiline,
        "max_length": 6000,
    }


COMMON = [
    field(
        "research_question",
        "研究问题",
        required=True,
        hint="说明研究对象、拟解决的问题和适用边界。",
    ),
    field("requirements", "补充要求", hint="说明篇幅、读者、重点和不希望改动的内容。"),
]


# 将写作任务、章节要求、来源要求和字段组装为带版本的模板，复制嵌套配置以隔离修改。
def recipe(
    key: str,
    name: str,
    task: str,
    sections: list[tuple[str, str]],
    fields: list[dict],
    *,
    sources: bool = False,
) -> dict:
    return {
        "key": key,
        "name": name,
        "task": task,
        "version": 1,
        "description": TASKS[task]["description"],
        "language": "zh-CN",
        "format": "docx",
        "layout": "通用学术排版",
        "official_format": False,
        "fields": deepcopy(fields),
        "sections": [
            {"id": ident, "heading": title, "required": True}
            for ident, title in sections
        ],
        "requires_sources": sources,
        "target_length": 6000,
        "provenance": "本系统维护的内容模板，使用前请核对机构要求。",
    }


PROPOSAL_SECTIONS = [
    ("background", "研究背景与意义"),
    ("related_work", "研究现状与研究缺口"),
    ("objectives", "研究目标与内容"),
    ("methods", "研究方法与技术路线"),
    ("validation", "验证方案"),
    ("novelty", "预期创新点"),
    ("feasibility", "可行性与风险"),
    ("schedule", "研究进度"),
]
BUILTIN_TEMPLATES = [
    recipe(
        "proposal-bachelor",
        "本科毕业论文开题报告",
        "proposal",
        PROPOSAL_SECTIONS,
        COMMON,
    ),
    recipe(
        "proposal-master",
        "硕士学位论文开题报告",
        "proposal",
        PROPOSAL_SECTIONS,
        COMMON
        + [
            field(
                "research_basis",
                "研究基础",
                hint="填写已完成工作；没有时明确说明尚未开展。",
            )
        ],
    ),
    recipe(
        "proposal-doctor",
        "博士学位论文开题报告",
        "proposal",
        PROPOSAL_SECTIONS,
        COMMON
        + [
            field("research_basis", "研究基础"),
            field("theoretical_contribution", "拟研究的理论问题", required=True),
        ],
    ),
    recipe(
        "marine-report",
        "海工研究与技术报告",
        "proposal",
        [
            ("scope", "工程背景与研究范围"),
            ("conditions", "研究对象与海况条件"),
            ("methods", "方法与技术路线"),
            ("results", "已有结果与验证依据"),
            ("limitations", "风险与适用边界"),
            ("recommendations", "后续工作建议"),
        ],
        COMMON
        + [
            field("conditions", "对象与海况条件", required=True),
            field("research_basis", "已有结果与验证材料"),
        ],
    ),
    recipe(
        "literature-narrative",
        "指定文献主题综述",
        "review",
        [
            ("introduction", "问题、范围与资料来源"),
            ("taxonomy", "研究路线与主题分类"),
            ("comparison", "主要方法与证据比较"),
            ("debates", "共识、争议与适用条件"),
            ("gaps", "研究不足与未来方向"),
            ("conclusion", "结论与综述局限"),
        ],
        COMMON
        + [
            field(
                "scope",
                "文献范围与纳入标准",
                required=True,
                hint="填写年份、语言、研究对象和排除条件；本流程基于你指定的文献。",
            )
        ],
        sources=True,
    ),
    recipe(
        "paper-research",
        "研究论文初稿",
        "paper",
        [
            ("abstract", "摘要"),
            ("introduction", "引言"),
            ("related_work", "相关研究"),
            ("methods", "研究方法"),
            ("results", "结果"),
            ("discussion", "讨论与局限"),
            ("conclusion", "结论"),
        ],
        COMMON
        + [
            field("methods", "真实研究方法", required=True),
            field("results", "真实结果与图表说明", required=True),
            field("contribution", "拟主张的贡献", required=True),
        ],
    ),
    recipe(
        "grant-research",
        "科研基金申请书草稿",
        "grant",
        [
            ("rationale", "立项依据"),
            ("question", "科学问题与研究目标"),
            ("content", "研究内容与技术路线"),
            ("innovation", "预期创新点"),
            ("basis", "研究基础与条件"),
            ("plan", "进度安排与预期成果"),
            ("risk", "风险与替代方案"),
        ],
        COMMON
        + [
            field("grant_category", "申请类别与年度", required=True, multiline=False),
            field("research_basis", "真实研究基础与条件", required=True),
            field("research_plan", "拟开展的研究", required=True),
        ],
    ),
    recipe(
        "academic-revision",
        "学术原稿结构与表达修订",
        "revision",
        [
            ("revised_text", "修订正文"),
            ("changes", "修改说明"),
            ("open_issues", "待核查事项"),
        ],
        [
            field("original_text", "待修订原稿", required=True),
            field("revision_goal", "修改目标", required=True),
            field("protected_facts", "必须保留的数据、术语和表述"),
        ],
    ),
]


# 按执行器键查找学术任务类型，未登记的执行器返回空值。
def executor_task(key: str) -> str | None:
    return next(
        (task for task, value in TASKS.items() if value["executor"] == key), None
    )
