"""Relatórios: central de indicadores com filtros, drill-down e exportação (CSV, Excel, PDF)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app import audit
from app.auth import exigir, ip_cliente, verificar_csrf
from app.database import get_db
from app.models import DocumentoCompra, Perfil, Restaurante, Usuario
from app.relatorios import exportar, parametros, secoes
from app.relatorios.dados import documentos_por_chave
from app.relatorios.filtros import PERIODOS, Filtro, ler_filtro
from app.routers.web import TODOS, avisar, redirect, render
from app.services import consultas

router = APIRouter(include_in_schema=False)
POR_PAGINA = 100


def _contexto_filtros(db: Session, usuario: Usuario, filtro: Filtro) -> dict:
    restaurantes = [] if filtro.restaurante_fixo else secoes.restaurantes_filtro(db)
    operadores = [] if usuario.perfil == Perfil.RESTAURANTE else secoes.operadores(db)
    nomes = {}
    if filtro.restaurante_id and filtro.restaurante_id > 0:
        r = db.get(Restaurante, filtro.restaurante_id)
        nomes["restaurante"] = r.nome if r else None
    if filtro.operador_id:
        u = db.get(Usuario, filtro.operador_id)
        nomes["operador"] = u.nome if u else None
    return {"filtro": filtro, "periodos": PERIODOS, "restaurantes": restaurantes, "operadores": operadores,
            "nomes": nomes, "secoes": secoes.secoes_do_usuario(usuario), "abas": secoes.ABAS}


def _secao(usuario: Usuario, valor: str | None) -> str:
    disponiveis = secoes.secoes_do_usuario(usuario)
    return valor if valor in disponiveis else "producao"


@router.get("/relatorios", response_class=HTMLResponse)
def relatorios(request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*TODOS))):
    filtro = ler_filtro(request.query_params, usuario)
    secao = _secao(usuario, request.query_params.get("secao"))
    dados = secoes.calcular(db, usuario, filtro, secao)
    ctx = _contexto_filtros(db, usuario, filtro)
    return render(request, "relatorios.html", usuario, "relatorios", secao=secao, d=dados,
                  aviso=request.session.pop("aviso", None),
                  parametros=parametros.ler(db) if usuario.perfil == Perfil.ADMIN else None,
                  definicoes=parametros.DEFINICOES, chave_tempo_manual=parametros.TEMPO_MANUAL,
                  pode_configurar=usuario.perfil == Perfil.ADMIN, **ctx)


def _conjunto(db: Session, usuario: Usuario, filtro: Filtro, ind: str):
    """'secao.chave' → (secao, Conjunto com docs carregados). None se não existir ou não for permitido."""
    secao, _, chave = (ind or "").partition(".")
    if secao not in secoes.secoes_do_usuario(usuario) or not chave:
        return None, None
    dados = secoes.calcular(db, usuario, filtro, secao)
    conj = dados["conjuntos"].get(chave)
    if conj is None:
        return secao, None
    if conj.docs is None:
        mapa = documentos_por_chave(db, set(conj.chaves or []), filtro)
        conj.docs = sorted((mapa[c] for c in (conj.chaves or []) if c in mapa),
                           key=lambda d: (d.recebido_em, d.id), reverse=True)
    return secao, conj


@router.get("/relatorios/detalhe", response_class=HTMLResponse)
def detalhe(request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*TODOS))):
    filtro = ler_filtro(request.query_params, usuario)
    ind = request.query_params.get("ind", "")
    secao, conj = _conjunto(db, usuario, filtro, ind)
    if conj is None:
        return render(request, "erro.html", usuario, "relatorios",
                      mensagem="Indicador não encontrado ou sem permissão para este detalhamento.")
    try:
        pagina = max(1, int(request.query_params.get("pagina", "1")))
    except ValueError:
        pagina = 1
    total = len(conj.docs)
    docs = conj.docs[(pagina - 1) * POR_PAGINA: pagina * POR_PAGINA]
    paginas = max(1, -(-total // POR_PAGINA))
    return render(request, "relatorio_detalhe.html", usuario, "relatorios", secao=secao, ind=ind, conj=conj,
                  docs=docs, total=total, pagina=pagina, paginas=paginas, mostra_idade=secao == "pendencias",
                  **_contexto_filtros(db, usuario, filtro))


@router.get("/relatorios/historico/{tipo}/{doc_id}", response_class=HTMLResponse)
def historico_documento(tipo: str, doc_id: int, request: Request, db: Session = Depends(get_db),
                        usuario: Usuario = Depends(exigir(*TODOS))):
    filtro = ler_filtro(request.query_params, usuario)
    visivel = False
    if tipo == "nfe":
        visivel = consultas.obter_nota(db, usuario, doc_id) is not None
    elif tipo == "notinha":
        doc = db.get(DocumentoCompra, doc_id)
        visivel = doc is not None and (usuario.perfil != Perfil.RESTAURANTE
                                       or doc.restaurante_id == usuario.restaurante_id)
    if not visivel:
        return render(request, "erro.html", usuario, "relatorios", mensagem="Documento não encontrado.")
    chave = f"{tipo}:{doc_id}"
    doc = documentos_por_chave(db, {chave}, Filtro(filtro.periodo, filtro.de, filtro.ate,
                                                    usuario.restaurante_id if filtro.restaurante_fixo else None))
    linhas, _ = secoes.historico(db, filtro, limite=None, chave=chave)
    return render(request, "relatorio_historico.html", usuario, "relatorios", doc=doc.get(chave), linhas=linhas,
                  filtro=filtro)


@router.get("/relatorios/exportar")
def exportar_relatorio(request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*TODOS))):
    filtro = ler_filtro(request.query_params, usuario)
    formato = request.query_params.get("formato", "xlsx")
    if formato not in exportar.FORMATOS:
        formato = "xlsx"
    ind = request.query_params.get("ind")
    ctx = _contexto_filtros(db, usuario, filtro)
    if ind:
        secao, conj = _conjunto(db, usuario, filtro, ind)
        if conj is None:
            return render(request, "erro.html", usuario, "relatorios", mensagem="Indicador não encontrado.")
        titulo = conj.titulo
        tabs = [exportar.tabela_documentos(conj.titulo, conj.docs, conj.extras)]
        nome_secao = "detalhe"
    else:
        secao = _secao(usuario, request.query_params.get("secao"))
        dados = secoes.calcular(db, usuario, filtro, secao)
        titulo = secoes.SECOES[secao][0]
        tabs = exportar.tabelas(secao, dados)
        nome_secao = secao
    conteudo = exportar.gerar(formato, exportar.cabecalho(filtro, titulo, ctx["nomes"]), tabs)
    audit.registrar(db, "relatorio.exportado", usuario, "relatorio", nome_secao,
                    {"formato": formato, "indicador": ind, "titulo": titulo, **filtro.params()}, ip_cliente(request))
    db.commit()
    tipo, _ = exportar.FORMATOS[formato]
    return Response(conteudo, media_type=tipo, headers={
        "Content-Disposition": f'attachment; filename="{exportar.nome_arquivo(nome_secao, filtro, formato)}"',
        "Cache-Control": "no-store"})


@router.post("/relatorios/parametros", dependencies=[Depends(verificar_csrf)])
async def salvar_parametros(request: Request, db: Session = Depends(get_db),
                            usuario: Usuario = Depends(exigir(Perfil.ADMIN))):
    form = await request.form()
    valores = {k: str(form.get(k, "")) for k in parametros.DEFINICOES if k in form}
    erros = parametros.salvar(db, usuario, valores, ip_cliente(request))
    if erros:
        avisar(request, " ".join(erros), "erro")
    else:
        avisar(request, "Parâmetros dos relatórios salvos.")
    volta = str(form.get("voltar", "")) or "/relatorios?secao=eficiencia"
    if not volta.startswith("/relatorios"):
        volta = "/relatorios"
    return redirect(volta)
