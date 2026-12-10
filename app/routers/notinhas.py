"""Telas do OCR Fiscal: IMPORTAR NOTINHA, conferência/correção, aprovações e catálogo de produtos."""
from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.auth import exigir, ip_cliente, usuario_atual, verificar_csrf
from app.config import settings
from app.database import get_db
from app.guard.motor import GuardErro
from app.models import (
    DocumentoCompra,
    DocumentoCompraItem,
    DocumentoCompraPagina,
    OrigemImportacao,
    Perfil,
    ProdutoAsura,
    Restaurante,
    SituacaoProduto,
    StatusDocumentoCompra,
    Usuario,
    VinculoProduto,
)
from app.notinhas import servico
from app.produtos import catalogo
from app.routers.web import GESTAO, LEITURA_AMPLA, avisar, redirect, render

router = APIRouter(include_in_schema=False)
FUSO = ZoneInfo("America/Sao_Paulo")
TODOS = (Perfil.ADMIN, Perfil.BPO, Perfil.AUDITOR, Perfil.RESTAURANTE)


def _escopo(stmt, usuario: Usuario):
    if usuario.perfil == Perfil.RESTAURANTE:
        return stmt.where(DocumentoCompra.restaurante_id == (usuario.restaurante_id or -1))
    return stmt


def _obter(db: Session, usuario: Usuario, doc_id: int) -> DocumentoCompra | None:
    return db.execute(_escopo(select(DocumentoCompra).where(DocumentoCompra.id == doc_id), usuario).options(
        selectinload(DocumentoCompra.paginas), selectinload(DocumentoCompra.itens).selectinload(DocumentoCompraItem.produto),
        selectinload(DocumentoCompra.restaurante), selectinload(DocumentoCompra.lancamento),
    )).scalar_one_or_none()


def _dec(valor: str | None, padrao: str | None = "0") -> Decimal | None:
    texto = (valor or "").strip().replace("R$", "").replace(" ", "")
    if not texto:
        return Decimal(padrao) if padrao is not None else None
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    try:
        return Decimal(texto)
    except InvalidOperation as exc:
        raise GuardErro(f"Valor inválido: {valor}") from exc


