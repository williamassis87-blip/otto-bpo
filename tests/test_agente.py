"""Agente operacional: intervenções, ciclo, entrada no Asura e métricas.

O conector do Asura usado aqui é um dublê de teste: nenhum conector oficial
existe ainda (regra 5). As notas são colocadas em APROVADA diretamente no teste
para exercitar a esteira de lançamento; no sistema real só a Fase 4
(confirmação do restaurante + aprovação do BPO) leva uma nota a esse status.
"""
import json
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import guard
from app.agente import ciclo, intervencoes
from app.integracoes import asura
from app.integracoes.asura import ResultadoEnvio, RetornoAsura
from app.models import (
    AuditLog, ExecucaoAgente, Intervencao, LancamentoAsura, NotaFiscal, OrigemImportacao, SituacaoSefaz,
    StatusLancamento, StatusNota,
)
from app.services import metricas
from app.services.importacao import importar_lote
from tests.conftest import login, token_logado
from tests.nfe_factory import nfe_xml
from tests.test_sefaz import ClienteDeTeste, resposta


class ConectorDeTeste:
    nome = "teste"

    def __init__(self, *retornos, consulta=None):
        self.retornos = list(retornos)
        self.consulta = consulta
        self.enviados = []

    def lancar(self, doc):
        self.enviados.append(doc.chave_acesso)
        r = self.retornos.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def consultar_por_chave(self, chave):
        return self.consulta(chave) if callable(self.consulta) else self.consulta


def _importar(db, *xmls, origem=OrigemImportacao.UPLOAD, usuario=None):
    r = importar_lote(db, [(f"n{i}.xml", x) for i, x in enumerate(xmls)], origem, usuario)
    return [db.get(NotaFiscal, a.nota_id) for a in r.arquivos if a.nota_id]


def _aprovada(db, numero="1", cnf="12345678"):
    """Nota pronta para o Asura (status de aprovação forçado no teste, ver docstring)."""
    (nota,) = _importar(db, nfe_xml(numero=numero, cnf=cnf))
    nota.sefaz_situacao = SituacaoSefaz.AUTORIZADA
    for o in nota.ocorrencias:
        o.resolvida, o.superada = True, True
    nota.status = StatusNota.APROVADA
    db.commit()
    return nota


SUCESSO = RetornoAsura(ResultadoEnvio.SUCESSO, protocolo="ASU-1", mensagem="ok")


# ------------------------------------------------------------------ intervenções
def test_importacao_mede_tempo_e_nao_e_intervencao(db, restaurante, analista):
    (nota,) = _importar(db, nfe_xml(), usuario=analista)
    assert nota.processamento_ms >= 1 and nota.intervencoes_humanas == 0
    assert db.execute(select(Intervencao)).first() is None


def test_acoes_humanas_contam_como_intervencao(db, restaurante, analista):
    (nota,) = _importar(db, nfe_xml(vnf="999.99"))
    assert nota.passou_quarentena
    oc = next(o for o in nota.ocorrencias if o.codigo == "TOTAL_NOTA_DIVERGENTE")
    guard.resolver_ocorrencia(db, oc, analista, "Fornecedor confirmou o valor por e-mail.")
    guard.liberar_quarentena(db, nota, analista)
    db.commit()
    assert nota.intervencoes_humanas == 2 and nota.primeira_intervencao_em is not None
    tipos = db.execute(select(Intervencao.tipo).order_by(Intervencao.id)).scalars().all()
    assert tipos == [intervencoes.RESOLVER_OCORRENCIA, intervencoes.LIBERAR_QUARENTENA]
    guard.analisar(db, nota)  # rotina automática não conta
    db.commit()
    assert nota.intervencoes_humanas == 2


# ------------------------------------------------------------------ ciclo do agente
def _cfg(tmp_path, **kw):
    base = dict(pasta=tmp_path, email=False, cliente_sefaz=None, conector_asura=None)
    base.update(kw)
    return ciclo.Configuracao(**base)


