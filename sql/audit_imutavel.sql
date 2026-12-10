-- Torna o log de auditoria e os XMLs originais imutáveis no PostgreSQL.
-- As migrações (migrations/versions) criam estes triggers; `python -m app.cli init-db`
-- reaplica este arquivo (idempotente) depois de migrar. Mantenha os dois em sincronia.

CREATE OR REPLACE FUNCTION bpo_bloquear_alteracao() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Tabela % é somente inclusão: % não permitido.', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_audit_log_imutavel ON audit_log;
CREATE TRIGGER trg_audit_log_imutavel
    BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION bpo_bloquear_alteracao();

DROP TRIGGER IF EXISTS trg_audit_log_truncate ON audit_log;
CREATE TRIGGER trg_audit_log_truncate
    BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION bpo_bloquear_alteracao();

DROP TRIGGER IF EXISTS trg_xml_arquivos_imutavel ON xml_arquivos;
CREATE TRIGGER trg_xml_arquivos_imutavel
    BEFORE UPDATE OR DELETE ON xml_arquivos
    FOR EACH ROW EXECUTE FUNCTION bpo_bloquear_alteracao();

-- Recomendação de produção: a aplicação conecta com um usuário SEM permissão
-- de ALTER/DROP/TRIGGER. Só o DBA (dono das tabelas) pode remover os triggers.
--   REVOKE UPDATE, DELETE, TRUNCATE ON audit_log, xml_arquivos, consultas_sefaz, intervencoes FROM bpo_app;

-- Fase 3: histórico de consultas à SEFAZ (evidência da situação fiscal).
DROP TRIGGER IF EXISTS trg_consultas_sefaz_imutavel ON consultas_sefaz;
CREATE TRIGGER trg_consultas_sefaz_imutavel
    BEFORE UPDATE OR DELETE ON consultas_sefaz
    FOR EACH ROW EXECUTE FUNCTION bpo_bloquear_alteracao();

-- Agente operacional: registro de intervenções humanas (base das métricas).
DROP TRIGGER IF EXISTS trg_intervencoes_imutavel ON intervencoes;
CREATE TRIGGER trg_intervencoes_imutavel
    BEFORE UPDATE OR DELETE ON intervencoes
    FOR EACH ROW EXECUTE FUNCTION bpo_bloquear_alteracao();

-- OCR Fiscal: fotos originais das notinhas (conteúdo imutável; demais colunas, como o texto do OCR, podem ser refeitas).
CREATE OR REPLACE FUNCTION bpo_bloquear_troca_de_imagem() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' OR NEW.conteudo IS DISTINCT FROM OLD.conteudo OR NEW.sha256 IS DISTINCT FROM OLD.sha256 THEN
        RAISE EXCEPTION 'Tabela % é somente inclusão: % não permitido.', TG_TABLE_NAME, TG_OP
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_paginas_compra_imutavel ON documentos_compra_paginas;
CREATE TRIGGER trg_paginas_compra_imutavel
    BEFORE UPDATE OR DELETE ON documentos_compra_paginas
    FOR EACH ROW EXECUTE FUNCTION bpo_bloquear_troca_de_imagem();