# ------------------------------------------------------------------ lista + upload
@router.get("/notinhas", response_class=HTMLResponse)
def lista(request: Request, status: str | None = None, restaurante_id: int | None = None, pagina: int = 1,
          db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*TODOS))):
    stmt = _escopo(select(DocumentoCompra), usuario)
    if status:
        try:
            stmt = stmt.where(DocumentoCompra.status == StatusDocumentoCompra(status))
        except ValueError:
            pass
    if restaurante_id:
        stmt = stmt.where(DocumentoCompra.restaurante_id == restaurante_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar()
    docs = db.execute(stmt.options(selectinload(DocumentoCompra.restaurante), selectinload(DocumentoCompra.itens))
                      .order_by(DocumentoCompra.id.desc()).offset((max(pagina, 1) - 1) * 50).limit(50)).scalars().all()
    contagem = dict(db.execute(_escopo(select(DocumentoCompra.status, func.count()).group_by(DocumentoCompra.status),
                                       usuario)).all())
    rest_q = select(Restaurante).where(Restaurante.ativo.is_(True)).order_by(Restaurante.razao_social)
    if usuario.perfil == Perfil.RESTAURANTE:
        rest_q = rest_q.where(Restaurante.id == usuario.restaurante_id)
    return render(request, "notinhas.html", usuario, "notinhas", docs=docs, total=total, pagina=pagina,
                  paginas=max(1, math.ceil(total / 50)), status=status or "", contagem=contagem,
                  restaurantes=db.execute(rest_q).scalars().all(), aviso=request.session.pop("aviso", None),
                  StatusDocumentoCompra=StatusDocumentoCompra, max_arquivos=settings.ocr_max_arquivos,
                  pode_enviar=usuario.perfil != Perfil.AUDITOR)


@router.get("/notinhas/enviar", response_class=HTMLResponse)
def tela_enviar(request: Request, aba: str | None = None, db: Session = Depends(get_db),
                usuario: Usuario = Depends(exigir(Perfil.ADMIN, Perfil.BPO, Perfil.RESTAURANTE))):
    """Importar documentos para o restaurante (foto/PDF). BPO usa a mesma tela em /importar."""
    from app.routers.web import tela_importar

    if usuario.perfil != Perfil.RESTAURANTE:
        return redirect(f"/importar?aba={aba if aba in ('foto', 'pdf') else 'foto'}")
    return tela_importar(request, db, usuario, aba or "foto")


@router.post("/notinhas", dependencies=[Depends(verificar_csrf)])
async def enviar(request: Request, restaurante_id: int = Form(...), modo: str = Form("mesma"),
                 arquivos: list[UploadFile] = File(...), db: Session = Depends(get_db),
                 usuario: Usuario = Depends(exigir(Perfil.ADMIN, Perfil.BPO, Perfil.RESTAURANTE))):
    rest = db.get(Restaurante, restaurante_id)
    if not rest or not rest.ativo:
        avisar(request, "Restaurante inválido.", "erro")
        return redirect("/notinhas")
    recebidos = [(a.filename or "foto", await a.read(settings.ocr_max_bytes + 1)) for a in arquivos if a.filename]
    grupos = [recebidos] if modo == "mesma" else [[r] for r in recebidos]
    criados, erros = [], []
    for grupo in grupos:
        try:
            doc = servico.receber(db, rest, grupo, usuario, OrigemImportacao.UPLOAD, ip=ip_cliente(request))
            db.commit()
            criados.append(doc)
        except servico.NotinhaDuplicada as exc:
            db.rollback()
            erros.append(str(exc))
        except GuardErro as exc:
            db.rollback()
            erros.append(str(exc))
    if erros:
        avisar(request, " | ".join(erros), "erro")
    if len(criados) == 1 and not erros:
        return redirect(f"/notinhas/{criados[0].id}")
    if criados and not erros:
        avisar(request, f"{len(criados)} notinha(s) recebida(s) e lida(s).")
    return redirect("/notinhas")


# ------------------------------------------------------------------ detalhe
@router.get("/notinhas/{doc_id}", response_class=HTMLResponse)
def detalhe(doc_id: int, request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*TODOS))):
    doc = _obter(db, usuario, doc_id)
    if not doc:
        return render(request, "erro.html", usuario, mensagem="Notinha não encontrada.")
    import json

    sugestoes = {i.id: json.loads(i.sugestoes) if i.sugestoes else [] for i in doc.itens}
    pendentes_produto = db.execute(select(ProdutoAsura).where(ProdutoAsura.situacao.in_(
        (SituacaoProduto.PENDENTE_APROVACAO, SituacaoProduto.APROVADO_SEM_CODIGO)))).scalars().all()
    return render(
        request, "notinha.html", usuario, "notinhas", doc=doc, aviso=request.session.pop("aviso", None),
        avisos=servico.avisos(doc), divergencias=servico.divergencias(doc), sugestoes=sugestoes,
        aceites=servico.aceites_exigidos(doc), impedimentos=servico.impedimentos_aprovacao(doc),
        pode_conferir=usuario.perfil in GESTAO, editavel=doc.status in servico.EDITAVEIS,
        pode_confirmar=(usuario.perfil == Perfil.RESTAURANTE and usuario.restaurante_id == doc.restaurante_id
                        and doc.status == StatusDocumentoCompra.AGUARDANDO_RESTAURANTE),
        produtos_pendentes=pendentes_produto,
        data_valor=servico.utc(doc.data_emissao).astimezone(FUSO).strftime("%Y-%m-%dT%H:%M") if doc.data_emissao else "",
    )


@router.get("/notinhas/{doc_id}/paginas/{pid}")
def imagem_pagina(doc_id: int, pid: int, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*TODOS))):
    from app.ocr.imagem import miniatura_png

    doc = _obter(db, usuario, doc_id)
    pagina = db.get(DocumentoCompraPagina, pid)
    if not doc or not pagina or pagina.documento_id != doc.id:
        return Response("Não encontrada.", status_code=404)
    if pagina.mime == "application/pdf":
        return Response(miniatura_png(pagina.conteudo), media_type="image/png")
    return Response(pagina.conteudo, media_type=pagina.mime, headers={"Cache-Control": "private, max-age=3600"})


