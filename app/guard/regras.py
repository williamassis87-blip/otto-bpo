"""Regras do BPO Guard.

Cada regra recebe o `Contexto` (nota + XML original) e devolve achados. As
descrições são determinísticas (sem data/hora da análise) e a `referencia`
identifica o achado, para que reanálises não dupliquem ocorrências.
"""
from __future__ import annotations

import json
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.config import settings
from app.guard.motor import Achado, Contexto, regra
from app.models import NivelRisco, NotaFiscal, NotaItem, Restaurante, SituacaoSefaz, StatusNota

CSTAT_AUTORIZADA = {"100", "150"}  # 150 = autorizada fora de prazo
FUSO = ZoneInfo("America/Sao_Paulo")
STATUS_FORA_DO_HISTORICO = (StatusNota.QUARENTENA, StatusNota.BLOQUEADA)


def _utc(valor: datetime | None) -> datetime | None:
    if valor is None:
        return None
    return valor.replace(tzinfo=timezone.utc) if valor.tzinfo is None else valor


def _brl(valor: Decimal) -> str:
    v = Decimal(valor).quantize(Decimal("0.01"))
    inteiro, _, dec = f"{v:,.2f}".partition(".")
    return "R$ " + inteiro.replace(",", ".") + "," + dec


def _num(valor: Decimal, casas: int = 4) -> str:
    txt = f"{Decimal(valor):,.{casas}f}".rstrip("0").rstrip(".")
    inteiro, _, dec = txt.partition(".")
    return inteiro.replace(",", ".") + ("," + dec if dec else "")


def _pct(valor: Decimal) -> str:
    return f"{(valor * 100).quantize(Decimal('1'))}%".replace("-", "−")


# ------------------------------------------------------------------ 1. integridade e estrutura
@regra("integridade", {
    "DESTINATARIO_DESCONHECIDO", "SEM_PROTOCOLO", "PROTOCOLO_NAO_AUTORIZADO", "AMBIENTE_HOMOLOGACAO",
    "EMISSAO_FUTURA", "EMISSAO_ANTIGA", "FINALIDADE_ESPECIAL", "NOTA_DE_ENTRADA", "FORNECEDOR_NAO_HOMOLOGADO",
})
def integridade(ctx: Contexto):
    nota, dados = ctx.nota, ctx.dados

    # CNPJ do destinatário: se o restaurante foi cadastrado depois, vincula agora.
    if nota.restaurante_id is None and nota.destinatario_cnpj:
        rest = ctx.db.execute(
            select(Restaurante).where(Restaurante.cnpj == nota.destinatario_cnpj, Restaurante.ativo.is_(True))
        ).scalar_one_or_none()
        if rest:
            nota.restaurante = rest
            ctx.db.flush()
    if nota.restaurante_id is None:
        motivo = (f"CNPJ destinatário {nota.destinatario_cnpj} não pertence a nenhum restaurante ativo."
                  if nota.destinatario_cnpj else "Nota sem destinatário identificado.")
        yield Achado("DESTINATARIO_DESCONHECIDO", motivo, NivelRisco.CRITICO)

    if dados.ambiente == "2":
        yield Achado("AMBIENTE_HOMOLOGACAO", "XML emitido no ambiente de homologação (tpAmb=2): não tem valor fiscal.",
                     NivelRisco.CRITICO)

    if nota.protocolo_cstat is None:
        if nota.sefaz_situacao != SituacaoSefaz.AUTORIZADA:
            yield Achado("SEM_PROTOCOLO", "XML sem protocolo de autorização (nfeProc). Exige consulta à SEFAZ.",
                         NivelRisco.ALTO)
    elif nota.protocolo_cstat not in CSTAT_AUTORIZADA:
        yield Achado("PROTOCOLO_NAO_AUTORIZADO",
                     f"Protocolo com cStat {nota.protocolo_cstat} (esperado 100 ou 150).", NivelRisco.CRITICO)

    emissao = _utc(nota.data_emissao)
    if emissao:
        if emissao > ctx.momento + timedelta(hours=settings.guard_horas_emissao_futura):
            yield Achado("EMISSAO_FUTURA",
                         f"Data de emissão {emissao.astimezone(FUSO):%d/%m/%Y %H:%M} é posterior à data atual.",
                         NivelRisco.ALTO)
        recebida = _utc(nota.importado_em) or ctx.momento
        dias = (recebida - emissao).days
        if dias > settings.guard_dias_emissao_antiga:
            yield Achado("EMISSAO_ANTIGA",
                         f"Nota emitida {dias} dias antes do recebimento (limite {settings.guard_dias_emissao_antiga}). "
                         "Confirme se não é um XML antigo reaproveitado.", NivelRisco.MEDIO)

    finalidades = {"2": "complementar", "3": "de ajuste", "4": "de devolução"}
    if dados.finalidade in finalidades:
        yield Achado("FINALIDADE_ESPECIAL",
                     f"Nota {finalidades[dados.finalidade]} (finNFe={dados.finalidade}), não é uma compra normal.",
                     NivelRisco.MEDIO)
    if dados.tipo_operacao == "0":
        yield Achado("NOTA_DE_ENTRADA",
                     "Nota de entrada (tpNF=0) emitida pelo fornecedor: costuma ser devolução ou retorno, não compra.",
                     NivelRisco.MEDIO)

    if not nota.fornecedor.homologado:
        yield Achado("FORNECEDOR_NAO_HOMOLOGADO",
                     f"Fornecedor {nota.emitente_razao_social} ({nota.emitente_cnpj}) ainda não homologado pelo BPO.",
                     NivelRisco.MEDIO)


