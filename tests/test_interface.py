"""Redesign: marca clicável em todas as telas, menu agrupado por perfil, telas novas e CSP."""
import re

import pytest

from app.models import OrigemImportacao, Perfil
from app.services.importacao import importar_lote
from tests.conftest import _usuario, login, token_logado
from tests.nfe_factory import nfe_xml

ROTAS_GESTAO = ["/", "/importar", "/importar?aba=foto", "/importar?aba=pdf", "/notas", "/notas/1", "/notinhas",
                "/conferencia", "/aprovacoes", "/restaurantes", "/fornecedores", "/produtos", "/produtividade",
                "/relatorios", "/auditoria", "/configuracoes", "/importacoes/1"]
MARCA = re.compile(r'<a href="/" class="marca" id="marca"[^>]*>.*?class="otto-logo otto-logo--completa.*?aria-label="Otto".*?Funcionário digital do BPO</span>', re.S)


@pytest.fixture()
def com_dados(db, restaurante, analista):
    importar_lote(db, [("a.xml", nfe_xml())], OrigemImportacao.UPLOAD, analista)


def test_marca_leva_ao_dashboard_em_todas_as_telas(client, com_dados, admin):
    login(client, admin.email)
    for rota in ROTAS_GESTAO:
        r = client.get(rota)
        assert r.status_code == 200, rota
        assert MARCA.search(r.text), f"marca ausente em {rota}"
    # e o destino da marca é o Dashboard
    assert "<h1>Dashboard</h1>" in client.get("/").text


def test_menu_agrupado_com_icones(client, admin):
    login(client, admin.email)
    html = client.get("/").text
    for grupo in ("OPERAÇÃO", "CADASTROS", "GESTÃO"):
        assert f'<div class="menu-grupo-titulo">{grupo}</div>' in html
    for rotulo in ("Dashboard", "Importar documentos", "Fila de processamento", "Conferência", "Aprovações",
                   "Empresas", "Fornecedores", "Produtos", "Produtividade", "Relatórios", "Auditoria",
                   "Configurações"):
        assert f"<span>{rotulo}</span>" in html, rotulo
    assert '/static/icones.svg#i-layout-dashboard' in html
    assert 'id="recolher-menu"' in html  # menu recolhível


def test_menu_e_importacao_do_restaurante(client, analista, usuario_restaurante):
    login(client, usuario_restaurante.email)
    html = client.get("/").text
    assert 'href="/notinhas/enviar"' in html and "<span>Conferência</span>" not in html
    assert "<span>Configurações</span>" not in html
    tela = client.get("/notinhas/enviar").text
    assert "Foto de notinha" in tela and "Importar PDF" in tela and "Importar XML" not in tela
    assert "Ocorrências recentes do BPO Guard" not in html  # dashboard do restaurante fica focado nas compras
    client.post("/logout", data={"csrf_token": token_logado(client)})
    login(client, analista.email)
    r = client.get("/notinhas/enviar", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/importar?aba=foto"
    tela = client.get("/importar?aba=pdf").text
    assert all(t in tela for t in ("Importar XML", "Foto de notinha", "Importar PDF"))
    assert re.search(r'id="aba-pdf"\s*>', tela) and re.search(r'id="aba-xml" hidden', tela)


def test_dashboard_executivo(client, com_dados, analista):
    login(client, analista.email)
    html = client.get("/").text
    for texto in ("Automação · últimos 30 dias", "Precisa de você", "Documentos recebidos", "Aguardando confirmação",
                  "Aguardando aprovação", "Lançadas no Asura", "Bloqueadas", "Documentos recebidos por dia",
                  "Onde estão os documentos", "Ver em tabela"):
        assert texto in html, texto
    assert 'data-tip="' in html  # tooltip do gráfico


def test_aprovacoes_por_perfil(client, analista, usuario_restaurante, restaurante):
    login(client, analista.email)
    assert "Aguardando aprovação do BPO" in client.get("/aprovacoes").text
    client.post("/logout", data={"csrf_token": token_logado(client)})
    login(client, usuario_restaurante.email)
    assert "Compras para você confirmar" in client.get("/aprovacoes").text


def test_paginas_respeitam_a_csp(client, com_dados, admin):
    """CSP estrita: nenhuma página pode ter style= ou <script> inline."""
    login(client, admin.email)
    for rota in ROTAS_GESTAO + ["/login"]:
        html = client.get(rota).text
        assert not re.search(r"\sstyle=", html), rota
        assert not re.search(r"<script(?![^>]*\ssrc=)", html), rota


def test_arquivos_estaticos_do_design(client):
    for caminho in ("/static/icones.svg", "/static/style.css", "/static/app.js", "/static/marca/otto-simbolo.svg",
                    "/static/fonts/inter-latin-wght-normal.woff2"):
        assert client.get(caminho).status_code == 200, caminho
    assert 'id="i-layout-dashboard"' in client.get("/static/icones.svg").text


def test_otto_logo_responsivo(client, admin):
    """OttoLogo vetorial: completa (logo + slogan) no menu, compacta no menu do celular e no topo; símbolo no trilho."""
    login(client, admin.email)
    html = client.get("/").text
    assert html.count('class="otto-logo otto-logo--completa marca-logo marca-logo--completa"') == 1
    assert html.count('class="otto-logo otto-logo--compacta marca-logo marca-logo--compacta"') == 1
    assert 'class="topo-marca"' in html and 'otto-logo--compacta sobre-claro' in html
    assert 'class="otto-simbolo' in html
    assert 'id="fechar-menu"' in html and 'aria-controls="sidebar"' in html
    assert "<img" not in html.split('id="marca"')[1].split("</a>")[0]  # a marca é SVG, não imagem de fundo
    assert 'href="/static/marca/otto-simbolo.svg"' in html
    for arq in ("otto-simbolo.svg", "otto-logo.svg", "otto-logo-escuro.svg", "favicon-32.png", "apple-touch-icon.png"):
        assert client.get(f"/static/marca/{arq}").status_code == 200, arq
    client.cookies.clear()
    login_html = client.get("/login").text
    assert "otto-logo--completa" in login_html and "login-logo-movel" in login_html
