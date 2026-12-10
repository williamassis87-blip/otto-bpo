"""Interpretação do texto de uma notinha (NFC-e, CF-e SAT, cupom, DANFE, comprovante).

Entrada: linhas lidas pelo OCR (com confiança). Saída: `DadosNotinha` com cabeçalho,
itens e totais. Tudo que não foi possível ler com segurança vira aviso; nada é
"completado" por suposição. Os valores são conferidos depois em app/notinhas.

Layouts de item reconhecidos (os mais comuns no varejo):
  1 linha:  001 7894900011517 COCA COLA PET 2L 2 UN X 8,99 17,98
  2 linhas: 001 7894900011517 COCA COLA PET 2L
            2,000 UN X 8,99 F1 17,98
Desconto do item na linha seguinte: "DESCONTO ITEM -1,00" / "DESC. -1,00".
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from app.nfe.chave import decompor, dv_valido
from app.ocr.motor import LinhaLida

FUSO = ZoneInfo("America/Sao_Paulo")
UNIDADES = ("UNID", "UND", "UN", "KGS", "KG", "GR", "G", "LTS", "LT", "L", "ML", "CX", "PCT", "PC", "PT", "PAC",
            "FD", "DZ", "BD", "SC", "GF", "LATA", "LA", "BJ", "FR", "TB", "POTE", "M")
_UN = "|".join(UNIDADES)
_DINHEIRO = r"\d{1,3}(?:\.\d{3})+,\d{2}|\d+[.,]\d{2}"
_QTD = r"\d+(?:[.,]\d{1,4})?"
_VU = r"\d+(?:[.,]\d{2,4})"
_TRIB = r"(?:[A-Z]\d{0,2}%?|\d{1,2}(?:[.,]\d{1,2})?%|[TFIN]\d{0,2})"  # código de tributação antes do total

_LIXO = r"(?:^|^.{0,12}?\s)"  # até ~12 caracteres de ruído antes do item (borda da foto)
ITEM_1L = re.compile(
    rf"{_LIXO}(?:(?P<seq>\d{{1,3}})\s+)?(?:(?P<cod>\d{{3,14}})\s+)?(?P<desc>.*?[A-Z].*?)\s+(?P<qtd>{_QTD})\s*(?P<un>{_UN})\.?"
    rf"\s*(?:[X*]\s*)?(?P<vu>{_VU})\s+(?:{_TRIB}\s+)?(?P<vt>{_DINHEIRO})$"
)
ITEM_CAB = re.compile(rf"{_LIXO}(?P<seq>\d{{3}})\s+(?:(?P<cod>\d{{1,14}})\s+)?(?P<desc>[A-Z].*?)$")
ITEM_VAL = re.compile(
    rf"{_LIXO}(?P<qtd>{_QTD})\s*(?P<un>{_UN})\.?\s*[X*]?\s*(?P<vu>{_VU})\s+(?:{_TRIB}\s+)?(?P<vt>{_DINHEIRO})$"
)
DESC_ITEM = re.compile(rf"{_LIXO}(?:DESC(?:ONTO)?\.?(?:\s*(?:NO\s*)?ITEM)?|DESC\.?)\s*[:R$\s]*-?\s*(?P<v>{_DINHEIRO})$")
ACRES_ITEM = re.compile(rf"^ACR(?:E|É)SC(?:IMO)?\.?(?:\s*ITEM)?\s*[:R$\s]*\+?\s*(?P<v>{_DINHEIRO})$")
FIM_ITENS = re.compile(r"(QTD\.?\s*TOTAL|VALOR\s+TOTAL|TOTAL\s+R\$|SUBTOTAL|VALOR\s+A\s+PAGAR|FORMA\s+DE\s+PAGAMENTO)")
DINHEIRO_FIM = re.compile(rf"(?P<v>{_DINHEIRO})\s*$")
CNPJ = re.compile(r"(\d{2}[.\s]?\d{3}[.\s]?\d{3}\s*/?\s*\d{4}\s*-?\s*\d{2})")
CPF = re.compile(r"(\d{3}[.\s]?\d{3}[.\s]?\d{3}\s*-?\s*\d{2})")
DATA_HORA = re.compile(r"(\d{2})[/.-](\d{2})[/.-](\d{4})(?:\s*-?\s*(\d{2}):(\d{2})(?::(\d{2}))?)?")
NUM_SERIE = re.compile(r"(?:NFC-?E|NF-?E)?\s*N[O0º°.]*\s*[:.]?\s*(\d{1,9})\s*S[EÉ]RIE\s*[:.]?\s*(\d{1,3})")
EXTRATO = re.compile(r"(?:EXTRATO|CUPOM)\s*N[O0º°.]*\s*[:.]?\s*(\d{1,9})")
COO = re.compile(r"\bCOO\s*[:.]?\s*(\d{1,9})")

_CONFUSOES = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "l": "1", "I": "1", "|": "1", "i": "1",
                            "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2"})


@dataclass
class ItemLido:
    ordem: int
    descricao: str
    quantidade: Decimal
    unidade: str
    valor_unitario: Decimal
    valor_total: Decimal
    valor_desconto: Decimal = Decimal("0")
    valor_acrescimo: Decimal = Decimal("0")
    codigo: str | None = None
    ean: str | None = None
    confianca: float = 0.0

    @property
    def consistente(self) -> bool:
        return abs((self.quantidade * self.valor_unitario).quantize(Decimal("0.01")) - self.valor_total) <= Decimal("0.02")


@dataclass
class DadosNotinha:
    tipo: str = "indefinido"  # nfce | nfe | cupom_sat | comprovante | indefinido
    estabelecimento: str | None = None
    cnpj: str | None = None
    cnpj_valido: bool = False
    consumidor_documento: str | None = None
    data_emissao: datetime | None = None
    numero: str | None = None
    serie: str | None = None
    chave_acesso: str | None = None
    qrcode: str | None = None
    valor_bruto: Decimal | None = None  # soma dos produtos impressa ("VALOR TOTAL")
    valor_desconto: Decimal = Decimal("0")
    valor_acrescimo: Decimal = Decimal("0")
    valor_total: Decimal | None = None  # valor final pago ("VALOR A PAGAR")
    quantidade_itens_impressa: int | None = None
    itens: list[ItemLido] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ utilidades
def _sem_acento(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c))


def corrigir_token_numerico(token: str) -> str:
    """Corrige confusões do OCR só em tokens que são majoritariamente números."""
    if not token:
        return token
    numericos = sum(c.isdigit() or c in ",." for c in token)
    if numericos / len(token) >= 0.6 and any(c.isdigit() for c in token):
        return token.translate(_CONFUSOES)
    return token


def normalizar_linha(texto: str) -> str:
    t = _sem_acento(texto).upper().replace("—", "-").replace("–", "-")
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\s*([xX*])\s*(?=\d)", r" X ", t)  # "2UNx8,99" -> "2UN X 8,99"
    t = re.sub(r"(\d)\s*,\s*(\d{2})\b", r"\1,\2", t)  # "8 ,99" -> "8,99"
    return " ".join(corrigir_token_numerico(tok) for tok in t.split(" "))


def para_decimal(texto: str) -> Decimal:
    t = texto.strip().replace(" ", "").lstrip("R$").replace("-", "")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")  # 1.234,56 -> 1234.56
    try:
        return Decimal(t)
    except InvalidOperation as exc:
        raise ValueError(texto) from exc


def digitos(texto: str) -> str:
    return re.sub(r"\D", "", texto)


def cnpj_valido(cnpj: str) -> bool:
    if len(cnpj) != 14 or not cnpj.isdigit() or len(set(cnpj)) == 1:
        return False

    def dv(base: str) -> int:
        pesos = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2][-len(base):]
        resto = sum(int(d) * p for d, p in zip(base, pesos)) % 11
        return 0 if resto < 2 else 11 - resto

    return dv(cnpj[:12]) == int(cnpj[12]) and dv(cnpj[:13]) == int(cnpj[13])


def gtin_valido(codigo: str) -> bool:
    if not codigo.isdigit() or len(codigo) not in (8, 12, 13, 14):
        return False
    soma = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(codigo[:-1])))
    return (10 - soma % 10) % 10 == int(codigo[-1])


# ------------------------------------------------------------------ cabeçalho
def _ler_cabecalho(linhas: list[str], dados: DadosNotinha) -> None:
    texto_unico = "\n".join(linhas)
    for i, ln in enumerate(linhas):
        if dados.cnpj is None and "CNPJ" in ln and "CONSUMIDOR" not in ln and "DESTINAT" not in ln:
            m = CNPJ.search(ln.split("CNPJ", 1)[1])
            if m:
                dados.cnpj = digitos(m.group(1))
                dados.cnpj_valido = cnpj_valido(dados.cnpj)
                anteriores = [x for x in linhas[max(0, i - 3):i]
                              if sum(c.isalpha() for c in x) >= 4 and not re.search(r"DOCUMENTO|AUXILIAR|NOTA FISCAL", x)]
                if anteriores:
                    tokens = anteriores[-1].split()
                    while tokens and not (len(tokens[0]) >= 3 and tokens[0].isalpha()):
                        tokens.pop(0)
                    dados.estabelecimento = " ".join(tokens)[:200] or None
        if dados.consumidor_documento is None and ("CONSUMIDOR" in ln or "DESTINAT" in ln):
            alvo = ln + " " + (linhas[i + 1] if i + 1 < len(linhas) else "")
            m = CNPJ.search(alvo) or CPF.search(alvo)
            if m:
                dados.consumidor_documento = digitos(m.group(1))
        if dados.numero is None:
            m = NUM_SERIE.search(ln) if ("SERIE" in ln or "SÉRIE" in ln) else None
            m2 = EXTRATO.search(ln) or COO.search(ln)
            if m:
                dados.numero, dados.serie = m.group(1).lstrip("0") or "0", m.group(2)
            elif m2:
                dados.numero = m2.group(1).lstrip("0") or "0"

    # Data/hora: prefere a linha de emissão/da NFC-e; senão a primeira data válida.
    datas = []
    for ln in linhas:
        for m in DATA_HORA.finditer(ln):
            try:
                d = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), int(m.group(4) or 0),
                             int(m.group(5) or 0), int(m.group(6) or 0), tzinfo=FUSO)
            except ValueError:
                continue
            prioridade = 0 if re.search(r"EMISS|NFC|SERIE|EXTRATO", ln) else 1
            datas.append((prioridade, d))
    if datas:
        dados.data_emissao = sorted(datas, key=lambda x: x[0])[0][1]

    # Chave de acesso: 44 dígitos (impressos em grupos de 4, às vezes quebrados em duas linhas).
    blocos = [digitos(ln) if re.fullmatch(r"[\d\s.]+", ln.strip()) and len(digitos(ln)) >= 8 else "" for ln in linhas]
    candidatos = [b for b in blocos if len(b) == 44]
    candidatos += [a + b for a, b in zip(blocos, blocos[1:]) if a and b and len(a + b) == 44]
    candidatos += re.findall(r"(?<!\d)\d{44}(?!\d)", re.sub(r"(?<=\d)[ .](?=\d)", "", texto_unico))
    for c in candidatos:
        if dv_valido(c):
            dados.chave_acesso = c
            break
    else:
        if candidatos or "CHAVE DE ACESSO" in texto_unico:
            dados.avisos.append("Chave de acesso impressa não pôde ser lida com segurança (dígito verificador não confere).")


def _ler_totais(linhas: list[str], dados: DadosNotinha) -> None:
    for i, ln in enumerate(linhas):
        m = DINHEIRO_FIM.search(ln)
        # alguns cupons põem o valor na linha de baixo
        if not m and i + 1 < len(linhas) and re.fullmatch(rf"(?:R\$\s*)?{_DINHEIRO}", linhas[i + 1].strip()):
            m = DINHEIRO_FIM.search(linhas[i + 1])
        if re.search(r"QTD\.?\s*TOTAL\s*DE\s*ITENS", ln):
            n = re.search(r"(\d+)\s*$", ln)
            dados.quantidade_itens_impressa = int(n.group(1)) if n else None
            continue
        if not m:
            continue
        valor = para_decimal(m.group("v"))
        if re.search(r"VALOR\s+A\s+PAGAR|TOTAL\s+A\s+PAGAR|VALOR\s+PAGO\s+R\$", ln):
            dados.valor_total = valor
        elif re.search(r"DESCONTO", ln) and "ITEM" not in ln:
            dados.valor_desconto = valor
        elif re.search(r"ACR[EÉ]SCIMO|OUTRAS\s+DESP", ln):
            dados.valor_acrescimo = valor
        elif re.search(r"VALOR\s+TOTAL|SUBTOTAL|^TOTAL\b|TOTAL\s+R\$", ln) and dados.valor_bruto is None:
            dados.valor_bruto = valor
    if dados.valor_total is None and dados.valor_bruto is not None:
        dados.valor_total = dados.valor_bruto - dados.valor_desconto + dados.valor_acrescimo
        if dados.valor_desconto or dados.valor_acrescimo:
            dados.avisos.append("Valor final calculado (não há linha 'VALOR A PAGAR'): confira o total.")


def _classificar(texto: str, dados: DadosNotinha) -> None:
    if dados.chave_acesso:
        modelo = decompor(dados.chave_acesso).modelo
        dados.tipo = {"65": "nfce", "59": "cupom_sat", "55": "nfe"}.get(modelo, "indefinido")
        if dados.cnpj and decompor(dados.chave_acesso).cnpj_emitente != dados.cnpj:
            dados.avisos.append("CNPJ impresso no cabeçalho difere do CNPJ da chave de acesso.")
        if not dados.cnpj:
            dados.cnpj = decompor(dados.chave_acesso).cnpj_emitente
            dados.cnpj_valido = cnpj_valido(dados.cnpj)
    elif re.search(r"NOTA FISCAL DE CONSUMIDOR|NFC-?E", texto):
        dados.tipo = "nfce"
    elif re.search(r"CF-?E|EXTRATO.*SAT|\bSAT\b", texto):
        dados.tipo = "cupom_sat"
    elif re.search(r"DANFE|NOTA FISCAL ELETR", texto):
        dados.tipo = "nfe"
    else:
        dados.tipo = "comprovante"
    if re.search(r"N[AÃ]O\s+[EÉ]\s+DOCUMENTO\s+FISCAL|SEM\s+VALOR\s+FISCAL|NAO\s+TEM\s+VALOR\s+FISCAL", texto):
        dados.tipo = "comprovante"
        dados.avisos.append("O próprio documento declara não ter valor fiscal.")


# ------------------------------------------------------------------ itens
def _ler_itens(linhas: list[str], confs: list[float], dados: DadosNotinha) -> None:
    pendente: tuple[re.Match, int] | None = None
    dentro = False
    for i, ln in enumerate(linhas):
        if FIM_ITENS.search(ln):
            if dados.itens:
                break
            continue
        if pendente:  # cabeçalho do item na linha anterior: esta deve ser a linha de valores
            mv = ITEM_VAL.match(ln)
            if mv:
                cab, j = pendente
                dados.itens.append(_montar_item(cab, mv, (confs[j] + confs[i]) / 2, len(dados.itens) + 1))
                dentro, pendente = True, None
                continue
        m1 = ITEM_1L.match(ln)
        letras = sum(c.isalpha() for c in m1.group("desc")) if m1 else 0
        if m1 and (m1.group("seq") or m1.group("cod") or (dentro and letras >= 4)):
            dados.itens.append(_montar_item(m1, m1, confs[i], len(dados.itens) + 1))
            dentro, pendente = True, None
            continue
        if dados.itens:
            md = DESC_ITEM.match(ln)
            if md:
                it = dados.itens[-1]
                it.valor_desconto += para_decimal(md.group("v"))
                continue
            ma = ACRES_ITEM.match(ln)
            if ma:
                dados.itens[-1].valor_acrescimo += para_decimal(ma.group("v"))
                continue
        mc = ITEM_CAB.match(ln)
        if mc and not re.search(r"CNPJ|CPF|IE\b|RUA|AV\.|CEP|TEL", ln):
            pendente = (mc, i)


def _montar_item(cab: re.Match, val: re.Match, confianca: float, ordem: int) -> ItemLido:
    codigo = cab.group("cod")
    desc = re.sub(r"\s+", " ", cab.group("desc")).strip(" -.")
    item = ItemLido(
        ordem=ordem, descricao=desc[:300], quantidade=para_decimal(val.group("qtd")),
        unidade=val.group("un")[:6], valor_unitario=para_decimal(val.group("vu")),
        valor_total=para_decimal(val.group("vt")), codigo=codigo, confianca=round(confianca, 1),
        ean=codigo if codigo and gtin_valido(codigo) else None,
    )
    if not item.consistente:
        # quantidade inteira lida como "2,000" ou "2.000"? já tratado; tenta corrigir um único erro óbvio:
        if item.quantidade and (item.valor_total / item.quantidade).quantize(Decimal("0.01")) * item.quantidade \
                == item.valor_total and item.confianca < 80:
            item.valor_unitario = (item.valor_total / item.quantidade).quantize(Decimal("0.0001"))
    return item


def _reconciliar(dados: DadosNotinha) -> None:
    """Usa a redundância da notinha para corrigir erros de OCR em valores de itens.

    Para cada item em que quantidade × unitário não bate com o total, há duas correções
    possíveis: total = qtd × unitário (o total foi mal lido) ou unitário = total ÷ qtd.
    Se exatamente uma combinação fizer a soma dos itens bater com o VALOR TOTAL impresso,
    ela é aplicada e registrada em aviso. Sem essa confirmação, nada é alterado.
    """
    from itertools import product

    ruins = [it for it in dados.itens if not it.consistente and it.quantidade]
    if not ruins or len(ruins) > 4 or dados.valor_bruto is None:
        return
    bons = sum((it.valor_total for it in dados.itens if it not in ruins), Decimal("0"))
    validas = []
    for escolha in product(("total", "unitario"), repeat=len(ruins)):
        soma = bons
        for it, e in zip(ruins, escolha):
            soma += (it.quantidade * it.valor_unitario).quantize(Decimal("0.01")) if e == "total" else it.valor_total
        if abs(soma - dados.valor_bruto) <= Decimal("0.02"):
            validas.append(escolha)
    if len(validas) != 1:
        return
    for it, e in zip(ruins, validas[0]):
        if e == "total":
            antes, it.valor_total = it.valor_total, (it.quantidade * it.valor_unitario).quantize(Decimal("0.01"))
            dados.avisos.append(f"Item {it.ordem} ({it.descricao}): total lido como {antes}, corrigido para "
                                f"{it.valor_total} (confirmado pela soma do documento).")
        else:
            antes, it.valor_unitario = it.valor_unitario, (it.valor_total / it.quantidade).quantize(Decimal("0.0001"))
            dados.avisos.append(f"Item {it.ordem} ({it.descricao}): valor unitário lido como {antes}, corrigido para "
                                f"{it.valor_unitario} (confirmado pela soma do documento).")
        it.confianca = min(it.confianca, 60.0)


# ------------------------------------------------------------------ entrada
def interpretar(linhas_lidas: list[LinhaLida], qrcodes: list[str] | None = None) -> DadosNotinha:
    from app.ocr.qrcode import chave_do_qrcode

    linhas = [normalizar_linha(l.texto) for l in linhas_lidas]
    confs = [l.confianca for l in linhas_lidas]
    dados = DadosNotinha()
    texto = "\n".join(linhas)

    _ler_cabecalho(linhas, dados)
    for q in qrcodes or []:
        chave = chave_do_qrcode(q)
        if chave:
            if dados.chave_acesso and dados.chave_acesso != chave:
                dados.avisos.append("Chave do QR Code difere da chave impressa: vale a do QR Code.")
            dados.chave_acesso, dados.qrcode = chave, q[:2000]
            dados.avisos = [a for a in dados.avisos if not a.startswith("Chave de acesso impressa")]
            break
    _ler_itens(linhas, confs, dados)
    _ler_totais(linhas, dados)
    _classificar(texto, dados)

    _reconciliar(dados)
    if not dados.itens:
        dados.avisos.append("Nenhum item reconhecido. Verifique a foto (enquadramento, foco, luz).")
    if dados.quantidade_itens_impressa and dados.quantidade_itens_impressa != len(dados.itens):
        dados.avisos.append(f"O documento informa {dados.quantidade_itens_impressa} itens; foram lidos {len(dados.itens)}.")
    if dados.cnpj and not dados.cnpj_valido:
        dados.avisos.append(f"CNPJ lido ({dados.cnpj}) com dígito verificador inválido: confira.")
    if dados.valor_total is None:
        dados.avisos.append("Valor total não encontrado no documento.")
    if dados.data_emissao is None:
        dados.avisos.append("Data da compra não encontrada.")
    for it in dados.itens:
        if not it.consistente:
            dados.avisos.append(f"Item {it.ordem} ({it.descricao}): quantidade × valor unitário não bate com o total.")
    return dados
