"""Entrada de notas no Asura (Colibri) pelo agente operacional.

Esta camada é independente da forma de integração. O que muda de uma forma para
outra (API oficial, importação nativa de XML, arquivo de layout, automação de
tela) é só o CONECTOR, que implementa `ConectorAsura`. Nenhum conector concreto
existe ainda (regra 5: nada de simular API sem documentação oficial); enquanto
não houver, as notas aprovadas ficam na fila "aguardando integração Asura".

Garantias que valem para qualquer conector:
1. Portão de liberação (`impedimentos_para_lancar`) verificado imediatamente antes
   de cada envio: só nota APROVADA, sem ocorrência alta/crítica pendente,
   autorizada na SEFAZ e com restaurante. A Fase 4 acrescenta aqui a checagem da
   dupla aprovação por pessoas diferentes.
2. Idempotência: um único `LancamentoAsura` por nota (chave única). Antes de
   chamar o Asura o status vira ENVIANDO e é gravado (commit). Se o processo cair
   ou a resposta não chegar, o lançamento fica INCERTO e **nunca é reenviado**
   sem antes reconciliar (`consultar_por_chave`). Sem como reconciliar, vira
   exceção para uma pessoa conferir no Asura.
3. A nota só vira LANCADA depois de o conector confirmar sucesso (regra 9).
"""
from __future__ import annotations

import enum
import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.agente import intervencoes
from app.models import (
    NIVEIS_QUARENTENA,
    LancamentoAsura,
    NotaFiscal,
    SituacaoSefaz,
    StatusLancamento,
    StatusNota,
    Usuario,
    agora,
)

log = logging.getLogger(__name__)
MAX_TENTATIVAS = 5


# ------------------------------------------------------------------ documento enviado ao Asura
@dataclass
class ItemEntrada:
    numero_item: int
    codigo_fornecedor: str
    descricao: str
    ean: str | None
    ncm: str | None
    cfop: str | None
    unidade: str
    quantidade: Decimal
    valor_unitario: Decimal
    valor_total: Decimal
    valor_desconto: Decimal
    # Preenchidos pelo cadastro inteligente (Fase 5): produto do Asura e conversão de unidade.
    produto_asura: str | None = None
    fator_conversao: Decimal | None = None


@dataclass
class DocumentoEntrada:
    """A compra em formato neutro (NF-e XML ou notinha). Cada conector traduz para o formato do Asura."""

    referencia: str  # chave de idempotência (chave de acesso ou "notinha:<id>")
    origem: str  # "nfe_xml" | "notinha_ocr"
    tipo_documento: str  # "nfe", "nfce", "cupom_sat", "comprovante"
    chave_acesso: str | None
    numero: str | None
    serie: str | None
    modelo: str | None
    data_emissao: datetime | None
    fornecedor_cnpj: str | None
    fornecedor_razao_social: str | None
    restaurante_cnpj: str
    valor_produtos: Decimal
    valor_desconto: Decimal
    valor_frete: Decimal
    valor_seguro: Decimal
    valor_outros: Decimal
    valor_icms_st: Decimal
    valor_ipi: Decimal
    valor_total: Decimal
    protocolo_autorizacao: str | None
    itens: list[ItemEntrada] = field(default_factory=list)
    xml_original: bytes = b""
    valor_acrescimo: Decimal = Decimal("0")
    imagens_sha256: list[str] = field(default_factory=list)  # notinha: fotos que comprovam a compra

    def resumo(self) -> dict:
        d = asdict(self)
        d.pop("xml_original")
        return d


def montar_documento(nota: NotaFiscal) -> DocumentoEntrada:
    return DocumentoEntrada(
        referencia=nota.chave_acesso, origem="nfe_xml", tipo_documento="nfe" if nota.modelo == "55" else "nfce",
        chave_acesso=nota.chave_acesso, numero=nota.numero, serie=nota.serie, modelo=nota.modelo,
        data_emissao=nota.data_emissao, fornecedor_cnpj=nota.emitente_cnpj,
        fornecedor_razao_social=nota.emitente_razao_social, restaurante_cnpj=nota.restaurante.cnpj,
        valor_produtos=nota.valor_produtos, valor_desconto=nota.valor_desconto, valor_frete=nota.valor_frete,
        valor_seguro=nota.valor_seguro, valor_outros=nota.valor_outros, valor_icms_st=nota.valor_icms_st,
        valor_ipi=nota.valor_ipi, valor_total=nota.valor_total, protocolo_autorizacao=nota.protocolo_numero,
        itens=[ItemEntrada(
            numero_item=i.numero_item, codigo_fornecedor=i.codigo_produto, descricao=i.descricao, ean=i.ean,
            ncm=i.ncm, cfop=i.cfop, unidade=i.unidade, quantidade=i.quantidade, valor_unitario=i.valor_unitario,
            valor_total=i.valor_total, valor_desconto=i.valor_desconto,
        ) for i in nota.itens],
        xml_original=nota.xml.conteudo,
    )


