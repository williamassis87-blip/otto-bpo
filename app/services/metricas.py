"""Indicadores de produtividade do agente operacional.

Definições (as mesmas mostradas na tela, para ninguém interpretar diferente):

- Notas processadas por hora: notas recebidas e processadas pelo agente
  (leitura + BPO Guard) no período ÷ horas do período. Também o pico numa
  única hora e a capacidade estimada (3.600.000 ms ÷ tempo médio por nota).
- % sem intervenção: notas do período em que nenhuma pessoa tratou exceção
  (`intervencoes_humanas == 0`) E que não estão esperando uma (quarentena ou
  lançamento rejeitado/incerto). Confirmação do restaurante e aprovação do BPO
  são obrigatórias por regra e NÃO contam como intervenção.
- Tempo médio por nota: tempo de trabalho automático do agente por nota
  (`processamento_ms`). Separado: tempo de ciclo, da recepção à conclusão
  (lançada ou bloqueada), que inclui espera por pessoas.
- % de erros: (arquivos ilegíveis + falhas técnicas do agente + lançamentos
  rejeitados/incertos + erros de decisão) ÷ arquivos recebidos no período.
  Erro de decisão = nota que o agente deixou passar sem quarentena e que uma
  pessoa depois bloqueou.
- Pendentes de intervenção humana (agora, não no período): notas em quarentena
  + lançamentos rejeitados/incertos. As que aguardam aprovação obrigatória
  aparecem à parte.
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agente.intervencoes import rotulo
from app.models import (
    ArquivoRecebido,
    ConsultaSefaz,
    ExecucaoAgente,
    Intervencao,
    LancamentoAsura,
    NotaFiscal,
    OrigemImportacao,
    ResultadoImportacao,
    SituacaoSefaz,
    StatusLancamento,
    StatusNota,
    agora,
)

PERIODOS = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}
CANAIS_AUTOMATICOS = {OrigemImportacao.PASTA, OrigemImportacao.EMAIL, OrigemImportacao.WHATSAPP, OrigemImportacao.API}


def _utc(v: datetime | None) -> datetime | None:
    return v.replace(tzinfo=timezone.utc) if v is not None and v.tzinfo is None else v


def _pct(parte: int, total: int) -> float | None:
    return round(100 * parte / total, 1) if total else None


def _media(valores: list[float]) -> float | None:
    return round(sum(valores) / len(valores), 1) if valores else None


def pendencias_agora(db: Session) -> dict:
    """Fotografia atual do que depende de pessoas."""
    em_quarentena = db.execute(
        select(func.count(), func.min(NotaFiscal.importado_em)).where(NotaFiscal.status == StatusNota.QUARENTENA)
    ).one()
    lanc = db.execute(
        select(func.count()).select_from(LancamentoAsura)
        .where(LancamentoAsura.status.in_((StatusLancamento.REJEITADO, StatusLancamento.INCERTO)))
    ).scalar()
    obrigatorias = dict(db.execute(
        select(NotaFiscal.status, func.count())
        .where(NotaFiscal.status.in_((StatusNota.AGUARDANDO_RESTAURANTE, StatusNota.AGUARDANDO_BPO)))
        .group_by(NotaFiscal.status)
    ).all())
    automaticas = dict(db.execute(
        select(NotaFiscal.status, func.count())
        .where(NotaFiscal.status.in_((StatusNota.RECEBIDA, StatusNota.APROVADA))).group_by(NotaFiscal.status)
    ).all())
    mais_antiga = _utc(em_quarentena[1])
    return {
        "excecoes": em_quarentena[0] + lanc,
        "quarentena": em_quarentena[0],
        "lancamentos_com_problema": lanc,
        "excecao_mais_antiga_horas": round((agora() - mais_antiga).total_seconds() / 3600, 1) if mais_antiga else None,
        "aguardando_restaurante": obrigatorias.get(StatusNota.AGUARDANDO_RESTAURANTE, 0),
        "aguardando_bpo": obrigatorias.get(StatusNota.AGUARDANDO_BPO, 0),
        "na_fila_do_agente": automaticas.get(StatusNota.RECEBIDA, 0) + automaticas.get(StatusNota.APROVADA, 0),
        "aprovadas_aguardando_asura": automaticas.get(StatusNota.APROVADA, 0),
    }


def calcular(db: Session, periodo: str = "24h", fim: datetime | None = None) -> dict:
    fim = fim or agora()
    inicio = fim - PERIODOS.get(periodo, PERIODOS["24h"])
    horas = (fim - inicio).total_seconds() / 3600

    notas = db.execute(
        select(NotaFiscal.id, NotaFiscal.importado_em, NotaFiscal.processamento_ms, NotaFiscal.intervencoes_humanas,
               NotaFiscal.origem, NotaFiscal.status, NotaFiscal.passou_quarentena, NotaFiscal.concluida_em,
               NotaFiscal.bloqueada_por_id)
        .where(NotaFiscal.importado_em >= inicio, NotaFiscal.importado_em < fim)
    ).all()
    total = len(notas)
    por_hora = Counter(_utc(n.importado_em).replace(minute=0, second=0, microsecond=0) for n in notas)
    ms = [n.processamento_ms for n in notas if n.processamento_ms]
    media_ms = _media(ms)
    lanc_aberto = set(db.execute(
        select(LancamentoAsura.nota_id)
        .where(LancamentoAsura.status.in_((StatusLancamento.REJEITADO, StatusLancamento.INCERTO)))
    ).scalars())
    sem_intervencao = sum(1 for n in notas if not n.intervencoes_humanas and n.status != StatusNota.QUARENTENA
                          and n.id not in lanc_aberto)
    ciclos = [(_utc(n.concluida_em) - _utc(n.importado_em)).total_seconds() / 3600
              for n in notas if n.concluida_em]
    automaticos = sum(1 for n in notas if n.origem in CANAIS_AUTOMATICOS)

    # ---- erros
    arquivos = dict(db.execute(
        select(ArquivoRecebido.resultado, func.count())
        .where(ArquivoRecebido.criado_em >= inicio, ArquivoRecebido.criado_em < fim)
        .group_by(ArquivoRecebido.resultado)
    ).all())
    arquivos_total = sum(arquivos.values())
    ilegiveis = arquivos.get(ResultadoImportacao.ERRO, 0)
    falhas_sefaz = db.execute(
        select(func.count()).select_from(ConsultaSefaz)
        .where(ConsultaSefaz.consultado_em >= inicio, ConsultaSefaz.consultado_em < fim,
               ConsultaSefaz.situacao == SituacaoSefaz.ERRO)
    ).scalar()
    falhas_etapas = db.execute(
        select(func.coalesce(func.sum(ExecucaoAgente.erros), 0))
        .where(ExecucaoAgente.iniciada_em >= inicio, ExecucaoAgente.iniciada_em < fim)
    ).scalar()
    lanc_problema = db.execute(
        select(func.count()).select_from(LancamentoAsura)
        .where(LancamentoAsura.ultima_tentativa_em >= inicio, LancamentoAsura.ultima_tentativa_em < fim,
               LancamentoAsura.status.in_((StatusLancamento.REJEITADO, StatusLancamento.INCERTO)))
    ).scalar()
    erros_decisao = sum(1 for n in notas if n.status == StatusNota.BLOQUEADA and not n.passou_quarentena)
    # As falhas de etapa do agente já incluem as consultas SEFAZ com erro feitas por ele;
    # as consultas manuais com erro entram pela diferença.
    falhas_tecnicas = max(falhas_etapas, falhas_sefaz)
    erros_total = ilegiveis + falhas_tecnicas + lanc_problema + erros_decisao

    interv = db.execute(
        select(Intervencao.tipo, func.count()).where(Intervencao.criado_em >= inicio, Intervencao.criado_em < fim)
        .group_by(Intervencao.tipo).order_by(func.count().desc())
    ).all()

    pendencias = pendencias_agora(db)
    ocr = notinhas(db, inicio, fim)
    pendencias["notinhas_com_excecao"] = ocr["excecoes"]
    pendencias["excecoes"] += ocr["excecoes"]
    return {
        "periodo": periodo,
        "inicio": inicio,
        "fim": fim,
        "notas": total,
        "notas_por_hora": round(total / horas, 1) if horas else None,
        "pico_por_hora": max(por_hora.values()) if por_hora else 0,
        "capacidade_por_hora": round(3_600_000 / media_ms) if media_ms else None,
        "pct_sem_intervencao": _pct(sem_intervencao, total),
        "sem_intervencao": sem_intervencao,
        "com_intervencao": total - sem_intervencao,
        "tempo_medio_ms": media_ms,
        "tempo_medio_ciclo_horas": _media(ciclos),
        "concluidas": len(ciclos),
        "pct_erros": _pct(erros_total, arquivos_total),
        "erros": {
            "total": erros_total,
            "arquivos_ilegiveis": ilegiveis,
            "falhas_tecnicas": falhas_tecnicas,
            "lancamentos_com_problema": lanc_problema,
            "erros_de_decisao": erros_decisao,
            "arquivos_recebidos": arquivos_total,
            "duplicados": arquivos.get(ResultadoImportacao.DUPLICADO, 0),
        },
        "pct_canal_automatico": _pct(automaticos, total),
        "por_canal": Counter(n.origem.value for n in notas).most_common(),
        "intervencoes_por_tipo": [(rotulo(t), q) for t, q in interv],
        "pendencias": pendencias,
        "notinhas": ocr,
        "agente": status_agente(db),
    }


def notinhas(db: Session, inicio: datetime, fim: datetime) -> dict:
    """Indicadores do OCR Fiscal: o quanto da digitação manual a leitura automática eliminou."""
    from app.models import DocumentoCompra, DocumentoCompraItem, StatusDocumentoCompra

    docs = db.execute(select(DocumentoCompra.id, DocumentoCompra.processamento_ms, DocumentoCompra.intervencoes_humanas,
                             DocumentoCompra.status)
                      .where(DocumentoCompra.criado_em >= inicio, DocumentoCompra.criado_em < fim)).all()
    ids = [d.id for d in docs]
    itens = db.execute(select(DocumentoCompraItem.corrigido, DocumentoCompraItem.confianca,
                              DocumentoCompraItem.vinculo_tipo)
                       .where(DocumentoCompraItem.documento_id.in_(ids))).all() if ids else []
    lidos = [i for i in itens if i.confianca is not None]  # itens digitados não têm confiança de OCR
    abertos = db.execute(select(DocumentoCompra).where(DocumentoCompra.status.in_(
        (StatusDocumentoCompra.ERRO_LEITURA, StatusDocumentoCompra.EM_CONFERENCIA)))).scalars().all()
    excecoes = [d for d in abertos if d.status == StatusDocumentoCompra.ERRO_LEITURA or d.divergente
                or any(not i.produto_id for i in d.itens)]
    processadas = [d for d in docs if d.status != StatusDocumentoCompra.RECEBIDO]
    return {
        "documentos": len(docs),
        "itens": len(itens),
        "pct_itens_sem_correcao": _pct(sum(1 for i in lidos if not i.corrigido), len(lidos)),
        "itens_digitados": len(itens) - len(lidos),
        "pct_itens_vinculo_automatico": _pct(sum(1 for i in itens if i.vinculo_tipo in ("memorizado", "ean", "similaridade")),
                                             len(itens)),
        "tempo_medio_ms": _media([d.processamento_ms for d in processadas if d.processamento_ms]),
        "pct_sem_intervencao": _pct(sum(1 for d in processadas if not d.intervencoes_humanas
                                        and d.status != StatusDocumentoCompra.ERRO_LEITURA), len(processadas)),
        "excecoes": len(excecoes),
        "em_conferencia": len(abertos),
    }


def status_agente(db: Session, limite: int = 10) -> dict:
    execucoes = db.execute(select(ExecucaoAgente).order_by(ExecucaoAgente.id.desc()).limit(limite)).scalars().all()
    ultima = execucoes[0] if execucoes else None
    minutos = None
    if ultima and ultima.finalizada_em:
        minutos = round((agora() - _utc(ultima.finalizada_em)).total_seconds() / 60, 1)
    return {
        "ultima": ultima,
        "minutos_desde_ultimo_ciclo": minutos,
        "ativo": minutos is not None and minutos <= 10,
        "etapas_ultimo_ciclo": json.loads(ultima.etapas) if ultima and ultima.etapas else [],
        "execucoes": execucoes,
    }
