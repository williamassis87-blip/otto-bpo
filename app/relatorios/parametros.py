"""Parâmetros dos relatórios, configurados pela administração (toda alteração é auditada)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.models import Parametro, Perfil, Usuario, agora


@dataclass(frozen=True)
class Definicao:
    rotulo: str
    unidade: str
    padrao: Decimal | None
    maximo: Decimal
    ajuda: str


TEMPO_MANUAL = "relatorios.tempo_manual_min"
# Prazos de permanência por etapa (atraso = documento parado na etapa há mais tempo que o prazo)
PRAZOS = {
    "aguardando_processamento": "relatorios.prazo_processamento_h",
    "em_conferencia": "relatorios.prazo_conferencia_h",
    "erro": "relatorios.prazo_erro_h",
    "aguardando_restaurante": "relatorios.prazo_restaurante_h",
    "aguardando_bpo": "relatorios.prazo_bpo_h",
    "aguardando_lancamento": "relatorios.prazo_lancamento_h",
}

DEFINICOES: dict[str, Definicao] = {
    TEMPO_MANUAL: Definicao(
        "Tempo manual de referência por documento", "min", None, Decimal("600"),
        "Quanto uma pessoa levaria para lançar um documento à mão. Usado só na estimativa de horas economizadas. "
        "Sem esse valor, a estimativa não é exibida."),
    PRAZOS["aguardando_processamento"]: Definicao(
        "Prazo para o processamento automático", "h", Decimal("2"), Decimal("720"),
        "Documento recebido e ainda não lido/analisado pelo agente."),
    PRAZOS["em_conferencia"]: Definicao(
        "Prazo para a conferência do BPO", "h", Decimal("24"), Decimal("720"),
        "Quarentena (NF-e) ou notinha em conferência."),
    PRAZOS["erro"]: Definicao(
        "Prazo para tratar erros", "h", Decimal("24"), Decimal("720"),
        "Falha de leitura ou lançamento rejeitado/incerto no Asura."),
    PRAZOS["aguardando_restaurante"]: Definicao(
        "Prazo para a confirmação do restaurante", "h", Decimal("48"), Decimal("720"),
        "Etapa 1: o restaurante reconhece a compra e o recebimento."),
    PRAZOS["aguardando_bpo"]: Definicao(
        "Prazo para a aprovação do BPO", "h", Decimal("24"), Decimal("720"),
        "Etapa 2: aprovação do BPO."),
    PRAZOS["aguardando_lancamento"]: Definicao(
        "Prazo para a entrada no Asura", "h", Decimal("24"), Decimal("720"),
        "Aprovado e ainda não lançado (inclui liberação da notinha pelo BPO)."),
}


def ler(db: Session) -> dict[str, Decimal | None]:
    salvos = dict(db.execute(select(Parametro.chave, Parametro.valor)
                             .where(Parametro.chave.in_(list(DEFINICOES)))).all())
    valores: dict[str, Decimal | None] = {}
    for chave, d in DEFINICOES.items():
        try:
            valores[chave] = Decimal(salvos[chave]) if salvos.get(chave) else d.padrao
        except InvalidOperation:
            valores[chave] = d.padrao
    return valores


def configurados(db: Session) -> set[str]:
    return set(db.execute(select(Parametro.chave).where(Parametro.chave.in_(list(DEFINICOES)))).scalars())


def salvar(db: Session, usuario: Usuario, formulario: dict[str, str], ip: str | None = None) -> list[str]:
    """Valida e grava. Retorna a lista de erros (nada é gravado se houver erro). Só administrador."""
    if usuario.perfil != Perfil.ADMIN:
        return ["Somente a administração pode alterar os parâmetros dos relatórios."]
    erros, novos = [], {}
    for chave, d in DEFINICOES.items():
        if chave not in formulario:
            continue
        texto = (formulario.get(chave) or "").strip().replace(",", ".")
        if not texto:
            if d.padrao is None:
                novos[chave] = None  # limpar: estimativa deixa de ser exibida
                continue
            erros.append(f"{d.rotulo}: informe um valor.")
            continue
        try:
            valor = Decimal(texto)
        except InvalidOperation:
            erros.append(f"{d.rotulo}: valor inválido.")
            continue
        if valor <= 0 or valor > d.maximo:
            erros.append(f"{d.rotulo}: use um valor maior que zero e até {d.maximo} {d.unidade}.")
            continue
        novos[chave] = valor.normalize()
    if erros:
        return erros
    atuais = {p.chave: p for p in db.execute(select(Parametro).where(Parametro.chave.in_(list(novos)))).scalars()}
    alteracoes = {}
    for chave, valor in novos.items():
        p = atuais.get(chave)
        antes = p.valor if p else None
        depois = None if valor is None else format(valor, "f")
        if antes == depois:
            continue
        if depois is None:
            if p:
                db.delete(p)
        elif p:
            p.valor, p.atualizado_por_id, p.atualizado_em = depois, usuario.id, agora()
        else:
            db.add(Parametro(chave=chave, valor=depois, atualizado_por_id=usuario.id, atualizado_em=agora()))
        alteracoes[chave] = {"antes": antes, "depois": depois}
    if alteracoes:
        audit.registrar(db, "parametro.alterado", usuario, "parametro", None, alteracoes, ip)
    db.commit()
    return []