def test_ciclo_completo_coleta_analisa_e_consulta(engine, db, restaurante, tmp_path):
    for i in range(3):
        (tmp_path / f"nota{i}.xml").write_bytes(nfe_xml(numero=str(i + 1), cnf=f"5555555{i}"))
    import os
    for p in tmp_path.glob("*.xml"):
        os.utime(p, (p.stat().st_atime - 60, p.stat().st_mtime - 60))  # "arquivo terminou de chegar"
    cliente = ClienteDeTeste(*[lambda ch: resposta(ch)] * 3)
    fabrica = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    ex = ciclo.executar_ciclo(fabrica, _cfg(tmp_path, cliente_sefaz=cliente))

    etapas = {e["etapa"]: e for e in json.loads(ex.etapas)}
    assert etapas["coletar_pasta"]["processados"] == 3
    assert etapas["coletar_email"]["pulada"] and etapas["lancar_asura"]["pulada"]
    assert etapas["consultar_sefaz"]["processados"] == 3 and len(cliente.chamadas) == 3
    assert ex.sucesso and ex.processados >= 6
    db.expire_all()
    notas = db.execute(select(NotaFiscal)).scalars().all()
    assert len(notas) == 3 and all(n.sefaz_situacao == SituacaoSefaz.AUTORIZADA for n in notas)
    assert all(n.intervencoes_humanas == 0 and n.origem == OrigemImportacao.PASTA for n in notas)
    assert list((tmp_path / "processados").glob("*/nota0.xml"))  # processados/<data>/
    assert db.execute(select(ExecucaoAgente)).scalar_one().id == ex.id


def test_etapa_com_defeito_nao_para_o_agente(engine, restaurante, tmp_path, monkeypatch):
    def quebrada(db, cfg):
        raise RuntimeError("disco cheio")

    monkeypatch.setattr(ciclo, "ETAPAS", [quebrada, ciclo.etapa_analisar])
    fabrica = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    ex = ciclo.executar_ciclo(fabrica, _cfg(tmp_path))
    etapas = json.loads(ex.etapas)
    assert etapas[0]["erros"] == 1 and "disco cheio" in etapas[0]["mensagem"]
    assert etapas[1]["etapa"] == "analisar" and not ex.sucesso


def test_agente_analisa_notas_antigas_pendentes(engine, db, restaurante, tmp_path):
    (nota,) = _importar(db, nfe_xml())
    nota.status = StatusNota.RECEBIDA  # como uma nota importada antes da Fase 3
    db.commit()
    fabrica = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    ciclo.executar_ciclo(fabrica, _cfg(tmp_path))
    db.refresh(nota)
    assert nota.status == StatusNota.AGUARDANDO_RESTAURANTE


# ------------------------------------------------------------------ entrada no Asura
def test_lanca_aprovada_uma_unica_vez(db, restaurante):
    nota = _aprovada(db)
    conector = ConectorDeTeste(SUCESSO)
    r = asura.executar_lancamentos(db, conector)
    assert r.lancadas == 1 and nota.status == StatusNota.LANCADA and nota.concluida_em is not None
    assert nota.lancamento.protocolo == "ASU-1" and nota.lancamento.tentativas == 1
    assert asura.executar_lancamentos(db, conector).processadas == 0
    assert conector.enviados == [nota.chave_acesso]
    acoes = db.execute(select(AuditLog.acao)).scalars().all()
    assert acoes.index("asura.envio_iniciado") < acoes.index("asura.lancada")


def test_portao_impede_lancamento_sem_requisitos(db, restaurante):
    nota = _aprovada(db)
    nota.sefaz_situacao = SituacaoSefaz.NAO_VERIFICADA
    db.commit()
    (outra,) = _importar(db, nfe_xml(numero="2", cnf="22222222"))  # aguardando restaurante
    conector = ConectorDeTeste()
    r = asura.executar_lancamentos(db, conector)
    assert r.impedidas == 1 and conector.enviados == []
    assert nota.status == StatusNota.APROVADA and outra.status == StatusNota.AGUARDANDO_RESTAURANTE
    assert any("SEFAZ" in p for p in asura.impedimentos_para_lancar(nota))


def test_rejeicao_vira_excecao_e_humano_reenvia(db, restaurante, analista):
    nota = _aprovada(db)
    conector = ConectorDeTeste(RetornoAsura(ResultadoEnvio.REJEITADO, mensagem="Fornecedor sem cadastro no Asura"),
                               SUCESSO)
    asura.executar_lancamentos(db, conector)
    assert nota.lancamento.status == StatusLancamento.REJEITADO and nota.status == StatusNota.APROVADA
    assert metricas.pendencias_agora(db)["lancamentos_com_problema"] == 1
    assert asura.executar_lancamentos(db, conector).processadas == 0  # rejeitada não é reenviada sozinha
    asura.tratar_lancamento(db, nota.lancamento, analista, "reenviar", "Fornecedor cadastrado no Asura hoje.")
    db.commit()
    asura.executar_lancamentos(db, conector)
    assert nota.status == StatusNota.LANCADA and nota.intervencoes_humanas == 1