# ------------------------------------------------------------------ 2. chave de acesso
@regra("chave", {"CHAVE_INCONSISTENTE"})
def chave(ctx: Contexto):
    for i, problema in enumerate(ctx.dados.inconsistencias_chave, start=1):
        yield Achado("CHAVE_INCONSISTENTE", problema, NivelRisco.CRITICO, referencia=f"chave:{i}")


# ------------------------------------------------------------------ 3 e 4. situação na SEFAZ / canceladas
@regra("sefaz", {
    "SEFAZ_NAO_VERIFICADA", "NOTA_CANCELADA", "NOTA_DENEGADA", "NOTA_INEXISTENTE_SEFAZ", "OPERACAO_CONTESTADA",
})
def sefaz(ctx: Contexto):
    nota = ctx.nota
    situacao = nota.sefaz_situacao
    detalhe = f" (cStat {nota.sefaz_cstat}: {nota.sefaz_motivo})" if nota.sefaz_cstat else ""
    if situacao in (SituacaoSefaz.NAO_VERIFICADA, SituacaoSefaz.ERRO):
        motivo = ("Consulta à SEFAZ ainda não realizada." if situacao == SituacaoSefaz.NAO_VERIFICADA
                  else "A última consulta à SEFAZ falhou; será repetida.")
        yield Achado("SEFAZ_NAO_VERIFICADA",
                     f"{motivo} Sem a situação oficial a nota não pode ser aprovada pelo BPO.", NivelRisco.MEDIO)
    elif situacao == SituacaoSefaz.CANCELADA:
        yield Achado("NOTA_CANCELADA", f"A SEFAZ informa que a nota foi cancelada{detalhe}.", NivelRisco.CRITICO)
    elif situacao == SituacaoSefaz.DENEGADA:
        yield Achado("NOTA_DENEGADA", f"A SEFAZ informa uso denegado{detalhe}.", NivelRisco.CRITICO)
    elif situacao == SituacaoSefaz.INEXISTENTE:
        yield Achado("NOTA_INEXISTENTE_SEFAZ",
                     f"A chave não consta na base da SEFAZ{detalhe}. XML possivelmente falso.", NivelRisco.CRITICO)

    # Eventos do destinatário na última consulta (Manifestação do Destinatário).
    ultima = nota.consultas_sefaz[0] if nota.consultas_sefaz else None
    if ultima and ultima.eventos:
        for ev in json.loads(ultima.eventos):
            if ev.get("tipo") in ("210220", "210240"):
                yield Achado("OPERACAO_CONTESTADA",
                             f"Evento {ev.get('tipo')} ({ev.get('descricao') or 'manifestação do destinatário'}) "
                             f"registrado na SEFAZ em {ev.get('data') or 'data não informada'}.",
                             NivelRisco.CRITICO, referencia=f"evento:{ev.get('tipo')}:{ev.get('protocolo') or ''}")


