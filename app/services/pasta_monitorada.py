"""Importação por pasta monitorada (pasta local ou compartilhada montada no servidor).

Estrutura criada automaticamente dentro de WATCH_DIR:
    WATCH_DIR/            <- coloque aqui os XML/ZIP
    WATCH_DIR/processados/AAAA-MM-DD/
    WATCH_DIR/erros/AAAA-MM-DD/
"""
from __future__ import annotations

import logging
import shutil
import time
from datetime import date
from pathlib import Path

from sqlalchemy.orm import Session

from app.models import OrigemImportacao, ResultadoImportacao
from app.services.importacao import ArquivoRecusado, importar_lote

log = logging.getLogger(__name__)
EXTENSOES = {".xml", ".zip"}
IDADE_MINIMA_S = 5  # evita ler arquivo que ainda está sendo copiado


def _mover(arquivo: Path, destino_base: Path) -> None:
    destino = destino_base / date.today().isoformat()
    destino.mkdir(parents=True, exist_ok=True)
    alvo = destino / arquivo.name
    contador = 1
    while alvo.exists():
        alvo = destino / f"{arquivo.stem}_{contador}{arquivo.suffix}"
        contador += 1
    shutil.move(str(arquivo), alvo)


def varrer_pasta(db: Session, pasta: Path, idade_minima_s: float = IDADE_MINIMA_S) -> dict:
    pasta.mkdir(parents=True, exist_ok=True)
    processados, erros = pasta / "processados", pasta / "erros"
    agora = time.time()
    candidatos = sorted(
        p for p in pasta.iterdir()
        if p.is_file() and p.suffix.lower() in EXTENSOES and agora - p.stat().st_mtime >= idade_minima_s
    )
    resumo = {"arquivos": 0, "importados": 0, "duplicados": 0, "erros": 0}
    for arquivo in candidatos:
        resumo["arquivos"] += 1
        try:
            res = importar_lote(
                db, [(arquivo.name, arquivo.read_bytes())], OrigemImportacao.PASTA,
                descricao=f"Pasta monitorada: {arquivo.name}",
            )
        except ArquivoRecusado as exc:
            log.warning("Arquivo recusado %s: %s", arquivo.name, exc)
            resumo["erros"] += 1
            _mover(arquivo, erros)
            continue
        resumo["importados"] += res.importados
        resumo["duplicados"] += res.duplicados
        resumo["erros"] += res.erros
        falhou = any(a.resultado == ResultadoImportacao.ERRO for a in res.arquivos)
        _mover(arquivo, erros if falhou else processados)
    return resumo


def monitorar(session_factory, pasta: Path, intervalo_s: int = 30) -> None:  # pragma: no cover - laço infinito
    log.info("Monitorando %s a cada %ss", pasta, intervalo_s)
    while True:
        with session_factory() as db:
            resumo = varrer_pasta(db, pasta)
        if resumo["arquivos"]:
            log.info("Pasta: %s", resumo)
        time.sleep(intervalo_s)
