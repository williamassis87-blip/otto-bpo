"""Ciclo do agente operacional.

A cada ciclo o agente executa, em ordem, todas as etapas automáticas:

1. coletar_pasta     importa XML/ZIP da pasta monitorada
2. coletar_email     importa anexos da caixa IMAP
3. analisar          passa pelo BPO Guard notas ainda não analisadas
3b. notinhas         OCR das notinhas recebidas por canais automáticos; revincula itens pendentes
4. consultar_sefaz   situação oficial das notas não verificadas (exige certificado A1)
5. lancar_asura      entrada no Asura das notas APROVADAS (exige conector; ver app/integracoes/asura.py)

Cada etapa roda isolada: um erro numa etapa é registrado e as seguintes
continuam. Etapas sem configuração (sem certificado, sem IMAP, sem conector)
são puladas e aparecem como tal no painel de produtividade. Cada ciclo grava
um registro em `execucoes_agente`.

No PostgreSQL um advisory lock garante um único ciclo por vez; para escalar, o
lançamento no Asura já usa `FOR UPDATE SKIP LOCKED` por nota.
"""
from __future__ import annotations

import json
import logging
import socket
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import guard
from app.config import settings
from app.integracoes import asura
from app.models import ExecucaoAgente, NotaFiscal, SituacaoSefaz, StatusNota, agora

log = logging.getLogger(__name__)
_LOCK_CICLO = 7_310_002


@dataclass
class ResultadoEtapa:
    etapa: str
    processados: int = 0
    erros: int = 0
    ms: int = 0
    pulada: bool = False
    mensagem: str = ""


@dataclass
class Configuracao:
    pasta: Path | None = field(default_factory=lambda: Path(settings.watch_dir) if settings.watch_dir else None)
    email: bool = field(default_factory=lambda: bool(settings.imap_host))
    cliente_sefaz: object | None = field(default_factory=guard.cliente_padrao)
    conector_asura: object | None = field(default_factory=asura.conector_padrao)
    limite_sefaz: int = 200
    limite_lancamentos: int = 200


# ------------------------------------------------------------------ etapas
def etapa_coletar_pasta(db: Session, cfg: Configuracao) -> ResultadoEtapa:
    from app.services.pasta_monitorada import varrer_pasta

    r = ResultadoEtapa("coletar_pasta")
    if not cfg.pasta:
        r.pulada, r.mensagem = True, "WATCH_DIR não configurada"
        return r
    resumo = varrer_pasta(db, cfg.pasta)
    # Arquivo inválido não é falha do agente: entra nas métricas como "arquivo ilegível".
    r.processados = resumo["arquivos"]
    r.mensagem = (f"{resumo['importados']} importada(s), {resumo['duplicados']} duplicada(s), "
                  f"{resumo['erros']} inválido(s)")
    return r


def etapa_coletar_email(db: Session, cfg: Configuracao) -> ResultadoEtapa:
    from app.services.email_imap import buscar_emails

    r = ResultadoEtapa("coletar_email")
    if not cfg.email:
        r.pulada, r.mensagem = True, "IMAP não configurado"
        return r
    mensagens = buscar_emails(db)
    r.processados = sum(m.get("anexos", 0) for m in mensagens)
    r.mensagem = f"{len(mensagens)} e-mail(s)"
    return r


def etapa_analisar(db: Session, cfg: Configuracao) -> ResultadoEtapa:
    r = ResultadoEtapa("analisar")
    ids = db.execute(select(NotaFiscal.id).where(NotaFiscal.status == StatusNota.RECEBIDA)
                     .order_by(NotaFiscal.id).limit(1000)).scalars().all()
    for nid in ids:
        inicio = time.perf_counter()
        nota = db.get(NotaFiscal, nid)
        res = guard.analisar(db, nota, motivo="agente")
        nota.processamento_ms = (nota.processamento_ms or 0) + round((time.perf_counter() - inicio) * 1000)
        db.commit()
        r.processados += 1
        r.erros += bool(res.regras_com_falha)
    return r


def etapa_consultar_sefaz(db: Session, cfg: Configuracao) -> ResultadoEtapa:
    r = ResultadoEtapa("consultar_sefaz")
    if cfg.cliente_sefaz is None:
        r.pulada, r.mensagem = True, "certificado A1 não configurado"
        return r
    ids = db.execute(
        select(NotaFiscal.id).where(
            NotaFiscal.sefaz_situacao.in_((SituacaoSefaz.NAO_VERIFICADA, SituacaoSefaz.ERRO, SituacaoSefaz.INEXISTENTE)),
            NotaFiscal.status.not_in((StatusNota.BLOQUEADA, StatusNota.LANCADA)),
        ).order_by(NotaFiscal.id).limit(cfg.limite_sefaz)
    ).scalars().all()
    for nid in ids:
        inicio = time.perf_counter()
        nota = db.get(NotaFiscal, nid)
        guard.consultar_nota(db, nota, cfg.cliente_sefaz)
        nota.processamento_ms = (nota.processamento_ms or 0) + round((time.perf_counter() - inicio) * 1000)
        db.commit()
        r.processados += 1
        r.erros += nota.consultas_sefaz[0].situacao == SituacaoSefaz.ERRO
    return r


