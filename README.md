# Otto — funcionário digital do BPO

**Otto — funcionário digital do BPO.** Automatiza o trabalho operacional de recebimento, interpretação,
conferência e lançamento de documentos fiscais.

> **Princípio de produto:** se uma funcionalidade não reduz trabalho humano, não aumenta a segurança do
> lançamento ou não melhora a taxa de automação, ela não é prioridade.

> Antes chamado "BPO Importador Inteligente". Inclui o BPO Guard (antifraude e validação fiscal).

Serve a BPOs de **qualquer segmento** (o primeiro cliente atende restaurantes): para a entrada de notas de compra das
empresas atendidas pelo BPO, o agente operacional recebe as NF-e (XML) em volume, lê, confere, prepara e executa a entrada no
Asura (Colibri). Pessoas atuam só nas exceções e nas aprovações que exigem responsabilidade humana.

> **Regra inegociável:** nenhuma nota é lançada no Asura sem confirmação do restaurante,
> validação fiscal e aprovação independente do BPO. Depois delas, quem lança é o agente.

## Interface

SaaS com menu lateral agrupado (Operação · Cadastros · Gestão) e recolhível, marca clicável que volta ao Dashboard de
qualquer tela, navegação interna sem recarregar a página, Dashboard executivo (automação × pendências humanas),
importação única em abas (XML · foto de notinha · PDF) com progresso, página de Aprovações por perfil e layout
responsivo para celular. Paleta, fonte (Inter) e ícones (Lucide) servidos localmente — compatível com a CSP estrita.

## OCR Fiscal Inteligente (notinhas)

Tela **Importar notinha**: o restaurante (pelo celular) ou o BPO envia a foto (JPG/PNG/PDF, várias fotos da mesma
notinha ou vários documentos). O sistema corrige inclinação e iluminação, lê o texto (Tesseract) e o QR Code, extrai
cabeçalho, itens e totais, relaciona cada item a um produto do Asura (vínculos aprovados são memorizados), confere os
valores, valida chave/CNPJ/data/destinatário/duplicidade/situação fiscal e separa documento fiscal de comprovante
comercial. Depois: confirmação do restaurante → aprovação do BPO (outra pessoa) → liberação para o agente lançar
no Asura. Catálogo do Asura importado por CSV na tela **Produtos**. Detalhes em `docs/ocr-fiscal.md`.

Requer o Tesseract no servidor (já incluso no Docker): `apt-get install tesseract-ocr tesseract-ocr-por`.

## Agente operacional e produtividade

- `python -m app.cli agente` (serviço `agente` no docker-compose) roda em ciclo contínuo: coleta da pasta
  e do e-mail → BPO Guard → consulta SEFAZ → entrada no Asura das notas aprovadas. Cada ciclo fica registrado.
- Tela **Produtividade** (e `GET /api/v1/metricas`): notas processadas por hora, % sem intervenção humana,
  tempo médio por nota, % de erros e pendentes de intervenção, com a definição de cada indicador.
- Toda ação humana numa nota (resolver, liberar, bloquear, reanalisar, tratar lançamento) é registrada como
  intervenção. Confirmação do restaurante e aprovação do BPO não contam: são exigência do processo.
- Entrada no Asura: esteira pronta e idempotente (nunca lança duas vezes, reconcilia em caso de dúvida).
  **Falta o conector** da forma de integração escolhida — veja `docs/integracao-asura.md`.

## O que já funciona (Fases 1, 2 e 3)

**Fase 1 — estrutura, banco, login e dashboard**
- PostgreSQL com modelo completo (restaurantes, usuários, fornecedores, notas, itens, XML original, ocorrências, lotes, arquivos recebidos, auditoria).
- Login individual com senha forte (scrypt), bloqueio após 5 tentativas, sessão assinada, proteção CSRF e cabeçalhos de segurança.
- Perfis: **Administrador**, **Analista BPO**, **Restaurante** (vê só as próprias notas) e **Auditor** (somente leitura).
- Dashboard com XML recebidos, pendentes, aguardando restaurante/BPO, aprovadas, bloqueadas, quarentena, valor total, indicadores por restaurante e fornecedor e histórico de divergências. Todo card abre a lista detalhada.
- Auditoria de todas as ações, **imutável** no PostgreSQL (trigger bloqueia UPDATE/DELETE/TRUNCATE) e encadeada por hash (qualquer adulteração é detectada na tela de Auditoria).
- XML original guardado byte a byte, também protegido contra alteração.

