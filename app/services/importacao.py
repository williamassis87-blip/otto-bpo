"""Pipeline único de importação, usado por todos os canais (upload, pasta, e-mail, API).

Nenhuma etapa daqui lança nota no Asura. A nota entra como RECEBIDA (ou
QUARENTENA, quando já há irregularidade estrutural) e segue o fluxo de
validação e dupla aprovação das fases seguintes.
"""
from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePath

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import audit
from app.config import settings
from app.models import (
    ArquivoRecebido,
    Fornecedor,
    LoteImportacao,
    NivelRisco,
    NotaFiscal,
    NotaItem,
    Ocorrencia,
    OrigemImportacao,
    Restaurante,
    ResultadoImportacao,
    StatusNota,
    Usuario,
    XmlArquivo,
)
from app.nfe.parser import DadosNFe, XmlInvalido, ler_xml

CSTAT_AUTORIZADA = {"100", "150"}  # 150 = autorizada fora de prazo


class ArquivoRecusado(Exception):
    pass


@dataclass
class ResultadoArquivo:
    nome: str
    resultado: ResultadoImportacao
    mensagem: str
    nota_id: int | None = None
    chave: str | None = None


@dataclass
class ResultadoLote:
    lote_id: int
    arquivos: list[ResultadoArquivo] = field(default_factory=list)

    @property
    def importados(self) -> int:
        return sum(a.resultado == ResultadoImportacao.IMPORTADO for a in self.arquivos)

    @property
    def duplicados(self) -> int:
        return sum(a.resultado == ResultadoImportacao.DUPLICADO for a in self.arquivos)

    @property
    def erros(self) -> int:
        return sum(a.resultado == ResultadoImportacao.ERRO for a in self.arquivos)


def sha256(conteudo: bytes) -> str:
    return hashlib.sha256(conteudo).hexdigest()


def _nome_seguro(nome: str) -> str:
    return (PurePath(nome.replace("\\", "/")).name or "sem_nome")[:300]


