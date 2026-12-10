"""公共层：会话里的岗位和回放时点、模型调用记录、效果指标、对错反馈、提示词版本、告警。

岗位和回放时点由后端在事务里写进会话变量 app.role、app.as_of，策略和视图通过
app_role()、app_as_of() 读取。新表都只增：应用账号只有 INSERT 和 SELECT，
只读账号只有 SELECT。
"""

from alembic import op

revision = "0006_common"
down_revision = "0005_midnight_rule"
branch_labels = None
depends_on = None

APPEND_ONLY = ("llm_calls", "effect_metrics", "feedback", "prompt_versions", "alerts", "alert_acks")


def upgrade():
    # 没设岗位时返回 NULL，由各策略自己决定放行还是拒绝；没设时点时就是现在。
    # 函数体只有一条表达式且不带 SET 子句，优化器可以内联进策略和视图。
    op.execute("""
        CREATE FUNCTION public.app_role() RETURNS text LANGUAGE sql STABLE PARALLEL SAFE AS $$
            SELECT nullif(pg_catalog.current_setting('app.role', true), '')
        $$
    """)
    op.execute("""
        CREATE FUNCTION public.app_as_of() RETURNS timestamptz LANGUAGE sql STABLE PARALLEL SAFE AS $$
            SELECT coalesce(
                nullif(pg_catalog.current_setting('app.as_of', true), '')::timestamptz,
                pg_catalog.now())
        $$
    """)
    op.execute("""
        CREATE FUNCTION public.app_is_replay() RETURNS boolean LANGUAGE sql STABLE PARALLEL SAFE AS $$
            SELECT nullif(pg_catalog.current_setting('app.as_of', true), '') IS NOT NULL
        $$
    """)
    for name in ("app_role", "app_as_of", "app_is_replay"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{name}() TO fw_app, ro_analyst")
    # 只读账号会执行模型写的查询。实测一条 SELECT 里调 set_config 就能把自己改成别的
    # 岗位，所以在本库收回它，只留给应用账号；只读会话的岗位由后端用 SET LOCAL 设置。
    op.execute("REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) TO fw_app")

    op.execute("""
        CREATE TABLE public.llm_calls (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            trace_id text,
            purpose text NOT NULL CHECK (btrim(purpose) <> ''),
            route text NOT NULL,
            model text,
            input_tokens integer CHECK (input_tokens >= 0),
            output_tokens integer CHECK (output_tokens >= 0),
            reasoning_tokens integer CHECK (reasoning_tokens >= 0),
            cost_usd numeric CHECK (cost_usd >= 0),
            ttft_ms integer CHECK (ttft_ms >= 0),
            total_ms integer NOT NULL CHECK (total_ms >= 0),
            status text NOT NULL CHECK (status IN (
                'ok', 'timeout', 'rate_limited', 'gateway_error', 'bad_response',
                'not_configured', 'aborted')),
            error text,
            streamed boolean NOT NULL DEFAULT false,
            thinking boolean NOT NULL DEFAULT false,
            gateway_call_id text,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("CREATE INDEX llm_calls_purpose_time ON public.llm_calls (purpose, created_at DESC)")
    op.execute("CREATE INDEX llm_calls_trace ON public.llm_calls (trace_id)")
    op.execute("""
        CREATE TABLE public.effect_metrics (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            stage text NOT NULL CHECK (stage ~ '^[a-z][a-z0-9_]*$'),
            metric text NOT NULL CHECK (btrim(metric) <> ''),
            value numeric NOT NULL,
            unit text NOT NULL DEFAULT '',
            version text NOT NULL DEFAULT '',
            lesson smallint CHECK (lesson BETWEEN 0 AND 99),
            sample_size integer CHECK (sample_size >= 0),
            note text,
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE INDEX effect_metrics_latest ON public.effect_metrics (stage, metric, id DESC)
    """)
    op.execute("""
        CREATE TABLE public.feedback (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            object_type text NOT NULL CHECK (object_type ~ '^[a-z][a-z0-9_]*$'),
            object_id text NOT NULL CHECK (btrim(object_id) <> ''),
            field text NOT NULL DEFAULT '',
            verdict text NOT NULL CHECK (verdict IN ('right', 'wrong')),
            note text,
            context jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(context) = 'object'),
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            trace_id text,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE INDEX feedback_object ON public.feedback (object_type, object_id, field, id DESC)
    """)
    # 学员在网页上写的提示词。同名同版本只能存一次，改了就存成新版本。
    op.execute("""
        CREATE TABLE public.prompt_versions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            name text NOT NULL CHECK (name ~ '^[a-z][a-z0-9_]*$'),
            version text NOT NULL CHECK (version ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$'),
            body text NOT NULL CHECK (btrim(body) <> ''),
            note text,
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (name, version)
        )
    """)
    # 告警本身不改；确认另记一行，一条告警最多确认一次。
    op.execute("""
        CREATE TABLE public.alerts (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            level text NOT NULL CHECK (level IN ('info', 'warning', 'critical')),
            source text NOT NULL CHECK (btrim(source) <> ''),
            title text NOT NULL CHECK (btrim(title) <> ''),
            detail text,
            dedup_key text,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE TABLE public.alert_acks (
            alert_id bigint PRIMARY KEY REFERENCES public.alerts,
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            note text,
            acked_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    for table in APPEND_ONLY:
        op.execute(f"""
            CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE OR TRUNCATE ON public.{table}
            FOR EACH STATEMENT EXECUTE FUNCTION public.deny_history_change()
        """)
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC, fw_app, ro_analyst")
        op.execute(f"GRANT SELECT ON public.{table} TO fw_app, ro_analyst")
    op.execute("""
        GRANT INSERT (trace_id, purpose, route, model, input_tokens, output_tokens, reasoning_tokens,
                      cost_usd, ttft_ms, total_ms, status, error, streamed, thinking, gateway_call_id)
        ON public.llm_calls TO fw_app
    """)
    op.execute("""
        GRANT INSERT (stage, metric, value, unit, version, lesson, sample_size, note)
        ON public.effect_metrics TO fw_app
    """)
    op.execute("""
        GRANT INSERT (object_type, object_id, field, verdict, note, context, role_code, trace_id)
        ON public.feedback TO fw_app
    """)
    op.execute("GRANT INSERT (name, version, body, note, role_code) ON public.prompt_versions TO fw_app")
    op.execute("GRANT INSERT (level, source, title, detail, dedup_key) ON public.alerts TO fw_app")
    op.execute("GRANT INSERT (alert_id, role_code, note) ON public.alert_acks TO fw_app")


def downgrade():
    op.execute("""
        DROP TABLE IF EXISTS public.alert_acks, public.alerts, public.prompt_versions, public.feedback,
                   public.effect_metrics, public.llm_calls
    """)
    op.execute("GRANT EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) TO PUBLIC")
    op.execute("REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM fw_app")
    op.execute("DROP FUNCTION public.app_is_replay(), public.app_as_of(), public.app_role()")
