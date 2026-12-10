"""Comandos de linha de comando.

    python -m app.cli init-db
    python -m app.cli criar-admin --email admin@empresa.com.br --nome "Fulano"
    python -m app.cli criar-restaurante --cnpj 12345678000199 --razao "Restaurante X Ltda"
    python -m app.cli varrer-pasta [--pasta ./entrada_xml]
    python -m app.cli monitorar-pasta [--intervalo 30]
    python -m app.cli buscar-email
    python -m app.cli verificar-auditoria
    python -m app.cli guard-analisar [--pendentes | --abertas | --nota ID]
    python -m app.cli consultar-sefaz [--limite 200]
    python -m app.cli agente [--uma-vez] [--intervalo 60]
"""
from __future__ import annotations

import argparse
import getpass
import logging
import sys
from pathlib import Path

from sqlalchemy import inspect, select, text

from app import audit
from app.config import settings
from app.database import SessionLocal, engine
from app.models import Perfil, Restaurante, Usuario
from app.security import hash_senha

RAIZ = Path(__file__).resolve().parent.parent
SQL_DIR = RAIZ / "sql"
REVISAO_INICIAL = "0001"  # esquema das Fases 1 e 2 (antes do Alembic)


def _alembic_config(conexao):
    from alembic.config import Config

    cfg = Config(str(RAIZ / "alembic.ini"))
    cfg.set_main_option("script_location", str(RAIZ / "migrations"))
    cfg.attributes["connection"] = conexao
    return cfg


def init_db(eng=engine, quiet: bool = False) -> None:
    """Cria ou atualiza o banco aplicando as migrações do Alembic.

    Banco criado antes do Alembic (Fases 1 e 2, via create_all): tem as tabelas
    mas não tem `alembic_version`. Nesse caso ele é marcado na revisão inicial
    (sem recriar nada) e só as migrações seguintes são aplicadas.
    """
    from alembic import command

    with eng.begin() as conexao:
        tabelas = set(inspect(conexao).get_table_names())
        cfg = _alembic_config(conexao)
        if "notas_fiscais" in tabelas and "alembic_version" not in tabelas:
            command.stamp(cfg, REVISAO_INICIAL)
            if not quiet:
                print(f"Banco existente sem controle de versão: marcado na revisão {REVISAO_INICIAL}.")
        command.upgrade(cfg, "head")
        if conexao.dialect.name == "postgresql":
            # Reaplica os triggers de imutabilidade (idempotente): garante que estão
            # presentes mesmo que alguém os tenha removido manualmente.
            conexao.execute(text((SQL_DIR / "audit_imutavel.sql").read_text(encoding="utf-8")))
    if not quiet:
        print("Banco de dados inicializado (migrações aplicadas).")
    _admin_inicial(eng)


