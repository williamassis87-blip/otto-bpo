"""Consultas de leitura (dashboard, fila) com escopo por perfil."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    ArquivoRecebido,
    Fornecedor,
    NotaFiscal,
    Ocorrencia,
    Perfil,
    Restaurante,
    ResultadoImportacao,
    StatusNota,
    Usuario,
)


def escopo(stmt: Select, usuario: Usuario) -> Select:
    """Usuário de restaurante só enxerga as notas do próprio restaurante."""
    if usuario.perfil == Perfil.RESTAURANTE:
        return stmt.where(NotaFiscal.restaurante_id == (usuario.restaurante_id or -1))
    return stmt


def dashboard(db: Session, usuario: Usuario) -> dict:
    por_status = dict(
        db.execute(escopo(select(NotaFiscal.status, func.count()).group_by(NotaFiscal.status), usuario)).all()
    )
    total_notas = sum(por_status.values())
    valor_total = db.execute(escopo(select(func.coalesce(func.sum(NotaFiscal.valor_total), 0)), usuario)).scalar()

    arquivos_q = select(ArquivoRecebido.resultado, func.count()).group_by(ArquivoRecebido.resultado)
    if usuario.perfil == Perfil.RESTAURANTE:
        arquivos_q = arquivos_q.join(NotaFiscal, ArquivoRecebido.nota_id == NotaFiscal.id).where(
            NotaFiscal.restaurante_id == (usuario.restaurante_id or -1)
        )
    arquivos = dict(db.execute(arquivos_q).all())

    por_restaurante = db.execute(
        escopo(
            select(Restaurante.id, Restaurante.razao_social, Restaurante.nome_fantasia,
                   func.count(NotaFiscal.id), func.coalesce(func.sum(NotaFiscal.valor_total), 0))
            .join(NotaFiscal, NotaFiscal.restaurante_id == Restaurante.id)
            .group_by(Restaurante.id, Restaurante.razao_social, Restaurante.nome_fantasia)
            .order_by(func.sum(NotaFiscal.valor_total).desc())
            .limit(10),
            usuario,
        )
    ).all()
    por_fornecedor = db.execute(
        escopo(
            select(Fornecedor.id, Fornecedor.razao_social, Fornecedor.homologado,
                   func.count(NotaFiscal.id), func.coalesce(func.sum(NotaFiscal.valor_total), 0))
            .join(NotaFiscal, NotaFiscal.fornecedor_id == Fornecedor.id)
            .group_by(Fornecedor.id, Fornecedor.razao_social, Fornecedor.homologado)
            .order_by(func.sum(NotaFiscal.valor_total).desc())
            .limit(10),
            usuario,
        )
    ).all()
    ocorrencias = db.execute(
        escopo(
            select(Ocorrencia).join(NotaFiscal).options(selectinload(Ocorrencia.nota))
            .order_by(Ocorrencia.id.desc()).limit(10),
            usuario,
        )
    ).scalars().all()

    pendentes = por_status.get(StatusNota.RECEBIDA, 0)
    return {
        "xml_recebidos": sum(arquivos.values()),
        "xml_importados": arquivos.get(ResultadoImportacao.IMPORTADO, 0),
        "xml_duplicados": arquivos.get(ResultadoImportacao.DUPLICADO, 0),
        "xml_erros": arquivos.get(ResultadoImportacao.ERRO, 0),
        "total_notas": total_notas,
        "pendentes": pendentes,
        "aguardando_restaurante": por_status.get(StatusNota.AGUARDANDO_RESTAURANTE, 0),
        "aguardando_bpo": por_status.get(StatusNota.AGUARDANDO_BPO, 0),
        "aprovadas": por_status.get(StatusNota.APROVADA, 0),
        "bloqueadas": por_status.get(StatusNota.BLOQUEADA, 0),
        "quarentena": por_status.get(StatusNota.QUARENTENA, 0),
        "lancadas": por_status.get(StatusNota.LANCADA, 0),
        "valor_total": Decimal(valor_total or 0),
        "por_restaurante": por_restaurante,
        "por_fornecedor": por_fornecedor,
        "ocorrencias": ocorrencias,
    }


def listar_notas(
    db: Session,
    usuario: Usuario,
    status: str | None = None,
    restaurante_id: int | None = None,
    fornecedor_id: int | None = None,
    busca: str | None = None,
    pagina: int = 1,
    por_pagina: int = 50,
) -> tuple[list[NotaFiscal], int]:
    stmt = escopo(select(NotaFiscal), usuario)
    if status:
        try:
            stmt = stmt.where(NotaFiscal.status == StatusNota(status))
        except ValueError:
            pass
    if restaurante_id:
        stmt = stmt.where(NotaFiscal.restaurante_id == restaurante_id)
    if fornecedor_id:
        stmt = stmt.where(NotaFiscal.fornecedor_id == fornecedor_id)
    if busca:
        termo = f"%{busca.strip()}%"
        digitos = "".join(c for c in busca if c.isalnum())
        filtros = [NotaFiscal.emitente_razao_social.ilike(termo), NotaFiscal.numero == busca.strip()]
        if digitos:
            filtros += [NotaFiscal.chave_acesso.like(f"%{digitos}%"), NotaFiscal.emitente_cnpj.like(f"%{digitos}%")]
        stmt = stmt.where(or_(*filtros))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar()
    notas = db.execute(
        stmt.options(selectinload(NotaFiscal.restaurante), selectinload(NotaFiscal.fornecedor))
        .order_by(NotaFiscal.importado_em.desc(), NotaFiscal.id.desc())
        .offset((max(pagina, 1) - 1) * por_pagina)
        .limit(por_pagina)
    ).scalars().all()
    return list(notas), total


def obter_nota(db: Session, usuario: Usuario, nota_id: int) -> NotaFiscal | None:
    return db.execute(
        escopo(select(NotaFiscal).where(NotaFiscal.id == nota_id), usuario).options(
            selectinload(NotaFiscal.itens), selectinload(NotaFiscal.ocorrencias),
            selectinload(NotaFiscal.restaurante), selectinload(NotaFiscal.fornecedor),
        )
    ).scalar_one_or_none()
