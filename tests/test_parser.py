from decimal import Decimal

import pytest

from app.nfe.parser import XmlInvalido, ler_xml
from tests.nfe_factory import montar_chave, nfe_xml


def test_le_nfe_completa():
    d = ler_xml(nfe_xml())
    assert d.modelo == "55" and d.numero == "1234" and d.serie == "1"
    assert d.emitente_cnpj == "11222333000181"
    assert d.destinatario_cnpj == "44555666000199"
    assert d.chave_dv_valido and d.chave_consistente
    assert d.protocolo_cstat == "100" and d.protocolo_numero == "135260000000001"
    assert len(d.itens) == 2
    i = d.itens[0]
    assert i.codigo_produto == "7894900011517" and i.descricao == "COCA-COLA PET 2L"
    assert i.unidade == "UN" and i.quantidade == Decimal("24") and i.valor_unitario == Decimal("8.50")
    assert i.valor_total == Decimal("204.00") and i.valor_icms == Decimal("36.72")
    assert d.valor_produtos == Decimal("272.70")
    assert d.valor_frete == Decimal("15.00")
    assert d.valor_total == Decimal("287.70")
    assert d.data_emissao.year == 2026


def test_nfe_sem_protocolo():
    d = ler_xml(nfe_xml(com_protocolo=False))
    assert d.protocolo_cstat is None


def test_chave_com_dv_errado_e_detectada():
    chave = montar_chave(numero="1234")
    ruim = chave[:-1] + str((int(chave[-1]) + 1) % 10)
    d = ler_xml(nfe_xml(chave=ruim))
    assert not d.chave_dv_valido and not d.chave_consistente


def test_chave_nao_bate_com_numero():
    chave = montar_chave(numero="9999")
    d = ler_xml(nfe_xml(numero="1234", chave=chave))
    assert d.chave_dv_valido
    assert not d.chave_consistente
    assert any("Número" in p for p in d.inconsistencias_chave)


def test_bloqueia_xxe():
    xml = b"""<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><NFe>&e;</NFe>"""
    with pytest.raises(XmlInvalido, match="DOCTYPE"):
        ler_xml(xml)


def test_bloqueia_billion_laughs():
    xml = b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><r>&b;</r>'
    with pytest.raises(XmlInvalido):
        ler_xml(xml)


@pytest.mark.parametrize("conteudo,msg", [
    (b"", "vazio"),
    (b"<nao fecha", "mal formado"),
    (b"<html><body>oi</body></html>", "não é uma NF-e"),
    (b'<NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe Id="NFe123" versao="4.00"/></NFe>', "Chave"),
])
def test_xml_invalidos(conteudo, msg):
    with pytest.raises(XmlInvalido, match=msg):
        ler_xml(conteudo)


def test_limite_de_tamanho():
    with pytest.raises(XmlInvalido, match="limite"):
        ler_xml(nfe_xml(), max_bytes=100)


def test_versao_nao_suportada():
    xml = nfe_xml().replace(b'versao="4.00">\n    <ide>', b'versao="3.10">\n    <ide>')
    with pytest.raises(XmlInvalido, match="Versão"):
        ler_xml(xml)
