"""QR Code da NFC-e: a forma mais confiável de obter a chave de acesso de uma foto.

O QR da NFC-e (NT 2015.002 e atualizações) é uma URL de consulta da SEFAZ com o
parâmetro p=<chave>|<versão>|<ambiente>|... A chave é validada pelo dígito
verificador antes de ser usada.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

from app.nfe.chave import dv_valido

_CHAVE = re.compile(r"(?<![0-9A-Z])([0-9]{44})(?![0-9A-Z])")


def ler_qrcodes(imagem: np.ndarray) -> list[str]:
    detector = cv2.QRCodeDetector()
    achados: list[str] = []
    candidatas = [imagem]
    if imagem.ndim == 3:
        candidatas.append(cv2.cvtColor(imagem, cv2.COLOR_BGR2GRAY))
    for img in candidatas:
        for escala in (1.0, 2.0, 0.5):
            alvo = img if escala == 1.0 else cv2.resize(img, None, fx=escala, fy=escala)
            try:
                ok, textos, _, _ = detector.detectAndDecodeMulti(alvo)
            except cv2.error:
                ok, textos = False, ()
            if ok:
                achados.extend(t for t in textos if t)
            if achados:
                return list(dict.fromkeys(achados))
    return []


def chave_do_qrcode(conteudo: str) -> str | None:
    """Extrai a chave de acesso de uma URL de QR Code de NFC-e (ou de texto com 44 dígitos)."""
    candidatos = []
    try:
        p = parse_qs(urlparse(conteudo).query).get("p", [])
        if p:
            candidatos.append(p[0].split("|")[0])
    except ValueError:
        pass
    candidatos += _CHAVE.findall(conteudo.replace(" ", ""))
    for c in candidatos:
        if len(c) == 44 and dv_valido(c):
            return c
    return None
