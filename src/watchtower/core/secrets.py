import base64
import binascii
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class SecretConfigurationError(ValueError):
    """Raised when the encryption master key is missing or invalid."""


def load_master_key(encoded_key: str | None) -> bytes:
    if encoded_key is None:
        raise SecretConfigurationError("WATCHTOWER_MASTER_KEY is required for bearer tools")
    try:
        key = base64.b64decode(encoded_key, validate=True)
    except (binascii.Error, ValueError) as error:
        raise SecretConfigurationError("WATCHTOWER_MASTER_KEY must be valid base64") from error
    if len(key) != 32:
        raise SecretConfigurationError("WATCHTOWER_MASTER_KEY must decode to exactly 32 bytes")
    return key


def encrypt_secret(secret: str, encoded_key: str | None) -> bytes:
    key = load_master_key(encoded_key)
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, secret.encode(), None)


def decrypt_secret(encrypted: bytes, encoded_key: str | None) -> str:
    if len(encrypted) < 12 + 16:
        raise ValueError("Encrypted secret is invalid")
    key = load_master_key(encoded_key)
    nonce, ciphertext = encrypted[:12], encrypted[12:]
    return AESGCM(key).decrypt(nonce, ciphertext, None).decode()
