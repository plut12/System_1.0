"""查询共享或独立执行队列的 Worker 在线状态，供运行创建与健康检查使用。"""

EXECUTION_WORKERS = ('agent-worker', 'manuscript-worker', 'task-worker')


# 同时兼容组合队列和专用队列的心跳键，缓存不可用时报告执行器离线。
def executor_worker_online(cache, executor: str) -> bool:
    dedicated = 'task-worker' if executor == 'workbuddy' else 'manuscript-worker'
    try:
        return bool(cache.get('hg:v1:agent-worker:heartbeat') or cache.get(f'hg:v1:{dedicated}:heartbeat'))
    except Exception:
        return False


def combined_execution_online(heartbeats: dict[str, bool]) -> bool:
    """两个队列都存在消费者时，才能报告组合执行能力在线。"""
    return bool(heartbeats.get('agent-worker') or
                (heartbeats.get('manuscript-worker') and heartbeats.get('task-worker')))