# ------------------------------------------------------------------ interface do conector
class ResultadoEnvio(str, enum.Enum):
    SUCESSO = "sucesso"  # Asura gravou a entrada (há protocolo/ID)
    REJEITADO = "rejeitado"  # Asura recusou por regra de negócio (precisa de pessoa)
    NAO_ENVIADO = "nao_enviado"  # falhou ANTES de chegar ao Asura (pode tentar de novo)
    INDETERMINADO = "indeterminado"  # pode ou não ter gravado (timeout, queda): reconciliar


@dataclass
class RetornoAsura:
    resultado: ResultadoEnvio
    protocolo: str | None = None
    mensagem: str | None = None
    resposta_bruta: str | None = None


class ConectorAsura(Protocol):
    nome: str

    def lancar(self, documento: DocumentoEntrada) -> RetornoAsura:
        """Envia a entrada. Deve devolver NAO_ENVIADO só se tiver certeza de que nada chegou ao Asura."""

    def consultar_por_chave(self, chave_acesso: str) -> RetornoAsura | None:
        """SUCESSO se a nota já existe no Asura, NAO_ENVIADO se não existe, None se o conector não sabe consultar."""

    # Consultas de cadastro (opcionais: sem elas o catálogo vem do CSV exportado do Asura,
    # app/produtos/catalogo.py::importar_csv). Devolvem listas de dicionários.
    def consultar_fornecedores(self, restaurante_cnpj: str) -> list[dict]:
        """[{codigo, cnpj, razao_social}] dos fornecedores cadastrados no Asura para o restaurante."""

    def consultar_produtos(self, restaurante_cnpj: str) -> list[dict]:
        """[{codigo, descricao, unidade, ean}] — alimenta produtos_asura."""

    def consultar_unidades(self) -> list[dict]:
        """[{codigo, descricao}] das unidades de medida do Asura (para a conversão de unidades)."""


def conector_padrao() -> ConectorAsura | None:
    """Nenhum conector oficial disponível ainda (ver docs/integracao-asura.md)."""
    return None


# ------------------------------------------------------------------ portão e execução
def impedimentos_para_lancar(nota: NotaFiscal) -> list[str]:
    """Tudo que impede a entrada no Asura. Lista vazia = pode lançar."""
    problemas = []
    if nota.status != StatusNota.APROVADA:
        problemas.append(f"status {nota.status.value} (exige aprovada: confirmação do restaurante + aprovação do BPO)")
    if nota.restaurante_id is None:
        problemas.append("restaurante não identificado")
    if nota.sefaz_situacao != SituacaoSefaz.AUTORIZADA:
        problemas.append(f"situação na SEFAZ: {nota.sefaz_situacao.value}")
    pendentes = [o.codigo for o in nota.ocorrencias if not o.resolvida and o.nivel in NIVEIS_QUARENTENA]
    if pendentes:
        problemas.append("ocorrências pendentes: " + ", ".join(pendentes))
    # Fase 4: exigir confirmação do restaurante e aprovação do BPO registradas, por pessoas diferentes.
    # Fase 5: exigir todos os itens vinculados a produto do Asura.
    return problemas


def _entidade(lanc: LancamentoAsura) -> tuple[str, int]:
    if lanc.nota_id:
        return "nota_fiscal", lanc.nota_id
    return "documento_compra", lanc.documento_compra_id


def _concluir(db: Session, lanc: LancamentoAsura, ret: RetornoAsura, momento) -> None:
    from app.models import StatusDocumentoCompra

    lanc.status = StatusLancamento.LANCADO
    lanc.protocolo = (ret.protocolo or "")[:100] or None
    lanc.resposta = ret.resposta_bruta
    lanc.erro = None
    lanc.concluido_em = momento
    if lanc.nota is not None:
        lanc.nota.status = StatusNota.LANCADA  # regra 9: só depois do sucesso confirmado
        lanc.nota.concluida_em = momento
    else:
        lanc.documento_compra.status = StatusDocumentoCompra.LANCADO
        lanc.documento_compra.concluido_em = momento
    entidade, eid = _entidade(lanc)
    audit.registrar(db, "asura.lancada", None, entidade, eid,
                    {"protocolo": lanc.protocolo, "conector": lanc.conector, "tentativas": lanc.tentativas,
                     "mensagem": ret.mensagem})


