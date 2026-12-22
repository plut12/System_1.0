"""随版本分发的 WorkBuddy 包。角色指令与私有规程只从插件读取，宿主决定工具和表单。"""
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from app.core.errors import fail
from app.modules.agents.project_checks import BUDGET_TOOL, FIELD_TOOL
from app.modules.catalog_folders import scan_distribution
from app.modules.workbuddy.packages import localized

Bundle = Literal['core', 'research', 'funding', 'special', 'teams']
ROOT = Path(__file__).parent / 'expert_catalog'
GROUPS = {'core': '科研写作与审校', 'research': '科研项目', 'funding': '科研基金与项目经费',
          'special': '专题资料研究', 'teams': '科研协作'}
CORE_TEMPLATE = ROOT.parent / 'research_experts.json'
CORE_CODES = {'R04', 'R05', 'R06', 'R10', 'R12'}
FUNDING_CODES = {'R13', 'R14', 'R15'}
# 团队依赖的是包内角色，不能按同名目录或线上最新版重新解析。
PROJECT_KEYS = ('project-topic', 'project-literature', 'project-proposal', 'project-mandate',
                'project-opening', 'project-docs', 'project-analysis', 'project-progress',
                'project-paper', 'project-summary', 'project-archive', 'project-evidence-audit')
TEAM_ROLES = {'T01': (1, 2, 3, 4, 5, 12), 'T02': (4, 5, 6, 7, 8, 12), 'T03': (4, 7, 9, 10, 11, 12)}


@dataclass(frozen=True)
class Entry:
    code: str
    inputs: str
    outputs: str
    tasks: tuple[tuple[str, str], ...]
    fields: tuple[tuple[str, str, str], ...] = ()
    category: str = ''

    @property
    def group(self):
        if self.code in CORE_CODES:
            return 'core'
        if self.code in FUNDING_CODES:
            return 'funding'
        return {'R': 'research', 'S': 'special', 'T': 'teams'}[self.code[0]]

    @property
    def skill_permissions(self):
        # 原技术报告核对预设要求具备文件读写权限，转为包内规程后仍执行相同准入检查。
        if self.code == 'R12':
            return {'technical-report-evidence-review': ['agents:use', 'files:read', 'files:write', 'skills:use']}
        return {}

    def options(self, source):
        tools = ['read_file', 'record_material_note', 'save_markdown', 'export_document',
                 'load_skill', 'read_package_resource']
        if self.group == 'core':
            tools.insert(0, 'list_files')
        if self.code == 'R12' or self.group == 'funding':
            tools.remove('export_document')
        if self.code == 'R07':
            tools.append('research_rate')
        if self.code == 'R12':
            tools.append(FIELD_TOOL)
        if self.code == 'R15':
            tools.append(BUDGET_TOOL)
        guide = dict(code=self.code, inputs=self.inputs, outputs=self.outputs,
                     choices=[dict(name=name, instruction=text) for name, text in self.tasks])
        if self.fields:
            guide['fields'] = [dict(key=key, label=label, placeholder=placeholder)
                               for key, label, placeholder in self.fields]
        if self.group == 'teams':
            manifest = source.plugin.parsed['manifest']
            lead = source.plugin.parsed['package']['agent_name']
            people = manifest.get('members')
            if not isinstance(people, list):
                fail(422, 'EXPERT_BUNDLE_INVALID', f'{self.code} 未提供成员展示信息')
            names = [row['name'].get('zh') for row in people
                     if isinstance(row, dict) and row.get('id') == lead and isinstance(row.get('name'), dict)]
            if len(names) != 1 or not isinstance(names[0], str) or not names[0].strip():
                fail(422, 'EXPERT_BUNDLE_INVALID', f'{self.code} 请提供唯一的中文负责人名称')
            guide['lead'] = names[0]
        return {'tool_keys': tools, 'research_guide': guide, 'skill_permissions': self.skill_permissions,
                **({'category': self.category} if self.category else {})}


def _core_entries():
    # 历史向导与插件共用海工任务表单。旧版角色正文、工具声明不进入插件运行时。
    entries = {}
    for role in json.loads(CORE_TEMPLATE.read_text(encoding='utf-8'))['agents']:
        guide = role['guide']
        code = role['code']
        key = role['definition']['key']
        if code not in CORE_CODES or code != guide['code'] or key != PROJECT_KEYS[int(code[1:]) - 1]:
            raise ValueError('科研写作与审校的任务表单和角色编号不一致')
        entries[key] = Entry(code, guide['inputs'], guide['outputs'],
                             tuple((c['name'], c['instruction']) for c in guide['choices']))
    if len(entries) != len(CORE_CODES):
        raise ValueError('科研写作与审校表单不完整')
    return entries