**Fase 2 — leitura de XML e importação em lote**
- Upload de 1 ou vários XMLs, ou de um `.zip` (com proteção contra zip-bomb).
- Pasta monitorada (move para `processados/` ou `erros/`).
- E-mail via IMAP (importa anexos `.xml`/`.zip`, registra o remetente).
- API REST (`POST /api/v1/importacao`) — base para o WhatsApp.
- Leitura de NF-e 4.00 (modelos 55 e 65): fornecedor, destinatário, número, série, chave, emissão, produtos, códigos, EAN, NCM, CFOP, quantidades, unidades, valores unitários e totais, descontos, frete, impostos (ICMS, ST, IPI, PIS, COFINS) e total.
- Restaurante identificado pelo CNPJ do destinatário.
- Duplicidade por **hash do arquivo** e por **chave de acesso**. Mesma chave com conteúdo diferente = suspeita de adulteração → nota original vai para quarentena.
- Validações já na entrada: DV da chave, chave x conteúdo (UF, CNPJ, modelo, série, número), protocolo de autorização, destinatário desconhecido, fornecedor não homologado. Irregularidade → **quarentena**.
- Parser seguro: recusa DOCTYPE/ENTITY (XXE, billion laughs), sem rede, com limite de tamanho.
- Suporte ao CNPJ alfanumérico na chave de acesso.

**Fase 3 — BPO Guard (motor antifraude)**
- Toda nota importada passa pelo BPO Guard: **risco alto/crítico → quarentena**; o resto → *aguardando restaurante*.
- Regras: integridade (destinatário, protocolo, ambiente de homologação, emissão futura/antiga, finalidade, nota de entrada, fornecedor não homologado), chave de acesso (inclui ano/mês x emissão), **situação atual na SEFAZ** (cancelada, denegada, inexistente, desconhecimento da operação pelo restaurante), duplicidade (mesmo número com outra chave, mesmo valor no mesmo dia), **divergência de valores** (qtd × unitário, soma dos itens, descontos/frete/seguro/outros, composição do vNF, com tolerância configurável) e **histórico de compras** (preço unitário e quantidade fora da média do restaurante com aquele fornecedor, produto nunca comprado).
- Tela **Conferência fiscal**: fila de quarentena por gravidade, resolução de cada ocorrência com justificativa obrigatória (auditada), liberação e bloqueio. Ocorrências impeditivas (cancelada, denegada, homologação, chave inconsistente) só permitem bloquear. "SEFAZ não verificada", "fornecedor não homologado" e "destinatário desconhecido" não aceitam justificativa: saem quando a causa é corrigida (consulta oficial, homologação, cadastro), com reanálise automática.
- Consulta oficial à SEFAZ (NFeConsultaProtocolo4 com certificado A1): **pronta, mas desligada** até instalar o certificado e validar os endereços em homologação — veja `docs/sefaz.md`.
- Banco versionado com **Alembic**: `init-db` aplica as migrações; um banco das Fases 1-2 é reconhecido e atualizado sem perder dados.

O WhatsApp ainda não está ligado: ele depende da API oficial do WhatsApp Business (Meta), que vai chamar o mesmo endpoint de importação.

## Instalação rápida (Docker)

```bash
cp .env.example .env
# edite .env: SECRET_KEY e POSTGRES_PASSWORD
python -c "import secrets; print(secrets.token_urlsafe(48))"   # gera SECRET_KEY
docker compose up -d --build
docker compose exec web python -m app.cli init-db
docker compose exec web python -m app.cli criar-admin --email voce@empresa.com.br --nome "Seu Nome"
docker compose exec web python -m app.cli criar-restaurante --cnpj 12345678000199 --razao "Restaurante X Ltda" --fantasia "Restaurante X"
```
Acesse `http://servidor:8000`. Em produção, coloque atrás de HTTPS (Nginx/Caddy) e mantenha `COOKIE_SECURE=true`.

