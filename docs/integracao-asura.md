# Entrada de notas no Asura (Colibri) pelo agente operacional

O agente executa a entrada no Asura **sozinho, depois** da confirmação do restaurante e
da aprovação do BPO. Tudo o que não depende do Asura já está pronto em
`app/integracoes/asura.py`:

- **Portão de liberação** (`impedimentos_para_lancar`): verificado imediatamente antes
  de cada envio. Hoje exige nota APROVADA, restaurante identificado, SEFAZ autorizada
  e nenhuma ocorrência alta/crítica pendente. As Fases 4 e 5 acrescentam a dupla
  aprovação por pessoas diferentes e os itens vinculados.
- **Documento neutro** (`DocumentoEntrada`): fornecedor, restaurante, itens, valores,
  XML original. Na Fase 5 ganha o produto do Asura e o fator de conversão por item.
- **Execução idempotente**: um único lançamento por nota (chave única). O status
  `ENVIANDO` é gravado **antes** de chamar o Asura. Se a resposta não chega ou o
  processo cai, o lançamento fica `INCERTO` e **nunca é reenviado** sem reconciliar.
- **Reconciliação**: no ciclo seguinte o agente pergunta ao Asura se a nota já entrou
  (`consultar_por_chave`). Se o conector não souber consultar, vira exceção para uma
  pessoa conferir no Asura e marcar "já entrou" ou "reenviar". Essa ação conta como
  intervenção.
- **Rejeição** pelo Asura (fornecedor sem cadastro, CFOP inválido…) vira exceção na
  tela Conferência fiscal e conta nos indicadores.
- **Escala**: cada nota é travada com `FOR UPDATE SKIP LOCKED`, então vários agentes
  podem lançar em paralelo sem pegar a mesma nota.

As **notinhas** (OCR Fiscal) usam a mesma esteira: depois das duas aprovações, "Liberar lançamento" cria o
lançamento (`referencia` = chave de acesso ou `notinha:<id>`) e o agente envia. O `DocumentoEntrada` traz
`origem="notinha_ocr"`, o tipo do documento (fiscal ou comprovante), o código do produto do Asura e o fator de
conversão de cada item, e o hash das fotos que comprovam a compra.

**Consultas de cadastro** (`consultar_fornecedores`, `consultar_produtos`, `consultar_unidades`) fazem parte da
interface do conector. Enquanto não houver conector oficial, o catálogo de produtos entra pela exportação CSV do
Asura (tela Produtos), que é a alternativa homologável disponível. Uma busca pública (dez/2026) não encontrou
documentação da API do Asura/Colibri; ela precisa ser pedida ao Colibri.

**Falta uma peça:** a classe que implementa `ConectorAsura` (`lancar` e
`consultar_por_chave`) para a forma de integração escolhida. Enquanto ela não existe,
`conector_padrao()` devolve `None`: a etapa `lancar_asura` aparece como "pulada" no
painel e as notas aprovadas esperam na fila. Nada é simulado.

## Qual forma de integração (decisão do BPO)

| Opção | Como o agente executa | Automação | O que é preciso |
|---|---|---|---|
| **A. API oficial do Asura** | Chamada HTTP por nota; protocolo de volta; consulta por chave para reconciliar. | Total. É a única que reconcilia sozinha. | Documentação, credenciais por loja e ambiente de homologação (pedir ao Colibri). |
| **B. Importação nativa de XML do Asura** | O agente entrega o XML aprovado onde o Asura importa (pasta, e-mail, FTP) e confirma lendo o retorno ou relatório do Asura. | Alta, se o Asura importa sem operador e gera retorno legível. | Saber se o Asura importa NF-e de entrada automaticamente e como ele trata produto ainda não vinculado. |
| **C. Arquivo no layout de importação** | O agente gera o arquivo (CSV/TXT) no layout do Asura. | Média: costuma exigir alguém para importar e conferir. | Layout oficial e regra de produto/unidade. |
| **D. Automação de tela (RPA)** | Robô usa a mesma tela que o funcionário usa hoje. | Total, mas frágil (muda quando a tela muda) e a reconciliação é por leitura de tela. | Acesso a um ambiente de testes do Asura, roteiro gravado do lançamento manual, aceite dos termos de uso do Colibri. Só se A e B não existirem. |

Para escolher (e para implementar qualquer uma), é preciso saber:

1. Como o funcionário lança hoje? Digitação item a item ou "importar XML" de uma tela do Asura?
2. O Colibri oferece API ou importação automática para **entrada de NF-e de compra**? Tem homologação/sandbox?
3. Como o Asura identifica fornecedor e produto (código próprio? CNPJ? EAN?) e o que acontece quando o produto do XML não existe nele?
4. O Asura recusa a mesma chave duas vezes? Devolve protocolo ou ID da entrada? Dá para consultar por chave?
5. Credenciais: uma por restaurante (loja) ou uma do BPO para todas?
6. Integração de terceiros exige parceria ou homologação formal com o Colibri?

## Como plugar o conector

```python
class ConectorAsuraApi:            # app/integracoes/asura_api.py (exemplo de estrutura)
    nome = "asura-api"
    def lancar(self, doc: DocumentoEntrada) -> RetornoAsura: ...
    def consultar_por_chave(self, chave: str) -> RetornoAsura | None: ...

def conector_padrao():             # app/integracoes/asura.py
    return ConectorAsuraApi(...) if settings.asura_configurado else None
```

Regras para quem implementar:
- Devolver `NAO_ENVIADO` **só** quando houver certeza de que nada chegou ao Asura (ex.:
  falha de DNS antes de conectar). Timeout, conexão caída no meio, HTTP 5xx depois do
  envio: `INDETERMINADO`.
- `REJEITADO` para recusas de negócio, com a mensagem do Asura (vai para a pessoa
  que trata a exceção).
- Guardar a resposta bruta em `resposta_bruta` (fica no lançamento como evidência).
- Testar primeiro no ambiente de homologação do Colibri, nunca contra a produção de
  um restaurante.
