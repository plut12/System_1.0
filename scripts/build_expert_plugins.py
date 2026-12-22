"""离线校验并按 WorkBuddy 目录结构打包。不会连接业务服务或执行发布。"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from app.modules.agents import bundled_experts as catalog
from app.modules.workbuddy import packages
from app.services.team_runs import TeamDispatch


def check(source):
    data = source.plugin.archive
    parsed = packages.parse_package(data, source.key + '.zip', source.plugin.parsed['package']['namespace'])
    if parsed['blockers'] or not parsed['supported'] or hashlib.sha256(data).hexdigest() != source.digest:
        raise ValueError(f'插件无法导入或归档内容发生变化 {source.key}')
    files = parsed['files']
    expected = set(parsed['manifest'].get('teamInfo', {}).get('memberAgents', []))
    dispatched = set()
    for role in parsed['agents']:
        if role['is_entry'] and not role['preload_skills']:
            raise ValueError(f'入口没有预载规程 {source.key}')
    for skill in parsed['skills']:
        path = skill['base_path'] + '/references/workflows.json'
        if path in files:
            for branch, value in json.loads(files[path]).items():
                jobs = TeamDispatch.model_validate(value).jobs
                if any(job.member_key not in expected for job in jobs):
                    raise ValueError(f'{source.key} 的 {branch} 包含未知成员')
                dispatched.update(job.member_key for job in jobs)
    if dispatched != expected:
        raise ValueError(f'{source.key} 的派发流程未覆盖所有已声明成员')
    return {'key': source.key, 'name': source.name, 'kind': source.kind, 'sha256': source.digest,
            'files': parsed['package']['file_count'], 'roles': len(parsed['agents']),
            'private_skills': [s['source_name'] for s in parsed['skills']]}


def build(target):
    sources = [item for group in catalog.GROUPS for item in catalog.sources(group)]
    entries = [check(source) for source in sources]
    if len({e['key'] for e in entries}) != len(sources):
        raise ValueError('有重名入口')
    if target:
        target.parent.mkdir(exist_ok=True, parents=True)
        with zipfile.ZipFile(target, 'x') as out:
            for source in sources:
                with zipfile.ZipFile(io.BytesIO(source.plugin.archive)) as package:
                    for name in sorted(package.namelist()):
                        # 使用固定时间戳，同一份源码的完整包可以逐字节核验。
                        info = zipfile.ZipInfo('plugins/' + source.key + '/' + name)
                        out.writestr(info, package.read(name), zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(target) as package:
            if package.testzip() or len(package.namelist()) != sum(e['files'] for e in entries):
                raise ValueError('压缩包内容不完整')
    return entries


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='写入新的 ZIP 文件，省略时只检查')
    entries = build(parser.parse_args().output)
    print(json.dumps(entries, ensure_ascii=False, indent=2))