@dataclass
class ResumoExecucao:
    lancadas: int = 0
    rejeitadas: int = 0
    incertas: int = 0
    falhas: int = 0
    reconciliadas: int = 0
    impedidas: int = 0

    @property
    def processadas(self) -> int:
        return self.lancadas + self.rejeitadas + self.incertas + self.falhas + self.reconciliadas

    @property
    def erros(self) -> int:
        return self.rejeitadas + self.incertas + self.falhas


def reconciliar(db: Session, conector: ConectorAsura, resumo: ResumoExecucao) -> None:
    """Resolve lançamentos ENVIANDO/INCERTO perguntando ao Asura se a nota já entrou."""
    abertos = db.execute(
        select(LancamentoAsura).where(LancamentoAsura.status.in_((StatusLancamento.ENVIANDO, StatusLancamento.INCERTO)))
    ).scalars().all()
    for lanc in abertos:
        try:
            ret = conector.consultar_por_chave(lanc.chave_acesso) if lanc.chave_acesso else None
        except Exception as exc:  # noqa: BLE001
            log.warning("Reconciliação falhou para %s: %s", lanc.referencia, exc)
            ret = None
        momento = agora()
        entidade, eid = _entidade(lanc)
        if ret is None:
            if lanc.status != StatusLancamento.INCERTO:
                lanc.status = StatusLancamento.INCERTO
                lanc.erro = "Não foi possível confirmar se o Asura gravou a entrada. Confira no Asura antes de reenviar."
                audit.registrar(db, "asura.incerto", None, entidade, eid, {"erro": lanc.erro})
                resumo.incertas += 1
        elif ret.resultado == ResultadoEnvio.SUCESSO:
            _concluir(db, lanc, ret, momento)
            resumo.reconciliadas += 1
        elif ret.resultado == ResultadoEnvio.NAO_ENVIADO:
            lanc.status = StatusLancamento.PENDENTE  # confirmado que não entrou: pode enviar de novo
            audit.registrar(db, "asura.reconciliado_nao_enviado", None, entidade, eid, {})
            resumo.reconciliadas += 1
        db.commit()


def _enviar(db: Session, conector: ConectorAsura, lanc: LancamentoAsura, documento: DocumentoEntrada,
            resumo: ResumoExecucao) -> None:
    """Envio com marcador durável e classificação do retorno (comum a NF-e e notinha)."""
    lanc.status = StatusLancamento.ENVIANDO
    lanc.conector = conector.nome[:60]
    lanc.tentativas = (lanc.tentativas or 0) + 1
    lanc.ultima_tentativa_em = agora()
    db.add(lanc)
    db.flush()
    entidade, eid = _entidade(lanc)
    audit.registrar(db, "asura.envio_iniciado", None, entidade, eid,
                    {"conector": lanc.conector, "tentativa": lanc.tentativas, "referencia": lanc.referencia})
    db.commit()  # marcador durável ANTES de chamar o Asura

    try:
        ret = conector.lancar(documento)
    except Exception as exc:  # noqa: BLE001  exceção no meio do envio = não se sabe se gravou
        ret = RetornoAsura(ResultadoEnvio.INDETERMINADO, mensagem=f"{type(exc).__name__}: {exc}")

    momento = agora()
    if ret.resultado == ResultadoEnvio.SUCESSO:
        _concluir(db, lanc, ret, momento)
        resumo.lancadas += 1
    elif ret.resultado == ResultadoEnvio.REJEITADO:
        lanc.status, lanc.erro, lanc.resposta = StatusLancamento.REJEITADO, ret.mensagem, ret.resposta_bruta
        audit.registrar(db, "asura.rejeitada", None, entidade, eid, {"mensagem": ret.mensagem})
        resumo.rejeitadas += 1
    elif ret.resultado == ResultadoEnvio.NAO_ENVIADO:
        lanc.status, lanc.erro = StatusLancamento.ERRO, ret.mensagem
        audit.registrar(db, "asura.falha_antes_do_envio", None, entidade, eid, {"mensagem": ret.mensagem})
        resumo.falhas += 1
    else:
        lanc.status, lanc.erro = StatusLancamento.INCERTO, ret.mensagem
        audit.registrar(db, "asura.incerto", None, entidade, eid, {"mensagem": ret.mensagem})
        resumo.incertas += 1
    db.commit()


def _travar(db: Session, stmt):
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)  # vários agentes em paralelo não pegam o mesmo documento
    return db.execute(stmt).scalar_one_or_none()


