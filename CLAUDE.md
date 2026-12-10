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
8. `audit_log` e `xml_arquivos` são somente inclusão (trigger em `sql/audit_imutavel.sql`). Não remover.
9. O status `lancada` só pode ser gravado após retorno de sucesso do Asura (Fase 6).

## Stack e comandos

- Python 3.12+, FastAPI, SQLAlchemy 2, PostgreSQL 16, lxml, Jinja2 (server-side), sem framework JS.
- Rodar: `uvicorn app.main:create_app --factory --reload`
- Testes: `pytest` (SQLite) e `TEST_DATABASE_URL=... pytest` (PostgreSQL, apaga o banco de teste). **Rodar os dois antes de concluir qualquer fase.**
- CLI: `python -m app.cli {init-db|criar-admin|criar-restaurante|varrer-pasta|monitorar-pasta|buscar-email|verificar-auditoria}`
- Tabelas são criadas por `Base.metadata.create_all`. **Ao iniciar a Fase 3, introduzir Alembic** (migração inicial = esquema atual) antes de alterar modelos, porque já haverá dados em produção.

## Convenções

- Código, nomes de variáveis, mensagens e telas em **português do Brasil**.
- Valores monetários sempre `Decimal` / `Numeric` — nunca float.
- Toda importação passa por `app/services/importacao.py::importar_lote` (canal novo = só um adaptador que chama essa função).
- Consultas de leitura usam `consultas.escopo(...)`: usuário de restaurante só vê o próprio restaurante.
- Formulários POST exigem CSRF (`Depends(verificar_csrf)`); API usa cabeçalho `X-CSRF-Token`.
- CSP estrita: nada de `<script>` ou `style=` inline; JS em `app/static/app.js`.
- Todo recurso novo vem com teste em `tests/`. Use `tests/nfe_factory.py` para gerar XMLs.
- Dados de exemplo são sempre fictícios.

## Estado atual

- [x] **Fase 1** — estrutura, banco, login, perfis, dashboard, auditoria imutável.
- [x] **Fase 2** — parser NF-e 4.00 seguro, upload único/múltiplo/ZIP, pasta monitorada, e-mail IMAP, API, duplicidade por hash e chave, quarentena preliminar.
- [ ] **Fase 3** — BPO Guard completo
- [ ] **Fase 4** — Confirmação do restaurante + dupla aprovação
- [ ] **Fase 5** — Cadastro inteligente de produtos
- [ ] **Fase 6** — Integração Asura
- [ ] **Fase 7** — Testes, segurança e implantação

## Roteiro das próximas fases

### Fase 3 — BPO Guard (`app/guard/`)
- Motor de regras plugável: cada regra = função que recebe a nota e devolve ocorrências (código, descrição, nível).
- Regras: integridade/estrutura (já parcial na importação), chave (já feito), **situação atual na SEFAZ** (NFeConsultaProtocolo 4.00 via web service oficial com certificado A1 do BPO — ou provedor autorizado; sem certificado, deixar a regra como "não verificada" e não aprovar), canceladas (cStat 101/135/155 e eventos), duplicadas (já feito), CNPJ destinatário (já feito), fornecedor desconhecido (já feito), **divergência de valores** (soma itens x vProd, vNF = vProd − vDesc + vFrete + vSeg + vOutro + vST + vIPI…, tolerância de centavos), **produtos/quantidades fora do histórico** (média/desvio por fornecedor+produto+restaurante; preço unitário fora de faixa; item nunca comprado).
- Classificação final baixo/médio/alto/crítico; alto/crítico → quarentena; resto → `aguardando_restaurante`.
- Tela "Conferência fiscal": fila de quarentena com resolução de ocorrências (justificativa obrigatória, auditada).

### Fase 4 — Confirmação e dupla aprovação
- Link seguro por nota para o responsável do restaurante: token aleatório de uso único, com expiração, guardado como hash; exige login do usuário de restaurante (ou OTP). Perguntas: reconhece a compra, recebeu, produtos corretos, quantidades corretas, divergências + observações + anexos (fotos do canhoto/mercadoria).
- Registrar usuário, data/hora, IP, respostas e evidências (evidências também imutáveis).
- Sem confirmação no prazo → `bloqueada`.
- Etapa 2 (BPO) só libera se etapa 1 = confirmada **e** aprovador ≠ quem confirmou ≠ quem resolveu a quarentena (checar por `usuario_id`, no backend, com teste).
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
