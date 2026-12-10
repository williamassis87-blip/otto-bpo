"""Correspondência entre o produto lido (notinha/XML) e o produto do Asura.

Ordem de busca:
1. Vínculo memorizado (aprovado por uma pessoa antes)  -> automático, score 1.00
2. EAN igual a um produto ativo do catálogo            -> automático, score 0.99
3. Similaridade de texto + medida                        -> automático só se for SEGURO:
   score >= 0.90, margem >= 0.10 para o 2º colocado, medidas compatíveis e
   nenhuma variante divergente (ZERO, LIGHT, INTEGRAL...). Senão, vira sugestão.

Vínculo por similaridade não é memorizado sozinho: só o que uma pessoa aprova
(ou confirma ao corrigir) entra em `vinculos_produto` para as próximas compras.
Nenhum produto é criado aqui (regra 6).
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.models import ProdutoAsura, SituacaoProduto, Usuario, VinculoProduto, agora
from app.produtos.normalizacao import VARIANTES, medidas, normalizar, tokens_significativos

AUTOMATICO_MIN = Decimal("0.90")
MARGEM_MIN = Decimal("0.10")
SUGESTAO_MIN = Decimal("0.45")

MEMORIZADO, EAN, SIMILARIDADE, SUGERIDO, MANUAL = "memorizado", "ean", "similaridade", "sugerido", "manual"
VINCULO_LABEL = {MEMORIZADO: "memorizado", EAN: "EAN", SIMILARIDADE: "automático (similaridade)",
                 SUGERIDO: "sugestão", MANUAL: "manual"}


@dataclass
class Sugestao:
    produto_id: int
    codigo: str | None
    descricao: str
    unidade: str
    score: Decimal
    motivo: str

    def como_dict(self) -> dict:
        return {"produto_id": self.produto_id, "codigo": self.codigo, "descricao": self.descricao,
                "unidade": self.unidade, "score": str(self.score), "motivo": self.motivo}


@dataclass
class Correspondencia:
    produto_id: int | None
    tipo: str | None  # MEMORIZADO | EAN | SIMILARIDADE | None
    score: Decimal | None
    fator: Decimal | None
    sugestoes: list[Sugestao]


def _iguais(a: str, b: str) -> bool:
    if a == b:
        return True
    if min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)):
        return True  # REFRIG x REFRIGERANTE, MUSSAR x MUSSARELA
    return min(len(a), len(b)) >= 5 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.85  # erro de OCR


def pontuar(texto_item: str, texto_produto: str) -> tuple[Decimal, bool]:
    """(score 0-0.98, seguro?) entre duas descrições já normalizadas."""
    a, b = tokens_significativos(texto_item), tokens_significativos(texto_produto)
    if not a or not b:
        return Decimal("0"), False
    comuns_a = {x for x in a if any(_iguais(x, y) for y in b)}
    comuns_b = {y for y in b if any(_iguais(x, y) for x in a)}
    cobertura_item = Decimal(len(comuns_a)) / len(a)
    cobertura_prod = Decimal(len(comuns_b)) / len(b)
    score = Decimal("0.75") * cobertura_item + Decimal("0.25") * cobertura_prod
    seguro = True
    ma, mb = medidas(texto_item), medidas(texto_produto)
    if ma and mb:
        if ma & mb:
            score += Decimal("0.10")
        else:
            score *= Decimal("0.3")  # 2 L x 600 ML: produto diferente
            seguro = False
    elif ma or mb:
        seguro = False  # só um dos lados informa a medida
    variantes_divergentes = ({v for v in VARIANTES if v in b} ^ {v for v in VARIANTES if v in a})
    if variantes_divergentes:
        score *= Decimal("0.8")
        seguro = False
    return min(score, Decimal("0.98")).quantize(Decimal("0.001")), seguro


def fator_sugerido(unidade_item: str | None, unidade_produto: str, descricao: str) -> Decimal | None:
    """Fator para converter a quantidade da notinha na unidade do produto no Asura (None = pessoa decide)."""
    ui, up = (unidade_item or "UN").upper(), (unidade_produto or "UN").upper()
    equivalentes = {"UND": "UN", "UNID": "UN", "KGS": "KG", "LT": "L", "LTS": "L", "GR": "G"}
    ui, up = equivalentes.get(ui, ui), equivalentes.get(up, up)
    if ui == up:
        return Decimal("1")
    tabela = {("KG", "G"): Decimal("1000"), ("G", "KG"): Decimal("0.001"),
              ("L", "ML"): Decimal("1000"), ("ML", "L"): Decimal("0.001")}
    if (ui, up) in tabela:
        return tabela[(ui, up)]
    if ui in ("CX", "FD", "PCT", "PC", "DZ", "PAC") and up == "UN":
        m = re.search(r"(?:C/|COM\s*|CX\s*|FD\s*|PCT\s*|X\s*)(\d{1,3})\s*(?:UN|UND|X)?\b|(\d{1,3})\s*X\s*\d", descricao.upper())
        if m:
            return Decimal(m.group(1) or m.group(2))
        if ui == "DZ":
            return Decimal("12")
    return None


def _catalogo(db: Session) -> list[ProdutoAsura]:
    return db.execute(select(ProdutoAsura).where(ProdutoAsura.situacao.in_(
        (SituacaoProduto.ATIVO, SituacaoProduto.APROVADO_SEM_CODIGO)))).scalars().all()


def buscar_vinculo(db: Session, texto_normalizado: str, fornecedor_cnpj: str = "",
                   codigo: str | None = None) -> VinculoProduto | None:
    cnpjs = [fornecedor_cnpj, ""] if fornecedor_cnpj else [""]
    for cnpj in cnpjs:
        v = db.execute(select(VinculoProduto).where(
            VinculoProduto.fornecedor_cnpj == cnpj, VinculoProduto.texto_normalizado == texto_normalizado,
            VinculoProduto.ativo.is_(True))).scalar_one_or_none()
        if v:
            return v
        if codigo and cnpj:
            v = db.execute(select(VinculoProduto).where(
                VinculoProduto.fornecedor_cnpj == cnpj, VinculoProduto.codigo_fornecedor == codigo,
                VinculoProduto.ativo.is_(True))).scalars().first()
            if v:
                return v
    return None


def corresponder(db: Session, descricao: str, unidade: str | None = None, fornecedor_cnpj: str = "",
                 ean: str | None = None, codigo: str | None = None, catalogo: list[ProdutoAsura] | None = None,
                 automatico: bool = True) -> Correspondencia:
    texto = normalizar(descricao)
    vinculo = buscar_vinculo(db, texto, fornecedor_cnpj or "", codigo)
    if vinculo and vinculo.produto.situacao in (SituacaoProduto.ATIVO, SituacaoProduto.APROVADO_SEM_CODIGO):
        vinculo.usos += 1
        vinculo.ultimo_uso_em = agora()
        p = vinculo.produto
        sug = Sugestao(p.id, p.codigo, p.descricao, p.unidade, Decimal("1.000"), "vínculo memorizado")
        return Correspondencia(p.id, MEMORIZADO, Decimal("1.000"), vinculo.fator_conversao, [sug])

    catalogo = catalogo if catalogo is not None else _catalogo(db)
    if ean:
        por_ean = [p for p in catalogo if p.ean == ean]
        if len(por_ean) == 1:
            p = por_ean[0]
            sug = Sugestao(p.id, p.codigo, p.descricao, p.unidade, Decimal("0.990"), "EAN igual")
            return Correspondencia(p.id, EAN if automatico else None, Decimal("0.990"),
                                   fator_sugerido(unidade, p.unidade, descricao), [sug])

    pontuados = []
    for p in catalogo:
        score, seguro = pontuar(texto, p.descricao_normalizada)
        if score >= SUGESTAO_MIN:
            pontuados.append((score, seguro, p))
    pontuados.sort(key=lambda x: x[0], reverse=True)
    sugestoes = [Sugestao(p.id, p.codigo, p.descricao, p.unidade, s, "similaridade") for s, _, p in pontuados[:5]]
    if pontuados and automatico:
        s1, seguro, p1 = pontuados[0]
        s2 = pontuados[1][0] if len(pontuados) > 1 else Decimal("0")
        if s1 >= AUTOMATICO_MIN and s1 - s2 >= MARGEM_MIN and seguro:
            return Correspondencia(p1.id, SIMILARIDADE, s1, fator_sugerido(unidade, p1.unidade, descricao), sugestoes)
    return Correspondencia(None, None, sugestoes[0].score if sugestoes else None, None, sugestoes)


def memorizar(db: Session, descricao: str, produto: ProdutoAsura, usuario: Usuario, fator: Decimal | None,
              unidade: str | None = None, fornecedor_cnpj: str = "", codigo: str | None = None) -> VinculoProduto:
    """Grava (ou corrige) o relacionamento aprovado por uma pessoa. Próximas compras usam sozinhas."""
    texto = normalizar(descricao)
    v = db.execute(select(VinculoProduto).where(VinculoProduto.fornecedor_cnpj == (fornecedor_cnpj or ""),
                                                VinculoProduto.texto_normalizado == texto)).scalar_one_or_none()
    anterior = v.produto_id if v else None
    if v is None:
        v = VinculoProduto(fornecedor_cnpj=fornecedor_cnpj or "", texto_normalizado=texto[:300])
        db.add(v)
    v.descricao_exemplo = descricao[:300]
    v.codigo_fornecedor = codigo
    v.produto = produto
    v.unidade_origem = unidade
    v.fator_conversao = fator or Decimal("1")
    v.aprovado_por_id = usuario.id
    v.aprovado_em = agora()
    v.ativo = True
    db.flush()
    audit.registrar(db, "produto.vinculo_aprovado", usuario, "vinculo_produto", v.id,
                    {"texto": texto, "fornecedor": fornecedor_cnpj, "produto_id": produto.id,
                     "produto_anterior_id": anterior, "fator": str(v.fator_conversao)})
    return v
