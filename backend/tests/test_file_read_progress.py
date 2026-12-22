"""验证文件读取覆盖范围在记录压缩、重新规划和重试后仍可还原，重叠片段只计算一次。"""
import json
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.tasks import TaskRun
from app.modules.agents import loop_model
from app.modules.agents.loop_memory import durable_context
from app.services import task_runs as runs
from tests.test_planning_documents import perform
from tests.test_planning_runtime import approved


# 构造携带文件版本和读取区间的工具动作，供覆盖进度计算。
def read(start, count, *, file='file', sha='version', total=100, status='completed'):
    return SimpleNamespace(id=UUID(int=start + count + 1), status=status, name='read_file', kind='tool',
        arguments={'file_id': file}, result={'file_id': file, 'offset': start, 'content': 'X' * count,
            'name': 'paper.pdf', 'sha256': sha, 'total_characters': total})


# 验证重复及重叠范围不重复增加已读字符数。
def test_repeated_and_overlapping_ranges_do_not_count_as_new_coverage():
    progress = durable_context([read(0, 10), read(20, 10), read(10, 10), read(0, 10),
                                read(30, 70, status='failed')])['file_read_progress'][0]
    assert progress['ranges'] == [[0, 30]]
    assert progress['covered_characters'] == 30 and progress['read_count'] == 4
    assert progress['next_unread_offset'] == 30 and not progress['complete']


# 验证间断范围、不同文件和不同版本分别累计。
def test_gaps_versions_and_multiple_files_remain_separate():
    progress = durable_context([read(40, 60), read(0, 40), read(0, 10, sha='new-version'),
                                read(0, 100, file='other')])['file_read_progress']
    assert progress[0]['next_unread_offset'] == 10 and progress[0]['sha256'] == 'new-version'
    assert progress[1]['next_unread_offset'] == 100 and progress[1]['complete']
    assert durable_context([read(40, 60)])['file_read_progress'][0]['next_unread_offset'] == 0


# 验证移除观察记录后仍可从动作快照重建阅读进度。
def test_snapshot_rebuilds_read_progress_after_observations_are_removed(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    file = member.post('/api/v1/files', files={'file': ('source.txt', b'EVIDENCE ' * 4000, 'text/plain')}).json()
    job, _, result = perform(member, owner_engine, job, 'read_file', {
        'file_id': file['id'], 'offset': 0, 'max_characters': 1000})
    assert result['next_offset'] == 1000
    with Session(owner_engine) as db, db.begin():
        run = db.get(TaskRun, UUID(created['id']))
        run.state = {**run.state, 'observations': [], 'plan_version': 2, 'approved_version': 2}
    snapshot = runs.snapshot(job)
    assert snapshot['file_read_progress'][0]['next_unread_offset'] == 1000
    messages, _ = loop_model.prepare_decision(snapshot)
    assert json.loads(messages[1]['content'])['file_read_progress'][0]['next_unread_offset'] == 1000