ENTRIES = {
    **_core_entries(),
    'project-topic': Entry('R01', '当批指南、依托单位通知、候选方向、团队与数据条件', '指南适配表、申报时限、候选题和研究问题卡', (
        ('指南匹配', '逐条核对范围、资格、限项、附件和时间。标出信息缺口及确认责任人，分列外部与单位内审截止。'),
        ('候选题比较', '先应用指南硬约束，再比较研究价值、数据可得性、方法和工期。逐题给一个可验证的问题和待补证据。'),
        ('研究问题卡', '列研究对象、样本或来源、比较条件、判断指标和可交给文献调研的检索问题。')), (
        ('call', '指南机构与批次', '例如发布机构、年度、专项方向'),
        ('internal_due', '单位内审截止', '写明通知或待确认状态')), category=GROUPS['research']),
    'project-literature': Entry('R02', '问题、检索范围、题录或全文、截止日', '筛选记录、证据矩阵、带出处的综述', (
        ('逐篇证据矩阵', '按标识符和版本去重，列研究问题、样本、方法、指标、出处，并标注只读到摘要的文献。'),
        ('限定范围综述', '仅按所给文献写综述。区分原文结论与推论，不给异口径指标排序。'))),
    'project-proposal': Entry('R03', '当期指南和模板、项目说明、前期基础、经费依据、拟随附件', '申报工作稿、逐条响应表和随件状态表', (
        ('申报书拟稿', '逐条对应指南和模板，区分已有实绩、拟开展工作、拟议目标和已确认事项。为关键字段标稿件位置与出处。'),
        ('补写指定章节', '仅处理指定章节，给对应条款、已有依据、拟议内容和影响本节的待核项。'),
        ('指南及随件核对', '分别核对必交材料、实际留存和随件状态。对已留存但未核是否随附的材料，列为待核随件。'),
        ('指南及批复对照', '列当批条款及稿件对应位置。如有批复，分列申报值与批复值，交任务书专家核定基线。')), (
        ('call', '申报机构、类别与年度', '例如 2026 年科技计划某专项'),
        ('submission', '附件及随件状态', '例如 报价待补，验证记录已留存'),
        ('budget_basis', '申请金额与测算依据', '写明币种、单位或附件位置')), category=GROUPS['research']),
    'project-mandate': Entry('R04', '获批申报书、生效批复或合同、任务书模板、有效变更和验收条件', '批复差异表、任务书送审稿、任务分工与指标验收表', (
        ('批复差异表', '逐项列原申请、批复、有效变更及来源，保留比较符、单位、验收条件和期限。'),
        ('任务分解与指标表', '按有效基线列任务、责任、里程碑、测量口径、判据和交付证明。'),
        ('任务书拟稿', '先核对生效批复与分项条款，再按模板起草。只有申报材料时标内部待确认草案。'),
        ('生效变更复核', '逐项核对原基线和已批准变更，仅替换该变更明确涉及的字段，记录生效日期和出处。')), (
        ('approval', '批准或委托依据', '写明文件号、状态、条款'),
        ('amendment', '变更与当前基线', '填写生效版本；待批如实注明'),
        ('acceptance_basis', '验收口径或分工', '例如 样本范围、核验材料、责任岗位')), category=GROUPS['research']),
    'project-evidence-audit': Entry('R12', '受审稿版本、相关指南或生效基线、原始材料、审查范围及可选原问题单', '材料覆盖记录、带原稿及原件位置的问题单和同编号复查', (
        ('初审问题单', '核对指定稿件与原件，记录两侧位置、问题程度和建议。分清矛盾、缺证、待核和未审。'),
        ('申报材料审查', '逐条核对当期指南、申请稿、随件与批复。必补项须有适用条款，核对引用范围、版本和日期。'),
        ('复审问题单', '沿用原问题号，记录新稿位置、已核材料和处置状态。未提供原件时保留实际核验范围。'),
        ('内部一致性检查', '只查同稿编号、金额、日期、指标和口径，报告可确认的内部不一致与外部待核事项。')), (
        ('draft', '受审文档与版本', '例如 申报书 V3 或任务书 V2'),
        ('evidence', '核对范围与原件', '例如 批复第 2 条、审核附件列表'),
        ('findings', '原问题单', '复审时填写编号或附件名')), category=GROUPS['research']),
    'project-analysis': Entry('R07', '实验问题、变量和分组、汇总表版本、有效样本定义', '分析计划、质量清单、带分母和出处的复算表', (
        ('实验设计', '给出分组、指标、缺测与排除规则和拟验证的假设。计划与实测分列。'),
        ('合格率复算', '先确认总数、缺测、合格数和分母口径及来源，再用 research_rate 分组复算。缺项时列出待核项。'))),
    'project-progress': Entry('R08', '生效基线、已批变更、截止日、上期和本期记录', '里程碑表、中期报告及延期事项', (
        ('里程碑核对', '按成果编号去重，分列上期累计、本期新增、期后进展和未确认事项。'),
        ('中期报告', '按有效基线写中期报告和整改清单。无权重时只给单项进度，不合成全项目比例。'))),
    'project-paper': Entry('R09', '体裁、方法、结果表版本、图表及可引用文献', '论文草稿、图表索引与主张证据表', (
        ('论文与摘要', '根据确认的方法和结果组织摘要及正文，注明局限和依据，不推定作者或统计显著性。'),
        ('图文一致性检查', '按表号和版本核对正文、图注与摘要，逐项列出受影响的段落和拟改内容。'))),
    'project-archive': Entry('R11', '验收清单、有效变更、确认版本、成果证明与签章状态', '归档目录、缺件表和复查记录', (
        ('验收目录', '逐项列出附件编号、确认版本、签章状态与关联指标，缺件或冲突单列，不代填验收结论。'),
        ('整改复查', '沿用原问题号，对照新旧证据及生效版本判断整改状态，不跨版本借用签章。'))),
    'nsfc-application-advisor': Entry('R13', '申请年度与类别、当期指南和模板、研究设想与真实成果、申请人自写稿', '资格待核卡、自写提纲、来源核查表、定位到原稿的预评意见', (
        ('申报准备核查', '核对年度、项目类型、模板、资格限项和材料。只输出可供申请人核实的清单。'),
        ('科学问题与自写提纲', '给待回答的问题、证据需求、替代研究路径和候选检索线索，由申请人自行撰写。'),
        ('原稿预评', '定位到申请人提供的章节，提出证据缺口、预评追问和修改优先级，并列人工核验与 AI 使用记录。')), (
        ('year', '申请年度', '例如 2026 或待确认'),
        ('program', '项目类别', '例如 面上项目、青年 C 类'),
        ('draft', '自写稿版本与核查范围', '例如 V2 第一节与研究基础')), category=GROUPS['funding']),
    'research-fund-application': Entry('R14', '资助机构、项目类别和批次、正式指南和表单、依托单位要求及证明材料', '当批条件表、表单与附件映射、两个截止节点及适用工作稿', (
        ('比较基金类别', '按主管机构、批准类别和受理批次核对条件。分开资助年度、受理批次和项目起始时间。'),
        ('按本批指南准备材料', '对照当期指南与机构通知建立附件、证据和责任表，依适用写作规则交付辅助材料或内部稿。'),
        ('换用另一个项目模板', '保留已核实事实，对新批次重新核对额度、人员、期限、模板与证明。')), (
        ('funder', '发布机构与子类', '例如 省基金委、地方联合基金'),
        ('batch', '资助年度及受理批次', '例如 2027 年度，2026 年第一批'),
        ('internal_notice', '依托单位通知', '例如 内审日期及通知位置')), category=GROUPS['funding']),
    'project-budget-indicators': Entry('R15', '经费制度与依据、任务分解、原始报价或批准数、指标口径和验收要求', '可复算经费表、待确认差额、带测法的验收指标卡', (
        ('预算依据校对', '先核经费制度，按同一阶段逐项核对金额、单位、总额及凭据。'),
        ('验收指标编制', '保留目标、比较符、单位、分母、测量条件、时间、责任及验收材料。'),
        ('批准值与测算差额', '分别复算拟议与批准数，列差额及双方来源。待批增项保留拟议状态。')), (
        ('funding_model', '经费制度', '预算制、包干制或待核'),
        ('amount_basis', '金额阶段与口径', '例如 已批准，人民币万元'),
        ('metric_scope', '指标与验收范围', '例如 有效样本为分母、截止日期')), category=GROUPS['funding']),
    'history-sources': Entry('S01', '已结束事件的公开文献、年代、版本和原页', '书目卡、历史称谓及异文对照', (
        ('史料出处卡', '只做公开历史文献编目，分列记事年代、成书年代、版次和页码。'),
        ('称谓对读', '并列同一称谓的异文和位置，注明疑点。限历史文献，不推演现实行动。'))),
    'history-accounts': Entry('S02', '历史叙述原文、作者和版本、引用链', '文献年表、同源关系及叙述分歧', (
        ('叙述时间线', '按史料记载编制历史年表，分开作者解释与原文，日期冲突并列。'),
        ('来源互证', '区分一手材料和转引，识别共同来源，列出无法独立印证的主张。'))),
    'history-editions': Entry('S03', '公开历史文本、版本、页码、章节和术语', '版本校勘表、重编号与引文疑点', (
        ('章节索引', '仅编制历史文本目录、术语出处和交叉引用索引，标注待校字。'),
        ('版本对读', '对照原页区分重编号、移位和实质文字变化，列断引，不转成操作规程。'))),
    'research-equipment': Entry('S04', '通用科研设备型号、手册版次、目标字段和原页', '带表头、脚注、单位和条件的参数卡', (
        ('规格出处卡', '仅查通用科研设备公开手册，按型号和版次定位字段、单位、脚注与页码，缺项明确标明。'),
        ('同口径比较', '只对照同条件的通用科研设备字段。保留原单位及换算依据，不混排单面页数与双面图像数。'))),
    'project-initiation-team': Entry('T01', '申报指南、前期依据、可选批复和开题稿', '分工记录、申报要点或任务书与开题联审稿', (
        ('立项申报', '由负责人按申报分支组织选题、查证、申报与审校。没有批复时不生成已生效承诺。'),
        ('批复后开题联审', '先核对批复版本，再派发任务书与开题核对，审查分歧及证明缺口。缺批复先索取。'),
        ('立项与开题联审', '分阶段核对申报与已有批复，再联审任务书及验证方法。每步保留材料位置和待确认事项。'))),
    'project-midterm-team': Entry('T02', '确认基线、验证口径、阶段记录、复算表和截止日', '中期联审稿与整改表', (
        ('中期联审', '委派口径、事项与数据核对，汇总中期进度并复审。标注单项进度、缺证与阻断步骤。'),
        ('整改核对', '围绕上期未结项派发复核，保留已确认的版本和问题号，缺少必要的复算结果时暂停下游结论。'))),
    'project-closeout-team': Entry('T03', '生效任务书、变更、成果及数据证明、验收要求', '指标对账、总结、验收目录及遗留问题', (
        ('结题联审', '按生效版本委派数据、成果、对账与归档检查，逐条复审。签收与验收分列。'),
        ('补证复查', '按问题号核对补证材料和依赖结论，版本冲突或证明失效时标为待核，不作齐套或验收认定。'))),
}