def etapa_lancar_asura(db: Session, cfg: Configuracao) -> ResultadoEtapa:
    r = ResultadoEtapa("lancar_asura")
    if cfg.conector_asura is None:
        from app.models import DocumentoCompra, StatusDocumentoCompra

        aguardando = db.execute(select(NotaFiscal.id).where(NotaFiscal.status == StatusNota.APROVADA)).all()
        aguardando += db.execute(select(DocumentoCompra.id).where(
            DocumentoCompra.status == StatusDocumentoCompra.LIBERADO)).all()
        r.pulada = True
        r.mensagem = f"conector Asura não configurado ({len(aguardando)} documento(s) aprovado(s) aguardando)"
        return r
    res = asura.executar_lancamentos(db, cfg.conector_asura, cfg.limite_lancamentos)
    r.processados, r.erros = res.processadas, res.erros
    r.mensagem = (f"{res.lancadas} lançada(s), {res.rejeitadas} rejeitada(s), {res.incertas} incerta(s), "
                  f"{res.falhas} falha(s), {res.reconciliadas} reconciliada(s), {res.impedidas} impedida(s)")
    return r


def etapa_notinhas(db: Session, cfg: Configuracao) -> ResultadoEtapa:
    """Lê notinhas recebidas por canais automáticos e tenta vincular itens ainda sem produto
    (o catálogo ou os vínculos memorizados podem ter mudado desde a última vez)."""
    from app.models import DocumentoCompra, StatusDocumentoCompra
    from app.notinhas import servico as notinhas
    from app.ocr.motor import disponivel

    r = ResultadoEtapa("notinhas")
    if not disponivel():
        r.pulada, r.mensagem = True, "Tesseract não instalado"
        return r
    recebidas = db.execute(select(DocumentoCompra.id).where(DocumentoCompra.status == StatusDocumentoCompra.RECEBIDO)
                           .order_by(DocumentoCompra.id).limit(50)).scalars().all()
    for did in recebidas:
        doc = db.get(DocumentoCompra, did)
        try:
            notinhas.processar(db, doc, cliente_sefaz=cfg.cliente_sefaz)
            db.commit()
            r.processados += 1
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            log.exception("Notinha %s falhou", did)
            r.erros += 1
            r.mensagem = f"notinha {did}: {exc}"[:200]
    revinculados = 0
    pendentes = db.execute(select(DocumentoCompra).where(DocumentoCompra.status == StatusDocumentoCompra.EM_CONFERENCIA)
                           .limit(200)).scalars().all()
    for doc in pendentes:
        if any(not i.produto_id for i in doc.itens):
            n = notinhas.vincular_produtos(db, doc, somente_pendentes=True)
            if n:
                notinhas.validar(db, doc)
                revinculados += n
    db.commit()
    r.mensagem = r.mensagem or f"{revinculados} item(ns) vinculado(s) automaticamente"
    return r


ETAPAS: list[Callable[[Session, Configuracao], ResultadoEtapa]] = [
    etapa_coletar_pasta, etapa_coletar_email, etapa_analisar, etapa_notinhas, etapa_consultar_sefaz,
    etapa_lancar_asura,
]


# ------------------------------------------------------------------ ciclo
def executar_ciclo(session_factory, cfg: Configuracao | None = None) -> ExecucaoAgente | None:
    """Executa um ciclo completo. Devolve None se outro agente já estiver rodando."""
    cfg = cfg or Configuracao()
    trava = session_factory()
    try:
        if trava.get_bind().dialect.name == "postgresql":
            if not trava.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": _LOCK_CICLO}).scalar():
                log.info("Outro ciclo do agente em execução; este foi pulado.")
                return None
        execucao = ExecucaoAgente(iniciada_em=agora(), host=socket.gethostname()[:100])
        resultados: list[ResultadoEtapa] = []
        for etapa in ETAPAS:
            inicio = time.perf_counter()
            with session_factory() as db:
                try:
                    res = etapa(db, cfg)
                except Exception as exc:  # noqa: BLE001  uma etapa com problema não para o agente
                    db.rollback()
                    log.exception("Etapa %s falhou", etapa.__name__)
                    res = ResultadoEtapa(etapa.__name__.removeprefix("etapa_"), erros=1,
                                         mensagem=f"{type(exc).__name__}: {exc}"[:500])
            res.ms = round((time.perf_counter() - inicio) * 1000)
            resultados.append(res)
        execucao.finalizada_em = agora()
        execucao.etapas = json.dumps([asdict(r) for r in resultados], ensure_ascii=False)
        execucao.processados = sum(r.processados for r in resultados)
        execucao.erros = sum(r.erros for r in resultados)
        execucao.sucesso = execucao.erros == 0
        with session_factory() as db:
            db.add(execucao)
            db.commit()
        return execucao
    finally:
        if trava.get_bind().dialect.name == "postgresql":
            trava.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _LOCK_CICLO})
        trava.close()


def rodar(session_factory, intervalo_s: int = 60) -> None:  # pragma: no cover - laço infinito
    log.info("Agente operacional iniciado (ciclo a cada %ss).", intervalo_s)
    while True:
        try:
            ex = executar_ciclo(session_factory)
            if ex:
                log.info("Ciclo %s: %s item(ns), %s erro(s).", ex.id, ex.processados, ex.erros)
        except Exception:  # noqa: BLE001
            log.exception("Falha inesperada no ciclo do agente")
        time.sleep(intervalo_s)
