"""Recebimento de XMLs por e-mail (IMAP com TLS).

Lê mensagens não lidas da caixa configurada, importa anexos .xml/.zip e marca a
mensagem como lida. O remetente fica registrado em `arquivos_recebidos.remetente`.

Recomendação: use uma caixa exclusiva (ex.: notas@seudominio.com.br) e senha de
aplicativo. Remetente de e-mail pode ser falsificado: ele é só informação, nunca
critério de aprovação.
"""
from __future__ import annotations

import email
import imaplib
import logging
from email.header import decode_header, make_header
from email.message import Message

from sqlalchemy.orm import Session

from app.config import settings
from app.models import OrigemImportacao
from app.services.importacao import ArquivoRecusado, importar_lote

log = logging.getLogger(__name__)


def _decodificar(valor: str | None) -> str:
    if not valor:
        return ""
    try:
        return str(make_header(decode_header(valor)))
    except Exception:  # noqa: BLE001
        return valor


def extrair_anexos(msg: Message) -> list[tuple[str, bytes]]:
    anexos = []
    for parte in msg.walk():
        if parte.get_content_maintype() == "multipart":
            continue
        nome = _decodificar(parte.get_filename())
        if not nome or not nome.lower().endswith((".xml", ".zip")):
            continue
        conteudo = parte.get_payload(decode=True) or b""
        anexos.append((nome, conteudo))
    return anexos


def processar_mensagem(db: Session, bruto: bytes) -> dict:
    msg = email.message_from_bytes(bruto)
    remetente = _decodificar(msg.get("From"))[:300]
    assunto = _decodificar(msg.get("Subject"))[:200]
    anexos = extrair_anexos(msg)
    if not anexos:
        return {"remetente": remetente, "anexos": 0}
    res = importar_lote(
        db, anexos, OrigemImportacao.EMAIL, descricao=f"E-mail: {assunto}", remetente=remetente
    )
    return {"remetente": remetente, "anexos": len(anexos), "importados": res.importados,
            "duplicados": res.duplicados, "erros": res.erros}


def buscar_emails(db: Session, cliente_factory=None) -> list[dict]:
    if not settings.imap_host:
        raise RuntimeError("IMAP_HOST não configurado.")
    factory = cliente_factory or (lambda: imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port))
    cliente = factory()
    resultados = []
    try:
        cliente.login(settings.imap_user, settings.imap_password)
        cliente.select(settings.imap_folder)
        status, dados = cliente.search(None, "UNSEEN")
        if status != "OK":
            return resultados
        for num in dados[0].split():
            status, partes = cliente.fetch(num, "(RFC822)")
            if status != "OK" or not partes or not isinstance(partes[0], tuple):
                continue
            try:
                resultados.append(processar_mensagem(db, partes[0][1]))
            except ArquivoRecusado as exc:
                log.warning("Mensagem %s recusada: %s", num, exc)
                db.rollback()
            cliente.store(num, "+FLAGS", "\\Seen")
    finally:
        try:
            cliente.logout()
        except Exception:  # noqa: BLE001
            pass
    return resultados
