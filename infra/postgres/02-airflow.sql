-- 新库初始化和现有实例共用。未配置密码时角色不能用密码连接。
\set ON_ERROR_STOP on
\getenv airflow_pw AIRFLOW_DB_PASSWORD
SELECT 'CREATE ROLE fw_airflow LOGIN' WHERE NOT EXISTS (
  SELECT FROM pg_roles WHERE rolname = 'fw_airflow'
) \gexec
\if :{?airflow_pw}
ALTER ROLE fw_airflow PASSWORD :'airflow_pw';
\endif
SELECT 'CREATE DATABASE workbench_airflow OWNER fw_airflow' WHERE NOT EXISTS (
  SELECT FROM pg_database WHERE datname = 'workbench_airflow'
) \gexec
REVOKE ALL ON DATABASE workbench_airflow FROM PUBLIC;
ALTER DATABASE workbench_airflow SET timezone TO 'UTC';
