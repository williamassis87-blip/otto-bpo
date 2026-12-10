# Consulta oficial à SEFAZ (BPO Guard — Fase 3)

O BPO Guard consulta a **situação atual** de cada NF-e no web service oficial
**NFeConsultaProtocolo 4.00** do autorizador da UF do emitente. O protocolo que vem
dentro do XML só diz que a nota foi autorizada um dia; a consulta diz se ela
continua válida (não cancelada, não denegada, existente) e traz os eventos
registrados, inclusive **"Desconhecimento da operação"** e **"Operação não
realizada"** feitos pelo restaurante.

> Regra do projeto: nada é simulado. Sem certificado, a consulta fica desligada e as
> notas ficam com situação **"não verificada"**. Essa ocorrência só sai com a
> consulta oficial (não aceita justificativa) e, pela regra da Fase 4, nota não
> verificada não pode ser aprovada pelo BPO.

## O que é preciso

1. **Certificado digital A1 (e-CNPJ ICP-Brasil) do BPO.** Qualquer e-CNPJ válido pode
   consultar qualquer chave; não precisa ser o certificado do restaurante.
2. **Cadeia de certificados ICP-Brasil** para validar o servidor da SEFAZ (os
   servidores usam certificados emitidos pela ICP-Brasil, que não vêm no bundle
   padrão do sistema operacional). Baixe as cadeias no site do ITI e junte num
   único arquivo PEM.
3. Saída de rede (HTTPS, porta 443) do servidor para os endereços dos autorizadores.

## Converter o certificado .pfx para PEM

```bash
openssl pkcs12 -in certificado.pfx -clcerts -nokeys -out /etc/bpo/sefaz-cert.pem
openssl pkcs12 -in certificado.pfx -nocerts -out /etc/bpo/sefaz-key.pem   # pede uma senha para a chave
chmod 600 /etc/bpo/sefaz-key.pem
```

## Configurar (.env)

```
SEFAZ_AMBIENTE=2                          # comece em homologação
SEFAZ_CERT_PEM=/etc/bpo/sefaz-cert.pem
SEFAZ_KEY_PEM=/etc/bpo/sefaz-key.pem
SEFAZ_KEY_SENHA=senha-da-chave
SEFAZ_CA_BUNDLE=/etc/bpo/icp-brasil.pem
```

No Docker, monte a pasta `/etc/bpo` como volume somente leitura no serviço `web`.

## ⚠️ Validar antes de ativar em produção

Os endereços em `app/guard/sefaz.py` (`AUTORIZADORES`) e o mapa UF → autorizador
(`UF_AUTORIZADOR`) foram transcritos da tabela pública do projeto open source
**nfephp/sped-nfe** (`wsnfe_4.00_mod55.xml`). O Portal Nacional da NF-e não pôde
ser consultado quando o código foi escrito. Antes de ligar em produção:

1. Confira cada endereço e o mapa de UFs na **Relação de Serviços Web** do Portal
   Nacional da NF-e (www.nfe.fazenda.gov.br → Serviços → Relação de Serviços Web).
   Os estados mudam de autorizador ao longo do tempo (SVRS/SVAN).
2. Corrija o que for preciso **sem mexer no código** com `SEFAZ_URL_<AUTORIZADOR>`,
   por exemplo `SEFAZ_URL_SP=https://...` ou `SEFAZ_URL_SVRS=https://...`.
3. Em homologação (`SEFAZ_AMBIENTE=2`) consulte uma chave real de homologação de cada
   UF que os fornecedores usam e confira o retorno na tela da nota (seção
   "Consultas à SEFAZ" guarda o XML de resposta).
4. Só então mude para `SEFAZ_AMBIENTE=1`.

O Python 3.13 valida certificados em modo estrito. Se a conexão falhar com
`CERTIFICATE_VERIFY_FAILED`, o problema está na cadeia em `SEFAZ_CA_BUNDLE`
(incompleta ou com certificado intermediário faltando). **Não desligue a
verificação TLS:** corrija a cadeia.

## Como roda

- **Na importação não há consulta.** A importação continua funcionando sem rede e a
  nota entra com "SEFAZ não verificada" (risco médio).
- **Rotina agendada:** `python -m app.cli consultar-sefaz` consulta as notas não
  verificadas, com erro ou inexistentes (máx. 200 por execução). Agende no cron a
  cada 10–15 minutos. A SEFAZ bloqueia por "consumo indevido" (cStat 656) quem
  consulta a mesma chave repetidamente, então não use intervalos curtos.
- **Botão "Consultar SEFAZ"** na tela da nota, para o analista.

Cada consulta grava um registro em `consultas_sefaz` (somente inclusão, protegido por
trigger no PostgreSQL) com o XML de resposta, e depois reanalisa a nota.

| Retorno (cStat)                                 | Situação          | Efeito no BPO Guard                     |
|-------------------------------------------------|-------------------|-----------------------------------------|
| 100, 150                                        | Autorizada        | supera "não verificada" e "sem protocolo" |
| 101, 151, 155, ou 100 com evento 110111/110112  | Cancelada         | crítico, impeditivo (só bloquear)       |
| 110, 301, 302, 303                              | Denegada          | crítico, impeditivo                     |
| 217                                             | Não consta na base | crítico (superado se depois autorizar) |
| Evento 210220 / 210240                          | —                 | "Operação contestada", crítico          |
| Outros (656, rejeições, falha de rede)          | Falha na consulta | mantém a última situação confirmada     |

## Alternativa: provedor autorizado

Se o BPO preferir não manter o certificado no servidor, a interface `ClienteSefaz`
(`app/guard/sefaz.py`) aceita outra implementação com o método
`consultar(chave) -> RespostaSefaz`, por exemplo um provedor de consulta de NF-e com
contrato e documentação oficiais. A troca é feita em `cliente_padrao()`. Não use
"consulta pública" do portal com captcha nem raspagem de sites.
