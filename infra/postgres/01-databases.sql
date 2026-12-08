\set ON_ERROR_STOP on
\getenv app_pw APP_DB_PASSWORD
\getenv ro_pw ANALYST_DB_PASSWORD
\getenv gateway_pw LITELLM_DB_PASSWORD
\getenv trace_pw PHOENIX_DB_PASSWORD

CREATE ROLE fw_app LOGIN PASSWORD :'app_pw';
CREATE ROLE ro_analyst LOGIN PASSWORD :'ro_pw';
CREATE ROLE fw_gateway LOGIN PASSWORD :'gateway_pw';
CREATE ROLE fw_phoenix LOGIN PASSWORD :'trace_pw';

CREATE DATABASE litellm OWNER fw_gateway;
CREATE DATABASE phoenix OWNER fw_phoenix;
ALTER DATABASE workbench SET timezone TO 'Asia/Shanghai';
ALTER DATABASE litellm SET timezone TO 'UTC';
REVOKE ALL ON DATABASE workbench, litellm, phoenix FROM PUBLIC;
GRANT CONNECT ON DATABASE workbench TO fw_app, ro_analyst;
GRANT CONNECT ON DATABASE litellm TO fw_app;

\connect litellm
-- 网关库使用 UTC，会话按上海自然日划界。应用仅有执行合计函数的权限。
-- LiteLLM 此版本的日志表名、字段与存储时区未实测，建表后再解析。
CREATE FUNCTION public.fw_today_spend() RETURNS numeric
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog SET timezone = 'UTC'
AS $$
DECLARE
    today date := (statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date;
    total numeric;
BEGIN
    SELECT coalesce(sum(spend), 0) INTO total
      FROM public."LiteLLM_SpendLogs"
     WHERE "startTime" >= (today::timestamp AT TIME ZONE 'Asia/Shanghai')
       AND "startTime" < ((today + 1)::timestamp AT TIME ZONE 'Asia/Shanghai');
    RETURN total;
END;
$$;
ALTER FUNCTION public.fw_today_spend() OWNER TO fw_gateway;
REVOKE ALL ON FUNCTION public.fw_today_spend() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.fw_today_spend() TO fw_app;
