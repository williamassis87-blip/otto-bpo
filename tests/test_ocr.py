"""OCR Fiscal: leitura real (Tesseract) de fotos sintéticas de notinhas + leitor de texto.

As imagens são geradas por tests/notinha_factory.py (dados fictícios) e simulam
foto de celular: inclinação, sombra, desfoque, ruído, JPEG, várias fotos e PDF.
"""
import difflib
from decimal import Decimal

import pytest

from app.ocr import imagem as img
from app.ocr.leitor import cnpj_valido, gtin_valido, interpretar, normalizar_linha, para_decimal
from app.ocr.motor import LinhaLida, disponivel
from app.ocr.qrcode import chave_do_qrcode
from tests.notinha_factory import Notinha, dividir, foto, para_pdf, renderizar

precisa_ocr = pytest.mark.skipif(not disponivel(), reason="Tesseract não instalado")
D = Decimal


def _esperado(n: Notinha):
    return [(desc, D(q), D(v), (D(q) * D(v)).quantize(D("0.01"))) for _, desc, q, _, v in n.itens]


def _confere(dados, n: Notinha, descricoes_exatas=True):
    esperado = _esperado(n)
    assert len(dados.itens) == len(esperado)
    for it, (desc, q, vu, vt) in zip(dados.itens, esperado):
        if descricoes_exatas:
            assert it.descricao == desc
        else:  # foto ruim / PDF digitalizado: tolera erro pequeno de OCR na descrição (os valores são exatos)
            assert difflib.SequenceMatcher(None, it.descricao, desc).ratio() >= 0.85, (it.descricao, desc)
        assert (it.quantidade, it.valor_unitario, it.valor_total) == (q, vu, vt), it
    bruto, desc, liquido = n.totais()
    assert (dados.valor_bruto, dados.valor_desconto, dados.valor_total) == (bruto, desc, liquido)


@pytest.fixture(scope="module")
def notinha():
    return Notinha(descontos_item={2: "1.00"})


@pytest.fixture(scope="module")
def base(notinha):
    return renderizar(notinha)


def _processar(arquivos):
    from app.ocr.pipeline import processar

    return processar(arquivos)


# ------------------------------------------------------------------ leitura real de imagens
@precisa_ocr
@pytest.mark.parametrize("nome,efeitos", [
    ("limpa_png", dict(jpeg=None)),
    ("inclinada_8", dict(angulo=8)),
    ("inclinada_-6", dict(angulo=-6, jpeg=70)),
])
def test_produtos_precos_quantidades_e_totais(notinha, base, nome, efeitos):
    r = _processar([foto(base, **efeitos)])
    d = r.dados
    _confere(d, notinha)
    assert d.tipo == "nfce" and d.chave_acesso == notinha.chave and d.qrcode
    assert d.cnpj == notinha.cnpj and d.cnpj_valido and d.estabelecimento == notinha.nome
    assert d.consumidor_documento == notinha.consumidor
    assert d.numero == notinha.numero and d.data_emissao == notinha.emissao
    assert d.itens[1].valor_desconto == D("1.00")  # desconto do item 2
    assert d.itens[0].ean == "7894900011517"
    if "inclinada" in nome:
        assert abs(r.paginas[0].angulo + efeitos["angulo"]) <= 0.6  # inclinação corrigida


@precisa_ocr
def test_foto_de_baixa_qualidade(notinha, base):
    r = _processar([foto(base, angulo=-4, sombra=True, desfoque=3, ruido=8, contraste=0.6, jpeg=60)])
    _confere(r.dados, notinha, descricoes_exatas=False)
    assert r.dados.chave_acesso == notinha.chave  # QR Code salva a chave mesmo com o texto ruim
    assert r.paginas[0].qualidade < 60


@precisa_ocr
def test_notinha_em_varias_fotos(notinha, base):
    partes = dividir(base, 3, sobreposicao=70)
    r = _processar([foto(p, angulo=2) for p in partes])
    assert len(r.paginas) == 3
    _confere(r.dados, notinha)  # linhas repetidas na emenda não duplicam itens


@precisa_ocr
def test_pdf_digitalizado_de_duas_paginas(notinha, base):
    r = _processar([para_pdf(dividir(base, 2, sobreposicao=60))])
    assert len(r.paginas) == 2
    _confere(r.dados, notinha, descricoes_exatas=False)


