"""Catálogo de produtos do Asura e cadastro de produtos novos mediante aprovação.

Sem API pública do Asura, o catálogo entra pela exportação de produtos do próprio
Asura (CSV), que é a alternativa homologável: `importar_csv`. Quando houver
conector oficial, `ConectorAsura.consultar_produtos` substitui esta importação.

Produto novo: alguém solicita (PENDENTE_APROVACAO); OUTRA pessoa aprova. Se o
código do Asura ainda não existe, fica APROVADO_SEM_CODIGO até alguém cadastrar
no Asura e informar o código — e a notinha não é lançada antes disso.
Duplicados são recusados: mesma descrição normalizada ou EAN, ou similaridade alta.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.guard.motor import GuardErro, _exigir_perfil
from app.models import ProdutoAsura, SituacaoProduto, Usuario, agora
from app.produtos.correspondencia import pontuar
from app.produtos.normalizacao import normalizar

COLUNAS = {
    "codigo": ("codigo", "código", "cod", "cod_produto", "codigo_produto", "id"),
    "descricao": ("descricao", "descrição", "produto", "nome", "desc"),
    "unidade": ("unidade", "un", "und", "unid", "unidade_medida"),
    "ean": ("ean", "gtin", "codigo_barras", "código de barras", "cod_barras", "barras"),
}
SIMILAR_DEMAIS = 0.92


@dataclass
class ResultadoImportacaoCatalogo:
    novos: int = 0
    atualizados: int = 0
    ignorados: int = 0
    erros: list[str] | None = None


def importar_csv(db: Session, conteudo: bytes, usuario: Usuario) -> ResultadoImportacaoCatalogo:
    _exigir_perfil(usuario)
    texto = conteudo.decode("utf-8-sig", errors="replace") if conteudo[:3] == b"\xef\xbb\xbf" or _utf8(conteudo) \
        else conteudo.decode("latin-1")
    try:
        dialeto = csv.Sniffer().sniff(texto[:4096], delimiters=";,\t|")
    except csv.Error:
        dialeto = csv.excel
        dialeto.delimiter = ";"
    leitor = csv.DictReader(io.StringIO(texto), dialect=dialeto)
    mapa = {}
    for campo, nomes in COLUNAS.items():
        for col in leitor.fieldnames or []:
            if col and col.strip().lower() in nomes:
                mapa[campo] = col
                break
    if "codigo" not in mapa or "descricao" not in mapa:
        raise GuardErro("O CSV precisa das colunas de código e descrição do produto (ex.: codigo;descricao;unidade;ean).")
    res = ResultadoImportacaoCatalogo(erros=[])
    existentes = {p.codigo: p for p in db.execute(select(ProdutoAsura).where(ProdutoAsura.codigo.is_not(None))).scalars()}
    for n, linha in enumerate(leitor, start=2):
        codigo = (linha.get(mapa["codigo"]) or "").strip()
        descricao = (linha.get(mapa["descricao"]) or "").strip()
        if not codigo or not descricao:
            res.ignorados += 1
            continue
        unidade = ((linha.get(mapa.get("unidade", "")) or "UN").strip().upper() or "UN")[:10]
        ean = "".join(c for c in (linha.get(mapa.get("ean", "")) or "") if c.isdigit())[:14] or None
        p = existentes.get(codigo)
        if p is None:
            p = ProdutoAsura(codigo=codigo[:60], origem="catalogo_asura", situacao=SituacaoProduto.ATIVO)
            db.add(p)
            existentes[codigo] = p
            res.novos += 1
        else:
            res.atualizados += 1
        p.descricao, p.unidade, p.ean = descricao[:300], unidade, ean
        p.descricao_normalizada = normalizar(descricao)[:300]
        p.atualizado_em = agora()
    db.flush()
    audit.registrar(db, "produto.catalogo_importado", usuario, None, None,
                    {"novos": res.novos, "atualizados": res.atualizados, "ignorados": res.ignorados})
    return res


def _utf8(b: bytes) -> bool:
    try:
        b.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def possiveis_duplicados(db: Session, descricao: str, ean: str | None = None) -> list[ProdutoAsura]:
    texto = normalizar(descricao)
    candidatos = db.execute(select(ProdutoAsura).where(ProdutoAsura.situacao != SituacaoProduto.RECUSADO)).scalars()
    out = []
    for p in candidatos:
        if p.descricao_normalizada == texto or (ean and p.ean == ean):
            out.append(p)
            continue
        score, _ = pontuar(texto, p.descricao_normalizada)
        if score >= SIMILAR_DEMAIS:
            out.append(p)
    return out


def solicitar_produto(db: Session, descricao: str, unidade: str, usuario: Usuario, ean: str | None = None,
                      observacao: str | None = None) -> ProdutoAsura:
    """Pede o cadastro de um produto novo. Recusa se já existir igual ou quase igual (regra 6)."""
    _exigir_perfil(usuario)
    descricao = (descricao or "").strip().upper()
    if len(descricao) < 3:
        raise GuardErro("Informe a descrição do produto.")
    dup = possiveis_duplicados(db, descricao, ean)
    if dup:
        nomes = "; ".join(f"{p.codigo or 'sem código'} - {p.descricao}" for p in dup[:3])
        raise GuardErro(f"Já existe produto igual ou muito parecido: {nomes}. Vincule ao existente.")
    p = ProdutoAsura(descricao=descricao[:300], descricao_normalizada=normalizar(descricao)[:300],
                     unidade=(unidade or "UN").upper()[:10], ean=ean, situacao=SituacaoProduto.PENDENTE_APROVACAO,
                     origem="solicitado", solicitado_por_id=usuario.id, observacao=observacao)
    db.add(p)
    db.flush()
    audit.registrar(db, "produto.solicitado", usuario, "produto", p.id, {"descricao": p.descricao, "unidade": p.unidade})
    return p


def decidir_produto(db: Session, produto: ProdutoAsura, usuario: Usuario, aprovar: bool,
                    codigo_asura: str | None = None, observacao: str | None = None) -> ProdutoAsura:
    """Aprova (outra pessoa, nunca quem pediu) ou recusa um cadastro novo; ou informa o código do Asura."""
    _exigir_perfil(usuario)
    codigo_asura = (codigo_asura or "").strip() or None
    if produto.situacao == SituacaoProduto.PENDENTE_APROVACAO:
        if produto.solicitado_por_id == usuario.id:
            raise GuardErro("Quem solicitou o cadastro não pode aprová-lo.")
    elif not (produto.situacao == SituacaoProduto.APROVADO_SEM_CODIGO and aprovar and codigo_asura):
        raise GuardErro("Este produto não está aguardando decisão.")
    if codigo_asura and db.execute(select(ProdutoAsura).where(ProdutoAsura.codigo == codigo_asura,
                                                              ProdutoAsura.id != produto.id)).first():
        raise GuardErro(f"O código {codigo_asura} já pertence a outro produto.")
    if aprovar:
        produto.situacao = SituacaoProduto.ATIVO if codigo_asura else SituacaoProduto.APROVADO_SEM_CODIGO
        produto.codigo = codigo_asura or produto.codigo
    else:
        produto.situacao = SituacaoProduto.RECUSADO
    produto.decidido_por_id = usuario.id
    produto.decidido_em = agora()
    if observacao:
        produto.observacao = observacao
    audit.registrar(db, "produto.aprovado" if aprovar else "produto.recusado", usuario, "produto", produto.id,
                    {"codigo": produto.codigo, "situacao": produto.situacao.value, "observacao": observacao})
    return produto