# ------------------------------------------------------------------ 5. duplicidade
@regra("duplicidade", {"POSSIVEL_DUPLICIDADE", "POSSIVEL_DUPLICIDADE_VALOR"})
def duplicidade(ctx: Contexto):
    nota = ctx.nota
    mesmas = ctx.db.execute(
        select(NotaFiscal.id, NotaFiscal.chave_acesso).where(
            NotaFiscal.id != nota.id, NotaFiscal.emitente_cnpj == nota.emitente_cnpj,
            NotaFiscal.modelo == nota.modelo, NotaFiscal.serie == nota.serie, NotaFiscal.numero == nota.numero,
        )
    ).all()
    for outra_id, outra_chave in mesmas:
        yield Achado("POSSIVEL_DUPLICIDADE",
                     f"Já existe a nota #{outra_id} do mesmo fornecedor com a mesma série e número, mas outra chave "
                     f"({outra_chave[:12]}…).", NivelRisco.ALTO, referencia=f"nota:{outra_id}")

    emissao = _utc(nota.data_emissao)
    if nota.restaurante_id and emissao:
        candidatas = ctx.db.execute(
            select(NotaFiscal.id, NotaFiscal.numero, NotaFiscal.data_emissao).where(
                NotaFiscal.id != nota.id, NotaFiscal.fornecedor_id == nota.fornecedor_id,
                NotaFiscal.restaurante_id == nota.restaurante_id, NotaFiscal.valor_total == nota.valor_total,
                NotaFiscal.numero != nota.numero,
            )
        ).all()
        dia = emissao.astimezone(FUSO).date()
        for outra_id, outro_numero, outra_emissao in candidatas:
            if outra_emissao and _utc(outra_emissao).astimezone(FUSO).date() == dia:
                yield Achado("POSSIVEL_DUPLICIDADE_VALOR",
                             f"Nota #{outra_id} (nº {outro_numero}) do mesmo fornecedor tem o mesmo valor "
                             f"({_brl(nota.valor_total)}) e foi emitida no mesmo dia.",
                             NivelRisco.MEDIO, referencia=f"nota:{outra_id}")


# ------------------------------------------------------------------ 8. divergência de valores
@regra("valores", {"ITEM_VALOR_DIVERGENTE", "SOMA_ITENS_DIVERGENTE", "TOTAL_COMPONENTE_DIVERGENTE",
                   "TOTAL_NOTA_DIVERGENTE"})
def valores(ctx: Contexto):
    d, tol = ctx.dados, settings.guard_tolerancia

    for it in d.itens:
        calculado = (it.quantidade * it.valor_unitario).quantize(Decimal("0.01"))
        if abs(calculado - it.valor_total) > tol:
            yield Achado("ITEM_VALOR_DIVERGENTE",
                         f"Item {it.numero_item} ({it.descricao}): {_num(it.quantidade)} × {_num(it.valor_unitario, 10)} "
                         f"= {_brl(calculado)}, mas o XML informa {_brl(it.valor_total)}.",
                         NivelRisco.ALTO, referencia=f"item:{it.numero_item}")

    soma = sum((it.valor_total for it in d.itens if it.ind_total), Decimal("0"))
    if abs(soma - d.valor_produtos) > tol:
        yield Achado("SOMA_ITENS_DIVERGENTE",
                     f"Soma dos itens = {_brl(soma)}; total de produtos (vProd) = {_brl(d.valor_produtos)}.",
                     NivelRisco.ALTO)

    componentes = {
        "desconto": ("descontos", sum((i.valor_desconto for i in d.itens), Decimal("0")), d.valor_desconto),
        "frete": ("fretes", sum((i.valor_frete for i in d.itens), Decimal("0")), d.valor_frete),
        "seguro": ("seguros", sum((i.valor_seguro for i in d.itens), Decimal("0")), d.valor_seguro),
        "outros": ("outras despesas", sum((i.valor_outros for i in d.itens), Decimal("0")), d.valor_outros),
    }
    for ref, (nome, soma_itens, total) in componentes.items():
        if abs(soma_itens - total) > tol:
            yield Achado("TOTAL_COMPONENTE_DIVERGENTE",
                         f"Soma dos {nome} dos itens = {_brl(soma_itens)}; total da nota = {_brl(total)}.",
                         NivelRisco.ALTO, referencia=ref)

    # Composição do vNF (MOC 7.0 / NT 2023.004). Notas com serviços (ISSQN) não são
    # o caso de compras de restaurante e não entram nesta fórmula.
    esperado = (d.valor_produtos - d.valor_desconto + d.valor_icms_st + d.valor_fcp_st + d.valor_frete
                + d.valor_seguro + d.valor_outros + d.valor_ii + d.valor_ipi + d.valor_ipi_devol)
    if d.ind_deduz_deson:
        esperado -= d.valor_icms_deson
    if abs(esperado - d.valor_total) > tol:
        yield Achado("TOTAL_NOTA_DIVERGENTE",
                     f"Total da nota (vNF) = {_brl(d.valor_total)}, mas produtos − descontos + ST + FCP-ST + frete + "
                     f"seguro + outras + II + IPI = {_brl(esperado)}. Possível XML alterado.", NivelRisco.ALTO)


