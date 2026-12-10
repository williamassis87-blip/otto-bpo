# OCR Fiscal Inteligente — notinhas de compra fotografadas

Substitui a digitação manual das notinhas de mercado/atacarejo compradas pelos restaurantes.
O funcionário do BPO não digita mais itens: confere o que foi lido, trata exceções e aprova.

## Fluxo

```
foto(s) / PDF ──► receber() ──► processar() ─────────────► EM CONFERÊNCIA ──► solicitar confirmação
                  (fotos guardadas   OCR + produtos +          (BPO corrige só     │
                   intactas, hash)   conferência + fiscal)      o que for exceção)  ▼
                                                                      AGUARDANDO RESTAURANTE
                                                     1ª aprovação: responsável do restaurante
                                                                           ▼
                                                               AGUARDANDO BPO
                                     2ª aprovação: BPO (outra pessoa; bloqueada com pendências)
                                                                           ▼
                                               APROVADO ──► liberar ──► LIBERADO ──► agente ──► LANÇADO
```

Telas: **Importar notinha** (`/notinhas`), detalhe da notinha (`/notinhas/{id}`) e **Produtos** (`/produtos`).
O restaurante pode enviar a foto pelo celular e confirmar a compra pela mesma tela.

## Leitura (app/ocr)

| Etapa | Como |
|---|---|
| Formatos | JPG, JPEG, PNG, PDF (escaneado ou digital), várias fotos da mesma notinha, vários documentos por envio |
| Orientação | EXIF da foto do celular |
| Recorte | contorno do papel quando há "mesa" em volta (não recorta scans/PDF) |
| Iluminação | divisão pelo fundo estimado (remove sombra e degradê do flash) |
| Inclinação | ângulo que maximiza a variância do perfil horizontal (±20°, precisão 0,1°) |
| Contraste e ruído | CLAHE + Non-Local Means; nova tentativa binarizada se a confiança ficar baixa |
| OCR | Tesseract 5 em português, local (a foto não sai do servidor) |
| QR Code | OpenCV; a chave da NFC-e vem do QR (mais confiável que o texto impresso) |
| Qualidade | nota 0–100 por página (nitidez + contraste); abaixo de 30 gera aviso para pedir nova foto |
| PDF digital | usa o texto do próprio arquivo, sem OCR |
| Várias fotos | lidas na ordem; linhas repetidas na emenda entre fotos são descartadas |

**Interpretação** (`app/ocr/leitor.py`): estabelecimento, CNPJ (com DV), data/hora, número/série, chave de
acesso (com DV, também quebrada em duas linhas), consumidor, itens (código/EAN, descrição, quantidade,
unidade, unitário, desconto do item, total), total dos itens, descontos, acréscimos, valor a pagar.
Correções de OCR só em campos numéricos (O→0, l→1, S→5…). Quando um item não fecha
(quantidade × unitário ≠ total), o leitor usa a **soma impressa** para descobrir qual número foi mal lido e
corrige **somente se houver uma única combinação que feche** — e registra o aviso. Sem confirmação, nada muda.

Tipo do documento: NFC-e (65), CF-e SAT (59), DANFE NF-e (55) pela chave/QR ou pelos textos do cupom;
sem marcas fiscais → **comprovante comercial (não fiscal)**.

Motor de OCR plugável (`app/ocr/motor.py::MotorOCR`). Para usar um serviço de visão computacional
(Google Document AI, AWS Textract, Azure Document Intelligence) basta implementar `ler(imagem) -> Leitura`
com o contrato do serviço. Atenção: a foto contém CNPJ/CPF e valores — avaliar LGPD e contrato antes.

## Produtos (app/produtos)

1. **Vínculo memorizado** (aprovado por uma pessoa antes, por fornecedor) → automático.
2. **EAN** igual a um produto do catálogo → automático.
3. **Similaridade** com abreviações de supermercado (REFRIG, LTE, COND, QJO, MUSS…) e medidas
   (2L = 2 LITROS = 2000 ML). Automático **só se for seguro**: score ≥ 0,90, margem ≥ 0,10 para o
   segundo colocado, mesma medida e sem variante divergente (ZERO, LIGHT, INTEGRAL, sabor…).
   Senão vira sugestão para a pessoa escolher.

