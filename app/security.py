"""Senhas (scrypt da biblioteca padrão) e tokens CSRF."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

_N, _R, _P, _DKLEN = 2**14, 8, 1, 64


def hash_senha(senha: str) -> str:
    if len(senha) < 10:
        raise ValueError("A senha deve ter pelo menos 10 caracteres.")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(senha.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN)
    return "scrypt${}${}${}${}${}".format(
        _N, _R, _P, base64.b64encode(salt).decode(), base64.b64encode(dk).decode()
    )


def verificar_senha(senha: str, armazenado: str) -> bool:
    try:
        algoritmo, n, r, p, salt_b64, dk_b64 = armazenado.split("$")
        if algoritmo != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        esperado = base64.b64decode(dk_b64)
        dk = hashlib.scrypt(
            senha.encode(), salt=salt, n=int(n), r=int(r), p=int(p), dklen=len(esperado)
        )
        return hmac.compare_digest(dk, esperado)
    except (ValueError, TypeError):
        return False


# Hash fictício para gastar o mesmo tempo quando o usuário não existe
# (evita descobrir e-mails cadastrados pelo tempo de resposta).
HASH_FICTICIO = hash_senha("senha-ficticia-para-tempo-constante")


def novo_token_csrf() -> str:
    return secrets.token_urlsafe(32)


def tokens_iguais(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a, b)
