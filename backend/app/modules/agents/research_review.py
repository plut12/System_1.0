"""科研附件的逐稿复核。只提供核查线索，不将正则命中当作事实或审批。"""
import re

from app.modules.agents.research_coverage import eligible


_REVIEW = {
    'R03': '逐条核实指南和凭证。申报状态不能列作待补件，未附报价不能推出没有前期实绩。核对申请额、上限和批准额的区别。',
    'R04': '金额、分项分别反查双方条款。批复未列分项只说明未单列核定，不能推出该费用不适用、禁止或被拒。总额不能代替分项依据。',
    'R06': '逐行复核指派、提议、进度和期限。提议人不能自动成为责任人。检查末尾，不能根据文件名或编号推测会议届次，需删去此类推测。',
    'R08': '核实重复、跨期与变更。已登记但不计入不代表缺证，不得推测另有未提供的台账或为未批准的提议追要正式批复。',
    'R09': '按定稿核正文、摘要、图注及检验措辞。检查结尾是否把已给样本数写成未知，是否越界追加旧表、原始绘图或重做实验的补件要求。',
    'R11': '按旧问题号追踪同版证明。区分确实缺件、登记已补但未见原件、已核原件。检查结尾汇总是否与逐项状态一致。',
    'R12': '区分证据冲突与未获支持、已读附件与未见底表。影响只限所核主张，无目标和标准时不能判定完成率、合规性或项目是否通过。',
    'S01': '逐字核对称谓和卷页，区分记事、成书、刊印年代。字形不同不能直接断言异体字或同一实体。摘录未列不代表全书未载。',
    'S03': '按版本核条号映射、照录和交叉引用。已给文字不得列作缺文。缺页图与缺原句有别，不能由节选断言增删或移位。',
    'T01': '分开核对已有资源、试做实绩、指南下限、拟报数与批准状态；逐一核实数量大小关系。修正时保留原来正确的数字和项目状态。',
    'T02': '逐个比对上期、本期新增、累计、目标、差额和期后量。不得把已确认口径写成未确认、把未获批准写成否决或要求为未批准的申请补批准件。',
    'T03': '逐项反查必交件和证明状态。实绩与目标有差额不等同于基线变更，无明文不得要求补变更批准。核对签收与验收、录用与正式出版。',
}

# 专门提示容易被摘要合并的数量。原文只能作为数据，绝不拼进系统指令。
_QUANTITY = re.compile(
    r'(?P<label>已授权|已试编|试编|已完成|拟交付|拟完成|上期累计|上期|本期新增|当期新增|本期累计|累计|期后)'
    r'[^\d，。；\n|]{0,12}(?P<value>\d{1,12}(?:,\d{3})*(?:\.\d+)?)\s*'
    r'(?P<unit>万条|万元|万册|条|册|页|件|项|份|个|组|次|人|元|篇|本|%)'
)


def review_checks(request, sources, text):
    """用本轮已授权的读取片段定位待复核的字段。笔记、用户指令和成员意见不充当原文。"""
    profile = request.get('_expert') or {}
    code = profile.get('research_code')
    if not profile.get('package') or not eligible(request) or code not in _REVIEW:
        return {}
    checks = {'role': code, 'question': _REVIEW[code]}
    if code not in ('T01', 'T02'):
        return checks
    numbers = {value.replace(',', '') for value in re.findall(r'\d+(?:,\d{3})*(?:\.\d+)?', text)}
    seen = set()
    fields = []
    for source in sources:
        if source.get('source') != 'attachment' or source.get('interpretation'):
            continue
        for m in _QUANTITY.finditer(source.get('excerpt', '')[:12000]):
            key = (source['file_id'], *m.groups())
            if key in seen:
                continue
            seen.add(key)
            fields.append({'file_id': key[0], **m.groupdict(),
                           'number_in_draft': m['value'].replace(',', '') in numbers})
            if len(fields) == 12:
                break
        if len(fields) == 12:
            break
    if fields:
        checks['quantity_hints'] = fields
    return checks


def step_summary(db, run):
    """按当前授权的任务读取步骤状态，不把成员生成的判断再当成原件。"""
    from sqlalchemy import select
    from app.models.tasks import TaskMemberRun

    row = TaskMemberRun
    query = (select(row.step_key, row.member_name, row.status)
             .where(row.org_id == run.org_id, row.owner_id == run.owner_id, row.run_id == run.id)
             .order_by(row.action_id, row.step_key).limit(12))
    return [{'step': step, 'role': name, 'status': status} for step, name, status in db.execute(query)]


def team_activity(job, action_id):
    """文件和文本审阅共用已完成的资源读取与真实分工，不依赖最近几条观察。"""
    from sqlalchemy import select
    from app.core.db import SessionFactory
    from app.models.tasks import TaskAction
    from app.modules.agents.document_workspace import operation

    with SessionFactory.begin() as db:
        run, _ = operation(db, job, action_id)
        paths = db.scalars(select(TaskAction.arguments['path'].astext)
                           .where(TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id,
                                  TaskAction.run_id == run.id, TaskAction.kind == 'tool',
                                  TaskAction.name == 'read_package_resource', TaskAction.status == 'completed')
                           .order_by(TaskAction.position))
        return {'team_steps': step_summary(db, run),
                'read_package_resource': list(dict.fromkeys(path for path in paths if path))}
