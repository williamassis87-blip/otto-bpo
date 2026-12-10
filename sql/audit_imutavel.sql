-- Torna o log de auditoria e os XMLs originais imutáveis no PostgreSQL.
-- Aplicado automaticamente por `python -m app.cli init-db`.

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
--   REVOKE UPDATE, DELETE, TRUNCATE ON audit_log, xml_arquivos FROM bpo_app;
