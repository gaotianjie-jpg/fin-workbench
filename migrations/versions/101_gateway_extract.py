"""工作流 01（第 1、2 课）：调用实验留档、网关限额改动留痕、成本测算配置、字段字典版本。

全部是新增的表和函数，不改 0001–0006 建的东西。新表都只增：应用账号只有 INSERT 和
SELECT，只读账号只有 SELECT。
"""

from alembic import op

revision = "101_gateway_extract"
down_revision = "0008_common_fix2"
branch_labels = None
depends_on = None

APPEND_ONLY = ("lab_batches", "lab_runs", "gateway_limit_changes", "cost_settings",
               "buyback_dictionaries", "buyback_prompt_dictionary", "buyback_event_dictionary")


def upgrade():
    # 一组实验：同一份公告连跑 N 次（repeat）、限流演示连发（burst）、抽查 10 份（spot）。
    op.execute("""
        CREATE TABLE public.lab_batches (
            id text PRIMARY KEY CHECK (id ~ '^[0-9a-f]{32}$'),
            kind text NOT NULL CHECK (kind IN ('repeat', 'burst', 'spot')),
            params jsonb NOT NULL CHECK (jsonb_typeof(params) = 'object'),
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    # 一次调用一行。request_json、response_json 是发给网关的请求和网关返回的原样（密钥已打码），
    # 课上教读 JSON 用，用 json 类型存，键的先后顺序和收发时一样；里面有公告原文，所以这张表不给只读账号看正文两列。
    op.execute("""
        CREATE TABLE public.lab_runs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            batch_id text NOT NULL REFERENCES public.lab_batches,
            seq integer NOT NULL CHECK (seq > 0),
            announcement_id text,
            prompt_version text,
            dictionary_version text,
            route text NOT NULL,
            model text,
            thinking boolean NOT NULL DEFAULT false,
            temperature numeric,
            streamed boolean NOT NULL DEFAULT false,
            trace_id text,
            status text NOT NULL,
            http_status integer,
            error text,
            input_tokens integer,
            cached_tokens integer,
            output_tokens integer,
            reasoning_tokens integer,
            cost_usd numeric,
            ttft_ms integer,
            total_ms integer,
            verified boolean,
            answer jsonb,
            fields jsonb,
            evidence jsonb,
            problems jsonb,
            request_json json,
            response_json json,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (batch_id, seq)
        )
    """)
    # 网页上每改一次虚拟密钥的预算或限流，记一行：改之前、改之后、谁改的。
    op.execute("""
        CREATE TABLE public.gateway_limit_changes (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            key_token text NOT NULL,
            key_alias text,
            before jsonb NOT NULL,
            after jsonb NOT NULL,
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            trace_id text,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    # 成本测算用的单价表和汇率。改一次存一行，最新一行生效。
    op.execute("""
        CREATE TABLE public.cost_settings (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            settings jsonb NOT NULL CHECK (jsonb_typeof(settings) = 'object'),
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    # 字段字典版本：阶段、用途、资金来源三格各自是抄原文还是从给定选项里选，选项有哪些。
    op.execute("""
        CREATE TABLE public.buyback_dictionaries (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            version text NOT NULL UNIQUE CHECK (version ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$'),
            spec jsonb NOT NULL CHECK (jsonb_typeof(spec) = 'object'),
            note text,
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    # 哪版提示词是照着哪版字典写的。同一版提示词改配就再记一行，最新一行生效。
    op.execute("""
        CREATE TABLE public.buyback_prompt_dictionary (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            prompt_version text NOT NULL,
            dictionary_version text NOT NULL,
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    # 入库的回购事件是按哪版字典核对的。事件表本身不加列（它的行类型被时点函数引用）。
    op.execute("""
        CREATE TABLE public.buyback_event_dictionary (
            event_id bigint PRIMARY KEY REFERENCES public.pit_buyback_events,
            dictionary_version text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    for table in APPEND_ONLY:
        op.execute(f"""
            CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE OR TRUNCATE ON public.{table}
            FOR EACH STATEMENT EXECUTE FUNCTION public.deny_history_change()
        """)
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC, fw_app, ro_analyst")
        op.execute(f"GRANT SELECT ON public.{table} TO fw_app")
    op.execute("""
        GRANT SELECT ON public.lab_batches, public.gateway_limit_changes, public.cost_settings,
            public.buyback_dictionaries, public.buyback_prompt_dictionary,
            public.buyback_event_dictionary TO ro_analyst
    """)
    op.execute("""
        GRANT SELECT (id, batch_id, seq, announcement_id, prompt_version, dictionary_version, route,
            model, thinking, temperature, streamed, trace_id, status, http_status, error,
            input_tokens, cached_tokens, output_tokens, reasoning_tokens, cost_usd, ttft_ms, total_ms,
            verified, created_at) ON public.lab_runs TO ro_analyst
    """)
    op.execute("GRANT INSERT (id, kind, params, role_code) ON public.lab_batches TO fw_app")
    op.execute("""
        GRANT INSERT (batch_id, seq, announcement_id, prompt_version, dictionary_version, route,
            model, thinking, temperature, streamed, trace_id, status, http_status, error,
            input_tokens, cached_tokens, output_tokens, reasoning_tokens, cost_usd, ttft_ms, total_ms,
            verified, answer, fields, evidence, problems, request_json, response_json)
        ON public.lab_runs TO fw_app
    """)
    op.execute("""
        GRANT INSERT (key_token, key_alias, before, after, role_code, trace_id)
        ON public.gateway_limit_changes TO fw_app
    """)
    op.execute("GRANT INSERT (settings, role_code) ON public.cost_settings TO fw_app")
    op.execute("""
        GRANT INSERT (version, spec, note, role_code) ON public.buyback_dictionaries TO fw_app
    """)
    op.execute("""
        GRANT INSERT (prompt_version, dictionary_version, role_code)
        ON public.buyback_prompt_dictionary TO fw_app
    """)
    op.execute("""
        GRANT INSERT (event_id, dictionary_version) ON public.buyback_event_dictionary TO fw_app
    """)
    # 事件雷达要看同一轮回购的各个版本，fn_get_buyback_as_of 只给每轮最新的一行。
    # 这个函数给出截至某一时点已经可用的全部修订，可用时间同样取目录现值。
    # 用 RETURNS TABLE 写明各列，事件表以后加列不影响它。
    op.execute("""
        CREATE FUNCTION public.fn_buyback_events_as_of(cutoff timestamptz)
        RETURNS TABLE (
            id bigint, announcement_id text, security_code text, first_plan_date date,
            revision integer, stage text, purpose text, funding_source text,
            amount_lower numeric, amount_upper numeric, price_cap numeric,
            repurchased_amount numeric, prompt_version text, model text, evidence jsonb,
            available_at timestamptz
        )
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
            SELECT e.id, e.announcement_id, e.security_code, e.first_plan_date, e.revision,
                   e.stage, e.purpose, e.funding_source, e.amount_lower, e.amount_upper,
                   e.price_cap, e.repurchased_amount, e.prompt_version, e.model, e.evidence,
                   a.available_at
            FROM public.pit_buyback_events e JOIN public.raw_announcements a USING (announcement_id)
            WHERE a.available_at <= cutoff
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.fn_buyback_events_as_of(timestamptz) FROM PUBLIC")
    op.execute("""
        GRANT EXECUTE ON FUNCTION public.fn_buyback_events_as_of(timestamptz) TO fw_app, ro_analyst
    """)


def downgrade():
    op.execute("DROP FUNCTION IF EXISTS public.fn_buyback_events_as_of(timestamptz)")
    op.execute("""
        DROP TABLE IF EXISTS public.buyback_event_dictionary, public.buyback_prompt_dictionary,
            public.buyback_dictionaries, public.cost_settings, public.gateway_limit_changes,
            public.lab_runs, public.lab_batches
    """)
