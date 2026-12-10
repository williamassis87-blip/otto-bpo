"""Relatórios: filtros, cálculos (com critérios consistentes), drill-down, exportações e permissões."""
from __future__ import annotations

import csv
import io
import re
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.guard import motor
from app.models import (
    AuditLog,
    DocumentoCompra,
    LancamentoAsura,
    NotaFiscal,
    OrigemImportacao,
    Perfil,
    Restaurante,
    StatusLancamento,
    StatusNota,
    agora,
)
from app.notinhas import servico as N
from app.relatorios import parametros, secoes
from app.relatorios.filtros import Filtro, hoje_local, intervalo, ler_filtro
from app.services.importacao import importar_lote
from tests.conftest import _usuario, login, token_logado
from tests.nfe_factory import nfe_xml
from tests.notinha_factory import Notinha
from tests.test_notinhas import CSV, MotorTexto, _receber  # noqa: F401  (fixture de catálogo abaixo)

OUTRO_CNPJ = "55666777000188"


@pytest.fixture()
def cat(db, analista):
    from app.produtos import catalogo

    catalogo.importar_csv(db, CSV.encode(), analista)
    db.commit()


@pytest.fixture()
def outro_restaurante(db):
    r = Restaurante(cnpj=OUTRO_CNPJ, razao_social="OUTRO RESTAURANTE LTDA", nome_fantasia="Bistrô Outro")
    db.add(r)
    db.commit()
    return r


@pytest.fixture()
def cenario(db, restaurante, outro_restaurante, analista, admin, cat):
    """2 NF-e da Cantina (uma lançada de verdade), 1 XML repetido, 1 NF-e do Bistrô, 1 XML ilegível, 2 notinhas
    (a segunda é foto da mesma compra = duplicada)."""
    importar_lote(db, [("a.xml", nfe_xml(numero="1001", cnf="11111111")),
                       ("b.xml", nfe_xml(numero="1002", cnf="22222222"))], OrigemImportacao.UPLOAD, analista)
    importar_lote(db, [("a-de-novo.xml", nfe_xml(numero="1001", cnf="11111111")),
                       ("quebrado.xml", b"<nfe>nao e xml")], OrigemImportacao.EMAIL)
    importar_lote(db, [("c.xml", nfe_xml(numero="2001", cnf="33333333", dest_cnpj=OUTRO_CNPJ,
                                         dest_nome="OUTRO RESTAURANTE LTDA"))], OrigemImportacao.PASTA)
    db.commit()
    n1, n2 = db.execute(select(NotaFiscal).where(NotaFiscal.numero.in_(("1001", "1002"))).order_by(NotaFiscal.numero)).scalars()
    # n1: aprovada e lançada COM confirmação do Asura; n2: status LANCADA SEM confirmação (não pode contar)
    n1.status = StatusNota.LANCADA
    db.add(LancamentoAsura(nota_id=n1.id, referencia=n1.chave_acesso, chave_acesso=n1.chave_acesso,
                           status=StatusLancamento.LANCADO, concluido_em=agora()))
    n2.status = StatusNota.LANCADA
    db.commit()
    nota = Notinha()
    d1 = _receber(db, restaurante, analista, nota)
    d2 = _receber(db, restaurante, analista, nota, efeitos={"angulo": 4})
    return {"n1": n1, "n2": n2, "d1": d1, "d2": d2}


def _filtro(usuario, **p):
    return ler_filtro(p, usuario)


# ------------------------------------------------------------------ filtros
def test_periodos(admin):
    hoje = date(2026, 12, 10)
    assert intervalo("hoje", hoje) == (hoje, hoje)
    assert intervalo("ontem", hoje) == (date(2026, 12, 9),) * 2
    assert intervalo("7d", hoje) == (date(2026, 12, 4), hoje)
    assert intervalo("30d", hoje) == (date(2026, 11, 11), hoje)
    f = ler_filtro({"periodo": "personalizado", "de": "2026-11-01", "ate": "2026-11-30"}, admin, hoje)
    assert (f.de, f.ate, f.aviso) == (date(2026, 11, 1), date(2026, 11, 30), None)
    assert f.inicio.isoformat() == "2026-11-01T03:00:00+00:00"  # meia-noite em Brasília
    for ruim in ({"de": "2026-12-01", "ate": "2026-11-01"}, {"de": "x"}, {"de": "2024-01-01", "ate": "2026-01-01"}):
        f = ler_filtro({"periodo": "personalizado", **ruim}, admin, hoje)
        assert f.aviso and f.periodo == "30d"


def test_usuario_de_restaurante_nao_escolhe_restaurante_nem_operador(usuario_restaurante, outro_restaurante, admin):
    f = ler_filtro({"restaurante": str(outro_restaurante.id), "operador": str(admin.id)}, usuario_restaurante)
    assert f.restaurante_id == usuario_restaurante.restaurante_id and f.operador_id is None and f.restaurante_fixo


