"""Registro das intervenções humanas: a base do indicador "% sem intervenção".

Intervenção = uma pessoa precisou agir numa nota porque o agente não resolveu
sozinho (exceção). As aprovações obrigatórias (confirmação do restaurante e
aprovação do BPO, Fase 4) NÃO contam: são exigência do processo.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import DocumentoCompra, Intervencao, NotaFiscal, Usuario, agora

# Tipos conhecidos (texto livre no banco para permitir novos sem migração).
RESOLVER_OCORRENCIA = "resolver_ocorrencia"
LIBERAR_QUARENTENA = "liberar_quarentena"
BLOQUEAR_NOTA = "bloquear_nota"
REANALISAR = "reanalisar_manual"
CONSULTAR_SEFAZ = "consultar_sefaz_manual"
TRATAR_LANCAMENTO = "tratar_lancamento"
# OCR Fiscal (notinhas)
CORRIGIR_CABECALHO = "corrigir_cabecalho"
CORRIGIR_ITEM = "corrigir_item"
VINCULAR_PRODUTO = "vincular_produto"
DIGITAR_ITEM = "digitar_item"

TIPOS = {
    RESOLVER_OCORRENCIA: "Resolver ocorrência",
    LIBERAR_QUARENTENA: "Liberar da quarentena",
    BLOQUEAR_NOTA: "Bloquear nota",
    REANALISAR: "Reanálise manual",
    CONSULTAR_SEFAZ: "Consulta SEFAZ manual",
    TRATAR_LANCAMENTO: "Tratar lançamento no Asura",
    CORRIGIR_CABECALHO: "Corrigir cabeçalho da notinha",
    CORRIGIR_ITEM: "Corrigir item lido pelo OCR",
    VINCULAR_PRODUTO: "Vincular produto ao Asura",
    DIGITAR_ITEM: "Digitar item que o OCR não leu",
}


def registrar(db: Session, alvo: NotaFiscal | DocumentoCompra, usuario: Usuario | None, tipo: str,
              detalhe: str | None = None) -> None:
    """Grava a intervenção na mesma transação da ação. Sem usuário (rotina) não é intervenção."""
    if usuario is None:
        return
    momento = agora()
    eh_nota = isinstance(alvo, NotaFiscal)
    db.add(Intervencao(nota_id=alvo.id if eh_nota else None, documento_compra_id=None if eh_nota else alvo.id,
                       usuario_id=usuario.id, tipo=tipo, detalhe=(detalhe or "")[:300] or None, criado_em=momento))
    alvo.intervencoes_humanas = (alvo.intervencoes_humanas or 0) + 1
    if eh_nota and alvo.primeira_intervencao_em is None:
        alvo.primeira_intervencao_em = momento


def rotulo(tipo: str) -> str:
    return TIPOS.get(tipo, tipo)
