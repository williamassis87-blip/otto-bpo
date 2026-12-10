"""Os seis relatórios. Cada indicador aponta para um conjunto de documentos (drill-down) calculado aqui
mesmo, com o mesmo critério do número exibido: o detalhe sempre bate com o card."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agente.intervencoes import rotulo as rotulo_intervencao
from app.guard.catalogo import titulo as titulo_ocorrencia
from app.models import (
    ArquivoRecebido,
    AuditLog,
    DocumentoCompra,
    Intervencao,
    NotaFiscal,
    Perfil,
    Restaurante,
    ResultadoImportacao,
    Usuario,
    agora,
)
from app.relatorios import parametros
from app.relatorios.dados import (
    ACOES_SO_LEITURA,
    ETAPAS,
    ETAPAS_ABERTAS,
    ORIGEM_LABEL,
    RESPONSAVEL,
    Doc,
    carregar,
)
from app.relatorios.filtros import FUSO, Filtro, dia_local, utc
from app.relatorios.graficos import barras_horizontais, colunas

SECOES = {
    "producao": ("Produção do BPO", "layout-dashboard"),
    "equipe": ("Produtividade da equipe", "users"),
    "pendencias": ("Pendências e gargalos", "hourglass"),
    "divergencias": ("Divergências e auditoria", "shield-alert"),
    "restaurantes": ("Restaurantes e fornecedores", "store"),
    "eficiencia": ("Eficiência e automação", "bot"),
}
ABAS = {"producao": "Produção", "equipe": "Equipe", "pendencias": "Pendências", "divergencias": "Divergências e auditoria",
        "restaurantes": "Restaurantes e fornecedores", "eficiencia": "Eficiência e automação"}
SO_BPO = {"equipe"}  # usuário de restaurante não vê a produtividade interna do BPO

# Ações da auditoria por tipo de trabalho do operador
CONFERENCIA = {"guard.ocorrencia_resolvida", "guard.quarentena_liberada", "guard.liberacao_recusada",
               "guard.nota_bloqueada", "notinha.cabecalho_corrigido", "notinha.itens_corrigidos",
               "notinha.produto_vinculado", "notinha.confirmacao_solicitada", "notinha.devolvida_conferencia",
               "asura.tratado"}
FIM_CONFERENCIA = {"guard.quarentena_liberada": "nota_fiscal", "notinha.confirmacao_solicitada": "documento_compra"}
APROVACAO_BPO = {"notinha.aprovada_bpo"}
CONFIRMACAO_RESTAURANTE = {"notinha.confirmada_restaurante"}
RECUSA = {"notinha.recusada", "notinha.recusada_restaurante", "guard.nota_bloqueada"}
# Importar/enviar não é tratamento (é contado como importação), nem a análise automática que roda na importação
ENVIO = {"notinha.recebida", "importacao.importado", "importacao.duplicado", "importacao.erro"}


def _eh_envio(acao: str, detalhes: str | None) -> bool:
    return acao in ENVIO or (acao == "guard.analise" and '"motivo": "importacao"' in (detalhes or ""))

ACAO_LABEL = {
    "guard.analise": "Análise do BPO Guard",
    "guard.ocorrencia_resolvida": "Ocorrência resolvida",
    "guard.quarentena_liberada": "Liberada da quarentena",
    "guard.liberacao_recusada": "Liberação recusada",
    "guard.nota_bloqueada": "Nota bloqueada",
    "sefaz.consulta": "Consulta à SEFAZ",
    "nota.download_xml": "Download do XML",
    "asura.envio_iniciado": "Envio ao Asura iniciado",
    "asura.lancada": "Lançada no Asura",
    "asura.rejeitada": "Rejeitada pelo Asura",
    "asura.incerto": "Lançamento incerto",
    "asura.falha_antes_do_envio": "Falha antes do envio ao Asura",
    "asura.reconciliado_nao_enviado": "Reconciliado: não enviado",
    "asura.tratado": "Lançamento tratado por pessoa",
    "notinha.recebida": "Notinha enviada",
    "importacao.importado": "XML importado",
    "importacao.duplicado": "XML repetido recusado",
    "importacao.erro": "XML inválido recusado",
    "relatorio.exportado": "Relatório exportado",
    "notinha.processada": "Notinha lida pelo agente",
    "notinha.erro_leitura": "Erro de leitura",
    "notinha.consulta_sefaz": "Consulta fiscal",
    "notinha.cabecalho_corrigido": "Cabeçalho corrigido",
    "notinha.itens_corrigidos": "Itens corrigidos",
    "notinha.produto_vinculado": "Produto vinculado",
    "notinha.confirmacao_solicitada": "Enviada para confirmação do restaurante",
    "notinha.confirmada_restaurante": "Confirmada pelo restaurante",
    "notinha.recusada_restaurante": "Recusada pelo restaurante",
    "notinha.aprovada_bpo": "Aprovada pelo BPO",
    "notinha.recusada": "Recusada pelo BPO",
    "notinha.devolvida_conferencia": "Devolvida para conferência",
    "notinha.liberada_asura": "Liberada para o Asura",
    "parametro.alterado": "Parâmetro alterado",
}


def rotulo_acao(acao: str) -> str:
    return ACAO_LABEL.get(acao, acao)


@dataclass
class Conjunto:
    """Documentos que compõem um número (drill-down). `docs` já carregados ou `chaves` para carregar depois."""
    titulo: str
    docs: list[Doc] | None = None
    chaves: list[str] | None = None
    descricao: str = ""
    extras: list[dict] = field(default_factory=list)  # linhas que não são documentos (ex.: arquivo XML recusado)


def _pct(parte: int, total: int) -> float | None:
    return round(100 * parte / total, 1) if total else None


def _media(valores: list[float]) -> float | None:
    return round(sum(valores) / len(valores), 1) if valores else None


def _horas(a: datetime | None, b: datetime | None) -> float | None:
    if a is None or b is None:
        return None
    segundos = (utc(b) - utc(a)).total_seconds()
    if -2 < segundos < 0:  # a auditoria grava sem frações de segundo: mesma hora, ordem invertida no arredondamento
        segundos = 0
    return segundos / 3600 if segundos >= 0 else None


def _soma(docs: list[Doc]) -> Decimal:
    return sum((d.valor or Decimal("0") for d in docs), Decimal("0"))


def _contagens(docs: list[Doc]) -> dict:
    return {
        "recebidos": len(docs),
        "processados": sum(d.processado for d in docs),
        "aprovados": sum(d.aprovado for d in docs),
        "lancados": sum(d.lancado for d in docs),
        "rejeitados": sum(d.rejeitado for d in docs),
        "pendentes": sum(d.pendente for d in docs),
        "valor": _soma(docs),
    }


# ====================================================================== A. Produção do BPO
def producao(db: Session, filtro: Filtro) -> dict:
    todos = carregar(db, filtro)
    docs = [d for d in todos if not d.duplicado]
    c = _contagens(docs)
    conj = {
        "recebidos": Conjunto("Documentos recebidos", docs, descricao="Entraram no período (duplicados não contam)."),
        "processados": Conjunto("Documentos processados", [d for d in docs if d.processado],
                                "Leitura e análise do agente concluídas."),
        "aprovados": Conjunto("Documentos aprovados", [d for d in docs if d.aprovado],
                              "Passaram pela aprovação do BPO (etapa 2)."),
        "lancados": Conjunto("Documentos lançados no Asura", [d for d in docs if d.lancado],
                             "Entrada confirmada pelo Asura."),
        "rejeitados": Conjunto("Documentos rejeitados", [d for d in docs if d.rejeitado],
                               "NF-e bloqueadas e notinhas recusadas."),
        "pendentes": Conjunto("Documentos pendentes", [d for d in docs if d.pendente],
                              "Recebidos no período e ainda não lançados nem rejeitados."),
    }
    for tipo, rot in (("nfe", "NF-e (XML)"), ("notinha", "Notinhas")):
        conj[f"tipo:{tipo}"] = Conjunto(f"Recebidos · {rot}", [d for d in docs if d.tipo == tipo])

    # evolução diária (por dia de recebimento)
    por_dia: dict[date, list[Doc]] = defaultdict(list)
    for d in docs:
        por_dia[dia_local(d.recebido_em)].append(d)
    pontos, linhas_dia = [], []
    for dia in filtro.dias:
        lista = por_dia.get(dia, [])
        cd = _contagens(lista)
        qs = filtro.qs_dia(dia, ind="producao.recebidos")
        pontos.append({"rotulo": dia.strftime("%d/%m"), "valor": cd["recebidos"], "href": f"/relatorios/detalhe?{qs}",
                       "tip": f"{dia.strftime('%d/%m/%Y')}|{cd['recebidos']} recebido(s)|Processados: {cd['processados']}"
                              f" · Aprovados: {cd['aprovados']}|Lançados: {cd['lancados']} · Rejeitados: {cd['rejeitados']}"})
        if lista:
            linhas_dia.append({"dia": dia, "qs": filtro.qs_dia(dia), **cd})

    # evolução mensal: 12 meses até o fim do período (mesmos filtros de restaurante/operador)
    ini_mes = date(filtro.ate.year, filtro.ate.month, 1)
    for _ in range(11):
        ini_mes = (ini_mes - timedelta(days=1)).replace(day=1)
    inicio_12m = datetime(ini_mes.year, ini_mes.month, 1, tzinfo=FUSO).astimezone(timezone.utc)
    anual = [d for d in carregar(db, filtro, inicio=inicio_12m, fim=filtro.fim) if not d.duplicado]
    por_mes: dict[tuple[int, int], list[Doc]] = defaultdict(list)
    for d in anual:
        dl = dia_local(d.recebido_em)
        por_mes[(dl.year, dl.month)].append(d)
    meses, m = [], ini_mes
    while m <= filtro.ate:
        prox = (m.replace(day=28) + timedelta(days=4)).replace(day=1)
        fim_mes = min(prox - timedelta(days=1), filtro.ate)
        meses.append({"mes": m, "rotulo": f"{m.month:02d}/{m.year}", "qs": filtro.qs_intervalo(m, fim_mes),
                      **_contagens(por_mes.get((m.year, m.month), []))})
        m = prox

    # por restaurante
    por_rest: dict[tuple, list[Doc]] = defaultdict(list)
    for d in docs:
        por_rest[(d.restaurante_id or 0, d.restaurante)].append(d)
    restaurantes = []
    for (rid, nome), lista in sorted(por_rest.items(), key=lambda kv: (-len(kv[1]), kv[0][1])):
        conj[f"rest:{rid}"] = Conjunto(f"Recebidos · {nome}", lista)
        restaurantes.append({"rid": rid, "nome": nome, **_contagens(lista)})
    return {
        "c": c, "conjuntos": conj, "grafico": colunas(pontos), "dias": linhas_dia, "meses": meses,
        "restaurantes": restaurantes,
        "por_tipo": [("nfe", "NF-e (XML)", sum(d.tipo == "nfe" for d in docs)),
                     ("notinha", "Notinhas", sum(d.tipo == "notinha" for d in docs))],
        "duplicados_excluidos": len(todos) - len(docs),
    }


# ====================================================================== B. Produtividade da equipe
def _restaurante_das_entidades(db: Session, nfe: set[int], dc: set[int]) -> dict[str, int | None]:
    mapa: dict[str, int | None] = {}
    lista = list(nfe)
    for i in range(0, len(lista), 900):
        for nid, rid in db.execute(select(NotaFiscal.id, NotaFiscal.restaurante_id).where(NotaFiscal.id.in_(lista[i:i + 900]))):
            mapa[f"nfe:{nid}"] = rid
    lista = list(dc)
    for i in range(0, len(lista), 900):
        for did, rid in db.execute(select(DocumentoCompra.id, DocumentoCompra.restaurante_id)
                                   .where(DocumentoCompra.id.in_(lista[i:i + 900]))):
            mapa[f"notinha:{did}"] = rid
    return mapa


def _chave_entidade(entidade: str | None, eid: str | None) -> str | None:
    if not eid or not eid.isdigit():
        return None
    return {"nota_fiscal": f"nfe:{eid}", "documento_compra": f"notinha:{eid}"}.get(entidade or "")


def acoes_humanas(db: Session, filtro: Filtro) -> list[dict]:
    """Ações de pessoas sobre documentos no período (auditoria), com os filtros de restaurante e operador."""
    q = select(AuditLog.id, AuditLog.criado_em, AuditLog.usuario_id, AuditLog.acao, AuditLog.entidade,
               AuditLog.entidade_id, AuditLog.detalhes).where(
        AuditLog.criado_em >= filtro.inicio, AuditLog.criado_em < filtro.fim, AuditLog.usuario_id.is_not(None),
        AuditLog.entidade.in_(("nota_fiscal", "documento_compra")), AuditLog.acao.not_in(ACOES_SO_LEITURA))
    if filtro.operador_id:
        q = q.where(AuditLog.usuario_id == filtro.operador_id)
    linhas = []
    for r in db.execute(q.order_by(AuditLog.id)):
        chave = _chave_entidade(r.entidade, r.entidade_id)
        if chave:
            linhas.append({"id": r.id, "quando": utc(r.criado_em), "usuario_id": r.usuario_id, "acao": r.acao,
                           "chave": chave, "envio": _eh_envio(r.acao, r.detalhes)})
    if filtro.restaurante_id and linhas:
        nfe = {int(x["chave"][4:]) for x in linhas if x["chave"].startswith("nfe:")}
        dc = {int(x["chave"][8:]) for x in linhas if x["chave"].startswith("notinha:")}
        mapa = _restaurante_das_entidades(db, nfe, dc)
        linhas = [x for x in linhas if mapa.get(x["chave"]) == filtro.restaurante_id]
    return linhas


def equipe(db: Session, filtro: Filtro) -> dict:
    acoes = acoes_humanas(db, filtro)
    usuarios = {u.id: u for u in db.execute(select(Usuario)).scalars()}
    # importações/envios feitos por pessoas no período
    q_nf = select(NotaFiscal.id, NotaFiscal.importado_por_id).where(
        NotaFiscal.importado_em >= filtro.inicio, NotaFiscal.importado_em < filtro.fim,
        NotaFiscal.importado_por_id.is_not(None))
    q_dc = select(DocumentoCompra.id, DocumentoCompra.enviado_por_id).where(
        DocumentoCompra.criado_em >= filtro.inicio, DocumentoCompra.criado_em < filtro.fim,
        DocumentoCompra.enviado_por_id.is_not(None))
    if filtro.restaurante_id:
        q_nf = q_nf.where(NotaFiscal.restaurante_id == filtro.restaurante_id)
        q_dc = q_dc.where(DocumentoCompra.restaurante_id == filtro.restaurante_id)
    if filtro.operador_id:
        q_nf = q_nf.where(NotaFiscal.importado_por_id == filtro.operador_id)
        q_dc = q_dc.where(DocumentoCompra.enviado_por_id == filtro.operador_id)
    importados: dict[int, set[str]] = defaultdict(set)
    for nid, uid in db.execute(q_nf):
        importados[uid].add(f"nfe:{nid}")
    for did, uid in db.execute(q_dc):
        importados[uid].add(f"notinha:{did}")

    # marcos para os tempos de atendimento
    nfe_ids = {int(a["chave"][4:]) for a in acoes if a["chave"].startswith("nfe:")}
    dc_ids = {int(a["chave"][8:]) for a in acoes if a["chave"].startswith("notinha:")}
    analisada = dict(db.execute(select(NotaFiscal.id, NotaFiscal.analisada_em).where(NotaFiscal.id.in_(nfe_ids or {-1}))).all())
    marcos_dc = {r.id: r for r in db.execute(select(DocumentoCompra.id, DocumentoCompra.processado_em,
                                                    DocumentoCompra.confirmado_em)
                                             .where(DocumentoCompra.id.in_(dc_ids or {-1})))}

    por_op: dict[int, dict] = {}
    por_dia_docs: dict[date, set] = defaultdict(set)
    for a in acoes:
        uid = a["usuario_id"]
        o = por_op.setdefault(uid, {"tratados": set(), "conferidos": set(), "aprovacoes": set(), "confirmacoes": set(),
                                    "recusas": set(), "acoes": 0, "t_conf": [], "t_aprov": []})
        if a["envio"]:
            continue
        o["acoes"] += 1
        o["tratados"].add(a["chave"])
        por_dia_docs[dia_local(a["quando"])].add((uid, a["chave"]))
        if a["acao"] in CONFERENCIA:
            o["conferidos"].add(a["chave"])
        if a["acao"] in APROVACAO_BPO:
            o["aprovacoes"].add(a["chave"])
            m = marcos_dc.get(int(a["chave"][8:]))
            h = _horas(m.confirmado_em if m else None, a["quando"])
            if h is not None:
                o["t_aprov"].append(h)
        if a["acao"] in CONFIRMACAO_RESTAURANTE:
            o["confirmacoes"].add(a["chave"])
        if a["acao"] in RECUSA:
            o["recusas"].add(a["chave"])
        if a["acao"] in FIM_CONFERENCIA:
            if a["chave"].startswith("nfe:"):
                inicio = analisada.get(int(a["chave"][4:]))
            else:
                m = marcos_dc.get(int(a["chave"][8:]))
                inicio = m.processado_em if m else None
            h = _horas(inicio, a["quando"])
            if h is not None:
                o["t_conf"].append(h)
    for uid in importados:
        por_op.setdefault(uid, {"tratados": set(), "conferidos": set(), "aprovacoes": set(), "confirmacoes": set(),
                                "recusas": set(), "acoes": 0, "t_conf": [], "t_aprov": []})

    total_tratados = sum(len(o["tratados"]) for o in por_op.values())
    linhas, conj = [], {}
    for uid, o in por_op.items():
        u = usuarios.get(uid)
        nome = u.nome if u else f"Usuário #{uid}"
        linha = {
            "uid": uid, "nome": nome, "email": u.email if u else "", "perfil": u.perfil if u else None,
            "tratados": len(o["tratados"]), "conferidos": len(o["conferidos"]), "aprovacoes": len(o["aprovacoes"]),
            "confirmacoes": len(o["confirmacoes"]), "recusas": len(o["recusas"]), "importados": len(importados.get(uid, ())),
            "acoes": o["acoes"], "t_conferencia_h": _media(o["t_conf"]), "n_conferencia": len(o["t_conf"]),
            "t_aprovacao_h": _media(o["t_aprov"]), "n_aprovacao": len(o["t_aprov"]),
            "participacao": _pct(len(o["tratados"]), total_tratados),
        }
        linhas.append(linha)
        for k, rot, chaves in (("tratados", "tratados", o["tratados"]), ("conferidos", "conferidos", o["conferidos"]),
                               ("aprovacoes", "aprovados pelo BPO", o["aprovacoes"]),
                               ("confirmacoes", "confirmados pelo restaurante", o["confirmacoes"]),
                               ("recusas", "recusados/bloqueados", o["recusas"]),
                               ("importados", "importados/enviados", importados.get(uid, set()))):
            conj[f"op:{uid}:{k}"] = Conjunto(f"Documentos {rot} por {nome}", chaves=sorted(chaves))
    linhas.sort(key=lambda x: (-x["tratados"], -x["importados"], x["nome"]))
    todos_tratados = set().union(*[o["tratados"] for o in por_op.values()]) if por_op else set()
    todos_conf = set().union(*[o["conferidos"] for o in por_op.values()]) if por_op else set()
    conj["tratados"] = Conjunto("Documentos tratados pela equipe", chaves=sorted(todos_tratados))
    conj["conferidos"] = Conjunto("Documentos conferidos pela equipe", chaves=sorted(todos_conf))
    conj["aprovacoes"] = Conjunto("Aprovações do BPO", chaves=sorted(set().union(*[o["aprovacoes"] for o in por_op.values()])
                                                                     if por_op else set()))

    pontos = []
    for dia in filtro.dias:
        qtd = len({c for _, c in por_dia_docs.get(dia, set())})
        pontos.append({"rotulo": dia.strftime("%d/%m"), "valor": qtd,
                       "href": f"/relatorios/detalhe?{filtro.qs_dia(dia, ind='equipe.tratados')}",
                       "tip": f"{dia.strftime('%d/%m/%Y')}|{qtd} documento(s) tratado(s) por pessoas"})
    comparativo = barras_horizontais([{"rotulo": x["nome"], "valor": x["tratados"],
                                       "href": f"/relatorios/detalhe?{filtro.qs(ind=f'equipe.op:{x['uid']}:tratados')}"}
                                      for x in linhas if x["tratados"]])
    t_conf = [h for o in por_op.values() for h in o["t_conf"]]
    t_aprov = [h for o in por_op.values() for h in o["t_aprov"]]
    return {
        "linhas": linhas, "conjuntos": conj, "grafico": colunas(pontos), "comparativo": comparativo,
        "c": {"operadores": sum(1 for x in linhas if x["tratados"] or x["importados"]), "tratados": len(todos_tratados),
              "conferidos": len(todos_conf), "aprovacoes": len(conj["aprovacoes"].chaves),
              "acoes": sum(x["acoes"] for x in linhas), "t_conferencia_h": _media(t_conf),
              "t_aprovacao_h": _media(t_aprov)},
    }


# ====================================================================== C. Pendências e gargalos
def pendencias(db: Session, filtro: Filtro) -> dict:
    docs = carregar(db, filtro, abertos=True)
    prazos = parametros.ler(db)
    momento = agora()
    conj: dict[str, Conjunto] = {}
    etapas, atrasados_todos = [], []
    for etapa in ETAPAS_ABERTAS:
        lista = [d for d in docs if d.etapa == etapa]
        prazo = prazos.get(parametros.PRAZOS[etapa])
        idades = []
        atrasados = []
        for d in lista:
            h = _horas(d.entrou_etapa_em, momento)
            d.idade_h = h  # type: ignore[attr-defined]
            if h is not None:
                idades.append(h)
                if prazo is not None and h > float(prazo):
                    atrasados.append(d)
        lista.sort(key=lambda d: -(getattr(d, "idade_h", 0) or 0))
        atrasados_todos += atrasados
        conj[f"etapa:{etapa}"] = Conjunto(ETAPAS[etapa], lista)
        conj[f"atraso:{etapa}"] = Conjunto(f"{ETAPAS[etapa]} · atrasados", atrasados,
                                           f"Parados há mais de {prazo} h nesta etapa.")
        etapas.append({"etapa": etapa, "rotulo": ETAPAS[etapa], "responsavel": RESPONSAVEL[etapa], "qtd": len(lista),
                       "media_h": _media(idades), "max_h": round(max(idades), 1) if idades else None,
                       "atrasados": len(atrasados), "prazo_h": prazo, "valor": _soma(lista)})
    atrasados_todos.sort(key=lambda d: -(getattr(d, "idade_h", 0) or 0))
    conj["atrasados"] = Conjunto("Documentos atrasados", atrasados_todos, "Acima do prazo configurado da etapa.")
    grupos = {}
    for resp, rot in (("bpo", "Pendências internas do BPO"), ("restaurante", "Pendências do restaurante"),
                      ("agente", "Fila do agente")):
        lista = [d for d in docs if RESPONSAVEL.get(d.etapa) == resp]
        conj[f"grupo:{resp}"] = Conjunto(rot, lista)
        grupos[resp] = {"rotulo": rot, "qtd": len(lista), "atrasados": sum(1 for d in lista if d in atrasados_todos)}
    erros = [d for d in docs if d.etapa == "erro"]
    conj["erros"] = Conjunto("Documentos com erro", erros)
    motivos: dict[str, dict] = {}
    for d in docs:
        for chave, rot in d.motivos:
            m = motivos.setdefault(chave, {"chave": chave, "rotulo": rot, "docs": [],
                                           "responsavel": RESPONSAVEL.get(d.etapa)})
            m["docs"].append(d)
    lista_motivos = sorted(motivos.values(), key=lambda m: (-len(m["docs"]), m["rotulo"]))
    for m in lista_motivos:
        conj[f"motivo:{m['chave']}"] = Conjunto(f"Pendência: {m['rotulo']}", m["docs"])
    return {
        "etapas": etapas, "grupos": grupos, "conjuntos": conj, "atrasados": atrasados_todos[:20],
        "total_atrasados": len(atrasados_todos), "erros": len(erros),
        "motivos": barras_horizontais([{"rotulo": m["rotulo"], "valor": len(m["docs"]), "responsavel": m["responsavel"],
                                        "href": f"/relatorios/detalhe?{filtro.qs(ind='pendencias.motivo:' + m['chave'])}"}
                                       for m in lista_motivos]),
        "total": len(docs), "prazos_configurados": bool(parametros.configurados(db) & set(parametros.PRAZOS.values())),
    }


# ====================================================================== D. Divergências e auditoria
def _arquivos(db: Session, filtro: Filtro, resultado: ResultadoImportacao) -> list[dict]:
    q = select(ArquivoRecebido).where(ArquivoRecebido.criado_em >= filtro.inicio, ArquivoRecebido.criado_em < filtro.fim,
                                      ArquivoRecebido.resultado == resultado)
    if filtro.restaurante_id:
        # arquivo sem nota vinculada (ilegível) não tem restaurante conhecido: fica fora do filtro por restaurante
        q = q.join(NotaFiscal, ArquivoRecebido.nota_id == NotaFiscal.id).where(
            NotaFiscal.restaurante_id == filtro.restaurante_id)
    if filtro.operador_id:
        q = q.where(ArquivoRecebido.usuario_id == filtro.operador_id)
    return [{"nome": a.nome_arquivo, "quando": utc(a.criado_em), "mensagem": a.mensagem, "origem": ORIGEM_LABEL.get(a.origem),
             "nota_id": a.nota_id, "remetente": a.remetente} for a in db.execute(q.order_by(ArquivoRecebido.id.desc())).scalars()]


def historico(db: Session, filtro: Filtro, limite: int | None = 200, chave: str | None = None) -> tuple[list[dict], int]:
    """Histórico de alterações e aprovações (auditoria) com o usuário responsável por cada ação."""
    q = select(AuditLog).where(AuditLog.entidade.in_(("nota_fiscal", "documento_compra")))
    if chave:
        tipo, eid = chave.split(":")
        q = q.where(AuditLog.entidade == ("nota_fiscal" if tipo == "nfe" else "documento_compra"),
                    AuditLog.entidade_id == eid)
    else:
        q = q.where(AuditLog.criado_em >= filtro.inicio, AuditLog.criado_em < filtro.fim)
    if filtro.operador_id and not chave:
        q = q.where(AuditLog.usuario_id == filtro.operador_id)
    registros = db.execute(q.order_by(AuditLog.id.desc())).scalars().all()
    if filtro.restaurante_id and not chave:
        nfe = {int(r.entidade_id) for r in registros if r.entidade == "nota_fiscal" and (r.entidade_id or "").isdigit()}
        dc = {int(r.entidade_id) for r in registros if r.entidade == "documento_compra" and (r.entidade_id or "").isdigit()}
        mapa = _restaurante_das_entidades(db, nfe, dc)
        registros = [r for r in registros if mapa.get(_chave_entidade(r.entidade, r.entidade_id)) == filtro.restaurante_id]
    usuarios = {u.id: u for u in db.execute(select(Usuario)).scalars()}
    total = len(registros)
    if limite:
        registros = registros[:limite]
    linhas = []
    for r in registros:
        u = usuarios.get(r.usuario_id) if r.usuario_id else None
        ch = _chave_entidade(r.entidade, r.entidade_id)
        linhas.append({"id": r.id, "quando": utc(r.criado_em), "acao": r.acao, "acao_label": rotulo_acao(r.acao),
                       "usuario": (u.nome if u else r.usuario_email) if r.usuario_id else "Agente (automático)",
                       "email": r.usuario_email or "", "chave": ch, "ip": r.ip or "", "detalhes": r.detalhes or "",
                       "url": (f"/notas/{r.entidade_id}" if r.entidade == "nota_fiscal" else f"/notinhas/{r.entidade_id}")})
    return linhas, total


def divergencias(db: Session, filtro: Filtro) -> dict:
    docs = carregar(db, filtro)
    dup_xml = _arquivos(db, filtro, ResultadoImportacao.DUPLICADO)
    ilegiveis = _arquivos(db, filtro, ResultadoImportacao.ERRO)
    dup_notinhas = [d for d in docs if d.duplicado]
    reais = [d for d in docs if not d.duplicado]
    conj = {
        "duplicados": Conjunto("Documentos duplicados", dup_notinhas,
                               "XML repetido recusado na importação e notinhas de compras que já haviam entrado.",
                               extras=[{**a, "tipo": "XML repetido"} for a in dup_xml]),
        "possivel_duplicidade": Conjunto("Possíveis duplicidades", [d for d in reais if d.possivel_duplicidade],
                                         "Mesmo fornecedor, valor e data (ou mesmo número) de outro documento."),
        "divergencia_valor": Conjunto("Divergências de valores", [d for d in reais if d.divergencia_valor]),
        "erro_leitura": Conjunto("Problemas de leitura (XML ou OCR)", [d for d in docs if d.erro_leitura],
                                 "Notinhas com falha de leitura e arquivos XML ilegíveis ou inválidos.",
                                 extras=[{**a, "tipo": "XML ilegível"} for a in ilegiveis]),
        "rejeitados": Conjunto("Documentos rejeitados", [d for d in reais if d.rejeitado]),
        "suspeitos": Conjunto("Suspeitos ou bloqueados", [d for d in reais if d.suspeito or d.rejeitado],
                              "Passaram pela quarentena por risco alto/crítico, têm impedimento antifraude ou foram "
                              "bloqueados/recusados."),
    }
    codigos = Counter()
    por_codigo: dict[str, list[Doc]] = defaultdict(list)
    for d in reais:
        for c in d.ocorrencias:
            codigos[c] += 1
            por_codigo[c].append(d)
    ocorr = []
    for c, q in codigos.most_common():
        nome = titulo_ocorrencia(c) if c in _catalogo() else _aviso_label(c)
        conj[f"oc:{c}"] = Conjunto(f"Ocorrência: {nome}", por_codigo[c])
        ocorr.append({"rotulo": nome, "codigo": c, "valor": q,
                      "href": f"/relatorios/detalhe?{filtro.qs(ind='divergencias.oc:' + c)}"})
    hist, total_hist = historico(db, filtro)
    return {
        "conjuntos": conj,
        "c": {"duplicados": len(dup_notinhas) + len(dup_xml), "duplicados_xml": len(dup_xml),
              "duplicados_notinha": len(dup_notinhas), "possivel_duplicidade": len(conj["possivel_duplicidade"].docs),
              "divergencia_valor": len(conj["divergencia_valor"].docs),
              "erro_leitura": len(conj["erro_leitura"].docs) + len(ilegiveis), "ilegiveis_xml": len(ilegiveis),
              "rejeitados": len(conj["rejeitados"].docs), "suspeitos": len(conj["suspeitos"].docs),
              "documentos": len(reais)},
        "ocorrencias": barras_horizontais(ocorr[:15]), "historico": hist, "total_historico": total_hist,
    }


def _catalogo() -> set[str]:
    from app.guard.catalogo import CATALOGO

    return set(CATALOGO)


AVISOS_NOTINHA = {
    "NAO_FISCAL": "Comprovante não fiscal", "TIPO_INDEFINIDO": "Tipo de documento não identificado",
    "CNPJ_DIVERGE_CHAVE": "CNPJ difere da chave de acesso", "DATA_DIVERGE_CHAVE": "Data difere da chave de acesso",
    "CHAVE_INVALIDA": "Chave de acesso inválida", "OUTRO_DESTINATARIO": "Compra em nome de outro CNPJ/CPF",
    "CONSUMIDOR_NAO_IDENTIFICADO": "Consumidor não identificado", "DUPLICADA_CHAVE": "Mesma chave de outra notinha",
    "JA_IMPORTADA_XML": "Compra já importada pelo XML", "POSSIVEL_DUPLICADA": "Possível notinha duplicada",
    "OCR": "Alerta de leitura (OCR)", "OCR_INDISPONIVEL": "Leitura (OCR) indisponível",
}


def _aviso_label(codigo: str) -> str:
    return AVISOS_NOTINHA.get(codigo, codigo.replace("_", " ").capitalize())


# ====================================================================== E. Restaurantes e fornecedores
def restaurantes(db: Session, filtro: Filtro) -> dict:
    docs = [d for d in carregar(db, filtro) if not d.duplicado]
    abertos = carregar(db, filtro, abertos=True)
    conj: dict[str, Conjunto] = {}
    grupos: dict[int, list[Doc]] = defaultdict(list)
    nomes: dict[int, str] = {}
    for d in docs:
        grupos[d.restaurante_id or 0].append(d)
        nomes[d.restaurante_id or 0] = d.restaurante
    pend_rest: dict[int, list[Doc]] = defaultdict(list)
    pend_bpo: dict[int, list[Doc]] = defaultdict(list)
    for d in abertos:
        rid = d.restaurante_id or 0
        nomes.setdefault(rid, d.restaurante)
        (pend_rest if RESPONSAVEL.get(d.etapa) == "restaurante" else pend_bpo)[rid].append(d)
    linhas = []
    for rid in set(grupos) | set(pend_rest) | set(pend_bpo):
        lista = grupos.get(rid, [])
        nome = nomes.get(rid, "—")
        aprov = [_horas(d.recebido_em, d.aprovado_em) for d in lista if d.aprovado_em]
        aprov = [h for h in aprov if h is not None]
        com_div = [d for d in lista if d.divergencia_valor]
        com_oc = [d for d in lista if d.ocorrencias]
        conj[f"rest:{rid}"] = Conjunto(f"Documentos · {nome}", lista)
        conj[f"rest_div:{rid}"] = Conjunto(f"Divergências de valores · {nome}", com_div)
        conj[f"rest_oc:{rid}"] = Conjunto(f"Com ocorrências · {nome}", com_oc)
        conj[f"rest_pend_rest:{rid}"] = Conjunto(f"Pendentes do restaurante · {nome}", pend_rest.get(rid, []))
        conj[f"rest_pend_bpo:{rid}"] = Conjunto(f"Pendentes do BPO · {nome}", pend_bpo.get(rid, []))
        linhas.append({
            "rid": rid, "nome": nome, "documentos": len(lista), "valor": _soma(lista),
            "fornecedores": len({d.fornecedor_doc or d.fornecedor for d in lista}),
            "divergencias": len(com_div), "pct_divergencia": _pct(len(com_div), len(lista)),
            "com_ocorrencia": len(com_oc), "pct_ocorrencia": _pct(len(com_oc), len(lista)),
            "t_aprovacao_h": _media(aprov), "n_aprovacao": len(aprov),
            "pend_restaurante": len(pend_rest.get(rid, [])), "pend_bpo": len(pend_bpo.get(rid, [])),
        })
    linhas.sort(key=lambda x: (-x["documentos"], x["nome"]))
    forn: dict[str, list[Doc]] = defaultdict(list)
    for d in docs:
        forn[d.fornecedor_doc or d.fornecedor].append(d)
    fornecedores = []
    for i, (chave, lista) in enumerate(sorted(forn.items(), key=lambda kv: (-len(kv[1]), kv[1][0].fornecedor))):
        conj[f"forn:{chave}"] = Conjunto(f"Documentos · {lista[0].fornecedor}", lista)
        fornecedores.append({"chave": chave, "nome": lista[0].fornecedor, "documento": lista[0].fornecedor_doc,
                             "documentos": len(lista), "valor": _soma(lista),
                             "restaurantes": len({d.restaurante_id for d in lista}),
                             "divergencias": sum(d.divergencia_valor for d in lista),
                             "com_ocorrencia": sum(bool(d.ocorrencias) for d in lista)})
    ranking_volume = barras_horizontais([{"rotulo": x["nome"], "valor": x["documentos"],
                                          "href": f"/relatorios/detalhe?{filtro.qs(ind=f'restaurantes.rest:{x['rid']}')}"}
                                         for x in linhas[:10] if x["documentos"]])
    ranking_oc = barras_horizontais([{"rotulo": x["nome"], "valor": x["com_ocorrencia"],
                                      "href": f"/relatorios/detalhe?{filtro.qs(ind=f'restaurantes.rest_oc:{x['rid']}')}"}
                                     for x in sorted(linhas, key=lambda x: -x["com_ocorrencia"])[:10]
                                     if x["com_ocorrencia"]])
    return {"linhas": linhas, "fornecedores": fornecedores, "conjuntos": conj, "ranking_volume": ranking_volume,
            "ranking_ocorrencias": ranking_oc,
            "c": {"restaurantes": sum(1 for x in linhas if x["documentos"]), "fornecedores": len(fornecedores),
                  "documentos": len(docs), "valor": _soma(docs)}}


# ====================================================================== F. Eficiência e automação
def eficiencia(db: Session, filtro: Filtro) -> dict:
    docs = [d for d in carregar(db, filtro) if not d.duplicado]
    params = parametros.ler(db)
    processados = [d for d in docs if d.processado]
    sem = [d for d in processados if not d.com_intervencao]
    com = [d for d in docs if d.com_intervencao]
    automaticos = [d for d in docs if d.automatico]
    manuais = [d for d in docs if not d.automatico]
    notinhas = [d for d in docs if d.tipo == "notinha"]
    itens = sum(d.itens_total for d in notinhas)
    lidos = sum(d.itens_lidos_ocr for d in notinhas)
    corrigidos = sum(d.itens_corrigidos for d in notinhas)
    vinc_auto = sum(d.itens_vinculo_automatico for d in notinhas)
    ms = [d.processamento_ms for d in processados if d.processamento_ms]
    ms_nfe = [d.processamento_ms for d in processados if d.processamento_ms and d.tipo == "nfe"]
    ms_dc = [d.processamento_ms for d in processados if d.processamento_ms and d.tipo == "notinha"]
    ciclos = [h for h in (_horas(d.recebido_em, d.lancado_em) for d in docs if d.lancado) if h is not None]
    tempo_manual = params.get(parametros.TEMPO_MANUAL)
    horas_estimadas = (Decimal(len(sem)) * tempo_manual / Decimal(60)).quantize(Decimal("0.1")) if tempo_manual else None

    nfe_ids = {d.id for d in docs if d.tipo == "nfe"}
    dc_ids = {d.id for d in docs if d.tipo == "notinha"}
    interv = Counter()
    if nfe_ids or dc_ids:
        q = select(Intervencao.tipo, func.count()).where(
            (Intervencao.nota_id.in_(nfe_ids or {-1})) | (Intervencao.documento_compra_id.in_(dc_ids or {-1})))
        if filtro.operador_id:
            q = q.where(Intervencao.usuario_id == filtro.operador_id)
        interv.update(dict(db.execute(q.group_by(Intervencao.tipo)).all()))
    conj = {
        "automaticos": Conjunto("Importados automaticamente", automaticos,
                                "Chegaram por canal automático: pasta monitorada, e-mail, WhatsApp ou API."),
        "manuais": Conjunto("Enviados manualmente", manuais, "Upload feito por uma pessoa."),
        "processados": Conjunto("Processados pelo agente", processados),
        "sem_intervencao": Conjunto("Processados sem intervenção humana", sem),
        "com_intervencao": Conjunto("Exigiram intervenção manual", com,
                                    "Alguém tratou exceção ou o documento espera por isso (quarentena, erro de leitura, "
                                    "lançamento rejeitado/incerto). As duas aprovações obrigatórias não contam."),
        "itens_corrigidos": Conjunto("Notinhas com itens corrigidos à mão", [d for d in notinhas if d.itens_corrigidos]),
    }
    canais = Counter(d.origem_label for d in docs)
    return {
        "conjuntos": conj,
        "c": {
            "documentos": len(docs), "automaticos": len(automaticos), "pct_automaticos": _pct(len(automaticos), len(docs)),
            "manuais": len(manuais), "processados": len(processados), "sem_intervencao": len(sem),
            "pct_sem_intervencao": _pct(len(sem), len(processados)), "com_intervencao": len(com),
            "pct_com_intervencao": _pct(len(com), len(docs)),
            "itens": itens, "itens_lidos": lidos, "itens_digitados": itens - lidos,
            "pct_itens_automaticos": _pct(vinc_auto, itens), "itens_vinculo_automatico": vinc_auto,
            "pct_correcoes": _pct(corrigidos, lidos), "itens_corrigidos": corrigidos,
            "tempo_medio_ms": _media(ms), "tempo_medio_ms_nfe": _media(ms_nfe), "tempo_medio_ms_notinha": _media(ms_dc),
            "ciclo_medio_h": _media(ciclos), "lancados": len(ciclos),
            "tempo_manual_min": tempo_manual, "horas_estimadas": horas_estimadas,
            "notinhas": len(notinhas), "nfe": len(docs) - len(notinhas),
        },
        "canais": barras_horizontais([{"rotulo": k, "valor": v, "href": ""} for k, v in canais.most_common()]),
        "intervencoes": barras_horizontais([{"rotulo": rotulo_intervencao(t), "valor": q, "href": ""}
                                            for t, q in interv.most_common()]),
    }


CALCULOS = {"producao": producao, "equipe": equipe, "pendencias": pendencias, "divergencias": divergencias,
            "restaurantes": restaurantes, "eficiencia": eficiencia}


def secoes_do_usuario(usuario: Usuario) -> dict:
    return {k: v for k, v in SECOES.items() if not (k in SO_BPO and usuario.perfil == Perfil.RESTAURANTE)}


def calcular(db: Session, usuario: Usuario, filtro: Filtro, secao: str) -> dict:
    if secao not in secoes_do_usuario(usuario):
        raise PermissionError(secao)
    return CALCULOS[secao](db, filtro)


def operadores(db: Session) -> list[Usuario]:
    """Pessoas que podem aparecer no filtro de operador (equipe do BPO e administração)."""
    return list(db.execute(select(Usuario).where(Usuario.perfil.in_((Perfil.ADMIN, Perfil.BPO)))
                           .order_by(Usuario.nome)).scalars())


def restaurantes_filtro(db: Session) -> list[Restaurante]:
    return list(db.execute(select(Restaurante).order_by(Restaurante.nome_fantasia, Restaurante.razao_social)).scalars())
