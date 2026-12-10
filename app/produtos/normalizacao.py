"""Normalização de descrições de produto (notinha, XML e catálogo do Asura).

"COCA COLA PET 2L", "REFRIG COCA-COLA 2LT" e "REFRIGERANTE COCA-COLA 2 LITROS"
viram tokens comparáveis: {COCA, COLA} + medida 2000 ML.
"""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

# Abreviações comuns em cupons de supermercado e atacarejo.
ABREVIACOES = {
    "REFRIG": "REFRIGERANTE", "REFRI": "REFRIGERANTE", "REF": "REFRIGERANTE", "REFR": "REFRIGERANTE",
    "CERV": "CERVEJA", "CERVJ": "CERVEJA", "AG": "AGUA", "AGUA": "AGUA", "MIN": "MINERAL", "MINER": "MINERAL",
    "S/GAS": "SEM GAS", "C/GAS": "COM GAS", "SUC": "SUCO", "ACHOC": "ACHOCOLATADO",
    "LTE": "LEITE", "LEIT": "LEITE", "COND": "CONDENSADO", "CR": "CREME", "DESN": "DESNATADO",
    "SEMIDESN": "SEMIDESNATADO", "INT": "INTEGRAL", "QJO": "QUEIJO", "QJ": "QUEIJO", "MUSS": "MUSSARELA",
    "MUCAR": "MUSSARELA", "MUSSAR": "MUSSARELA", "PRES": "PRESUNTO", "PRESUN": "PRESUNTO", "REQ": "REQUEIJAO",
    "REQUEIJ": "REQUEIJAO", "IOG": "IOGURTE", "MARG": "MARGARINA", "MANT": "MANTEIGA",
    "ARR": "ARROZ", "FEIJ": "FEIJAO", "FJ": "FEIJAO", "ACUC": "ACUCAR", "ACUCA": "ACUCAR", "AÇUC": "ACUCAR",
    "FAR": "FARINHA", "FARIN": "FARINHA", "MAC": "MACARRAO", "MACARR": "MACARRAO", "ESPAG": "ESPAGUETE",
    "OL": "OLEO", "OLE": "OLEO", "AZ": "AZEITE", "AZEIT": "AZEITE", "VINAG": "VINAGRE", "MOL": "MOLHO",
    "EXT": "EXTRATO", "TOM": "TOMATE", "CEB": "CEBOLA", "BAT": "BATATA", "ALH": "ALHO", "CENOUR": "CENOURA",
    "FRG": "FRANGO", "FGO": "FRANGO", "FRAN": "FRANGO", "BOV": "BOVINA", "SUI": "SUINA", "CARN": "CARNE",
    "LING": "LINGUICA", "LINGUIC": "LINGUICA", "SALS": "SALSICHA", "FIL": "FILE", "PEIT": "PEITO",
    "DETERG": "DETERGENTE", "DET": "DETERGENTE", "SAB": "SABAO", "SABON": "SABONETE", "AMAC": "AMACIANTE",
    "DESINF": "DESINFETANTE", "AGSANIT": "AGUA SANITARIA", "PAP": "PAPEL", "HIG": "HIGIENICO",
    "TOALH": "TOALHA", "GUARD": "GUARDANAPO", "ESP": "ESPONJA", "BISC": "BISCOITO", "BOL": "BOLACHA",
    "CHOC": "CHOCOLATE", "CAF": "CAFE", "TRAD": "TRADICIONAL", "EXTRAF": "EXTRAFORTE", "SAL": "SAL",
    "TEMP": "TEMPERO", "MAION": "MAIONESE", "KETCH": "KETCHUP", "MOST": "MOSTARDA", "PCT": "PACOTE",
    "GF": "GARRAFA", "GARR": "GARRAFA", "LTA": "LATA", "LT350": "LATA 350 ML",
}
UNIDADES = {
    "L": "L", "LT": "L", "LTS": "L", "LITRO": "L", "LITROS": "L", "ML": "ML", "MLS": "ML",
    "KG": "KG", "KGS": "KG", "KILO": "KG", "KILOS": "KG", "QUILO": "KG", "G": "G", "GR": "G", "GRS": "G",
    "GRAMAS": "G", "GRAMA": "G", "UN": "UN", "UND": "UN", "UNID": "UN", "UNIDADE": "UN",
}
# Palavras que não identificam o produto (embalagem, categoria, ligação).
GENERICAS = {
    "DE", "DA", "DO", "DAS", "DOS", "E", "C", "COM", "SEM", "TIPO", "T1", "T2", "UN", "UND", "PET", "LATA",
    "GARRAFA", "PACOTE", "PCT", "CX", "CAIXA", "FD", "FARDO", "SACHE", "POTE", "VIDRO", "BANDEJA", "KG", "G",
    "L", "ML", "REFRIGERANTE", "BEBIDA", "PRODUTO", "UNIDADE", "PC", "PECA",
    "LT",  # ambíguo em cupom (lata, litro, leite): não identifica o produto
}
# Variantes que mudam o produto: se o catálogo tem e a notinha não (ou o contrário), não é seguro.
VARIANTES = {
    "ZERO", "DIET", "LIGHT", "INTEGRAL", "DESNATADO", "SEMIDESNATADO", "LACTOSE", "ORGANICO", "SEM",
    "GAS", "LIMAO", "LARANJA", "UVA", "MORANGO", "CHOCOLATE", "BAUNILHA", "PICANTE", "APIMENTADO",
    "EXTRAFORTE", "DESCAFEINADO", "PARBOILIZADO", "CARIOCA", "PRETO", "VERMELHO",
}

_SEPARA = re.compile(r"(\d+(?:[.,]\d+)?)\s*(ML|MLS|LTS|LT|L|LITROS?|KGS?|KILOS?|G|GRS?|GRAMAS?)\b")


def sem_acento(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))


def normalizar(texto: str) -> str:
    t = sem_acento(texto or "").upper()
    t = t.replace("C/", "COM ").replace("S/", "SEM ")
    t = re.sub(r"[^A-Z0-9.,%\s]", " ", t)  # hífen, barra, asterisco...
    t = _SEPARA.sub(lambda m: f" {m.group(1).replace(',', '.')} {UNIDADES.get(m.group(2), m.group(2))} ", t)
    tokens = []
    for tok in t.split():
        tok = tok.strip(".,")
        if not tok:
            continue
        tokens.extend(ABREVIACOES.get(tok, tok).split())
    return " ".join(tokens)


def medidas(texto_normalizado: str) -> set[tuple[str, Decimal]]:
    """{("ML", 2000)} para "... 2 L" ; {("G", 395)} para "... 395 G"."""
    achadas = set()
    tokens = texto_normalizado.split()
    for a, b in zip(tokens, tokens[1:]):
        try:
            v = Decimal(a)
        except Exception:  # noqa: BLE001
            continue
        if b == "L":
            achadas.add(("ML", (v * 1000).normalize()))
        elif b == "ML":
            achadas.add(("ML", v.normalize()))
        elif b == "KG":
            achadas.add(("G", (v * 1000).normalize()))
        elif b == "G":
            achadas.add(("G", v.normalize()))
    return achadas


def tokens_significativos(texto_normalizado: str) -> set[str]:
    out = set()
    for tok in texto_normalizado.split():
        if tok in GENERICAS or re.fullmatch(r"[\d.,%]+", tok) or len(tok) < 2:
            continue
        out.add(tok)
    return out
