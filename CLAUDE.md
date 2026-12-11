# CLAUDE.md — Otto (funcionário digital do BPO) + BPO Guard

Este arquivo orienta o Claude Code neste repositório. Leia antes de qualquer alteração.
A especificação completa do cliente está em `docs/especificacao-original.txt`.

## O que é

**Otto — funcionário digital do BPO.** Automatiza o trabalho operacional de recebimento, interpretação,
conferência e lançamento de documentos fiscais.

> **Princípio de produto:** se uma funcionalidade não reduz trabalho humano, não aumenta a segurança do
> lançamento ou não melhora a taxa de automação, ela não é prioridade.

Use o princípio para decidir prioridades: antes de propor ou construir algo, diga qual dos três efeitos
(menos trabalho humano, lançamento mais seguro, mais automação) ele produz e como será medido. Se não produzir
nenhum, não é prioridade — diga isso ao usuário em vez de construir.

**Para qualquer empresa, não só restaurantes.** O Otto atende BPOs de qualquer segmento; o cliente atendido é
identificado pelo CNPJ do destinatário e nenhuma regra pode depender do ramo de atividade. No código e no banco a
empresa atendida ainda se chama `Restaurante` (origem do primeiro cliente), mas **todas as telas, mensagens,
relatórios e exportações dizem "empresa"** (perfil "Empresa", menu "Empresas", "Aguardando empresa"). Texto novo
para pessoas usa sempre "empresa"; código novo não deve assumir nada específico de restaurante. O registro de
auditoria antigo continua com os textos da época (é imutável). O destino do lançamento é o
ERP do cliente — hoje o Asura (Colibri), por meio de um `ConectorAsura`; outros ERPs entram como novos conectores.

**Otto** é o **funcionário digital** da Movvix Gestão (primeiro cliente, BPO de restaurantes): um agente operacional que
substitui a execução manual da entrada de notas de compra. Ele recebe os XMLs de NF-e em volume,
lê, identifica fornecedor e restaurante, confere (BPO Guard), relaciona produtos, prepara o
lançamento e **executa a entrada no Asura** (retaguarda do Colibri) depois das aprovações obrigatórias.

Inclui o **OCR Fiscal** (`app/ocr`, `app/notinhas`, `app/produtos`, `docs/ocr-fiscal.md`): notinhas de
mercado fotografadas pelos restaurantes viram itens conferidos e vinculados ao catálogo do Asura, com as
mesmas duas aprovações e a mesma esteira de entrada no Asura.

Pessoas atuam **somente** em: exceções e divergências (quarentena, lançamento rejeitado/incerto,
vínculo de produto novo), confirmação do restaurante e aprovação do BPO. Todo o resto é do agente.
Não é um leitor de XML: cada recurso novo segue o princípio de produto acima e é medido.

**Indicadores** (`app/services/metricas.py`, tela Produtividade, `GET /api/v1/metricas`): notas
processadas por hora, % sem intervenção, tempo médio por nota, % de erros e pendentes de intervenção
humana. Toda ação humana sobre uma nota que não seja aprovação obrigatória passa por
`app.agente.intervencoes.registrar(...)` — sem isso o indicador mente.

## REGRAS INEGOCIÁVEIS (nunca quebrar, nem em teste ou "atalho")

1. **Nenhuma nota é lançada no Asura** sem: confirmação do restaurante (etapa 1) + validação fiscal + aprovação do BPO (etapa 2). Depois delas, o **agente executa a entrada sozinho** (decisão do cliente, dez/2026, que substitui o "não lançar automaticamente" da especificação original). O portão é `app.integracoes.asura.impedimentos_para_lancar`, verificado imediatamente antes de cada envio.
2. **A mesma pessoa nunca aprova as duas etapas.** Validar no backend, não só na tela.
3. Ausência de confirmação do restaurante **bloqueia** a nota.
4. XML autorizado na SEFAZ **não prova** que a compra aconteceu: confirmação comercial e de recebimento é obrigatória.
5. **Não simular API inexistente** (Asura, SEFAZ, WhatsApp). Sem documentação oficial → implementar interface + documentar alternativas, nunca um mock fingindo produção.
6. **Nunca criar produto duplicado automaticamente.** Sugerir correspondência, exigir confirmação humana.
7. Toda ação relevante passa por `app.audit.registrar(...)` **na mesma transação** da ação.
8. `audit_log`, `xml_arquivos` e `consultas_sefaz` são somente inclusão (trigger em `sql/audit_imutavel.sql` e nas migrações). Não remover.
9. O status `lancada` só pode ser gravado após retorno de sucesso do Asura (ou confirmação humana registrada de que a entrada existe). Nunca reenviar um lançamento INCERTO sem reconciliar.
10. `intervencoes` também é somente inclusão (base das métricas). Fotos originais das notinhas (`documentos_compra_paginas.conteudo`) são imutáveis.
11. Foto de comprovante **não** é documento fiscal: sem validação oficial, a aprovação exige ciência explícita do BPO. Diferença de valores bloqueia a aprovação até a correção.

