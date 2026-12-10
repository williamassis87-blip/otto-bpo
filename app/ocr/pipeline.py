"""Pipeline: fotos/páginas de UMA notinha -> dados extraídos.

Para cada página: carrega, trata (orientação, inclinação, iluminação, contraste),
lê o QR Code e faz OCR. Se a confiança ficar baixa, tenta de novo com a imagem
binarizada e fica com a melhor leitura. As páginas são lidas na ordem enviada e
o texto é interpretado como um único documento (notinha comprida em várias fotos).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from app.ocr import imagem as img
from app.ocr.leitor import DadosNotinha, interpretar
from app.ocr.motor import Leitura, LinhaLida, MotorOCR, motor_padrao
from app.ocr.qrcode import ler_qrcodes

log = logging.getLogger(__name__)
CONFIANCA_MINIMA = 70.0
QUALIDADE_MINIMA = 30.0


@dataclass
class PaginaLida:
    ordem: int
    angulo: float
    qualidade: float
    texto: str
    confianca: float
    qrcodes: list[str] = field(default_factory=list)
    largura: int = 0
    altura: int = 0
    erro: str | None = None


@dataclass
class ResultadoOCR:
    dados: DadosNotinha
    paginas: list[PaginaLida]
    motor: str
    ms: int

    @property
    def confianca(self) -> float:
        lidas = [p for p in self.paginas if not p.erro]
        return round(sum(p.confianca for p in lidas) / len(lidas), 1) if lidas else 0.0

    @property
    def texto(self) -> str:
        return "\n".join(p.texto for p in self.paginas)


def _ocr_pagina(motor: MotorOCR, pagina: img.Pagina) -> Leitura:
    if pagina.texto_embutido:
        return Leitura([LinhaLida(t, 100.0) for t in pagina.texto_embutido.splitlines() if t.strip()])
    img.preparar(pagina)
    leitura = motor.ler(pagina.tratada)
    if leitura.confianca < CONFIANCA_MINIMA:
        alternativa = motor.ler(img.binarizar(pagina.tratada))
        if alternativa.confianca > leitura.confianca:
            leitura = alternativa
    return leitura


def _sem_sobreposicao(anteriores: list[LinhaLida], novas: list[LinhaLida], janela: int = 8) -> list[LinhaLida]:
    """Fotos em sequência costumam repetir algumas linhas na emenda: remove a repetição."""
    from app.ocr.leitor import normalizar_linha

    if not anteriores:
        return novas
    fim = [normalizar_linha(l.texto) for l in anteriores[-janela:]]
    inicio = [normalizar_linha(l.texto) for l in novas[:janela]]
    for k in range(min(len(fim), len(inicio)), 0, -1):
        if fim[-k:] == inicio[:k]:
            return novas[k:]
    return novas


def processar(arquivos: list[bytes], motor: MotorOCR | None = None) -> ResultadoOCR:
    """`arquivos`: as fotos/PDFs de uma mesma notinha, na ordem."""
    inicio = time.perf_counter()
    motor = motor or motor_padrao()
    paginas: list[PaginaLida] = []
    linhas: list[LinhaLida] = []
    qrcodes: list[str] = []
    ordem = 0
    for conteudo in arquivos:
        try:
            carregadas = img.carregar(conteudo)
        except img.ImagemInvalida as exc:
            ordem += 1
            paginas.append(PaginaLida(ordem, 0, 0, "", 0, erro=str(exc)))
            continue
        for pagina in carregadas:
            ordem += 1
            h, w = pagina.original.shape[:2]
            codigos = ler_qrcodes(pagina.original)
            try:
                leitura = _ocr_pagina(motor, pagina)
            except Exception as exc:  # noqa: BLE001  uma página ruim não derruba as outras
                log.exception("OCR falhou na página %s", ordem)
                paginas.append(PaginaLida(ordem, pagina.angulo, pagina.qualidade, "", 0, codigos, w, h,
                                          erro=f"Falha no OCR: {exc}"))
                continue
            qrcodes += codigos
            linhas += _sem_sobreposicao(linhas, leitura.linhas)
            paginas.append(PaginaLida(ordem, pagina.angulo, pagina.qualidade if not pagina.texto_embutido else 100,
                                      leitura.texto, leitura.confianca, codigos, w, h))
    dados = interpretar(linhas, qrcodes)
    for p in paginas:
        if p.erro:
            dados.avisos.append(f"Página {p.ordem}: {p.erro}")
        elif p.qualidade < QUALIDADE_MINIMA:
            dados.avisos.append(f"Página {p.ordem}: foto com baixa qualidade ({p.qualidade:.0f}/100). "
                                "Se houver erro de leitura, peça uma nova foto com mais luz e foco.")
    ms = round((time.perf_counter() - inicio) * 1000)
    log.info("OCR: %s página(s), %s item(ns), confiança %.1f, %s ms", len(paginas), len(dados.itens),
             sum(p.confianca for p in paginas) / max(len(paginas), 1), ms)
    return ResultadoOCR(dados=dados, paginas=paginas, motor=motor.nome, ms=ms)