def executar_lancamentos(db: Session, conector: ConectorAsura, limite: int = 100) -> ResumoExecucao:
    """Lança no Asura as NF-e APROVADAS e as notinhas LIBERADAS. Cada uma em sua própria transação."""
    from app.models import DocumentoCompra, StatusDocumentoCompra
    from app.notinhas import servico as notinhas

    resumo = ResumoExecucao()
    reconciliar(db, conector, resumo)
    reenviaveis = (StatusLancamento.PENDENTE, StatusLancamento.ERRO)

    # ---- NF-e (XML)
    sem_lancamento = select(NotaFiscal.id).where(
        NotaFiscal.status == StatusNota.APROVADA,
        ~NotaFiscal.id.in_(select(LancamentoAsura.nota_id).where(LancamentoAsura.nota_id.is_not(None))),
    )
    reenvio = select(LancamentoAsura.nota_id).join(NotaFiscal).where(
        NotaFiscal.status == StatusNota.APROVADA, LancamentoAsura.status.in_(reenviaveis),
        LancamentoAsura.tentativas < MAX_TENTATIVAS,
    )
    ids = sorted(set(db.execute(sem_lancamento).scalars()) | set(db.execute(reenvio).scalars()))[:limite]
    for nota_id in ids:
        nota = _travar(db, select(NotaFiscal).where(NotaFiscal.id == nota_id))
        if nota is None:
            continue
        if impedimentos_para_lancar(nota):
            resumo.impedidas += 1
            db.rollback()
            continue
        lanc = nota.lancamento or LancamentoAsura(nota=nota, referencia=nota.chave_acesso,
                                                  chave_acesso=nota.chave_acesso,
                                                  status=StatusLancamento.PENDENTE, tentativas=0)
        if lanc.status not in reenviaveis or lanc.tentativas >= MAX_TENTATIVAS:
            db.rollback()
            continue
        _enviar(db, conector, lanc, montar_documento(nota), resumo)

    # ---- notinhas (OCR)
    ids = db.execute(
        select(DocumentoCompra.id).where(DocumentoCompra.status == StatusDocumentoCompra.LIBERADO)
        .order_by(DocumentoCompra.id).limit(limite)
    ).scalars().all()
    for doc_id in ids:
        doc = _travar(db, select(DocumentoCompra).where(DocumentoCompra.id == doc_id))
        if doc is None:
            continue
        if notinhas.impedimentos_para_lancar(doc):
            resumo.impedidas += 1
            db.rollback()
            continue
        lanc = doc.lancamento
        if lanc is None or lanc.status not in reenviaveis or lanc.tentativas >= MAX_TENTATIVAS:
            db.rollback()
            continue
        _enviar(db, conector, lanc, notinhas.montar_documento(doc), resumo)
    return resumo


def tratar_lancamento(db: Session, lanc: LancamentoAsura, usuario: Usuario, acao: str, observacao: str) -> None:
    """Exceção de lançamento resolvida por uma pessoa (REJEITADO ou INCERTO).

    acao = "reenviar": a pessoa corrigiu a causa (ou conferiu que NÃO entrou no Asura).
    acao = "ja_lancada": a pessoa conferiu no Asura que a entrada existe (informa o protocolo na observação).
    """
    from app.guard.motor import GuardErro, _exigir_justificativa, _exigir_perfil

    _exigir_perfil(usuario)
    texto = _exigir_justificativa(observacao, "A observação")
    if lanc.status not in (StatusLancamento.REJEITADO, StatusLancamento.INCERTO, StatusLancamento.ERRO):
        raise GuardErro("Este lançamento não está aguardando tratamento.")
    alvo = lanc.nota or lanc.documento_compra
    if acao == "reenviar":
        lanc.status, lanc.tentativas = StatusLancamento.PENDENTE, 0
    elif acao == "ja_lancada":
        _concluir(db, lanc, RetornoAsura(ResultadoEnvio.SUCESSO, protocolo=f"manual: {texto[:80]}",
                                         mensagem="Confirmado manualmente no Asura"), agora())
    else:
        raise GuardErro("Ação inválida.")
    intervencoes.registrar(db, alvo, usuario, intervencoes.TRATAR_LANCAMENTO, f"{acao}: {texto}")
    entidade, eid = _entidade(lanc)
    audit.registrar(db, "asura.tratado", usuario, entidade, eid, {"acao": acao, "observacao": texto})


def resumo_json(documento: DocumentoEntrada) -> str:
    return json.dumps(documento.resumo(), default=str, ensure_ascii=False)