## Stack e comandos

- Python 3.12+, FastAPI, SQLAlchemy 2, PostgreSQL 16, lxml, Jinja2 (server-side), sem framework JS.
- Rodar: `uvicorn app.main:create_app --factory --reload`
- Testes: `pytest` (SQLite) e `TEST_DATABASE_URL=... pytest` (PostgreSQL, apaga o banco de teste). **Rodar os dois antes de concluir qualquer fase.**
- CLI: `python -m app.cli {init-db|criar-admin|criar-restaurante|agente|varrer-pasta|monitorar-pasta|buscar-email|verificar-auditoria|guard-analisar|consultar-sefaz}`
- **Agente**: `python -m app.cli agente` (serviço `agente` no docker-compose, ciclo a cada 60 s) ou `--uma-vez`. Etapas em `app/agente/ciclo.py::ETAPAS`; etapa nova = função `(db, cfg) -> ResultadoEtapa`, idempotente, que commita por item.
- **Banco versionado com Alembic** (`migrations/`). `init-db` aplica as migrações e marca automaticamente na revisão `0001` um banco legado criado por `create_all`. Para alterar modelos: edite `app/models.py`, gere `alembic revision --autogenerate -m "..."`, **revise o arquivo** (nomes de FK, `batch_alter_table` para o SQLite, `server_default` para colunas NOT NULL novas) e rode os testes (`tests/test_migracoes.py` compara o esquema migrado com os modelos). Nunca edite uma migração já aplicada em produção.

## Convenções

- Código, nomes de variáveis, mensagens e telas em **português do Brasil**.
- Valores monetários sempre `Decimal` / `Numeric` — nunca float.
- Toda importação passa por `app/services/importacao.py::importar_lote` (canal novo = só um adaptador que chama essa função).
- Consultas de leitura usam `consultas.escopo(...)`: usuário de restaurante só vê o próprio restaurante.
- Formulários POST exigem CSRF (`Depends(verificar_csrf)`); API usa cabeçalho `X-CSRF-Token`.
- CSP estrita: nada de `<script>` ou `style=` inline; JS em `app/static/app.js`.
- Todo recurso novo vem com teste em `tests/`. Use `tests/nfe_factory.py` para gerar XMLs (emissão relativa a hoje; parâmetros `vnf`, `vprod`, `tp_amb`, `fin_nfe`, `tp_nf`, `emissao` para simular irregularidades).
- Regra nova do BPO Guard: função em `app/guard/regras.py` com `@regra(nome, codigos)`, código novo em `app/guard/catalogo.py` (título + `impeditiva`/`superavel`/`so_sistema`), descrição determinística e `referencia` quando houver mais de um achado por código. Ações humanas só por `guard.resolver_ocorrencia`, `guard.liberar_quarentena` e `guard.bloquear_nota` (validam perfil e justificativa no backend).
- Trabalho do agente: medir `nota.processamento_ms`; falha técnica vai para `ResultadoEtapa.erros` (arquivo inválido não é falha do agente). Etapa sem configuração é `pulada`, nunca simulada.
- Asura: só por um `ConectorAsura` (`app/integracoes/asura.py`). `lancar` devolve `NAO_ENVIADO` apenas com certeza de que nada chegou; na dúvida, `INDETERMINADO`.
- OCR: layout novo de cupom = padrão em `app/ocr/leitor.py` + caso em `tests/notinha_factory.py`/`tests/test_ocr.py` (imagens geradas, nunca fotos reais com dados de clientes no repositório). Fluxo das notinhas só por `app/notinhas/servico.py` (valida perfil, segregação e pendências no backend). Testes de fluxo usam `MotorTexto` (dublê de OCR); a leitura real é testada em `test_ocr.py` (exige Tesseract).
- **Interface (design system do Otto)**: paleta Midnight `#101D32` (menu/identidade), Slate Blue `#243B59` (secundário), Electric Blue `#3978F6` (ações), Ice Gray `#EAF0F8` (fundo), branco (cards); verde/laranja/vermelho **só** para estado. **Logo oficial**: componente `OttoLogo` em `app/templates/_marca.html` — SVG vetorizado da arte aprovada (letras minúsculas arredondadas em `currentColor`, detalhe azul-claro `--otto-acento:#269EFC` no segundo "t"; sem laranja, sem mascote). Use `{% from "_marca.html" import otto_logo, otto_simbolo %}` e `otto_logo(variante)`: `compacta` (só lettering, celular/topo), `padrao` (lettering com ®), `completa` (+ slogan, computador); `.sobre-claro` para fundo claro; `otto_simbolo()` no menu recolhido. Arquivos estáticos em `app/static/marca/` (SVG + PNG de favicon/ícone). Nunca redesenhar o logo, distorcer, recortar ou usar como imagem de fundo. **Navegação responsiva**: celular ≤767px (menu em gaveta com `min(80vw,320px)`, fecha tocando fora ou no X, logo compacto no topo), tablet 768–1023px (trilho com o símbolo; expandir abre o menu por cima do conteúdo), computador ≥1024px (menu completo com logo e slogan; recolhe para o trilho). Nenhuma página pode ter rolagem horizontal: itens de grade com `min-width:0` e tabelas dentro de `.tabela-rolagem`. Fonte Inter servida em `/static/fonts`; ícones Lucide pelo sprite `/static/icones.svg` via `{{ icone('nome') }}` (para um ícone novo, acrescente o `<symbol>` do pacote `lucide-static`). Toda página estende `base.html` e define `cabecalho`, `subtitulo` e `acoes` (ação principal visível). Mensagens de retorno sempre no formato `<div class="alerta ok|erro">texto</div>`. Estados vazios com `.estado-vazio`. Sem `style=` nem `<script>` inline (CSP; larguras proporcionais com `.largura-N`). Item novo no menu: `MENU` em `app/routers/web.py` (grupo, ícone, perfis). A marca no topo do menu é um link para `/` em todas as páginas (teste em `tests/test_interface.py`).
- **Navegação interna** (`app/static/app.js`): links e formulários trocam só `#app-main` (sem recarregar); upload com barra de progresso. Link que deve abrir normalmente (download, API) leva `data-nativo`. Código de página que precisa de JS vai em `iniciar(raiz)` para funcionar também após a navegação interna.
- Dados de exemplo são sempre fictícios.

