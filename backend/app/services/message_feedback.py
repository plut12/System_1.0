"""读取回答的当前反馈及操作信息，在重新生成回答时清理旧反馈。"""


# 返回消息当前评价与最近操作成员、时间，供普通及 Agent 回答共用。
def snapshot(message):
    actor = getattr(message, 'feedback_by_id', None)
    changed = getattr(message, 'feedback_updated_at', None)
    return {'feedback': getattr(message, 'feedback', None),
            'feedback_by_id': str(actor) if actor else None,
            'feedback_updated_at': changed.isoformat() if changed else None}


# 在 Agent 重试生成新答案时清除旧评价元数据，避免旧反馈被套用到新内容。
def clear(message):
    message.feedback = message.feedback_by_id = message.feedback_updated_at = None
