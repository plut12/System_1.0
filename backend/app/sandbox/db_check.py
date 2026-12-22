"""Read-only deployment checks. The API and the scoped Worker share DATABASE_URL."""
from contextlib import ExitStack
from pathlib import Path
import re
from uuid import uuid4

from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from app.core.config import get_settings

APP = 'haigong_app'
DISPATCH = 'haigong_agent_dispatcher'
WORK = 'task_sandbox_work'
ATTEMPTS = 'task_sandbox_attempts'
TABLES = (WORK, ATTEMPTS, 'connector_bindings', 'connector_jobs', 'connector_nodes', 'task_jobs',
          'task_code_scripts', 'task_code_policies')
PRIVATE_TABLES = ('task_runs', 'task_actions', 'files', 'project_workspaces', 'workspace_entries')
DISPATCH_READ = {
    WORK: {'id', 'org_id', 'owner_id', 'due_at', 'kind'},
    ATTEMPTS: {'id', 'org_id', 'owner_id', 'run_id', 'phase', 'deadline'},
    'connector_jobs': {'id', 'org_id', 'owner_id', 'project_workspace_id', 'kind', 'status',
                       'file_id', 'updated_at', 'object_cleaned_at'},
}
LEASE_WRITES = {'status', 'attempts', 'available_at', 'lease_until', 'lease_token'}
COLUMNS = {
    WORK: 'id org_id owner_id run_id action_id created_at manifest kind seq upload receipt closure due_at retries last_error',
    ATTEMPTS: 'id org_id owner_id run_id action_id created_at lease_token generation phase manifest result deadline',
    'connector_bindings': 'id org_id owner_id project_workspace_id status create_only pair_digest token_digest',
    'connector_jobs': 'id org_id owner_id project_workspace_id binding_id kind status file_id sha256 size_bytes '
                      'relative_path actual_path delivery_mode base_sha256 error_code updated_at object_cleaned_at',
    'connector_nodes': 'id org_id owner_id project_workspace_id binding_id relative_path sha256 size_bytes present',
    'task_jobs': 'id org_id owner_id run_id status lease_token lease_until available_at attempts execution_class',
    'task_code_scripts': 'id org_id owner_id run_id created_at version sha256 ciphertext',
    'task_code_policies': 'org_id model_config_id enabled revision',
    'memberships': 'id org_id status execution_epoch',
    'organizations': 'id execution_policy execution_policy_revision',
    'task_actions': 'id org_id owner_id run_id approval_decision arguments result',
    'task_runs': 'id org_id owner_id permission_snapshot execution_epoch',
}
CHECK_NAMES = (
    'api_worker_connection', 'dispatcher_connection', 'maintenance_connection', 'same_primary_database',
    'api_worker_role', 'dispatcher_role', 'api_worker_grants', 'dispatcher_grants', 'alembic_head', 'permission_registered',
    'tables_and_columns', 'integrity_constraints', 'indexes', 'forced_rls', 'rls_policies',
    'revocation_triggers', 'revocation_function', 'global_metrics', 'backfill_complete',
    'work_matches_attempt', 'legacy_work_closed', 'outcomes_known',
)


def _rows(conn, sql, **params):
    return conn.execute(text(sql), params).mappings().all()


