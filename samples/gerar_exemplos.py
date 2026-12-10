"""Gera XMLs fictícios em samples/xml para testar a importação.

    python samples/gerar_exemplos.py
Depois cadastre o restaurante de exemplo:
    python -m app.cli criar-restaurante --cnpj 44555666000199 --razao "RESTAURANTE EXEMPLO LTDA" --fantasia "Cantina Exemplo"
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.nfe_factory import nfe_xml  # noqa: E402

destino = Path(__file__).parent / "xml"
destino.mkdir(exist_ok=True)
exemplos = {
    "01_bebidas_ok.xml": nfe_xml(numero="1001"),
    "02_hortifruti_ok.xml": nfe_xml(numero="2001", emit_cnpj="22333444000172", emit_nome="HORTIFRUTI CEASA EXEMPLO LTDA",
                                    itens=[("TOM01", "TOMATE ITALIANO", "KG", "18.5", "7.90"),
                                           ("CEB01", "CEBOLA ROXA", "KG", "10", "5.40"),
                                           ("ALF01", "ALFACE AMERICANA", "UN", "30", "3.20")], frete="0.00", cnf="22222222"),
    "03_destinatario_desconhecido.xml": nfe_xml(numero="3001", dest_cnpj="99888777000166", dest_nome="EMPRESA ESTRANHA LTDA", cnf="33333333"),
    "04_sem_protocolo.xml": nfe_xml(numero="4001", com_protocolo=False, cnf="44444444"),
    "05_cancelada_cstat101.xml": nfe_xml(numero="5001", cstat="101", cnf="55555555"),
    "06_total_divergente.xml": nfe_xml(numero="6001", vnf="1287.70", cnf="66666666"),
    "07_ambiente_homologacao.xml": nfe_xml(numero="7001", tp_amb="2", cnf="77777777"),
}
for nome, conteudo in exemplos.items():
    (destino / nome).write_bytes(conteudo)
    print("gerado", destino / nome)

# Notinhas fotografadas (OCR Fiscal): importe pela tela "Importar notinha".
from tests.notinha_factory import Notinha, dividir, foto, renderizar  # noqa: E402

fotos = Path(__file__).parent / "notinhas"
fotos.mkdir(exist_ok=True)
n = Notinha(descontos_item={2: "1.00"})
(fotos / "01_nfce_inclinada.jpg").write_bytes(foto(renderizar(n), angulo=6))
(fotos / "02_nfce_sombra_desfoque.jpg").write_bytes(
    foto(renderizar(Notinha(numero="2002", cnf="20022002")), angulo=-4, sombra=True, desfoque=3, ruido=6, contraste=0.7))
for i, parte in enumerate(dividir(renderizar(Notinha(numero="3003", cnf="30033003")), 2, sobreposicao=60), start=1):
    (fotos / f"03_nfce_comprida_parte{i}.jpg").write_bytes(foto(parte, angulo=2))
(fotos / "04_comprovante_nao_fiscal.jpg").write_bytes(foto(renderizar(Notinha(
    fiscal=False, itens=[("1", "PAO FRANCES KG", "2.000", "KG", "14.90")])), angulo=3))
print("geradas fotos de notinhas em", fotos)
