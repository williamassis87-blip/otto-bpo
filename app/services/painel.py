"""Dados do Dashboard executivo (NF-e XML + notinhas), com escopo por perfil.

Destaques: quanto trabalho o agente fez sozinho e o que está esperando uma pessoa.
A geometria dos gráficos é calculada aqui (SVG desenhado no servidor: sem bibliotecas
de terceiros e compatível com a CSP).
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    DocumentoCompra,
    LancamentoAsura,
    NotaFiscal,
    Perfil,
    ProdutoAsura,
    SituacaoProduto,
    StatusDocumentoCompra,
    StatusLancamento,
    StatusNota,
    Usuario,
    agora,
)
from app.services import consultas, metricas

FUSO = ZoneInfo("America/Sao_Paulo")
DIAS_GRAFICO = 14


def _escopo_docs(stmt, usuario: Usuario):
    if usuario.perfil == Perfil.RESTAURANTE:
        return stmt.where(DocumentoCompra.restaurante_id == (usuario.restaurante_id or -1))
    return stmt


def _dia(valor) -> str:
    if valor.tzinfo is None:
        valor = valor.replace(tzinfo=timezone.utc)
    return valor.astimezone(FUSO).date().isoformat()


def _eixo_max(v: int) -> int:
    """Topo do eixo 'redondo' (1, 2, 5 × 10^n) para ticks limpos."""
    if v <= 4:
        return 4
    passo = 1
    while True:
        for m in (1, 2, 5):
            if v <= m * passo * 4:
                return m * passo * 4
        passo *= 10


def grafico_diario(db: Session, usuario: Usuario) -> dict:
    hoje = agora().astimezone(FUSO).date()
    inicio = hoje - timedelta(days=DIAS_GRAFICO - 1)
    desde = agora() - timedelta(days=DIAS_GRAFICO + 1)
    notas = db.execute(consultas.escopo(select(NotaFiscal.importado_em, NotaFiscal.intervencoes_humanas)
                                        .where(NotaFiscal.importado_em >= desde), usuario)).all()
    docs = db.execute(_escopo_docs(select(DocumentoCompra.criado_em, DocumentoCompra.intervencoes_humanas)
                                   .where(DocumentoCompra.criado_em >= desde), usuario)).all()
    xml, notinha, manual = Counter(), Counter(), Counter()
    for quando, interv in notas:
        xml[_dia(quando)] += 1
        manual[_dia(quando)] += bool(interv)
    for quando, interv in docs:
        notinha[_dia(quando)] += 1
        manual[_dia(quando)] += bool(interv)
    dias = [inicio + timedelta(days=i) for i in range(DIAS_GRAFICO)]
    valores = [xml[d.isoformat()] + notinha[d.isoformat()] for d in dias]
    topo = _eixo_max(max(valores) if valores else 0)

    largura, altura, esq, base_y, topo_y = 640, 200, 34, 172, 12
    banda = (largura - esq) / DIAS_GRAFICO
    barra = min(24.0, banda * 0.62)
    barras = []
    for i, (d, v) in enumerate(zip(dias, valores)):
        h = 0 if not v else max(3.0, (base_y - topo_y) * v / topo)
        x = esq + i * banda + (banda - barra) / 2
        y = base_y - h
        r = min(4.0, h / 2, barra / 2)
        # topo arredondado (4px), base reta na linha de base
        caminho = (f"M{x:.1f},{base_y}V{y + r:.1f}Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f}"
                   f"H{x + barra - r:.1f}Q{x + barra:.1f},{y:.1f} {x + barra:.1f},{y + r:.1f}V{base_y}Z") if v else ""
        k = d.isoformat()
        barras.append({
            "x": x, "y": y, "largura": barra, "altura": h, "caminho": caminho, "valor": v,
            "alvo_x": esq + i * banda, "alvo_largura": banda,
            "rotulo": d.strftime("%d/%m"), "mostrar_rotulo": i % 2 == (DIAS_GRAFICO - 1) % 2,
            "tip": f"{d.strftime('%d/%m/%Y')}|{v} documento(s)|XML: {xml[k]} · Notinhas: {notinha[k]}"
                   f"|Com intervenção humana: {manual[k]}",
            "xml": xml[k], "notinhas": notinha[k], "manual": manual[k],
        })
    ticks = [{"valor": t, "y": base_y - (base_y - topo_y) * t / topo} for t in (0, topo // 2, topo)]
    maior = max(range(len(valores)), key=lambda i: valores[i]) if any(valores) else None
    return {"barras": barras, "ticks": ticks, "largura": largura, "altura": altura, "base_y": base_y,
            "esq": esq, "total": sum(valores), "maior": maior, "vazio": not any(valores)}


def montar(db: Session, usuario: Usuario) -> dict:
    d = consultas.dashboard(db, usuario)
    gestao = usuario.perfil in (Perfil.ADMIN, Perfil.BPO, Perfil.AUDITOR)
    n = dict(db.execute(_escopo_docs(select(DocumentoCompra.status, func.count())
                                     .group_by(DocumentoCompra.status), usuario)).all())
    ns = StatusDocumentoCompra
    notinhas_total = sum(n.values())

    estagios = {
        "recebidos": d["xml_recebidos"] + notinhas_total,
        "conferencia": d["quarentena"] + d["pendentes"] + n.get(ns.RECEBIDO, 0) + n.get(ns.EM_CONFERENCIA, 0)
        + n.get(ns.ERRO_LEITURA, 0),
        "aguardando_confirmacao": d["aguardando_restaurante"] + n.get(ns.AGUARDANDO_RESTAURANTE, 0),
        "aguardando_aprovacao": d["aguardando_bpo"] + n.get(ns.AGUARDANDO_BPO, 0),
        "aprovadas": d["aprovadas"] + n.get(ns.APROVADO, 0) + n.get(ns.LIBERADO, 0),
        "lancadas": d["lancadas"] + n.get(ns.LANCADO, 0),
        "bloqueadas": d["bloqueadas"] + n.get(ns.RECUSADO, 0),
    }

    pendencias = []

    def pend(titulo, detalhe, qtd, url, nivel, icone):
        if qtd:
            pendencias.append({"titulo": titulo, "detalhe": detalhe, "qtd": qtd, "url": url, "nivel": nivel,
                               "icone": icone})

    automacao = None
    if gestao:
        m = metricas.calcular(db, "30d")
        lanc = db.execute(select(func.count()).select_from(LancamentoAsura).where(
            LancamentoAsura.status.in_((StatusLancamento.REJEITADO, StatusLancamento.INCERTO)))).scalar()
        produtos_pend = db.execute(select(func.count()).select_from(ProdutoAsura).where(
            ProdutoAsura.situacao == SituacaoProduto.PENDENTE_APROVACAO)).scalar()
        pend("Notas em quarentena", "Exceções do BPO Guard para tratar", d["quarentena"], "/conferencia", "erro",
             "shield-check")
        pend("Lançamentos com problema", "Rejeitados ou incertos no Asura", lanc, "/conferencia", "erro", "circle-x")
        pend("Notinhas para conferir", "Leitura concluída, aguardando conferência",
             n.get(ns.EM_CONFERENCIA, 0) + n.get(ns.ERRO_LEITURA, 0), "/notinhas?status=em_conferencia", "alerta",
             "camera")
        pend("Aguardando sua aprovação", "Restaurante já confirmou; falta o BPO", n.get(ns.AGUARDANDO_BPO, 0),
             "/aprovacoes", "alerta", "badge-check")
        pend("Prontas para liberar ao Asura", "Aprovadas pelo restaurante e pelo BPO", n.get(ns.APROVADO, 0),
             "/aprovacoes", "ok", "arrow-right")
        pend("Produtos novos para aprovar", "Cadastro solicitado, precisa de outra pessoa", produtos_pend,
             "/produtos", "alerta", "package")
        processados = m["notas"] + m["notinhas"]["documentos"]
        sem_interv = m["sem_intervencao"] + round((m["notinhas"]["pct_sem_intervencao"] or 0)
                                                  * m["notinhas"]["documentos"] / 100)
        automacao = {
            "pct": round(100 * sem_interv / processados, 1) if processados else None,
            "processados": processados, "sem_intervencao": sem_interv,
            "notas_por_hora": m["notas_por_hora"], "pico_por_hora": m["pico_por_hora"],
            "tempo_medio_ms": m["tempo_medio_ms"],
            "pct_itens_ocr": m["notinhas"]["pct_itens_sem_correcao"],
            "agente_ativo": m["agente"]["ativo"],
            "minutos_ciclo": m["agente"]["minutos_desde_ultimo_ciclo"],
        }
    else:
        pend("Compras para você confirmar", "Notinhas aguardando a confirmação do restaurante",
             n.get(ns.AGUARDANDO_RESTAURANTE, 0), "/aprovacoes", "alerta", "badge-check")
        pend("Notas aguardando confirmação", "NF-e recebidas para o seu restaurante", d["aguardando_restaurante"],
             "/notas?status=aguardando_restaurante", "alerta", "file-code-2")

    maior_estagio = max(estagios.values()) or 1
    funil = [
        ("Recebidos", estagios["recebidos"], "/notas", False),
        ("Em conferência", estagios["conferencia"], "/conferencia" if gestao else "/notas", False),
        ("Aguardando confirmação", estagios["aguardando_confirmacao"], "/aprovacoes", False),
        ("Aguardando aprovação", estagios["aguardando_aprovacao"], "/aprovacoes", False),
        ("Aprovados", estagios["aprovadas"], "/aprovacoes", False),
        ("Lançados no Asura", estagios["lancadas"], "/notas?status=lancada", False),
        ("Bloqueados", estagios["bloqueadas"], "/notas?status=bloqueada", True),
    ]
    return {
        "d": d, "estagios": estagios, "pendencias": pendencias, "automacao": automacao, "gestao": gestao,
        "funil": [{"rotulo": r, "valor": v, "url": u, "bloqueio": b, "pct": round(100 * v / maior_estagio, 1)}
                  for r, v, u, b in funil],
        "grafico": grafico_diario(db, usuario), "notinhas_total": notinhas_total,
    }
