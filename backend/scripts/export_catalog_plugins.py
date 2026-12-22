"""将一个旧版组织目录导出到全新的目录，供管理员检查后再按需迁移。

在 backend 运行 python -m scripts.export_catalog_plugins <旧根>/<组织UUID> <新根>。
只处理文件，不连接服务，不修改旧目录，不触发发布。
"""
import argparse
import json
import os
from pathlib import Path
from uuid import UUID

from starlette.exceptions import HTTPException
import yaml

from app.modules import catalog_folders as catalog
from app.services.expert_releases import MEMBER_METHOD_LIMIT
from app.services.local_desktop import directory_files


def _markdown(body, **metadata):
    header = yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False)
    return f'---\n{header}---\n{body}\n'.encode()


def _plugin(item, experts, skills):
    members = [experts[key] for key in item.members]
    private = {key: skills[key] for member in members for key in member.skills}
    if len(private) + len(item.skills) > 20:
        raise ValueError('团队的公共和私有技能合计超过 20 项')
    for member in members:
        if sum(len(skills[key].instructions) for key in member.skills) > MEMBER_METHOD_LIMIT:
            raise ValueError('成员预载技能正文超限')
    manifest = {
        'name': item.key, 'version': '1.0.0', 'displayName': item.name, 'description': item.description,
        'expertType': 'team' if members else 'agent', 'agentName': item.key,
        'agents': [f'./agents/{role.key}.md' for role in [item, *members]],
        'skills': [f'./skills/{key}' for key in private],
        'haigong': {'publicSkills': item.skills},
    }
    if members:
        manifest['teamInfo'] = {'leadAgent': item.key, 'memberAgents': item.members}
        manifest['haigong']['teamExecution'] = item.execution
    files = {'.codebuddy-plugin/plugin.json': (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode()}
    for role in [item, *members]:
        fields = {'name': role.key, 'displayName': role.name, 'profession': role.name, 'description': role.description}
        if role is not item and role.skills:
            fields['skills'] = role.skills
        files[f'agents/{role.key}.md'] = _markdown(role.instructions, **fields)
    for key, skill in private.items():
        # scan 已按旧版顺序把 references 和 templates 正文合入技能规程。
        files[f'skills/{key}/SKILL.md'] = _markdown(skill.instructions, name=key, display_name=skill.name,
                                                    description=skill.description)
    if any(catalog.PRIVATE_FILE.search(part) for path in files for part in path.split('/')):
        raise ValueError('生成的插件包含受限文件名')
    return {f'plugins/{item.key}/{name}': data for name, data in files.items()}


def _public_files(reader, skills):
    """逐文件沿用目录扫描的链接防护。公共技能原件按字节保留，包括换行和 BOM。"""
    files = {}
    for skill in skills.values():
        folder = f'skills/{skill.key}'
        paths = [skill.path]
        for name in reader.children(folder, 3):
            if name in catalog.EXTRA['skill']:
                base = f'{folder}/{name}'
                paths.extend(f'{base}/{file}' for file in reader.children(base, catalog.MAX_RESOURCES))
        for path in paths:
            with reader.disk.protected_parent(reader.base, reader.identity, path) as target:
                with reader.disk.regular_reader(target) as (stream, before):
                    data = stream.read(catalog.MAX_FILE_BYTES + 1)
                    if (len(data) != before.st_size or len(data) > catalog.MAX_FILE_BYTES
                            or reader.disk._version(before) != reader.disk._version(os.fstat(stream.fileno()))):
                        raise ValueError('公共技能文件在读取时发生变化')
                    files[path] = data
    return files


def export_catalog(source: Path, output_root: Path) -> Path:
    source, output_root = source.absolute(), output_root.absolute()
    org = UUID(source.name)
    target = output_root / str(org)
    if (str(org) != source.name or '..' in source.parts or '..' in output_root.parts
            or source.anchor.startswith('\\\\') or output_root.anchor.startswith('\\\\')
            or target.is_relative_to(source) or source.is_relative_to(target)):
        raise ValueError('必须指定独立的旧组织目录和输出根目录')
    if os.path.lexists(target):
        raise FileExistsError('目标组织目录已存在')
    disk = directory_files()
    reader = catalog._Reader(disk, source, disk.directory_identity(source))
    sources = catalog.scan(source.parent, org)
    if not sources or any(item.plugin or item.skill_package for item in sources):
        raise ValueError('仅支持非空的纯旧版目录')
    skills = {item.key: item for item in sources if item.kind == 'skill'}
    experts = {item.key: item for item in sources if item.kind == 'expert'}
    files = _public_files(reader, skills)
    for item in sources:
        if item.kind == 'skill':
            continue
        if set(item.skills) - skills.keys() or set(item.members) - experts.keys():
            raise ValueError('存在未解析的公共技能或成员专家')
        files.update(_plugin(item, experts, skills))
    if catalog.scan(source.parent, org) != sources:
        raise ValueError('导出期间旧版目录发生变化')

    # 只新建目录及文件。通过打开的目录句柄逐层检查，避免写入重定向目标。
    parent = next((path for path in target.parents if os.path.lexists(path)), None)
    if parent is None:
        raise ValueError('找不到可用的本地输出目录')
    with disk.protected_parent(parent, disk.directory_identity(parent),
                               target.relative_to(parent).as_posix(), create=True) as new_dir:
        new_dir.mkdir(mode=0o700)
    identity = disk.directory_identity(target)
    for path, data in files.items():
        with disk.protected_parent(target, identity, path, create=True) as destination:
            with destination.open('xb') as stream:
                stream.write(data)
    exported = catalog.scan(output_root, org)
    if ([(row.kind, row.key) for row in exported] != [(row.kind, row.key) for row in sources]
            or any(row.plugin and row.plugin.parsed['blockers'] for row in exported)):
        raise ValueError('导出校验未通过，请勿发布')
    return target


def main():
    parser = argparse.ArgumentParser(description='导出旧版专家和专家团。不会修改源文件或发布到数据库。')
    parser.add_argument('source', type=Path, help='以组织 UUID 命名的旧版目录')
    parser.add_argument('output_root', type=Path, help='输出根目录，下面不得已存在同名组织目录')
    args = parser.parse_args()
    try:
        export_catalog(args.source, args.output_root)
    except FileExistsError:
        parser.error('拒绝覆盖已有目录或文件，请选择新的输出位置。')
    except (ValueError, OSError, HTTPException):
        parser.error('导出失败。请检查目录、引用和文件权限。不要发布未完成的副本。')
    print('导出及目录扫描校验完成。请核对输出根目录下的同名组织目录，尚未发布。')


if __name__ == '__main__':
    main()