def test_pdf_digital_usa_o_texto_do_arquivo(notinha):
    import pymupdf

    doc = pymupdf.open()
    pagina = doc.new_page(width=420, height=900)
    for i, linha in enumerate(notinha.linhas()):
        pagina.insert_text((10, 20 + i * 14), linha, fontname="cour", fontsize=9)
    from app.ocr.pipeline import processar

    class SemOCR:
        nome = "nenhum"

        def ler(self, imagem):
            raise AssertionError("PDF com texto não deve passar pelo OCR")

    r = processar([doc.tobytes()], motor=SemOCR())
    _confere(r.dados, notinha)
    assert r.confianca == 100.0


@precisa_ocr
def test_comprovante_nao_fiscal():
    n = Notinha(fiscal=False, itens=[("123", "PAO FRANCES KG", "2.000", "KG", "14.90"),
                                     ("124", "BOLO DE FUBA UN", "1", "UN", "18.00")])
    d = _processar([foto(renderizar(n), angulo=3)]).dados
    assert d.tipo == "comprovante" and d.chave_acesso is None
    assert any("não ter valor fiscal" in a for a in d.avisos)
    assert [i.valor_total for i in d.itens] == [D("29.80"), D("18.00")]


def test_arquivo_invalido():
    with pytest.raises(img.ImagemInvalida):
        img.carregar(b"isto nao e uma imagem")
    assert img.detectar_mime(b"%PDF-1.7") == "application/pdf"


# ------------------------------------------------------------------ tratamento de imagem
def test_estimativa_de_inclinacao(base):
    import cv2

    for angulo in (-12, -3, 0, 5, 15):
        cinza = cv2.cvtColor(img.girar(base, angulo), cv2.COLOR_BGR2GRAY)
        assert abs(img.estimar_inclinacao(cinza) + angulo) <= 0.6


# ------------------------------------------------------------------ leitor (texto)
def _ler(texto: str):
    return interpretar([LinhaLida(l, 90.0) for l in texto.strip().splitlines()])


def test_item_em_uma_linha_e_confusoes_do_ocr():
    d = _ler("""
SUPERMERCADO TESTE LTDA
CNPJ: 12.345.678/0001-95
001 7894900011517 COCA COLA PET 2L 2 UN X 8,9O 17,8O
002 ARROZ TIPO 1 5KG 1 UN X 24,90 24,90
VALOR TOTAL R$ 42,70
VALOR A PAGAR R$ 42,70
""")
    assert [(i.descricao, i.valor_unitario, i.valor_total) for i in d.itens] == [
        ("COCA COLA PET 2L", D("8.90"), D("17.80")), ("ARROZ TIPO 1 5KG", D("24.90"), D("24.90"))]
    assert d.tipo == "comprovante"  # sem marcas fiscais nem chave


def test_total_sem_linha_a_pagar_e_cnpj_invalido():
    d = _ler("""
MERCADINHO
CNPJ 12.345.678/0001-00
001 OVOS BRANCOS DZ 1 DZ X 12,00 12,00
SUBTOTAL 12,00
DESCONTO R$ 2,00
""")
    assert d.valor_total == D("10.00")
    assert any("dígito verificador inválido" in a for a in d.avisos)


def test_erro_de_ocr_no_valor_e_corrigido_pela_soma():
    d = _ler("""
001 7896036090244 OLEO SOJA LIZA 900ML
    2 UN X 7,89 153,18
002 7891000100103 LEITE COND MOCA 395G
    3 UN X 6,49 19,47
VALOR TOTAL R$ 35,25
VALOR A PAGAR R$ 35,25
""")
    assert d.itens[0].valor_total == D("15.78") and d.itens[0].consistente
    assert any("corrigido para 15.78" in a for a in d.avisos)


def test_inconsistencia_sem_confirmacao_nao_e_corrigida():
    d = _ler("""
001 OLEO SOJA LIZA 900ML 2 UN X 7,89 153,18
VALOR A PAGAR R$ 153,18
""")
    assert d.itens[0].valor_total == D("153.18") and not d.itens[0].consistente


def test_utilidades():
    assert para_decimal("1.234,56") == D("1234.56") and para_decimal("8.99") == D("8.99")
    assert normalizar_linha("2UNx8,99") == "2UN X 8,99"
    assert cnpj_valido("11222333000181") and not cnpj_valido("11222333000180")
    assert gtin_valido("7894900011517") and not gtin_valido("7894900011518")


def test_chave_pelo_qrcode():
    n = Notinha()
    assert chave_do_qrcode(n.qr_texto()) == n.chave
    errada = n.chave[:-1] + str((int(n.chave[-1]) + 1) % 10)
    assert chave_do_qrcode(f"https://x/?p={errada}|2|1") is None
