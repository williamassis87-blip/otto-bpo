"""Gera fotos sintéticas de notinhas (dados fictícios) para testes e demonstração.

A notinha imita o DANFE NFC-e impresso em bobina: cabeçalho, itens, totais,
chave de acesso e QR Code. Os efeitos simulam foto de celular: inclinação,
sombra, desfoque, ruído, compressão JPEG e divisão em várias fotos.
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from app.ocr.leitor import cnpj_valido
from tests.nfe_factory import montar_chave

FONTE = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
FUSO_BR = timezone(timedelta(hours=-3))


def cnpj_com_dv(base12: str) -> str:
    for a in range(10):
        for b in range(10):
            c = f"{base12}{a}{b}"
            if cnpj_valido(c):
                return c
    raise ValueError(base12)


CNPJ_MERCADO = cnpj_com_dv("123456780001")
CNPJ_RESTAURANTE = "44555666000199"

ITENS_PADRAO = [
    ("7894900011517", "COCA COLA PET 2L", "2", "UN", "8.99"),
    ("7896006716112", "ARROZ T1 TIO JOAO 5KG", "1", "UN", "24.90"),
    ("7891000100103", "LEITE COND MOCA 395G", "3", "UN", "6.49"),
    ("2000000000017", "TOMATE ITALIANO KG", "1.250", "KG", "7.98"),
    ("7896036090244", "OLEO SOJA LIZA 900ML", "2", "UN", "7.89"),
]


@dataclass
class Notinha:
    itens: list[tuple] = field(default_factory=lambda: list(ITENS_PADRAO))
    numero: str = "123456"
    serie: str = "1"
    cnpj: str = CNPJ_MERCADO
    nome: str = "SUPERMERCADO BOM PRECO LTDA"
    consumidor: str | None = CNPJ_RESTAURANTE
    desconto: str = "0.00"
    descontos_item: dict[int, str] = field(default_factory=dict)  # ordem -> desconto
    emissao: datetime | None = None
    com_chave: bool = True
    com_qrcode: bool = True
    fiscal: bool = True
    total_impresso: str | None = None  # força um total diferente (divergência)
    cnf: str = "87654321"

    def __post_init__(self):
        self.emissao = self.emissao or (datetime.now(FUSO_BR) - timedelta(days=1)).replace(
            hour=14, minute=32, second=10, microsecond=0)

    @property
    def chave(self) -> str:
        return montar_chave(aamm=self.emissao.strftime("%y%m"), cnpj=self.cnpj, modelo="65", serie=self.serie,
                            numero=self.numero, cnf=self.cnf)

    def totais(self) -> tuple[Decimal, Decimal, Decimal]:
        bruto = sum((Decimal(q) * Decimal(v)).quantize(Decimal("0.01")) for _, _, q, _, v in self.itens)
        desc = Decimal(self.desconto) + sum((Decimal(v) for v in self.descontos_item.values()), Decimal("0"))
        return bruto, desc, bruto - desc

    def linhas(self) -> list[str]:
        def br(v) -> str:
            return f"{Decimal(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

        c = self.cnpj
        out = [self.nome, f"CNPJ: {c[:2]}.{c[2:5]}.{c[5:8]}/{c[8:12]}-{c[12:]}  IE: 111222333444",
               "RUA DAS FLORES, 100 - CENTRO - SAO PAULO/SP"]
        if self.fiscal:
            out += ["DOCUMENTO AUXILIAR DA NOTA FISCAL", "DE CONSUMIDOR ELETRONICA"]
        else:
            out += ["COMPROVANTE DE VENDA", "NAO E DOCUMENTO FISCAL"]
        out += ["-" * 44, "#   CODIGO        DESCRICAO", "    QTD UN  X  VL UNIT       VL TOTAL", "-" * 44]
        for i, (cod, desc, q, un, v) in enumerate(self.itens, start=1):
            total = (Decimal(q) * Decimal(v)).quantize(Decimal("0.01"))
            qtd = br(q) if "." in q else q
            out.append(f"{i:03d} {cod} {desc}")
            out.append(f"    {qtd} {un} X {br(v)}{' ' * 8}{br(total)}")
            if i in self.descontos_item:
                out.append(f"    DESCONTO ITEM -{br(self.descontos_item[i])}")
        bruto, desc, liquido = self.totais()
        out += ["-" * 44, f"QTD. TOTAL DE ITENS {len(self.itens)}", f"VALOR TOTAL R$ {br(bruto)}"]
        if desc:
            out.append(f"DESCONTOS R$ {br(desc)}")
        out.append(f"VALOR A PAGAR R$ {br(self.total_impresso or liquido)}")
        out += ["FORMA DE PAGAMENTO          VALOR PAGO", f"CARTAO DE DEBITO            {br(liquido)}", "-" * 44]
        if self.fiscal:
            out.append(f"NFC-e n {self.numero.zfill(9)} Serie {self.serie.zfill(3)} {self.emissao:%d/%m/%Y %H:%M:%S}")
            if self.com_chave:
                k = self.chave
                out += ["CONSULTE PELA CHAVE DE ACESSO EM", "www.nfce.fazenda.sp.gov.br/consulta",
                        " ".join(k[i:i + 4] for i in range(0, 22, 4)), " ".join(k[i:i + 4] for i in range(24, 44, 4))]
                # chave em 2 linhas: 6 grupos (24 dígitos) + 5 grupos (20)
                out[-2] = " ".join(k[i:i + 4] for i in range(0, 24, 4))
            if self.consumidor:
                d = self.consumidor
                out.append(f"CONSUMIDOR CNPJ: {d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}")
            else:
                out.append("CONSUMIDOR NAO IDENTIFICADO")
        else:
            out.append(f"DATA {self.emissao:%d/%m/%Y %H:%M}  PEDIDO {self.numero}")
        return out

    def qr_texto(self) -> str:
        return f"https://www.nfce.fazenda.sp.gov.br/qrcode?p={self.chave}|2|1|1|ABCDEF0123456789"


def renderizar(notinha: Notinha, escala: int = 2) -> np.ndarray:
    """Imagem "limpa" (BGR) da notinha impressa."""
    fonte = ImageFont.truetype(FONTE, 13 * escala)
    linhas = notinha.linhas()
    alt_linha = 19 * escala
    largura = 400 * escala
    qr_px = 0
    qr = None
    if notinha.fiscal and notinha.com_qrcode and notinha.com_chave:
        qr = cv2.QRCodeEncoder.create().encode(notinha.qr_texto())
        qr_px = 160 * escala
    altura = 30 * escala + alt_linha * len(linhas) + qr_px + 40 * escala
    img = Image.new("RGB", (largura, altura), "white")
    d = ImageDraw.Draw(img)
    y = 15 * escala
    for ln in linhas:
        d.text((12 * escala, y), ln, fill="black", font=fonte)
        y += alt_linha
    if qr is not None:
        qr_img = cv2.resize(qr, (qr_px - 20 * escala,) * 2, interpolation=cv2.INTER_NEAREST)
        img.paste(Image.fromarray(qr_img).convert("RGB"), ((largura - qr_img.shape[1]) // 2, y + 10 * escala))
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


def foto(imagem: np.ndarray, angulo: float = 0.0, sombra: bool = False, desfoque: int = 0, ruido: int = 0,
         contraste: float = 1.0, jpeg: int | None = 85, fundo: int = 90) -> bytes:
    """Simula a foto de celular da notinha e devolve os bytes (JPEG ou PNG)."""
    img = imagem.copy()
    h, w = img.shape[:2]
    pad = int(max(h, w) * 0.08)
    img = cv2.copyMakeBorder(img, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=(fundo,) * 3)
    if angulo:
        hh, ww = img.shape[:2]
        m = cv2.getRotationMatrix2D((ww / 2, hh / 2), angulo, 1.0)
        img = cv2.warpAffine(img, m, (ww, hh), flags=cv2.INTER_LINEAR, borderValue=(fundo,) * 3)
    img = img.astype(np.float32)
    if contraste != 1.0:
        img = 128 + (img - 128) * contraste
    if sombra:
        hh, ww = img.shape[:2]
        gradiente = np.tile(np.linspace(0.55, 1.0, ww, dtype=np.float32), (hh, 1))
        img *= gradiente[..., None]
    if ruido:
        rng = np.random.default_rng(42)
        img += rng.normal(0, ruido, img.shape)
    img = np.clip(img, 0, 255).astype(np.uint8)
    if desfoque:
        img = cv2.GaussianBlur(img, (desfoque | 1, desfoque | 1), 0)
    if jpeg:
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, jpeg])
    else:
        ok, buf = cv2.imencode(".png", img)
    return buf.tobytes()


def dividir(imagem: np.ndarray, partes: int = 2, sobreposicao: int = 0) -> list[np.ndarray]:
    """Notinha comprida fotografada em várias partes (de cima para baixo)."""
    h = imagem.shape[0]
    passo = h // partes
    return [imagem[max(0, i * passo - sobreposicao): h if i == partes - 1 else (i + 1) * passo] for i in range(partes)]


def para_pdf(imagens: list[np.ndarray]) -> bytes:
    pil = [Image.fromarray(cv2.cvtColor(i, cv2.COLOR_BGR2RGB)) for i in imagens]
    buf = io.BytesIO()
    pil[0].save(buf, format="PDF", save_all=True, append_images=pil[1:], resolution=200)
    return buf.getvalue()
