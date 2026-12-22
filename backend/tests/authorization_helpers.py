"""测试调用方显式读取编辑版本，不改变产品输入校验。"""


# 读取成员和角色的当前版本，构造带并发校验字段的成员修改请求。
def member_body(client, member_id, role_ids, **changes):
    roles = client.get('/api/v1/admin/roles').json()['items']
    members = client.get('/api/v1/admin/users?page_size=100').json()['items']
    member = next(row for row in members if row['id'] == str(member_id))
    ids = [str(ident) for ident in role_ids]
    return {'display_name': member['member_display_name'], 'is_active': member['membership_status'] == 'active',
        'role_ids': ids, 'expected_authz_version': member['authz_version'],
        'expected_role_revisions': {r['id']: r['revision'] for r in roles if r['id'] in ids}, **changes}


# 为新成员请求补入所选角色的版本，使测试提交与页面相同的校验字段。
def create_body(client, role_ids, **fields):
    roles = client.get('/api/v1/admin/roles').json()['items']
    ids = [str(ident) for ident in role_ids]
    return {'role_ids': ids, 'expected_role_revisions': {r['id']: r['revision'] for r in roles if r['id'] in ids}, **fields}
