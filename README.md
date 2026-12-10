# BPO IMPORTADOR INTELIGENTE + BPO GUARD

Sistema web para receber, ler, conferir e encaminhar para aprovação as NF-e (XML) dos
restaurantes atendidos pelo BPO, **antes** de qualquer lançamento no Asura (Colibri).

> **Regra inegociável:** nenhuma nota é lançada no Asura sem confirmação do restaurante,
> validação fiscal e aprovação independente do BPO. O sistema nunca lança nada sozinho.

## O que já funciona (Fases 1 e 2)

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
Depois importe a pasta `samples/xml` pela tela **Importar XML**. Duas notas entram como pendentes e três vão para quarentena (destinatário desconhecido, sem protocolo e cStat 101).

## Canais automáticos

```bash
python -m app.cli monitorar-pasta --intervalo 30   # pasta WATCH_DIR
python -m app.cli buscar-email                     # agende no cron, ex.: a cada 5 min
python -m app.cli verificar-auditoria              # confere a cadeia de hashes
```

## Testes automatizados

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
  services/consultas.py        dashboard e fila (com escopo por perfil)
  routers/web.py routers/api.py
  templates/ static/
sql/audit_imutavel.sql triggers de imutabilidade
docs/                  especificação original e integração Asura
tests/                 testes automatizados
```

## Próximas fases

3. Motor antifraude BPO Guard (consulta oficial à SEFAZ, canceladas, divergências de valores, histórico) · 4. Confirmação do restaurante e dupla aprovação · 5. Cadastro inteligente de produtos · 6. Integração Asura (ver `docs/integracao-asura.md`) · 7. Testes, segurança e implantação.