def test_falha_antes_do_envio_tenta_de_novo(db, restaurante):
    nota = _aprovada(db)
    conector = ConectorDeTeste(RetornoAsura(ResultadoEnvio.NAO_ENVIADO, mensagem="sem conexão"), SUCESSO)
    asura.executar_lancamentos(db, conector)
    assert nota.lancamento.status == StatusLancamento.ERRO
    asura.executar_lancamentos(db, conector)
    assert nota.status == StatusNota.LANCADA and nota.lancamento.tentativas == 2


def test_resposta_incerta_nunca_reenvia_sem_reconciliar(db, restaurante, analista):
    nota = _aprovada(db)
    conector = ConectorDeTeste(TimeoutError("sem resposta"), consulta=None)
    asura.executar_lancamentos(db, conector)
    assert nota.lancamento.status == StatusLancamento.INCERTO and "TimeoutError" in nota.lancamento.erro
    for _ in range(3):
        asura.executar_lancamentos(db, conector)
    assert conector.enviados == [nota.chave_acesso]  # nunca mandou de novo
    with pytest.raises(guard.GuardErro):
        asura.tratar_lancamento(db, nota.lancamento, analista, "ja_lancada", "curto")
    asura.tratar_lancamento(db, nota.lancamento, analista, "ja_lancada", "Conferido no Asura: entrada nº 4471.")
    db.commit()
    assert nota.status == StatusNota.LANCADA and nota.lancamento.protocolo.startswith("manual:")


def test_reconciliacao_automatica_apos_queda(db, restaurante):
    nota = _aprovada(db)
    # simula queda do agente logo depois de gravar ENVIANDO (antes da resposta do Asura)
    db.add(LancamentoAsura(nota=nota, referencia=nota.chave_acesso, chave_acesso=nota.chave_acesso, status=StatusLancamento.ENVIANDO, tentativas=1))
    db.commit()
    conector = ConectorDeTeste(consulta=RetornoAsura(ResultadoEnvio.SUCESSO, protocolo="ASU-77"))
    r = asura.executar_lancamentos(db, conector)
    assert r.reconciliadas == 1 and conector.enviados == []
    assert nota.status == StatusNota.LANCADA and nota.lancamento.protocolo == "ASU-77"

    outra = _aprovada(db, numero="2", cnf="22222222")
    db.add(LancamentoAsura(nota=outra, referencia=outra.chave_acesso, chave_acesso=outra.chave_acesso, status=StatusLancamento.ENVIANDO, tentativas=1))
    db.commit()
    conector = ConectorDeTeste(SUCESSO, consulta=RetornoAsura(ResultadoEnvio.NAO_ENVIADO))
    asura.executar_lancamentos(db, conector)
    assert outra.status == StatusNota.LANCADA and conector.enviados == [outra.chave_acesso]


def test_documento_de_entrada(db, restaurante):
    nota = _aprovada(db)
    doc = asura.montar_documento(nota)
    assert doc.restaurante_cnpj == restaurante.cnpj and doc.valor_total == nota.valor_total
    assert [i.codigo_fornecedor for i in doc.itens] == ["7894900011517", "7891000100103"]
    assert doc.xml_original == nota.xml.conteudo and "xml_original" not in doc.resumo()


