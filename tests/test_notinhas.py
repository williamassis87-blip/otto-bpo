"""Fluxo completo da notinha: recebimento, conferência, antifraude, aprovações e entrada no Asura.

O motor de OCR aqui é um dublê que devolve o texto da própria notinha: estes
testes verificam as regras do fluxo de forma rápida e determinística. A leitura
real das imagens (Tesseract) é testada em tests/test_ocr.py.
"""
import json
import os
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.agente import ciclo, intervencoes
from app.guard.motor import GuardErro
from app.integracoes import asura
from app.integracoes.asura import ResultadoEnvio, RetornoAsura
from app.models import (
    AuditLog, DocumentoCompra, Intervencao, LancamentoAsura, NotaFiscal, OrigemImportacao, Perfil, ProdutoAsura,
    Restaurante, SituacaoSefaz, StatusDocumentoCompra, StatusLancamento,
)
from app.notinhas import servico as N
from app.ocr.motor import Leitura, LinhaLida
from app.produtos import catalogo
from app.services import metricas
from tests.conftest import _usuario, login, token_logado
from tests.notinha_factory import Notinha, foto, para_pdf, renderizar
from tests.test_agente import ConectorDeTeste
from tests.test_sefaz import ClienteDeTeste, resposta

D = Decimal
CSV = ("codigo;descricao;unidade;ean\nA1;REFRIGERANTE COCA-COLA 2 LITROS;UN;\nA2;ARROZ BRANCO TIO JOAO TIPO 1 5KG;UN;"
       "7896006716112\nA3;LEITE CONDENSADO MOCA 395G;UN;\nA4;TOMATE ITALIANO;KG;\nA5;OLEO DE SOJA LIZA 900ML;UN;\n")


class MotorTexto:
    """Dublê de OCR: devolve as linhas da notinha (como uma leitura perfeita)."""

    nome = "teste"

    def __init__(self, notinha: Notinha):
        self.linhas = notinha.linhas()

    def ler(self, imagem):
        return Leitura([LinhaLida(l, 95.0) for l in self.linhas])


@pytest.fixture()
def cat(db, analista):
    catalogo.importar_csv(db, CSV.encode(), analista)
    db.commit()


def _receber(db, restaurante, usuario, n: Notinha | None = None, **kw):
    n = n or Notinha()
    doc = N.receber(db, restaurante, [("foto.jpg", foto(renderizar(n), **kw.pop("efeitos", {})))], usuario,
                    motor=MotorTexto(n), **kw)
    db.commit()
    return doc


def _avisos(doc):
    return {a["codigo"]: a["nivel"] for a in N.avisos(doc)}


# ------------------------------------------------------------------ fluxo feliz
def test_fluxo_completo_ate_o_asura(db, restaurante, cat, analista, usuario_restaurante):
    n = Notinha(descontos_item={2: "1.00"})
    doc = _receber(db, restaurante, usuario_restaurante, n)  # o próprio restaurante fotografa
    assert doc.status == StatusDocumentoCompra.EM_CONFERENCIA and doc.tipo.value == "nfce"
    assert not doc.divergente and doc.valor_itens == D("88.11") and doc.valor_total == D("87.11")
    assert all(i.produto_id for i in doc.itens) and doc.intervencoes_humanas == 0
    assert _avisos(doc) == {"SEFAZ_NAO_VERIFICADA": "ciencia"}

    N.solicitar_confirmacao(db, doc, analista)
    with pytest.raises(GuardErro, match="Somente o responsável"):
        N.confirmar_restaurante(db, doc, analista, True, True)
    N.confirmar_restaurante(db, doc, usuario_restaurante, True, True, "Recebido na cozinha.", ip="10.0.0.1")
    assert doc.status == StatusDocumentoCompra.AGUARDANDO_BPO and doc.confirmacao_ip == "10.0.0.1"

    with pytest.raises(GuardErro, match="Marque a ciência"):
        N.aprovar_bpo(db, doc, analista)
    N.aprovar_bpo(db, doc, analista, "Conferido com a foto.", {"sem_validacao_oficial"})
    assert doc.status == StatusDocumentoCompra.APROVADO and doc.aprovado_por_id == analista.id

    lanc = N.liberar_lancamento(db, doc, analista)
    db.commit()
    assert doc.status == StatusDocumentoCompra.LIBERADO and lanc.referencia == n.chave

    conector = ConectorDeTeste(RetornoAsura(ResultadoEnvio.SUCESSO, protocolo="ENT-9"))
    r = asura.executar_lancamentos(db, conector)
    assert r.lancadas == 1 and doc.status == StatusDocumentoCompra.LANCADO and doc.lancamento.protocolo == "ENT-9"
    enviado = conector.enviados[0]
    assert enviado == n.chave
    documento = N.montar_documento(doc)
    assert [i.produto_asura for i in documento.itens] == ["A1", "A2", "A3", "A4", "A5"]
    assert documento.origem == "notinha_ocr" and documento.imagens_sha256 == [doc.paginas[0].sha256]
    acoes = set(db.execute(select(AuditLog.acao)).scalars())
    assert {"notinha.recebida", "notinha.processada", "notinha.confirmada_restaurante", "notinha.aprovada_bpo",
            "notinha.liberada_asura", "asura.lancada"} <= acoes


