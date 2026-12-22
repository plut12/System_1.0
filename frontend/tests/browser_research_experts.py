"""Exercise the research expert wizard against in-memory API replies and the bundled role definitions."""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright


def verify(base_url):
    template = Path(__file__).resolve().parents[2] / 'backend/app/modules/agents/research_experts.json'
    catalog = json.loads(template.read_text(encoding='utf8'))
    builtins = {'manuscript-plan': '文稿提纲规划', 'manuscript-draft': '文稿正文起草', 'manuscript-review': '文稿审校修订'}
    skills = [dict(key=k, name=v) for k, v in builtins.items()] + catalog['skills'] + [
        dict(key='technical-report-evidence-review', name='技术报告证据核对')]
    ids = {a['definition']['key']: str(uuid4()) for a in catalog['agents']}
    statuses = dict.fromkeys(builtins, 'builtin')
    writes, errors, unexpected = [], [], []
    stale = True

    def preview(scope):
        roles = [a for a in catalog['agents'] if scope == 'all' or a['code'] in ('R04', 'R12')]
        used = {k for a in roles for k in a['skills']}

        def entry(item):
            return dict(key=item['key'], name=item['name'], description=item.get('description', ''),
                        instructions=item.get('instructions', ''), status=statuses.get(item['key'], 'missing'))

        agents = []
        for role in roles:
            d = role['definition']
            agents.append(dict(entry(d), code=role['code'], id=ids[d['key']] if d['key'] in statuses else None,
                               tags=d['tags'], examples=d['examples'], subtitle=d['subtitle'],
                               skills=role['skills'], tool_keys=role['tool_keys']))
        linked = [entry(s) for s in skills if s['key'] in used]
        states = {s['status'] for s in agents + linked}
        digest = hashlib.sha256(json.dumps([scope, statuses, stale]).encode()).hexdigest()
        return dict(scope=scope, version=catalog['version'], organization='测试组织', digest=digest,
                    can_create='missing' in states, can_publish='missing' not in states and 'draft' in states,
                    agents=agents, skills=linked, issues=[], blocks=catalog['blocks'])

    def route_request(route):
        nonlocal stale
        request = route.request
        if not request.url.startswith(base_url + '/'):
            return route.abort()
        url = urlsplit(request.url)
        if not url.path.startswith('/api/') and request.method == 'GET':
            return route.continue_()
        path = url.path.removeprefix('/api/v1')
        if path == '/auth/refresh':
            data = dict(access_token=uuid4().hex)
        elif path == '/auth/me':
            data = dict(id='test', membership_id='test', display_name='QA', username='test', authz_version=1,
                        org=dict(id='test', name='测试组织'), is_system_admin=True,
                        permissions=['agents:manage', 'skills:manage', 'agents:use'])
        elif path in ('/admin/agents', '/admin/skills', '/agents/executors') and request.method == 'GET':
            data = dict(items=[], total=0, page=1, page_size=20)
        elif path == '/admin/research-experts/preview' and request.method == 'GET':
            data = preview(parse_qs(url.query)['scope'][0])
        elif path in ('/admin/research-experts/drafts', '/admin/research-experts/publish'):
            scope = request.post_data_json['scope']
            current = preview(scope)
            assert request.method == 'POST' and request.post_data_json == dict(scope=scope, expected_digest=current['digest'])
            writes.append((scope, path.rsplit('/', 1)[1]))
            if path.endswith('publish') and stale:
                stale = False
                return route.fulfill(status=409, json={'error': {'message': '请重新预览'}})
            before, after = ('missing', 'draft') if path.endswith('drafts') else ('draft', 'published')
            statuses.update({s['key']: after for s in current['agents'] + current['skills'] if s['status'] == before})
            data = preview(scope)
        elif path == '/admin/catalog-layouts/agents' and request.method == 'GET':
            layout = dict(blocks=[], mode='custom')
            candidates = [dict(id=a['id'], name=a['name'], type='agent', surface='experts', tags=[],
                               category='科研', stage='', description='') for a in preview('all')['agents']]
            data = dict(version=0, base_revision_id=None, draft_version=0, draft=layout, current=layout,
                        has_draft=False, groups=[], candidates=candidates, issues=[])
        elif path == '/admin/catalog-layouts/agents/preview' and request.method == 'POST':
            data = dict(preview=dict(version=0, custom=True, blocks=request.post_data_json['layout']['blocks']),
                        issues=[], expected_digest='e' * 64)
        else:
            unexpected.append((request.method, path))
            return route.abort()
        route.fulfill(json=data)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(reduced_motion='reduce', service_workers='block')
        page.route('**/*', route_request)
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(base_url + '/admin/agents-skills')

        def button(name):
            return page.get_by_role('button', name=name, exact=True)

        button('Skill').click()
        expect(button('科研专家')).to_have_count(0)
        button('智能体').click()
        button('科研专家').click()
        panel = page.get_by_label('科研专家配置预览')
        review = page.get_by_label('科研专家发布范围')
        expect(panel.get_by_role('article')).to_have_count(2)
        expect(panel).to_contain_text('任务书撰写专家')
        expect(panel).to_contain_text('证据审校与一致性检查专家')
        page.set_viewport_size(dict(width=375, height=780))
        panel.locator('article summary').first.click()
        expect(panel.locator('article pre').first).to_be_visible()
        assert panel.evaluate('el => el.scrollWidth <= el.clientWidth') and not writes
        button('创建隐藏草稿').click()
        button('核对发布范围').click()
        expect(review).to_contain_text('测试组织')
        expect(review).to_contain_text('技术报告证据核对')
        expect(review).not_to_contain_text('文稿提纲规划')
        assert review.evaluate('el => el.scrollWidth <= el.clientWidth')
        button('返回预览').click()
        assert writes == [('pilot', 'drafts')]
        button('核对发布范围').click()
        button('确认发布 8 项').click()
        expect(panel).to_contain_text('预览已失效')
        expect(button('确认发布 8 项')).to_have_count(0)
        button('刷新预览').click()
        button('核对发布范围').click()
        button('确认发布 8 项').click()
        expect(panel).to_contain_text('试用通过后')
        page.set_viewport_size(dict(width=1280, height=800))
        button('全部五位').click()
        button('创建隐藏草稿').click()
        button('核对发布范围').click()
        expect(review).not_to_contain_text('任务书撰写专家')
        expect(review).not_to_contain_text('材料清点与依据摘录')
        expect(review).to_contain_text('开题报告撰写专家')
        button('确认发布 10 项').click()
        page.get_by_role('link', name='前往分类与板块，加入科研场景').click()
        button('新建横向分类').first.click()
        page.get_by_placeholder('请输入板块名称').fill('未保存的原分类')
        button('加入科研场景').click()
        expect(page.locator('.cle-pick')).to_have_count(5)
        expect(button('未保存的原分类')).to_be_visible()
        expect(page.get_by_text('修改未保存', exact=True)).to_be_visible()
        button('加入科研场景').click()
        expect(page.get_by_text('当前布局已包含这些科研场景')).to_be_visible()
        expect(page.locator('.cle-pick')).to_have_count(5)
        assert writes == [('pilot', 'drafts'), ('pilot', 'publish'), ('pilot', 'publish'),
                          ('all', 'drafts'), ('all', 'publish')]
        assert not errors and not unexpected, (errors, unexpected)
        browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    verify(parser.parse_args().base_url.rstrip('/'))
    print('PASS research expert scopes, preview expiry, explicit confirmation and unsaved layout changes')
