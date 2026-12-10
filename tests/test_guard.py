"""BPO Guard (Fase 3): regras, classificação, quarentena, resolução e bloqueio."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app import guard
from app.guard.motor import REGRAS, Achado, regra
from app.models import (
    AuditLog, Fornecedor, NivelRisco, NotaFiscal, OrigemImportacao, Restaurante, StatusNota,
)
from app.services.importacao import importar_lote
from tests.nfe_factory import FUSO_BR, montar_chave, nfe_xml


def _importar(db, *xmls, usuario=None):
    r = importar_lote(db, [(f"n{i}.xml", x) for i, x in enumerate(xmls)], OrigemImportacao.UPLOAD, usuario)
    return [db.get(NotaFiscal, a.nota_id) if a.nota_id else None for a in r.arquivos]


def _codigos(nota, pendentes=False):
    return {o.codigo for o in nota.ocorrencias if not (pendentes and o.resolvida)}


def _acoes(db):
    db.expire_all()
    return [a for a in db.execute(select(AuditLog.acao)).scalars()]


def _homologar_todos(db):
    for f in db.execute(select(Fornecedor)).scalars():
        f.homologado = True
    db.commit()


# ------------------------------------------------------------------ classificação básica
def test_nota_normal_segue_para_restaurante(db, restaurante):
    (nota,) = _importar(db, nfe_xml())
    assert nota.status == StatusNota.AGUARDANDO_RESTAURANTE
    assert _codigos(nota) == {"FORNECEDOR_NAO_HOMOLOGADO", "SEFAZ_NAO_VERIFICADA"}
    assert nota.nivel_risco == NivelRisco.MEDIO and nota.analisada_em is not None
    assert "guard.analise" in _acoes(db)


def test_reanalise_nao_duplica_e_supera_condicao_que_sumiu(db, restaurante, analista):
    (nota,) = _importar(db, nfe_xml())
    guard.analisar(db, nota, analista)
    db.commit()
    assert len(nota.ocorrencias) == 2  # nada duplicado
    _homologar_todos(db)
    r = guard.analisar(db, nota, analista)
    db.commit()
    forn = next(o for o in nota.ocorrencias if o.codigo == "FORNECEDOR_NAO_HOMOLOGADO")
    assert forn.resolvida and forn.superada and forn.resolvida_por_id is None
    assert [o.id for o in r.superadas] == [forn.id]
    # a próxima nota do mesmo fornecedor já não tem a ocorrência
    (outra,) = _importar(db, nfe_xml(numero="77"))
    assert "FORNECEDOR_NAO_HOMOLOGADO" not in _codigos(outra)


# ------------------------------------------------------------------ integridade
def test_ambiente_homologacao_e_impeditivo(db, restaurante, analista):
    (nota,) = _importar(db, nfe_xml(tp_amb="2"))
    assert nota.status == StatusNota.QUARENTENA and nota.nivel_risco == NivelRisco.CRITICO
    oc = next(o for o in nota.ocorrencias if o.codigo == "AMBIENTE_HOMOLOGACAO")
    with pytest.raises(guard.GuardErro, match="impeditiva"):
        guard.resolver_ocorrencia(db, oc, analista, "Verifiquei e está tudo certo com a nota.")
    db.rollback()
    guard.bloquear_nota(db, nota, analista, "XML de homologação, sem valor fiscal.")
    db.commit()
    assert nota.status == StatusNota.BLOQUEADA and nota.bloqueada_por_id == analista.id
    assert "guard.nota_bloqueada" in _acoes(db)


def test_emissao_futura_e_antiga(db, restaurante):
    agora_br = datetime.now(FUSO_BR).replace(microsecond=0)
    futura, antiga = _importar(db, nfe_xml(numero="1", emissao=agora_br + timedelta(days=3)),
                               nfe_xml(numero="2", emissao=agora_br - timedelta(days=90), cnf="22222222"))
    assert "EMISSAO_FUTURA" in _codigos(futura) and futura.status == StatusNota.QUARENTENA
    assert "EMISSAO_ANTIGA" in _codigos(antiga) and antiga.status == StatusNota.AGUARDANDO_RESTAURANTE


def test_finalidade_e_tipo_de_operacao(db, restaurante):
    dev, entrada = _importar(db, nfe_xml(numero="1", fin_nfe="4"), nfe_xml(numero="2", tp_nf="0", cnf="22222222"))
    assert "FINALIDADE_ESPECIAL" in _codigos(dev)
    assert "NOTA_DE_ENTRADA" in _codigos(entrada)


def test_chave_com_ano_mes_diferente_da_emissao(db, restaurante):
    chave = montar_chave(aamm="2001", numero="1234")
    (nota,) = _importar(db, nfe_xml(chave=chave))
    textos = [o.descricao for o in nota.ocorrencias if o.codigo == "CHAVE_INCONSISTENTE"]
    assert any("Ano/mês na chave" in t for t in textos)
    assert nota.status == StatusNota.QUARENTENA


def test_destinatario_cadastrado_depois_e_vinculado_na_liberacao(db, analista):
    (nota,) = _importar(db, nfe_xml(dest_cnpj="99888777000166"))
    assert nota.status == StatusNota.QUARENTENA and nota.restaurante_id is None
    rest = Restaurante(cnpj="99888777000166", razao_social="NOVO CLIENTE LTDA")
    db.add(rest)
    db.commit()
    r = guard.liberar_quarentena(db, nota, analista)
    db.commit()
    assert r.liberada and nota.restaurante_id == rest.id
    assert nota.status == StatusNota.AGUARDANDO_RESTAURANTE and nota.quarentena_liberada_por_id == analista.id
    dest = next(o for o in nota.ocorrencias if o.codigo == "DESTINATARIO_DESCONHECIDO")
    assert dest.superada


# ------------------------------------------------------------------ valores
def test_total_da_nota_divergente(db, restaurante):
    (nota,) = _importar(db, nfe_xml(vnf="999.99"))
    assert "TOTAL_NOTA_DIVERGENTE" in _codigos(nota) and nota.status == StatusNota.QUARENTENA


def test_soma_dos_itens_e_item_divergentes(db, restaurante):
    xml = nfe_xml().replace(b"<vProd>204.00</vProd>", b"<vProd>210.00</vProd>", 1)  # 24 x 8,50 = 204,00
    (nota,) = _importar(db, xml)
    assert {"ITEM_VALOR_DIVERGENTE", "SOMA_ITENS_DIVERGENTE"} <= _codigos(nota)
    item = next(o for o in nota.ocorrencias if o.codigo == "ITEM_VALOR_DIVERGENTE")
    assert item.referencia == "item:1" and "R$ 204,00" in item.descricao


def test_frete_dos_itens_diferente_do_total(db, restaurante):
    xml = nfe_xml().replace(b"<vFrete>15.00</vFrete><indTot>", b"<indTot>", 1)  # tira o frete do item
    (nota,) = _importar(db, xml)
    oc = next(o for o in nota.ocorrencias if o.codigo == "TOTAL_COMPONENTE_DIVERGENTE")
    assert oc.referencia == "frete"


def test_diferenca_dentro_da_tolerancia_passa(db, restaurante):
    (nota,) = _importar(db, nfe_xml(vnf="287.71"))  # 1 centavo
    assert "TOTAL_NOTA_DIVERGENTE" not in _codigos(nota)


# ------------------------------------------------------------------ duplicidade
def test_mesma_serie_e_numero_com_outra_chave(db, restaurante):
    _, segunda = _importar(db, nfe_xml(numero="500"), nfe_xml(numero="500", cnf="87654321"))
    assert "POSSIVEL_DUPLICIDADE" in _codigos(segunda) and segunda.status == StatusNota.QUARENTENA


def test_mesmo_valor_no_mesmo_dia(db, restaurante):
    primeira, segunda = _importar(db, nfe_xml(numero="600"), nfe_xml(numero="601", cnf="87654321"))
    oc = next(o for o in segunda.ocorrencias if o.codigo == "POSSIVEL_DUPLICIDADE_VALOR")
    assert oc.nivel == NivelRisco.MEDIO and oc.referencia == f"nota:{primeira.id}"


def test_xml_divergente_mesma_chave_nao_reabre_nota_bloqueada(db, restaurante, analista):
    (nota,) = _importar(db, nfe_xml())
    guard.bloquear_nota(db, nota, analista, "Restaurante não reconhece a compra.")
    db.commit()
    _importar(db, nfe_xml(itens=[("1", "WHISKY", "UN", "10", "199.90")]))
    db.refresh(nota)
    assert nota.status == StatusNota.BLOQUEADA
    assert "XML_DIVERGENTE_MESMA_CHAVE" in _codigos(nota)


# ------------------------------------------------------------------ histórico
def _historico(db, n=3):
    for i in range(n):
        _importar(db, nfe_xml(numero=str(100 + i), cnf=f"1000000{i}",
                              itens=[("COCA2L", "COCA-COLA PET 2L", "UN", str(24 + i), "8.50")]))
    _homologar_todos(db)


def test_preco_muito_acima_da_media_vai_para_quarentena(db, restaurante):
    _historico(db)
    (nota,) = _importar(db, nfe_xml(numero="200", itens=[("COCA2L", "COCA-COLA PET 2L", "UN", "24", "15.00")]))
    oc = next(o for o in nota.ocorrencias if o.codigo == "PRECO_FORA_DA_FAIXA")
    assert oc.nivel == NivelRisco.ALTO and "76%" in oc.descricao
    assert nota.status == StatusNota.QUARENTENA


def test_preco_moderadamente_acima_e_risco_medio(db, restaurante):
    _historico(db)
    (nota,) = _importar(db, nfe_xml(numero="201", itens=[("COCA2L", "COCA-COLA PET 2L", "UN", "24", "11.00")]))
    oc = next(o for o in nota.ocorrencias if o.codigo == "PRECO_FORA_DA_FAIXA")
    assert oc.nivel == NivelRisco.MEDIO and nota.status == StatusNota.AGUARDANDO_RESTAURANTE


def test_quantidade_fora_do_historico_e_item_novo(db, restaurante):
    _historico(db)
    (nota,) = _importar(db, nfe_xml(numero="202", itens=[("COCA2L", "COCA-COLA PET 2L", "UN", "500", "8.50"),
                                                          ("WHISKY12", "WHISKY 12 ANOS", "UN", "2", "199.90")]))
    qtd = next(o for o in nota.ocorrencias if o.codigo == "QUANTIDADE_FORA_DO_HISTORICO")
    novo = next(o for o in nota.ocorrencias if o.codigo == "ITEM_NUNCA_COMPRADO")
    assert qtd.nivel == NivelRisco.ALTO and novo.nivel == NivelRisco.BAIXO and novo.referencia == "item:WHISKY12"
    assert "PRECO_FORA_DA_FAIXA" not in _codigos(nota)


def test_historico_insuficiente_nao_gera_alerta(db, restaurante):
    _historico(db, n=2)
    (nota,) = _importar(db, nfe_xml(numero="203", itens=[("COCA2L", "COCA-COLA PET 2L", "UN", "24", "30.00")]))
    assert "PRECO_FORA_DA_FAIXA" not in _codigos(nota)


# ------------------------------------------------------------------ resolução e liberação
def test_fluxo_de_quarentena_com_justificativa(db, restaurante, analista):
    (nota,) = _importar(db, nfe_xml())
    _importar(db, nfe_xml(itens=[("1", "WHISKY", "UN", "10", "199.90")]))  # mesma chave, outro conteúdo
    db.refresh(nota)
    assert nota.status == StatusNota.QUARENTENA

    r = guard.liberar_quarentena(db, nota, analista)
    db.commit()
    assert not r.liberada and [o.codigo for o in r.pendencias] == ["XML_DIVERGENTE_MESMA_CHAVE"]

    oc = r.pendencias[0]
    with pytest.raises(guard.GuardErro, match="15 caracteres"):
        guard.resolver_ocorrencia(db, oc, analista, "ok")
    guard.resolver_ocorrencia(db, oc, analista, "Conferido no portal da SEFAZ: o XML original é o autêntico.")
    db.commit()
    assert oc.resolvida and not oc.superada and oc.resolvida_por_id == analista.id
    with pytest.raises(guard.GuardErro, match="já foi resolvida"):
        guard.resolver_ocorrencia(db, oc, analista, "Conferido de novo, segunda tentativa.")

    r = guard.liberar_quarentena(db, nota, analista)
    db.commit()
    assert r.liberada and nota.status == StatusNota.AGUARDANDO_RESTAURANTE
    acoes = _acoes(db)
    for acao in ("guard.liberacao_recusada", "guard.ocorrencia_resolvida", "guard.quarentena_liberada"):
        assert acao in acoes


def test_ocorrencias_que_so_o_sistema_resolve(db, restaurante, analista):
    (nota,) = _importar(db, nfe_xml())
    for oc in nota.ocorrencias:  # SEFAZ não verificada e fornecedor não homologado
        with pytest.raises(guard.GuardErro, match="não aceita justificativa"):
            guard.resolver_ocorrencia(db, oc, analista, "Consultei no portal e está autorizada.")
    db.rollback()
    assert not any(o.resolvida for o in nota.ocorrencias)


def test_restaurante_e_auditor_nao_resolvem_nem_bloqueiam(db, restaurante, usuario_restaurante):
    from tests.conftest import _usuario
    from app.models import Perfil

    auditor = _usuario(db, "auditor@bpo.com.br", Perfil.AUDITOR)
    (nota,) = _importar(db, nfe_xml(tp_amb="2"))
    oc = nota.ocorrencias[0]
    for u in (usuario_restaurante, auditor):
        with pytest.raises(guard.GuardErro, match="Somente"):
            guard.resolver_ocorrencia(db, oc, u, "Tentativa indevida de resolver a ocorrência.")
        with pytest.raises(guard.GuardErro, match="Somente"):
            guard.bloquear_nota(db, nota, u, "Tentativa indevida de bloquear a nota.")
        with pytest.raises(guard.GuardErro, match="Somente"):
            guard.liberar_quarentena(db, nota, u)


def test_nota_bloqueada_nao_muda_mais(db, restaurante, analista):
    (nota,) = _importar(db, nfe_xml(vnf="999.99"))
    guard.bloquear_nota(db, nota, analista, "Valores adulterados, fornecedor avisado.")
    db.commit()
    guard.analisar(db, nota, analista)
    assert nota.status == StatusNota.BLOQUEADA
    with pytest.raises(guard.GuardErro):
        guard.resolver_ocorrencia(db, nota.ocorrencias[0], analista, "Tentando resolver depois do bloqueio.")
    with pytest.raises(guard.GuardErro, match="já está bloqueada"):
        guard.bloquear_nota(db, nota, analista, "Bloqueio repetido não pode acontecer.")


def test_nunca_aprova_nem_lanca(db, restaurante, analista):
    _importar(db, *[nfe_xml(numero=str(i), cnf=f"3000000{i}") for i in range(1, 6)])
    for nota in db.execute(select(NotaFiscal)).scalars():
        guard.analisar(db, nota, analista)
        if nota.status == StatusNota.QUARENTENA:
            guard.liberar_quarentena(db, nota, analista)
    db.commit()
    status = set(db.execute(select(NotaFiscal.status)).scalars())
    assert not status & {StatusNota.APROVADA, StatusNota.LANCADA, StatusNota.AGUARDANDO_BPO}


# ------------------------------------------------------------------ robustez do motor
def test_regra_com_defeito_manda_para_quarentena(db, restaurante, analista):
    @regra("defeituosa", {"X"})
    def defeituosa(ctx):
        raise RuntimeError("bug")
        yield  # pragma: no cover

    try:
        (nota,) = _importar(db, nfe_xml())
        assert "REGRA_COM_FALHA" in _codigos(nota) and nota.status == StatusNota.QUARENTENA
    finally:
        REGRAS[:] = [r for r in REGRAS if r.nome != "defeituosa"]
    guard.analisar(db, nota, analista)
    falha = next(o for o in nota.ocorrencias if o.codigo == "REGRA_COM_FALHA")
    assert falha.superada  # regra consertada/removida: a ocorrência é superada na reanálise


def test_regra_plugavel(db, restaurante):
    @regra("teste_plugavel", {"TESTE_PLUGAVEL"})
    def plugavel(ctx):
        if ctx.nota.valor_total > 100:
            yield Achado("TESTE_PLUGAVEL", "Nota acima de R$ 100.", NivelRisco.BAIXO)

    try:
        (nota,) = _importar(db, nfe_xml())
        assert "TESTE_PLUGAVEL" in _codigos(nota)
    finally:
        REGRAS[:] = [r for r in REGRAS if r.nome != "teste_plugavel"]
