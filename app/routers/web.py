"""Telas web (renderizadas no servidor)."""
from __future__ import annotations

import math

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app import audit, guard
from app.agente import intervencoes
from app.auth import (
    autenticar,
    exigir,
    ip_cliente,
    token_csrf,
    usuario_atual,
    verificar_csrf,
)
from app.config import settings
from app.database import get_db
from app.models import (
    AuditLog,
    Fornecedor,
    LoteImportacao,
    NotaFiscal,
    Ocorrencia,
    OrigemImportacao,
    Perfil,
    Restaurante,
    Usuario,
)
from app.security import hash_senha
from app.services import consultas, metricas
from app.services.importacao import ArquivoRecusado, importar_lote
from app.web_utils import templates

router = APIRouter(include_in_schema=False)

GESTAO = (Perfil.ADMIN, Perfil.BPO)
LEITURA_AMPLA = (Perfil.ADMIN, Perfil.BPO, Perfil.AUDITOR)

MENU = [
    ("dashboard", "Dashboard", "/", None, None),
    ("importar", "Importar XML", "/importar", GESTAO, None),
    ("fila", "Fila de notas", "/notas", None, None),
    ("conferencia", "Conferência fiscal", "/conferencia", LEITURA_AMPLA, None),
    ("aprovacoes", "Aprovações", "/em-breve/aprovacoes", None, 4),
    ("fornecedores", "Fornecedores", "/fornecedores", LEITURA_AMPLA, None),
    ("produtos", "Produtos", "/em-breve/produtos", LEITURA_AMPLA, 5),
    ("restaurantes", "Restaurantes", "/restaurantes", LEITURA_AMPLA, None),
    ("produtividade", "Produtividade", "/produtividade", LEITURA_AMPLA, None),
    ("relatorios", "Relatórios", "/em-breve/relatorios", LEITURA_AMPLA, 7),
    ("auditoria", "Auditoria", "/auditoria", (Perfil.ADMIN, Perfil.AUDITOR), None),
    ("configuracoes", "Configurações", "/configuracoes", (Perfil.ADMIN,), None),
]
FASES = {
    "aprovacoes": (4, "Confirmação do restaurante e dupla aprovação independente."),
    "produtos": (5, "Cadastro inteligente: relacionamento XML x produto Asura e conversão de unidades."),
    "relatorios": (7, "Relatórios gerenciais e exportações."),
}


def render(request: Request, template: str, usuario: Usuario | None, ativo: str = "", **ctx) -> HTMLResponse:
    menu = [m for m in MENU if usuario and (m[3] is None or usuario.perfil in m[3])]
    return templates.TemplateResponse(
        request, template,
        {"usuario": usuario, "menu": menu, "ativo": ativo, "csrf_token": token_csrf(request), **ctx},
    )


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def avisar(request: Request, mensagem: str, tipo: str = "ok") -> None:
    """Mensagem exibida uma única vez na próxima tela (padrão post/redirect/get)."""
    request.session["aviso"] = [tipo, mensagem]


# ---------------------------------------------------------------- login
@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    if request.session.get("uid"):
        return redirect("/")
    return render(request, "login.html", None)


@router.post("/login", dependencies=[Depends(verificar_csrf)])
def login(request: Request, email: str = Form(...), senha: str = Form(...), db: Session = Depends(get_db)):
    usuario, erro = autenticar(db, request, email, senha)
    if erro:
        return render(request, "login.html", None, erro=erro, email=email)
    return redirect("/")


@router.post("/logout", dependencies=[Depends(verificar_csrf)])
def logout(request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(usuario_atual)):
    audit.registrar(db, "logout", usuario, ip=ip_cliente(request))
    db.commit()
    request.session.clear()
    return redirect("/login")


# ---------------------------------------------------------------- dashboard
@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(usuario_atual)):
    return render(request, "dashboard.html", usuario, "dashboard", d=consultas.dashboard(db, usuario))


# ---------------------------------------------------------------- importação
@router.get("/importar", response_class=HTMLResponse)
def importar_form(request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*GESTAO))):
    lotes = db.execute(
        select(LoteImportacao).options(selectinload(LoteImportacao.usuario))
        .order_by(LoteImportacao.id.desc()).limit(15)
    ).scalars().all()
    return render(request, "importar.html", usuario, "importar", lotes=lotes, max_arquivos=settings.max_files_per_batch)