def expandir_arquivos(nome: str, conteudo: bytes) -> list[tuple[str, bytes]]:
    """Recebe um arquivo e devolve a lista de arquivos a importar.

    ZIPs são abertos (um nível só) com limites contra zip-bomb. Qualquer outro
    tipo é devolvido como está; a validação acontece no parser.
    """
    nome = _nome_seguro(nome)
    if not nome.lower().endswith(".zip"):
        return [(nome, conteudo)]
    if len(conteudo) > settings.max_zip_bytes:
        raise ArquivoRecusado(f"ZIP maior que o limite de {settings.max_zip_bytes // (1024 * 1024)} MB.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(conteudo))
    except zipfile.BadZipFile as exc:
        raise ArquivoRecusado("ZIP corrompido ou inválido.") from exc
    entradas = [i for i in zf.infolist() if not i.is_dir()]
    if len(entradas) > settings.max_files_per_batch:
        raise ArquivoRecusado(f"ZIP com mais de {settings.max_files_per_batch} arquivos.")
    if sum(i.file_size for i in entradas) > settings.max_zip_uncompressed:
        raise ArquivoRecusado("ZIP descompactado excede o limite permitido.")
    saida = []
    for info in entradas:
        if info.flag_bits & 0x1:
            raise ArquivoRecusado("ZIP protegido por senha não é suportado.")
        if info.file_size > settings.max_xml_bytes:
            saida.append((_nome_seguro(info.filename), b""))  # vira erro de tamanho no pipeline
            continue
        with zf.open(info) as fh:
            dados = fh.read(settings.max_xml_bytes + 1)
        saida.append((f"{nome}/{_nome_seguro(info.filename)}", dados))
    return saida


def _ocorrencia(db: Session, nota: NotaFiscal, codigo: str, descricao: str, nivel: NivelRisco) -> None:
    db.add(Ocorrencia(nota=nota, codigo=codigo, descricao=descricao, nivel=nivel))


_ORDEM_RISCO = [NivelRisco.BAIXO, NivelRisco.MEDIO, NivelRisco.ALTO, NivelRisco.CRITICO]


def _registrar_nota(
    db: Session, dados: DadosNFe, xml: XmlArquivo, origem: OrigemImportacao, usuario: Usuario | None
) -> NotaFiscal:
    restaurante = None
    if dados.destinatario_cnpj:
        restaurante = db.execute(
            select(Restaurante).where(Restaurante.cnpj == dados.destinatario_cnpj, Restaurante.ativo.is_(True))
        ).scalar_one_or_none()

    fornecedor = db.execute(
        select(Fornecedor).where(Fornecedor.cnpj == dados.emitente_cnpj)
    ).scalar_one_or_none()
    fornecedor_novo = fornecedor is None
    if fornecedor_novo:
        fornecedor = Fornecedor(
            cnpj=dados.emitente_cnpj,
            razao_social=dados.emitente_razao_social[:200],
            nome_fantasia=(dados.emitente_fantasia or "")[:200] or None,
            homologado=False,
        )
        db.add(fornecedor)

    nota = NotaFiscal(
        chave_acesso=dados.chave_acesso,
        modelo=dados.modelo,
        numero=dados.numero,
        serie=dados.serie,
        data_emissao=dados.data_emissao,
        natureza_operacao=(dados.natureza_operacao or "")[:200] or None,
        emitente_cnpj=dados.emitente_cnpj,
        emitente_razao_social=dados.emitente_razao_social[:200],
        destinatario_cnpj=dados.destinatario_cnpj,
        destinatario_razao_social=(dados.destinatario_razao_social or "")[:200] or None,
        fornecedor=fornecedor,
        restaurante=restaurante,
        xml=xml,
        valor_produtos=dados.valor_produtos,
        valor_desconto=dados.valor_desconto,
        valor_frete=dados.valor_frete,
        valor_seguro=dados.valor_seguro,
        valor_outros=dados.valor_outros,
        valor_icms=dados.valor_icms,
        valor_icms_st=dados.valor_icms_st,
        valor_ipi=dados.valor_ipi,
        valor_pis=dados.valor_pis,
        valor_cofins=dados.valor_cofins,
        valor_total_tributos=dados.valor_total_tributos,
        valor_total=dados.valor_total,
        protocolo_numero=dados.protocolo_numero,
        protocolo_cstat=dados.protocolo_cstat,
        protocolo_data=dados.protocolo_data,
        chave_dv_valido=dados.chave_dv_valido,
        chave_consistente=dados.chave_consistente,
        status=StatusNota.RECEBIDA,
        origem=origem,
        importado_por_id=usuario.id if usuario else None,
    )
    for it in dados.itens:
        nota.itens.append(
            NotaItem(
                numero_item=it.numero_item,
                codigo_produto=it.codigo_produto[:60],
                ean=it.ean[:14] if it.ean else None,
                descricao=it.descricao[:300],
                ncm=it.ncm,
                cfop=it.cfop,
                unidade=it.unidade[:6],
                quantidade=it.quantidade,
                valor_unitario=it.valor_unitario,
                valor_total=it.valor_total,
                valor_desconto=it.valor_desconto,
                valor_frete=it.valor_frete,
                valor_icms=it.valor_icms,
                valor_ipi=it.valor_ipi,
                valor_pis=it.valor_pis,
                valor_cofins=it.valor_cofins,
            )
        )
    db.add(nota)

    # Validações estruturais feitas já na importação. O motor completo do
    # BPO Guard (SEFAZ, histórico, valores) entra na Fase 3.
    quarentena = False
    if restaurante is None:
        quarentena = True
        motivo = (
            f"CNPJ destinatário {dados.destinatario_cnpj} não pertence a nenhum restaurante ativo."
            if dados.destinatario_cnpj
            else "Nota sem destinatário identificado."
        )
        _ocorrencia(db, nota, "DESTINATARIO_DESCONHECIDO", motivo, NivelRisco.CRITICO)
    for problema in dados.inconsistencias_chave:
        quarentena = True
        _ocorrencia(db, nota, "CHAVE_INCONSISTENTE", problema, NivelRisco.CRITICO)
    if dados.protocolo_cstat is None:
        _ocorrencia(
            db, nota, "SEM_PROTOCOLO",
            "XML sem protocolo de autorização (nfeProc). Exige consulta à SEFAZ.", NivelRisco.ALTO,
        )
        quarentena = True
    elif dados.protocolo_cstat not in CSTAT_AUTORIZADA:
        quarentena = True
        _ocorrencia(
            db, nota, "PROTOCOLO_NAO_AUTORIZADO",
            f"Protocolo com cStat {dados.protocolo_cstat} (esperado 100 ou 150).", NivelRisco.CRITICO,
        )
    if fornecedor_novo or not fornecedor.homologado:
        _ocorrencia(
            db, nota, "FORNECEDOR_NAO_HOMOLOGADO",
            f"Fornecedor {dados.emitente_razao_social} ({dados.emitente_cnpj}) ainda não homologado pelo BPO.",
            NivelRisco.MEDIO,
        )

    db.flush()
    niveis = [o.nivel for o in nota.ocorrencias] or [NivelRisco.BAIXO]
    nota.nivel_risco = max(niveis, key=_ORDEM_RISCO.index)
    if quarentena:
        nota.status = StatusNota.QUARENTENA
    return nota


def importar_arquivo(
    db: Session,
    nome: str,
    conteudo: bytes,
    origem: OrigemImportacao,
    usuario: Usuario | None = None,
    lote: LoteImportacao | None = None,
    remetente: str | None = None,
    ip: str | None = None,
) -> ResultadoArquivo:
    """Importa um único XML. Cada arquivo usa um savepoint próprio: um erro não
    derruba o lote inteiro."""
    nome = nome[:300]
    digest = sha256(conteudo) if conteudo else None
    resultado: ResultadoArquivo

    def registrar(res: ResultadoArquivo) -> ResultadoArquivo:
        db.add(
            ArquivoRecebido(
                lote=lote,
                origem=origem,
                nome_arquivo=nome,
                sha256=digest,
                tamanho_bytes=len(conteudo),
                resultado=res.resultado,
                mensagem=res.mensagem[:2000],
                nota_id=res.nota_id,
                usuario_id=usuario.id if usuario else None,
                remetente=remetente,
            )
        )
        audit.registrar(
            db, f"importacao.{res.resultado.value}", usuario,
            entidade="nota_fiscal" if res.nota_id else None, entidade_id=res.nota_id,
            detalhes={"arquivo": nome, "sha256": digest, "origem": origem.value, "mensagem": res.mensagem,
                      "chave": res.chave, "remetente": remetente},
            ip=ip,
        )
        return res

    if not conteudo or len(conteudo) > settings.max_xml_bytes:
        msg = "Arquivo vazio." if not conteudo else "Arquivo maior que o limite permitido."
        return registrar(ResultadoArquivo(nome, ResultadoImportacao.ERRO, msg))

    existente_xml = db.execute(select(XmlArquivo.id).where(XmlArquivo.sha256 == digest)).scalar()
    if existente_xml:
        nota_id = db.execute(select(NotaFiscal.id).where(NotaFiscal.xml_id == existente_xml)).scalar()
        return registrar(
            ResultadoArquivo(nome, ResultadoImportacao.DUPLICADO, "Arquivo idêntico já importado (mesmo hash).", nota_id)
        )

    try:
        dados = ler_xml(conteudo, settings.max_xml_bytes)
    except XmlInvalido as exc:
        return registrar(ResultadoArquivo(nome, ResultadoImportacao.ERRO, str(exc)))

    existente = db.execute(
        select(NotaFiscal).where(NotaFiscal.chave_acesso == dados.chave_acesso)
    ).scalar_one_or_none()
    if existente:
        # Mesma chave com conteúdo diferente: possível adulteração do XML.
        _ocorrencia(
            db, existente, "XML_DIVERGENTE_MESMA_CHAVE",
            f"Recebido outro XML com a mesma chave e conteúdo diferente (arquivo {nome}, hash {digest[:12]}…).",
            NivelRisco.CRITICO,
        )
        if existente.status not in (StatusNota.LANCADA,):
            existente.status = StatusNota.QUARENTENA
            existente.nivel_risco = NivelRisco.CRITICO
        return registrar(
            ResultadoArquivo(
                nome, ResultadoImportacao.DUPLICADO,
                "Chave de acesso já importada com conteúdo diferente. Nota original enviada para quarentena.",
                existente.id, dados.chave_acesso,
            )
        )

    savepoint = db.begin_nested()
    try:
        xml = XmlArquivo(sha256=digest, tamanho_bytes=len(conteudo), conteudo=conteudo)
        db.add(xml)
        nota = _registrar_nota(db, dados, xml, origem, usuario)
        savepoint.commit()
    except IntegrityError:
        savepoint.rollback()
        return registrar(
            ResultadoArquivo(nome, ResultadoImportacao.DUPLICADO, "Nota importada simultaneamente por outro processo.",
                             chave=dados.chave_acesso)
        )

    msg = "Importada" if nota.status == StatusNota.RECEBIDA else "Importada e enviada para quarentena"
    return registrar(ResultadoArquivo(nome, ResultadoImportacao.IMPORTADO, msg, nota.id, dados.chave_acesso))


def importar_lote(
    db: Session,
    arquivos: list[tuple[str, bytes]],
    origem: OrigemImportacao,
    usuario: Usuario | None = None,
    descricao: str | None = None,
    remetente: str | None = None,
    ip: str | None = None,
) -> ResultadoLote:
    lote = LoteImportacao(origem=origem, usuario_id=usuario.id if usuario else None, descricao=descricao)
    db.add(lote)
    db.flush()
    res = ResultadoLote(lote_id=lote.id)

    expandidos: list[tuple[str, bytes]] = []
    for nome, conteudo in arquivos:
        try:
            expandidos.extend(expandir_arquivos(nome, conteudo))
        except ArquivoRecusado as exc:
            db.add(ArquivoRecebido(
                lote=lote, origem=origem, nome_arquivo=_nome_seguro(nome), sha256=sha256(conteudo),
                tamanho_bytes=len(conteudo), resultado=ResultadoImportacao.ERRO, mensagem=str(exc),
                usuario_id=usuario.id if usuario else None, remetente=remetente,
            ))
            res.arquivos.append(ResultadoArquivo(_nome_seguro(nome), ResultadoImportacao.ERRO, str(exc)))

    if len(expandidos) > settings.max_files_per_batch:
        raise ArquivoRecusado(f"Lote com mais de {settings.max_files_per_batch} arquivos. Divida em partes.")

    for nome, conteudo in expandidos:
        res.arquivos.append(importar_arquivo(db, nome, conteudo, origem, usuario, lote, remetente, ip))

    lote.total = len(res.arquivos)
    lote.importados, lote.duplicados, lote.erros = res.importados, res.duplicados, res.erros
    audit.registrar(
        db, "importacao.lote", usuario, entidade="lote_importacao", entidade_id=lote.id,
        detalhes={"origem": origem.value, "total": lote.total, "importados": lote.importados,
                  "duplicados": lote.duplicados, "erros": lote.erros},
        ip=ip,
    )
    db.commit()
    return res
