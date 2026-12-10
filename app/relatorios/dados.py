"""Visão unificada dos documentos (NF-e XML + notinhas) com as definições usadas em todos os relatórios.

Definições (as mesmas exibidas na tela, em "Como calculamos"):

- Recebido: documento que entrou no Otto no período (NF-e: `importado_em`; notinha: `criado_em`).
  Duplicados NÃO entram: XML repetido é recusado na importação (fica só em `arquivos_recebidos`) e a
  notinha marcada como duplicada de outra (mesma chave de acesso ou compra já importada pelo XML) é
  contada à parte, em Divergências.
- Processado: o agente concluiu a leitura e a análise (NF-e: `analisada_em` preenchido; notinha: leitura
  concluída, isto é, saiu de "recebido" e não está em "erro de leitura").
- Aprovado: passou pela aprovação do BPO (etapa 2). NF-e: status aprovada ou lançada; notinha: aprovada,
  liberada ou lançada.
- Lançado: o Asura confirmou a entrada (`lancamentos_asura.status = lancado`). Sem essa confirmação o
  documento não é contado como lançado, qualquer que seja o status.
- Rejeitado: NF-e bloqueada ou notinha recusada.
- Pendente: recebido no período e ainda não lançado nem rejeitado.
- Etapa atual / permanência: medida desde o último marco registrado da etapa (ver `_etapa_nfe` e
  `_etapa_notinha`).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.guard.catalogo import titulo as titulo_ocorrencia
from app.models import (
    AuditLog,
    DocumentoCompra,
    LancamentoAsura,
    NivelRisco,
    NotaFiscal,
    OrigemImportacao,
    StatusDocumentoCompra,
    StatusLancamento,
    StatusNota,
)
from app.relatorios.filtros import Filtro, utc

CANAIS_AUTOMATICOS = {OrigemImportacao.PASTA, OrigemImportacao.EMAIL, OrigemImportacao.WHATSAPP, OrigemImportacao.API}
ORIGEM_LABEL = {
    OrigemImportacao.UPLOAD: "Upload manual",
    OrigemImportacao.PASTA: "Pasta monitorada",
    OrigemImportacao.EMAIL: "E-mail",
    OrigemImportacao.WHATSAPP: "WhatsApp",
    OrigemImportacao.API: "API",
}
# Ocorrências do BPO Guard que são divergência de valores
CODIGOS_VALOR = {"ITEM_VALOR_DIVERGENTE", "SOMA_ITENS_DIVERGENTE", "TOTAL_COMPONENTE_DIVERGENTE",
                 "TOTAL_NOTA_DIVERGENTE", "PRECO_FORA_DA_FAIXA"}
CODIGOS_POSSIVEL_DUPLICIDADE = {"POSSIVEL_DUPLICIDADE", "POSSIVEL_DUPLICIDADE_VALOR", "XML_DIVERGENTE_MESMA_CHAVE"}
# Avisos da notinha que significam "esta compra já entrou": não é entrada nova
AVISOS_DUPLICADO = {"DUPLICADA_CHAVE", "JA_IMPORTADA_XML"}
LANC_PROBLEMA = {StatusLancamento.REJEITADO, StatusLancamento.INCERTO, StatusLancamento.ERRO}
LANC_LABEL = {
    StatusLancamento.REJEITADO: "Lançamento rejeitado pelo Asura",
    StatusLancamento.INCERTO: "Lançamento incerto no Asura (reconciliar)",
    StatusLancamento.ERRO: "Falha técnica antes do envio ao Asura",
}
# Ações da auditoria que não são tratamento do documento (só consulta)
ACOES_SO_LEITURA = {"nota.download_xml"}

ETAPAS = {
    "aguardando_processamento": "Aguardando processamento",
    "em_conferencia": "Em conferência do BPO",
    "erro": "Com erro",
    "aguardando_restaurante": "Aguardando confirmação do restaurante",
    "aguardando_bpo": "Aguardando aprovação do BPO",
    "aguardando_lancamento": "Aprovado, aguardando entrada no Asura",
    "lancado": "Lançado no Asura",
    "rejeitado": "Rejeitado",
}
ETAPAS_ABERTAS = ("aguardando_processamento", "em_conferencia", "erro", "aguardando_restaurante", "aguardando_bpo",
                  "aguardando_lancamento")
# Quem precisa agir em cada etapa aberta (nunca misturar restaurante com BPO)
RESPONSAVEL = {
    "aguardando_processamento": "agente",
    "em_conferencia": "bpo",
    "erro": "bpo",
    "aguardando_restaurante": "restaurante",
    "aguardando_bpo": "bpo",
    "aguardando_lancamento": "bpo",
}


@dataclass
class Doc:
    tipo: str  # "nfe" | "notinha"
    id: int
    rotulo: str
    url: str
    restaurante_id: int | None
    restaurante: str
    fornecedor: str
    fornecedor_doc: str | None
    valor: Decimal | None
    recebido_em: datetime
    origem: OrigemImportacao
    status_label: str
    etapa: str
    entrou_etapa_em: datetime | None
    processado: bool
    aprovado: bool
    aprovado_em: datetime | None
    confirmado_em: datetime | None
    lancado: bool
    lancado_em: datetime | None
    rejeitado: bool
    duplicado: bool
    duplicado_de: str | None
    erro_leitura: bool
    divergencia_valor: bool
    possivel_duplicidade: bool
    suspeito: bool
    com_intervencao: bool
    intervencoes: int
    processamento_ms: int
    ocorrencias: list[str] = field(default_factory=list)
    motivos: list[tuple[str, str]] = field(default_factory=list)  # pendência atual: (chave, rótulo)
    itens_total: int = 0
    itens_lidos_ocr: int = 0
    itens_corrigidos: int = 0
    itens_vinculo_automatico: int = 0

    @property
    def chave(self) -> str:
        return f"{self.tipo}:{self.id}"

    @property
    def tipo_label(self) -> str:
        return "NF-e (XML)" if self.tipo == "nfe" else "Notinha"

    @property
    def etapa_label(self) -> str:
        return ETAPAS.get(self.etapa, self.etapa)

    @property
    def automatico(self) -> bool:
        return self.origem in CANAIS_AUTOMATICOS

    @property
    def origem_label(self) -> str:
        return ORIGEM_LABEL.get(self.origem, str(self.origem))

    @property
    def pendente(self) -> bool:
        return not self.lancado and not self.rejeitado

    @property
    def aberto(self) -> bool:
        return self.etapa in ETAPAS_ABERTAS

    @property
    def historico_url(self) -> str:
        return f"/relatorios/historico/{self.tipo}/{self.id}"


def _max(*valores):
    v = [utc(x) for x in valores if x is not None]
    return max(v) if v else None


def _json(texto: str | None) -> list:
    try:
        v = json.loads(texto) if texto else []
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


# ------------------------------------------------------------------ NF-e
def _etapa_nfe(n: NotaFiscal) -> tuple[str, datetime | None, list[tuple[str, str]]]:
    s, lanc = n.status, n.lancamento
    marco = _max(n.importado_em, n.analisada_em, n.quarentena_liberada_em)
    if s == StatusNota.LANCADA:
        return "lancado", utc(n.concluida_em), []
    if s == StatusNota.BLOQUEADA:
        return "rejeitado", utc(n.bloqueada_em or n.concluida_em), []
    if lanc is not None and lanc.status in LANC_PROBLEMA:
        return "erro", _max(lanc.ultima_tentativa_em, lanc.criado_em), [(f"lanc:{lanc.status.value}", LANC_LABEL[lanc.status])]
    if s == StatusNota.RECEBIDA:
        return "aguardando_processamento", utc(n.importado_em), [("agente", "Aguardando análise do agente")]
    if s == StatusNota.QUARENTENA:
        pend = sorted({o.codigo for o in n.ocorrencias if not o.resolvida})
        motivos = [(f"oc:{c}", titulo_ocorrencia(c)) for c in pend] or [("quarentena", "Quarentena do BPO Guard")]
        if n.restaurante_id is None and not any(c == "DESTINATARIO_DESCONHECIDO" for c in pend):
            motivos.append(("sem_restaurante", "Restaurante não identificado"))
        return "em_conferencia", _max(n.analisada_em, n.importado_em), motivos
    if s == StatusNota.AGUARDANDO_RESTAURANTE:
        return "aguardando_restaurante", marco, [("confirmacao_restaurante", "Aguardando confirmação do restaurante")]
    if s == StatusNota.AGUARDANDO_BPO:
        return "aguardando_bpo", marco, [("aprovacao_bpo", "Aguardando aprovação do BPO")]
    # APROVADA: aguardando o agente executar a entrada (depende do conector do Asura)
    return "aguardando_lancamento", _max(marco, lanc.criado_em if lanc else None), [
        ("asura", "Aguardando entrada no Asura")]


def _doc_nfe(n: NotaFiscal) -> Doc:
    etapa, desde, motivos = _etapa_nfe(n)
    lanc = n.lancamento
    validas = [o for o in n.ocorrencias if not o.superada]
    codigos = sorted({o.codigo for o in validas})
    restaurante = n.restaurante.nome if n.restaurante else "Sem restaurante identificado"
    return Doc(
        tipo="nfe", id=n.id, rotulo=f"NF-e {n.numero}/{n.serie}", url=f"/notas/{n.id}",
        restaurante_id=n.restaurante_id, restaurante=restaurante,
        fornecedor=n.fornecedor.razao_social if n.fornecedor else n.emitente_razao_social,
        fornecedor_doc=n.emitente_cnpj, valor=n.valor_total, recebido_em=utc(n.importado_em), origem=n.origem,
        status_label=n.status_label, etapa=etapa, entrou_etapa_em=desde,
        processado=n.analisada_em is not None,
        aprovado=n.status in (StatusNota.APROVADA, StatusNota.LANCADA),
        aprovado_em=None,  # a aprovação das NF-e (Fase 4) ainda não grava data/aprovador
        confirmado_em=None,
        lancado=lanc is not None and lanc.status == StatusLancamento.LANCADO,
        lancado_em=utc(lanc.concluido_em) if lanc is not None and lanc.status == StatusLancamento.LANCADO else None,
        rejeitado=n.status == StatusNota.BLOQUEADA,
        duplicado=False, duplicado_de=None, erro_leitura=False,
        divergencia_valor=any(c in CODIGOS_VALOR for c in codigos),
        possivel_duplicidade=any(c in CODIGOS_POSSIVEL_DUPLICIDADE for c in codigos),
        suspeito=bool(n.passou_quarentena) or n.nivel_risco in (NivelRisco.ALTO, NivelRisco.CRITICO),
        com_intervencao=bool(n.intervencoes_humanas) or n.status == StatusNota.QUARENTENA
        or (lanc is not None and lanc.status in (StatusLancamento.REJEITADO, StatusLancamento.INCERTO)),
        intervencoes=n.intervencoes_humanas or 0, processamento_ms=n.processamento_ms or 0,
        ocorrencias=codigos, motivos=motivos,
    )


# ------------------------------------------------------------------ notinhas
def _etapa_notinha(d: DocumentoCompra, marcos: dict[str, datetime]) -> tuple[str, datetime | None, list]:
    s, lanc = d.status, d.lancamento
    S = StatusDocumentoCompra
    if s == S.LANCADO:
        return "lancado", utc(d.concluido_em), []
    if s == S.RECUSADO:
        return "rejeitado", utc(d.recusado_em or d.concluido_em), []
    if lanc is not None and lanc.status in LANC_PROBLEMA:
        return "erro", _max(lanc.ultima_tentativa_em, lanc.criado_em), [(f"lanc:{lanc.status.value}", LANC_LABEL[lanc.status])]
    if s == S.RECEBIDO:
        return "aguardando_processamento", utc(d.criado_em), [("agente", "Aguardando leitura do agente")]
    if s == S.ERRO_LEITURA:
        return "erro", _max(marcos.get("notinha.erro_leitura"), d.processado_em, d.criado_em), [
            ("erro_leitura", "Falha na leitura (OCR)")]
    if s == S.EM_CONFERENCIA:
        motivos = []
        if _json(d.divergencias):
            motivos.append(("divergencia_valor", "Diferença de valores"))
        if any(not i.produto_id for i in d.itens):
            motivos.append(("sem_vinculo", "Produto sem vínculo com o Asura"))
        if any(a.get("nivel") == "bloqueio" for a in _json(d.avisos)):
            motivos.append(("bloqueio_validacao", "Impedimento na validação fiscal/antifraude"))
        return "em_conferencia", _max(d.processado_em, d.criado_em), motivos or [("conferencia", "Conferência do BPO")]
    if s == S.AGUARDANDO_RESTAURANTE:
        return "aguardando_restaurante", _max(marcos.get("notinha.confirmacao_solicitada"), d.processado_em), [
            ("confirmacao_restaurante", "Aguardando confirmação do restaurante")]
    if s == S.AGUARDANDO_BPO:
        return "aguardando_bpo", utc(d.confirmado_em), [("aprovacao_bpo", "Aguardando aprovação do BPO")]
    if s == S.APROVADO:
        return "aguardando_lancamento", utc(d.aprovado_em), [("liberacao", "Aprovada, aguardando liberação pelo BPO")]
    return "aguardando_lancamento", _max(marcos.get("notinha.liberada_asura"), d.aprovado_em), [
        ("asura", "Aguardando entrada no Asura")]


def _doc_notinha(d: DocumentoCompra, marcos: dict[str, datetime], com_erro_leitura: bool) -> Doc:
    S = StatusDocumentoCompra
    etapa, desde, motivos = _etapa_notinha(d, marcos)
    lanc = d.lancamento
    avisos = _json(d.avisos)
    codigos_aviso = {a.get("codigo") for a in avisos}
    # Duas fotos da mesma compra apontam uma para a outra: a primeira recebida é a entrada, a seguinte é a duplicada.
    # Compra que já entrou pelo XML (nota_fiscal_id) é sempre duplicada.
    duplicado = (("JA_IMPORTADA_XML" in codigos_aviso and bool(d.nota_fiscal_id))
                 or ("DUPLICADA_CHAVE" in codigos_aviso and bool(d.duplicado_de_id) and d.duplicado_de_id < d.id))
    lidos = [i for i in d.itens if i.confianca is not None]
    nome = d.estabelecimento or "Estabelecimento não identificado"
    return Doc(
        tipo="notinha", id=d.id, rotulo=f"Notinha #{d.id}" + (f" · nº {d.numero}" if d.numero else ""),
        url=f"/notinhas/{d.id}", restaurante_id=d.restaurante_id,
        restaurante=d.restaurante.nome if d.restaurante else "—", fornecedor=nome, fornecedor_doc=d.cnpj_emitente,
        valor=d.valor_total, recebido_em=utc(d.criado_em), origem=d.origem, status_label=d.status_label,
        etapa=etapa, entrou_etapa_em=desde,
        processado=d.status not in (S.RECEBIDO, S.ERRO_LEITURA),
        aprovado=d.aprovado_em is not None and d.status in (S.APROVADO, S.LIBERADO, S.LANCADO),
        aprovado_em=utc(d.aprovado_em), confirmado_em=utc(d.confirmado_em),
        lancado=lanc is not None and lanc.status == StatusLancamento.LANCADO,
        lancado_em=utc(lanc.concluido_em) if lanc is not None and lanc.status == StatusLancamento.LANCADO else None,
        rejeitado=d.status == S.RECUSADO,
        duplicado=duplicado,
        duplicado_de=(f"Notinha #{d.duplicado_de_id}" if d.duplicado_de_id else f"NF-e (nota #{d.nota_fiscal_id})")
        if duplicado else None,
        erro_leitura=com_erro_leitura or d.status == S.ERRO_LEITURA,
        divergencia_valor=d.status != S.RECEBIDO and bool(_json(d.divergencias)),
        possivel_duplicidade="POSSIVEL_DUPLICADA" in codigos_aviso,
        suspeito=any(a.get("nivel") == "bloqueio" for a in avisos),
        com_intervencao=bool(d.intervencoes_humanas) or d.status == S.ERRO_LEITURA
        or (lanc is not None and lanc.status in (StatusLancamento.REJEITADO, StatusLancamento.INCERTO)),
        intervencoes=d.intervencoes_humanas or 0, processamento_ms=d.processamento_ms or 0,
        ocorrencias=sorted(c for c in codigos_aviso if c), motivos=motivos,
        itens_total=len(d.itens), itens_lidos_ocr=len(lidos), itens_corrigidos=sum(1 for i in lidos if i.corrigido),
        itens_vinculo_automatico=sum(1 for i in d.itens if i.vinculo_tipo in ("memorizado", "ean", "similaridade")),
    )


# ------------------------------------------------------------------ carregamento
def ids_do_operador(db: Session, operador_id: int) -> tuple[set[int], set[int]]:
    """Documentos em que o operador agiu (auditoria) ou que ele mesmo importou/enviou."""
    linhas = db.execute(select(AuditLog.entidade, AuditLog.entidade_id).where(
        AuditLog.usuario_id == operador_id, AuditLog.entidade.in_(("nota_fiscal", "documento_compra")),
        AuditLog.acao.not_in(ACOES_SO_LEITURA))).all()
    nfe = {int(i) for e, i in linhas if e == "nota_fiscal" and i and i.isdigit()}
    notinhas = {int(i) for e, i in linhas if e == "documento_compra" and i and i.isdigit()}
    nfe |= set(db.execute(select(NotaFiscal.id).where(NotaFiscal.importado_por_id == operador_id)).scalars())
    notinhas |= set(db.execute(select(DocumentoCompra.id).where(DocumentoCompra.enviado_por_id == operador_id)).scalars())
    return nfe, notinhas


def carregar(db: Session, filtro: Filtro, *, abertos: bool = False, inicio: datetime | None = None,
             fim: datetime | None = None, nfe_ids: set[int] | None = None,
             notinha_ids: set[int] | None = None) -> list[Doc]:
    """Documentos visíveis com os filtros. `abertos=True`: todos os que ainda estão em alguma etapa aberta,
    independentemente da data (fotografia de agora). Senão: recebidos em [inicio, fim) (padrão: o período)."""
    inicio = inicio or filtro.inicio
    fim = fim or filtro.fim
    q_nf = select(NotaFiscal).options(
        selectinload(NotaFiscal.restaurante), selectinload(NotaFiscal.fornecedor),
        selectinload(NotaFiscal.ocorrencias), selectinload(NotaFiscal.lancamento))
    q_dc = select(DocumentoCompra).options(
        selectinload(DocumentoCompra.restaurante), selectinload(DocumentoCompra.itens),
        selectinload(DocumentoCompra.lancamento))
    if abertos:
        q_nf = q_nf.where(NotaFiscal.status.not_in((StatusNota.LANCADA, StatusNota.BLOQUEADA)))
        q_dc = q_dc.where(DocumentoCompra.status.not_in((StatusDocumentoCompra.LANCADO, StatusDocumentoCompra.RECUSADO)))
    else:
        q_nf = q_nf.where(NotaFiscal.importado_em >= inicio, NotaFiscal.importado_em < fim)
        q_dc = q_dc.where(DocumentoCompra.criado_em >= inicio, DocumentoCompra.criado_em < fim)
    if filtro.restaurante_id:
        q_nf = q_nf.where(NotaFiscal.restaurante_id == filtro.restaurante_id)
        q_dc = q_dc.where(DocumentoCompra.restaurante_id == filtro.restaurante_id)
    if filtro.operador_id:
        op_nfe, op_dc = ids_do_operador(db, filtro.operador_id)
        nfe_ids = op_nfe if nfe_ids is None else nfe_ids & op_nfe
        notinha_ids = op_dc if notinha_ids is None else notinha_ids & op_dc
    if nfe_ids is not None:
        q_nf = q_nf.where(NotaFiscal.id.in_(nfe_ids or {-1}))
    if notinha_ids is not None:
        q_dc = q_dc.where(DocumentoCompra.id.in_(notinha_ids or {-1}))

    notas = db.execute(q_nf).scalars().all()
    notinhas = db.execute(q_dc).scalars().all()
    marcos: dict[int, dict[str, datetime]] = {}
    erros_leitura: set[int] = set()
    if notinhas:
        ids = [str(d.id) for d in notinhas]
        for lote in range(0, len(ids), 900):
            for eid, acao, quando in db.execute(select(AuditLog.entidade_id, AuditLog.acao, AuditLog.criado_em).where(
                    AuditLog.entidade == "documento_compra", AuditLog.entidade_id.in_(ids[lote:lote + 900]),
                    AuditLog.acao.in_(("notinha.confirmacao_solicitada", "notinha.liberada_asura",
                                       "notinha.erro_leitura")))):
                m = marcos.setdefault(int(eid), {})
                m[acao] = _max(m.get(acao), quando)
                if acao == "notinha.erro_leitura":
                    erros_leitura.add(int(eid))
    docs = [_doc_nfe(n) for n in notas]
    docs += [_doc_notinha(d, marcos.get(d.id, {}), d.id in erros_leitura) for d in notinhas]
    docs.sort(key=lambda d: (d.recebido_em, d.tipo, d.id), reverse=True)
    return docs


def documentos_por_chave(db: Session, chaves: set[str], filtro: Filtro) -> dict[str, Doc]:
    """Carrega documentos específicos (qualquer data), respeitando o restaurante do filtro."""
    nfe = {int(c.split(":")[1]) for c in chaves if c.startswith("nfe:")}
    dc = {int(c.split(":")[1]) for c in chaves if c.startswith("notinha:")}
    if not nfe and not dc:
        return {}
    from datetime import timezone

    sem_filtro_op = Filtro(filtro.periodo, filtro.de, filtro.ate, filtro.restaurante_id, None, filtro.restaurante_fixo)
    docs = carregar(db, sem_filtro_op, inicio=datetime(1970, 1, 1, tzinfo=timezone.utc),
                    fim=datetime(9999, 1, 1, tzinfo=timezone.utc), nfe_ids=nfe, notinha_ids=dc)
    return {d.chave: d for d in docs}

