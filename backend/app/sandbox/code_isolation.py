"""Provision and verify each task's isolated filesystem and container lifecycle."""
import json
import subprocess
from pathlib import PurePosixPath

from app.sandbox import code_contract as c, code_io as io

# A dedicated holder keeps the named tmpfs mounts alive between stages. It
# never parses task files. The collector starts only after the compute exits.
HOLDER = 'import time; time.sleep(90)'
STAGES = {
    'hold': {'snapshot': False, 'out': False},
    'prepare': {'snapshot': True},
    'inspect': {'snapshot': False, 'work': True},
    'python': {'snapshot': False, 'work': True, 'out': True},
    'collect': {'out': False, 'work': True},
}


def options(kind):
    size, inodes = c.PROFILE['volumes'][kind]
    return {'type': 'tmpfs', 'device': 'tmpfs',
            'o': f'size={size}m,nr_inodes={inodes},mode=0700,uid=65534,gid=65534,nosuid,nodev,noexec'}


def supervisor(stage):
    return c.PROFILE['entrypoint'] if stage == 'hold' else '/usr/bin/timeout'


def argv(stage):
    if stage == 'hold':
        return ['-I', '-B', '-c', HOLDER]
    # The controller enforces lease and wall time across all stages. PID 1
    # also bounds each parser and script if the controller itself disappears.
    args = c.PROFILE['argv'] if stage == 'python' else ['-I', '-B', '-c', io.HELPER, stage]
    return ['--signal=KILL', str(c.PROFILE['timeout_seconds']) + 's', c.PROFILE['entrypoint'], *args]