def _acao(request: Request, doc_id: int, fn) -> Response:
    try:
        msg = fn()
        avisar(request, msg or "Feito.")
    except GuardErro as exc:
        avisar(request, str(exc), "erro")
    return redirect(f"/notinhas/{doc_id}")


@router.post("/notinhas/{doc_id}/cabecalho", dependencies=[Depends(verificar_csrf)])
def cabecalho(doc_id: int, request: Request, estabelecimento: str = Form(""), cnpj_emitente: str = Form(""),
              data_emissao: str = Form(""), numero: str = Form(""), chave_acesso: str = Form(""),
              valor_bruto: str = Form(""), valor_desconto: str = Form(""), valor_acrescimo: str = Form(""),
              valor_total: str = Form(""), consumidor_documento: str = Form(""),
              db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*GESTAO))):
    doc = _obter(db, usuario, doc_id)
    if not doc:
        return render(request, "erro.html", usuario, mensagem="Notinha não encontrada.")

    def fazer():
        try:
            data = datetime.fromisoformat(data_emissao).replace(tzinfo=FUSO) if data_emissao else None
        except ValueError as exc:
            raise GuardErro("Data inválida.") from exc
        campos = {
            "estabelecimento": estabelecimento.strip()[:200] or None,
            "cnpj_emitente": "".join(c for c in cnpj_emitente if c.isdigit())[:14] or None,
            "data_emissao": data, "numero": numero.strip()[:20] or None,
            "chave_acesso": "".join(c for c in chave_acesso if c.isdigit())[:44] or None,
            "valor_bruto": _dec(valor_bruto, None), "valor_desconto": _dec(valor_desconto),
            "valor_acrescimo": _dec(valor_acrescimo), "valor_total": _dec(valor_total, None),
            "consumidor_documento": "".join(c for c in consumidor_documento if c.isdigit())[:14] or None,
        }
        if doc.data_emissao and data and servico.utc(doc.data_emissao).astimezone(FUSO).replace(second=0) == data:
            campos["data_emissao"] = doc.data_emissao  # mesma data (só sem segundos no formulário)
        alterados = servico.corrigir_cabecalho(db, doc, usuario, campos, ip_cliente(request))
        db.commit()
        return f"Cabeçalho atualizado ({', '.join(alterados)})." if alterados else "Nada mudou."

    return _acao(request, doc_id, fazer)


@router.post("/notinhas/{doc_id}/itens", dependencies=[Depends(verificar_csrf)])
async def itens(doc_id: int, request: Request, db: Session = Depends(get_db),
                usuario: Usuario = Depends(exigir(*GESTAO))):
    form = await request.form()
    doc = _obter(db, usuario, doc_id)
    if not doc:
        return render(request, "erro.html", usuario, mensagem="Notinha não encontrada.")

    def fazer():
        editados = []
        chaves = [str(i.id) for i in doc.itens] + ["novo"]
        for k in chaves:
            desc = (form.get(f"descricao_{k}") or "").strip()
            if k == "novo" and not desc:
                continue
            editados.append(servico.ItemEditado(
                item_id=None if k == "novo" else int(k), descricao=desc,
                quantidade=_dec(form.get(f"quantidade_{k}"), "1"), unidade=(form.get(f"unidade_{k}") or "UN"),
                valor_unitario=_dec(form.get(f"valor_unitario_{k}")), valor_desconto=_dec(form.get(f"valor_desconto_{k}")),
                valor_total=_dec(form.get(f"valor_total_{k}")), remover=form.get(f"remover_{k}") == "1",
            ))
        n = servico.salvar_itens(db, doc, usuario, editados, ip_cliente(request))
        db.commit()
        return f"{n} item(ns) corrigido(s)." if n else "Nada mudou."

    return _acao(request, doc_id, fazer)