## Instalação sem Docker

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # ajuste DATABASE_URL e SECRET_KEY
python -m app.cli init-db
python -m app.cli criar-admin --email voce@empresa.com.br --nome "Seu Nome"
uvicorn app.main:create_app --factory --reload
```

## Testar com notas de exemplo (dados fictícios)

```bash
python samples/gerar_exemplos.py
python -m app.cli criar-restaurante --cnpj 44555666000199 --razao "RESTAURANTE EXEMPLO LTDA" --fantasia "Cantina Exemplo"
```
Depois importe a pasta `samples/xml` pela tela **Importar XML**. Duas notas seguem para *aguardando restaurante* e cinco vão para quarentena (destinatário desconhecido, sem protocolo, cStat 101, total divergente e XML de homologação). Veja tudo em **Conferência fiscal**.

## Canais automáticos

```bash
python -m app.cli agente                           # agente operacional (inclui pasta, e-mail, SEFAZ e Asura)
python -m app.cli agente --uma-vez                 # um ciclo, com o resumo de cada etapa
python -m app.cli monitorar-pasta --intervalo 30   # só a pasta WATCH_DIR
python -m app.cli buscar-email                     # agende no cron, ex.: a cada 5 min
python -m app.cli verificar-auditoria              # confere a cadeia de hashes
python -m app.cli consultar-sefaz                  # BPO Guard: situação na SEFAZ (cron a cada 10-15 min; exige certificado)
python -m app.cli guard-analisar --abertas         # reanalisa todas as notas em aberto
```

## Atualizando uma instalação das Fases 1-2

```bash
git pull && docker compose up -d --build
docker compose exec web python -m app.cli init-db                  # aplica as migrações (marca o banco antigo na revisão 0001)
docker compose exec web python -m app.cli guard-analisar --pendentes   # passa as notas antigas pelo BPO Guard
```
O serviço `coletor-pasta` foi substituído pelo serviço `agente` (`docker compose up -d --remove-orphans`).
Faça backup antes (`scripts/backup.sh`).

## Testes automatizados

Os testes de OCR geram fotos sintéticas de notinhas (`tests/notinha_factory.py`: inclinação, sombra, desfoque,
várias fotos, PDF) e exigem o Tesseract instalado (são pulados se não houver).

```bash
pytest                                              # SQLite em memória
TEST_DATABASE_URL=postgresql+psycopg://bpo:senha@localhost:5432/bpo_teste pytest   # PostgreSQL (inclui triggers)
```
Atenção: o modo PostgreSQL **apaga** o banco de teste informado.

## API

Documentação interativa em `/api/docs`. Login em `POST /api/v1/auth/login`; envie o `csrf_token` devolvido no cabeçalho `X-CSRF-Token` em requisições de escrita.

## Backups

`scripts/backup.sh` gera dump diário com hash SHA-256 e apaga cópias com mais de 30 dias. Agende no cron e mantenha cópia fora do servidor.

## Estrutura

```
app/
  main.py              aplicação FastAPI (create_app)
  models.py            modelo de dados e ciclo de vida da nota
  auth.py security.py  login, perfis, CSRF, senhas
  audit.py             auditoria encadeada por hash
  nfe/parser.py        leitura segura do XML
  nfe/chave.py         validação da chave de acesso
  services/importacao.py       pipeline único de importação
  services/pasta_monitorada.py services/email_imap.py
  services/consultas.py        dashboard, fila e conferência (com escopo por perfil)
  guard/motor.py       BPO Guard: motor de regras, classificação, resolução/liberação/bloqueio
  guard/regras.py      regras antifraude e fiscais
  guard/catalogo.py    códigos de ocorrência (impeditiva / superável / só o sistema)
  guard/sefaz.py       consulta oficial NFeConsultaProtocolo4
  agente/ciclo.py      agente operacional: etapas do ciclo
  agente/intervencoes.py  registro de intervenções humanas
  integracoes/asura.py esteira de entrada no Asura (portão, idempotência, reconciliação)
  services/metricas.py indicadores de produtividade
  ocr/                 OCR Fiscal: imagem, motor (Tesseract), QR Code, leitor de cupom, pipeline
  produtos/            normalização, correspondência, catálogo CSV e cadastro novo com aprovação
  notinhas/servico.py  fluxo das notinhas: conferência, antifraude, aprovações, liberação Asura
  routers/notinhas.py  telas Importar notinha e Produtos
  routers/web.py routers/api.py
  templates/ static/
migrations/            migrações Alembic (0001 = Fases 1-2, 0002 = BPO Guard, 0003 = agente, 0004 = OCR Fiscal)
sql/audit_imutavel.sql triggers de imutabilidade
docs/                  especificação original, integração Asura, SEFAZ e OCR Fiscal
tests/                 testes automatizados
```

## Próximas fases

4. Confirmação do restaurante e dupla aprovação · 5. Cadastro inteligente de produtos · 6. Integração Asura (ver `docs/integracao-asura.md`) · 7. Testes, segurança e implantação.
