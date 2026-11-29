"""模型密钥使用独立密钥和 AES-256-GCM；密文绑定所属组织及配置行。"""
import base64
import binascii
from uuid import UUID

from Crypto.Cipher import AES
from Crypto.Random import get_random_bytes

from app.core.config import get_settings


class SecretConfigurationError(ValueError):
    pass


# 从配置解析固定长度的模型加密密钥；无效时失败，不生成临时替代密钥。
def encryption_key() -> bytes:
    try:
        key = base64.b64decode(get_settings().model_encryption_key.get_secret_value(), altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        raise SecretConfigurationError("模型密钥加密配置无效") from None
    if len(key) != 32:
        raise SecretConfigurationError("模型密钥加密配置无效")
    return key


# 加密模型凭据并绑定组织与配置 ID，防止把一行密文挪到其他配置使用。
def encrypt_api_key(value: str, org_id: UUID, config_id: UUID) -> str:
    nonce = get_random_bytes(12)
    cipher = AES.new(encryption_key(), AES.MODE_GCM, nonce=nonce)
    cipher.update(f"{org_id}/{config_id}".encode())
    encrypted, tag = cipher.encrypt_and_digest(value.encode())
    return "v1." + base64.urlsafe_b64encode(nonce + tag + encrypted).decode()


# 按相同组织和配置身份验证、解密凭据；失败时不返回不可信明文。
def decrypt_api_key(value: str, org_id: UUID, config_id: UUID) -> str:
    if not value.startswith("v1."):
        raise ValueError("Unknown secret format")
    data = base64.b64decode(value[3:], altchars=b"-_", validate=True)
    cipher = AES.new(encryption_key(), AES.MODE_GCM, nonce=data[:12])
    cipher.update(f"{org_id}/{config_id}".encode())
    return cipher.decrypt_and_verify(data[28:], data[12:28]).decode()
