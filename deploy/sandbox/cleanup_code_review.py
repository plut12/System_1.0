"""Remove just one marked local browser-review identity. Default mode is read-only.

Close its browser and let the Worker finish/cancel all attempts first. Run the same
three selectors again with --apply only after checking the dry-run counts. A failed
object delete rolls back the SQL transaction. Repeating the same invocation handles
objects already absent after a partial storage failure.
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from minio.error import S3Error
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend'))
from app.core.config import get_settings
from app.integrations.storage import object_storage
from app.sandbox.code_contract import FILE_LIMIT, OUTPUT_SLOT, SHA

# Only the two in-memory fixtures from tests/browser_code_local.py qualify.
REVIEW_INPUTS = {'1': b'amount\n17\n39\n', '2': b'amount\n28\n16\n'}


class Refused(Exception):
    pass


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'Expected --user-id UUID --member-id UUID --username REVIEW_NAME [--apply]\n')


def require(value, reason):
    if not value:
        raise Refused(reason)


def connect(settings):
    url = make_url(settings.migration_database_url)
    require(url.get_backend_name() == 'postgresql' and url.host == '127.0.0.1' and url.port == 15432
            and url.database and url.username and not url.query, 'local database endpoint required')
    require(settings.minio_endpoint in ('127.0.0.1:19000', 'localhost:19000'), 'local storage required')
    return psycopg.connect(host='127.0.0.1', hostaddr='127.0.0.1', port=15432, dbname=url.database,
                           user=url.username, password=url.password, connect_timeout=5, row_factory=dict_row,
                           options='-c search_path=pg_catalog,public -c lock_timeout=5000 -c statement_timeout=20000')


def identify(db, p, lock):
    require(db.execute('SELECT version_num FROM alembic_version').fetchall()
            == [{'version_num': 'u41c10000013'}], 'unexpected database revision')
    # Refuse a partial view of the user's memberships or cleanup receipts.
    require(db.execute("""SELECT rolsuper OR rolbypassrls AS complete FROM pg_roles
                          WHERE rolname=current_user""").fetchone()['complete'], 'full maintenance view required')
    org = db.execute("SELECT id FROM organizations WHERE slug='haigong'").fetchone()
    require(org, 'organization not found')
    p['org'] = org['id']
    if lock:
        db.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (str(p['org']),))
    accounts = db.execute('SELECT id,username FROM users WHERE id=%(uid)s OR username=%(name)s' + lock, p)
    require(accounts.fetchall() == [{'id': p['uid'], 'username': p['name']}], 'identity mismatch')
    members = db.execute('SELECT id,org_id FROM memberships WHERE user_id=%(uid)s' + lock, p)
    require(members.fetchall() == [{'id': p['mid'], 'org_id': p['org']}], 'membership mismatch')
    roles = db.execute("""SELECT r.code,r.is_builtin FROM membership_roles mr JOIN roles r
        ON (r.org_id,r.id)=(mr.org_id,mr.role_id) WHERE mr.org_id=%(org)s
        AND mr.membership_id=%(mid)s""" + (lock + ' OF mr' if lock else ''), p)
    require(roles.fetchall() == [{'code': 'admin', 'is_builtin': True}], 'unexpected role assignment')
    marker = db.execute("""SELECT actor_id, details FROM audit_logs WHERE org_id=%(org)s
        AND action='local.code_test.create' AND resource_type='membership'
        AND resource_id=%(mid)s::text""" + lock, p)
    require(marker.fetchall() == [{'actor_id': None, 'details': {'temporary': True, 'user_id': str(p['uid'])}}],
            'missing or ambiguous creation audit')


def review_runs(db, p, lock):
    conversations = db.execute("""SELECT id,agent_key,skill_id,project_workspace_id FROM conversations
        WHERE org_id=%(org)s AND owner_id=%(mid)s""" + lock, p).fetchall()
    require(all(not (r['agent_key'] or r['skill_id'] or r['project_workspace_id']) for r in conversations),
            'unexpected conversation binding')
    p['conversations'] = [r['id'] for r in conversations]
    runs = db.execute("""SELECT id,conversation_id,status,client_request_id,request->'_code'->>'protocol' AS protocol,
        request->'attachments' AS inputs,state->'final_file_ids' AS outputs FROM task_runs
        WHERE org_id=%(org)s AND owner_id=%(mid)s""" + lock, p).fetchall()
    p['runs'] = [r['id'] for r in runs]
    jobs = db.execute("""SELECT run_id,status,execution_class,lease_token FROM task_jobs
        WHERE org_id=%(org)s AND owner_id=%(mid)s""" + lock, p).fetchall()
    require({j['run_id'] for j in jobs} == set(p['runs']) and all(
        j['execution_class'] == 'code_v3' and j['status'] in ('succeeded', 'failed', 'cancelled')
        and j['lease_token'] is None for j in jobs), 'unexpected or unfinished job')
    messages = {m['id']: m for m in db.execute("""SELECT id,conversation_id,role,reply_to_id,client_request_id,
        run_details->>'task_run_id' AS task_id FROM messages WHERE org_id=%(org)s
        AND conversation_id=ANY(%(conversations)s::uuid[])""" + lock, p)}
    inputs, outputs, links = {}, {}, set()
    require(len(messages) == 2 * len(runs), 'unrelated messages')
    for run in runs:
        ident = run['id']
        require(run['protocol'] == '3' and run['status'] in ('completed', 'failed', 'cancelled'),
                'unexpected or unfinished task')
        reply = messages.get(ident)
        question = messages.get(reply['reply_to_id']) if reply else None
        require(question and question['role'] == 'user' and reply['role'] == 'assistant'
                and question['client_request_id'] == run['client_request_id']
                and all(m['task_id'] == str(ident) and m['conversation_id'] == run['conversation_id']
                        for m in (reply, question)), 'task message mismatch')
        for item in run['inputs']:
            fid = UUID(item['id'])
            fingerprint = (item['size_bytes'], item['sha256'])
            require(inputs.setdefault(fid, fingerprint) == fingerprint, 'inconsistent input')
            links.add((question['id'], fid))
        for value in run['outputs'] or []:
            fid = UUID(value)
            require(fid not in outputs, 'duplicate delivery')
            outputs[fid] = ident
    p['messages'] = list(messages)
    attachments = db.execute("""SELECT message_id,file_id FROM message_attachments
        WHERE org_id=%(org)s AND message_id=ANY(%(messages)s::uuid[])""" + lock, p)
    require({(r['message_id'], r['file_id']) for r in attachments} == links, 'attachment mismatch')
    return inputs, outputs


def review_objects(db, p, lock, bucket, inputs, outputs):
    objects, delivered = {}, {}
    attempts = db.execute("""SELECT id,run_id,action_id,phase,manifest FROM task_sandbox_attempts
        WHERE org_id=%(org)s AND owner_id=%(mid)s""" + lock, p).fetchall()
    indexed = {a['id']: a for a in attempts}
    works = db.execute("""SELECT id,run_id,action_id,kind,closure,receipt,manifest FROM task_sandbox_work
        WHERE org_id=%(org)s AND owner_id=%(mid)s""" + lock, p).fetchall()
    p['attempts'] = list(indexed)
    require({w['id'] for w in works} == set(indexed), 'orphaned cleanup intent')
    for work in works:
        attempt = indexed[work['id']]
        receipt, manifest, closure = work['receipt'], work['manifest'], work['closure']
        require(work['kind'] in ('done', 'sweep') and not receipt.get('writing') and (
            attempt['phase'] == 'published' and closure.get('acknowledged') is True or
            attempt['phase'] in ('failed', 'stopped') and closure.get('cleaned') is True
            and (closure.get('stopped') is True or closure.get('closed') is True)), 'unfinished runner or upload')
        coords = dict(org_id=p['org'], owner_id=p['mid'], run_id=work['run_id'],
                      action_id=work['action_id'], attempt_id=work['id'])
        require(attempt['manifest'] == manifest and work['run_id'] in p['runs']
                and attempt['run_id'] == work['run_id'] and attempt['action_id'] == work['action_id']
                and manifest['protocol'] == 3 and all(manifest[k] == str(v) for k, v in coords.items()),
                'attempt identity mismatch')
        for ref in receipt.get('files', []):
            slot = ref['slot']
            key = f"code-v3/{p['org']}/{p['mid']}/{work['run_id']}/{work['id']}/{slot}"
            require(OUTPUT_SLOT.fullmatch(slot) and slot in manifest['outputs'] and ref['bucket'] == bucket
                    and ref['key'] == key and key not in objects, 'unexpected staged object')
            objects[key] = (ref['size'], ref['sha256'], receipt.get('written', {}).get(slot))
            if slot in receipt.get('published_slots', []):
                delivered[key] = work['run_id']
    assets = db.execute("""SELECT id,name,bucket,object_key,size_bytes,sha256,status,custodian_kb_id,
        knowledge_dependencies FROM files WHERE org_id=%(org)s AND owner_id=%(mid)s""" + lock, p).fetchall()
    p['files'] = [a['id'] for a in assets]
    require(set(inputs) | set(outputs) <= set(p['files']), 'missing file records')
    uploaded = {r['resource_id'] for r in db.execute("""SELECT resource_id FROM audit_logs
        WHERE actor_id=%(uid)s AND org_id=%(org)s AND resource_type='file' AND action='file.upload'""", p)}
    for asset in assets:
        fid, key = asset['id'], asset['object_key']
        require(asset['bucket'] == bucket and not asset['custodian_kb_id'] and not asset['knowledge_dependencies']
                and asset['status'] in ('ready', 'deleted'), 'unconfirmed file origin')
        fp = (asset['size_bytes'], asset['sha256'])
        require(inputs.get(fid, fp) == fp, 'input digest changed')
        if fid in outputs:
            require(delivered.pop(key, None) == outputs[fid] and objects[key][:2] == fp, 'delivery mismatch')
        else:
            match = re.fullmatch(r'code_ui_[0-9a-f]{16}_([12])\.csv', asset['name'])
            require(match, 'unrecognized review file')
            fixture = REVIEW_INPUTS[match[1]]
            require(fp == (len(fixture), hashlib.sha256(fixture).hexdigest())
                    and str(fid) in uploaded and key.startswith(f"{p['org']}/{fid}/")
                    and re.fullmatch(r'[0-9a-f]{32}\.csv', key.split('/', 2)[2]),
                    'unconfirmed synthetic upload')
            objects[key] = (*fp, None)
    require(not delivered, 'missing published file')
    require(not db.execute("""SELECT 1 FROM files WHERE object_key=ANY(%s::text[])
        AND id<>ALL(%s::uuid[]) LIMIT 1""", (list(objects), p['files'])).fetchone(), 'shared object key')
    return objects


def verify_object(storage, bucket, key, spec):
    size, digest, version = spec
    require(0 < size <= FILE_LIMIT and SHA.fullmatch(digest), 'invalid file metadata')
    try:
        stat = storage.stat_object(bucket, key)
    except S3Error as error:
        if error.code in ('NoSuchKey', 'NoSuchObject', 'NotFound'):
            return None
        raise
    require(stat.size == size and (not version or stat.version_id == version), 'storage version mismatch')
    stream = storage.get_object(bucket, key, version_id=stat.version_id)
    try:
        data = stream.read(size + 1)
        require(len(data) == size and hashlib.sha256(data).hexdigest() == digest, 'storage digest mismatch')
    finally:
        stream.close()
        stream.release_conn()
    return stat


def check_dependencies(db, p, lock):
    sessions = db.execute('SELECT id,org_id FROM auth_sessions WHERE user_id=%(uid)s' + lock, p).fetchall()
    require(all(s['org_id'] == p['org'] for s in sessions), 'foreign session')
    p['sessions'] = [s['id'] for s in sessions]
    # Explicitly reject unrelated cascading or shared data. Other restrictive FKs
    # are checked by PostgreSQL before the first object can be removed.
    conflict = db.execute("""SELECT 1 FROM message_attachments WHERE file_id=ANY(%(files)s::uuid[])
            AND message_id<>ALL(%(messages)s::uuid[])
        UNION ALL SELECT 1 FROM task_member_runs WHERE owner_id=%(mid)s
        UNION ALL SELECT 1 FROM member_skill_suites WHERE member_id=%(mid)s
        UNION ALL SELECT 1 FROM member_skill_preferences WHERE member_id=%(mid)s
        UNION ALL SELECT 1 FROM capability_library WHERE owner_id=%(mid)s
        UNION ALL SELECT 1 FROM memory_jobs WHERE owner_id=%(mid)s
        UNION ALL SELECT 1 FROM memory_items WHERE owner_id=%(mid)s
        UNION ALL SELECT 1 FROM knowledge_documents WHERE file_id=ANY(%(files)s::uuid[])
        UNION ALL SELECT 1 FROM agent_artifacts WHERE file_id=ANY(%(files)s::uuid[])
        UNION ALL SELECT 1 FROM workspace_entries WHERE file_id=ANY(%(files)s::uuid[])
            OR source_conversation_id=ANY(%(conversations)s::uuid[])
        UNION ALL SELECT 1 FROM connector_jobs WHERE file_id=ANY(%(files)s::uuid[])
        UNION ALL SELECT 1 FROM writing_project_sources WHERE file_id=ANY(%(files)s::uuid[])
        UNION ALL SELECT 1 FROM writing_exports WHERE file_id=ANY(%(files)s::uuid[])
        UNION ALL SELECT 1 FROM conversation_memory_states WHERE owner_id=%(mid)s
            AND (status<>'empty' OR summary_text<>'' OR covered_until_message_id IS NOT NULL)
        UNION ALL SELECT 1 FROM audit_logs WHERE actor_id=%(uid)s AND (org_id<>%(org)s
            OR jsonb_typeof(details)<>'object' OR details ? 'removed_temporary_user_id'
            OR details ? 'removed_temporary_member_id')
        UNION ALL SELECT 1 FROM request_logs WHERE actor_id=%(uid)s AND org_id IS DISTINCT FROM %(org)s
        LIMIT 1""", p)
    require(not conflict.fetchone(), 'unrelated records require review')


def delete_rows(db, p):
    # Neither audit actions nor request traces may disappear with the account.
    removed = dict(removed_temporary_user_id=str(p['uid']), removed_temporary_member_id=str(p['mid']))
    p['removed'] = Jsonb(removed)
    audit = db.execute("""UPDATE audit_logs SET actor_id=NULL,details=details || %(removed)s
        WHERE org_id=%(org)s AND actor_id=%(uid)s RETURNING id""", p).fetchall()
    requests = db.execute("""UPDATE request_logs SET actor_id=NULL
        WHERE org_id=%(org)s AND actor_id=%(uid)s RETURNING id""", p).fetchall()
    p['audit_ids'] = [a['id'] for a in audit]
    p['request_ids'] = [a['id'] for a in requests]
    details = {**removed, 'audit_ids': [str(a['id']) for a in audit],
               'request_log_ids': [str(a['id']) for a in requests],
               **{k: list(map(str, p[k])) for k in ('runs', 'attempts', 'conversations', 'files')}}
    p['details'], p['cleanup'] = Jsonb(details), uuid4()
    db.execute("""INSERT INTO audit_logs(id,org_id,actor_id,action,resource_type,resource_id,request_id,details)
        VALUES (%(cleanup)s,%(org)s,NULL,'local.code_test.cleanup','membership',%(mid)s::text,
                %(cleanup)s::text,%(details)s)""", p)
    # Action deletion cascades to attempts, run deletion to encrypted scripts.
    for statement in (
        'DELETE FROM refresh_tokens WHERE session_id=ANY(%(sessions)s::uuid[])',
        'DELETE FROM auth_sessions WHERE user_id=%(uid)s AND org_id=%(org)s AND id=ANY(%(sessions)s::uuid[])',
        'DELETE FROM task_sandbox_work WHERE org_id=%(org)s AND owner_id=%(mid)s AND id=ANY(%(attempts)s::uuid[])',
        'DELETE FROM task_events WHERE org_id=%(org)s AND owner_id=%(mid)s AND run_id=ANY(%(runs)s::uuid[])',
        'DELETE FROM task_jobs WHERE org_id=%(org)s AND owner_id=%(mid)s AND run_id=ANY(%(runs)s::uuid[])',
        'DELETE FROM task_actions WHERE org_id=%(org)s AND owner_id=%(mid)s AND run_id=ANY(%(runs)s::uuid[])',
        'DELETE FROM task_runs WHERE org_id=%(org)s AND owner_id=%(mid)s AND id=ANY(%(runs)s::uuid[])',
        'DELETE FROM message_attachments WHERE org_id=%(org)s AND message_id=ANY(%(messages)s::uuid[])',
        'DELETE FROM conversation_memory_states WHERE org_id=%(org)s AND owner_id=%(mid)s',
        'DELETE FROM messages WHERE org_id=%(org)s AND id=ANY(%(messages)s::uuid[])',
        'DELETE FROM conversations WHERE org_id=%(org)s AND owner_id=%(mid)s AND id=ANY(%(conversations)s::uuid[])',
        'DELETE FROM files WHERE org_id=%(org)s AND owner_id=%(mid)s AND id=ANY(%(files)s::uuid[])',
        'DELETE FROM memory_preferences WHERE org_id=%(org)s AND owner_id=%(mid)s',
        'DELETE FROM membership_roles WHERE org_id=%(org)s AND membership_id=%(mid)s',
    ):
        db.execute(statement, p)
    require(db.execute("""DELETE FROM memberships WHERE org_id=%(org)s AND id=%(mid)s
        AND user_id=%(uid)s""", p).rowcount == 1, 'membership changed')
    require(db.execute('DELETE FROM users WHERE id=%(uid)s AND username=%(name)s', p).rowcount == 1,
            'user changed')
    db.execute('SET CONSTRAINTS ALL IMMEDIATE')


def verify_cleanup(db, p):
    rows = db.execute("""SELECT 1 FROM users WHERE id=%(uid)s OR username=%(name)s
        UNION ALL SELECT 1 FROM memberships WHERE id=%(mid)s OR user_id=%(uid)s
        UNION ALL SELECT 1 FROM auth_sessions WHERE user_id=%(uid)s
        UNION ALL SELECT 1 FROM refresh_tokens WHERE session_id=ANY(%(sessions)s::uuid[])
        UNION ALL SELECT 1 FROM task_sandbox_work WHERE owner_id=%(mid)s
        UNION ALL SELECT 1 FROM task_runs WHERE owner_id=%(mid)s
        UNION ALL SELECT 1 FROM conversations WHERE owner_id=%(mid)s
        UNION ALL SELECT 1 FROM files WHERE owner_id=%(mid)s LIMIT 1""", p)
    require(not rows.fetchone(), 'residual review records')
    counts = db.execute("""SELECT
        (SELECT count(*) FROM audit_logs WHERE actor_id IS NULL AND details @> %(removed)s
         AND id=ANY(%(audit_ids)s::uuid[])) AS audits,
        (SELECT count(*) FROM request_logs WHERE actor_id IS NULL
         AND id=ANY(%(request_ids)s::uuid[])) AS requests""", p).fetchone()
    require(counts == dict(audits=len(p['audit_ids']), requests=len(p['request_ids'])),
            'log preservation check failed')
    require(db.execute("""SELECT count(*) AS count FROM audit_logs WHERE org_id=%(org)s
        AND resource_type='membership' AND resource_id=%(mid)s::text
        AND action IN ('local.code_test.create','local.code_test.cleanup')""", p).fetchone()['count'] == 2,
        'audit verification failed')


def run(args):
    require(re.fullmatch(r'v3check_[0-9a-f]{12}', args.username), 'invalid review identity')
    settings = get_settings()
    bucket = settings.minio_bucket
    p = dict(uid=args.user_id, mid=args.member_id, name=args.username)
    lock = ' FOR UPDATE' if args.apply else ''
    with connect(settings) as db:
        if not args.apply:
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        identify(db, p, lock)
        inputs, outputs = review_runs(db, p, lock)
        objects = review_objects(db, p, lock, bucket, inputs, outputs)
        check_dependencies(db, p, lock)
        storage = object_storage() if objects else None
        for key, spec in objects.items():
            verify_object(storage, bucket, key, spec)
        if args.apply:
            delete_rows(db, p)
            verify_cleanup(db, p)
            # No prefix scans. Verify content and exact version immediately before
            # removal. Never commit if storage could still contain a review object.
            for key, spec in objects.items():
                stat = verify_object(storage, bucket, key, spec)
                if stat is not None:
                    storage.remove_object(bucket, key, version_id=stat.version_id)
            for key, spec in objects.items():
                require(verify_object(storage, bucket, key, spec) is None, 'object removal unconfirmed')
            db.commit()
            verify_cleanup(db, p)
    return {'mode': 'applied' if args.apply else 'dry-run', 'object_keys': len(objects),
            **{k: len(p[k]) for k in ('sessions', 'runs', 'attempts', 'files', 'conversations', 'messages')}}


if __name__ == '__main__':
    parser = SafeParser(allow_abbrev=False)
    parser.add_argument('--user-id', type=UUID, required=True)
    parser.add_argument('--member-id', type=UUID, required=True)
    parser.add_argument('--username', required=True)
    parser.add_argument('--apply', action='store_true')
    try:
        print(json.dumps(run(parser.parse_args())))
    except Refused as error:
        sys.exit(f'Cleanup refused: {error}')
    except Exception:
        # Driver errors, validation details and storage paths can contain secrets.
        sys.exit('Cleanup not confirmed. Recheck the same identity in dry-run mode.')