Correção manual memoriza o vínculo (próximas compras do mesmo produto no mesmo estabelecimento saem
sozinhas) e revincula as outras notinhas em conferência. Conversão de unidade: KG↔G, L↔ML,
CX/FD/PCT→UN quando a descrição indica a quantidade (C/12, 12X…); senão a pessoa informa o fator.

**Catálogo do Asura:** sem API pública documentada (pesquisa em dez/2026 não encontrou documentação do
Asura/Colibri), o catálogo entra pela **exportação CSV do próprio Asura** (`codigo;descricao;unidade;ean`)
na tela Produtos. Quando houver conector oficial, `ConectorAsura.consultar_produtos/consultar_unidades/
consultar_fornecedores` substitui o CSV.

**Produto novo:** solicitado por uma pessoa, aprovado por **outra**; recusado se já existir produto igual ou
muito parecido (descrição normalizada, EAN ou similaridade ≥ 0,92). Sem o código do Asura a notinha não é
lançada. Nenhum produto é criado automaticamente.

## Conferência e antifraude

**Bloqueiam a aprovação** até a correção: soma dos itens ≠ valor total impresso; itens − descontos +
acréscimos ≠ valor a pagar; quantidade × unitário ≠ total do item; CNPJ ou data divergentes da chave de
acesso; data no futuro; sem CNPJ ou data; compra em nome de outro CNPJ/CPF (compra pessoal); mesma chave
de outra notinha; nota já importada pelo XML; situação na SEFAZ cancelada/denegada/inexistente; item
sem produto do Asura ou sem conversão.

**Exigem ciência explícita do BPO** na aprovação: comprovante não fiscal; documento fiscal sem chave
legível; situação fiscal não confirmada na fonte oficial; mesmo estabelecimento, dia e valor de outra
notinha; consumidor não identificado. Mesma foto enviada duas vezes é recusada no recebimento.

**Fonte oficial:** a situação da chave é consultada pelo cliente SEFAZ do BPO Guard (certificado A1,
`docs/sefaz.md`). A NFC-e tem web services próprios em vários estados: configure
`SEFAZ_URL_NFCE_<UF>` com o endereço oficial do Portal da NFC-e da UF; sem isso a consulta não é feita
(nada é simulado) e a notinha fica "não verificada". CF-e SAT ainda não tem consulta oficial implementada.
A página de consulta pública do QR Code (com captcha) **não** é usada: não é integração autorizada.

## Métricas

Na tela Produtividade, bloco "Notinhas fotografadas": notinhas no período, **% de itens lidos sem
correção** (precisão real do OCR), **% de itens vinculados sozinhos**, tempo médio de leitura, % sem
intervenção e notinhas com exceção. Toda correção humana é registrada em `intervencoes`.

## Canais futuros (WhatsApp, e-mail)

Todo canal chama `app.notinhas.servico.receber(db, restaurante, arquivos, usuario=None, origem=..., remetente=...,
processar_agora=False)`; o agente lê no próximo ciclo. Falta só identificar o restaurante pelo remetente
(telefone/e-mail cadastrado por restaurante) — a ser feito junto com a integração oficial do WhatsApp.

## Limites conhecidos

- Notinhas manuscritas ou térmicas muito apagadas: o OCR falha; a notinha vai para "erro de leitura" e a
  pessoa digita (contabilizado como intervenção).
- Layouts muito diferentes do padrão NFC-e/SAT podem exigir novos padrões em `leitor.py` (teste com
  `tests/notinha_factory.py` + fotos reais anonimizadas).
- Precisão medida nos testes com imagens sintéticas; validar com uma amostra de fotos reais antes de
  reduzir a conferência humana.
