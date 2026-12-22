"""用本机前端和内存接口验证成员端的六种分类入口，不依赖业务数据或外部 SkillHub。"""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


fixture = Path(__file__).with_name('browser_skill_cards.py')
market = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('\nwith sync_playwright() as playwright:')[0], market)
base = market['ns']['BASE'].rstrip('/')
assert urlsplit(base).hostname in ('127.0.0.1', 'localhost', '::1')
button = market['button']
agent = market['ns']['AGENT']
experts = [agent, dict(agent, id='b', key='b', name='项目管理专家'), dict(agent, id='t', key='t', name='项目评审团', expert_type='team')]
calls, failures = [], []
stale_topic = False


def block(key, surface, title, *ids, kind='category', limit=2, **options):
    return {'id': key, 'surface': surface, 'title': title, 'kind': kind, 'scope': 'both', 'limit': limit,
            'description': '', 'cover': 'teal', 'source_key': '', **options,
            'items': [{'id': item, 'pinned': i == 1, 'note': '重点推荐' if i == 1 else ''}
                      for i, item in enumerate(ids)]}


layouts = {
    'agents': [
        block('project', 'experts', '项目申报', 'missing', 'b', 't'),
        block('stale', 'experts', '无权查看', 'missing'),
        block('scene', 'experts', '专家场景', 't', agent['id'], kind='scene', limit=1),
        *[block(f'g{i}', 'experts', f'文稿分类{i}', agent['id']) for i in range(10)],
    ],
    'skills': [
        block('write', 'recommended', '项目写作', 'manuscript-plan', 'manuscript-review'),
        block('featured', 'recommended', '精选文稿', 'manuscript-plan', 'manuscript-review', kind='feature', limit=1),
        block('suite', 'suites', '设备检测', 'package-retired', 'package-equipment'),
        block('source', 'hub', '开发工具精选', kind='source', source_key='development'),
        block('topic', 'hub', '文献专题', 'papers'),
    ],
    'tools': [
        block('apps', 'apps', '研发协作', 'github', 'missing'),
        block('quick', 'tools', '数据整理', 'csv'),
        block('tools', 'tools', '常用工具', 'read', kind='feature'),
    ],
}


def handle(route, admin):
    url = urlsplit(route.request.url)
    if url.netloc != urlsplit(base).netloc:
        return route.abort()
    path = url.path.removeprefix('/api/v1')
    if path == '/agents/catalog':
        return route.fulfill(json={'items': experts})
    if path == '/catalog-layouts/skills/hub/topic':
        calls.append(parse_qs(url.query))
        if stale_topic:
            return route.fulfill(status=404, json={'error': {'code': 'LAYOUT_NOT_FOUND', 'message': '专题已下架'}})
        return route.fulfill(json={'items': [market['hub'][1]], 'total': 1, 'unavailable': ['retired']})
    if path.startswith('/catalog-layouts/'):
        return route.fulfill(json={'version': 2, 'custom': True, 'blocks': layouts[path.split('/')[-1]]})
    if path == '/skills/market/skillhub':
        calls.append(parse_qs(url.query))
        return route.fulfill(json={'items': market['hub'][:1], 'total': 1})
    if path == '/tools':
        return route.fulfill(json=[{'key': key, 'name': name, 'available': True, 'direct_available': True,
                                   'direct_supported': True, 'description': name, 'output_formats': []}
                                  for key, name in [('csv_statistics', 'CSV 统计'), ('read_file', '资料读取')]])
    if path == '/integrations/catalog':
        templates = [{'id': key, 'name': name, 'description': name, 'category': '办公', 'availability': 'pending',
                      'examples': [], 'setup': '请管理员配置。'} for key, name in [('github', 'GitHub'), ('docs', '文档')]]
        return route.fulfill(json={'templates': templates, 'items': [], 'devices': []})
    if path == '/capability-library':
        return route.fulfill(json={'items': [{'kind': 'agents', 'definition_id': agent['id']}]})
    return market['handle'](route, admin)


def visit(browser, admin, path):
    page = browser.new_page(viewport={'width': 1320, 'height': 920}, reduced_motion='reduce', service_workers='block')
    page.set_default_timeout(8000)
    page.on('pageerror', lambda error: failures.append(str(error)))
    page.route('**/*', lambda route: handle(route, admin))
    page.goto(base + '/agents' + path)
    return page


