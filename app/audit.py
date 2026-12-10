"""Registro de auditoria com cadeia de hashes (detecção de adulteração)."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import AuditLog, Usuario, agora

GENESIS = "0" * 64
_LOCK_ID = 7_310_001  # chave do advisory lock que serializa a cadeia no PostgreSQL


def _calcular_hash(anterior: str, criado_em: datetime, usuario_id, acao, entidade, entidade_id, detalhes, ip) -> str:
    if criado_em.tzinfo is None:  # SQLite não guarda fuso: valores são UTC
        criado_em = criado_em.replace(tzinfo=timezone.utc)
    momento = criado_em.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = json.dumps(
        [anterior, momento, usuario_id, acao, entidade, entidade_id, detalhes, ip],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def registrar(
    db: Session,
    acao: str,
    usuario: Usuario | None = None,
    entidade: str | None = None,
    entidade_id: Any = None,
    detalhes: dict | None = None,
    ip: str | None = None,
) -> AuditLog:
    """Adiciona um registro à sessão atual. O commit é responsabilidade de quem chama,
    para que a ação e o log sejam gravados na mesma transação."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_ID})
    db.flush()
    ultimo = db.execute(select(AuditLog.hash).order_by(AuditLog.id.desc()).limit(1)).scalar()
    anterior = ultimo or GENESIS
    criado_em = agora().replace(microsecond=0)
    det = json.dumps(detalhes, ensure_ascii=False, sort_keys=True, default=str) if detalhes else None
    ent_id = str(entidade_id) if entidade_id is not None else None
    usuario_id = usuario.id if usuario else None
    registro = AuditLog(
        criado_em=criado_em,
        usuario_id=usuario_id,
        usuario_email=usuario.email if usuario else None,
        acao=acao,
        entidade=entidade,
        entidade_id=ent_id,
        detalhes=det,
        ip=ip,
        hash_anterior=anterior,
        hash=_calcular_hash(anterior, criado_em, usuario_id, acao, entidade, ent_id, det, ip),
    )
    db.add(registro)
    db.flush()
    return registro


def verificar_cadeia(db: Session) -> tuple[bool, int | None]:
    """Retorna (íntegra, id_do_primeiro_registro_com_problema)."""
    anterior = GENESIS
    for reg in db.execute(select(AuditLog).order_by(AuditLog.id)).scalars():
        esperado = _calcular_hash(
            anterior, reg.criado_em, reg.usuario_id, reg.acao, reg.entidade, reg.entidade_id, reg.detalhes, reg.ip
        )
        if reg.hash_anterior != anterior or reg.hash != esperado:
            return False, reg.id
        anterior = reg.hash
    return True, None
