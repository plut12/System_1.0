"""Generate the runtime command index from the pinned CLI's offline --help (no auth)."""

import concurrent.futures
import json
import re
import subprocess


def help_text(*args):
    return subprocess.check_output(['lark-cli', *args, '--help'], encoding='utf-8', timeout=10)


def children(*args):
    block = help_text(*args).partition('Available Commands:\n')[2].split('\n\n')[0]
    return re.findall(r'^  ([+\w.-]+)\s+', block, re.MULTILINE)


def inspect(parts):
    text = help_text(*parts)
    risk = re.search(r'^Risk: (read|write|high-risk-write)\s*$', text, re.MULTILINE)
    if not risk or not re.search(r'--as string +[^\n]*\buser\b', text):
        return None
    flags = {}
    for name, gap, spec in re.findall(r'^ +--([\w-]+)( +)([^\n]*)', text, re.MULTILINE):
        # Cobra uses one space before a value placeholder (sometimes a JSON
        # example or the name of a mutually exclusive flag), padding for bools.
        if name == 'json' and gap != ' ':
            continue
        if name in {
            'as',
            'help',
            'yes',
            'format',
            'output',
            'dry-run',
            'page-all',
            'profile',
            'attach',
            'inline',
        }:
            continue
        if re.search(
            r'(?:^|-)(?:file|dir|output|path|dest|local|upload|image|audio|media|video|attachment|script|stdin|webhook|secret|password|env-file)(?:-|$)',
            name,
        ) and name not in ('file-token', 'file-type', 'file-name', 'file-key'):
            continue
        if re.search(
            r'local (?:file|path|image)|cwd-relative|output directory|from disk',
            spec,
            re.IGNORECASE,
        ):
            continue
        flags[name] = 'value' if gap == ' ' else 'switch'
    return (
        ' '.join(parts),
        [
            risk.group(1),
            sorted(k for k in flags if flags[k] == 'value'),
            sorted(k for k in flags if flags[k] == 'switch'),
        ],
    )


def main():
    assert subprocess.check_output(['lark-cli', '--version'], text=True).strip() == 'lark-cli version 1.0.100'
    domains = [
        'approval',
        'apps',
        'attendance',
        'base',
        'calendar',
        'contact',
        'docs',
        'drive',
        'im',
        'mail',
        'markdown',
        'minutes',
        'note',
        'okr',
        'sheets',
        'slides',
        'task',
        'vc',
        'whiteboard',
        'wiki',
    ]
    commands = []
    for domain in domains:
        for cmd in children(domain):
            if cmd.startswith('+'):
                commands.append((domain, cmd))
            else:
                commands.extend((domain, cmd, method) for method in children(domain, cmd))
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        index = dict(item for item in pool.map(inspect, commands) if item)
    assert set(domains) == {name.split()[0] for name in index}, set(domains) - {
        name.split()[0] for name in index
    }
    print(
        '{',
        ',\n'.join(json.dumps(k) + ': ' + json.dumps(index[k]) for k in sorted(index)),
        '}',
        sep='\n',
    )


if __name__ == '__main__':
    main()
