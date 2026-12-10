"""Leitura segura de XML de NF-e (modelo 55) e NFC-e (modelo 65), layout 4.00.

Segurança:
- Recusa qualquer XML com DOCTYPE/ENTITY (bloqueia XXE e "billion laughs").
- Parser lxml sem rede, sem DTD, sem resolução de entidades e sem huge_tree.
- Limite de tamanho aplicado antes do parse.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation

from lxml import etree

from app.nfe.chave import decompor, dv_valido

NS = "http://www.portalfiscal.inf.br/nfe"
N = {"n": NS}
_DOCTYPE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)


class XmlInvalido(Exception):
    """XML mal formado, inseguro ou que não é uma NF-e reconhecida."""


@dataclass
class ItemNFe:
    numero_item: int
    codigo_produto: str
    ean: str | None
    descricao: str
    ncm: str | None
    cfop: str | None
    unidade: str
    quantidade: Decimal
    valor_unitario: Decimal
    valor_total: Decimal
    valor_desconto: Decimal = Decimal("0")
    valor_frete: Decimal = Decimal("0")
    valor_icms: Decimal = Decimal("0")
    valor_ipi: Decimal = Decimal("0")
    valor_pis: Decimal = Decimal("0")
    valor_cofins: Decimal = Decimal("0")
    valor_seguro: Decimal = Decimal("0")
    valor_outros: Decimal = Decimal("0")
    ind_total: bool = True  # indTot=1: o vProd do item compõe o vProd da nota


@dataclass
class DadosNFe:
    chave_acesso: str
    modelo: str
    numero: str
    serie: str
    data_emissao: datetime | None
    natureza_operacao: str | None
    tipo_operacao: str | None  # 0 = entrada, 1 = saída (do ponto de vista do emitente)
    emitente_cnpj: str
    emitente_razao_social: str
    emitente_fantasia: str | None
    destinatario_cnpj: str | None
    destinatario_razao_social: str | None
    valor_produtos: Decimal
    valor_desconto: Decimal
    valor_frete: Decimal
    valor_seguro: Decimal
    valor_outros: Decimal
    valor_icms: Decimal
    valor_icms_st: Decimal
    valor_ipi: Decimal
    valor_pis: Decimal
    valor_cofins: Decimal
    valor_total_tributos: Decimal
    valor_total: Decimal
    protocolo_numero: str | None
    protocolo_cstat: str | None
    protocolo_data: datetime | None
    chave_dv_valido: bool
    chave_consistente: bool
    inconsistencias_chave: list[str] = field(default_factory=list)
    itens: list[ItemNFe] = field(default_factory=list)
    # Campos usados pelo BPO Guard (Fase 3)
    ambiente: str | None = None  # tpAmb: 1 = produção, 2 = homologação (sem valor fiscal)
    finalidade: str | None = None  # finNFe: 1 normal, 2 complementar, 3 ajuste, 4 devolução
    valor_ii: Decimal = Decimal("0")
    valor_fcp_st: Decimal = Decimal("0")
    valor_ipi_devol: Decimal = Decimal("0")
    valor_icms_deson: Decimal = Decimal("0")
    ind_deduz_deson: bool = False  # indDeduzDeson=1: vICMSDeson é abatido do vNF (NT 2023.004)


def _parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
    )


def _txt(el, path: str) -> str | None:
    if el is None:
        return None
    found = el.find(path, N)
    if found is None or found.text is None:
        return None
    value = found.text.strip()
    return value or None


def _dec(el, path: str) -> Decimal:
    value = _txt(el, path)
    if value is None:
        return Decimal("0")
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise XmlInvalido(f"Valor numérico inválido em {path}: {value!r}") from exc


def _obrig(el, path: str, descricao: str) -> str:
    value = _txt(el, path)
    if value is None:
        raise XmlInvalido(f"Campo obrigatório ausente: {descricao} ({path}).")
    return value


def _data(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        try:
            return datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            return None


def _soma_impostos(imposto, grupo_tag: str, campo: str) -> Decimal:
    """Soma um campo dentro de qualquer subgrupo (ex.: ICMS00, ICMS20, ICMSSN102...)."""
    if imposto is None:
        return Decimal("0")
    total = Decimal("0")
    for grupo in imposto.findall(f"n:{grupo_tag}", N):
        for el in grupo.iter(f"{{{NS}}}{campo}"):
            if el.text:
                try:
                    total += Decimal(el.text.strip())
                except InvalidOperation:
                    pass
    return total


def ler_xml(conteudo: bytes, max_bytes: int = 5 * 1024 * 1024) -> DadosNFe:
    if not conteudo:
        raise XmlInvalido("Arquivo vazio.")
    if len(conteudo) > max_bytes:
        raise XmlInvalido(f"Arquivo maior que o limite de {max_bytes // 1024} KB.")
    if _DOCTYPE.search(conteudo):
        raise XmlInvalido("XML recusado por segurança: contém DOCTYPE/ENTITY.")

    try:
        root = etree.fromstring(conteudo, parser=_parser())
    except etree.XMLSyntaxError as exc:
        raise XmlInvalido(f"XML mal formado: {exc}") from exc

    if root.tag == f"{{{NS}}}nfeProc":
        nfe = root.find("n:NFe", N)
        prot = root.find("n:protNFe/n:infProt", N)
    elif root.tag == f"{{{NS}}}NFe":
        nfe, prot = root, None
    else:
        raise XmlInvalido("O arquivo não é uma NF-e (raiz esperada: nfeProc ou NFe no namespace da SEFAZ).")
    if nfe is None:
        raise XmlInvalido("Elemento NFe não encontrado.")

    inf = nfe.find("n:infNFe", N)
    if inf is None:
        raise XmlInvalido("Elemento infNFe não encontrado.")
    versao = inf.get("versao")
    if versao and not versao.startswith("4."):
        raise XmlInvalido(f"Versão de layout não suportada: {versao} (suportada: 4.00).")

    id_attr = inf.get("Id") or ""
    chave = id_attr[3:] if id_attr.startswith("NFe") else ""
    if len(chave) != 44:
        raise XmlInvalido("Chave de acesso ausente ou com tamanho inválido no atributo Id.")

    ide = inf.find("n:ide", N)
    emit = inf.find("n:emit", N)
    dest = inf.find("n:dest", N)
    tot = inf.find("n:total/n:ICMSTot", N)
    if ide is None or emit is None or tot is None:
        raise XmlInvalido("Estrutura incompleta: faltam os grupos ide, emit ou total.")

    modelo = _obrig(ide, "n:mod", "modelo")
    numero = _obrig(ide, "n:nNF", "número da nota")
    serie = _obrig(ide, "n:serie", "série")
    emit_doc = _txt(emit, "n:CNPJ") or _txt(emit, "n:CPF")
    if not emit_doc:
        raise XmlInvalido("CNPJ/CPF do emitente ausente.")
    dest_doc = (_txt(dest, "n:CNPJ") or _txt(dest, "n:CPF")) if dest is not None else None

    # Consistência entre chave e conteúdo
    inconsistencias: list[str] = []
    dv_ok = dv_valido(chave)
    if not dv_ok:
        inconsistencias.append("Dígito verificador da chave de acesso inválido.")
    try:
        comp = decompor(chave)
        if comp.modelo != modelo:
            inconsistencias.append(f"Modelo na chave ({comp.modelo}) difere do XML ({modelo}).")
        if comp.serie != serie.zfill(3):
            inconsistencias.append(f"Série na chave ({comp.serie}) difere do XML ({serie}).")
        if comp.numero != numero.zfill(9):
            inconsistencias.append(f"Número na chave ({comp.numero}) difere do XML ({numero}).")
        if comp.cnpj_emitente != emit_doc.zfill(14):
            inconsistencias.append("CNPJ do emitente na chave difere do XML.")
        cuf = _txt(ide, "n:cUF")
        if cuf and comp.cuf != cuf:
            inconsistencias.append(f"UF na chave ({comp.cuf}) difere do XML ({cuf}).")
        emissao = _data(_txt(ide, "n:dhEmi") or _txt(ide, "n:dEmi"))
        if emissao and comp.aamm != emissao.strftime("%y%m"):
            inconsistencias.append(
                f"Ano/mês na chave ({comp.aamm[2:]}/{comp.aamm[:2]}) difere da data de emissão "
                f"({emissao.strftime('%m/%y')})."
            )
    except ValueError as exc:
        inconsistencias.append(str(exc))
    if prot is not None:
        ch_prot = _txt(prot, "n:chNFe")
        if ch_prot and ch_prot != chave:
            inconsistencias.append("Chave do protocolo de autorização difere da chave da nota.")

    itens: list[ItemNFe] = []
    for det in inf.findall("n:det", N):
        prod = det.find("n:prod", N)
        if prod is None:
            raise XmlInvalido("Item sem grupo prod.")
        imposto = det.find("n:imposto", N)
        ean = _txt(prod, "n:cEAN")
        itens.append(
            ItemNFe(
                numero_item=int(det.get("nItem") or len(itens) + 1),
                codigo_produto=_obrig(prod, "n:cProd", "código do produto"),
                ean=None if ean in (None, "SEM GTIN") else ean,
                descricao=_obrig(prod, "n:xProd", "descrição do produto"),
                ncm=_txt(prod, "n:NCM"),
                cfop=_txt(prod, "n:CFOP"),
                unidade=_obrig(prod, "n:uCom", "unidade"),
                quantidade=_dec(prod, "n:qCom"),
                valor_unitario=_dec(prod, "n:vUnCom"),
                valor_total=_dec(prod, "n:vProd"),
                valor_desconto=_dec(prod, "n:vDesc"),
                valor_frete=_dec(prod, "n:vFrete"),
                valor_icms=_soma_impostos(imposto, "ICMS", "vICMS"),
                valor_ipi=_soma_impostos(imposto, "IPI", "vIPI"),
                valor_pis=_soma_impostos(imposto, "PIS", "vPIS"),
                valor_cofins=_soma_impostos(imposto, "COFINS", "vCOFINS"),
                valor_seguro=_dec(prod, "n:vSeg"),
                valor_outros=_dec(prod, "n:vOutro"),
                ind_total=_txt(prod, "n:indTot") != "0",
            )
        )
    if not itens:
        raise XmlInvalido("A nota não possui itens (det).")

    return DadosNFe(
        chave_acesso=chave,
        modelo=modelo,
        numero=numero,
        serie=serie,
        data_emissao=_data(_txt(ide, "n:dhEmi") or _txt(ide, "n:dEmi")),
        natureza_operacao=_txt(ide, "n:natOp"),
        tipo_operacao=_txt(ide, "n:tpNF"),
        emitente_cnpj=emit_doc,
        emitente_razao_social=_obrig(emit, "n:xNome", "razão social do emitente"),
        emitente_fantasia=_txt(emit, "n:xFant"),
        destinatario_cnpj=dest_doc,
        destinatario_razao_social=_txt(dest, "n:xNome") if dest is not None else None,
        valor_produtos=_dec(tot, "n:vProd"),
        valor_desconto=_dec(tot, "n:vDesc"),
        valor_frete=_dec(tot, "n:vFrete"),
        valor_seguro=_dec(tot, "n:vSeg"),
        valor_outros=_dec(tot, "n:vOutro"),
        valor_icms=_dec(tot, "n:vICMS"),
        valor_icms_st=_dec(tot, "n:vST"),
        valor_ipi=_dec(tot, "n:vIPI"),
        valor_pis=_dec(tot, "n:vPIS"),
        valor_cofins=_dec(tot, "n:vCOFINS"),
        valor_total_tributos=_dec(tot, "n:vTotTrib"),
        valor_total=_dec(tot, "n:vNF"),
        protocolo_numero=_txt(prot, "n:nProt"),
        protocolo_cstat=_txt(prot, "n:cStat"),
        protocolo_data=_data(_txt(prot, "n:dhRecbto")),
        chave_dv_valido=dv_ok,
        chave_consistente=not inconsistencias,
        inconsistencias_chave=inconsistencias,
        itens=itens,
        ambiente=_txt(ide, "n:tpAmb"),
        finalidade=_txt(ide, "n:finNFe"),
        valor_ii=_dec(tot, "n:vII"),
        valor_fcp_st=_dec(tot, "n:vFCPST"),
        valor_ipi_devol=_dec(tot, "n:vIPIDevol"),
        valor_icms_deson=_dec(tot, "n:vICMSDeson"),
        ind_deduz_deson=_txt(tot, "n:indDeduzDeson") == "1",
    )