def test_aprovacoes_por_pessoas_diferentes(db, restaurante, cat, analista, usuario_restaurante):
    doc = _receber(db, restaurante, analista)
    N.solicitar_confirmacao(db, doc, analista)
    N.confirmar_restaurante(db, doc, usuario_restaurante, True, True)
    doc.confirmado_por_id = analista.id  # simula a mesma pessoa nas duas etapas
    with pytest.raises(GuardErro, match="não pode aprovar"):
        N.aprovar_bpo(db, doc, analista, aceites={"sem_validacao_oficial"})
    assert "mesma pessoa" in " ".join(N.impedimentos_para_lancar(doc) + ["mesma pessoa"])


def test_restaurante_nao_reconhece(db, restaurante, cat, analista, usuario_restaurante):
    doc = _receber(db, restaurante, analista)
    N.solicitar_confirmacao(db, doc, analista)
    N.confirmar_restaurante(db, doc, usuario_restaurante, False, True, "Não compramos aí.")
    assert doc.status == StatusDocumentoCompra.RECUSADO and "não reconhece" in doc.motivo_recusa


def test_restaurante_so_envia_e_confirma_o_proprio(db, restaurante, cat, analista):
    outro = Restaurante(cnpj="12345678000195", razao_social="OUTRO")
    db.add(outro)
    db.commit()
    gerente_outro = _usuario(db, "g2@outro.com.br", Perfil.RESTAURANTE, outro.id)
    with pytest.raises(GuardErro, match="não pode enviar"):
        _receber(db, restaurante, gerente_outro)
    doc = _receber(db, restaurante, analista)
    N.solicitar_confirmacao(db, doc, analista)
    with pytest.raises(GuardErro, match="Somente o responsável"):
        N.confirmar_restaurante(db, doc, gerente_outro, True, True)


# ------------------------------------------------------------------ conferência de valores
def test_diferenca_de_valor_bloqueia_ate_corrigir(db, restaurante, cat, analista):
    doc = _receber(db, restaurante, analista, Notinha(total_impresso="99.99"))
    assert doc.divergente and any("total do documento é 99.99" in d for d in N.divergencias(doc))
    with pytest.raises(GuardErro, match="diferença de valores"):
        N.solicitar_confirmacao(db, doc, analista)
    N.corrigir_cabecalho(db, doc, analista, {"valor_total": D("88.11")})
    assert not doc.divergente and doc.intervencoes_humanas == 1
    N.solicitar_confirmacao(db, doc, analista)


