"""BPO Guard (Fase 3): motor antifraude e validação fiscal das notas.

Uso:
    from app import guard
    guard.analisar(db, nota, usuario)                       # roda as regras e reclassifica
    guard.resolver_ocorrencia(db, oc, usuario, "justificativa...")
    guard.liberar_quarentena(db, nota, usuario)
    guard.bloquear_nota(db, nota, usuario, "motivo...")
    guard.consultar_nota(db, nota)                          # SEFAZ (exige certificado A1)
Nenhuma função faz commit: a ação e a auditoria vão na transação de quem chama.
"""
from app.guard.catalogo import CATALOGO, tipo, titulo
from app.guard.motor import (
    REGRAS,
    Achado,
    Contexto,
    GuardErro,
    ResultadoAnalise,
    ResultadoLiberacao,
    adicionar_ocorrencia,
    analisar,
    bloquear_nota,
    liberar_quarentena,
    reclassificar,
    regra,
    resolver_ocorrencia,
)
from app.guard.sefaz import SefazNaoConfigurada, cliente_padrao, consultar_nota

__all__ = [
    "CATALOGO", "REGRAS", "Achado", "Contexto", "GuardErro", "ResultadoAnalise", "ResultadoLiberacao",
    "SefazNaoConfigurada", "adicionar_ocorrencia", "analisar", "bloquear_nota", "cliente_padrao", "consultar_nota",
    "liberar_quarentena", "reclassificar", "regra", "resolver_ocorrencia", "tipo", "titulo",
]