@router.post("/importar", response_class=HTMLResponse, dependencies=[Depends(verificar_csrf)])
async def importar(
    request: Request,
    arquivos: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir(*GESTAO)),
):
    if len(arquivos) > settings.max_files_per_batch:
        return render(request, "importar.html", usuario, "importar", lotes=[],
                      erro=f"Envie no máximo {settings.max_files_per_batch} arquivos por vez.",
                      max_arquivos=settings.max_files_per_batch)
    recebidos = []
    for arq in arquivos:
        recebidos.append((arq.filename or "sem_nome", await arq.read(settings.max_zip_bytes + 1)))
    try:
        resultado = importar_lote(db, recebidos, OrigemImportacao.UPLOAD, usuario,
                                  descricao=f"Upload de {len(recebidos)} arquivo(s)", ip=ip_cliente(request))
    except ArquivoRecusado as exc:
        db.rollback()
        return render(request, "importar.html", usuario, "importar", lotes=[], erro=str(exc),
                      max_arquivos=settings.max_files_per_batch)
    return render(request, "importar_resultado.html", usuario, "importar", r=resultado)


@router.get("/importacoes/{lote_id}", response_class=HTMLResponse)
def lote_detalhe(lote_id: int, request: Request, db: Session = Depends(get_db),
                 usuario: Usuario = Depends(exigir(*LEITURA_AMPLA))):
    lote = db.execute(
        select(LoteImportacao).where(LoteImportacao.id == lote_id)
        .options(selectinload(LoteImportacao.arquivos), selectinload(LoteImportacao.usuario))
    ).scalar_one_or_none()
    if not lote:
        return render(request, "erro.html", usuario, mensagem="Lote não encontrado.")
    return render(request, "lote.html", usuario, "importar", lote=lote)


# ---------------------------------------------------------------- fila de notas
@router.get("/notas", response_class=HTMLResponse)
def fila(
    request: Request,
    status: str | None = None,
    restaurante_id: int | None = None,
    fornecedor_id: int | None = None,
    q: str | None = None,
    pagina: int = 1,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(usuario_atual),
):
    notas, total = consultas.listar_notas(db, usuario, status, restaurante_id, fornecedor_id, q, pagina)
    filtro_nome = None
    if restaurante_id:
        r = db.get(Restaurante, restaurante_id)
        filtro_nome = f"Restaurante: {r.nome}" if r else None
    if fornecedor_id:
        f = db.get(Fornecedor, fornecedor_id)
        filtro_nome = f"Fornecedor: {f.razao_social}" if f else None
    return render(
        request, "fila.html", usuario, "fila", notas=notas, total=total, pagina=pagina,
        paginas=max(1, math.ceil(total / 50)), status=status or "", q=q or "",
        restaurante_id=restaurante_id, fornecedor_id=fornecedor_id, filtro_nome=filtro_nome,
    )


@router.get("/notas/{nota_id}", response_class=HTMLResponse)
def nota_detalhe(nota_id: int, request: Request, db: Session = Depends(get_db),
                 usuario: Usuario = Depends(usuario_atual)):
    nota = consultas.obter_nota(db, usuario, nota_id)
    if not nota:
        return render(request, "erro.html", usuario, mensagem="Nota não encontrada.")
    return render(request, "nota.html", usuario, "fila", nota=nota, aviso=request.session.pop("aviso", None),
                  pode_conferir=usuario.perfil in GESTAO, sefaz_configurada=settings.sefaz_configurada,
                  justificativa_minima=guard.motor.JUSTIFICATIVA_MINIMA)


@router.get("/notas/{nota_id}/xml")
def nota_xml(nota_id: int, request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(usuario_atual)):
    nota = consultas.obter_nota(db, usuario, nota_id)
    if not nota:
        return Response("Nota não encontrada.", status_code=404)
    audit.registrar(db, "nota.download_xml", usuario, "nota_fiscal", nota.id, ip=ip_cliente(request))
    db.commit()
    return Response(
        nota.xml.conteudo, media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="{nota.chave_acesso}.xml"'},
    )


# ---------------------------------------------------------------- BPO Guard / conferência fiscal
@router.get("/conferencia", response_class=HTMLResponse)
def conferencia(request: Request, nivel: str | None = None, codigo: str | None = None,
                db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*LEITURA_AMPLA))):
    fila_q = consultas.fila_conferencia(db, usuario, nivel, codigo)
    return render(request, "conferencia.html", usuario, "conferencia", **fila_q, nivel=nivel or "",
                  codigo=codigo or "", sefaz_configurada=settings.sefaz_configurada)


def _nota_gestao(db: Session, usuario: Usuario, nota_id: int) -> NotaFiscal | None:
    return consultas.obter_nota(db, usuario, nota_id)