@router.post("/notinhas/{doc_id}/itens/{item_id}/vincular", dependencies=[Depends(verificar_csrf)])
def vincular(doc_id: int, item_id: int, request: Request, produto_id: str = Form(""), codigo: str = Form(""),
             fator: str = Form("1"), memorizar: str = Form("1"), db: Session = Depends(get_db),
             usuario: Usuario = Depends(exigir(*GESTAO))):
    doc = _obter(db, usuario, doc_id)
    item = db.get(DocumentoCompraItem, item_id)
    if not doc or not item or item.documento_id != doc.id:
        return render(request, "erro.html", usuario, mensagem="Item não encontrado.")

    def fazer():
        produto = None
        if codigo.strip():
            produto = db.execute(select(ProdutoAsura).where(ProdutoAsura.codigo == codigo.strip())).scalar_one_or_none()
            if not produto:
                raise GuardErro(f"Código {codigo.strip()} não está no catálogo do Asura importado.")
        elif produto_id.isdigit():
            produto = db.get(ProdutoAsura, int(produto_id))
        if not produto:
            raise GuardErro("Escolha um produto sugerido ou informe o código do Asura.")
        servico.vincular_item(db, item, produto, usuario, _dec(fator, "1"), memorizar == "1", ip_cliente(request))
        db.commit()
        return f"Item {item.ordem} vinculado a {produto.descricao}" + (" (memorizado)." if memorizar == "1" else ".")

    return _acao(request, doc_id, fazer)


@router.post("/notinhas/{doc_id}/itens/{item_id}/produto-novo", dependencies=[Depends(verificar_csrf)])
def produto_novo(doc_id: int, item_id: int, request: Request, descricao: str = Form(""), unidade: str = Form("UN"),
                 db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*GESTAO))):
    doc = _obter(db, usuario, doc_id)
    item = db.get(DocumentoCompraItem, item_id)
    if not doc or not item or item.documento_id != doc.id:
        return render(request, "erro.html", usuario, mensagem="Item não encontrado.")

    def fazer():
        p = catalogo.solicitar_produto(db, descricao or item.descricao, unidade or item.unidade, usuario, item.ean,
                                       observacao=f"Solicitado a partir da notinha #{doc.id}, item {item.ordem}.")
        db.commit()
        return f"Cadastro de '{p.descricao}' solicitado. Outra pessoa do BPO precisa aprovar em Produtos."

    return _acao(request, doc_id, fazer)


@router.post("/notinhas/{doc_id}/reprocessar", dependencies=[Depends(verificar_csrf)])
def reprocessar(doc_id: int, request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*GESTAO))):
    doc = _obter(db, usuario, doc_id)

    def fazer():
        servico.processar(db, doc)
        db.commit()
        return f"Notinha lida novamente: {len(doc.itens)} item(ns)."

    return _acao(request, doc_id, fazer) if doc else render(request, "erro.html", usuario, mensagem="Não encontrada.")


@router.post("/notinhas/{doc_id}/solicitar-confirmacao", dependencies=[Depends(verificar_csrf)])
def solicitar(doc_id: int, request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*GESTAO))):
    doc = _obter(db, usuario, doc_id)

    def fazer():
        servico.solicitar_confirmacao(db, doc, usuario, ip_cliente(request))
        db.commit()
        return "Enviada ao restaurante para confirmação."

    return _acao(request, doc_id, fazer) if doc else render(request, "erro.html", usuario, mensagem="Não encontrada.")


@router.post("/notinhas/{doc_id}/confirmar", dependencies=[Depends(verificar_csrf)])
def confirmar(doc_id: int, request: Request, reconhece: str = Form(""), recebeu: str = Form(""),
              observacao: str = Form(""), db: Session = Depends(get_db),
              usuario: Usuario = Depends(exigir(Perfil.RESTAURANTE))):
    doc = _obter(db, usuario, doc_id)

    def fazer():
        servico.confirmar_restaurante(db, doc, usuario, reconhece == "sim", recebeu == "sim", observacao,
                                      ip_cliente(request))
        db.commit()
        return ("Compra confirmada. Agora o BPO confere e aprova." if doc.status == StatusDocumentoCompra.AGUARDANDO_BPO
                else "Compra recusada.")

    return _acao(request, doc_id, fazer) if doc else render(request, "erro.html", usuario, mensagem="Não encontrada.")


