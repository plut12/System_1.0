"""用 Chromium 和内存接口检查能力中心的技能卡片，不连接真实市场或后端。

WORKBUDDY_TEST_BASE 指向本机前端，可通过 SKILL_CARD_SCREENSHOTS 保存验收截图。
"""
import base64
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
base = urlsplit(ns['BASE'])
assert base.hostname in ('127.0.0.1', 'localhost', '::1')
url = ns['BASE'].rstrip('/') + '/agents?tab=skills'
output = os.getenv('SKILL_CARD_SCREENSHOTS')
if output:
    Path(output).mkdir(parents=True, exist_ok=True)

description = (
    '【全栈能力】编程大神.Skill：面向复杂真实项目的高阶全栈编程助手。不止生成代码，而是从一句目标接手陌生代码库，'
    '拆解需求、补齐实现、追到根因、完成重构、联调前后端，并把结果推进到能运行、能验证、能交付。'
    '覆盖 Web、后端、脚本、iOS、安卓、鸿蒙 ArkUI、微信小程序及其他技术栈，支持中英文工程、疑难 Bug、'
    '跨模块协作和长任务续做，用构建、日志、真实入口、设备或接口证据说明结果。仅问概念时直接回答，'
    '要求落地时持续推进到验收或明确阻塞。'
)
examples = [
    '为海工设备巡检报告拟定提纲，列出各节所需的现场证据。',
    '把本周试验记录整理成面向项目组的汇报提纲，单列异常和后续安排。',
    '按设计、施工和验收三个阶段梳理项目复盘材料，标出需要确认的数据。',
]


def local(key, name, category, summary, uses, installs, **extra):
    return {
        'id': key, 'key': key, 'name': name, 'description': summary, 'category': category,
        'stage': 'custom', 'source': 'package', 'version': 4, 'release_no': 2, 'release_id': key + '-v2',
        'chat_available': True, 'usage_modes': ['ask', 'plan'], 'featured': False, 'updated_at': ns['NOW'],
        'use_count': uses, 'install_count': installs, **extra,
    }


skills = [
    local('manuscript-plan', '文稿提纲规划', '提纲规划', '从写作目标和已有材料出发，梳理章节顺序，标明每一节需要补充的事实和证据。',
          896, 115, featured=True, stage='planning', source='builtin'),
    local('manuscript-review', '文稿审校修订', '文稿审校', '检查术语、数值和前后表述，按段落给出修改建议，保留需要作者确认的疑问。',
          735, 92, featured=True, stage='reviewing', source='builtin'),
    local('manuscript-draft', '正文起草', '正文写作', '依据确认过的提纲和资料起草正文，把缺少来源的数据留作待核对项。',
          524, 87, featured=True, stage='drafting', source='builtin'),
    local('multi-search', '多引擎搜索', '资料检索', '在两个公开资料源中检索文献，汇总标题、摘要和来源链接，合并重复记录。',
          380, 67, usage_modes=['plan'], source_version='3.0.4', has_icon=True),
    local('equipment-outline', '设备报告提纲', '提纲规划', '按设备、测点和检查日期整理巡检资料，汇总运行状态、异常现象和处理建议。',
          246, 35, source_version='1.4.0', discovery_mode='suggested', has_icon=True),
    local('csv-check', '试验数据核对', '数据分析', '检查测量表中的单位、缺测与离群值，输出可追溯到行号的核对清单。',
          189, 42, usage_modes=['plan']),
    local('weekly', '项目周报', '正文写作', '从进度记录中提取本周成果、待协调事项与下周安排。', 160, 26, source='native'),
    local('notes', '会议纪要', '正文写作', '提炼会议结论，按负责人和日期列出行动项。', 132, 24),
]
suites = [
    {'id': 'builtin-manuscript', 'name': '文稿工作套件', 'source': '系统预设', 'version': None,
     'description': '从提纲规划、正文起草到文稿审校。', 'skills': skills[:3],
     'available': True, 'installed': False, 'enabled': False},
    {'id': 'package-equipment', 'name': '海工巡检与试验', 'source': '组织能力包', 'version': '1.4.0',
     'description': '核对试验数据并组织设备巡检报告。', 'skills': skills[4:6],
     'available': True, 'installed': True, 'enabled': True},
    {'id': 'package-retired', 'name': '已不可用的套件', 'source': '', 'version': None,
     'description': '', 'skills': [], 'available': False, 'installed': True, 'enabled': True},
]


