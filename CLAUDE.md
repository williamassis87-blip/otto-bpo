# CLAUDE.md — BPO IMPORTADOR INTELIGENTE + BPO GUARD

Este arquivo orienta o Claude Code neste repositório. Leia antes de qualquer alteração.
A especificação completa do cliente está em `docs/especificacao-original.txt`.

## O que é

Sistema web da Movvix Gestão (BPO de restaurantes) para receber XMLs de NF-e de compra,
ler, conferir (BPO Guard), colher confirmação do restaurante e aprovação do BPO, e só então
preparar o lançamento no **Asura** (retaguarda do Colibri).

## REGRAS INEGOCIÁVEIS (nunca quebrar, nem em teste ou "atalho")

1. **Nenhuma nota é lançada no Asura** sem: confirmação do restaurante (etapa 1) + validação fiscal + aprovação do BPO (etapa 2).
2. **A mesma pessoa nunca aprova as duas etapas.** Validar no backend, não só na tela.
3. Ausência de confirmação do restaurante **bloqueia** a nota.
4. XML autorizado na SEFAZ **não prova** que a compra aconteceu: confirmação comercial e de recebimento é obrigatória.
5. **Não simular API inexistente** (Asura, SEFAZ, WhatsApp). Sem documentação oficial → implementar interface + documentar alternativas, nunca um mock fingindo produção.
6. **Nunca criar produto duplicado automaticamente.** Sugerir correspondência, exigir confirmação humana.
7. Toda ação relevante passa por `app.audit.registrar(...)` **na mesma transação** da ação.
8. `audit_log`, `xml_arquivos` e `consultas_sefaz` são somente inclusão (trigger em `sql/audit_imutavel.sql` e nas migrações). Não remover.
9. O status `lancada` só pode ser gravado após retorno de sucesso do Asura (Fase 6).

## Stack e comandos

- Python 3.12+, FastAPI, SQLAlchemy 2, PostgreSQL 16, lxml, Jinja2 (server-side), sem framework JS.
- Rodar: `uvicorn app.main:create_app --factory --reload`
- Testes: `pytest` (SQLite) e `TEST_DATABASE_URL=... pytest` (PostgreSQL, apaga o banco de teste). **Rodar os dois antes de concluir qualquer fase.**
- CLI: `python -m app.cli {init-db|criar-admin|criar-restaurante|varrer-pasta|monitorar-pasta|buscar-email|verificar-auditoria|guard-analisar|consultar-sefaz}`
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
- Dados de exemplo são sempre fictícios.

## Estado atual

- [x] **Fase 1** — estrutura, banco, login, perfis, dashboard, auditoria imutável.
- [x] **Fase 2** — parser NF-e 4.00 seguro, upload único/múltiplo/ZIP, pasta monitorada, e-mail IMAP, API, duplicidade por hash e chave, quarentena preliminar.
- [x] **Fase 3** — BPO Guard: Alembic, motor de regras plugável, 26 códigos de ocorrência, consulta SEFAZ (cliente oficial pronto, **desligado até instalar o certificado A1 e validar os endereços em homologação** — `docs/sefaz.md`), tela Conferência fiscal com resolução justificada, liberação e bloqueio.
- [ ] **Fase 4** — Confirmação do restaurante + dupla aprovação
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

### Fase 5 — Cadastro inteligente de produtos
- Tabela de vínculo `fornecedor + código/descrição XML → produto Asura`, com fator de conversão de unidade (CX→UN, PCT→UN, KG, L).
- Sugestão por EAN, depois similaridade de texto; **sempre exigir confirmação** para vínculo novo. Nunca criar produto no Asura automaticamente.

### Fase 6 — Integração Asura
- Ver `docs/integracao-asura.md`. Antes de codar: obter documentação oficial e credenciais de homologação com o Colibri.
- Interface `app/integracoes/asura.py` com autenticação, consulta de fornecedores/produtos, envio de nota aprovada, idempotência pela chave e registro de protocolo/retorno.

### Fase 7 — Implantação
- HTTPS (Caddy/Nginx), usuário de banco sem permissão de ALTER/DROP, backups testados (restore), 2FA para BPO/admin, rate limit no login por IP, monitoramento e logs centralizados, LGPD (retenção de XMLs ≥ 5 anos por obrigação fiscal).

## Integração WhatsApp (quando for implementar)
Usar a WhatsApp Business Platform (Cloud API oficial da Meta): webhook recebe a mídia, baixa o arquivo pela API oficial e chama `importar_lote(..., origem=OrigemImportacao.WHATSAPP, remetente=<telefone>)`. Verificar assinatura do webhook (`X-Hub-Signature-256`).