@router.post("/notinhas/{doc_id}/aprovar", dependencies=[Depends(verificar_csrf)])
async def aprovar(doc_id: int, request: Request, db: Session = Depends(get_db),
                  usuario: Usuario = Depends(exigir(*GESTAO))):
    form = await request.form()
    doc = _obter(db, usuario, doc_id)

    def fazer():
        servico.aprovar_bpo(db, doc, usuario, form.get("observacao"), set(form.getlist("aceite")), ip_cliente(request))
        db.commit()
        return "Aprovada pelo BPO. Libere o lançamento no Asura."

    return _acao(request, doc_id, fazer) if doc else render(request, "erro.html", usuario, mensagem="Não encontrada.")


@router.post("/notinhas/{doc_id}/liberar", dependencies=[Depends(verificar_csrf)])
def liberar(doc_id: int, request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*GESTAO))):
    doc = _obter(db, usuario, doc_id)

    def fazer():
        servico.liberar_lancamento(db, doc, usuario, ip_cliente(request))
        db.commit()
        return "Liberada: o agente fará a entrada no Asura assim que o conector estiver configurado."

    return _acao(request, doc_id, fazer) if doc else render(request, "erro.html", usuario, mensagem="Não encontrada.")


@router.post("/notinhas/{doc_id}/recusar", dependencies=[Depends(verificar_csrf)])
def recusar(doc_id: int, request: Request, motivo: str = Form(""), db: Session = Depends(get_db),
            usuario: Usuario = Depends(exigir(*GESTAO))):
    doc = _obter(db, usuario, doc_id)

    def fazer():
        servico.recusar(db, doc, usuario, motivo, ip_cliente(request))
        db.commit()
        return "Notinha recusada."

    return _acao(request, doc_id, fazer) if doc else render(request, "erro.html", usuario, mensagem="Não encontrada.")


@router.post("/notinhas/{doc_id}/devolver", dependencies=[Depends(verificar_csrf)])
def devolver(doc_id: int, request: Request, motivo: str = Form(""), db: Session = Depends(get_db),
             usuario: Usuario = Depends(exigir(*GESTAO))):
    doc = _obter(db, usuario, doc_id)

    def fazer():
        servico.devolver_para_conferencia(db, doc, usuario, motivo, ip_cliente(request))
        db.commit()
        return "Devolvida para conferência. As aprovações terão de ser refeitas."

    return _acao(request, doc_id, fazer) if doc else render(request, "erro.html", usuario, mensagem="Não encontrada.")


# ------------------------------------------------------------------ aprovações
@router.get("/aprovacoes", response_class=HTMLResponse)
def aprovacoes(request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*TODOS))):
    """Uma fila por etapa de aprovação, com a ação que cabe a quem está olhando."""
    from app.models import NotaFiscal, StatusNota
    from app.services.consultas import escopo

    def docs(*status):
        return db.execute(_escopo(select(DocumentoCompra).where(DocumentoCompra.status.in_(status)), usuario)
                          .options(selectinload(DocumentoCompra.restaurante), selectinload(DocumentoCompra.itens),
                                   selectinload(DocumentoCompra.confirmado_por))
                          .order_by(DocumentoCompra.criado_em)).scalars().all()

    notas = dict(db.execute(escopo(select(NotaFiscal.status, func.count()).where(NotaFiscal.status.in_(
        (StatusNota.AGUARDANDO_RESTAURANTE, StatusNota.AGUARDANDO_BPO, StatusNota.APROVADA)))
        .group_by(NotaFiscal.status), usuario)).all())
    return render(request, "aprovacoes.html", usuario, "aprovacoes",
                  restaurante=docs(StatusDocumentoCompra.AGUARDANDO_RESTAURANTE),
                  bpo=docs(StatusDocumentoCompra.AGUARDANDO_BPO), liberar=docs(StatusDocumentoCompra.APROVADO),
                  liberadas=docs(StatusDocumentoCompra.LIBERADO), notas=notas, StatusNota=StatusNota,
                  eh_restaurante=usuario.perfil == Perfil.RESTAURANTE, pode_conferir=usuario.perfil in GESTAO)