# ------------------------------------------------------------------ cálculos
def test_producao_diferencia_recebido_processado_aprovado_lancado(db, cenario, admin):
    d = secoes.producao(db, _filtro(admin))
    c = d["c"]
    # 3 NF-e + 1 notinha; a notinha duplicada e o XML repetido NÃO são entradas novas
    assert c["recebidos"] == 4 and d["duplicados_excluidos"] == 1
    assert c["lancados"] == 1  # a nota com status "lançada" sem confirmação do Asura não conta
    assert c["aprovados"] == 2  # ambas passaram pela etapa 2 (status lançada)
    assert c["pendentes"] == 3
    assert c["processados"] == 4
    assert sum(b["valor"] for b in d["grafico"]["barras"]) == c["recebidos"]
    assert sum(x["recebidos"] for x in d["restaurantes"]) == c["recebidos"]
    assert d["meses"][-1]["recebidos"] == c["recebidos"]
    for k in ("recebidos", "processados", "aprovados", "lancados", "rejeitados", "pendentes"):
        assert len(d["conjuntos"][k].docs) == c[k], k


def test_filtros_de_restaurante_periodo_e_operador(db, cenario, admin, analista, restaurante, outro_restaurante):
    assert secoes.producao(db, _filtro(admin, restaurante=str(outro_restaurante.id)))["c"]["recebidos"] == 1
    assert secoes.producao(db, _filtro(admin, restaurante=str(restaurante.id)))["c"]["recebidos"] == 3
    assert secoes.producao(db, _filtro(admin, periodo="ontem"))["c"]["recebidos"] == 0
    # movendo a NF-e do Bistrô para ontem: sai de "hoje" e entra em "ontem"
    n = db.execute(select(NotaFiscal).where(NotaFiscal.numero == "2001")).scalar_one()
    n.importado_em = agora() - timedelta(days=1)
    db.commit()
    assert secoes.producao(db, _filtro(admin, periodo="hoje"))["c"]["recebidos"] == 3
    assert secoes.producao(db, _filtro(admin, periodo="ontem"))["c"]["recebidos"] == 1
    assert secoes.producao(db, _filtro(admin, periodo="7d"))["c"]["recebidos"] == 4
    # operador: só documentos em que ele agiu ou que importou (o analista importou a.xml, b.xml e as notinhas)
    assert secoes.producao(db, _filtro(admin, operador=str(analista.id)))["c"]["recebidos"] == 3
    assert secoes.producao(db, _filtro(admin, operador=str(admin.id)))["c"]["recebidos"] == 0


def test_duas_fotos_da_mesma_compra_contam_uma_entrada(db, cenario, admin, analista):
    d1, d2 = cenario["d1"], cenario["d2"]
    N.solicitar_confirmacao(db, d1, analista)  # a revalidação marca a primeira como "duplicada da segunda"
    db.commit()
    assert d1.duplicado_de_id == d2.id and d2.duplicado_de_id == d1.id
    p = secoes.producao(db, _filtro(admin))
    chaves = {d.chave for d in p["conjuntos"]["recebidos"].docs}
    assert f"notinha:{d1.id}" in chaves and f"notinha:{d2.id}" not in chaves and p["duplicados_excluidos"] == 1


def test_divergencias_e_auditoria(db, cenario, admin):
    d = secoes.divergencias(db, _filtro(admin))
    c = d["c"]
    assert c["duplicados_xml"] == 1 and c["duplicados_notinha"] == 1 and c["duplicados"] == 2
    assert c["ilegiveis_xml"] == 1 and c["erro_leitura"] == 1
    assert {e["nome"] for e in d["conjuntos"]["duplicados"].extras} == {"a-de-novo.xml"}
    assert d["total_historico"] == len(d["historico"]) > 0
    assert all(h["usuario"] for h in d["historico"])


def test_pendencias_separam_restaurante_de_bpo_e_medem_atraso(db, cenario, admin, analista):
    doc = cenario["d1"]
    N.solicitar_confirmacao(db, doc, analista)
    db.commit()
    p = secoes.pendencias(db, _filtro(admin))
    rest = {d.chave for d in p["conjuntos"]["grupo:restaurante"].docs}
    bpo = {d.chave for d in p["conjuntos"]["grupo:bpo"].docs}
    assert f"notinha:{doc.id}" in rest and not rest & bpo
    assert f"nfe:{cenario['n1'].id}" not in rest | bpo  # lançada não é pendência
    assert p["total_atrasados"] == 0
    # 3 dias parada aguardando o restaurante: acima do prazo padrão (48 h)
    nf = db.execute(select(NotaFiscal).where(NotaFiscal.numero == "2001")).scalar_one()
    assert nf.status == StatusNota.AGUARDANDO_RESTAURANTE
    nf.analisada_em = nf.importado_em = agora() - timedelta(days=3)
    db.commit()
    p = secoes.pendencias(db, _filtro(admin))
    assert [d.chave for d in p["conjuntos"]["atraso:aguardando_restaurante"].docs] == [f"nfe:{nf.id}"]
    linha = next(e for e in p["etapas"] if e["etapa"] == "aguardando_restaurante")
    assert linha["atrasados"] == 1 and linha["max_h"] >= 71


