# Integração com o Asura (Colibri) — Fase 6

> Regra da especificação: **não simular uma API inexistente.** Este documento lista o
> que precisa ser confirmado e as alternativas homologáveis. Nada aqui foi
> implementado ainda, de propósito.

## O que pedir ao Colibri antes de escrever código

1. Existe API do Asura para **entrada de NF-e de compra** (nota de fornecedor)? Ambiente de homologação (sandbox)?
2. Forma de autenticação (token por loja? OAuth? certificado?) e como obter credenciais por restaurante.
3. Endpoints de **consulta** de fornecedores e produtos (para o cadastro inteligente da Fase 5).
4. Como o Asura trata **duplicidade** (rejeita mesma chave? devolve protocolo?).
5. Limites de requisição, formato de erro e protocolo/ID de retorno do lançamento.
6. Termos de uso: integração de terceiro precisa de homologação/parceria formal?

## Alternativas, da melhor para a pior

| Opção | Como funciona | Observação |
|---|---|---|
| **A. API oficial do Asura** | Após dupla aprovação, o sistema envia a nota aprovada, guarda protocolo e retorno. | Ideal. Depende de documentação e credenciais oficiais. |
| **B. Importação de XML nativa do Asura** | O sistema entrega **só XMLs aprovados** numa pasta/caixa que o Asura já importa, ou o operador importa a partir de uma tela "Aprovadas – prontas para o Asura". | Funciona sem API; o lançamento continua sendo um ato humano registrado. |
| **C. Arquivo no layout de importação do Asura** | Exportação CSV/planilha no formato que o Asura aceitar. | Depende do layout oficial. |
| **D. Automação de tela (RPA)** | Robô clicando na interface do Asura. | **Não recomendado**: frágil, difícil de auditar e pode violar termos de uso. |

## Requisitos que valem para qualquer opção

- Só notas com status `aprovada` (restaurante confirmou + BPO aprovou, pessoas diferentes) podem sair.
- Idempotência pela chave de acesso: nunca enviar a mesma nota duas vezes.
- Registrar protocolo, data/hora, usuário que disparou e resposta completa do Asura no `audit_log`.
- Status `lancada` só é gravado depois do retorno de sucesso do Asura.
