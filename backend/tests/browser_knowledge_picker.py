"""真实Vue交互与受控API：知识库多选、批量提交、失败和会话隔离，无模型调用。"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'knowledge-picker'
artifacts.mkdir(parents=True, exist_ok=True)
report = {'mode': 'real_vue_controlled_api', 'result': 'running', 'checks': []}
model = {'id': 'model', 'name': '项目问答', 'model_name': 'fixture', 'provider': 'api', 'is_default': True, 'is_available': True}
now = '2026-10-27T02:00:00Z'
catalog = [
    {'id': 'rag', 'name': 'RAG', 'visibility': 'private', 'ready_count': 36},
    {'id': 'marine', 'name': '海工', 'visibility': 'private', 'ready_count': 10},
    {'id': 'standard', 'name': '项目规范', 'visibility': 'organization', 'ready_count': 12},
    *[{'id': f'kb-{i:02}', 'name': f'资料库 {i:02}', 'visibility': 'organization', 'ready_count': i} for i in range(1, 21)],
]
chats = {
    'a': {'id': 'a', 'title': '会话 A', 'model_config_id': 'model', 'selected_model': model, 'selected_skill': None,
          'agent_key': None, 'chat_mode': 'ask', 'knowledge_base_ids': ['rag'], 'created_at': now, 'updated_at': now},
    'b': {'id': 'b', 'title': '会话 B', 'model_config_id': 'model', 'selected_model': model, 'selected_skill': None,
          'agent_key': None, 'chat_mode': 'ask', 'knowledge_base_ids': ['marine'], 'created_at': now, 'updated_at': now},
}
state = {'fail': '', 'hold': False, 'options_fail': False}
saves, pending, unexpected, errors, model_calls = [], [], [], [], []


# 构造知识库选择器依赖的模型、技能及其他会话选项。
def options():
    return {'models': [model], 'skills': [{'id': 'skill', 'key': 'fixture-skill', 'name': '文稿规划',
            'description': '规划项目写作提纲', 'version': 1, 'stage': 'planning',
            'chat_available': True, 'chat_unavailable_reason': None}], 'knowledge': {'available': True, 'items': catalog},
            'max_attachments': 10, 'generation_available': True, 'chat_timeout_seconds': 300}


# 按路径和方法响应选择器请求，维护测试会话的知识库绑定。
def handle(route):
    path = urlsplit(route.request.url).path.removeprefix('/api/v1')
    method = route.request.method
    if path in ('/auth/refresh', '/auth/login'):
        result = {'access_token': 'knowledge-picker-fixture'}
    elif path == '/auth/me':
        result = {'id': 'user', 'membership_id': 'member', 'username': 'fixture', 'display_name': '项目成员',
                  'org': {'id': 'org', 'name': '海工项目组'}, 'is_system_admin': False, 'authz_version': 1,
                  'permissions': ['chat:use', 'rag:read', 'skills:use']}
    elif path == '/conversations/activity':
        result = {'items': []}
    elif path == '/conversations/options':
        if state['options_fail']:
            route.fulfill(status=503, json={'error': {'code': 'UNAVAILABLE', 'message': '目录暂不可用'}})
            return
        result = options()
    elif path == '/conversations':
        result = {'items': list(chats.values()), 'total': len(chats), 'page': 1, 'page_size': 30}
    elif path.endswith('/runs') or path == '/conversations/enhance-prompt':
        model_calls.append(path)
        route.fulfill(status=500, json={'error': {'code': 'NO_MODEL', 'message': '选择不应启动模型'}})
        return
    elif path.startswith('/conversations/'):
        identifier = path.split('/')[2]
        if path.endswith('/knowledge') and method == 'PATCH':
            ids = route.request.post_data_json['knowledge_base_ids']
            saves.append({'conversation': identifier, 'ids': ids})
            if state['fail']:
                failure = state['fail']
                state['fail'] = ''
                if failure == 'missing':
                    catalog[:] = [item for item in catalog if item['id'] != 'standard']
                route.fulfill(status=404 if failure == 'missing' else 503, json={'error': {
                    'code': 'KNOWLEDGE_NOT_FOUND' if failure == 'missing' else 'UNAVAILABLE',
                    'message': '部分知识库已删除或没有访问权限，请重新选择' if failure == 'missing' else '保存暂不可用，请重试'}})
                return
            assert len(ids) <= 20 and len(set(ids)) == len(ids)
            assert set(ids) <= {item['id'] for item in catalog}
            if state['hold']:
                pending.append((route, identifier, ids))
                return
            chats[identifier]['knowledge_base_ids'] = ids
            result = chats[identifier]
        elif path.endswith('/messages'):
            rows = [{'id': identifier + '-question', 'role': 'user', 'content': '项目资料问答', 'status': 'complete', 'created_at': now, 'attachments': []}]
            result = {'items': rows, 'total': len(rows), 'page': 1, 'page_size': 50}
        elif path.endswith('/memory'):
            result = {'status': 'ready', 'version': 1, 'summary_text': '', 'long_term_enabled': False, 'reset_at': None}
        else:
            result = chats[identifier]
    elif path == '/rag/options':
        result = {'embedding_models': [], 'rerank_models': [], 'max_files_per_request': 50, 'allowed_extensions': []}
    elif path == '/rag/knowledge-bases':
        result = {'items': catalog, 'total': len(catalog), 'page': 1, 'page_size': 20}
    elif path == '/capability-library':
        result = {'items': []}
    else:
        unexpected.append(path)
        route.fulfill(status=500, json={'error': {'code': 'UNEXPECTED', 'message': path}})
        return
    route.fulfill(json=result)


# 将已通过的知识库选择检查写入报告。
def check(name):
    report['checks'].append(name)


# 从添加资料菜单打开知识库选择器。
def open_picker(page):
    page.get_by_role('button', name='添加资料', exact=True).click()
    page.get_by_role('menuitem', name='使用知识库', exact=True).click()
    dialog = page.get_by_role('dialog', name='选择知识库', exact=True)
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role('textbox', name='搜索知识库名称')).to_be_enabled()
    expect(dialog.locator('.knowledge-picker-results')).to_have_attribute('aria-busy', 'false')
    return dialog


# 释放队首待处理请求，将当时提交的知识库标识写回对应会话。
def release_pending():
    route, identifier, ids = pending.pop(0)
    chats[identifier]['knowledge_base_ids'] = ids
    route.fulfill(json=chats[identifier])


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
    page.route('**/api/v1/**', handle)
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        page.goto('http://127.0.0.1:15173/chat/a')
        page.wait_for_load_state('networkidle')
        page.get_by_role('textbox', name='输入内容', exact=True).fill('保留这份问答草稿')
        page.get_by_role('button', name='添加资料', exact=True).click()
        skill_entry = page.get_by_role('menuitem', name='选择 Skill', exact=True)
        knowledge_entry = page.get_by_role('menuitem', name='使用知识库', exact=True)
        for _ in range(3):
            skill_entry.hover()
            expect(page.get_by_role('dialog', name='选择 Skill', exact=True)).to_be_visible()
            knowledge_entry.hover()
            expect(page.get_by_role('dialog', name='选择 Skill', exact=True)).not_to_be_visible()
            expect(page.locator('.composer-add-panel')).to_have_count(0)
            expect(knowledge_entry).to_be_visible()
            expect(page.get_by_role('dialog', name='选择知识库', exact=True)).not_to_be_visible()
        skill_entry.hover()
        expect(page.get_by_role('dialog', name='选择 Skill', exact=True)).to_be_visible()
        knowledge_entry.focus()
        expect(page.get_by_role('dialog', name='选择 Skill', exact=True)).not_to_be_visible()
        page.keyboard.press('ArrowRight')
        hover_dialog = page.get_by_role('dialog', name='选择知识库', exact=True)
        expect(hover_dialog).to_be_visible()
        hover_dialog.get_by_role('button', name='取消', exact=True).click()
        assert not saves
        check('skill_to_knowledge_hover_and_keyboard_focus_clear_stale_panel_without_opening_or_saving')
        dialog = open_picker(page)
        expect(dialog.get_by_role('checkbox', name='选择知识库 RAG', exact=True)).to_be_checked()
        dialog.get_by_role('checkbox', name='选择知识库 海工', exact=True).check()
        dialog.get_by_role('checkbox', name='选择知识库 项目规范', exact=True).check()
        assert not saves
        with page.expect_response(lambda response: response.url.endswith('/auth/me')):
            page.evaluate('window.dispatchEvent(new Event("focus"))')
        page.wait_for_load_state('networkidle')
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role('button', name='应用选择（3）', exact=True)).to_be_enabled()
        page.screenshot(path=str(artifacts / 'desktop-multiselect.png'), full_page=True)
        dialog.get_by_role('button', name='应用选择（3）', exact=True).click()
        expect(dialog).not_to_be_visible()
        assert saves == [{'conversation': 'a', 'ids': ['rag', 'marine', 'standard']}]
        expect(page.locator('.composer-skill-chip')).to_have_count(3)
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('保留这份问答草稿')
        check('continuous_multiselect_one_patch_and_preserved_chat_draft')
        check('unchanged_authorization_refresh_does_not_discard_selection')

        page.reload()
        page.wait_for_load_state('networkidle')
        dialog = open_picker(page)
        expect(dialog.get_by_role('button', name='应用选择（3）')).to_be_disabled()
        dialog.get_by_role('textbox', name='搜索知识库名称').fill('资料库 01')
        dialog.get_by_role('checkbox', name='全选当前结果', exact=True).click()
        expect(dialog.get_by_role('button', name='应用选择（4）')).to_be_enabled()
        dialog.get_by_role('checkbox', name='全选当前结果', exact=True).uncheck()
        expect(dialog.get_by_role('button', name='应用选择（3）')).to_be_disabled()
        dialog.get_by_role('textbox', name='搜索知识库名称').fill('海工')
        expect(dialog.get_by_role('checkbox', name='选择知识库 海工')).to_be_checked()
        page.keyboard.press('Escape')
        expect(dialog).not_to_be_visible()
        expect(page.get_by_role('button', name='添加资料', exact=True)).to_be_focused()
        assert len(saves) == 1
        check('refresh_search_filtered_bulk_actions_keep_hidden_selection_and_escape_focus')

        dialog = open_picker(page)
        dialog.get_by_role('button', name='清空全部').click()
        dialog.get_by_role('button', name='取消', exact=True).click()
        assert chats['a']['knowledge_base_ids'] == ['rag', 'marine', 'standard'] and len(saves) == 1
        dialog = open_picker(page)
        dialog.get_by_role('button', name='清空全部').click()
        page.mouse.click(10, 10)
        expect(dialog).not_to_be_visible()
        assert len(saves) == 1
        check('cancel_and_mask_close_discard_draft_without_save')

        state['options_fail'] = True
        page.get_by_role('button', name='添加资料', exact=True).click()
        page.get_by_role('menuitem', name='使用知识库', exact=True).click()
        expect(dialog.get_by_role('alert')).to_contain_text('目录暂不可用')
        expect(dialog.get_by_role('checkbox', name='全选当前结果', exact=True)).to_be_disabled()
        state['options_fail'] = False
        dialog.get_by_role('button', name='重新加载', exact=True).click()
        expect(dialog.get_by_role('checkbox', name='选择知识库 海工', exact=True)).to_be_checked()
        expect(dialog.get_by_role('button', name='应用选择（3）')).to_be_disabled()
        dialog.get_by_role('button', name='取消', exact=True).click()
        assert len(saves) == 1
        check('directory_error_disables_bulk_actions_and_retry_keeps_committed_selection')

        dialog = open_picker(page)
        dialog.get_by_role('button', name='清空全部').click()
        state['fail'] = 'transient'
        dialog.get_by_role('button', name='应用选择（0）').click()
        expect(dialog.get_by_role('alert')).to_contain_text('保存暂不可用')
        expect(dialog).to_be_visible()
        expect(page.locator('.composer-skill-chip')).to_have_count(3)
        dialog.get_by_role('button', name='应用选择（0）').click()
        expect(dialog).not_to_be_visible()
        expect(page.locator('.composer-skill-chip')).to_have_count(0)
        assert chats['a']['knowledge_base_ids'] == [] and len(saves) == 3
        check('failed_save_keeps_draft_and_committed_tags_then_retry_applies_zero')

        dialog = open_picker(page)
        dialog.get_by_role('checkbox', name='全选当前结果', exact=True).click()
        expect(dialog.get_by_role('alert')).to_contain_text('最多选择 20 个')
        expect(dialog.get_by_role('checkbox', name='全选当前结果', exact=True)).not_to_be_checked()
        expect(dialog.get_by_role('button', name='应用选择（0）')).to_be_disabled()
        dialog.get_by_role('textbox', name='搜索知识库名称').fill('资料库')
        first = dialog.get_by_role('checkbox', name='选择知识库 资料库 01', exact=True)
        first.focus()
        page.keyboard.press('Space')
        expect(first).to_be_checked()
        assert dialog.get_by_role('checkbox', name='全选当前结果', exact=True).evaluate('(input) => input.indeterminate')
        dialog.get_by_role('checkbox', name='全选当前结果', exact=True).check()
        expect(dialog.get_by_role('button', name='应用选择（20）')).to_be_enabled()
        dialog.get_by_role('textbox', name='搜索知识库名称').fill('RAG')
        dialog.get_by_role('checkbox', name='选择知识库 RAG', exact=True).click()
        expect(dialog.get_by_role('checkbox', name='选择知识库 RAG', exact=True)).not_to_be_checked()
        expect(dialog.get_by_role('button', name='应用选择（20）')).to_be_enabled()
        dialog.get_by_role('button', name='应用选择（20）').click()
        expect(dialog).not_to_be_visible()
        expect(page.locator('.composer-skill-chip')).to_have_count(2)
        expect(page.get_by_role('button', name='查看全部已选知识库')).to_have_text('另 18 个')
        page.get_by_role('button', name='查看全部已选知识库').click()
        expect(dialog.get_by_role('button', name='应用选择（20）')).to_be_disabled()
        dialog.get_by_role('button', name='取消', exact=True).click()
        check('atomic_twenty_limit_native_checkbox_rollback_half_state_keyboard_and_tag_summary')

        dialog = open_picker(page)
        dialog.get_by_role('button', name='清空全部').click()
        dialog.get_by_role('checkbox', name='选择知识库 RAG', exact=True).check()
        state['hold'] = True
        before = len(saves)
        dialog.get_by_role('button', name='应用选择（1）').click()
        expect(dialog.get_by_role('button', name='关闭知识库选择')).to_be_disabled()
        expect(dialog.get_by_role('checkbox', name='选择知识库 RAG', exact=True)).to_be_disabled()
        page.keyboard.press('Escape')
        expect(dialog).to_be_visible()
        dialog.locator('button').filter(has_text='应用选择').evaluate('(button) => { button.click(); button.click() }')
        assert len(saves) == before + 1
        release_pending()
        state['hold'] = False
        expect(dialog).not_to_be_visible()
        check('saving_stays_open_blocks_edit_close_and_duplicate_apply')

        dialog = open_picker(page)
        dialog.get_by_role('checkbox', name='选择知识库 项目规范', exact=True).check()
        state['fail'] = 'missing'
        dialog.get_by_role('button', name='应用选择（2）').click()
        expect(dialog.get_by_role('alert')).to_contain_text('部分知识库')
        expect(dialog.get_by_role('checkbox', name='移除不可用知识库')).to_be_checked()
        expect(dialog.get_by_text('项目规范', exact=True)).to_have_count(0)
        dialog.get_by_role('checkbox', name='移除不可用知识库').click()
        expect(dialog.get_by_role('checkbox', name='移除不可用知识库')).to_have_count(0)
        # 失效项移除后与原已生效集合相同，无需额外保存。
        expect(dialog.get_by_role('button', name='应用选择（1）')).to_be_disabled()
        dialog.get_by_role('button', name='取消', exact=True).click()
        check('revoked_candidate_refresh_preserves_draft_and_hides_name_until_removed')

        dialog = open_picker(page)
        dialog.get_by_role('checkbox', name='选择知识库 海工', exact=True).check()
        state['hold'] = True
        dialog.get_by_role('button', name='应用选择（2）').click()
        expect(dialog.get_by_role('button', name='关闭知识库选择')).to_be_disabled()
        page.locator('.desktop-sidebar a[href="/chat/b"]').evaluate('(link) => link.click()')
        expect(page).to_have_url('http://127.0.0.1:15173/chat/b')
        expect(dialog).not_to_be_visible()
        expect(page.get_by_role('button', name='移除知识库 海工', exact=True)).to_be_enabled()
        dialog = open_picker(page)
        dialog.get_by_role('checkbox', name='选择知识库 RAG', exact=True).check()
        release_pending()
        state['hold'] = False
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role('button', name='应用选择（2）')).to_be_enabled()
        assert chats['b']['knowledge_base_ids'] == ['marine']
        dialog.get_by_role('button', name='取消', exact=True).click()
        check('old_save_response_cannot_close_new_picker_or_overwrite_other_conversation')

        for width in (390, 320):
            page.set_viewport_size({'width': width, 'height': 844})
            dialog = open_picker(page)
            expect(dialog.get_by_role('button', name='应用选择（1）')).to_be_in_viewport()
            expect(dialog.get_by_role('textbox', name='搜索知识库名称')).to_be_in_viewport()
            box = dialog.bounding_box()
            assert box and abs(box['y'] + box['height'] - 844) < 2
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            dialog.locator('.knowledge-picker-results').evaluate('(list) => list.scrollTop = list.scrollHeight')
            expect(dialog.get_by_role('button', name='应用选择（1）')).to_be_in_viewport()
            page.screenshot(path=str(artifacts / f'mobile-{width}.png'), full_page=True)
            dialog.get_by_role('button', name='取消', exact=True).click()
        check('mobile_390_320_bottom_drawer_fixed_search_actions_and_scrollable_list')

        page.set_viewport_size({'width': 1440, 'height': 1000})
        page.goto('http://127.0.0.1:15173/')
        page.wait_for_load_state('networkidle')
        before = len(saves)
        dialog = open_picker(page)
        dialog.get_by_role('checkbox', name='选择知识库 RAG', exact=True).check()
        dialog.get_by_role('checkbox', name='选择知识库 海工', exact=True).check()
        dialog.get_by_role('button', name='应用选择（2）').click()
        expect(dialog).not_to_be_visible()
        expect(page.locator('.composer-skill-chip')).to_have_count(2)
        assert len(saves) == before
        check('unsaved_conversation_only_updates_composer_selection')
        assert not errors, errors
        assert not unexpected, unexpected
        assert not model_calls, model_calls
        check('no_javascript_errors_unexpected_requests_or_model_generation')
        report['patch_count'] = len(saves)
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'
        page.screenshot(path=str(artifacts / 'failure.png'), full_page=True)
        raise
    finally:
        report['errors'] = errors
        report['unexpected'] = unexpected
        (artifacts / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close()
        print(json.dumps(report, ensure_ascii=True))