def test_equipe_le_as_acoes_da_auditoria(db, cenario, admin, analista):
    nf = db.execute(select(NotaFiscal).where(NotaFiscal.numero == "2001")).scalar_one()
    nf.status = StatusNota.QUARENTENA
    db.commit()
    motor.liberar_quarentena(db, nf, admin, "Conferido com o fornecedor por telefone.")
    db.commit()
    e = secoes.equipe(db, _filtro(admin))
    linhas = {x["uid"]: x for x in e["linhas"]}
    assert linhas[admin.id]["tratados"] == 1 and linhas[admin.id]["conferidos"] == 1
    assert linhas[admin.id]["t_conferencia_h"] is not None
    assert linhas[analista.id]["importados"] == 4  # 2 XML + 2 notinhas enviadas
    assert linhas[analista.id]["tratados"] == 0  # importar (e a análise automática da importação) não é tratar
    assert e["conjuntos"][f"op:{admin.id}:tratados"].chaves == [f"nfe:{nf.id}"]


def test_eficiencia_e_horas_estimadas_so_com_parametro(db, cenario, admin):
    e = secoes.eficiencia(db, _filtro(admin))
    c = e["c"]
    assert c["horas_estimadas"] is None and c["tempo_manual_min"] is None
    assert c["automaticos"] == 1  # só a NF-e da pasta (o e-mail trouxe apenas duplicado e ilegível)
    assert c["itens"] == 5 and c["pct_itens_automaticos"] == 100.0
    assert parametros.salvar(db, admin, {parametros.TEMPO_MANUAL: "6"}) == []
    c = secoes.eficiencia(db, _filtro(admin))["c"]
    assert c["horas_estimadas"] == (Decimal(c["sem_intervencao"]) * 6 / 60).quantize(Decimal("0.1"))
    assert db.execute(select(AuditLog).where(AuditLog.acao == "parametro.alterado")).scalar()


def test_parametros_validam_e_so_admin(db, admin, analista):
    assert parametros.salvar(db, analista, {parametros.TEMPO_MANUAL: "5"})
    assert parametros.salvar(db, admin, {parametros.TEMPO_MANUAL: "-1"})
    assert parametros.salvar(db, admin, {parametros.PRAZOS["aguardando_bpo"]: ""})  # prazo é obrigatório
    assert parametros.salvar(db, admin, {parametros.PRAZOS["aguardando_bpo"]: "12,5"}) == []
    assert parametros.ler(db)[parametros.PRAZOS["aguardando_bpo"]] == Decimal("12.5")


# ------------------------------------------------------------------ telas, drill-down e exportações
SECOES = ["producao", "equipe", "pendencias", "divergencias", "restaurantes", "eficiencia"]


def _links_detalhe(html: str) -> list[str]:
    return sorted(set(re.findall(r'href="(/relatorios/detalhe\?[^"]+)"', html.replace("&amp;", "&"))))


def test_todas_as_abas_e_todos_os_detalhamentos_abrem(client, cenario, admin):
    login(client, admin.email)
    vistos = 0
    for s in SECOES:
        for periodo in ("hoje", "ontem", "7d", "30d"):
            r = client.get(f"/relatorios?secao={s}&periodo={periodo}")
            assert r.status_code == 200, (s, periodo)
            assert 'style="' not in r.text and "<script>" not in r.text
        r = client.get(f"/relatorios?secao={s}")
        for link in _links_detalhe(r.text):
            d = client.get(link)
            assert d.status_code == 200 and "Indicador não encontrado" not in d.text, link
            vistos += 1
    assert vistos > 30


def test_drill_down_bate_com_o_card(client, cenario, admin):
    login(client, admin.email)
    html = client.get("/relatorios?secao=producao").text
    for ind, esperado in (("recebidos", 4), ("lancados", 1), ("pendentes", 3)):
        assert re.search(rf'ind=producao\.{ind}">\s*<span>[^<]+</span><strong>{esperado}</strong>', html.replace("&amp;", "&")), ind
        d = client.get(f"/relatorios/detalhe?ind=producao.{ind}").text
        assert f"<h2>{esperado} documento(s)" in d
    d = client.get("/relatorios/detalhe?ind=producao.lancados").text
    assert f'href="/notas/{cenario["n1"].id}"' in d and f'href="/notas/{cenario["n2"].id}"' not in d
    assert f'/relatorios/historico/nfe/{cenario["n1"].id}' in d
    h = client.get(f'/relatorios/historico/nfe/{cenario["n1"].id}')
    assert h.status_code == 200 and "Histórico" in h.text