@router.post("/notas/{nota_id}/ocorrencias/{oid}/resolver", dependencies=[Depends(verificar_csrf)])
def resolver_ocorrencia(nota_id: int, oid: int, request: Request, justificativa: str = Form(""),
                        db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*GESTAO))):
    oc = db.get(Ocorrencia, oid)
    if not oc or oc.nota_id != nota_id:
        return render(request, "erro.html", usuario, mensagem="Ocorrência não encontrada.")
    try:
        guard.resolver_ocorrencia(db, oc, usuario, justificativa, ip_cliente(request))
        db.commit()
        avisar(request, f"Ocorrência {oc.codigo} resolvida.")
    except guard.GuardErro as exc:
        db.rollback()
        avisar(request, str(exc), "erro")
    return redirect(f"/notas/{nota_id}#ocorrencias")


@router.post("/notas/{nota_id}/reanalisar", dependencies=[Depends(verificar_csrf)])
def reanalisar(nota_id: int, request: Request, db: Session = Depends(get_db),
               usuario: Usuario = Depends(exigir(*GESTAO))):
    nota = _nota_gestao(db, usuario, nota_id)
    if not nota:
        return render(request, "erro.html", usuario, mensagem="Nota não encontrada.")
    r = guard.analisar(db, nota, usuario, motivo="reanalise_manual", ip=ip_cliente(request))
    intervencoes.registrar(db, nota, usuario, intervencoes.REANALISAR)
    db.commit()
    avisar(request, f"Reanálise concluída: {len(r.novas)} ocorrência(s) nova(s), {len(r.superadas)} superada(s). "
                    f"Status: {nota.status_label}.")
    return redirect(f"/notas/{nota_id}")


@router.post("/notas/{nota_id}/consultar-sefaz", dependencies=[Depends(verificar_csrf)])
def consultar_sefaz(nota_id: int, request: Request, db: Session = Depends(get_db),
                    usuario: Usuario = Depends(exigir(*GESTAO))):
    nota = _nota_gestao(db, usuario, nota_id)
    if not nota:
        return render(request, "erro.html", usuario, mensagem="Nota não encontrada.")
    try:
        guard.consultar_nota(db, nota, usuario=usuario, ip=ip_cliente(request))
        intervencoes.registrar(db, nota, usuario, intervencoes.CONSULTAR_SEFAZ)
        db.commit()
        avisar(request, f"SEFAZ consultada: {nota.sefaz_label}.", "ok" if nota.sefaz_situacao.value == "autorizada"
               else "erro")
    except guard.SefazNaoConfigurada as exc:
        db.rollback()
        avisar(request, str(exc), "erro")
    return redirect(f"/notas/{nota_id}")


@router.post("/notas/{nota_id}/liberar", dependencies=[Depends(verificar_csrf)])
def liberar(nota_id: int, request: Request, db: Session = Depends(get_db),
            usuario: Usuario = Depends(exigir(*GESTAO))):
    nota = _nota_gestao(db, usuario, nota_id)
    if not nota:
        return render(request, "erro.html", usuario, mensagem="Nota não encontrada.")
    try:
        r = guard.liberar_quarentena(db, nota, usuario, ip_cliente(request))
        db.commit()  # grava a reanálise mesmo quando a liberação é recusada
        if r.liberada:
            avisar(request, "Nota liberada da quarentena: aguardando confirmação do restaurante.")
        else:
            motivo = (f"{len(r.pendencias)} ocorrência(s) de risco alto/crítico pendente(s)" if r.pendencias
                      else "restaurante não identificado")
            avisar(request, f"Liberação recusada: {motivo}.", "erro")
    except guard.GuardErro as exc:
        db.rollback()
        avisar(request, str(exc), "erro")
    return redirect(f"/notas/{nota_id}")


@router.post("/notas/{nota_id}/bloquear", dependencies=[Depends(verificar_csrf)])
def bloquear(nota_id: int, request: Request, motivo: str = Form(""), db: Session = Depends(get_db),
             usuario: Usuario = Depends(exigir(*GESTAO))):
    nota = _nota_gestao(db, usuario, nota_id)
    if not nota:
        return render(request, "erro.html", usuario, mensagem="Nota não encontrada.")
    try:
        guard.bloquear_nota(db, nota, usuario, motivo, ip_cliente(request))
        db.commit()
        avisar(request, "Nota bloqueada.")
    except guard.GuardErro as exc:
        db.rollback()
        avisar(request, str(exc), "erro")
    return redirect(f"/notas/{nota_id}")


