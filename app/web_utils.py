"""Filtros de template e utilidades de apresentação."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from app.config import settings
from app.guard.catalogo import tipo as tipo_ocorrencia
from app.guard.catalogo import titulo as titulo_ocorrencia
from app.models import STATUS_DOCUMENTO_LABEL, STATUS_LABEL, NivelRisco, Perfil, StatusNota

FUSO = ZoneInfo("America/Sao_Paulo")


def moeda(valor) -> str:
    v = Decimal(valor or 0).quantize(Decimal("0.01"))
    inteiro, _, dec = f"{v:,.2f}".partition(".")
    return "R$ " + inteiro.replace(",", ".") + "," + dec


def numero(valor, casas: int = 4, minimo: int = 0) -> str:
    """Formata em pt-BR, removendo zeros à direita mas mantendo `minimo` casas."""
    v = Decimal(valor or 0)
    txt = f"{v:,.{casas}f}" if casas else f"{v:,.0f}"
    inteiro, _, dec = txt.partition(".")
    dec = dec.rstrip("0")
    dec = dec + "0" * (minimo - len(dec)) if len(dec) < minimo else dec
    return inteiro.replace(",", ".") + ("," + dec if dec else "")


def documento(doc: str | None) -> str:
    if not doc:
        return "—"
    if len(doc) == 14:
        return f"{doc[:2]}.{doc[2:5]}.{doc[5:8]}/{doc[8:12]}-{doc[12:]}"
    if len(doc) == 11:
        return f"{doc[:3]}.{doc[3:6]}.{doc[6:9]}-{doc[9:]}"
    return doc


def data_hora(valor: datetime | None, so_data: bool = False) -> str:
    if not valor:
        return "—"
    if valor.tzinfo is None:
        valor = valor.replace(tzinfo=timezone.utc)
    valor = valor.astimezone(FUSO)
    return valor.strftime("%d/%m/%Y" if so_data else "%d/%m/%Y %H:%M")


def chave_formatada(chave: str) -> str:
    return " ".join(chave[i : i + 4] for i in range(0, len(chave), 4))


RISCO_LABEL = {NivelRisco.BAIXO: "Baixo", NivelRisco.MEDIO: "Médio", NivelRisco.ALTO: "Alto", NivelRisco.CRITICO: "Crítico"}
PERFIL_LABEL = {Perfil.ADMIN: "Administrador", Perfil.BPO: "Analista BPO", Perfil.RESTAURANTE: "Empresa", Perfil.AUDITOR: "Auditor"}

def icone(nome: str, classe: str = "") -> Markup:
    """Ícone Lucide do sprite /static/icones.svg (sem SVG inline repetido nas páginas)."""
    nome = "".join(c for c in nome if c.isalnum() or c == "-")
    return Markup(f'<svg class="icone-svg {escape(classe)}" aria-hidden="true" focusable="false">'
                  f'<use href="/static/icones.svg#i-{nome}"></use></svg>')


def iniciais(nome: str | None) -> str:
    partes = [p for p in (nome or "?").split() if p]
    return (partes[0][0] + (partes[-1][0] if len(partes) > 1 else "")).upper()


templates = Jinja2Templates(directory=str(__import__("pathlib").Path(__file__).parent / "templates"))
templates.env.filters.update(
    moeda=moeda, numero=numero, documento=documento, data_hora=data_hora, chave=chave_formatada
)
templates.env.globals.update(
    app_name=settings.app_name, STATUS_LABEL=STATUS_LABEL, StatusNota=StatusNota, STATUS_DOCUMENTO_LABEL=STATUS_DOCUMENTO_LABEL,
    RISCO_LABEL=RISCO_LABEL, PERFIL_LABEL=PERFIL_LABEL, Perfil=Perfil,
    titulo_ocorrencia=titulo_ocorrencia, tipo_ocorrencia=tipo_ocorrencia, icone=icone, iniciais=iniciais,
)