# ------------------------------------------------------------------ métricas
def test_metricas(db, restaurante, analista):
    _importar(db, nfe_xml(numero="1"), nfe_xml(numero="2", cnf="22222222"), origem=OrigemImportacao.EMAIL)
    (quarentena,) = _importar(db, nfe_xml(numero="3", cnf="33333333", vnf="1.00"))
    importar_lote(db, [("lixo.xml", b"<nao-e-xml")], OrigemImportacao.PASTA)
    oc = next(o for o in quarentena.ocorrencias if o.codigo == "TOTAL_NOTA_DIVERGENTE")
    guard.resolver_ocorrencia(db, oc, analista, "Valor conferido com o fornecedor.")
    passou = db.execute(select(NotaFiscal).where(NotaFiscal.numero == "1")).scalar_one()
    guard.bloquear_nota(db, passou, analista, "Restaurante não reconheceu a compra.")  # erro de decisão
    db.commit()

    m = metricas.calcular(db, "24h")
    assert m["notas"] == 3 and m["notas_por_hora"] == round(3 / 24, 1) and m["pico_por_hora"] >= 1
    assert m["sem_intervencao"] == 1 and m["pct_sem_intervencao"] == 33.3
    assert m["tempo_medio_ms"] > 0 and m["capacidade_por_hora"] > 0
    assert m["erros"]["arquivos_ilegiveis"] == 1 and m["erros"]["erros_de_decisao"] == 1
    assert m["erros"]["arquivos_recebidos"] == 4 and m["pct_erros"] == 50.0
    assert m["pct_canal_automatico"] == 66.7
    assert dict(m["intervencoes_por_tipo"]) == {"Resolver ocorrência": 1, "Bloquear nota": 1}
    assert m["pendencias"]["quarentena"] == 1 and m["pendencias"]["excecoes"] == 1
    assert m["pendencias"]["aguardando_restaurante"] == 1
    assert m["tempo_medio_ciclo_horas"] is not None and m["concluidas"] == 1
    antigo = metricas.calcular(db, "24h", fim=m["fim"] - timedelta(days=2))
    assert antigo["notas"] == 0 and antigo["pct_sem_intervencao"] is None


def test_nota_em_quarentena_nao_conta_como_sem_intervencao(db, restaurante):
    _importar(db, nfe_xml(numero="1"), nfe_xml(numero="2", cnf="22222222", tp_amb="2"))
    m = metricas.calcular(db, "24h")
    assert m["sem_intervencao"] == 1 and m["pct_sem_intervencao"] == 50.0


def test_arquivo_invalido_nao_e_falha_do_agente(engine, restaurante, tmp_path):
    import os

    arquivo = tmp_path / "quebrado.xml"
    arquivo.write_bytes(b"<NFe>quebrado")
    os.utime(arquivo, (0, 0))
    fabrica = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    ex = ciclo.executar_ciclo(fabrica, _cfg(tmp_path))
    assert ex.sucesso and ex.erros == 0
    with fabrica() as db:
        m = metricas.calcular(db, "24h")
    assert m["erros"]["arquivos_ilegiveis"] == 1 and m["erros"]["falhas_tecnicas"] == 0


def test_tela_e_api_de_produtividade(client, db, restaurante, analista, usuario_restaurante):
    _importar(db, nfe_xml())
    login(client, analista.email)
    html = client.get("/produtividade?periodo=7d").text
    for texto in ("Notas processadas por hora", "Processadas sem intervenção", "Tempo médio por nota", "Erros",
                  "Pendentes de intervenção humana", "Agente parado"):
        assert texto in html
    assert 'href="/produtividade"' in html
    api = client.get("/api/v1/metricas?periodo=30d").json()
    assert api["notas"] == 1 and api["pct_sem_intervencao"] == 100.0 and api["agente"]["ativo"] is False
    client.post("/logout", data={"csrf_token": token_logado(client)})
    login(client, usuario_restaurante.email)
    assert client.get("/produtividade").status_code == 403


def test_tratar_lancamento_pela_tela(client, db, restaurante, analista):
    nota = _aprovada(db)
    asura.executar_lancamentos(db, ConectorDeTeste(RetornoAsura(ResultadoEnvio.REJEITADO, mensagem="CFOP inválido")))
    login(client, analista.email)
    assert "Lançamentos no Asura com problema" in client.get("/conferencia").text
    r = client.post(f"/notas/{nota.id}/lancamento", data={"acao": "reenviar", "observacao": "CFOP corrigido no Asura.",
                                                         "csrf_token": token_logado(client)})
    assert "Lançamento tratado" in r.text
    db.expire_all()
    assert db.get(LancamentoAsura, nota.lancamento.id).status == StatusLancamento.PENDENTE


@pytest.mark.skipif(not __import__("os").getenv("TEST_DATABASE_URL"), reason="requer PostgreSQL")
def test_postgres_intervencoes_sao_imutaveis(db, restaurante, analista):
    from sqlalchemy import text

    (nota,) = _importar(db, nfe_xml(tp_amb="2"))
    guard.bloquear_nota(db, nota, analista, "XML de homologação recebido por engano.")
    db.commit()
    for sql in ("UPDATE intervencoes SET tipo='x'", "DELETE FROM intervencoes"):
        with pytest.raises(Exception, match="somente inclusão"):
            db.execute(text(sql))
        db.rollback()
