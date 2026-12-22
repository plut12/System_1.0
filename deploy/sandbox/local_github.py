"""Configure the local desktop GitHub App without storing plaintext in a file."""

import ctypes as ct
import getpass
import json
import os
import re
import sys
import warnings
from pathlib import Path

CLIENT = 'HAIGONG_GITHUB_CLIENT_ID'
SECRET = 'HAIGONG_GITHUB_CLIENT_SECRET'
REDIRECT = 'HAIGONG_GITHUB_REDIRECT_URI'
ORIGIN = 'https://haigong.localhost:18443'
CALLBACK = ORIGIN + '/integrations/callback'
FILE = 'github-app.dpapi'
SERVICES = ('api', 'agent-worker')


class _Blob(ct.Structure):
    _fields_ = [('size', ct.c_uint32), ('data', ct.c_void_p)]


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    """Use UI_FORBIDDEN and the default current-user scope. Never set LOCAL_MACHINE."""
    if os.name != 'nt' or not data:
        raise ValueError('Windows DPAPI unavailable')
    crypt = ct.WinDLL('crypt32')
    call = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    ptr = ct.POINTER(_Blob)
    call.argtypes = [ptr, ct.c_void_p, ptr, ct.c_void_p, ct.c_void_p, ct.c_uint32, ptr]
    call.restype = ct.c_int
    free = ct.WinDLL('kernel32').LocalFree
    free.argtypes = [ct.c_void_p]
    free.restype = ct.c_void_p
    source = ct.create_string_buffer(data)
    incoming = _Blob(len(data), ct.addressof(source))
    output = _Blob()
    try:
        if not call(ct.byref(incoming), None, None, None, None, 1, ct.byref(output)):
            raise ValueError('DPAPI operation failed')
        return ct.string_at(output.data, output.size)
    finally:
        ct.memset(source, 0, len(source))
        if output.data:
            ct.memset(output.data, 0, output.size)
            free(output.data)


def _validated(values: dict) -> dict[str, str]:
    if not (
        isinstance(values, dict) and values.keys() == {CLIENT, SECRET}
        and isinstance(values[CLIENT], str) and isinstance(values[SECRET], str)
        and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}', values[CLIENT])
        and not values[CLIENT].isdigit()
        and re.fullmatch(r'[\x21-\x7e]{1,8192}', values[SECRET])
    ):
        raise ValueError('Invalid GitHub App configuration')
    return values


def settings(state: Path) -> dict[str, str]:
    """Missing means unconfigured. Unreadable or damaged records fail closed."""
    try:
        with (state / FILE).open('rb') as src:
            raw = src.read(65537)
    except FileNotFoundError:
        return {}
    try:
        if len(raw) > 65536:
            raise ValueError
        return _validated(json.loads(_dpapi(raw, protect=False)))
    except (ValueError, OSError, RecursionError):
        raise RuntimeError('无法验证 GitHub App 配置，请使用原 Windows 账号并核对加密文件。') from None


def _prompt() -> dict[str, str]:
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        return _validated({
            CLIENT: getpass.getpass('Client ID（隐藏输入） ').strip(),
            SECRET: getpass.getpass('Client secret（隐藏输入） ').strip(),
        })


def configure(local):
    cfg = local.verify_local()
    if not cfg.get('code', {}).get('web_tls'):
        raise SystemExit('请先部署海工本机 HTTPS。')
    if any(os.environ.get(k) for k in (CLIENT, SECRET)) or os.environ.get(REDIRECT, CALLBACK) != CALLBACK:
        raise SystemExit('当前进程已有 GitHub 配置，请先核对配置来源。')
    values = settings(local.STATE)
    print('请核对 GitHub App 回调地址', CALLBACK)
    if not values:
        print('将首次保存本机当前 Windows 用户的 DPAPI 加密配置。')
    else:
        print('将重新应用已有加密配置。')
    print('仅更新本机 api 和 agent-worker，服务会短暂中断。请确认没有进行中的任务。')
    print('Docker 管理员可以读取容器环境。组织开放范围和个人授权仍需另行确认。')
    if input('确认继续请输入 APPLY，其他输入取消 ').strip() != 'APPLY':
        print('已取消。')
        return
    if not values:
        try:
            values = _prompt()
        except ValueError:
            raise SystemExit('格式无效，未保存。请使用 Client ID 和 Client secret，勿填写数字 App ID。') from None
        blob = _dpapi(json.dumps(values).encode('utf-8'), protect=True)
        with (local.STATE / FILE).open('xb') as dst:
            dst.write(blob)
        if settings(local.STATE) != values:
            raise RuntimeError('Stored GitHub App mismatch')
    services = local.business(cfg)['services']
    for role in SERVICES:
        env = services[role]['environment']
        expected = {**values, REDIRECT: CALLBACK}
        if (any(env.get(k) != v.replace('$', '$$') for k, v in expected.items())
                or ORIGIN not in json.loads(env['ALLOWED_ORIGINS'])):
            raise RuntimeError('GitHub App service settings mismatch')
    local.compose(cfg, 'business', 'up', '-d', '--no-deps', '--no-build', '--pull', 'never',
                  '--wait', '--wait-timeout', '180', *SERVICES)
    print('两个服务均已就绪。请在海工「接入管理」核对成员、动作和模型，再由本人进行 GitHub 授权。')


if __name__ == '__main__':
    if len(sys.argv) != 1 or not sys.stdin.isatty() or os.name != 'nt':
        raise SystemExit('请在 Windows 交互式终端无参数运行本命令。')
    try:
        import local_windows

        configure(local_windows)
    except (KeyboardInterrupt, EOFError):
        raise SystemExit('操作中断，请核对服务状态。') from None
    except Exception:  # noqa: BLE001 - do not expose configuration errors containing secrets
        raise SystemExit('配置未完成。请核对本机部署、加密配置和容器状态，已有加密文件不会被覆盖。') from None