def _connect(stack, url, label):
    if not url:
        raise ValueError('missing URL')
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True,
                           connect_args={'connect_timeout': 5, 'application_name': label})
    stack.callback(engine.dispose)
    conn = stack.enter_context(engine.connect())
    # This is the first application statement in the transaction. No business
    # connection or migration credential is reused by a running service.
    conn.exec_driver_sql('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
    conn.exec_driver_sql("SET LOCAL statement_timeout = '15s'")
    verified = conn.scalar(text("""SELECT current_setting('transaction_read_only') = 'on'
        AND NOT pg_is_in_recovery() AND current_setting('application_name') = :label"""), {'label': label})
    if not verified:
        raise ValueError('read-only primary connection required')
    return conn


def _runtime(conn, role, checks, prefix):
    tables = TABLES + PRIVATE_TABLES if role == DISPATCH else TABLES
    checks[prefix + '_role'] = bool(conn.scalar(text("""
        SELECT current_user = :role AND session_user = :role AND NOT EXISTS (
            SELECT FROM pg_roles r WHERE pg_has_role(current_user, r.oid, 'MEMBER')
              AND (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication
                   OR r.rolname IN ('pg_read_all_data','pg_write_all_data','pg_read_server_files',
                                    'pg_write_server_files','pg_execute_server_program')
                   OR r.oid IN (SELECT relowner FROM pg_class WHERE relnamespace='public'::regnamespace
                                AND relname = ANY(:tables))))
        AND NOT pg_has_role(current_user, :other_role, 'MEMBER')
        AND NOT has_schema_privilege(current_user, 'public', 'CREATE')
    """), {'role': role, 'tables': list(tables), 'other_role': APP if role == DISPATCH else DISPATCH}))
    rows = _rows(conn, """
        SELECT c.relname, a.attname, row_security_active(c.oid) AND to_regclass(c.relname::text)=c.oid AS rls,
               has_column_privilege(c.oid, a.attnum, 'SELECT') AS sel,
               has_column_privilege(c.oid, a.attnum, 'INSERT') AS ins,
               has_column_privilege(c.oid, a.attnum, 'UPDATE') AS upd,
               has_column_privilege(c.oid, a.attnum, 'REFERENCES') AS ref,
               has_table_privilege(c.oid, 'DELETE') AS del,
               has_table_privilege(c.oid, 'TRUNCATE,TRIGGER,REFERENCES') AS extra
        FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(:tables)
          AND a.attnum>0 AND NOT a.attisdropped
    """, tables=list(tables))
    valid = {row['relname'] for row in rows} == set(tables)
    for row in rows:
        table, column = row['relname'], row['attname']
        if role == APP:
            expected = (True, True, True, table == 'task_jobs')
            if table in ('task_code_scripts','task_code_policies'):
                expected = (True, table == 'task_code_scripts', False, False)
        else:
            expected = (table == 'task_jobs' or column in DISPATCH_READ.get(table, ()),
                        False, table == 'task_jobs' and column in LEASE_WRITES, False)
        actual = (row['sel'], row['ins'], row['upd'], row['del'])
        valid &= actual == expected and row['rls'] and not row['ref'] and not row['extra']
    checks[prefix + '_grants'] = bool(valid)


_SCOPE = ("org_id = nullif(current_setting('app.org_id', true), '')::uuid AND "
          "owner_id = nullif(current_setting('app.member_id', true), '')::uuid")
_PROOF = "nullif(current_setting('app.connector_proof', true), '')"
_DUE = ("deadline <= now() AND (phase = ANY (ARRAY['created','running','sealed','unknown']) "
        "OR (phase = 'published' AND NOT (result ? '_acknowledged')))")
_READ_CLEANUP = ("kind = 'read' AND file_id IS NULL AND "
                 "((status = ANY (ARRAY['failed','cancelled']) AND object_cleaned_at IS NULL) OR "
                 "(status = 'pending' AND greatest(updated_at,object_cleaned_at) < now() - '00:15:00'::interval))")


def _tokens(value):
    tokens = re.findall(r"'(?:''|[^'])*'|::[a-z]+|[a-z_][a-z_0-9]*|[^\s]", value, re.I)
    return [token if token.startswith("'") else token.lower() for token in tokens]


def _expression(value):
    """Compare catalog predicates independently of display whitespace and redundant parentheses.

    Keep AND/OR groupings so a broadened predicate fails the check.
    """
    if value is None:
        return None
    tokens = _tokens(value)

    def parse(items):
        groups = {'or': [], 'and': []}
        depth = 0
        wraps = bool(items and items[0] == '(' and items[-1] == ')')
        for i, token in enumerate(items):
            if token == '(':
                depth += 1
            elif token == ')':
                depth -= 1
            if depth == 0 and i < len(items) - 1:
                wraps = False
            if depth == 0 and token in groups:
                groups[token].append(i)
        if wraps:
            return parse(items[1:-1])
        for op, indexes in groups.items():
            if indexes:
                parts = [parse(items[a + 1:b]) for a, b in zip([-1, *indexes], [*indexes, len(items)])]
                return (op, *(child for part in parts for child in (part[1:] if part[0] == op else [part])))
        return ('atom', *(token for token in items if token not in ('(', ')', '::text')))

    return parse(tokens)


def _policies(conn):
    compatible = "current_setting('app.code_protocol', true) = '3'"
    dispatch = "execution_class = 'standard' OR " + compatible
    rows = _rows(conn, """
        SELECT tablename, policyname, cmd, roles, permissive, qual, with_check
        FROM pg_policies WHERE schemaname='public' AND tablename=ANY(:tables)
    """, tables=list(TABLES))
    owner = conn.scalar(text("SELECT pg_get_userbyid(proowner) FROM pg_proc "
                             "WHERE oid=to_regprocedure('public.hg_sandbox_revoke()')"))
    expected = {
        (WORK, 'sandbox_work_owner'): ('ALL', APP, _SCOPE, _SCOPE),
        (ATTEMPTS, 'task_sandbox_owner'): ('ALL', 'public', _SCOPE, _SCOPE),
        (WORK, 'sandbox_work_dispatch'): ('SELECT', DISPATCH, "kind <> 'done' AND due_at <= now() AND "
            "(coalesce(manifest->>'protocol','2') <> '3' OR "+compatible+")", None),
        (WORK, 'sandbox_work_trigger'): ('ALL', owner, 'pg_trigger_depth() > 0',
                                          "pg_trigger_depth() > 0 AND kind = 'stop'"),
        (ATTEMPTS, 'task_sandbox_dispatch_due'): ('SELECT', DISPATCH, _DUE, None),
        ('connector_bindings', 'connector_credentials'): ('SELECT', APP, _PROOF + ' = ANY (ARRAY[pair_digest, token_digest])', None),
        ('connector_jobs', 'connector_cleanup'): ('SELECT', DISPATCH, _READ_CLEANUP, None),
        ('task_jobs', 'task_owner'): ('ALL', APP, _SCOPE, _SCOPE),
        ('task_jobs', 'task_dispatch'): ('ALL', DISPATCH, dispatch, dispatch),
        ('task_code_scripts','code_script_owner'): ('ALL', APP, _SCOPE, _SCOPE),
        ('task_code_policies','code_policy_read'): ('SELECT', APP, _SCOPE.split(' AND ')[0], None),
    }
    for table in ('connector_bindings', 'connector_nodes', 'connector_jobs'):
        expected[table, 'connector_owner'] = ('ALL', APP, _SCOPE, _SCOPE)
    for row in rows:
        rule = expected.pop((row['tablename'], row['policyname']), None)
        if not rule:
            return False
        cmd, role, qual, check = rule
        allowed = [_expression(qual)]
        if row['policyname'] == 'connector_credentials':
            allowed.append(_expression(f'{_PROOF} = pair_digest OR {_PROOF} = token_digest'))
        if (row['cmd'] != cmd or list(row['roles']) != [role] or row['permissive'] != 'PERMISSIVE'
                or _expression(row['qual']) not in allowed or _expression(row['with_check']) != _expression(check)):
            return False
    return not expected


def _schema(conn, checks):
    scripts = ScriptDirectory(str(Path(__file__).resolve().parents[2] / 'alembic'))
    heads = set(scripts.get_heads())
    checks['alembic_head'] = (heads == set(conn.scalars(text('SELECT version_num FROM public.alembic_version')))
                              and 'u41c10000013' in {r.revision for r in scripts.walk_revisions()})
    checks['permission_registered'] = conn.scalar(text(
        "SELECT count(*)=2 FROM public.permissions WHERE code IN ('execution:sandbox_run','execution:sandbox_code')"))
    rows = _rows(conn, """
        SELECT c.relname, c.relrowsecurity AND c.relforcerowsecurity AS forced,
               a.attname, a.attnotnull, a.atttypid::regtype::text AS typ
        FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        WHERE c.relnamespace='public'::regnamespace AND c.relkind='r' AND c.relname=ANY(:tables)
          AND a.attnum>0 AND NOT a.attisdropped
    """, tables=list(COLUMNS))
    columns = {(r['relname'], r['attname']): r for r in rows}
    checks['tables_and_columns'] = all((t, c) in columns for t, names in COLUMNS.items() for c in names.split())
    for table, name, typ in (('connector_bindings', 'create_only', 'boolean'), ('connector_jobs', 'delivery_mode', 'text'),
                             (WORK, 'manifest', 'jsonb'), (WORK, 'receipt', 'jsonb'), (WORK, 'closure', 'jsonb'),
                             (WORK, 'due_at', 'timestamp with time zone')):
        row = columns.get((table, name))
        checks['tables_and_columns'] &= bool(row and row['attnotnull'] and row['typ'] == typ)
    checks['forced_rls'] = all(columns.get((t, 'org_id' if t == 'task_code_policies' else 'id'), {})
                               .get('forced', False) for t in TABLES)
    constraints = _rows(conn, """
        SELECT c.relname, k.conname, k.contype, k.convalidated, pg_get_expr(k.conbin,k.conrelid) AS expr,
               ARRAY(SELECT a.attname FROM unnest(k.conkey) WITH ORDINALITY AS u(num,idx)
                     JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=u.num ORDER BY idx) AS cols
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(:tables)
    """, tables=[WORK, ATTEMPTS, 'connector_jobs'])
    by_name = {(row['relname'], row['conname']): row for row in constraints if row['convalidated']}
    expected_checks = {
        ('connector_jobs','ck_connector_delivery_mode'):
            "delivery_mode='standard' OR (delivery_mode='create_only' AND kind='write' AND base_sha256 IS NULL)",
        (WORK, 'ck_sandbox_work_kind'): "kind = ANY (ARRAY['watch','stop','ack','sweep','done'])",
        (WORK, 'ck_sandbox_upload'): "upload = ANY (ARRAY['none','uploading','verified','uncertain','published','cleaned'])",
        (ATTEMPTS, 'ck_task_sandbox_phase'): "phase = ANY (ARRAY['created','running','sealed','published','stopped','failed','unknown'])",
    }
    generations = by_name.get((ATTEMPTS, 'uq_task_sandbox_generation'), {})
    checks['integrity_constraints'] = (
        all(_expression(by_name.get(k, {}).get('expr')) == _expression(expr) for k, expr in expected_checks.items())
        and generations.get('contype') == 'u' and generations.get('cols') == ['org_id', 'action_id', 'generation']
        and all(any(r['relname'] == t and r['contype'] == 'p' and r['cols'] == ['id'] for r in constraints)
                for t in (WORK, ATTEMPTS))
        and not any(row['relname'] == WORK and row['contype'] == 'f' for row in constraints))
    indexes = _rows(conn, """
        SELECT c.relname, i.relname AS name, x.indisunique, pg_get_expr(x.indpred,x.indrelid) AS pred,
               ARRAY(SELECT pg_get_indexdef(i.oid, pos, true) FROM generate_series(1,x.indnkeyatts) pos) AS cols
        FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid JOIN pg_class c ON c.oid=x.indrelid
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(:tables) AND x.indisvalid AND x.indisready
    """, tables=[WORK, ATTEMPTS])
    idx = {(row['relname'], row['name']): row for row in indexes}
    expected_indexes = {
        (ATTEMPTS, 'uq_task_sandbox_active'): (['org_id', 'action_id'], True,
                                              "phase = ANY (ARRAY['created','running','sealed','unknown'])"),
        (ATTEMPTS, 'ix_task_sandbox_due'): (['deadline', 'id'], False, None),
        (WORK, 'ix_sandbox_work_due'): (['due_at','id'], False, "kind <> 'done'"),
        (WORK, 'ix_sandbox_work_run'): (['org_id','owner_id','run_id'], False, None),
    }
    checks['indexes'] = all(k in idx and idx[k]['cols'] == cols and idx[k]['indisunique'] == unique
                            and _expression(idx[k]['pred']) == _expression(pred)
                            for k, (cols, unique, pred) in expected_indexes.items())
    checks['rls_policies'] = _policies(conn)


_STOP = "UPDATE public.task_sandbox_work SET kind='stop', due_at=clock_timestamp() WHERE "
_REVOKE_BODY = ("BEGIN IF TG_TABLE_NAME='organizations' THEN " + _STOP + "org_id=NEW.id AND kind='watch'; "
    "ELSIF TG_TABLE_NAME='memberships' THEN " + _STOP + "org_id=NEW.org_id AND owner_id=NEW.id AND kind='watch'; "
    "ELSE " + _STOP + "org_id=NEW.org_id AND owner_id=NEW.owner_id AND run_id=NEW.run_id AND kind='watch'; "
    "END IF; RETURN NEW; END")


def _triggers(conn, checks):
    rows = _rows(conn, """
        SELECT c.relname, pg_get_triggerdef(t.oid) AS definition
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE c.relnamespace='public'::regnamespace AND t.tgname='hg_sandbox_revoke' AND NOT t.tgisinternal
          AND t.tgfoid=to_regprocedure('public.hg_sandbox_revoke()') AND t.tgtype=17 AND t.tgenabled IN ('O','A')
    """)
    conditions = {'organizations': 'old.execution_policy_revision <> new.execution_policy_revision',
                  'memberships': 'old.execution_epoch <> new.execution_epoch OR old.status <> new.status',
                  'task_jobs': "old.status = 'running' AND old.lease_token IS DISTINCT FROM new.lease_token"}
    for row in rows:
        match = re.search(r'\bWHEN \((.*)\) EXECUTE FUNCTION ', row['definition'], re.I)
        if not match or _expression(match[1]) != _expression(conditions.pop(row['relname'], None)):
            break
    else:
        checks['revocation_triggers'] = not conditions
    function = _rows(conn, """
        SELECT p.prosrc, p.prosecdef AND p.proconfig = ARRAY['search_path=pg_catalog'] AND l.lanname='plpgsql'
           AND NOT has_function_privilege('haigong_app',p.oid,'EXECUTE')
           AND NOT has_function_privilege('haigong_agent_dispatcher',p.oid,'EXECUTE')
           AND p.proowner NOT IN (SELECT oid FROM pg_roles WHERE rolname IN ('haigong_app','haigong_agent_dispatcher')) AS safe
        FROM pg_proc p JOIN pg_language l ON p.prolang=l.oid WHERE p.oid=to_regprocedure('public.hg_sandbox_revoke()')
    """)
    checks['revocation_function'] = bool(function and function[0]['safe']
                                         and _tokens(function[0]['prosrc']) == _tokens(_REVOKE_BODY))


def _metrics(conn):
    # PostgreSQL raises if a policy would hide rows with this setting. A
    # restricted maintenance login can never produce a false zero backlog.
    conn.exec_driver_sql('SET LOCAL row_security = off')
    result = _rows(conn, """
        SELECT count(*) FILTER (WHERE w.id IS NULL AND
              (a.phase <> 'published' OR NOT (a.result ? '_acknowledged')
               OR a.manifest->'protocol' IN ('2'::jsonb,'3'::jsonb))) AS missing_work,
            count(*) FILTER (WHERE w.id IS NOT NULL AND
              (a.org_id,a.owner_id,a.run_id,a.action_id,a.manifest) IS DISTINCT FROM
              (w.org_id,w.owner_id,w.run_id,w.action_id,w.manifest)) AS mismatched_work,
            count(*) FILTER (WHERE a.phase='unknown') AS unknown_attempts
        FROM public.task_sandbox_attempts a LEFT JOIN public.task_sandbox_work w ON w.id=a.id
    """)[0]
    queue = _rows(conn, """
        SELECT count(*) FILTER (WHERE kind <> 'done') AS open_work,
            count(*) FILTER (WHERE kind = 'watch' AND due_at <= now()) AS due_watch,
            count(*) FILTER (WHERE kind = 'stop' AND due_at <= now()) AS due_stop,
            count(*) FILTER (WHERE kind = 'ack' AND due_at <= now()) AS due_ack,
            count(*) FILTER (WHERE kind = 'sweep' AND due_at <= now()) AS due_sweep,
            coalesce(floor(extract(epoch FROM now()-min(due_at) FILTER (
                WHERE kind <> 'done' AND due_at <= now()))), 0)::bigint AS oldest_due_seconds,
            count(*) FILTER (WHERE kind <> 'done' AND retries > 0) AS retried_work,
            count(*) FILTER (WHERE kind <> 'done' AND last_error IS NOT NULL) AS work_with_errors,
            count(*) FILTER (WHERE kind <> 'done' AND coalesce(manifest->'protocol', 'null'::jsonb)
                                NOT IN ('2'::jsonb,'3'::jsonb)) AS open_legacy_work,
            count(*) FILTER (WHERE upload = 'uncertain' OR (kind <> 'done' AND last_error='UPLOAD_OUTCOME_UNKNOWN'))
                AS uncertain_uploads
        FROM public.task_sandbox_work
    """)[0]
    devices = _rows(conn, """
        SELECT count(*) FILTER (WHERE delivery_mode='create_only' AND status='pending') AS pending_device_jobs,
            count(*) FILTER (WHERE delivery_mode='create_only' AND error_code='DELIVERY_UNCERTAIN') AS uncertain_device_jobs,
            count(*) FILTER (WHERE delivery_mode='create_only' AND status='pending'
                AND error_code='CONNECTOR_UPGRADE_REQUIRED') AS device_jobs_awaiting_upgrade,
            (SELECT count(*) FROM public.connector_bindings WHERE status='connected' AND NOT create_only)
                AS connected_legacy_devices FROM public.connector_jobs
    """)[0]
    return {key: int(value) for values in (result, queue, devices) for key, value in values.items()}


def check_database() -> dict:
    """Return booleans and aggregate counts only. Unobserved counts are absent."""
    checks = dict.fromkeys(CHECK_NAMES, False)
    metrics = {}
    try:
        settings = get_settings()
        names = {name: f'hg-sbx-check-{uuid4().hex}' for name in ('api_worker', 'dispatcher', 'maintenance')}
        urls = {'api_worker': settings.database_url, 'dispatcher': settings.agent_worker_database_url,
                'maintenance': settings.migration_database_url}
        with ExitStack() as stack:
            connections = {}
            for name, url in urls.items():
                try:
                    conn = _connect(stack, url, names[name])
                    connections[name] = conn
                    checks[name + '_connection'] = True
                    if name != 'maintenance':
                        _runtime(conn, APP if name == 'api_worker' else DISPATCH, checks, name)
                except Exception:
                    continue
            if 'maintenance' in connections:
                conn = connections['maintenance']
                # Connection labels are fresh per invocation. Database names alone
                # do not distinguish cloned clusters or identically named test DBs.
                checks['same_primary_database'] = len(connections) == 3 and conn.scalar(text("""
                    SELECT count(DISTINCT application_name) = 3 FROM pg_stat_activity
                    WHERE datname=current_database() AND application_name=ANY(:labels)
                """), {'labels': list(names.values())})
                _schema(conn, checks)
                _triggers(conn, checks)
                metrics = _metrics(conn)
                checks['global_metrics'] = True
                checks['backfill_complete'] = metrics['missing_work'] == 0
                checks['work_matches_attempt'] = metrics['mismatched_work'] == 0
                checks['legacy_work_closed'] = metrics['open_legacy_work'] == 0
                checks['outcomes_known'] = not any(metrics[k] for k in (
                    'unknown_attempts', 'uncertain_uploads', 'uncertain_device_jobs'))
    except Exception:
        # Driver, Alembic and validation exceptions may contain SQL, paths or URLs.
        pass
    return {'ok': all(checks.values()), 'checks': checks, 'metrics': metrics}
