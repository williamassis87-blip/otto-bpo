"""Validação da chave de acesso da NF-e (44 dígitos)."""
from __future__ import annotations

from dataclasses import dataclass

UFS_IBGE = {
    "11", "12", "13", "14", "15", "16", "17", "21", "22", "23", "24", "25", "26", "27", "28", "29",
    "31", "32", "33", "35", "41", "42", "43", "50", "51", "52", "53",
}


_PERMITIDOS = set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ")


def _formato_ok(chave: str, tamanho: int) -> bool:
    # A partir de 2026 o CNPJ pode ser alfanumérico (IN RFB 2.229/2024); as posições
    # 7 a 20 da chave passam a aceitar letras maiúsculas. Demais posições são numéricas.
    if len(chave) != tamanho or not set(chave) <= _PERMITIDOS:
        return False
    fora_cnpj = chave[:6] + chave[20:]
    return fora_cnpj.isdigit()


def calcular_dv(chave43: str) -> int:
    """Dígito verificador por módulo 11, pesos 2 a 9 da direita para a esquerda.

    Cada caractere vale ord(c) - 48 (dígitos 0-9; letras A=17 ... Z=42), regra
    adotada para o CNPJ alfanumérico. Confirme na Nota Técnica vigente da SEFAZ.
    """
    if not _formato_ok(chave43, 43):
        raise ValueError("A base da chave deve ter 43 caracteres válidos.")
    soma, peso = 0, 2
    for caractere in reversed(chave43):
        soma += (ord(caractere) - 48) * peso
        peso = 2 if peso == 9 else peso + 1
    resto = soma % 11
    return 0 if resto < 2 else 11 - resto


def dv_valido(chave: str) -> bool:
    return _formato_ok(chave, 44) and calcular_dv(chave[:43]) == int(chave[43])


@dataclass(frozen=True)
class ComposicaoChave:
    cuf: str
    aamm: str
    cnpj_emitente: str
    modelo: str
    serie: str
    numero: str
    tipo_emissao: str
    codigo_numerico: str
    dv: str


def decompor(chave: str) -> ComposicaoChave:
    if not _formato_ok(chave, 44):
        raise ValueError("Chave de acesso deve ter 44 caracteres válidos.")
    return ComposicaoChave(
        cuf=chave[0:2],
        aamm=chave[2:6],
        cnpj_emitente=chave[6:20],
        modelo=chave[20:22],
        serie=chave[22:25],
        numero=chave[25:34],
        tipo_emissao=chave[34],
        codigo_numerico=chave[35:43],
        dv=chave[43],
    )
