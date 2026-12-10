import io
import zipfile

from sqlalchemy import select

from app.models import (
    ArquivoRecebido, Fornecedor, NivelRisco, NotaFiscal, OrigemImportacao, ResultadoImportacao, StatusNota, XmlArquivo,
)
from app.services.importacao import importar_lote
from tests.nfe_factory import nfe_xml


def _codigos(nota):
    return {o.codigo for o in nota.ocorrencias}


def test_importa_e_identifica_restaurante(db, restaurante, analista):
    r = importar_lote(db, [("nota.xml", nfe_xml())], OrigemImportacao.UPLOAD, analista)
    assert r.importados == 1 and r.erros == 0
    nota = db.get(NotaFiscal, r.arquivos[0].nota_id)
    assert nota.restaurante_id == restaurante.id
    # passou pelo BPO Guard: sem risco alto, segue para confirmação do restaurante
    assert nota.status == StatusNota.AGUARDANDO_RESTAURANTE
    assert len(nota.itens) == 2
    # XML original guardado byte a byte
    assert nota.xml.conteudo == nfe_xml()
    # fornecedor criado como não homologado
    f = db.execute(select(Fornecedor)).scalar_one()
    assert not f.homologado
    assert "FORNECEDOR_NAO_HOMOLOGADO" in _codigos(nota)
    assert nota.nivel_risco == NivelRisco.MEDIO


def test_nunca_lanca_automaticamente(db, restaurante):
    r = importar_lote(db, [(f"n{i}.xml", nfe_xml(numero=str(i))) for i in range(1, 6)], OrigemImportacao.UPLOAD)
    assert r.importados == 5
    status = set(db.execute(select(NotaFiscal.status)).scalars())
    assert StatusNota.LANCADA not in status and StatusNota.APROVADA not in status


def test_destinatario_desconhecido_vai_para_quarentena(db, restaurante):
    r = importar_lote(db, [("x.xml", nfe_xml(dest_cnpj="99888777000166"))], OrigemImportacao.UPLOAD)
    nota = db.get(NotaFiscal, r.arquivos[0].nota_id)
    assert nota.status == StatusNota.QUARENTENA and nota.restaurante_id is None
    assert "DESTINATARIO_DESCONHECIDO" in _codigos(nota)
    assert nota.nivel_risco == NivelRisco.CRITICO


def test_sem_protocolo_e_protocolo_nao_autorizado(db, restaurante):
    r = importar_lote(db, [("a.xml", nfe_xml(numero="1", com_protocolo=False)),
                           ("b.xml", nfe_xml(numero="2", cstat="101"))], OrigemImportacao.UPLOAD)
    a, b = (db.get(NotaFiscal, x.nota_id) for x in r.arquivos)
    assert a.status == StatusNota.QUARENTENA and "SEM_PROTOCOLO" in _codigos(a)
    assert b.status == StatusNota.QUARENTENA and "PROTOCOLO_NAO_AUTORIZADO" in _codigos(b)


def test_duplicado_por_hash(db, restaurante):
    importar_lote(db, [("a.xml", nfe_xml())], OrigemImportacao.UPLOAD)
    r = importar_lote(db, [("copia.xml", nfe_xml())], OrigemImportacao.EMAIL)
    assert r.duplicados == 1 and r.importados == 0
    assert "mesmo hash" in r.arquivos[0].mensagem
    assert db.execute(select(XmlArquivo)).scalars().all().__len__() == 1


def test_mesma_chave_conteudo_diferente_e_suspeito(db, restaurante, analista):
    importar_lote(db, [("orig.xml", nfe_xml())], OrigemImportacao.UPLOAD)
    adulterado = nfe_xml(itens=[("1", "WHISKY 12 ANOS", "UN", "10", "199.90")])  # mesma chave, outros itens
    r = importar_lote(db, [("adulterado.xml", adulterado)], OrigemImportacao.UPLOAD, analista)
    assert r.duplicados == 1
    nota = db.execute(select(NotaFiscal)).scalar_one()
    assert nota.status == StatusNota.QUARENTENA
    assert "XML_DIVERGENTE_MESMA_CHAVE" in _codigos(nota)
    assert len(nota.itens) == 2  # itens originais preservados


def test_lote_misto_nao_derruba_os_validos(db, restaurante):
    arquivos = [("ok1.xml", nfe_xml(numero="10")), ("lixo.xml", b"<nao xml"), ("ok2.xml", nfe_xml(numero="11")),
                ("vazio.xml", b"")]
    r = importar_lote(db, arquivos, OrigemImportacao.UPLOAD)
    assert (r.importados, r.erros) == (2, 2)
    registros = db.execute(select(ArquivoRecebido)).scalars().all()
    assert len(registros) == 4


def test_zip_com_varios_xmls(db, restaurante):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(1, 4):
            zf.writestr(f"pasta/../nota{i}.xml", nfe_xml(numero=str(100 + i)))
        zf.writestr("leia-me.txt", b"nada")
    r = importar_lote(db, [("lote.zip", buf.getvalue())], OrigemImportacao.UPLOAD)
    assert r.importados == 3 and r.erros == 1
    assert all("/" not in a.nome.split("lote.zip/")[1] for a in r.arquivos)  # sem caminhos internos


def test_zip_corrompido(db, restaurante):
    r = importar_lote(db, [("ruim.zip", b"PK\x03\x04lixo")], OrigemImportacao.UPLOAD)
    assert r.erros == 1 and "ZIP" in r.arquivos[0].mensagem
    assert db.execute(select(ArquivoRecebido)).scalar_one().resultado == ResultadoImportacao.ERRO
