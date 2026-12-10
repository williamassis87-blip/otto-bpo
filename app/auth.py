"""Autenticação por sessão, perfis de acesso e proteção CSRF."""
from __future__ import annotations

from datetime import timedelta

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.config import settings
from app.database import get_db
from app.models import Perfil, Usuario, agora
from app.security import HASH_FICTICIO, novo_token_csrf, tokens_iguais, verificar_senha


class LoginNecessario(Exception):
    pass


class AcessoNegado(Exception):
    pass


class CsrfInvalido(Exception):
    pass


def ip_cliente(request: Request) -> str | None:
    return request.client.host if request.client else None


def token_csrf(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = novo_token_csrf()
        request.session["csrf"] = token
    return token


async def verificar_csrf(request: Request) -> None:
    """Aceita o token no cabeçalho X-CSRF-Token ou no campo de formulário csrf_token."""
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    enviado = request.headers.get("x-csrf-token")
    if not enviado:
        form = await request.form()
        enviado = form.get("csrf_token")
    if not tokens_iguais(request.session.get("csrf"), enviado):
        raise CsrfInvalido()


def usuario_atual(request: Request, db: Session = Depends(get_db)) -> Usuario:
    uid = request.session.get("uid")
    if not uid:
        raise LoginNecessario()
    usuario = db.get(Usuario, uid)
    if not usuario or not usuario.ativo or request.session.get("v") != _versao_sessao(usuario):
        request.session.clear()
        raise LoginNecessario()
    return usuario


def exigir(*perfis: Perfil):
    def dependencia(usuario: Usuario = Depends(usuario_atual)) -> Usuario:
        if usuario.perfil not in perfis:
            raise AcessoNegado()
        return usuario

    return dependencia


def _versao_sessao(usuario: Usuario) -> str:
    # Muda quando a senha muda: invalida sessões antigas.
    return usuario.senha_hash[-16:]


def autenticar(db: Session, request: Request, email: str, senha: str) -> tuple[Usuario | None, str | None]:
    email = (email or "").strip().lower()
    usuario = db.execute(select(Usuario).where(Usuario.email == email)).scalar_one_or_none()
    ip = ip_cliente(request)
    if usuario is None:
        verificar_senha(senha, HASH_FICTICIO)
        audit.registrar(db, "login.falha", detalhes={"email": email, "motivo": "usuario_inexistente"}, ip=ip)
        db.commit()
        return None, "E-mail ou senha inválidos."

    bloqueado = usuario.bloqueado_ate
    if bloqueado and bloqueado.tzinfo is None:
        from datetime import timezone

        bloqueado = bloqueado.replace(tzinfo=timezone.utc)
    if bloqueado and bloqueado > agora():
        audit.registrar(db, "login.bloqueado", usuario, ip=ip)
        db.commit()
        return None, "Usuário temporariamente bloqueado por excesso de tentativas. Tente mais tarde."

    if not usuario.ativo or not verificar_senha(senha, usuario.senha_hash):
        usuario.falhas_login += 1
        if usuario.falhas_login >= settings.max_login_failures:
            usuario.bloqueado_ate = agora() + timedelta(minutes=settings.lockout_minutes)
            usuario.falhas_login = 0
        audit.registrar(db, "login.falha", usuario, detalhes={"motivo": "senha_ou_inativo"}, ip=ip)
        db.commit()
        return None, "E-mail ou senha inválidos."

    usuario.falhas_login = 0
    usuario.bloqueado_ate = None
    usuario.ultimo_login = agora()
    audit.registrar(db, "login.sucesso", usuario, ip=ip)
    db.commit()
    request.session.clear()
    request.session["uid"] = usuario.id
    request.session["v"] = _versao_sessao(usuario)
    request.session["csrf"] = novo_token_csrf()
    return usuario, None