def community(slug, name, category, summary, downloads, stars, **extra):
    return {
        'slug': slug, 'name': name, 'category': category, 'description': summary, 'author': '海蓝工作室',
        'version': '1.0.0', 'downloads': downloads, 'stars': stars, 'paid': False, 'requires_api_key': False,
        'local': None, 'changelog': '', **extra,
    }


published = {'skill_id': 'multi-search', 'key': 'multi-search', 'status': 'available', 'added': False,
             'imported_version': '3.0.5', 'published_version': '3.0.4', 'release_no': 2,
             'has_draft_update': True, 'blocker': None}
draft = {**published, 'skill_id': 'charts', 'key': 'charts', 'status': 'draft', 'imported_version': '1.0.0',
         'published_version': None, 'release_no': None, 'has_draft_update': False}
hub = [
    community('fullstack', '编程大神.Skill', '开发工具', description, 12_708_244, 247, version='1.2.4',
              author='代码工坊', changelog='New version'),
    community('papers', '学术论文写作', '写作助手', '从研究问题、相关工作到实验分析，梳理论证结构，检查引文与结论是否对应。',
              873_635, 3568, version='2.0.0', author='知研社'),
    community('multi-search', '多引擎搜索', '资料检索', skills[3]['description'], 623_157, 1419,
              version='3.0.5', local=published),
    community('xlsx', 'Excel 表格助手', '办公效率', '清洗表格并汇总数据。', 459_208, 984, version='2.4.1',
              changelog='新增跨工作表去重和日期格式检查。'),
    community('presentation', '演示文稿设计', '设计创意', '根据汇报对象组织内容，准备每页的标题、图表和讲解要点。',
              215_613, 852, version='1.6.3', paid=True),
    community('charts', '科研数据可视化', '数据分析', '帮助选择合适的统计图表，统一坐标、单位和图例，生成论文配图。',
              157_322, 701, local=draft),
    community('translate', '专业文档翻译', '办公效率', '保持技术术语与缩写一致，按原文段落输出中英对照译文。',
              129_470, 638, version='1.8.0', requires_api_key=True),
    community('pdf', 'PDF 阅读助手', '文档处理', '按章节提取长文档要点，标注出处页码，整理需要进一步阅读的问题。',
              87_162, 459, version='1.5.2'),
    community('minutes', '会议纪要整理', '办公效率', '整理议题、决议和待办事项，标注后续跟进人。', 55_073, 267),
    community('records', '工程观测记录整理', '数据分析', '检查现场记录的时间顺序和测点编号。', 32_870, 156,
              author='海洋观测组', local=published),
    community('records', '现场勘测记录整理', '数据分析', '把分散的勘测记录汇总成表格。', 16_414, 87,
              author='勘测实验室', local=published),
    community('archive', '大型海洋工程结构物全生命周期运行监测资料归档与质量复核', '文档处理',
              '按海域、平台和设备分类归档原始资料，逐条核对移交清单。', 9013, 41, version=''),
]
previews, additions, unexpected, errors, hub_queries = [], [], [], [], []
icon_reads = []
preview_conflict = False
library = []
digest = 'ab2592f6' * 8