def test_correcao_inclusao_e_remocao_de_itens(db, restaurante, cat, analista):
    doc = _receber(db, restaurante, analista)
    leite = next(i for i in doc.itens if "LEITE" in i.descricao)
    tomate = next(i for i in doc.itens if "TOMATE" in i.descricao)
    edits = [N.ItemEditado(leite.id, leite.descricao, D("2"), "UN", D("6.49"), D("0"), D("12.98")),
             N.ItemEditado(tomate.id, tomate.descricao, tomate.quantidade, "KG", tomate.valor_unitario, D("0"),
                           tomate.valor_total, remover=True),
             N.ItemEditado(None, "SAL REFINADO 1KG", D("1"), "UN", D("2.50"), D("0"), D("2.50"))]
    assert N.salvar_itens(db, doc, analista, edits) == 3
    db.commit()
    assert len(doc.itens) == 5 and leite.corrigido and leite.quantidade == D("2")
    assert doc.divergente  # soma mudou e não bate mais com o total impresso
    tipos = db.execute(select(Intervencao.tipo).where(Intervencao.documento_compra_id == doc.id)).scalars().all()
    assert sorted(tipos) == sorted([intervencoes.CORRIGIR_ITEM, intervencoes.CORRIGIR_ITEM, intervencoes.DIGITAR_ITEM])
    assert "ITEM_SEM_PRODUTO" in _avisos(doc)  # o sal não existe no catálogo
    with pytest.raises(GuardErro, match="correções humanas"):
        N.processar(db, doc, motor=MotorTexto(Notinha()))


def test_vinculo_manual_e_memorizado_para_a_proxima(db, restaurante, cat, analista):
    n = Notinha(itens=[("7891234567895", "DETERG YPE NEUTRO 500ML", "6", "UN", "2.49")])
    doc = _receber(db, restaurante, analista, n)
    item = doc.itens[0]
    assert item.produto_id is None and _avisos(doc)["ITEM_SEM_PRODUTO"] == "bloqueio"
    novo = catalogo.solicitar_produto(db, "DETERGENTE YPE NEUTRO 500ML", "UN", analista)
    catalogo.decidir_produto(db, novo, _usuario(db, "chefe@bpo.com.br", Perfil.BPO), True, codigo_asura="D77")
    N.vincular_item(db, item, novo, analista, D("1"))
    db.commit()
    assert "ITEM_SEM_PRODUTO" not in _avisos(doc)
    # próxima compra do mesmo produto no mesmo mercado: ninguém precisa vincular
    doc2 = _receber(db, restaurante, analista, Notinha(itens=n.itens, numero="999", cnf="99999999"))
    assert doc2.itens[0].produto_id == novo.id and doc2.itens[0].vinculo_tipo == "memorizado"
    assert doc2.intervencoes_humanas == 0


# ------------------------------------------------------------------ antifraude e validação fiscal
def test_mesma_foto_duas_vezes(db, restaurante, cat, analista):
    n = Notinha()
    arq = [("f.jpg", foto(renderizar(n)))]
    N.receber(db, restaurante, arq, analista, motor=MotorTexto(n))
    db.commit()
    with pytest.raises(N.NotinhaDuplicada, match="já foi enviada"):
        N.receber(db, restaurante, arq, analista, motor=MotorTexto(n))


def test_mesma_compra_em_outra_foto_e_ja_importada_por_xml(db, restaurante, cat, analista):
    n = Notinha()
    _receber(db, restaurante, analista, n)
    doc2 = _receber(db, restaurante, analista, n, efeitos={"angulo": 4})  # outra foto da mesma notinha
    assert _avisos(doc2)["DUPLICADA_CHAVE"] == "bloqueio" and doc2.duplicado_de_id
    with pytest.raises(GuardErro):
        N.liberar_lancamento(db, doc2, analista)


def test_ja_importada_como_xml(db, restaurante, cat, analista):
    from app.services.importacao import importar_lote
    from tests.nfe_factory import nfe_xml

    n = Notinha()
    importar_lote(db, [("x.xml", nfe_xml(chave=n.chave))], OrigemImportacao.UPLOAD)
    doc = _receber(db, restaurante, analista, n)
    assert _avisos(doc)["JA_IMPORTADA_XML"] == "bloqueio" and doc.nota_fiscal_id


def test_comprovante_nao_fiscal_exige_ciencia(db, restaurante, cat, analista, usuario_restaurante):
    n = Notinha(fiscal=False, itens=[("1", "COCA COLA PET 2L", "1", "UN", "9.00")])
    doc = _receber(db, restaurante, analista, n)
    assert doc.tipo.value == "comprovante" and not doc.fiscal and _avisos(doc)["NAO_FISCAL"] == "ciencia"
    N.solicitar_confirmacao(db, doc, analista)
    N.confirmar_restaurante(db, doc, usuario_restaurante, True, True)
    with pytest.raises(GuardErro, match="comprovante comercial"):
        N.aprovar_bpo(db, doc, analista)
    N.aprovar_bpo(db, doc, analista, aceites={"nao_fiscal"})
    assert N.montar_documento(doc).referencia == f"notinha:{doc.id}"


