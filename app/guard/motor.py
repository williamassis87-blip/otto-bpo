"""Motor do BPO Guard: regras plugáveis, classificação de risco e ações de quarentena.

Uma regra é uma função `regra(ctx) -> Iterable[Achado]`, registrada com o
decorador `@regra(nome, codigos)`. `codigos` lista os códigos que ela pode
emitir: é isso que permite ao motor saber, numa reanálise, que uma ocorrência
superável deixou de existir.

Fluxo de status aplicado pelo motor:
- RECEBIDA -> QUARENTENA, se houver ocorrência pendente de nível alto/crítico;
  senão -> AGUARDANDO_RESTAURANTE.
- AGUARDANDO_RESTAURANTE / AGUARDANDO_BPO / APROVADA -> QUARENTENA, se uma
  reanálise encontrar risco alto/crítico (ex.: nota cancelada depois).
- QUARENTENA só sai por ação humana: `liberar_quarentena` ou `bloquear_nota`.
- BLOQUEADA e LANCADA nunca são alteradas pelo motor.

Toda ação grava em `audit_log` na mesma transação; quem chama faz o commit.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy.orm import Session

from app import audit
from app.agente import intervencoes
from app.guard.catalogo import tipo
from app.models import (
    NIVEIS_QUARENTENA,
    ORDEM_RISCO,
    NivelRisco,
    NotaFiscal,
    Ocorrencia,
    Perfil,
    StatusNota,
    Usuario,
    agora,
)
from app.nfe.parser import DadosNFe, XmlInvalido, ler_xml

log = logging.getLogger(__name__)

JUSTIFICATIVA_MINIMA = 15
PERFIS_GUARD = (Perfil.ADMIN, Perfil.BPO)
STATUS_FINAIS = (StatusNota.BLOQUEADA, StatusNota.LANCADA)
STATUS_QUE_VOLTAM_A_QUARENTENA = (
    StatusNota.RECEBIDA, StatusNota.AGUARDANDO_RESTAURANTE, StatusNota.AGUARDANDO_BPO, StatusNota.APROVADA,
)


class GuardErro(Exception):
    """Ação recusada pelo BPO Guard (mensagem pronta para o usuário)."""


@dataclass(frozen=True)
class Achado:
    codigo: str
    descricao: str
    nivel: NivelRisco
    referencia: str | None = None

    @property
    def chave(self) -> tuple[str, str]:
        return self.codigo, self.referencia or ""


@dataclass
class Contexto:
    db: Session
    nota: NotaFiscal
    momento: datetime
    _dados: DadosNFe | None = None

    @property
    def dados(self) -> DadosNFe:
        """Conteúdo completo do XML original (relido do banco se necessário)."""
        if self._dados is None:
            self._dados = ler_xml(self.nota.xml.conteudo, max(len(self.nota.xml.conteudo), 1))
        return self._dados


Regra = Callable[[Contexto], Iterable[Achado]]


@dataclass(frozen=True)
class RegraRegistrada:
    nome: str
    codigos: frozenset[str]
    funcao: Regra


REGRAS: list[RegraRegistrada] = []


def regra(nome: str, codigos: Iterable[str]):
    def decorador(funcao: Regra) -> Regra:
        REGRAS.append(RegraRegistrada(nome, frozenset(codigos), funcao))
        return funcao

    return decorador


@dataclass
class ResultadoAnalise:
    nota_id: int
    status_anterior: StatusNota
    status_novo: StatusNota
    nivel: NivelRisco
    novas: list[Ocorrencia] = field(default_factory=list)
    superadas: list[Ocorrencia] = field(default_factory=list)
    regras_com_falha: list[str] = field(default_factory=list)


def nivel_maximo(niveis: Iterable[NivelRisco]) -> NivelRisco:
    return max(niveis, key=ORDEM_RISCO.index, default=NivelRisco.BAIXO)


def _chave(o: Ocorrencia) -> tuple[str, str]:
    return o.codigo, o.referencia or ""


def adicionar_ocorrencia(db: Session, nota: NotaFiscal, achado: Achado) -> Ocorrencia:
    oc = Ocorrencia(nota=nota, codigo=achado.codigo, referencia=achado.referencia, descricao=achado.descricao,
                    nivel=achado.nivel, resolvida=False, superada=False)
    db.add(oc)
    return oc


def reclassificar(nota: NotaFiscal) -> StatusNota:
    """Recalcula nível de risco (pelas ocorrências pendentes) e status da nota."""
    pendentes = [o for o in nota.ocorrencias if not o.resolvida]
    nota.nivel_risco = nivel_maximo(o.nivel for o in pendentes)
    exige_quarentena = any(o.nivel in NIVEIS_QUARENTENA for o in pendentes) or nota.restaurante_id is None
    if nota.status in STATUS_FINAIS:
        return nota.status
    if exige_quarentena and nota.status in STATUS_QUE_VOLTAM_A_QUARENTENA:
        nota.status = StatusNota.QUARENTENA
        nota.passou_quarentena = True
    elif nota.status == StatusNota.RECEBIDA:
        nota.status = StatusNota.AGUARDANDO_RESTAURANTE
    return nota.status


def analisar(
    db: Session,
    nota: NotaFiscal,
    usuario: Usuario | None = None,
    motivo: str = "reanalise",
    dados: DadosNFe | None = None,
    ip: str | None = None,
) -> ResultadoAnalise:
    """Roda todas as regras sobre a nota, registra ocorrências novas, marca as
    superadas e reclassifica. Não faz commit."""
    from app.guard import regras as _regras  # noqa: F401  (registra as regras)

    momento = agora()
    ctx = Contexto(db=db, nota=nota, momento=momento, _dados=dados)
    status_anterior = nota.status
    db.flush()

    achados: dict[tuple[str, str], Achado] = {}
    codigos_avaliados: set[str] = set()
    falhas: list[str] = []
    for r in REGRAS:
        try:
            # Savepoint por regra: no PostgreSQL um erro de SQL abortaria a transação inteira.
            with db.begin_nested():
                encontrados = list(r.funcao(ctx) or ())
            for a in encontrados:
                achados.setdefault(a.chave, a)
            codigos_avaliados |= r.codigos
        except XmlInvalido as exc:
            falhas.append(r.nome)
            log.warning("Regra %s: XML original ilegível na nota %s: %s", r.nome, nota.id, exc)
        except Exception:  # uma regra com defeito não pode deixar a nota passar sem análise
            falhas.append(r.nome)
            log.exception("Regra %s falhou na nota %s", r.nome, nota.id)
    for nome in falhas:
        a = Achado("REGRA_COM_FALHA", f"A regra '{nome}' não pôde ser executada. Reanalise a nota; se persistir, "
                   "acione o suporte.", NivelRisco.ALTO, referencia=nome)
        achados.setdefault(a.chave, a)
    codigos_avaliados.add("REGRA_COM_FALHA")

    existentes = {_chave(o): o for o in nota.ocorrencias}
    novas = [adicionar_ocorrencia(db, nota, a) for k, a in achados.items() if k not in existentes]

    superadas = []
    for k, o in existentes.items():
        falhou = o.codigo == "REGRA_COM_FALHA" and o.referencia in falhas
        if (not o.resolvida and k not in achados and o.codigo in codigos_avaliados
                and tipo(o.codigo).superavel and not falhou):
            o.resolvida, o.superada, o.resolvida_em = True, True, momento
            o.justificativa = "Condição não encontrada na reanálise do BPO Guard."
            superadas.append(o)

    db.flush()
    db.refresh(nota, ["ocorrencias"])
    status_novo = reclassificar(nota)
    nota.analisada_em = momento
    res = ResultadoAnalise(nota.id, status_anterior, status_novo, nota.nivel_risco, novas, superadas, falhas)
    audit.registrar(
        db, "guard.analise", usuario, "nota_fiscal", nota.id,
        {
            "motivo": motivo,
            "status_anterior": status_anterior.value,
            "status_novo": status_novo.value,
            "nivel": nota.nivel_risco.value,
            "novas": [f"{o.codigo}:{o.nivel.value}" + (f":{o.referencia}" if o.referencia else "") for o in novas],
            "superadas": [o.id for o in superadas],
            "regras_com_falha": falhas,
            "restaurante_id": nota.restaurante_id,
        },
        ip,
    )
    return res


# ------------------------------------------------------------------ ações humanas
def _exigir_perfil(usuario: Usuario) -> None:
    if usuario is None or usuario.perfil not in PERFIS_GUARD:
        raise GuardErro("Somente administrador ou analista BPO pode executar esta ação.")


def _exigir_justificativa(texto: str | None, campo: str = "A justificativa") -> str:
    texto = (texto or "").strip()
    if len(texto) < JUSTIFICATIVA_MINIMA:
        raise GuardErro(f"{campo} é obrigatória e deve ter pelo menos {JUSTIFICATIVA_MINIMA} caracteres.")
    return texto[:4000]


def resolver_ocorrencia(
    db: Session, ocorrencia: Ocorrencia, usuario: Usuario, justificativa: str, ip: str | None = None
) -> Ocorrencia:
    _exigir_perfil(usuario)
    texto = _exigir_justificativa(justificativa)
    nota = ocorrencia.nota
    if nota.status in STATUS_FINAIS:
        raise GuardErro("A nota está bloqueada ou lançada: as ocorrências não podem mais ser alteradas.")
    if ocorrencia.resolvida:
        raise GuardErro("Esta ocorrência já foi resolvida.")
    if tipo(ocorrencia.codigo).so_sistema:
        raise GuardErro(f"A ocorrência {ocorrencia.codigo} não aceita justificativa. {tipo(ocorrencia.codigo).como_resolver}")
    if tipo(ocorrencia.codigo).impeditiva:
        raise GuardErro(f"A ocorrência {ocorrencia.codigo} é impeditiva: não pode ser resolvida por justificativa. "
                        "A nota deve ser bloqueada.")
    ocorrencia.resolvida = True
    ocorrencia.superada = False
    ocorrencia.resolvida_por_id = usuario.id
    ocorrencia.resolvida_em = agora()
    ocorrencia.justificativa = texto
    intervencoes.registrar(db, nota, usuario, intervencoes.RESOLVER_OCORRENCIA, ocorrencia.codigo)
    db.flush()
    nota.nivel_risco = nivel_maximo(o.nivel for o in nota.ocorrencias if not o.resolvida)
    audit.registrar(
        db, "guard.ocorrencia_resolvida", usuario, "ocorrencia", ocorrencia.id,
        {"nota_id": nota.id, "codigo": ocorrencia.codigo, "nivel": ocorrencia.nivel.value,
         "referencia": ocorrencia.referencia, "justificativa": texto},
        ip,
    )
    return ocorrencia


@dataclass
class ResultadoLiberacao:
    liberada: bool
    pendencias: list[Ocorrencia]
    analise: ResultadoAnalise


def liberar_quarentena(db: Session, nota: NotaFiscal, usuario: Usuario, ip: str | None = None) -> ResultadoLiberacao:
    """Reanalisa a nota e, se não restar ocorrência alta/crítica pendente, envia
    para confirmação do restaurante. A reanálise fica gravada mesmo quando a
    liberação é recusada (quem chama deve fazer commit nos dois casos)."""
    _exigir_perfil(usuario)
    if nota.status != StatusNota.QUARENTENA:
        raise GuardErro("A nota não está em quarentena.")
    intervencoes.registrar(db, nota, usuario, intervencoes.LIBERAR_QUARENTENA)
    analise = analisar(db, nota, usuario, motivo="liberacao_quarentena", ip=ip)
    pendencias = [o for o in nota.ocorrencias if not o.resolvida and o.nivel in NIVEIS_QUARENTENA]
    if pendencias or nota.restaurante_id is None:
        audit.registrar(db, "guard.liberacao_recusada", usuario, "nota_fiscal", nota.id,
                        {"pendencias": [o.id for o in pendencias]}, ip)
        return ResultadoLiberacao(False, pendencias, analise)
    nota.status = StatusNota.AGUARDANDO_RESTAURANTE
    nota.quarentena_liberada_por_id = usuario.id
    nota.quarentena_liberada_em = agora()
    audit.registrar(
        db, "guard.quarentena_liberada", usuario, "nota_fiscal", nota.id,
        {"status_novo": nota.status.value, "nivel": nota.nivel_risco.value,
         "ocorrencias_resolvidas": [o.id for o in nota.ocorrencias if o.resolvida]},
        ip,
    )
    return ResultadoLiberacao(True, [], analise)


def bloquear_nota(db: Session, nota: NotaFiscal, usuario: Usuario, motivo: str, ip: str | None = None) -> NotaFiscal:
    _exigir_perfil(usuario)
    texto = _exigir_justificativa(motivo, "O motivo do bloqueio")
    if nota.status in STATUS_FINAIS:
        raise GuardErro("A nota já está bloqueada ou lançada.")
    anterior = nota.status
    nota.status = StatusNota.BLOQUEADA
    nota.bloqueada_por_id = usuario.id
    nota.bloqueada_em = agora()
    nota.motivo_bloqueio = texto
    nota.concluida_em = nota.bloqueada_em
    intervencoes.registrar(db, nota, usuario, intervencoes.BLOQUEAR_NOTA, texto)
    audit.registrar(db, "guard.nota_bloqueada", usuario, "nota_fiscal", nota.id,
                    {"status_anterior": anterior.value, "motivo": texto}, ip)
    return nota
