"""Fixtures de teste.

Por padrão os testes rodam em SQLite em memória. Para rodar contra PostgreSQL
(recomendado antes de implantar), defina TEST_DATABASE_URL, por exemplo:
    TEST_DATABASE_URL=postgresql+psycopg://bpo:bpo@localhost:5432/bpo_teste pytest
"""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.cli import init_db
from app.database import Base, get_db
from app.main import create_app
from app.models import Perfil, Restaurante, Usuario
from app.security import hash_senha

SENHA = "SenhaForte#2026"
CNPJ_RESTAURANTE = "44555666000199"


@pytest.fixture()
def engine():
    url = os.getenv("TEST_DATABASE_URL")
    if url:
        eng = create_engine(url)
        with eng.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    else:
        eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    init_db(eng, quiet=True)
    yield eng
    eng.dispose()


@pytest.fixture()
def db(engine):
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with Session() as s:
        yield s


@pytest.fixture()
def restaurante(db):
    r = Restaurante(cnpj=CNPJ_RESTAURANTE, razao_social="RESTAURANTE EXEMPLO LTDA", nome_fantasia="Cantina Exemplo")
    db.add(r)
    db.commit()
    return r


def _usuario(db, email, perfil, restaurante_id=None):
    u = Usuario(email=email, nome=email.split("@")[0].title(), senha_hash=hash_senha(SENHA), perfil=perfil,
                restaurante_id=restaurante_id)
    db.add(u)
    db.commit()
    return u


@pytest.fixture()
def admin(db):
    return _usuario(db, "admin@bpo.com.br", Perfil.ADMIN)


@pytest.fixture()
def analista(db):
    return _usuario(db, "analista@bpo.com.br", Perfil.BPO)


@pytest.fixture()
def usuario_restaurante(db, restaurante):
    return _usuario(db, "gerente@cantina.com.br", Perfil.RESTAURANTE, restaurante.id)


@pytest.fixture()
def client(engine):
    app = create_app(secret_key="x" * 40, cookie_secure=False)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def _get_db():
        with Session() as s:
            yield s

    app.dependency_overrides[get_db] = _get_db
    with TestClient(app) as c:
        yield c


def csrf(client) -> str:
    import re

    html = client.get("/login").text
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    return m.group(1) if m else ""


def login(client, email, senha=SENHA):
    token = csrf(client)
    r = client.post("/login", data={"email": email, "senha": senha, "csrf_token": token}, follow_redirects=False)
    return r


def token_logado(client) -> str:
    import re

    html = client.get("/").text
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


__all__ = ["Base", "SENHA", "CNPJ_RESTAURANTE", "login", "csrf", "token_logado"]
