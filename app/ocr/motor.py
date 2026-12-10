"""Motor de OCR.

Padrão: Tesseract 5 local (sem enviar foto para terceiros: a notinha tem CNPJ,
valores e às vezes CPF). A interface `MotorOCR` permite trocar por um serviço
de visão computacional (Google Document AI, AWS Textract, Azure Document
Intelligence) quando houver contrato — ver docs/ocr-fiscal.md. Nenhum desses
está implementado; nada é simulado.
"""
from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

log = logging.getLogger(__name__)


@dataclass
class LinhaLida:
    texto: str
    confianca: float  # 0-100


@dataclass
class Leitura:
    linhas: list[LinhaLida] = field(default_factory=list)

    @property
    def texto(self) -> str:
        return "\n".join(l.texto for l in self.linhas)

    @property
    def confianca(self) -> float:
        valores = [l.confianca for l in self.linhas if l.texto.strip()]
        return round(sum(valores) / len(valores), 1) if valores else 0.0


class MotorOCR(Protocol):
    nome: str

    def ler(self, imagem: np.ndarray) -> Leitura: ...


class OCRIndisponivel(Exception):
    pass


class MotorTesseract:
    nome = "tesseract"

    def __init__(self, idioma: str = "por", psm: int = 6):
        if not shutil.which("tesseract"):
            raise OCRIndisponivel("Tesseract não instalado (apt-get install tesseract-ocr tesseract-ocr-por).")
        self.config = f"--oem 1 --psm {psm} -c preserve_interword_spaces=1"
        self.idioma = idioma

    def ler(self, imagem: np.ndarray) -> Leitura:
        import pytesseract

        dados = pytesseract.image_to_data(imagem, lang=self.idioma, config=self.config,
                                          output_type=pytesseract.Output.DICT)
        linhas: dict[tuple, list[tuple[str, float]]] = {}
        for i, palavra in enumerate(dados["text"]):
            if not palavra.strip():
                continue
            chave = (dados["block_num"][i], dados["par_num"][i], dados["line_num"][i])
            linhas.setdefault(chave, []).append((palavra, float(dados["conf"][i])))
        leitura = Leitura()
        for chave in sorted(linhas):
            palavras = linhas[chave]
            confs = [c for _, c in palavras if c >= 0]
            leitura.linhas.append(LinhaLida(" ".join(p for p, _ in palavras), sum(confs) / len(confs) if confs else 0))
        return leitura


def motor_padrao() -> MotorOCR:
    return MotorTesseract()


def disponivel() -> bool:
    return shutil.which("tesseract") is not None