class Isolation:
    @property
    def desktop(self):
        return bool(self.desktop_pin)

    @property
    def runtime(self):
        return 'runsc' if self.production and not self.desktop else 'runc'

    def verify_node(self):
        daemon = super().verify_node()
        if self.desktop:
            system = json.loads(self.docker('info', '--format', '{{json .OperatingSystem}}', timeout=5).stdout)
            if not self.production or daemon != self.desktop_pin or system != 'Docker Desktop':
                raise RuntimeError('Desktop Docker engine identity mismatch')
        runtimes = json.loads(self.docker('info', '--format', '{{json .Runtimes}}', timeout=5).stdout)
        if self.runtime not in runtimes:
            raise RuntimeError('Required isolated runtime is unavailable')
        if self.production:
            config = runtimes[self.runtime] or {}
            binary = config.get('path') or config.get('Path') or ''
            implementation = config.get('runtimeType') or config.get('RuntimeType')
            runtime_type = 'io.containerd.runc.v2' if self.desktop else 'io.containerd.runsc.v1'
            if PurePosixPath(binary).name != self.runtime and implementation != runtime_type:
                raise RuntimeError('Production runtime is not the approved implementation')
        image = self.inspect('image', self.image)['Config']
        if image.get('Volumes') or image.get('Healthcheck') or image.get('WorkingDir') != '/work':
            raise RuntimeError('Compute image configuration mismatch')
        # Docker CLI may add proxy credentials from a client configuration.
        # Accept only environment entries baked into the approved image.
        self.image_env = tuple(sorted(image.get('Env') or []))
        return daemon

    def resource(self, ident, suffix):
        return f'{self.prefix}-{ident}-{suffix}'

    def names(self, ident):
        return [self.resource(ident, key) for key in (*STAGES, *c.PROFILE['volumes'])]

    def labels(self, ident):
        return ['--label', f'io.haigong.sandbox.attempt={ident}',
                '--label', f'io.haigong.sandbox.ledger={self.ledger_id}']

    def provision(self, ident, kind):
        self.permitted(ident)
        name = self.resource(ident, kind)
        if self.inspect('volume', name) is not None:
            raise RuntimeError('volume name already reserved')
        opts = options(kind)
        arguments = [v for key, value in opts.items() for v in ('--opt', f'{key}={value}')]
        self.docker('volume', 'create', '--driver', 'local', *arguments, *self.labels(ident), name)
        spec = self.inspect('volume', name)
        if (not spec or spec.get('Name') != name or spec.get('Driver') != 'local' or spec.get('Options') != opts
                or not self.owns(spec, 'volume', ident, False)):
            raise RuntimeError('bounded tmpfs volume unavailable')

    def launch_spec(self, ident, stage):
        self.permitted(ident)
        if c.sha(io.HELPER.encode('utf-8')) != c.PROFILE['helper_sha256']:
            raise RuntimeError('helper does not match the approved profile')
        chosen = STAGES[stage]
        name = self.resource(ident, stage)
        interactive = stage in ('prepare', 'inspect', 'collect')
        mounts = []
        for kind, writable in chosen.items():
            volume = self.resource(ident, kind)
            mounts.extend(['--mount', f'type=volume,source={volume},target=/{kind},volume-nocopy'
                           + ('' if writable else ',readonly')])
        self.docker('create', '--name', name, *self.labels(ident), '--runtime=' + self.runtime,
                    '--pull=never', '--network=none', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges:true',
                    '--user', c.PROFILE['user'], '--memory=1g', '--memory-swap=1g', '--cpus=1', '--pids-limit=64',
                    '--log-driver=none', '--ulimit', 'core=0:0', '--ulimit', 'nofile=256:256', '--shm-size=1m',
                    '--ipc=private', '--cgroupns=private', '--workdir=/work', *mounts, '--entrypoint=' + supervisor(stage),
                    *(['--interactive'] if interactive else []), self.image, *argv(stage))
        spec = self.inspect('container', name)
        if not spec:
            raise RuntimeError('missing staged container')
        cfg, host = spec['Config'], spec['HostConfig']
        security = {item.lower().replace('=', ':') for item in host.get('SecurityOpt') or []}
        if (not c.SHA.fullmatch(spec.get('Id', '')) or spec['Image'] != self.image
                or cfg.get('User') != c.PROFILE['user'] or cfg.get('WorkingDir') != '/work'
                or cfg.get('Tty') is not False or cfg.get('OpenStdin') is not interactive
                or cfg.get('Healthcheck') or cfg.get('Entrypoint') != [supervisor(stage)]
                or tuple(sorted(cfg.get('Env') or [])) != getattr(self, 'image_env', ())
                or cfg.get('Cmd') != argv(stage) or spec.get('Path') != supervisor(stage)
                or spec.get('Args') != argv(stage) or not self.owns(spec, 'container', ident, False)
                or host.get('Runtime') != self.runtime or host.get('NetworkMode') != 'none'
                or not host.get('ReadonlyRootfs') or host.get('Privileged') is not False
                or any(host.get(k) for k in ('Binds', 'VolumesFrom', 'CapAdd', 'Devices', 'DeviceRequests',
                                             'DeviceCgroupRules', 'PortBindings', 'Tmpfs', 'GroupAdd', 'ExtraHosts'))
                or host.get('PidMode') or host.get('UTSMode') or host.get('IpcMode') != 'private'
                or host.get('ShmSize') != c.MIB or host.get('CgroupnsMode') != 'private'
                or {cap.upper().removeprefix('CAP_') for cap in host.get('CapDrop') or []} != {'ALL'}
                or security not in ({'no-new-privileges:true'}, {'no-new-privileges'})
                or host.get('PidsLimit') != c.PROFILE['pids'] or host.get('Memory') != c.PROFILE['memory']
                or host.get('MemorySwap') != c.PROFILE['memory'] or host.get('NanoCpus') != c.PROFILE['nano_cpus']
                or host['LogConfig']['Type'] != 'none'):
            raise RuntimeError('container profile mismatch')
        expected = {('/' + k, self.resource(ident, k), writable) for k, writable in chosen.items()}
        actual = {(item['Destination'], item['Name'], item['RW']) for item in spec['Mounts'] if item['Type'] == 'volume'}
        declared = host.get('Mounts') or []
        if (len(spec['Mounts']) != len(expected) or expected != actual or len(declared) != len(expected)
                or any(not (item.get('VolumeOptions') or {}).get('NoCopy') for item in declared)):
            raise RuntimeError('container mount mismatch')
        return spec['Id']

    def process(self, ident, stage, chunks=()):
        key = self.launch_spec(ident, stage)
        self.permitted(ident)
        if stage == 'hold':
            self.docker('start', key)
            state = self.inspect('container', key)['State']
            if state.get('Status') != 'running':
                raise RuntimeError('volume holder failed to start')
            return
        args = [*self.docker_args, 'start', '-a', *(['-i'] if chunks else []), key]
        try:
            data = io.attach(args, stage, chunks, lambda: self.permitted(ident), self.docker_env)
        except io.TaskFailure as error:
            state = self.inspect('container', key)['State']
            if state.get('Status') != 'exited' or state.get('Error'):
                raise RuntimeError('missing container exit evidence') from error
            raise
        state = self.inspect('container', key)['State']
        if state.get('Status') != 'exited' or state.get('ExitCode') != 0 or state.get('OOMKilled') or state.get('Error'):
            raise RuntimeError('failed container exit check')
        self.permitted(ident)
        return data

    def cleanup(self, ident):
        try:
            if self.production and not self.daemon_id:
                return False
            if self.daemon_id and self.docker('info', '--format', '{{.ID}}', timeout=5).stdout.decode().strip() != self.daemon_id:
                return False
            with self.connection() as db:
                if not db.execute('SELECT 1 FROM attempts WHERE id=?', (ident,)).fetchone():
                    return False
            for suffix in ('python', 'collect', 'inspect', 'prepare', 'hold', 'work', 'out', 'snapshot'):
                kind = 'container' if suffix in STAGES else 'volume'
                name = self.resource(ident, suffix)
                spec = self.inspect(kind, name)
                if spec is None:
                    continue
                if not self.owns(spec, kind, ident, False):
                    return False
                args = ('volume', 'rm', name) if kind == 'volume' else ('container', 'rm', '-f', spec['Id'])
                result = self.docker(*args, check=False)
                if result.returncode and b'no such' not in result.stderr.lower():
                    return False
                if self.inspect(kind, name) is not None:
                    return False
            return True
        except (OSError, subprocess.SubprocessError, RuntimeError, KeyError, TypeError, ValueError):
            return False

    def execute(self, ident, manifest, blobs):
        for kind in c.PROFILE['volumes']:
            self.provision(ident, kind)
        self.process(ident, 'hold')
        self.process(ident, 'prepare', io.frames(manifest['blobs'], blobs))
        inputs, _ = self.process(ident, 'inspect', io.frames(manifest['blobs']))
        files, contents = [], []
        if manifest['operation'] == 'python':
            self.process(ident, 'python')
            files, contents = self.process(ident, 'collect', io.frames(manifest['outputs']))
        if self.inspect('container', self.resource(ident, 'hold'))['State']['Status'] != 'running':
            raise RuntimeError('missing volume continuity')
        result = {'inputs': inputs, 'files': files}
        result['sha256'] = c.digest(result)
        c.validate_receipt(manifest, result)
        self.permitted(ident)
        return result, contents