def handle(route, admin):
    request = route.request
    parts = urlsplit(request.url)
    if (parts.scheme, parts.netloc) != (base.scheme, base.netloc):
        return route.abort()
    if not parts.path.startswith('/api/'):
        return route.continue_()
    path = parts.path.removeprefix('/api/v1')
    if path == '/auth/me':
        return route.fulfill(json={
            'id': 'user', 'membership_id': 'member', 'username': 'fixture',
            'display_name': '工作台管理员' if admin else '项目成员', 'is_system_admin': admin,
            'org': {'id': 'org', 'name': '海工项目组'},
            'permissions': ['chat:use', 'agents:use', 'skills:use', 'files:read', 'files:write']
                           + (['agents:manage', 'skills:manage'] if admin else []),
        })
    if path == '/skills/market/skillhub/fullstack/preview' and request.method == 'POST' and admin:
        previews.append(request.post_data_json)
        return route.fulfill(json={
            'package': {'name': hub[0]['name'], 'version': '1.2.4', 'namespace': 'fullstack', 'sha256': digest,
                        'kind': 'skill', 'file_count': 12, 'archive_bytes': 15780, 'conflict': preview_conflict},
            'skills': [hub[0]], 'agents': [], 'warnings': [], 'blockers': [], 'installation_blocker': None,
            'supported': True,
        })
    if path == '/capability-library/skills/manuscript-plan' and request.method == 'POST':
        additions.append(path)
        item = {'kind': 'skills', 'definition_id': 'manuscript-plan', 'added_version': 4, 'created_at': ns['NOW']}
        library.append(item)
        return route.fulfill(json=item)
    if request.method != 'GET' and path != '/auth/refresh':
        unexpected.append((request.method, path))
        return route.fulfill(status=405, json={'error': {'message': '验收仅允许模拟预览和个人添加'}})
    if path == '/capability-library':
        return route.fulfill(json={'items': library if admin else []})
    if path == '/skills/market/recommended':
        return route.fulfill(json={'items': skills})
    if path == '/skills/market/suites':
        return route.fulfill(json={'items': suites})
    if path == '/skills/market/skillhub/categories':
        return route.fulfill(json={'items': [{'key': '开发工具', 'name': '开发工具'}]})
    if path == '/skills/market/skillhub':
        hub_queries.append(parts.query)
        return route.fulfill(json={'items': hub, 'total': len(hub)})
    if path.startswith('/skills/market/skillhub/'):
        # 重复 slug 始终返回第一位发布者的数据，另一位的卡片须明确阻断操作。
        return route.fulfill(json=next(item for item in hub if path.endswith('/' + item['slug'])))
    if path.startswith('/skills/') and path.endswith('/icon'):
        skill_id = path.split('/')[2]
        assert skill_id in ('equipment-outline', 'multi-search')
        assert parts.query == 'release_id=' + skill_id + '-v2'
        assert request.headers.get('authorization')
        icon_reads.append(skill_id)
        if skill_id == 'multi-search':
            return route.fulfill(status=404, json={'error': {'message': '该版本已不可用'}})
        png = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
        return route.fulfill(content_type='image/png', body=png)
    if path.startswith('/skills/'):
        skill = next(item for item in skills if path == '/skills/' + item['id'])
        return route.fulfill(json={**skill, 'examples': examples if skill['id'] == 'equipment-outline' else []})
    ns['handle'](route)


def open_market(browser, admin):
    page = browser.new_page(viewport={'width': 1640, 'height': 970}, service_workers='block', reduced_motion='reduce')
    page.set_default_timeout(8000)
    page.on('pageerror', lambda exc: errors.append(str(exc)))
    page.route('**/*', lambda route: handle(route, admin))
    page.goto(url)
    expect(button(page, '查看文稿提纲规划技能')).to_be_visible()
    return page


def button(scope, name):
    return scope.get_by_role('button', name=name, exact=True)


def detail(page, label, name):
    button(page, label).click()
    dialog = page.get_by_role('dialog', name=name, exact=True)
    expect(dialog).to_be_visible()
    return dialog


def close(page, dialog):
    page.keyboard.press('Escape')
    expect(dialog).to_have_count(0)


def check_layout(page):
    assert page.evaluate('''() => {
        const all = document.querySelectorAll('article.capability-skills, .skill-detail-body, [role=dialog], .capability-grid')
        return document.documentElement.scrollWidth <= innerWidth + 1 && [...all].every(el => {
            const r = el.getBoundingClientRect()
            return !r.width || (r.left >= -1 && r.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1)
        })
    }'''), '卡片或详情横向溢出'


