"""One representative invocation plan for every WorkBuddy-compatible skill entry."""

import json

import pytest

from app.integrations import lark_catalog, lark_guidance, lark_runtime, lark_tools
from app.modules.agents.planning_runtime import compact_feishu

SAMPLES = {
    'approval': 'approval tasks query',
    'apps': 'apps +list',
    'attendance': 'attendance user_tasks query',
    'base': 'base +record-list',
    'calendar': 'calendar +agenda',
    'contact': 'contact +search-user',
    'doc': 'docs +fetch',
    'drive': 'drive +search',
    'event': 'event list',
    'im': 'im +messages-search',
    'mail': 'mail +messages',
    'markdown': 'markdown +fetch',
    'meeting': 'vc +detail',
    'minutes': 'minutes +detail',
    'note': 'note +detail',
    'okr': 'okr +cycle-list',
    'openapi-explorer': 'schema calendar.events.get',
    'shared': 'calendar +agenda',
    'sheets': 'sheets +cells-get',
    'skill-maker': 'schema calendar.events.create',
    'slides': 'slides +xml-get',
    'task': 'task +get-my-tasks',
    'vc': 'vc +search',
    'vc-agent': 'vc +detail',
    'whiteboard': 'whiteboard +update',
    'wiki': 'wiki +space-list',
    'workflow-meeting-summary': 'note +detail',
    'workflow-standup-report': 'task +get-my-tasks',
}


@pytest.mark.parametrize('suffix', sorted(SAMPLES))
def test_skill_command_shape(suffix):
    keys = {'lark-' + k for k in SAMPLES}
    assert keys == {s['key'] for s in lark_catalog.skills()}
    key = 'lark-' + suffix
    assert lark_tools.reference(key, 'SKILL.md', 0)['content']
    heads = lark_tools.business_heads(key, keys)
    domains = lark_tools.scope(key, keys)
    effective = lark_guidance.reference(key, 'SKILL.md', 0, domains, heads)
    assert effective['content'] and 'lark-cli auth login' not in effective['content']
    if effective['next_offset']:
        page = lark_guidance.reference(key, 'SKILL.md', effective['next_offset'], domains, heads)
        assert page['total_characters'] == effective['total_characters'] and page['offset'] == len(effective['content'])
    argv = SAMPLES[suffix].split()
    risk, args = lark_tools.command(argv, lark_tools.scope(key, keys), explorer=key in lark_tools.META)
    if risk != 'schema':
        assert SAMPLES[suffix] in heads
        assert lark_guidance.resolve('lark-shared', keys, args) in keys
        assert lark_tools.permits(key if suffix != 'shared' else 'lark-calendar', args)
        assert args[-2:] == ['--as', 'user']
    checked, _ = lark_runtime._business_args(args)
    assert checked[:2] == argv[:2]


def test_workflow_is_not_blanket_write_permission():
    scope = lark_tools.business_heads('lark-shared', {'lark-shared', 'lark-workflow-standup-report'})
    assert set(lark_tools.help_index('calendar', heads=scope)) == {'calendar +agenda'}
    manual = lark_guidance.reference('lark-calendar', 'SKILL.md', 0, {'calendar'}, scope)
    assert 'lark-cli calendar +delete' not in manual['content']
    assert not lark_tools.permits('lark-workflow-standup-report', ['calendar', '+delete'])
    assert not lark_tools.permits('lark-workflow-meeting-summary', ['drive', '+move'])
    assert not lark_tools.permits('lark-vc', ['note', '+detail'])
    assert lark_tools.permits('lark-workflow-meeting-summary', ['docs', '+create'])


def test_compact_manual_before_business_result():
    request = {
        'connector': {
            'service': 'feishu',
            'manual': lark_tools.reference('lark-sheets', 'SKILL.md', 0),
            'shared': lark_catalog.read('lark-shared'),
        }
    }
    result = {'content': 'calendar_id' + 'a' * 2000}
    observed = [{'name': 'lark_cli', 'result': json.dumps(result)}]
    for _ in range(2):
        assert compact_feishu(request, observed)
        assert json.loads(observed[0]['result']) == result
    assert request['connector']['manual']['next_offset'] == 1200
    assert compact_feishu(request, observed)
    assert json.loads(observed[0]['result'])['truncated'] is True
    assert 'calendar_id' in observed[0]['result']
    assert not compact_feishu(request, observed)
