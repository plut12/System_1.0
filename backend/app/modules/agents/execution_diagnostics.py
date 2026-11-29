"""从执行错误中提取可公开的失败位置和阶段，供前端解释运行中断原因。

仅公开允许列出的失败位置，异常正文和 SQL 参数留在服务边界内。
"""
import re
import math
from contextlib import contextmanager

from sqlalchemy.exc import SQLAlchemyError

from app.integrations.models import ModelCallError

STAGES = {'artifact_render', 'artifact_preflight', 'artifact_upload', 'artifact_publish',
          'action_execution', 'action_completion', 'task_execution', 'authorization_check'}
EXCEPTIONS = {'Exception', 'NameError', 'TypeError', 'ValueError', 'KeyError', 'AttributeError',
              'OSError', 'TimeoutError', 'ConnectionError', 'S3Error', 'InvalidResponseError',
              'IntegrityError', 'OperationalError', 'DataError', 'StatementError', 'DBAPIError',
              'SQLAlchemyError', 'NoReferencedTableError', 'NoReferencedColumnError',
              'MaxRetryError', 'ProtocolError'}
STORAGE_CODES = {'AccessDenied', 'NoSuchBucket', 'NoSuchKey', 'InternalError', 'SlowDown',
                 'ServiceUnavailable', 'InvalidAccessKeyId', 'SignatureDoesNotMatch',
                 'RequestTimeout', 'XMinioStorageFull', 'InsufficientStorage'}
PUBLICATION_ERRORS = {'TASK_STORAGE_FAILED', 'TASK_PUBLICATION_FAILED', 'TASK_ARTIFACT_FAILED'}


# 仅复制允许公开的阶段、位置和有限数值，避免上游错误正文进入执行详情。
def safe_execution_details(value: dict) -> dict:
    result = {}
    if isinstance(value.get('stage'), str) and value['stage'] in STAGES:
        result['stage'] = value['stage']
    if isinstance(value.get('exception_type'), str) and value['exception_type'] in EXCEPTIONS:
        result['exception_type'] = value['exception_type']
    if isinstance(value.get('storage_code'), str) and value['storage_code'] in STORAGE_CODES:
        result['storage_code'] = value['storage_code']
    if isinstance(value.get('sqlstate'), str) and re.fullmatch(r'[0-9A-Z]{5}', value['sqlstate']):
        result['sqlstate'] = value['sqlstate']
    for key in ('probe_elapsed_ms', 'probe_queue_ms', 'probe_work_ms'):
        number = value.get(key)
        if type(number) in (int, float) and math.isfinite(number) and 0 <= number <= 1_000_000_000:
            result[key] = number
    if isinstance(value.get('probe_status'), str) and value['probe_status'] in {'queued', 'running', 'late'}:
        result['probe_status'] = value['probe_status']
    return result


# 从异常中提取已知错误类别和失败阶段，统一经过公开字段筛选。
def exception_details(error: Exception, stage: str) -> dict:
    kind = type(error).__name__
    details = {'stage': stage, 'exception_type': kind if kind in EXCEPTIONS else 'Exception'}
    if isinstance(error, SQLAlchemyError):
        original = getattr(error, 'orig', None)
        details['sqlstate'] = getattr(original, 'sqlstate', None) or getattr(original, 'pgcode', None)
    # 仅接受固定的存储错误码，避免暴露任意上游错误文本。
    details['storage_code'] = getattr(error, 'code', None)
    if isinstance(getattr(error, 'probe_timings', None), dict):
        details.update(safe_execution_details(error.probe_timings))
    return safe_execution_details(details)


# 在文件操作边界标记失败步骤，使调用方可区分产物处理阶段并保留安全诊断。
@contextmanager
def artifact_step(stage: str):
    try:
        yield
    except ModelCallError:
        raise
    except Exception as error:
        code = ('TASK_STORAGE_FAILED' if stage == 'artifact_upload' else
                'TASK_PUBLICATION_FAILED' if isinstance(error, SQLAlchemyError) else 'TASK_ARTIFACT_FAILED')
        raise ModelCallError(code, '文件保存未完成，已保留生成检查点，可恢复保存。',
                             details=exception_details(error, stage)) from None


# 为执行阶段的异常补充受限的定位信息，向上游报告可识别的业务错误。
@contextmanager
def execution_step(stage: str):
    try:
        yield
    except ModelCallError:
        raise
    except Exception as error:
        raise ModelCallError('TASK_FAILED', '任务执行未完成，已保留安全故障阶段和检查点。',
                             details=exception_details(error, stage)) from None
