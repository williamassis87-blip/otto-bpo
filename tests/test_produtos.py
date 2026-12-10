"""Cadastro inteligente de produtos: normalização, correspondência, catálogo e cadastro novo."""
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.guard.motor import GuardErro
from app.models import AuditLog, Perfil, ProdutoAsura, SituacaoProduto, VinculoProduto
from app.produtos import catalogo
from app.produtos.correspondencia import (
    EAN, MEMORIZADO, SIMILARIDADE, corresponder, fator_sugerido, memorizar, pontuar,
)
from app.produtos.normalizacao import medidas, normalizar
from tests.conftest import _usuario

CSV = (
    "codigo;descricao;unidade;ean\n"
    "A1;REFRIGERANTE COCA-COLA 2 LITROS;UN;\n"
    "A2;REFRIGERANTE COCA-COLA ZERO 2 LITROS;UN;\n"
    "A3;ARROZ BRANCO TIO JOAO TIPO 1 5KG;UN;7896006716112\n"
    "A4;CERVEJA PILSEN LATA 350ML;UN;\n"
    "A5;LEITE CONDENSADO MOCA 395G;UN;\n"
)


@pytest.fixture()
def cat(db, analista):
    catalogo.importar_csv(db, CSV.encode(), analista)
    db.commit()
    return {p.codigo: p for p in db.execute(select(ProdutoAsura)).scalars()}


def test_normalizacao_abreviacoes_e_medidas():
    assert normalizar("REFRIG COCA-COLA 2LT") == "REFRIGERANTE COCA COLA 2 L"
    assert normalizar("LTE COND MOCA 395G") == "LEITE CONDENSADO MOCA 395 G"
    assert medidas(normalizar("COCA COLA PET 2L")) == medidas(normalizar("COCA COLA 2000ML")) == {("ML", Decimal("2000"))}
    assert medidas(normalizar("ARROZ 5KG")) == {("G", Decimal("5000"))}


def test_pontuacao_segura_e_insegura():
    alvo = normalizar("REFRIGERANTE COCA-COLA 2 LITROS")
    s, seguro = pontuar(normalizar("COCA COLA PET 2L"), alvo)
    assert s >= Decimal("0.9") and seguro
    s, seguro = pontuar(normalizar("COCA COLA PET 600ML"), alvo)  # medida diferente
    assert s < Decimal("0.5") and not seguro
    s, seguro = pontuar(normalizar("COCA COLA ZERO 2L"), alvo)  # variante diferente
    assert not seguro


def test_correspondencia_ean_similaridade_e_ambiguidade(db, cat):
    c = corresponder(db, "ARROZ T1 5KG QUALQUER", "UN", ean="7896006716112")
    assert (c.produto_id, c.tipo) == (cat["A3"].id, EAN)
    c = corresponder(db, "LEITE COND MOCA 395G", "UN")
    assert (c.produto_id, c.tipo, c.fator) == (cat["A5"].id, SIMILARIDADE, Decimal("1"))
    c = corresponder(db, "COCA COLA ZERO PET 2L", "UN")
    assert c.produto_id == cat["A2"].id  # a ZERO, nunca a normal
    c = corresponder(db, "COCA COLA 2L", "UN")
    assert c.produto_id == cat["A1"].id
    c = corresponder(db, "CERVEJA LATA", "UN")  # sem medida: não é seguro vincular sozinho
    assert c.produto_id is None and c.sugestoes[0].produto_id == cat["A4"].id
    c = corresponder(db, "DETERGENTE YPE 500ML", "UN")
    assert c.produto_id is None


def test_vinculo_memorizado_vence_e_conta_uso(db, cat, analista):
    memorizar(db, "CERV PILS LT", cat["A4"], analista, Decimal("1"), "UN", "12345678000195")
    db.commit()
    c = corresponder(db, "CERV PILS LT", "UN", fornecedor_cnpj="12345678000195")
    assert (c.produto_id, c.tipo, c.score) == (cat["A4"].id, MEMORIZADO, Decimal("1.000"))
    assert db.execute(select(VinculoProduto)).scalar_one().usos == 1
    # de outro fornecedor não vale (o vínculo foi aprovado para aquele fornecedor)
    assert corresponder(db, "CERV PILS LT", "UN", fornecedor_cnpj="99999999000199").tipo != MEMORIZADO


def test_conversao_de_unidades():
    assert fator_sugerido("CX", "UN", "CERVEJA LATA 350ML CX C/12") == Decimal("12")
    assert fator_sugerido("FD", "UN", "AGUA MINERAL 500ML FD 12X500ML") == Decimal("12")
    assert fator_sugerido("KG", "G", "QUEIJO") == Decimal("1000")
    assert fator_sugerido("UN", "UN", "X") == Decimal("1")
    assert fator_sugerido("CX", "UN", "CAIXA DE TOMATE") is None  # pessoa decide


def test_importacao_csv_atualiza_e_aceita_outros_formatos(db, cat, analista):
    r = catalogo.importar_csv(db, "Código,Produto,Unidade\nA1,REFRIGERANTE COCA-COLA 2L PET,UN\nB9,AGUA MINERAL 500ML,UN\n"
                              .encode("latin-1"), analista)
    assert (r.novos, r.atualizados) == (1, 1)
    db.refresh(cat["A1"])
    assert cat["A1"].descricao == "REFRIGERANTE COCA-COLA 2L PET"
    with pytest.raises(GuardErro, match="colunas"):
        catalogo.importar_csv(db, b"nome;preco\nX;1\n", analista)


def test_cadastro_novo_exige_outra_pessoa_e_nao_duplica(db, cat, analista):
    with pytest.raises(GuardErro, match="muito parecido"):
        catalogo.solicitar_produto(db, "REFRIGERANTE COCA COLA 2 LITROS", "UN", analista)
    p = catalogo.solicitar_produto(db, "DETERGENTE YPE NEUTRO 500ML", "UN", analista)
    assert p.situacao == SituacaoProduto.PENDENTE_APROVACAO and p.codigo is None
    with pytest.raises(GuardErro, match="não pode aprová-lo"):
        catalogo.decidir_produto(db, p, analista, True)
    outro = _usuario(db, "outro@bpo.com.br", Perfil.BPO)
    catalogo.decidir_produto(db, p, outro, True)  # aprovado, mas ainda sem código no Asura
    assert p.situacao == SituacaoProduto.APROVADO_SEM_CODIGO
    with pytest.raises(GuardErro, match="já pertence"):
        catalogo.decidir_produto(db, p, outro, True, codigo_asura="A1")
    catalogo.decidir_produto(db, p, outro, True, codigo_asura="D77")
    assert p.situacao == SituacaoProduto.ATIVO and p.codigo == "D77"
    db.commit()
    acoes = db.execute(select(AuditLog.acao)).scalars().all()
    assert {"produto.solicitado", "produto.aprovado", "produto.catalogo_importado"} <= set(acoes)


def test_restaurante_nao_mexe_no_catalogo(db, usuario_restaurante):
    with pytest.raises(GuardErro):
        catalogo.importar_csv(db, CSV.encode(), usuario_restaurante)
    with pytest.raises(GuardErro):
        catalogo.solicitar_produto(db, "QUALQUER COISA", "UN", usuario_restaurante)