## Estado atual

- [x] **Fase 1** — estrutura, banco, login, perfis, dashboard, auditoria imutável.
- [x] **Fase 2** — parser NF-e 4.00 seguro, upload único/múltiplo/ZIP, pasta monitorada, e-mail IMAP, API, duplicidade por hash e chave, quarentena preliminar.
- [x] **Fase 3** — BPO Guard: Alembic, motor de regras plugável, 26 códigos de ocorrência, consulta SEFAZ (cliente oficial pronto, **desligado até instalar o certificado A1 e validar os endereços em homologação** — `docs/sefaz.md`), tela Conferência fiscal com resolução justificada, liberação e bloqueio.
- [x] **Agente operacional** — ciclo automático (coleta pasta/e-mail, BPO Guard, SEFAZ, entrada no Asura), registro de intervenções, métricas e tela Produtividade, esteira de lançamento idempotente com reconciliação. **Falta o conector concreto do Asura** (depende da forma de integração; ver `docs/integracao-asura.md`).
- [x] **OCR Fiscal (notinhas)** — foto/PDF → OCR (Tesseract, inclinação, iluminação, QR Code) → itens e totais com reconciliação pela soma → vínculo com produtos (memorizado/EAN/similaridade segura, abreviações, conversão) → conferência e antifraude → aprovação do restaurante + aprovação do BPO (pessoas diferentes) → liberação para o agente lançar no Asura. Catálogo do Asura por CSV; produto novo com aprovação de outra pessoa.
- [x] **Relatórios** (`app/relatorios`, `/relatorios`) — 6 relatórios (produção, equipe, pendências, divergências/auditoria, restaurantes/fornecedores, eficiência) com filtros de período/restaurante/operador, drill-down de todo número (`Conjunto` calculado junto com o indicador: o detalhe sempre bate com o card), histórico por documento e exportação CSV/Excel/PDF (auditada como `relatorio.exportado`). Definições únicas em `app/relatorios/dados.py` (recebido ≠ processado ≠ aprovado ≠ lançado; lançado só com `lancamentos_asura.status = lancado`; duplicados fora das entradas). Parâmetros da administração (tempo manual de referência, prazos por etapa) na tabela `parametros` (migração 0005), auditados. Horas economizadas são sempre **estimativa** e só aparecem com o tempo manual configurado. Indicador novo = cálculo + `Conjunto` em `secoes.py` + teste em `tests/test_relatorios.py`.
- [ ] **Fase 4** — Confirmação do restaurante + dupla aprovação **para as NF-e (XML)** (as notinhas já têm)
- [ ] **Fase 5** — Cadastro inteligente de produtos
- [ ] **Fase 6** — Integração Asura
- [ ] **Fase 7** — Testes, segurança e implantação

## Roteiro das próximas fases

