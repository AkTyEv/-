from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class SecretBox:
    """Encrypts sensitive account credentials at rest."""

    def __init__(self, key: str):
        try:
            self._f = Fernet(key.encode())
        except (ValueError, TypeError) as e:
            raise ValueError("ENCRYPTION_KEY must be a valid Fernet key") from e

    def encrypt(self, plain: str) -> str:
        return self._f.encrypt(plain.encode()).decode()

    def decrypt(self, token: str) -> str:
        try:
            return self._f.decrypt(token.encode()).decode()
        except InvalidToken as e:
            raise ValueError("Cannot decrypt secret: wrong ENCRYPTION_KEY") from e
