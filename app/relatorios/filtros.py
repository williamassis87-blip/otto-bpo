"""Filtros dos relatórios. Datas em horário de Brasília; no banco tudo é UTC."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Mapping
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from app.models import Perfil, Usuario, agora

FUSO = ZoneInfo("America/Sao_Paulo")
PERIODOS = {
    "hoje": "Hoje",
    "ontem": "Ontem",
    "7d": "Últimos 7 dias",
    "30d": "Últimos 30 dias",
    "personalizado": "Personalizado",
}
PADRAO = "30d"
MAX_DIAS = 366


def hoje_local() -> date:
    return agora().astimezone(FUSO).date()


def utc(v: datetime | None) -> datetime | None:
    """O SQLite devolve datas sem fuso (convenção do projeto: UTC)."""
    return v.replace(tzinfo=timezone.utc) if v is not None and v.tzinfo is None else v


def dia_local(v: datetime) -> date:
    return utc(v).astimezone(FUSO).date()


def _data(texto: str | None) -> date | None:
    try:
        return date.fromisoformat((texto or "").strip())
    except ValueError:
        return None


def _inteiro(texto) -> int | None:
    texto = str(texto or "").strip()
    return int(texto) if texto.isdigit() else None


@dataclass
class Filtro:
    periodo: str
    de: date
    ate: date  # inclusive
    restaurante_id: int | None = None
    operador_id: int | None = None
    restaurante_fixo: bool = False  # usuário de restaurante: não pode trocar
    aviso: str | None = None

    @property
    def inicio(self) -> datetime:
        return datetime.combine(self.de, time.min, FUSO).astimezone(timezone.utc)

    @property
    def fim(self) -> datetime:
        return datetime.combine(self.ate + timedelta(days=1), time.min, FUSO).astimezone(timezone.utc)

    @property
    def dias(self) -> list[date]:
        return [self.de + timedelta(days=i) for i in range((self.ate - self.de).days + 1)]

    @property
    def rotulo_periodo(self) -> str:
        if self.de == self.ate:
            return f"{PERIODOS.get(self.periodo, '')} · {self.de.strftime('%d/%m/%Y')}".lstrip(" ·")
        return f"{PERIODOS.get(self.periodo, '')} · {self.de.strftime('%d/%m/%Y')} a {self.ate.strftime('%d/%m/%Y')}"

    def params(self, **extra) -> dict:
        p: dict = {"periodo": self.periodo}
        if self.periodo == "personalizado":
            p["de"], p["ate"] = self.de.isoformat(), self.ate.isoformat()
        if self.restaurante_id and not self.restaurante_fixo:
            p["restaurante"] = self.restaurante_id
        if self.operador_id:
            p["operador"] = self.operador_id
        for k, v in extra.items():
            if v is not None and v != "":
                p[k] = v
        return p

    def qs(self, **extra) -> str:
        return urlencode(self.params(**extra))

    def qs_dia(self, dia: date, **extra) -> str:
        """Mesmos filtros, só um dia (drill-down de um ponto do gráfico)."""
        return Filtro("personalizado", dia, dia, self.restaurante_id, self.operador_id, self.restaurante_fixo).qs(**extra)

    def qs_intervalo(self, de: date, ate: date, **extra) -> str:
        return Filtro("personalizado", de, ate, self.restaurante_id, self.operador_id, self.restaurante_fixo).qs(**extra)


def intervalo(periodo: str, hoje: date) -> tuple[date, date]:
    if periodo == "hoje":
        return hoje, hoje
    if periodo == "ontem":
        return hoje - timedelta(days=1), hoje - timedelta(days=1)
    if periodo == "7d":
        return hoje - timedelta(days=6), hoje
    return hoje - timedelta(days=29), hoje


def ler_filtro(params: Mapping, usuario: Usuario, hoje: date | None = None) -> Filtro:
    hoje = hoje or hoje_local()
    periodo = params.get("periodo") or PADRAO
    aviso = None
    if periodo not in PERIODOS:
        periodo = PADRAO
    if periodo == "personalizado":
        de, ate = _data(params.get("de")), _data(params.get("ate"))
        if not de or not ate:
            aviso = "Informe as duas datas do período personalizado. Mostrando os últimos 30 dias."
        elif ate < de:
            aviso = "A data final é anterior à inicial. Mostrando os últimos 30 dias."
        elif (ate - de).days + 1 > MAX_DIAS:
            aviso = f"O período personalizado pode ter no máximo {MAX_DIAS} dias. Mostrando os últimos 30 dias."
        if aviso:
            periodo = PADRAO
            de, ate = intervalo(PADRAO, hoje)
    else:
        de, ate = intervalo(periodo, hoje)
    restaurante_id = _inteiro(params.get("restaurante"))
    operador_id = _inteiro(params.get("operador"))
    fixo = usuario.perfil == Perfil.RESTAURANTE
    if fixo:  # isolamento: o restaurante só vê o próprio, e não há filtro por operador do BPO
        restaurante_id, operador_id = usuario.restaurante_id or -1, None
    return Filtro(periodo, de, ate, restaurante_id, operador_id, fixo, aviso)
