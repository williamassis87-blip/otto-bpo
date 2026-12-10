import pytest

from app.nfe.chave import calcular_dv, decompor, dv_valido
from tests.nfe_factory import montar_chave


def test_dv_chave_conhecida():
    # Exemplo do Manual de Orientação do Contribuinte (base de 43 dígitos -> DV 5)
    base = "5206043300991100250655012000000780026730161"
    assert calcular_dv(base) == 5
    assert dv_valido(base + "5")
    assert not dv_valido(base + "4")


def test_chave_gerada_e_decomposta():
    chave = montar_chave(cnpj="11222333000181", serie="2", numero="987")
    assert dv_valido(chave)
    c = decompor(chave)
    assert c.cnpj_emitente == "11222333000181"
    assert c.serie == "002" and c.numero == "000000987" and c.modelo == "55"


@pytest.mark.parametrize("ruim", ["", "123", "a" * 44, "1" * 45])
def test_formatos_invalidos(ruim):
    assert not dv_valido(ruim)


def test_cnpj_alfanumerico_aceito_na_chave():
    chave = montar_chave(cnpj="12ABC34501DE35")
    assert dv_valido(chave)
    assert decompor(chave).cnpj_emitente == "12ABC34501DE35"
