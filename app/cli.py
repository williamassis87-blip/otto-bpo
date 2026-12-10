"""Comandos de linha de comando.

    python -m app.cli init-db
    python -m app.cli criar-admin --email admin@empresa.com.br --nome "Fulano"
    python -m app.cli criar-restaurante --cnpj 12345678000199 --razao "Restaurante X Ltda"
    python -m app.cli varrer-pasta [--pasta ./entrada_xml]
    python -m app.cli monitorar-pasta [--intervalo 30]
    python -m app.cli buscar-email
    python -m app.cli verificar-auditoria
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
    args = p.parse_args(argv)

    if args.cmd == "init-db":
        init_db()
        return 0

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
        elif args.cmd == "verificar-auditoria":
            ok, falha = audit.verificar_cadeia(db)
            print("Cadeia de auditoria íntegra." if ok else f"ADULTERAÇÃO DETECTADA a partir do registro {falha}.")
            return 0 if ok else 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
