"""生成本机开发密钥；不打印密码，不覆盖已有配置。"""
import secrets
import base64
from pathlib import Path

root = Path(__file__).resolve().parents[1]
target = root / ".env"
if target.exists():
    content = target.read_text(encoding="utf-8-sig")
    has_key = any(line.partition('=')[0].strip() == 'MODEL_ENCRYPTION_KEY' for line in content.splitlines())
    if not has_key:
        key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
        target.write_text(content.rstrip() + '\nMODEL_ENCRYPTION_KEY=' + key + '\n', encoding="utf-8")
        print("Added model encryption key; existing credentials unchanged.")
    else:
        print(".env already exists; left unchanged.")
else:
    values = {key: secrets.token_urlsafe(24) for key in
              ["POSTGRES_PASSWORD", "APP_DB_PASSWORD", "JWT_SECRET", "REDIS_PASSWORD",
               "MINIO_ROOT_PASSWORD", "MINIO_SECRET_KEY", "MILVUS_PASSWORD", "BOOTSTRAP_ADMIN_PASSWORD"]}
    # 首次安装生成独立登录名。已有配置保留原值。
    values["BOOTSTRAP_ADMIN_USERNAME"] = "owner_" + secrets.token_hex(5)
    values["MODEL_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    content = (root / ".env.example").read_text(encoding="utf-8")
    for key, value in values.items():
        lines = content.splitlines()
        content = "\n".join(f"{key}={value}" if line.startswith(key + "=") else line for line in lines) + "\n"
    content = content.replace("haigong_app:CHANGE_ME", "haigong_app:" + values["APP_DB_PASSWORD"])
    content = content.replace("haigong_owner:CHANGE_ME", "haigong_owner:" + values["POSTGRES_PASSWORD"])
    content = content.replace("redis://:CHANGE_ME", "redis://:" + values["REDIS_PASSWORD"])
    content = content.replace("root:CHANGE_ME", "root:" + values["MILVUS_PASSWORD"])
    target.write_text(content, encoding="utf-8")
    print("Created local .env with random secrets. See BOOTSTRAP_ADMIN_PASSWORD locally to sign in.")

# 添加只能访问队列元数据的凭据，保留已有账号的凭据。
from urllib.parse import urlsplit, urlunsplit
content = target.read_text(encoding='utf-8-sig')
entries = dict(line.split('=', 1) for line in content.splitlines() if '=' in line and not line.startswith('#'))
if not entries.get('MEMORY_WORKER_DATABASE_URL') or 'CHANGE_ME' in entries['MEMORY_WORKER_DATABASE_URL']:
    parsed = urlsplit(entries['DATABASE_URL'])
    password = secrets.token_urlsafe(30)
    host = parsed.netloc.rsplit('@', 1)[-1]
    worker_url = urlunsplit((parsed.scheme, 'haigong_memory_dispatcher:' + password + '@' + host, parsed.path, parsed.query, ''))
    lines = [line for line in content.splitlines() if not line.startswith('MEMORY_WORKER_DATABASE_URL=')]
    target.write_text('\n'.join(lines).rstrip() + '\nMEMORY_WORKER_DATABASE_URL=' + worker_url + '\n', encoding='utf-8')
    print('Added dedicated memory queue credential; existing credentials unchanged.')

content = target.read_text(encoding='utf-8-sig')
entries = dict(line.split('=', 1) for line in content.splitlines() if '=' in line and not line.startswith('#'))
if not entries.get('AGENT_WORKER_DATABASE_URL') or 'CHANGE_ME' in entries['AGENT_WORKER_DATABASE_URL']:
    parsed = urlsplit(entries['DATABASE_URL'])
    agent_password = secrets.token_urlsafe(30)
    host = parsed.netloc.rsplit('@', 1)[-1]
    agent_url = urlunsplit((parsed.scheme, 'haigong_agent_dispatcher:' + agent_password + '@' + host, parsed.path, parsed.query, ''))
    lines = [line for line in content.splitlines() if not line.startswith('AGENT_WORKER_DATABASE_URL=')]
    target.write_text('\n'.join(lines).rstrip() + '\nAGENT_WORKER_DATABASE_URL=' + agent_url + '\n', encoding='utf-8')
    print('Added dedicated Agent queue credential; existing credentials unchanged.')
