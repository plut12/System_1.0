"""Identify the imported paper-reading expert and its completed attachment reads."""


def enabled(expert):
    expert = expert or {}
    package = expert.get('package') or {}
    return (expert.get('executor_key') == 'workbuddy'
            and package.get('name') == package.get('agent_name') == 'lab-close-reading')


def fully_read(attachments, progress):
    completed = {(item['file_id'], item['sha256']) for item in progress if item['complete']}
    return bool(attachments) and all(
        item.get('sha256') and (item['id'], item['sha256']) in completed for item in attachments)