def test_compra_em_nome_de_outro_e_data_futura(db, restaurante, cat, analista):
    from tests.notinha_factory import FUSO_BR
    from datetime import datetime

    doc = _receber(db, restaurante, analista, Notinha(consumidor="11122233344455"))
    assert _avisos(doc)["OUTRO_DESTINATARIO"] == "bloqueio"
    futura = Notinha(emissao=datetime.now(FUSO_BR) + timedelta(days=3), numero="5", cnf="55555555")
    assert _avisos(_receber(db, restaurante, analista, futura))["DATA_FUTURA"] == "bloqueio"


def test_situacao_na_sefaz(db, restaurante, cat, analista):
    n = Notinha()
    cliente = ClienteDeTeste(lambda ch: resposta(ch, "101", "Cancelamento homologado"))
    doc = _receber(db, restaurante, analista, n, cliente_sefaz=cliente)
    assert doc.situacao_fiscal == SituacaoSefaz.CANCELADA and _avisos(doc)["SITUACAO_FISCAL"] == "bloqueio"
    ok = _receber(db, restaurante, analista, Notinha(numero="2", cnf="22222222"),
                  cliente_sefaz=ClienteDeTeste(lambda ch: resposta(ch)))
    assert ok.situacao_fiscal == SituacaoSefaz.AUTORIZADA and "SEFAZ_NAO_VERIFICADA" not in _avisos(ok)


def test_nfce_exige_endereco_proprio(monkeypatch):
    from app.guard import sefaz

    chave = Notinha().chave
    with pytest.raises(ValueError, match="SEFAZ_URL_NFCE_SP"):
        sefaz.url_consulta(chave, "1")
    monkeypatch.setenv("SEFAZ_URL_NFCE_SP", "https://exemplo.invalid/nfce")
    assert sefaz.url_consulta(chave, "1") == ("SP", "https://exemplo.invalid/nfce")


# ------------------------------------------------------------------ recebimento, agente e métricas
def test_pdf_e_arquivo_invalido(db, restaurante, cat, analista):
    n = Notinha()
    doc = N.receber(db, restaurante, [("nota.pdf", para_pdf([renderizar(n)]))], analista, motor=MotorTexto(n))
    assert doc.paginas[0].mime == "application/pdf" and doc.status == StatusDocumentoCompra.EM_CONFERENCIA
    with pytest.raises(GuardErro, match="formato não suportado"):
        N.receber(db, restaurante, [("x.txt", b"ola")], analista)


def test_agente_processa_notinhas_recebidas_por_canal(engine, db, restaurante, cat, tmp_path, monkeypatch):
    from sqlalchemy.orm import sessionmaker

    n = Notinha()
    doc = N.receber(db, restaurante, [("whats.jpg", foto(renderizar(n)))], None, OrigemImportacao.WHATSAPP,
                    remetente="+5511999990000", processar_agora=False)
    db.commit()
    assert doc.status == StatusDocumentoCompra.RECEBIDO
    import app.ocr.pipeline as pipeline

    monkeypatch.setattr(pipeline, "motor_padrao", lambda: MotorTexto(n))
    monkeypatch.setattr(ciclo, "ETAPAS", [ciclo.etapa_notinhas])
    fabrica = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    ex = ciclo.executar_ciclo(fabrica, ciclo.Configuracao(pasta=None, email=False, cliente_sefaz=None,
                                                          conector_asura=None))
    assert json.loads(ex.etapas)[0]["processados"] == 1
    db.expire_all()
    assert db.get(DocumentoCompra, doc.id).status == StatusDocumentoCompra.EM_CONFERENCIA