# ------------------------------------------------------------------ produtos (catálogo e aprovações)
@router.get("/produtos", response_class=HTMLResponse)
def produtos(request: Request, q: str | None = None, db: Session = Depends(get_db),
             usuario: Usuario = Depends(exigir(*LEITURA_AMPLA))):
    stmt = select(ProdutoAsura).where(ProdutoAsura.situacao == SituacaoProduto.ATIVO)
    if q:
        termo = f"%{q.strip().upper()}%"
        stmt = stmt.where(or_(ProdutoAsura.descricao.ilike(termo), ProdutoAsura.codigo.ilike(termo),
                              ProdutoAsura.ean == q.strip()))
    ativos = db.execute(stmt.order_by(ProdutoAsura.descricao).limit(200)).scalars().all()
    total = db.execute(select(func.count()).select_from(ProdutoAsura).where(
        ProdutoAsura.situacao == SituacaoProduto.ATIVO)).scalar()
    pendentes = db.execute(select(ProdutoAsura).where(ProdutoAsura.situacao.in_(
        (SituacaoProduto.PENDENTE_APROVACAO, SituacaoProduto.APROVADO_SEM_CODIGO))).order_by(ProdutoAsura.id)).scalars().all()
    vinculos = db.execute(select(VinculoProduto).options(selectinload(VinculoProduto.produto),
                                                         selectinload(VinculoProduto.aprovado_por))
                          .order_by(VinculoProduto.usos.desc()).limit(100)).scalars().all()
    return render(request, "produtos.html", usuario, "produtos", ativos=ativos, total=total, pendentes=pendentes,
                  vinculos=vinculos, q=q or "", aviso=request.session.pop("aviso", None),
                  pode_gerir=usuario.perfil in GESTAO)


@router.post("/produtos/catalogo", dependencies=[Depends(verificar_csrf)])
async def importar_catalogo(request: Request, arquivo: UploadFile = File(...), db: Session = Depends(get_db),
                            usuario: Usuario = Depends(exigir(*GESTAO))):
    conteudo = await arquivo.read(20 * 1024 * 1024 + 1)
    try:
        if len(conteudo) > 20 * 1024 * 1024:
            raise GuardErro("Arquivo maior que 20 MB.")
        r = catalogo.importar_csv(db, conteudo, usuario)
        # produtos novos no catálogo podem resolver itens pendentes das notinhas em conferência
        for doc in db.execute(select(DocumentoCompra).where(
                DocumentoCompra.status == StatusDocumentoCompra.EM_CONFERENCIA)).scalars():
            if servico.vincular_produtos(db, doc, somente_pendentes=True):
                servico.validar(db, doc)
        db.commit()
        avisar(request, f"Catálogo importado: {r.novos} novo(s), {r.atualizados} atualizado(s), {r.ignorados} ignorado(s).")
    except GuardErro as exc:
        db.rollback()
        avisar(request, str(exc), "erro")
    return redirect("/produtos")


@router.post("/produtos/{pid}/decidir", dependencies=[Depends(verificar_csrf)])
def decidir(pid: int, request: Request, decisao: str = Form(...), codigo: str = Form(""), observacao: str = Form(""),
            db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*GESTAO))):
    p = db.get(ProdutoAsura, pid)
    try:
        if not p:
            raise GuardErro("Produto não encontrado.")
        catalogo.decidir_produto(db, p, usuario, decisao == "aprovar", codigo, observacao or None)
        db.commit()
        avisar(request, f"Produto {p.descricao}: {p.situacao.value}.")
    except GuardErro as exc:
        db.rollback()
        avisar(request, str(exc), "erro")
    return redirect("/produtos")