def sources(group: Bundle):
    """只认安装包内固定清单，不从组织目录、清单扩展或客户端接受工具授权。"""
    result = []
    keys = {k for k, entry in ENTRIES.items() if entry.group == group}
    for item in scan_distribution(ROOT, plugin_keys=keys):
        entry = ENTRIES.get(item.key)
        if not entry or not item.plugin or item.skills or item.members:
            fail(422, 'EXPERT_BUNDLE_INVALID', '扩展专家必须是独立的内置 WorkBuddy 插件')
        parsed = item.plugin.parsed
        lead = next(a for a in parsed['agents'] if a['is_entry'])
        team = entry.code in TEAM_ROLES
        expected = [PROJECT_KEYS[i - 1] for i in TEAM_ROLES.get(entry.code, ())]
        actual = (parsed['manifest'].get('teamInfo') or {}).get('memberAgents', [])
        if (item.kind != ('team' if team else 'expert') or not lead['preload_skills']
                or set(entry.skill_permissions) - {s['source_name'] for s in parsed['skills']}
                or actual != expected or (team and item.execution != 'parallel')
                or parsed['package']['name'] != item.key or len(parsed['agents']) != 1 + len(expected)):
            fail(422, 'EXPERT_BUNDLE_INVALID', f'{entry.code} 入口、私有技能或成员声明与方案不一致')
        if entry.category:
            display = localized(parsed['manifest'].get('displayDescription'), item.description)
            item = replace(item, description=display[:2000])
        result.append(item)
    if not keys or {s.key for s in result} != keys:
        fail(422, 'EXPERT_BUNDLE_INCOMPLETE', '扩展专家包不完整，请检查构建清单')
    return result