def test_detalhe_por_dia_do_grafico(client, cenario, admin):
    login(client, admin.email)
    hoje = hoje_local().isoformat()
    d = client.get(f"/relatorios/detalhe?ind=producao.recebidos&periodo=personalizado&de={hoje}&ate={hoje}").text
    assert "<h2>4 documento(s)" in d


@pytest.mark.parametrize("formato,tipo,assinatura", [("csv", "text/csv", b"\xef\xbb\xbf"),
                                                     ("xlsx", "spreadsheetml", b"PK"), ("pdf", "application/pdf", b"%PDF")])
def test_exportacoes_respeitam_filtros(client, cenario, admin, outro_restaurante, formato, tipo, assinatura):
    login(client, admin.email)
    for s in SECOES:
        r = client.get(f"/relatorios/exportar?formato={formato}&secao={s}&periodo=7d")
        assert r.status_code == 200, s
        assert tipo in r.headers["content-type"] and r.content.startswith(assinatura)
        assert "attachment" in r.headers["content-disposition"]
    r = client.get(f"/relatorios/exportar?formato={formato}&ind=producao.recebidos&restaurante={outro_restaurante.id}")
    assert r.status_code == 200
    if formato == "csv":
        linhas = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig")), delimiter=";"))
        docs = [l for l in linhas if l and l[0] in ("NF-e (XML)", "Notinha")]
        assert len(docs) == 1 and "Bistrô Outro" in docs[0]
        assert ["Restaurante", "Bistrô Outro"] in linhas
    if formato == "xlsx":
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(r.content))
        assert wb["Filtros"]["B2"].value and wb.worksheets[1].max_row == 2  # cabeçalho + 1 documento


def test_exportacao_fica_na_auditoria(client, db, cenario, admin):
    login(client, admin.email)
    client.get("/relatorios/exportar?formato=csv&secao=producao")
    reg = db.execute(select(AuditLog).where(AuditLog.acao == "relatorio.exportado")).scalar_one()
    assert reg.usuario_id == admin.id and '"formato": "csv"' in reg.detalhes


def test_permissoes_do_restaurante(client, db, cenario, usuario_restaurante, outro_restaurante):
    login(client, usuario_restaurante.email)
    html = client.get(f"/relatorios?restaurante={outro_restaurante.id}").text
    assert "Bistrô Outro" not in html and 'name="operador"' not in html and 'name="restaurante"' not in html
    assert "Produtividade da equipe" not in html
    # tentou abrir a aba interna do BPO: cai em Produção
    assert "Evolução diária" in client.get("/relatorios?secao=equipe").text
    assert "sem permissão" in client.get("/relatorios/detalhe?ind=equipe.tratados").text
    outra = db.execute(select(NotaFiscal).where(NotaFiscal.numero == "2001")).scalar_one()
    assert "Documento não encontrado" in client.get(f"/relatorios/historico/nfe/{outra.id}").text
    d = client.get("/relatorios/detalhe?ind=producao.recebidos").text
    assert f'href="/notas/{outra.id}"' not in d and "<h2>3 documento(s)" in d  # 2 NF-e da Cantina + 1 notinha
    r = client.get(f"/relatorios/exportar?formato=csv&secao=producao&restaurante={outro_restaurante.id}")
    assert "Bistrô Outro" not in r.content.decode("utf-8-sig")


def test_parametros_pela_tela(client, db, admin, analista):
    login(client, analista.email)
    tok = token_logado(client)
    r = client.post("/relatorios/parametros", data={"csrf_token": tok, parametros.TEMPO_MANUAL: "5"})
    assert r.status_code in (302, 303, 403) or "permissão" in r.text.lower()
    assert parametros.ler(db)[parametros.TEMPO_MANUAL] is None
    client.get("/logout")
    login(client, admin.email)
    tok = token_logado(client)
    r = client.post("/relatorios/parametros", data={"csrf_token": tok, parametros.TEMPO_MANUAL: "4,5"})
    assert "Parâmetros dos relatórios salvos" in r.text
    db.expire_all()
    assert parametros.ler(db)[parametros.TEMPO_MANUAL] == Decimal("4.5")
    assert 'id="parametros"' in client.get("/relatorios?secao=eficiencia").text


def test_menu_aponta_para_relatorios(client, admin, usuario_restaurante):
    login(client, admin.email)
    assert 'href="/relatorios"' in client.get("/").text