with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    page = visit(browser, True, '')
    expect(button(page, '项目申报')).to_have_text('项目申报1')
    expect(button(page, '无权查看')).to_have_count(0)
    button(page, '项目申报').click()
    expect(page.locator('.capability-grid strong')).to_have_text(['项目管理专家'])
    edit = page.get_by_role('link', name='编辑分类')
    assert parse_qs(urlsplit(edit.get_attribute('href')).query) == {
        'module': ['agents'], 'surface': ['experts'], 'block': ['project']}
    button(page, '查看全部').click()
    button(page, '项目评审团').click()
    expect(page.get_by_role('dialog', name='项目评审团')).to_be_visible()
    page.keyboard.press('Escape')
    search = page.get_by_role('textbox', name='搜索 Agent', exact=True)
    search.fill('论文写作')
    expect(page.get_by_text('专家场景')).to_have_count(0)
    button(page, '在全部中搜索').click()
    expect(page.locator('.capability-grid strong')).to_have_text(['论文写作专家'])
    expect(search).to_have_value('论文写作')
    search.fill('')
    button(page, '专家团').click()
    expect(button(page, '全部')).to_have_attribute('aria-pressed', 'true')
    button(page, '项目申报').click()
    expect(page.locator('.capability-grid strong')).to_have_text(['项目评审团'])
    page.wait_for_url('**/agents?block=project&type=team')
    page.reload()
    expect(button(page, '项目申报')).to_have_attribute('aria-pressed', 'true')
    expect(button(page, '专家团')).to_have_attribute('aria-pressed', 'true')
    button(page, '专家').click()
    page.set_viewport_size({'width': 375, 'height': 750})
    button(page, '项目申报').press('End')
    expect(button(page, '文稿分类9')).to_be_in_viewport()
    expect(button(page, '文稿分类9')).to_have_attribute('aria-pressed', 'true')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.locator('.capability-header-actions').get_by_role('button', name='我的专家').click()
    expect(button(page, '项目申报')).to_have_count(0)
    expect(page.locator('.capability-grid strong')).to_have_text(['论文写作专家'])
    page.close()

    page = visit(browser, False, '?tab=skills')
    button(page, '项目写作').click()
    expect(page.get_by_role('link', name='编辑分类')).to_have_count(0)
    cards = page.locator('.capability-grid:visible strong')
    expect(cards).to_have_text(['文稿审校修订', '文稿提纲规划'])
    expect(page.locator('.capability-grid .catalog-recommendation')).to_have_text('重点推荐')
    page.get_by_label('目录排序').select_option('uses')
    expect(cards).to_have_text(['文稿提纲规划', '文稿审校修订'])
    page.get_by_label('目录排序').select_option('recommended')
    expect(cards).to_have_text(['文稿审校修订', '文稿提纲规划'])
    button(page, '换一批').click()
    expect(page.locator('.highlights strong')).to_have_text('文稿提纲规划')
    button(page, '套件').click()
    button(page, '设备检测').click()
    expect(cards).to_have_text(['海工巡检与试验'])
    assert not calls
    button(page, 'SkillHub').click()
    with page.expect_response(lambda response: 'category=development' in response.url):
        button(page, '开发工具精选').click()
    expect(cards).to_have_text(['编程大神.Skill'])
    assert calls[-1]['category'] == ['development']
    button(page, '文献专题').click()
    expect(cards).to_have_text(['学术论文写作'])
    expect(page.get_by_text('专题中有', exact=False)).to_contain_text('retired')
    assert calls[-1]['limit'] == ['24']
    with page.expect_response(lambda response: '/hub/topic?' in response.url and 'q' in parse_qs(urlsplit(response.url).query)):
        page.get_by_role('textbox', name='搜索 技能', exact=True).fill('写作')
    assert calls[-1]['q'] == ['写作']
    stale_topic = True
    layouts['skills'] = [item for item in layouts['skills'] if item['id'] != 'topic']
    page.get_by_label('SkillHub 排序').select_option('downloads')
    expect(button(page, '文献专题')).to_have_count(0)
    expect(button(page, '全部')).to_have_attribute('aria-pressed', 'true')
    button(page, '推荐').click()
    expect(button(page, '全部')).to_have_attribute('aria-pressed', 'true')
    page.close()

    page = visit(browser, True, '?tab=tools')
    button(page, '研发协作').click()
    expect(page.locator('.connector-grid strong')).to_have_text(['GitHub'])
    button(page, '数据整理').click()
    expect(page.locator('.shortcut-grid strong')).to_have_text(['统计 CSV'])
    expect(page.locator('.connector-grid strong')).to_have_text(['GitHub', '文档'])
    page.locator('.highlights').get_by_role('button', name='读文件').click()
    expect(page.get_by_role('dialog')).to_contain_text('资料读取')
    page.keyboard.press('Escape')
    page.get_by_role('button', name='我的连接').click()
    expect(button(page, '数据整理')).to_have_count(0)
    expect(page.get_by_role('link', name='编辑分类')).to_have_count(0)
    browser.close()
    assert not failures and not market['unexpected'], (failures, market['unexpected'])
    print('member catalog layouts verified')
