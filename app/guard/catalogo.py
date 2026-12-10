"""Catálogo dos códigos de ocorrência do BPO Guard.

Cada código tem um título (para telas e relatórios) e três propriedades:

- `impeditiva`: não pode ser resolvida por justificativa. A nota só pode ser
  bloqueada (ex.: nota cancelada na SEFAZ, XML de homologação).
- `superavel`: se uma reanálise não encontrar mais a condição, o próprio BPO
  Guard marca a ocorrência como superada (ex.: fornecedor homologado depois,
  SEFAZ consultada com sucesso). Códigos não superáveis só saem com resolução
  humana justificada, mesmo que a condição desapareça.
- `so_sistema` + `como_resolver`: não aceita justificativa; só sai quando a causa
  é corrigida no lugar certo (ex.: a consulta oficial à SEFAZ não pode ser
  substituída por um comentário, e fornecedor se resolve homologando o fornecedor).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TipoOcorrencia:
    titulo: str
    impeditiva: bool = False
    superavel: bool = False
    so_sistema: bool = False
    como_resolver: str = ""


CATALOGO: dict[str, TipoOcorrencia] = {
    # Integridade / estrutura
    "DESTINATARIO_DESCONHECIDO": TipoOcorrencia(
        "Destinatário não é restaurante ativo", superavel=True, so_sistema=True,
        como_resolver="Cadastre (ou reative) o restaurante com este CNPJ e reanalise a nota; se a nota não é de "
                      "um cliente, bloqueie-a."),
    "CHAVE_INCONSISTENTE": TipoOcorrencia("Chave de acesso inconsistente com o XML", impeditiva=True),
    "SEM_PROTOCOLO": TipoOcorrencia("XML sem protocolo de autorização", superavel=True),
    "PROTOCOLO_NAO_AUTORIZADO": TipoOcorrencia("Protocolo do XML não é de autorização"),
    "AMBIENTE_HOMOLOGACAO": TipoOcorrencia("NF-e emitida em homologação (sem valor fiscal)", impeditiva=True),
    "EMISSAO_FUTURA": TipoOcorrencia("Data de emissão no futuro"),
    "EMISSAO_ANTIGA": TipoOcorrencia("Emissão muito anterior ao recebimento"),
    "FINALIDADE_ESPECIAL": TipoOcorrencia("Nota complementar, de ajuste ou de devolução"),
    "NOTA_DE_ENTRADA": TipoOcorrencia("Nota de entrada emitida pelo fornecedor"),
    "FORNECEDOR_NAO_HOMOLOGADO": TipoOcorrencia(
        "Fornecedor não homologado", superavel=True, so_sistema=True,
        como_resolver="Homologue o fornecedor na tela Fornecedores e reanalise a nota."),
    # SEFAZ
    "SEFAZ_NAO_VERIFICADA": TipoOcorrencia(
        "Situação na SEFAZ não verificada", superavel=True, so_sistema=True,
        como_resolver="Só a consulta oficial à SEFAZ resolve (botão Consultar SEFAZ ou rotina consultar-sefaz)."),
    "NOTA_CANCELADA": TipoOcorrencia("Nota cancelada na SEFAZ", impeditiva=True),
    "NOTA_DENEGADA": TipoOcorrencia("Uso denegado na SEFAZ", impeditiva=True),
    "NOTA_INEXISTENTE_SEFAZ": TipoOcorrencia("Chave não consta na base da SEFAZ", superavel=True),
    "OPERACAO_CONTESTADA": TipoOcorrencia("Destinatário registrou desconhecimento/operação não realizada"),
    # Duplicidade
    "XML_DIVERGENTE_MESMA_CHAVE": TipoOcorrencia("Outro XML com a mesma chave e conteúdo diferente"),
    "POSSIVEL_DUPLICIDADE": TipoOcorrencia("Mesmo fornecedor, série e número com outra chave"),
    "POSSIVEL_DUPLICIDADE_VALOR": TipoOcorrencia("Mesmo fornecedor, valor e dia de emissão"),
    # Valores
    "ITEM_VALOR_DIVERGENTE": TipoOcorrencia("Quantidade × valor unitário difere do total do item"),
    "SOMA_ITENS_DIVERGENTE": TipoOcorrencia("Soma dos itens difere do total de produtos"),
    "TOTAL_COMPONENTE_DIVERGENTE": TipoOcorrencia("Soma de descontos/frete/seguro/outros difere do total"),
    "TOTAL_NOTA_DIVERGENTE": TipoOcorrencia("Valor total da nota difere da composição dos valores"),
    # Histórico
    "PRECO_FORA_DA_FAIXA": TipoOcorrencia("Preço unitário fora do histórico"),
    "QUANTIDADE_FORA_DO_HISTORICO": TipoOcorrencia("Quantidade fora do histórico"),
    "ITEM_NUNCA_COMPRADO": TipoOcorrencia("Produto nunca comprado deste fornecedor"),
    # Motor
    "REGRA_COM_FALHA": TipoOcorrencia("Uma regra do BPO Guard falhou ao analisar a nota", superavel=True),
}


def tipo(codigo: str) -> TipoOcorrencia:
    return CATALOGO.get(codigo, TipoOcorrencia(codigo))


def titulo(codigo: str) -> str:
    return tipo(codigo).titulo
