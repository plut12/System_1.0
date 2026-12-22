"""Run the database-facing case with the same migrated, isolated DB as the sandbox suite."""
from types import SimpleNamespace

import pytest

from app.sandbox import db_check


def test_unavailable_connections_fail_closed_without_revealing_urls(monkeypatch):
    sentinel = 'must-never-leave-the-driver'
    monkeypatch.setattr(db_check, 'get_settings', lambda: SimpleNamespace(
        database_url=sentinel, migration_database_url=sentinel, agent_worker_database_url=sentinel))

    def unavailable(*args, **kwargs):
        raise RuntimeError(sentinel)

    monkeypatch.setattr(db_check, 'create_engine', unavailable)
    report = db_check.check_database()
    assert report['ok'] is False
    assert set(report['checks']) == set(db_check.CHECK_NAMES)
    assert not any(report['checks'].values())
    assert report['metrics'] == {} and sentinel not in repr(report)


def test_policy_comparison_preserves_scope_and_boolean_grouping():
    expected = db_check._expression(db_check._DUE)
    pg_predicate = ("((deadline <= now()) AND ((phase = ANY (ARRAY['created'::text, 'running'::text, "
                    "'sealed'::text, 'unknown'::text])) OR ((phase = 'published'::text) AND "
                    "(NOT (result ? '_acknowledged'::text)))))")
    assert expected == db_check._expression(pg_predicate)
    assert expected != db_check._expression(
        "deadline <= now() AND phase = ANY (ARRAY['created','running','sealed','unknown']) OR "
        "(phase = 'published' AND NOT (result ? '_acknowledged'))")
    assert db_check._expression(db_check._SCOPE) != db_check._expression(db_check._SCOPE + ' OR true')
    assert db_check._expression("kind <> 'DONE'") != db_check._expression("kind <> 'done'")


def test_role_checks_detect_extra_dispatcher_column_privilege(monkeypatch):
    conn = SimpleNamespace(scalar=lambda *args, **kwargs: True)
    rows = [{'relname': t, 'attname': 'id', 'rls': True,
             'sel': t == 'task_jobs' or 'id' in db_check.DISPATCH_READ.get(t, ()),
             'ins': False, 'upd': False, 'ref': False, 'del': False, 'extra': False}
            for t in (*db_check.TABLES, *db_check.PRIVATE_TABLES)]
    monkeypatch.setattr(db_check, '_rows', lambda *args, **kwargs: rows)
    checks = {}
    db_check._runtime(conn, db_check.DISPATCH, checks, 'dispatcher')
    assert checks['dispatcher_grants']
    rows.append(dict(rows[0], attname='manifest', sel=True))
    db_check._runtime(conn, db_check.DISPATCH, checks, 'dispatcher')
    assert checks == {'dispatcher_role': True, 'dispatcher_grants': False}


def test_noop_function_cannot_pass_revocation_check(monkeypatch):
    def rows(conn, sql):
        if 'FROM pg_trigger' in sql:
            return []
        return [{'safe': True, 'prosrc': 'BEGIN RETURN NEW; END'}]
    monkeypatch.setattr(db_check, '_rows', rows)
    checks = dict.fromkeys(db_check.CHECK_NAMES, False)
    db_check._triggers(None, checks)
    assert not checks['revocation_triggers']
    assert not checks['revocation_function']


@pytest.mark.parametrize(('key', 'check'), [
    ('missing_work', 'backfill_complete'), ('mismatched_work', 'work_matches_attempt'),
    ('open_legacy_work', 'legacy_work_closed'), ('uncertain_uploads', 'outcomes_known'),
    ('unknown_attempts', 'outcomes_known'), ('uncertain_device_jobs', 'outcomes_known'),
])
def test_blocking_metrics_are_independent_of_normal_due_queue(monkeypatch, key, check):
    conn = SimpleNamespace(scalar=lambda *args, **kwargs: True)
    monkeypatch.setattr(db_check, 'get_settings', lambda: SimpleNamespace(
        database_url='one', agent_worker_database_url='two', migration_database_url='three'))
    monkeypatch.setattr(db_check, '_connect', lambda *args, **kwargs: conn)
    monkeypatch.setattr(db_check, '_runtime', lambda conn, role, checks, prefix: checks.update(
        {prefix + '_role': True, prefix + '_grants': True}))
    def schema(conn, checks):
        for name in ('alembic_head', 'permission_registered', 'tables_and_columns', 'integrity_constraints', 'indexes', 'forced_rls', 'rls_policies'):
            checks[name] = True
    monkeypatch.setattr(db_check, '_schema', schema)
    monkeypatch.setattr(db_check, '_triggers', lambda conn, checks: checks.update(
        revocation_triggers=True, revocation_function=True))
    values = dict.fromkeys(('missing_work', 'mismatched_work', 'open_legacy_work',
                            'uncertain_uploads', 'uncertain_device_jobs', 'unknown_attempts'), 0)
    values['due_ack'] = 3
    monkeypatch.setattr(db_check, '_metrics', lambda conn: values)
    assert db_check.check_database()['ok'] is True
    values[key] = 1
    report = db_check.check_database()
    assert report['ok'] is False and report['checks'][check] is False
    assert report['metrics']['due_ack'] == 3


def test_preflight_on_migrated_isolated_database():
    report = db_check.check_database()
    # This assertion reports only check identifiers, never tenant data or connection strings.
    assert report['ok'], [name for name, ok in report['checks'].items() if not ok]
    assert all(type(value) is bool for value in report['checks'].values())
    assert all(type(value) is int and value >= 0 for value in report['metrics'].values())
    assert {'missing_work', 'mismatched_work', 'open_work', 'due_watch', 'due_stop', 'due_ack', 'due_sweep',
            'oldest_due_seconds', 'work_with_errors', 'open_legacy_work', 'unknown_attempts',
            'uncertain_uploads', 'uncertain_device_jobs', 'device_jobs_awaiting_upgrade',
            'connected_legacy_devices'} <= report['metrics'].keys()