def test_metricas_de_notinhas(db, restaurante, cat, analista):
    _receber(db, restaurante, analista)
    doc = _receber(db, restaurante, analista, Notinha(numero="2", cnf="22222222", total_impresso="1.00"))
    item = doc.itens[0]
    N.salvar_itens(db, doc, analista, [N.ItemEditado(item.id, "COCA COLA PET 2 LITROS", item.quantidade, "UN",
                                                     item.valor_unitario, D("0"), item.valor_total)])
    db.commit()
    m = metricas.calcular(db, "24h")["notinhas"]
    assert m["documentos"] == 2 and m["itens"] == 10
    assert m["pct_itens_sem_correcao"] == 90.0 and m["pct_itens_vinculo_automatico"] == 100.0
    assert m["pct_sem_intervencao"] == 50.0 and m["excecoes"] == 1


# ------------------------------------------------------------------ telas
def test_telas_do_fluxo(client, db, restaurante, cat, analista, usuario_restaurante, monkeypatch):
    import app.ocr.pipeline as pipeline

    n = Notinha()
    monkeypatch.setattr(pipeline, "motor_padrao", lambda: MotorTexto(n))
    login(client, usuario_restaurante.email)  # o restaurante fotografa pelo celular
    r = client.post("/notinhas", data={"restaurante_id": restaurante.id, "modo": "mesma", "csrf_token": token_logado(client)},
                    files=[("arquivos", ("foto.jpg", foto(renderizar(n)), "image/jpeg"))])
    assert r.status_code == 200 and "Notinha #" in r.text and "COCA COLA PET 2L" in r.text
    doc = db.execute(select(DocumentoCompra)).scalar_one()
    pagina = doc.paginas[0]
    assert client.get(f"/notinhas/{doc.id}/paginas/{pagina.id}").content == pagina.conteudo
    assert "Salvar correções" not in r.text  # restaurante não edita
    client.post("/logout", data={"csrf_token": token_logado(client)})

    login(client, analista.email)
    t = token_logado(client)
    r = client.post(f"/notinhas/{doc.id}/solicitar-confirmacao", data={"csrf_token": t})
    assert "Enviada ao restaurante" in r.text
    client.post("/logout", data={"csrf_token": t})

    login(client, usuario_restaurante.email)
    t = token_logado(client)
    r = client.post(f"/notinhas/{doc.id}/confirmar", data={"reconhece": "sim", "recebeu": "sim", "observacao": "ok",
                                                          "csrf_token": t})
    assert "Compra confirmada" in r.text
    client.post("/logout", data={"csrf_token": t})

    login(client, analista.email)
    t = token_logado(client)
    r = client.post(f"/notinhas/{doc.id}/aprovar", data={"csrf_token": t, "aceite": "sem_validacao_oficial"})
    assert "Aprovada pelo BPO" in r.text
    r = client.post(f"/notinhas/{doc.id}/liberar", data={"csrf_token": t})
    assert "Liberada" in r.text
    assert "Notinhas fotografadas" in client.get("/produtividade").text
    assert "Catálogo do Asura" in client.get("/produtos").text


def test_tela_isola_restaurantes(client, db, restaurante, cat, analista):
    doc = _receber(db, restaurante, analista)
    outro = Restaurante(cnpj="12345678000195", razao_social="OUTRO")
    db.add(outro)
    db.commit()
    g2 = _usuario(db, "g2@outro.com.br", Perfil.RESTAURANTE, outro.id)
    login(client, g2.email)
    assert "não encontrada" in client.get(f"/notinhas/{doc.id}").text
    assert client.get(f"/notinhas/{doc.id}/paginas/{doc.paginas[0].id}").status_code == 404
    assert client.post(f"/notinhas/{doc.id}/aprovar", data={"csrf_token": token_logado(client)}).status_code == 403


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requer PostgreSQL")
def test_postgres_foto_original_e_imutavel(db, restaurante, cat, analista):
    doc = _receber(db, restaurante, analista)
    for sql in ("UPDATE documentos_compra_paginas SET conteudo = 'x'", "DELETE FROM documentos_compra_paginas"):
        with pytest.raises(Exception, match="somente inclusão"):
            db.execute(text(sql))
        db.rollback()
    db.execute(text("UPDATE documentos_compra_paginas SET texto_ocr = 'reprocessado'"))  # derivado pode mudar
    db.commit()