def _admin_inicial(eng) -> None:
    """Primeira implantação sem terminal interativo (ex.: Railway): cria o administrador a partir de
    ADMIN_INICIAL_EMAIL / ADMIN_INICIAL_SENHA, SOMENTE se ainda não existir nenhum usuário.
    Depois do primeiro acesso, crie seu usuário pessoal, desative este e remova as variáveis."""
    import os

    from sqlalchemy.orm import Session

    email = os.getenv("ADMIN_INICIAL_EMAIL", "").strip().lower()
    senha = os.getenv("ADMIN_INICIAL_SENHA", "")
    if not email or not senha:
        return
    with Session(eng) as db:
        if db.execute(select(Usuario.id).limit(1)).first():
            return
        u = Usuario(email=email, nome="Administrador inicial", senha_hash=hash_senha(senha), perfil=Perfil.ADMIN)
        db.add(u)
        db.flush()
        audit.registrar(db, "usuario.criado", None, "usuario", u.id, {"email": email, "perfil": "admin", "via": "admin_inicial"})
        db.commit()
        print(f"Administrador inicial {email} criado.")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db")
    a = sub.add_parser("criar-admin")
    a.add_argument("--email", required=True)
    a.add_argument("--nome", required=True)
    r = sub.add_parser("criar-restaurante")
    r.add_argument("--cnpj", required=True)
    r.add_argument("--razao", required=True)
    r.add_argument("--fantasia", default=None)
    v = sub.add_parser("varrer-pasta")
    v.add_argument("--pasta", default=settings.watch_dir)
    m = sub.add_parser("monitorar-pasta")
    m.add_argument("--pasta", default=settings.watch_dir)
    m.add_argument("--intervalo", type=int, default=30)
    sub.add_parser("buscar-email")
    sub.add_parser("verificar-auditoria")
    g = sub.add_parser("guard-analisar", help="Roda o BPO Guard nas notas")
    grupo = g.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--pendentes", action="store_true", help="notas com status 'recebida' (ex.: importadas antes da Fase 3)")
    grupo.add_argument("--abertas", action="store_true", help="todas as notas não bloqueadas e não lançadas")
    grupo.add_argument("--nota", type=int, help="uma nota específica")
    ag = sub.add_parser("agente", help="Agente operacional: coleta, BPO Guard, SEFAZ e lançamentos no Asura")
    ag.add_argument("--uma-vez", action="store_true", help="executa um único ciclo e sai")
    ag.add_argument("--intervalo", type=int, default=60, help="segundos entre ciclos")
    c = sub.add_parser("consultar-sefaz", help="Consulta na SEFAZ as notas ainda não verificadas (agende no cron)")
    c.add_argument("--limite", type=int, default=200)
    args = p.parse_args(argv)

    if args.cmd == "init-db":
        init_db()
        return 0
    if args.cmd == "agente":
        from app.agente import ciclo

        if not args.uma_vez:
            ciclo.rodar(SessionLocal, args.intervalo)
        ex = ciclo.executar_ciclo(SessionLocal)
        if ex is None:
            print("Outro ciclo do agente já está em execução.")
            return 0
        import json as _json
        for etapa in _json.loads(ex.etapas):
            situacao = "pulada" if etapa["pulada"] else f"{etapa['processados']} item(ns), {etapa['erros']} erro(s)"
            print(f"{etapa['etapa']:<16} {situacao:<28} {etapa['ms']:>6} ms  {etapa['mensagem']}")
        return 0 if ex.sucesso else 2

    with SessionLocal() as db:
        if args.cmd == "criar-admin":
            email = args.email.strip().lower()
            if db.execute(select(Usuario).where(Usuario.email == email)).scalar():
                print("E-mail já cadastrado.", file=sys.stderr)
                return 1
            senha = getpass.getpass("Senha (mín. 10 caracteres): ")
            if senha != getpass.getpass("Confirme a senha: "):
                print("As senhas não conferem.", file=sys.stderr)
                return 1
            u = Usuario(email=email, nome=args.nome, senha_hash=hash_senha(senha), perfil=Perfil.ADMIN)
            db.add(u)
            db.flush()
            audit.registrar(db, "usuario.criado", None, "usuario", u.id, {"email": email, "perfil": "admin", "via": "cli"})
            db.commit()
            print(f"Administrador {email} criado.")
        elif args.cmd == "criar-restaurante":
            cnpj = "".join(c for c in args.cnpj.upper() if c.isalnum())
            rest = Restaurante(cnpj=cnpj, razao_social=args.razao, nome_fantasia=args.fantasia)
            db.add(rest)
            db.flush()
            audit.registrar(db, "restaurante.criado", None, "restaurante", rest.id, {"cnpj": cnpj, "via": "cli"})
            db.commit()
            print(f"Restaurante {args.razao} criado (id {rest.id}).")
        elif args.cmd == "varrer-pasta":
            from app.services.pasta_monitorada import varrer_pasta

            print(varrer_pasta(db, Path(args.pasta)))
        elif args.cmd == "monitorar-pasta":
            from app.services.pasta_monitorada import monitorar

            monitorar(SessionLocal, Path(args.pasta), args.intervalo)
        elif args.cmd == "buscar-email":
            from app.services.email_imap import buscar_emails

            for item in buscar_emails(db):
                print(item)
        elif args.cmd == "guard-analisar":
            return _guard_analisar(db, args)
        elif args.cmd == "consultar-sefaz":
            return _consultar_sefaz(db, args.limite)
        elif args.cmd == "verificar-auditoria":
            ok, falha = audit.verificar_cadeia(db)
            print("Cadeia de auditoria íntegra." if ok else f"ADULTERAÇÃO DETECTADA a partir do registro {falha}.")
            return 0 if ok else 2
    return 0


def _guard_analisar(db, args) -> int:
    from app import guard
    from app.models import NotaFiscal, StatusNota

    stmt = select(NotaFiscal.id)
    if args.nota:
        stmt = stmt.where(NotaFiscal.id == args.nota)
    elif args.pendentes:
        stmt = stmt.where(NotaFiscal.status == StatusNota.RECEBIDA)
    else:
        stmt = stmt.where(NotaFiscal.status.not_in((StatusNota.BLOQUEADA, StatusNota.LANCADA)))
    ids = db.execute(stmt.order_by(NotaFiscal.id)).scalars().all()
    for nid in ids:  # uma transação por nota: um problema não perde o trabalho das demais
        nota = db.get(NotaFiscal, nid)
        r = guard.analisar(db, nota, motivo="cli")
        db.commit()
        print(f"nota {nid}: {r.status_anterior.value} -> {r.status_novo.value} (risco {r.nivel.value}, "
              f"{len(r.novas)} nova(s), {len(r.superadas)} superada(s))")
    print(f"{len(ids)} nota(s) analisada(s).")
    return 0


def _consultar_sefaz(db, limite: int) -> int:
    from app import guard
    from app.models import NotaFiscal, SituacaoSefaz, StatusNota

    cliente = guard.cliente_padrao()
    if cliente is None:
        print("Consulta à SEFAZ não configurada (SEFAZ_CERT_PEM / SEFAZ_KEY_PEM). Nada foi consultado.",
              file=sys.stderr)
        return 1
    ids = db.execute(
        select(NotaFiscal.id).where(
            NotaFiscal.sefaz_situacao.in_((SituacaoSefaz.NAO_VERIFICADA, SituacaoSefaz.ERRO, SituacaoSefaz.INEXISTENTE)),
            NotaFiscal.status.not_in((StatusNota.BLOQUEADA, StatusNota.LANCADA)),
        ).order_by(NotaFiscal.id).limit(limite)
    ).scalars().all()
    for nid in ids:
        nota = db.get(NotaFiscal, nid)
        guard.consultar_nota(db, nota, cliente)
        db.commit()
        print(f"nota {nid}: {nota.sefaz_label} -> {nota.status_label}")
    print(f"{len(ids)} nota(s) consultada(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