### Fase 3 — BPO Guard (`app/guard/`) — concluída
- `motor.py`: regras plugáveis (`@regra`), deduplicação por (código, referência), ocorrências superadas automaticamente só para códigos `superavel`, regra com defeito vira `REGRA_COM_FALHA` (alto → quarentena), savepoint por regra.
- Status: RECEBIDA → QUARENTENA (alto/crítico pendente ou sem restaurante) ou AGUARDANDO_RESTAURANTE. Reanálise pode mandar de volta para quarentena notas em AGUARDANDO_RESTAURANTE/AGUARDANDO_BPO/APROVADA. Quarentena só sai por `liberar_quarentena` (humano). BLOQUEADA/LANCADA nunca mudam.
- `nota.quarentena_liberada_por_id` e `ocorrencia.resolvida_por_id` existem para a regra de segregação da Fase 4.
- Pendências conhecidas: conferir endereços SEFAZ/mapa de UFs no Portal Nacional e homologar com o certificado real; verificação da assinatura digital (XMLDSig) do XML ainda não implementada; importação de XML de evento (cancelamento enviado pelo fornecedor) não suportada.

### Fase 4 — Confirmação e dupla aprovação
- Link seguro por nota para o responsável do restaurante: token aleatório de uso único, com expiração, guardado como hash; exige login do usuário de restaurante (ou OTP). Perguntas: reconhece a compra, recebeu, produtos corretos, quantidades corretas, divergências + observações + anexos (fotos do canhoto/mercadoria).
- Registrar usuário, data/hora, IP, respostas e evidências (evidências também imutáveis).
- Sem confirmação no prazo → `bloqueada`.
- Etapa 2 (BPO) só libera se etapa 1 = confirmada **e** aprovador ≠ quem confirmou ≠ quem resolveu a quarentena (checar por `usuario_id`, no backend, com teste: comparar com `nota.quarentena_liberada_por_id` e todos os `ocorrencias.resolvida_por_id` da nota).
- Etapa 2 também exige `nota.sefaz_situacao == AUTORIZADA` (reconsultar a SEFAZ no momento da aprovação) e nenhuma ocorrência alta/crítica pendente.
- Notificação ao restaurante (e-mail agora; WhatsApp quando a API oficial estiver contratada).
- **Produtividade**: confirmação em lote pelo restaurante (lista das entregas do dia) e aprovação em lote pelo BPO das notas sem nenhuma ocorrência pendente — cada nota continua com registro individual de quem aprovou. Lembretes automáticos pelo agente; bloqueio automático no prazo é etapa do agente.
- Ao aprovar, a nota fica APROVADA e o agente lança no próximo ciclo; incluir no portão `impedimentos_para_lancar` a checagem das duas aprovações por pessoas diferentes.

### Fase 5 — Cadastro inteligente de produtos (base pronta em `app/produtos`, usada pelas notinhas)
- Falta: aplicar `corresponder()` aos itens das NF-e (XML) e exigir itens vinculados no portão `impedimentos_para_lancar` das notas.
- Tabela de vínculo `fornecedor + código/descrição XML → produto Asura`, com fator de conversão de unidade (CX→UN, PCT→UN, KG, L).
- Sugestão por EAN, depois similaridade de texto; **sempre exigir confirmação** para vínculo novo. Nunca criar produto no Asura automaticamente.
- **Vínculo confirmado uma vez é reaproveitado automaticamente** pelo agente nas próximas notas do mesmo fornecedor: é isso que leva o % sem intervenção para perto de 100% em compras recorrentes. Confirmar vínculo conta como intervenção (`vincular_produto`). Fila de vínculos pendentes agrupada por produto (um vínculo resolve todas as notas que o usam).
- Preencher `ItemEntrada.produto_asura` / `fator_conversao` em `montar_documento` e exigir todos os itens vinculados no portão de lançamento.

### Fase 6 — Conector Asura
- A esteira (portão, idempotência, ENVIANDO/INCERTO, reconciliação, tratamento humano, métricas) já existe em `app/integracoes/asura.py`. Falta só a classe que implementa `ConectorAsura` para a forma de integração escolhida (`docs/integracao-asura.md`) e devolvê-la em `conector_padrao()`.
- Implementar também `consultar_por_chave` sempre que a forma de integração permitir: sem ela, toda resposta incerta vira trabalho humano.

### Fase 7 — Implantação
- HTTPS (Caddy/Nginx), usuário de banco sem permissão de ALTER/DROP, backups testados (restore), 2FA para BPO/admin, rate limit no login por IP, monitoramento e logs centralizados, LGPD (retenção de XMLs ≥ 5 anos por obrigação fiscal).

## Integração WhatsApp (quando for implementar)
Usar a WhatsApp Business Platform (Cloud API oficial da Meta): webhook recebe a mídia, baixa o arquivo pela API oficial e chama `importar_lote(..., origem=OrigemImportacao.WHATSAPP, remetente=<telefone>)`. Verificar assinatura do webhook (`X-Hub-Signature-256`).
