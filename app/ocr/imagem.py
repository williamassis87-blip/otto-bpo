"""Tratamento de imagem para OCR de notinhas fotografadas pelo celular.

Etapas (na ordem): orientação EXIF -> escala -> iluminação uniforme (remove sombra)
-> correção de inclinação -> contraste (CLAHE) -> redução de ruído.
"""
from __future__ import annotations

import io
import logging
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

log = logging.getLogger(__name__)

MIME_ACEITOS = {"image/jpeg", "image/png", "application/pdf"}
LARGURA_ALVO = 1400  # px: texto de cupom fica com ~25-35 px de altura de linha
MAX_PIXELS = 40_000_000  # proteção contra "imagem bomba"
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class ImagemInvalida(Exception):
    pass


@dataclass
class Pagina:
    """Uma página/foto pronta para OCR."""

    original: np.ndarray  # BGR, já na orientação correta
    tratada: np.ndarray | None = None  # cinza, pré-processada
    texto_embutido: str | None = None  # PDF digital: texto já existe, não precisa de OCR
    angulo: float = 0.0
    qualidade: float = 0.0


def detectar_mime(conteudo: bytes) -> str | None:
    if conteudo[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if conteudo[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if conteudo[:5] == b"%PDF-":
        return "application/pdf"
    return None


def carregar(conteudo: bytes) -> list[Pagina]:
    """Bytes de JPG/PNG/PDF -> páginas (PDF pode ter várias)."""
    mime = detectar_mime(conteudo)
    if mime is None:
        raise ImagemInvalida("Formato não suportado: envie JPG, PNG ou PDF.")
    if mime == "application/pdf":
        return _carregar_pdf(conteudo)
    try:
        img = Image.open(io.BytesIO(conteudo))
        img = ImageOps.exif_transpose(img)  # foto de celular "deitada" pelo EXIF
        img = img.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ImagemInvalida(f"Imagem ilegível: {exc}") from exc
    return [Pagina(original=cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR))]


def _carregar_pdf(conteudo: bytes) -> list[Pagina]:
    import pymupdf

    try:
        doc = pymupdf.open(stream=conteudo, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        raise ImagemInvalida(f"PDF ilegível: {exc}") from exc
    if doc.page_count > 20:
        raise ImagemInvalida("PDF com mais de 20 páginas não é uma notinha.")
    paginas = []
    for pagina in doc:
        texto = pagina.get_text("text") or ""
        pix = pagina.get_pixmap(dpi=300)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        bgr = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR if pix.n == 4 else cv2.COLOR_RGB2BGR)
        # PDF "digital" (gerado pelo sistema do mercado) já tem o texto: não há o que adivinhar.
        paginas.append(Pagina(original=bgr, texto_embutido=texto if len(texto.strip()) > 40 else None))
    return paginas


def _escalar(cinza: np.ndarray) -> np.ndarray:
    h, w = cinza.shape[:2]
    fator = LARGURA_ALVO / w
    if 0.8 < fator < 1.25:
        return cinza
    fator = min(fator, 3.0)
    return cv2.resize(cinza, None, fx=fator, fy=fator,
                      interpolation=cv2.INTER_CUBIC if fator > 1 else cv2.INTER_AREA)


def uniformizar_iluminacao(cinza: np.ndarray) -> np.ndarray:
    """Divide pelo fundo estimado: remove sombra e degradê de flash, típicos de foto de celular."""
    k = max(31, (min(cinza.shape[:2]) // 15) | 1)
    fundo = cv2.morphologyEx(cinza, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    fundo = cv2.GaussianBlur(fundo, (0, 0), k / 3)
    return cv2.divide(cinza, fundo, scale=255)


def _score_inclinacao(binaria: np.ndarray, angulo: float) -> float:
    h, w = binaria.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angulo, 1.0)
    rot = cv2.warpAffine(binaria, m, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
    perfil = rot.sum(axis=1, dtype=np.float64)
    return float(np.var(perfil))


def estimar_inclinacao(cinza: np.ndarray, limite: float = 20.0) -> float:
    """Ângulo (graus) que deixa as linhas de texto horizontais: maximiza a variância
    do perfil horizontal (linhas de texto viram picos bem definidos)."""
    pequena = cv2.resize(cinza, None, fx=600 / cinza.shape[1], fy=600 / cinza.shape[1]) if cinza.shape[1] > 600 else cinza
    _, binaria = cv2.threshold(pequena, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    melhor = max(np.arange(-limite, limite + 0.1, 1.0), key=lambda a: _score_inclinacao(binaria, a))
    fino = max(np.arange(melhor - 1, melhor + 1.01, 0.1), key=lambda a: _score_inclinacao(binaria, a))
    return round(float(fino), 2)


def girar(img: np.ndarray, angulo: float) -> np.ndarray:
    if abs(angulo) < 0.05:
        return img
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angulo, 1.0)
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
    m[0, 2] += nw / 2 - w / 2
    m[1, 2] += nh / 2 - h / 2
    borda = 255 if img.ndim == 2 else (255, 255, 255)
    return cv2.warpAffine(img, m, (nw, nh), flags=cv2.INTER_CUBIC, borderValue=borda)


def qualidade(cinza: np.ndarray) -> float:
    """0-100: nitidez (variância do Laplaciano) e contraste. Abaixo de ~35 a leitura costuma falhar."""
    nitidez = float(cv2.Laplacian(cinza, cv2.CV_64F).var())
    contraste = float(cinza.std())
    n = min(nitidez / 400.0, 1.0)
    c = min(contraste / 60.0, 1.0)
    return float(round(100 * (0.6 * n + 0.4 * c), 1))


def recortar_documento(bgr: np.ndarray) -> np.ndarray:
    """Recorta o papel da notinha (fundo da mesa vira ruído no OCR).

    Procura o maior contorno com bordas fortes (papel x mesa). Se ele ocupa pouco da
    foto, ou quase toda ela (foto já enquadrada), devolve a imagem como está.
    """
    h, w = bgr.shape[:2]
    escala = 800 / max(h, w)
    pequena = cv2.resize(bgr, None, fx=escala, fy=escala, interpolation=cv2.INTER_AREA) if escala < 1 else bgr
    escala = min(escala, 1.0)
    cinza = cv2.GaussianBlur(cv2.cvtColor(pequena, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    bordas = cv2.Canny(cinza, 30, 90)
    bordas = cv2.dilate(bordas, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)), iterations=2)
    contornos, _ = cv2.findContours(bordas, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contornos:
        return bgr
    maior = max(contornos, key=cv2.contourArea)
    x, y, cw, ch = cv2.boundingRect(maior)
    area = (cw * ch) / (pequena.shape[0] * pequena.shape[1])
    if area < 0.2 or area > 0.97:
        return bgr
    # Só recorta se em volta houver "mesa": fundo claramente mais escuro que o papel.
    # (scan/PDF/foto já enquadrada têm fundo branco: recortar cortaria texto.)
    mascara = np.zeros(cinza.shape, dtype=np.uint8)
    mascara[y:y + ch, x:x + cw] = 1
    dentro = float(cinza[mascara == 1].mean())
    fora = float(cinza[mascara == 0].mean()) if (mascara == 0).any() else 255.0
    if fora > dentro - 25:
        return bgr
    m = 4
    x0, y0 = max(0, int((x - m) / escala)), max(0, int((y - m) / escala))
    x1, y1 = min(w, int((x + cw + m) / escala)), min(h, int((y + ch + m) / escala))
    return bgr[y0:y1, x0:x1]


def preparar(pagina: Pagina) -> Pagina:
    cinza = cv2.cvtColor(recortar_documento(pagina.original), cv2.COLOR_BGR2GRAY)
    cinza = _escalar(cinza)
    pagina.qualidade = qualidade(cinza)
    uniforme = uniformizar_iluminacao(cinza)
    pagina.angulo = estimar_inclinacao(uniforme)
    alinhada = girar(uniforme, pagina.angulo)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    realcada = clahe.apply(alinhada)
    pagina.tratada = cv2.fastNlMeansDenoising(realcada, None, h=10, templateWindowSize=7, searchWindowSize=21)
    log.debug("página preparada: ângulo %.2f°, qualidade %.1f", pagina.angulo, pagina.qualidade)
    return pagina


def binarizar(cinza: np.ndarray) -> np.ndarray:
    return cv2.adaptiveThreshold(cinza, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)


def miniatura_png(conteudo: bytes, largura: int = 900) -> bytes:
    """Versão leve da imagem original para exibir na tela (a original fica guardada intacta)."""
    pagina = carregar(conteudo)[0]
    img = pagina.original
    if img.shape[1] > largura:
        img = cv2.resize(img, None, fx=largura / img.shape[1], fy=largura / img.shape[1], interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes() if ok else b""