def _reanalisar_abertas(db: Session, usuario: Usuario, request: Request, filtro, motivo: str) -> int:
    """Reanalisa as notas em aberto afetadas por um cadastro (mesma transação do cadastro)."""
    from app.models import StatusNota

    notas = db.execute(
        select(NotaFiscal).where(filtro, NotaFiscal.status.not_in((StatusNota.BLOQUEADA, StatusNota.LANCADA)))
    ).scalars().all()
    for nota in notas:
        guard.analisar(db, nota, usuario, motivo=motivo, ip=ip_cliente(request))
    return len(notas)


@router.post("/notas/{nota_id}/lancamento", dependencies=[Depends(verificar_csrf)])
def tratar_lancamento(nota_id: int, request: Request, acao: str = Form(""), observacao: str = Form(""),
                      db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*GESTAO))):
    from app.integracoes import asura

    nota = _nota_gestao(db, usuario, nota_id)
    if not nota or not nota.lancamento:
        return render(request, "erro.html", usuario, mensagem="Lançamento não encontrado.")
    try:
        asura.tratar_lancamento(db, nota.lancamento, usuario, acao, observacao)
        db.commit()
        avisar(request, "Lançamento tratado." if acao == "reenviar" else "Nota marcada como lançada no Asura.")
    except guard.GuardErro as exc:
        db.rollback()
        avisar(request, str(exc), "erro")
    return redirect(f"/notas/{nota_id}")


# ---------------------------------------------------------------- produtividade do agente
@router.get("/produtividade", response_class=HTMLResponse)
def produtividade(request: Request, periodo: str = "24h", db: Session = Depends(get_db),
                  usuario: Usuario = Depends(exigir(*LEITURA_AMPLA))):
    if periodo not in metricas.PERIODOS:
        periodo = "24h"
    return render(request, "produtividade.html", usuario, "produtividade", m=metricas.calcular(db, periodo),
                  periodos=list(metricas.PERIODOS))


# ---------------------------------------------------------------- fornecedores
@router.get("/fornecedores", response_class=HTMLResponse)
def fornecedores(request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*LEITURA_AMPLA))):
    linhas = db.execute(
        select(Fornecedor, func.count(NotaFiscal.id), func.coalesce(func.sum(NotaFiscal.valor_total), 0))
        .outerjoin(NotaFiscal).group_by(Fornecedor.id).order_by(Fornecedor.homologado, Fornecedor.razao_social)
    ).all()
    return render(request, "fornecedores.html", usuario, "fornecedores", linhas=linhas)


@router.post("/fornecedores/{fid}/homologar", dependencies=[Depends(verificar_csrf)])
def homologar(fid: int, request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*GESTAO))):
    f = db.get(Fornecedor, fid)
    if f and not f.homologado:
        f.homologado = True
        audit.registrar(db, "fornecedor.homologado", usuario, "fornecedor", f.id,
                        {"cnpj": f.cnpj, "razao_social": f.razao_social}, ip_cliente(request))
        _reanalisar_abertas(db, usuario, request, NotaFiscal.fornecedor_id == f.id, "fornecedor_homologado")
        db.commit()
    return redirect("/fornecedores")


# ---------------------------------------------------------------- restaurantes
@router.get("/restaurantes", response_class=HTMLResponse)
def restaurantes(request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(*LEITURA_AMPLA))):
    linhas = db.execute(
        select(Restaurante, func.count(NotaFiscal.id), func.coalesce(func.sum(NotaFiscal.valor_total), 0))
        .outerjoin(NotaFiscal).group_by(Restaurante.id).order_by(Restaurante.razao_social)
    ).all()
    return render(request, "restaurantes.html", usuario, "restaurantes", linhas=linhas)


@router.post("/restaurantes", dependencies=[Depends(verificar_csrf)])
def criar_restaurante(
    request: Request,
    cnpj: str = Form(...),
    razao_social: str = Form(...),
    nome_fantasia: str = Form(""),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir(Perfil.ADMIN)),
):
    cnpj_limpo = "".join(c for c in cnpj.upper() if c.isalnum())
    erro = None
    if len(cnpj_limpo) != 14:
        erro = "CNPJ deve ter 14 caracteres."
    elif db.execute(select(Restaurante).where(Restaurante.cnpj == cnpj_limpo)).scalar():
        erro = "Já existe restaurante com esse CNPJ."
    if erro:
        linhas = db.execute(
            select(Restaurante, func.count(NotaFiscal.id), func.coalesce(func.sum(NotaFiscal.valor_total), 0))
            .outerjoin(NotaFiscal).group_by(Restaurante.id).order_by(Restaurante.razao_social)
        ).all()
        return render(request, "restaurantes.html", usuario, "restaurantes", linhas=linhas, erro=erro)
    r = Restaurante(cnpj=cnpj_limpo, razao_social=razao_social.strip()[:200], nome_fantasia=nome_fantasia.strip()[:200] or None)
    db.add(r)
    db.flush()
    audit.registrar(db, "restaurante.criado", usuario, "restaurante", r.id, {"cnpj": r.cnpj, "razao_social": r.razao_social},
                    ip_cliente(request))
    _reanalisar_abertas(db, usuario, request, (NotaFiscal.destinatario_cnpj == r.cnpj) & NotaFiscal.restaurante_id.is_(None),
                        "restaurante_cadastrado")
    db.commit()
    return redirect("/restaurantes")