# ------------------------------------------------------------------ 9. histórico de compras
@regra("historico", {"PRECO_FORA_DA_FAIXA", "QUANTIDADE_FORA_DO_HISTORICO", "ITEM_NUNCA_COMPRADO"})
def historico(ctx: Contexto):
    """Compara cada item com as compras anteriores do mesmo restaurante ao mesmo
    fornecedor (mesmo código e unidade). Notas em quarentena ou bloqueadas não
    entram no histórico. Só compara com pelo menos GUARD_HISTORICO_MINIMO compras."""
    nota = ctx.nota
    if nota.restaurante_id is None:
        return
    minimo, maximo = settings.guard_historico_minimo, settings.guard_historico_maximo
    anteriores = (
        select(NotaFiscal.id).where(
            NotaFiscal.fornecedor_id == nota.fornecedor_id, NotaFiscal.restaurante_id == nota.restaurante_id,
            NotaFiscal.id < nota.id, NotaFiscal.status.not_in(STATUS_FORA_DO_HISTORICO),
        )
    )
    qtd_notas = len(ctx.db.execute(anteriores).all())
    if qtd_notas == 0:
        return

    codigos = {it.codigo_produto for it in nota.itens}
    linhas = ctx.db.execute(
        select(NotaItem.codigo_produto, NotaItem.unidade, NotaItem.valor_unitario, NotaItem.quantidade)
        .where(NotaItem.nota_id.in_(anteriores), NotaItem.codigo_produto.in_(codigos))
        .order_by(NotaItem.nota_id.desc())
    ).all()
    por_codigo: dict[str, int] = defaultdict(int)
    hist: dict[tuple[str, str], list[tuple[Decimal, Decimal]]] = defaultdict(list)
    for codigo, unidade, vu, qtd in linhas:
        por_codigo[codigo] += 1
        if len(hist[(codigo, unidade)]) < maximo:
            hist[(codigo, unidade)].append((Decimal(vu), Decimal(qtd)))

    for it in nota.itens:
        cod = it.codigo_produto
        if por_codigo[cod] == 0:
            if qtd_notas >= minimo:
                yield Achado("ITEM_NUNCA_COMPRADO",
                             f"{it.descricao} (código {cod}) nunca foi comprado deste fornecedor por este restaurante "
                             f"({qtd_notas} compras anteriores).", NivelRisco.BAIXO, referencia=f"item:{cod}")
            continue
        amostra = hist[(cod, it.unidade)]
        if len(amostra) < minimo:
            continue
        precos = [p for p, _ in amostra]
        qtds = [q for _, q in amostra]

        media_p, desvio_p = statistics.mean(precos), statistics.pstdev(precos)
        vu = Decimal(it.valor_unitario)
        if media_p > 0:
            variacao = (vu - media_p) / media_p
            nivel = None
            if variacao >= settings.guard_preco_alto:
                nivel = NivelRisco.ALTO
            elif variacao >= settings.guard_preco_alerta and (vu - media_p) > 2 * desvio_p:
                nivel = NivelRisco.MEDIO
            elif variacao <= -settings.guard_preco_alto:
                nivel = NivelRisco.MEDIO  # muito abaixo: possível erro de unidade ou de produto
            if nivel:
                yield Achado("PRECO_FORA_DA_FAIXA",
                             f"{it.descricao}: {_brl(vu)}/{it.unidade} está {_pct(variacao)} em relação à média de "
                             f"{_brl(media_p)} nas últimas {len(amostra)} compras.", nivel, referencia=f"preco:{cod}")

        media_q, desvio_q, maximo_q = statistics.mean(qtds), statistics.pstdev(qtds), max(qtds)
        q = Decimal(it.quantidade)
        nivel = None
        if q > maximo_q * settings.guard_quantidade_fator_alto:
            nivel = NivelRisco.ALTO
        elif q > media_q * settings.guard_quantidade_fator and q > media_q + 3 * desvio_q:
            nivel = NivelRisco.MEDIO
        if nivel:
            yield Achado("QUANTIDADE_FORA_DO_HISTORICO",
                         f"{it.descricao}: {_num(q)} {it.unidade}; média de {_num(media_q)} e máximo de {_num(maximo_q)} "
                         f"nas últimas {len(amostra)} compras.", nivel, referencia=f"qtd:{cod}")
