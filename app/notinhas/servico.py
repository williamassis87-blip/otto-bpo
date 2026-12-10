"""Fluxo completo da notinha: foto -> leitura -> conferência -> aprovações -> entrada no Asura.

    receber()               guarda as fotos (evidência imutável) e processa
    processar()             OCR + produtos + conferência de valores + validação fiscal/antifraude
    corrigir_cabecalho()    \\
    salvar_itens()           > correções humanas (contam como intervenção)
    vincular_item()         /  (vínculo aprovado é memorizado para as próximas compras)
    solicitar_confirmacao() EM_CONFERENCIA -> AGUARDANDO_RESTAURANTE (exige valores conferidos)
    confirmar_restaurante() aprovação 1: responsável do restaurante (só usuário do próprio restaurante)
    aprovar_bpo()           aprovação 2: BPO, pessoa diferente de quem confirmou; bloqueada com pendências
    liberar_lancamento()    APROVADO -> LIBERADO: o agente faz a entrada no Asura (app/integracoes/asura.py)

Uma foto de comprovante NÃO é documento fiscal: o tipo é identificado e notas sem
validação oficial exigem ciência explícita do BPO na aprovação.
Nenhuma função faz commit: ação e auditoria vão na transação de quem chama.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.agente import intervencoes
from app.config import settings
from app.guard.motor import GuardErro, _exigir_justificativa
from app.integracoes.asura import DocumentoEntrada, ItemEntrada
from app.models import (
    DocumentoCompra,
    DocumentoCompraItem,
    DocumentoCompraPagina,
    LancamentoAsura,
    NotaFiscal,
    OrigemImportacao,
    Perfil,
    ProdutoAsura,
    Restaurante,
    SituacaoProduto,
    SituacaoSefaz,
    StatusDocumentoCompra,
    StatusLancamento,
    TipoDocumentoCompra,
    Usuario,
    agora,
)
from app.nfe.chave import decompor
from app.ocr import imagem
from app.produtos.correspondencia import MANUAL, corresponder, memorizar

log = logging.getLogger(__name__)
FUSO_BR = ZoneInfo("America/Sao_Paulo")
TOLERANCIA = Decimal("0.02")
EDITAVEIS = (StatusDocumentoCompra.EM_CONFERENCIA, StatusDocumentoCompra.ERRO_LEITURA)
ABERTOS = (StatusDocumentoCompra.RECEBIDO, StatusDocumentoCompra.ERRO_LEITURA, StatusDocumentoCompra.EM_CONFERENCIA,
           StatusDocumentoCompra.AGUARDANDO_RESTAURANTE, StatusDocumentoCompra.AGUARDANDO_BPO,
           StatusDocumentoCompra.APROVADO, StatusDocumentoCompra.LIBERADO)

# Avisos que bloqueiam a aprovação até serem corrigidos, e os que exigem ciência explícita do BPO.
BLOQUEIO, CIENCIA, ALERTA = "bloqueio", "ciencia", "alerta"
ACEITES = {
    "nao_fiscal": "Ciente: comprovante comercial, sem valor fiscal.",
    "sem_validacao_oficial": "Ciente: situação fiscal não confirmada por fonte oficial.",
    "possivel_duplicada": "Conferi: não é a mesma compra de outra notinha.",
    "consumidor_nao_identificado": "Ciente: compra sem CNPJ do restaurante no documento.",
}


class NotinhaDuplicada(GuardErro):
    def __init__(self, mensagem: str, documento_id: int):
        super().__init__(mensagem)
        self.documento_id = documento_id


def utc(valor: datetime | None) -> datetime | None:
    """Datas sempre em UTC no banco; o SQLite devolve sem fuso (convenção do projeto: UTC)."""
    if valor is None:
        return None
    return valor.replace(tzinfo=timezone.utc) if valor.tzinfo is None else valor.astimezone(timezone.utc)


# ------------------------------------------------------------------ recebimento
def _pode_enviar(usuario: Usuario, restaurante: Restaurante) -> None:
    if usuario.perfil in (Perfil.ADMIN, Perfil.BPO):
        return
    if usuario.perfil == Perfil.RESTAURANTE and usuario.restaurante_id == restaurante.id:
        return
    raise GuardErro("Você não pode enviar notinhas para este restaurante.")


def receber(db: Session, restaurante: Restaurante, arquivos: list[tuple[str, bytes]], usuario: Usuario | None,
            origem: OrigemImportacao = OrigemImportacao.UPLOAD, remetente: str | None = None, ip: str | None = None,
            processar_agora: bool = True, motor=None, cliente_sefaz=None) -> DocumentoCompra:
    """Uma notinha (uma ou várias fotos/páginas, na ordem). Canal novo (WhatsApp, e-mail) chama esta função."""
    if usuario is not None:
        _pode_enviar(usuario, restaurante)
    if not arquivos:
        raise GuardErro("Envie ao menos uma foto ou PDF.")
    if len(arquivos) > settings.ocr_max_arquivos:
        raise GuardErro(f"Uma notinha aceita no máximo {settings.ocr_max_arquivos} fotos/páginas.")
    paginas = []
    for ordem, (nome, conteudo) in enumerate(arquivos, start=1):
        if not conteudo:
            raise GuardErro(f"Arquivo vazio: {nome}.")
        if len(conteudo) > settings.ocr_max_bytes:
            raise GuardErro(f"{nome}: maior que {settings.ocr_max_bytes // (1024 * 1024)} MB.")
        mime = imagem.detectar_mime(conteudo)
        if mime is None:
            raise GuardErro(f"{nome}: formato não suportado (envie JPG, PNG ou PDF).")
        digest = hashlib.sha256(conteudo).hexdigest()
        repetida = db.execute(
            select(DocumentoCompraPagina.documento_id).join(DocumentoCompra)
            .where(DocumentoCompraPagina.sha256 == digest, DocumentoCompra.status != StatusDocumentoCompra.RECUSADO)
        ).scalar()
        if repetida:
            raise NotinhaDuplicada(f"A foto {nome} já foi enviada (notinha #{repetida}).", repetida)
        paginas.append(DocumentoCompraPagina(ordem=ordem, nome_arquivo=(nome or "foto")[:300], mime=mime,
                                             sha256=digest, tamanho_bytes=len(conteudo), conteudo=conteudo))
    doc = DocumentoCompra(restaurante=restaurante, origem=origem, remetente=remetente,
                          enviado_por_id=usuario.id if usuario else None, status=StatusDocumentoCompra.RECEBIDO,
                          tipo=TipoDocumentoCompra.INDEFINIDO, divergente=True)
    doc.paginas = paginas
    db.add(doc)
    db.flush()
    audit.registrar(db, "notinha.recebida", usuario, "documento_compra", doc.id,
                    {"restaurante_id": restaurante.id, "paginas": [p.sha256 for p in paginas], "origem": origem.value,
                     "remetente": remetente}, ip)
    if processar_agora:
        processar(db, doc, motor=motor, cliente_sefaz=cliente_sefaz)
    return doc


# ------------------------------------------------------------------ processamento automático
def processar(db: Session, doc: DocumentoCompra, motor=None, cliente_sefaz=None) -> DocumentoCompra:
    """Lê as fotos e preenche tudo. Não sobrescreve o que uma pessoa já corrigiu."""
    from app.ocr.pipeline import processar as ocr
    from app.ocr.motor import OCRIndisponivel

    if doc.status not in (StatusDocumentoCompra.RECEBIDO, StatusDocumentoCompra.ERRO_LEITURA,
                          StatusDocumentoCompra.EM_CONFERENCIA):
        raise GuardErro("A notinha já saiu da conferência; devolva-a para conferência antes de reprocessar.")
    if any(i.corrigido for i in doc.itens) or doc.intervencoes_humanas:
        raise GuardErro("A notinha já tem correções humanas: reprocessar apagaria o trabalho feito.")
    inicio = time.perf_counter()
    try:
        r = ocr([p.conteudo for p in doc.paginas], motor=motor)
    except OCRIndisponivel as exc:
        doc.status = StatusDocumentoCompra.ERRO_LEITURA
        doc.avisos = json.dumps([{"codigo": "OCR_INDISPONIVEL", "nivel": BLOQUEIO, "mensagem": str(exc)}],
                                ensure_ascii=False)
        audit.registrar(db, "notinha.erro_leitura", None, "documento_compra", doc.id, {"erro": str(exc)})
        return doc
    d = r.dados
    for pagina, lida in zip(_paginas_expandidas(doc, r), r.paginas):
        pagina.angulo_correcao = Decimal(str(lida.angulo))
        pagina.qualidade = Decimal(str(lida.qualidade))
        pagina.texto_ocr = lida.texto
        pagina.confianca_ocr = Decimal(str(lida.confianca))
        pagina.largura, pagina.altura = lida.largura or None, lida.altura or None

    doc.tipo = TipoDocumentoCompra(d.tipo) if d.tipo in TipoDocumentoCompra._value2member_map_ else \
        TipoDocumentoCompra.INDEFINIDO
    doc.estabelecimento = d.estabelecimento
    doc.cnpj_emitente = d.cnpj
    doc.data_emissao = utc(d.data_emissao)
    doc.numero, doc.serie = d.numero, d.serie
    doc.chave_acesso = d.chave_acesso
    doc.qrcode = d.qrcode
    doc.consumidor_documento = d.consumidor_documento
    doc.valor_bruto = d.valor_bruto
    doc.valor_total = d.valor_total
    doc.valor_desconto = d.valor_desconto
    doc.valor_acrescimo = d.valor_acrescimo
    doc.texto_ocr = r.texto
    doc.confianca_ocr = Decimal(str(r.confianca))

    doc.itens.clear()
    db.flush()
    for it in d.itens:
        doc.itens.append(DocumentoCompraItem(
            ordem=it.ordem, codigo=it.codigo, ean=it.ean, descricao_ocr=it.descricao, descricao=it.descricao,
            quantidade=it.quantidade, unidade=it.unidade, valor_unitario=it.valor_unitario,
            valor_desconto=it.valor_desconto, valor_total=it.valor_total, confianca=Decimal(str(it.confianca)),
        ))
    db.flush()
    vincular_produtos(db, doc)
    avisos_ocr = [{"codigo": "OCR", "nivel": ALERTA, "mensagem": a} for a in d.avisos]
    validar(db, doc, avisos_extra=avisos_ocr, cliente_sefaz=cliente_sefaz)
    legivel = bool(doc.itens) or doc.valor_total is not None
    doc.status = StatusDocumentoCompra.EM_CONFERENCIA if legivel else StatusDocumentoCompra.ERRO_LEITURA
    doc.processado_em = agora()
    doc.processamento_ms = (doc.processamento_ms or 0) + round((time.perf_counter() - inicio) * 1000)
    audit.registrar(db, "notinha.processada", None, "documento_compra", doc.id,
                    {"motor": r.motor, "itens": len(doc.itens), "confianca": str(doc.confianca_ocr), "tipo": doc.tipo.value,
                     "divergente": doc.divergente, "status": doc.status.value, "ms": doc.processamento_ms})
    return doc


def _paginas_expandidas(doc: DocumentoCompra, r) -> list[DocumentoCompraPagina]:
    """Um PDF de várias páginas gera várias leituras para um só arquivo: guarda a 1ª leitura de cada arquivo
    e o texto completo no documento."""
    if len(r.paginas) == len(doc.paginas):
        return list(doc.paginas)
    return list(doc.paginas)[: len(r.paginas)]


def vincular_produtos(db: Session, doc: DocumentoCompra, somente_pendentes: bool = False) -> int:
    """Relaciona cada item ao produto do Asura (memorizado > EAN > similaridade segura). Devolve quantos vinculou."""
    catalogo = db.execute(select(ProdutoAsura).where(ProdutoAsura.situacao.in_(
        (SituacaoProduto.ATIVO, SituacaoProduto.APROVADO_SEM_CODIGO)))).scalars().all()
    vinculados = 0
    for item in doc.itens:
        if somente_pendentes and item.produto_id:
            continue
        if item.vinculo_tipo == MANUAL:
            continue
        c = corresponder(db, item.descricao, item.unidade, doc.cnpj_emitente or "", item.ean, item.codigo,
                         catalogo=catalogo, automatico=settings.produtos_vinculo_automatico)
        item.sugestoes = json.dumps([s.como_dict() for s in c.sugestoes], ensure_ascii=False)
        item.vinculo_score = c.score
        if c.produto_id:
            item.produto_id, item.vinculo_tipo, item.fator_conversao = c.produto_id, c.tipo, c.fator
            vinculados += 1
        else:
            item.produto_id, item.vinculo_tipo, item.fator_conversao = None, None, None
    db.flush()
    return vinculados


# ------------------------------------------------------------------ conferência e validação
def conferir_valores(doc: DocumentoCompra) -> list[str]:
    """Soma dos itens, descontos, acréscimos, total e quantidade × unitário. Lista vazia = confere."""
    problemas = []
    if not doc.itens:
        problemas.append("Nenhum item na notinha.")
    for it in doc.itens:
        calculado = (Decimal(it.quantidade) * Decimal(it.valor_unitario)).quantize(Decimal("0.01"))
        if abs(calculado - Decimal(it.valor_total)) > TOLERANCIA:
            problemas.append(f"Item {it.ordem} ({it.descricao}): {it.quantidade} × {it.valor_unitario} = {calculado}, "
                             f"mas o total do item é {it.valor_total}.")
        if Decimal(it.quantidade) <= 0:
            problemas.append(f"Item {it.ordem} ({it.descricao}): quantidade inválida.")
    soma = sum((Decimal(i.valor_total) for i in doc.itens), Decimal("0"))
    desc_itens = sum((Decimal(i.valor_desconto or 0) for i in doc.itens), Decimal("0"))
    doc.valor_itens = soma
    if doc.valor_bruto is not None and abs(soma - doc.valor_bruto) > TOLERANCIA:
        problemas.append(f"Soma dos itens ({soma}) difere do VALOR TOTAL impresso ({doc.valor_bruto}).")
    desconto = Decimal(doc.valor_desconto or 0)
    if desc_itens > desconto + TOLERANCIA:
        problemas.append(f"Descontos dos itens ({desc_itens}) maiores que o desconto total do documento ({desconto}).")
    desconto = max(desconto, desc_itens)
    if doc.valor_total is None:
        problemas.append("Valor total do documento não informado.")
    else:
        esperado = soma - desconto + Decimal(doc.valor_acrescimo or 0)
        if abs(esperado - Decimal(doc.valor_total)) > TOLERANCIA:
            problemas.append(f"Itens − descontos + acréscimos = {esperado}, mas o total do documento é {doc.valor_total}.")
    return problemas


def validar(db: Session, doc: DocumentoCompra, avisos_extra: list[dict] | None = None,
            cliente_sefaz=None) -> list[dict]:
    """Conferência de valores + validação fiscal e antifraude. Grava em doc.divergencias/doc.avisos."""
    divergencias = conferir_valores(doc)
    doc.divergente = bool(divergencias)
    doc.divergencias = json.dumps(divergencias, ensure_ascii=False) if divergencias else None
    avisos: list[dict] = list(avisos_extra or [])

    def aviso(codigo, nivel, mensagem, aceite=None):
        avisos.append({"codigo": codigo, "nivel": nivel, "mensagem": mensagem, "aceite": aceite})

    rest = doc.restaurante
    # Tipo de documento
    if doc.tipo == TipoDocumentoCompra.COMPROVANTE:
        aviso("NAO_FISCAL", CIENCIA, "Comprovante comercial: não é documento fiscal e não comprova a operação perante "
              "o Fisco.", "nao_fiscal")
    elif doc.tipo == TipoDocumentoCompra.INDEFINIDO:
        aviso("TIPO_INDEFINIDO", CIENCIA, "Não foi possível identificar se é documento fiscal.", "nao_fiscal")
    # Chave de acesso x dados lidos
    if doc.chave_acesso:
        try:
            comp = decompor(doc.chave_acesso)
            if doc.cnpj_emitente and comp.cnpj_emitente != doc.cnpj_emitente:
                aviso("CNPJ_DIVERGE_CHAVE", BLOQUEIO, f"CNPJ do estabelecimento ({doc.cnpj_emitente}) difere do CNPJ da "
                      f"chave de acesso ({comp.cnpj_emitente}).")
            if doc.data_emissao and comp.aamm != utc(doc.data_emissao).astimezone(FUSO_BR).strftime("%y%m"):
                aviso("DATA_DIVERGE_CHAVE", BLOQUEIO, "Mês/ano da compra difere do mês/ano da chave de acesso.")
            tipo_chave = {"65": TipoDocumentoCompra.NFCE, "59": TipoDocumentoCompra.CUPOM_SAT,
                          "55": TipoDocumentoCompra.NFE}.get(comp.modelo)
            if tipo_chave and doc.tipo != tipo_chave:
                doc.tipo = tipo_chave
        except ValueError as exc:
            aviso("CHAVE_INVALIDA", BLOQUEIO, f"Chave de acesso inválida: {exc}")
    elif doc.fiscal:
        aviso("SEM_CHAVE", CIENCIA, "Documento fiscal sem chave de acesso legível: não há como validar na fonte oficial.",
              "sem_validacao_oficial")
    if not doc.cnpj_emitente:
        aviso("SEM_CNPJ", BLOQUEIO, "CNPJ do estabelecimento não identificado: informe-o.")
    # Data da operação
    if doc.data_emissao:
        if utc(doc.data_emissao) > agora() + timedelta(hours=2):
            aviso("DATA_FUTURA", BLOQUEIO, "Data da compra no futuro.")
        elif agora() - utc(doc.data_emissao) > timedelta(days=settings.notinha_dias_antiga):
            aviso("DATA_ANTIGA", ALERTA, f"Compra com mais de {settings.notinha_dias_antiga} dias.")
    else:
        aviso("SEM_DATA", BLOQUEIO, "Data da compra não identificada: informe-a.")
    # Destinatário: a compra precisa ser do restaurante
    if doc.consumidor_documento:
        if doc.consumidor_documento != rest.cnpj:
            aviso("OUTRO_DESTINATARIO", BLOQUEIO, f"Compra em nome de outro CNPJ/CPF ({doc.consumidor_documento}), não do "
                  f"restaurante ({rest.cnpj}). Possível compra pessoal.")
    elif doc.fiscal:
        aviso("CONSUMIDOR_NAO_IDENTIFICADO", CIENCIA, "Documento sem o CNPJ do restaurante como consumidor.",
              "consumidor_nao_identificado")
    # Duplicidade
    doc.duplicado_de_id = None
    doc.nota_fiscal_id = None
    if doc.chave_acesso:
        outro = db.execute(select(DocumentoCompra.id).where(
            DocumentoCompra.chave_acesso == doc.chave_acesso, DocumentoCompra.id != doc.id,
            DocumentoCompra.status != StatusDocumentoCompra.RECUSADO)).scalar()
        if outro:
            doc.duplicado_de_id = outro
            aviso("DUPLICADA_CHAVE", BLOQUEIO, f"Mesma chave de acesso da notinha #{outro}.")
        nf = db.execute(select(NotaFiscal.id).where(NotaFiscal.chave_acesso == doc.chave_acesso)).scalar()
        if nf:
            doc.nota_fiscal_id = nf
            aviso("JA_IMPORTADA_XML", BLOQUEIO, f"Esta compra já entrou pelo XML (nota #{nf}).")
    doc.assinatura = _assinatura(doc)
    if doc.assinatura and not doc.duplicado_de_id:
        outro = db.execute(select(DocumentoCompra.id).where(
            DocumentoCompra.assinatura == doc.assinatura, DocumentoCompra.id != doc.id,
            DocumentoCompra.status != StatusDocumentoCompra.RECUSADO)).scalar()
        if outro:
            doc.duplicado_de_id = outro
            aviso("POSSIVEL_DUPLICADA", CIENCIA, f"Mesmo estabelecimento, dia e valor da notinha #{outro}.",
                  "possivel_duplicada")
    # Situação fiscal na fonte oficial
    if doc.fiscal and doc.chave_acesso:
        _consultar_situacao(db, doc, cliente_sefaz, aviso)
    # Produtos
    for it in doc.itens:
        if not it.produto_id:
            aviso("ITEM_SEM_PRODUTO", BLOQUEIO, f"Item {it.ordem} ({it.descricao}): relacione a um produto do Asura.")
        elif it.fator_conversao is None:
            aviso("ITEM_SEM_CONVERSAO", BLOQUEIO, f"Item {it.ordem} ({it.descricao}): informe a conversão de unidade.")
    doc.avisos = json.dumps(avisos, ensure_ascii=False, default=str) if avisos else None
    return avisos


def _assinatura(doc: DocumentoCompra) -> str | None:
    if not (doc.cnpj_emitente and doc.data_emissao and doc.valor_total is not None):
        return None
    dia = utc(doc.data_emissao).astimezone(FUSO_BR).date().isoformat()
    base = f"{doc.cnpj_emitente}|{dia}|{Decimal(doc.valor_total):.2f}"
    return hashlib.sha256(base.encode()).hexdigest()


def _consultar_situacao(db: Session, doc: DocumentoCompra, cliente_sefaz, aviso) -> None:
    from app.guard.sefaz import cliente_padrao

    cliente = cliente_sefaz or cliente_padrao()
    if cliente is None:
        doc.situacao_fiscal = SituacaoSefaz.NAO_VERIFICADA
        doc.situacao_fiscal_detalhe = "Consulta oficial desligada (certificado A1 não configurado)."
        aviso("SEFAZ_NAO_VERIFICADA", CIENCIA, doc.situacao_fiscal_detalhe, "sem_validacao_oficial")
        return
    r = cliente.consultar(doc.chave_acesso)
    doc.situacao_fiscal = r.situacao
    doc.situacao_fiscal_detalhe = (f"{r.provedor}: cStat {r.cstat} {r.motivo or ''}" if r.cstat else (r.erro or ""))[:300]
    audit.registrar(db, "notinha.consulta_sefaz", None, "documento_compra", doc.id,
                    {"situacao": r.situacao.value, "cstat": r.cstat, "erro": r.erro})
    if r.situacao in (SituacaoSefaz.CANCELADA, SituacaoSefaz.DENEGADA, SituacaoSefaz.INEXISTENTE):
        aviso("SITUACAO_FISCAL", BLOQUEIO, f"Situação na SEFAZ: {r.situacao.value} ({doc.situacao_fiscal_detalhe}).")
    elif r.situacao != SituacaoSefaz.AUTORIZADA:
        aviso("SEFAZ_NAO_VERIFICADA", CIENCIA, f"Situação fiscal não confirmada: {doc.situacao_fiscal_detalhe}",
              "sem_validacao_oficial")


def avisos(doc: DocumentoCompra) -> list[dict]:
    return json.loads(doc.avisos) if doc.avisos else []


def divergencias(doc: DocumentoCompra) -> list[str]:
    return json.loads(doc.divergencias) if doc.divergencias else []


def aceites_exigidos(doc: DocumentoCompra) -> dict[str, str]:
    return {a["aceite"]: ACEITES[a["aceite"]] for a in avisos(doc) if a.get("nivel") == CIENCIA and a.get("aceite")}


def impedimentos_aprovacao(doc: DocumentoCompra) -> list[str]:
    problemas = list(divergencias(doc))
    problemas += [a["mensagem"] for a in avisos(doc) if a.get("nivel") == BLOQUEIO]
    for it in doc.itens:
        if it.produto and it.produto.situacao != SituacaoProduto.ATIVO:
            problemas.append(f"Item {it.ordem}: produto '{it.produto.descricao}' ainda sem cadastro ativo no Asura "
                             f"({it.produto.situacao.value}).")
    return problemas


# ------------------------------------------------------------------ correções humanas
def _exigir_bpo(usuario: Usuario) -> None:
    if usuario is None or usuario.perfil not in (Perfil.ADMIN, Perfil.BPO):
        raise GuardErro("Somente administrador ou analista BPO pode executar esta ação.")


def _exigir_editavel(doc: DocumentoCompra) -> None:
    if doc.status not in EDITAVEIS:
        raise GuardErro("A notinha não está em conferência. Devolva-a para conferência para alterar.")


def corrigir_cabecalho(db: Session, doc: DocumentoCompra, usuario: Usuario, campos: dict, ip: str | None = None,
                       cliente_sefaz=None) -> list[str]:
    """Corrige campos do cabeçalho. Devolve os nomes alterados."""
    _exigir_bpo(usuario)
    _exigir_editavel(doc)
    if campos.get("data_emissao") is not None:
        campos["data_emissao"] = utc(campos["data_emissao"])
    alterados = []
    for campo, valor in campos.items():
        if campo == "data_emissao" and utc(getattr(doc, campo)) == valor:
            continue
        if getattr(doc, campo) != valor:
            alterados.append(campo)
            setattr(doc, campo, valor)
    if not alterados:
        return []
    if "chave_acesso" in alterados and doc.chave_acesso:
        from app.nfe.chave import dv_valido

        if not dv_valido(doc.chave_acesso):
            raise GuardErro("Chave de acesso inválida (dígito verificador não confere).")
    intervencoes.registrar(db, doc, usuario, intervencoes.CORRIGIR_CABECALHO, ", ".join(alterados))
    if doc.status == StatusDocumentoCompra.ERRO_LEITURA:
        doc.status = StatusDocumentoCompra.EM_CONFERENCIA
    validar(db, doc, cliente_sefaz=cliente_sefaz)
    audit.registrar(db, "notinha.cabecalho_corrigido", usuario, "documento_compra", doc.id,
                    {c: str(getattr(doc, c)) for c in alterados}, ip)
    return alterados


@dataclass
class ItemEditado:
    item_id: int | None  # None = item novo (digitado)
    descricao: str
    quantidade: Decimal
    unidade: str
    valor_unitario: Decimal
    valor_desconto: Decimal
    valor_total: Decimal
    remover: bool = False


def salvar_itens(db: Session, doc: DocumentoCompra, usuario: Usuario, itens: list[ItemEditado],
                 ip: str | None = None) -> int:
    """Aplica correções/inclusões/remoções de itens. Devolve quantos itens mudaram."""
    _exigir_bpo(usuario)
    _exigir_editavel(doc)
    por_id = {i.id: i for i in doc.itens}
    mudados, detalhes = 0, []
    for e in itens:
        if e.item_id is None:
            if e.remover or not e.descricao.strip():
                continue
            novo = DocumentoCompraItem(ordem=max((i.ordem for i in doc.itens), default=0) + 1, descricao=e.descricao.strip()[:300],
                                       quantidade=e.quantidade, unidade=e.unidade.upper()[:6], valor_unitario=e.valor_unitario,
                                       valor_desconto=e.valor_desconto, valor_total=e.valor_total, corrigido=True)
            doc.itens.append(novo)
            intervencoes.registrar(db, doc, usuario, intervencoes.DIGITAR_ITEM, novo.descricao)
            mudados += 1
            detalhes.append({"novo": novo.descricao})
            continue
        item = por_id.get(e.item_id)
        if item is None:
            raise GuardErro("Item não pertence a esta notinha.")
        if e.remover:
            doc.itens.remove(item)
            intervencoes.registrar(db, doc, usuario, intervencoes.CORRIGIR_ITEM, f"removido: {item.descricao}")
            mudados += 1
            detalhes.append({"removido": item.descricao})
            continue
        novos = {"descricao": e.descricao.strip()[:300], "quantidade": e.quantidade, "unidade": e.unidade.upper()[:6],
                 "valor_unitario": e.valor_unitario, "valor_desconto": e.valor_desconto, "valor_total": e.valor_total}
        diff = {k: v for k, v in novos.items() if (Decimal(str(getattr(item, k))) != Decimal(str(v))
                                                   if isinstance(v, Decimal) else getattr(item, k) != v)}
        if not diff:
            continue
        descricao_mudou = "descricao" in diff
        for k, v in diff.items():
            setattr(item, k, v)
        item.corrigido = True
        if descricao_mudou and item.vinculo_tipo != MANUAL:
            item.produto_id, item.vinculo_tipo = None, None
        intervencoes.registrar(db, doc, usuario, intervencoes.CORRIGIR_ITEM, f"item {item.ordem}: {', '.join(diff)}")
        mudados += 1
        detalhes.append({"item": item.ordem, "campos": list(diff)})
    for n, it in enumerate(sorted(doc.itens, key=lambda i: i.ordem), start=1):
        it.ordem = n
    db.flush()
    if mudados:
        vincular_produtos(db, doc, somente_pendentes=True)
        validar(db, doc)
        if doc.status == StatusDocumentoCompra.ERRO_LEITURA and doc.itens:
            doc.status = StatusDocumentoCompra.EM_CONFERENCIA
        audit.registrar(db, "notinha.itens_corrigidos", usuario, "documento_compra", doc.id, {"alteracoes": detalhes}, ip)
    return mudados


def vincular_item(db: Session, item: DocumentoCompraItem, produto: ProdutoAsura, usuario: Usuario,
                  fator: Decimal | None, memorizar_vinculo: bool = True, ip: str | None = None) -> None:
    """Pessoa escolhe/corrige o produto do Asura. O vínculo é memorizado para as próximas compras."""
    _exigir_bpo(usuario)
    doc = item.documento
    _exigir_editavel(doc)
    if produto.situacao in (SituacaoProduto.RECUSADO, SituacaoProduto.INATIVO):
        raise GuardErro("Produto recusado ou inativo.")
    if fator is not None and fator <= 0:
        raise GuardErro("Fator de conversão deve ser maior que zero.")
    anterior = item.produto_id
    item.produto_id, item.fator_conversao, item.vinculo_tipo = produto.id, fator, MANUAL
    item.vinculo_score = Decimal("1")
    if memorizar_vinculo and fator is not None:
        memorizar(db, item.descricao, produto, usuario, fator, item.unidade, doc.cnpj_emitente or "", item.codigo)
    intervencoes.registrar(db, doc, usuario, intervencoes.VINCULAR_PRODUTO, f"item {item.ordem} -> {produto.descricao}")
    audit.registrar(db, "notinha.produto_vinculado", usuario, "documento_compra", doc.id,
                    {"item": item.ordem, "produto_id": produto.id, "anterior": anterior, "fator": str(fator)}, ip)
    db.flush()
    validar(db, doc)
    if memorizar_vinculo:
        _revincular_outras(db, doc)


def _revincular_outras(db: Session, doc_atual: DocumentoCompra) -> int:
    """Um vínculo aprovado resolve os itens iguais de outras notinhas em conferência."""
    outras = db.execute(select(DocumentoCompra).where(
        DocumentoCompra.status == StatusDocumentoCompra.EM_CONFERENCIA, DocumentoCompra.id != doc_atual.id)).scalars()
    total = 0
    for d in outras:
        if any(not i.produto_id for i in d.itens):
            n = vincular_produtos(db, d, somente_pendentes=True)
            if n:
                validar(db, d)
                total += n
    return total


# ------------------------------------------------------------------ aprovações
def solicitar_confirmacao(db: Session, doc: DocumentoCompra, usuario: Usuario, ip: str | None = None) -> None:
    _exigir_bpo(usuario)
    if doc.status != StatusDocumentoCompra.EM_CONFERENCIA:
        raise GuardErro("A notinha precisa estar em conferência.")
    validar(db, doc)
    if doc.divergente:
        raise GuardErro("Há diferença de valores: corrija antes de pedir a confirmação do restaurante.")
    doc.status = StatusDocumentoCompra.AGUARDANDO_RESTAURANTE
    audit.registrar(db, "notinha.confirmacao_solicitada", usuario, "documento_compra", doc.id, {}, ip)


def confirmar_restaurante(db: Session, doc: DocumentoCompra, usuario: Usuario, reconhece: bool, recebeu: bool,
                          observacao: str | None = None, ip: str | None = None) -> None:
    """Aprovação 1: o responsável do restaurante confirma que comprou e recebeu."""
    if usuario.perfil != Perfil.RESTAURANTE or usuario.restaurante_id != doc.restaurante_id:
        raise GuardErro("Somente o responsável do restaurante desta compra pode confirmá-la.")
    if doc.status != StatusDocumentoCompra.AGUARDANDO_RESTAURANTE:
        raise GuardErro("A notinha não está aguardando a confirmação do restaurante.")
    momento = agora()
    if reconhece and recebeu:
        doc.status = StatusDocumentoCompra.AGUARDANDO_BPO
        doc.confirmado_por_id, doc.confirmado_em, doc.confirmacao_ip = usuario.id, momento, ip
        doc.confirmacao_obs = (observacao or "").strip()[:2000] or None
        acao = "notinha.confirmada_restaurante"
    else:
        motivo = ("Restaurante não reconhece a compra." if not reconhece else "Restaurante não recebeu a mercadoria.")
        _recusar(doc, usuario, f"{motivo} {observacao or ''}".strip(), momento)
        acao = "notinha.recusada_restaurante"
    audit.registrar(db, acao, usuario, "documento_compra", doc.id,
                    {"reconhece": reconhece, "recebeu": recebeu, "observacao": observacao}, ip)


def aprovar_bpo(db: Session, doc: DocumentoCompra, usuario: Usuario, observacao: str | None = None,
                aceites: set[str] | None = None, ip: str | None = None) -> None:
    """Aprovação 2: o BPO confere produtos, valores e documento. Nunca a mesma pessoa da aprovação 1."""
    _exigir_bpo(usuario)
    if doc.status != StatusDocumentoCompra.AGUARDANDO_BPO:
        raise GuardErro("A notinha não está aguardando a aprovação do BPO.")
    if not doc.confirmado_por_id:
        raise GuardErro("Falta a confirmação do restaurante.")
    if doc.confirmado_por_id == usuario.id:
        raise GuardErro("Quem confirmou pelo restaurante não pode aprovar pelo BPO.")
    validar(db, doc)
    impedimentos = impedimentos_aprovacao(doc)
    if impedimentos:
        raise GuardErro("Aprovação bloqueada: " + " | ".join(impedimentos[:5]))
    faltando = set(aceites_exigidos(doc)) - set(aceites or ())
    if faltando:
        raise GuardErro("Marque a ciência: " + " | ".join(ACEITES[a] for a in sorted(faltando)))
    doc.status = StatusDocumentoCompra.APROVADO
    doc.aprovado_por_id, doc.aprovado_em = usuario.id, agora()
    doc.aprovacao_obs = (observacao or "").strip()[:2000] or None
    audit.registrar(db, "notinha.aprovada_bpo", usuario, "documento_compra", doc.id,
                    {"observacao": observacao, "aceites": sorted(aceites or ()), "valor_total": str(doc.valor_total)}, ip)


def _recusar(doc: DocumentoCompra, usuario: Usuario, motivo: str, momento) -> None:
    doc.status = StatusDocumentoCompra.RECUSADO
    doc.recusado_por_id, doc.recusado_em, doc.motivo_recusa = usuario.id, momento, motivo[:2000]
    doc.concluido_em = momento


def recusar(db: Session, doc: DocumentoCompra, usuario: Usuario, motivo: str, ip: str | None = None) -> None:
    _exigir_bpo(usuario)
    texto = _exigir_justificativa(motivo, "O motivo")
    if doc.status in (StatusDocumentoCompra.LIBERADO, StatusDocumentoCompra.LANCADO, StatusDocumentoCompra.RECUSADO):
        raise GuardErro("Esta notinha não pode mais ser recusada.")
    _recusar(doc, usuario, texto, agora())
    intervencoes.registrar(db, doc, usuario, intervencoes.BLOQUEAR_NOTA, texto)
    audit.registrar(db, "notinha.recusada", usuario, "documento_compra", doc.id, {"motivo": texto}, ip)


def devolver_para_conferencia(db: Session, doc: DocumentoCompra, usuario: Usuario, motivo: str,
                              ip: str | None = None) -> None:
    """Reabre para correção. As aprovações já dadas são descartadas (precisam ser refeitas)."""
    _exigir_bpo(usuario)
    texto = _exigir_justificativa(motivo, "O motivo")
    if doc.status not in (StatusDocumentoCompra.AGUARDANDO_RESTAURANTE, StatusDocumentoCompra.AGUARDANDO_BPO,
                          StatusDocumentoCompra.APROVADO):
        raise GuardErro("Só é possível devolver notinhas aguardando aprovação ou aprovadas e ainda não liberadas.")
    anterior = {"status": doc.status.value, "confirmado_por_id": doc.confirmado_por_id, "aprovado_por_id": doc.aprovado_por_id}
    doc.status = StatusDocumentoCompra.EM_CONFERENCIA
    doc.confirmado_por_id = doc.confirmado_em = doc.confirmacao_obs = doc.confirmacao_ip = None
    doc.aprovado_por_id = doc.aprovado_em = doc.aprovacao_obs = None
    intervencoes.registrar(db, doc, usuario, intervencoes.REANALISAR, texto)
    audit.registrar(db, "notinha.devolvida_conferencia", usuario, "documento_compra", doc.id,
                    {"motivo": texto, **anterior}, ip)


# ------------------------------------------------------------------ Asura
def impedimentos_para_lancar(doc: DocumentoCompra) -> list[str]:
    """Portão verificado pelo agente imediatamente antes de enviar ao Asura."""
    problemas = []
    if doc.status not in (StatusDocumentoCompra.APROVADO, StatusDocumentoCompra.LIBERADO):
        problemas.append(f"status {doc.status.value}")
    if not doc.confirmado_por_id or not doc.aprovado_por_id:
        problemas.append("faltam as duas aprovações")
    elif doc.confirmado_por_id == doc.aprovado_por_id:
        problemas.append("as duas aprovações foram da mesma pessoa")
    problemas += impedimentos_aprovacao(doc)
    for it in doc.itens:
        if not it.produto or not it.produto.codigo:
            problemas.append(f"item {it.ordem} sem código de produto do Asura")
    return problemas


def liberar_lancamento(db: Session, doc: DocumentoCompra, usuario: Usuario, ip: str | None = None) -> LancamentoAsura:
    _exigir_bpo(usuario)
    if doc.status != StatusDocumentoCompra.APROVADO:
        raise GuardErro("Só notinhas aprovadas pelo restaurante e pelo BPO podem ser liberadas.")
    problemas = impedimentos_para_lancar(doc)
    if problemas:
        raise GuardErro("Lançamento bloqueado: " + " | ".join(problemas[:5]))
    referencia = doc.chave_acesso or f"notinha:{doc.id}"
    if db.execute(select(LancamentoAsura.id).where(
            (LancamentoAsura.referencia == referencia) | (LancamentoAsura.chave_acesso == doc.chave_acesso)
            if doc.chave_acesso else LancamentoAsura.referencia == referencia)).first():
        raise GuardErro("Já existe lançamento no Asura para este documento (mesma chave de acesso).")
    lanc = LancamentoAsura(documento_compra=doc, referencia=referencia, chave_acesso=doc.chave_acesso,
                           status=StatusLancamento.PENDENTE, tentativas=0)
    db.add(lanc)
    doc.status = StatusDocumentoCompra.LIBERADO
    db.flush()
    audit.registrar(db, "notinha.liberada_asura", usuario, "documento_compra", doc.id,
                    {"referencia": referencia, "lancamento_id": lanc.id}, ip)
    return lanc


def montar_documento(doc: DocumentoCompra) -> DocumentoEntrada:
    return DocumentoEntrada(
        referencia=doc.chave_acesso or f"notinha:{doc.id}", origem="notinha_ocr", tipo_documento=doc.tipo.value,
        chave_acesso=doc.chave_acesso, numero=doc.numero, serie=doc.serie,
        modelo=doc.chave_acesso[20:22] if doc.chave_acesso else None, data_emissao=doc.data_emissao,
        fornecedor_cnpj=doc.cnpj_emitente, fornecedor_razao_social=doc.estabelecimento,
        restaurante_cnpj=doc.restaurante.cnpj, valor_produtos=doc.valor_itens,
        valor_desconto=Decimal(doc.valor_desconto or 0), valor_frete=Decimal("0"), valor_seguro=Decimal("0"),
        valor_outros=Decimal("0"), valor_icms_st=Decimal("0"), valor_ipi=Decimal("0"),
        valor_total=Decimal(doc.valor_total or 0), protocolo_autorizacao=None,
        valor_acrescimo=Decimal(doc.valor_acrescimo or 0), imagens_sha256=[p.sha256 for p in doc.paginas],
        itens=[ItemEntrada(
            numero_item=i.ordem, codigo_fornecedor=i.codigo or "", descricao=i.descricao, ean=i.ean, ncm=None, cfop=None,
            unidade=i.unidade, quantidade=Decimal(i.quantidade), valor_unitario=Decimal(i.valor_unitario),
            valor_total=Decimal(i.valor_total), valor_desconto=Decimal(i.valor_desconto or 0),
            produto_asura=i.produto.codigo if i.produto else None, fator_conversao=i.fator_conversao,
        ) for i in doc.itens],
    )