def snapshot(page, name):
    page.mouse.move(2, 2)
    page.evaluate('document.fonts.ready.then(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))')
    if output:
        page.screenshot(path=Path(output) / (name + '.png'), animations='disabled')
    check_layout(page)


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = open_market(browser, True)
    snapshot(page, 'recommended')
    card_icon = button(page, '查看设备报告提纲技能').locator('.skill-icon img')
    expect(card_icon).to_be_visible()
    expect(card_icon).to_have_js_property('naturalWidth', 1)
    expect(button(page, '查看多引擎搜索技能').locator('.skill-icon svg')).to_be_visible()
    assert 'multi-search' in icon_reads
    dialog = detail(page, '查看设备报告提纲技能', '设备报告提纲')
    expect(dialog.locator('.skill-icon img')).to_have_js_property('naturalWidth', 1)
    expect(button(dialog, examples[0])).to_be_visible()
    for value in ('发布 v2', '导入实现包', '源包 1.4.0'):
        expect(dialog.get_by_text(value, exact=True)).to_be_visible()
    expect(button(dialog, '在对话中使用')).to_be_enabled()
    snapshot(page, 'local-detail')
    page.set_viewport_size({'width': 320, 'height': 450})
    expect(button(dialog, '关闭技能详情')).to_be_in_viewport()
    assert dialog.locator('.skill-detail-body').evaluate('el => el.scrollHeight > el.clientHeight')
    check_layout(page)
    page.set_viewport_size({'width': 1640, 'height': 970})
    close(page, dialog)
    dialog = detail(page, '精选 文稿提纲规划', '文稿提纲规划')
    expect(button(dialog, '添加到个人列表')).to_be_visible()
    close(page, dialog)
    button(page, '换一批').click()
    expect(button(page, '精选 正文起草')).to_be_visible()

    search = page.get_by_role('textbox', name='搜索 技能', exact=True)
    search.fill('文稿审校')
    expect(button(page, '查看正文起草技能')).to_have_count(0)
    page.wait_for_timeout(350)  # 超过社区查询的 250ms 防抖周期。
    assert not hub_queries
    search.fill('')
    button(page, 'SkillHub').click()
    name = hub[0]['name']
    card = button(page, '查看 ' + name)
    expect(card).to_contain_text('1270.82万')
    expect(card).to_contain_text('247')
    expect(card).to_contain_text('v1.2.4')
    expect(button(page, '查看 多引擎搜索')).to_contain_text('来源 v3.0.4')
    expect(button(page, '查看 专业文档翻译')).to_have_accessible_description(re.compile('需要 API Key'))
    teaser = card.locator('.skill-card-description')
    expect(teaser).to_contain_text('面向复杂真实项目')
    expect(teaser).not_to_contain_text(name)
    assert teaser.evaluate('el => el.clientHeight <= 2 * parseFloat(getComputedStyle(el).lineHeight) + 1')
    assert card.locator('[title*="12,708,244"], [aria-label*="12,708,244"]').count() > 0
    snapshot(page, 'hub-list')
    dialog = detail(page, '查看 ' + name, name)
    expect(button(dialog, '预览归档')).to_be_enabled()
    expect(dialog.get_by_role('link', name='在 SkillHub 查看')).to_have_attribute('href', 'https://www.skillhub.cn/skills/fullstack')
    for value in ('v1.2.4', '1270.82万', '247', '市场版本', '下载量', '收藏量'):
        expect(dialog).to_contain_text(value)
    expect(dialog).not_to_contain_text('New version')
    expand = dialog.get_by_role('button', name=re.compile('^展开'))
    collapse = dialog.get_by_role('button', name=re.compile('^收起'))
    summary = dialog.locator('.skill-summary p')
    expect(expand).to_have_attribute('aria-expanded', 'false')
    assert summary.evaluate('el => el.scrollHeight > el.clientHeight')
    snapshot(page, 'hub-detail')
    expand.click()
    expect(collapse).to_have_attribute('aria-expanded', 'true')
    expect(summary).to_have_text(description)
    assert summary.evaluate('el => el.scrollHeight <= el.clientHeight + 1')
    collapse.click()
    expect(expand).to_have_attribute('aria-expanded', 'false')
    page.set_viewport_size({'width': 375, 'height': 812})
    snapshot(page, 'mobile-detail')
    page.set_viewport_size({'width': 320, 'height': 450})
    expand.click()
    body = dialog.locator('.skill-detail-body')
    expect(collapse).to_be_visible()
    expect(dialog.locator('.skill-detail-close')).to_be_in_viewport()
    assert body.evaluate('el => el.scrollHeight > el.clientHeight')
    check_layout(page)
    collapse.click()
    button(dialog, '预览归档').click()
    expect(dialog).to_contain_text(digest)
    expect(button(dialog, '发布并添加')).to_be_visible()
    expect(button(dialog, '仅导入草稿')).to_be_visible()
    check_layout(page)
    button(dialog, '返回技能详情').click()
    preview_conflict = True
    button(dialog, '预览归档').click()
    expect(dialog).to_contain_text('内容不同')
    expect(button(dialog, '发布并添加')).to_have_count(0)
    expect(button(dialog, '确认导入草稿')).to_have_count(0)
    close(page, dialog)
    check_layout(page)
    page.set_viewport_size({'width': 1640, 'height': 970})

    dialog = detail(page, '查看 Excel 表格助手', 'Excel 表格助手')
    expect(dialog).to_contain_text(hub[3]['changelog'])
    expect(dialog.get_by_role('button', name=re.compile('^展开'))).to_have_count(0)
    close(page, dialog)
    dialog = detail(page, '查看 多引擎搜索', '多引擎搜索')
    expect(button(dialog, '添加到个人列表')).to_be_visible()
    for value in ('3.0.5', '3.0.4', 'v2', '待发布'):
        expect(dialog).to_contain_text(value)
    close(page, dialog)
    dialog = detail(page, '查看 科研数据可视化', '科研数据可视化')
    expect(button(dialog, '前往技能管理')).to_be_visible()
    expect(dialog).to_contain_text('待发布')
    expect(button(dialog, '添加到个人列表')).to_have_count(0)
    close(page, dialog)
    for item in hub[-3:-1]:
        duplicate = page.locator('article.capability-skills').filter(has=button(page, '查看 ' + item['name']))
        expect(duplicate).to_contain_text(item['author'])
        expect(duplicate).not_to_contain_text('组织已发布')
    dialog = detail(page, '查看 现场勘测记录整理', '现场勘测记录整理')
    expect(dialog.get_by_role('alert')).to_contain_text('发布者')
    expect(dialog.get_by_role('button', name=re.compile('预览|添加|管理'))).to_have_count(0)
    close(page, dialog)
    dialog = detail(page, '查看 ' + hub[-1]['name'], hub[-1]['name'])
    expect(dialog.get_by_role('link', name='在 SkillHub 查看')).to_be_visible()
    expect(button(dialog, '预览归档')).to_have_count(0)
    page.set_viewport_size({'width': 320, 'height': 500})
    check_layout(page)
    close(page, dialog)
    page.set_viewport_size({'width': 1640, 'height': 970})

    button(page, '套件').click()
    dialog = detail(page, '查看套件 文稿工作套件', '文稿工作套件')
    expect(button(dialog, '添加套件')).to_be_visible()
    expect(button(dialog, '文稿提纲规划')).to_be_visible()
    snapshot(page, 'suite')
    button(dialog, '文稿提纲规划').click()
    dialog = page.get_by_role('dialog', name='文稿提纲规划', exact=True)
    expect(button(dialog, '在对话中使用')).to_be_visible()
    close(page, dialog)
    button(page, '推荐').click()
    local_card = button(page, '查看文稿提纲规划技能')
    tile = page.locator('article.capability-skills').filter(has=local_card)
    expect(tile.get_by_role('button')).to_have_count(2)
    button(tile, '添加 文稿提纲规划').click()
    expect(tile).to_contain_text('已添加')
    expect(local_card).to_have_accessible_description(re.compile('已添加'))
    expect(page.get_by_role('dialog')).to_have_count(0)
    local_card.press('Space')
    dialog = page.get_by_role('dialog', name='文稿提纲规划', exact=True)
    expect(button(dialog, '从个人列表移除')).to_be_visible()
    close(page, dialog)
    page.get_by_role('button', name=re.compile('^已添加技能')).click()
    dialog = detail(page, '查看套件 已不可用的套件', '已不可用的套件')
    expect(button(dialog, '移除套件')).to_be_visible()
    expect(dialog).to_contain_text('套件成员已下架')
    expect(dialog.get_by_role('button', name=re.compile('启用套件|停用套件|添加套件'))).to_have_count(0)
    expect(dialog.locator('.skill-suite-members')).to_have_count(0)
    page.set_viewport_size({'width': 320, 'height': 500})
    check_layout(page)
    page.close()

    member = open_market(browser, False)
    button(member, 'SkillHub').click()
    dialog = detail(member, '查看 ' + name, name)
    expect(dialog.get_by_role('link', name='在 SkillHub 查看')).to_be_visible()
    expect(dialog).to_contain_text('管理员')
    expect(dialog.get_by_role('button', name=re.compile('预览|导入|发布并添加|管理'))).to_have_count(0)
    assert previews == [{'version': '1.2.4'}] * 2
    assert additions == ['/capability-library/skills/manuscript-plan']
    assert not ns['STARTS'] and not ns['CREATES'] and not ns['IMPORTS']
    assert not errors and not unexpected, (errors, unexpected)
    browser.close()
    print('PASS: local and featured cards, SkillHub states, isolated preview, suites and 320px details.')