# ---------------------------------------------------------------- auditoria
@router.get("/auditoria", response_class=HTMLResponse)
def auditoria(request: Request, acao: str | None = None, db: Session = Depends(get_db),
              usuario: Usuario = Depends(exigir(Perfil.ADMIN, Perfil.AUDITOR))):
    stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(200)
    if acao:
        stmt = stmt.where(AuditLog.acao.like(f"{acao}%"))
    registros = db.execute(stmt).scalars().all()
    integra, falha_id = audit.verificar_cadeia(db)
    return render(request, "auditoria.html", usuario, "auditoria", registros=registros, integra=integra,
                  falha_id=falha_id, acao=acao or "")


# ---------------------------------------------------------------- configurações (usuários)
def _tela_config(request, db, usuario, **extra):
    usuarios = db.execute(select(Usuario).options(selectinload(Usuario.restaurante)).order_by(Usuario.nome)).scalars().all()
    rest = db.execute(select(Restaurante).where(Restaurante.ativo.is_(True)).order_by(Restaurante.razao_social)).scalars().all()
    return render(request, "configuracoes.html", usuario, "configuracoes", usuarios=usuarios, restaurantes=rest, **extra)


@router.get("/configuracoes", response_class=HTMLResponse)
def configuracoes(request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(Perfil.ADMIN))):
    return _tela_config(request, db, usuario)


@router.post("/configuracoes/usuarios", dependencies=[Depends(verificar_csrf)])
def criar_usuario(
    request: Request,
    nome: str = Form(...),
    email: str = Form(...),
    senha: str = Form(...),
    perfil: str = Form(...),
    restaurante_id: str = Form(""),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir(Perfil.ADMIN)),
):
    email = email.strip().lower()
    try:
        p = Perfil(perfil)
    except ValueError:
        return _tela_config(request, db, usuario, erro="Perfil inválido.")
    rid = int(restaurante_id) if restaurante_id.isdigit() else None
    if p == Perfil.RESTAURANTE and not rid:
        return _tela_config(request, db, usuario, erro="Usuário de restaurante precisa estar vinculado a um restaurante.")
    if db.execute(select(Usuario).where(Usuario.email == email)).scalar():
        return _tela_config(request, db, usuario, erro="E-mail já cadastrado.")
    try:
        senha_hash = hash_senha(senha)
    except ValueError as exc:
        return _tela_config(request, db, usuario, erro=str(exc))
    novo = Usuario(nome=nome.strip()[:200], email=email, senha_hash=senha_hash, perfil=p,
                   restaurante_id=rid if p == Perfil.RESTAURANTE else None)
    db.add(novo)
    db.flush()
    audit.registrar(db, "usuario.criado", usuario, "usuario", novo.id, {"email": email, "perfil": p.value},
                    ip_cliente(request))
    db.commit()
    return redirect("/configuracoes")


@router.post("/configuracoes/usuarios/{uid}/ativo", dependencies=[Depends(verificar_csrf)])
def alternar_usuario(uid: int, request: Request, db: Session = Depends(get_db),
                     usuario: Usuario = Depends(exigir(Perfil.ADMIN))):
    alvo = db.get(Usuario, uid)
    if alvo and alvo.id != usuario.id:
        alvo.ativo = not alvo.ativo
        audit.registrar(db, "usuario.ativado" if alvo.ativo else "usuario.desativado", usuario, "usuario", alvo.id,
                        {"email": alvo.email}, ip_cliente(request))
        db.commit()
    return redirect("/configuracoes")


# ---------------------------------------------------------------- fases futuras
@router.get("/em-breve/{modulo}", response_class=HTMLResponse)
def em_breve(modulo: str, request: Request, usuario: Usuario = Depends(usuario_atual)):
    fase, descricao = FASES.get(modulo, (None, "Módulo em desenvolvimento."))
    return render(request, "em_breve.html", usuario, modulo, fase=fase, descricao=descricao)
