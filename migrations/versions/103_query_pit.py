"""第 7、8 课的回放视图、问数记录、案例与可清除的课堂靶子。"""

from alembic import op

revision = "103_query_pit"
down_revision = "102_evals"
branch_labels = None
depends_on = None

APPEND_ONLY = ("query_turns", "query_decisions", "lesson_correction_cases", "query_lesson_cache")


def upgrade():
    op.execute("""
        CREATE VIEW public.lesson_announcements WITH (security_barrier=true) AS
        SELECT a.*, (a.announced_at AT TIME ZONE 'Asia/Shanghai')::date AS announced_date,
               a.sha256 IS NOT NULL AS has_original
        FROM public.raw_announcements a WHERE a.available_at <= public.app_as_of()
    """)
    op.execute("""
        CREATE VIEW public.lesson_buybacks WITH (security_barrier=true) AS
        SELECT * FROM public.fn_get_buyback_as_of(public.app_as_of())
    """)
    op.execute("GRANT SELECT ON public.lesson_buybacks TO fw_app, ro_analyst")
    op.execute("GRANT SELECT ON public.lesson_announcements TO fw_app")
    op.execute("""
        GRANT SELECT(announcement_id, security_code, security_name, exchange, title, topic,
                     available_at, announced_at, announced_date, event_at, ingested_at,
                     announcement_time_known, has_original, code_needs_review)
        ON public.lesson_announcements TO ro_analyst
    """)
    op.execute("""
        CREATE TABLE public.lesson_correction_cases (
            old_id text NOT NULL REFERENCES public.raw_announcements(announcement_id),
            new_id text PRIMARY KEY REFERENCES public.raw_announcements(announcement_id),
            security_code text NOT NULL,
            first_plan_date date NOT NULL,
            field text NOT NULL CHECK (field IN
                ('amount_lower','amount_upper','price_cap','repurchased_amount')),
            old_value numeric NOT NULL, new_value numeric NOT NULL,
            CHECK (old_value <> new_value AND old_id <> new_id)
        )
    """)
    op.execute("""
        CREATE TABLE public.lesson_future_targets (
            slot smallint PRIMARY KEY CHECK (slot BETWEEN 1 AND 10),
            exchange text NOT NULL CHECK (exchange IN ('SZ','BJ')),
            announced_at timestamptz NOT NULL
        )
    """)
    op.execute("""
        GRANT SELECT, DELETE, INSERT(slot, exchange, announced_at)
        ON public.lesson_future_targets TO fw_app
    """)
    op.execute("""
        CREATE TABLE public.query_lesson_cache (
            key text PRIMARY KEY, payload jsonb NOT NULL
        )
    """)
    op.execute("GRANT INSERT(key, payload) ON public.query_lesson_cache TO fw_app")
    op.execute("""
        GRANT INSERT(old_id, new_id, security_code, first_plan_date, field, old_value, new_value)
        ON public.lesson_correction_cases TO fw_app
    """)
    # 问数记录。一行 query_turns 是一次出的口径卡和查询语句；学员的确认或打回、执行结果
    # 另记一行 query_decisions。两张表都只增。
    op.execute("""
        CREATE TABLE public.query_turns (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            thread_id text NOT NULL CHECK (thread_id ~ '^[0-9a-f]{32}$'),
            attempt integer NOT NULL CHECK (attempt > 0),
            question text NOT NULL CHECK (btrim(question) <> ''),
            feedback text,
            quiz_run text,
            quiz_no integer CHECK (quiz_no BETWEEN 1 AND 99),
            source text NOT NULL CHECK (source IN ('model', 'planted')),
            card jsonb NOT NULL CHECK (jsonb_typeof(card) = 'object'),
            sql text NOT NULL,
            explanation jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(explanation) = 'array'),
            chart jsonb,
            problem text,
            route text,
            model text,
            cost_usd numeric CHECK (cost_usd >= 0),
            total_ms integer CHECK (total_ms >= 0),
            as_of timestamptz,
            effective_at timestamptz NOT NULL,
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            trace_id text,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (thread_id, attempt)
        )
    """)
    op.execute("CREATE INDEX query_turns_quiz ON public.query_turns (quiz_run, quiz_no, attempt)")
    op.execute("""
        CREATE TABLE public.query_decisions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            turn_id bigint NOT NULL UNIQUE REFERENCES public.query_turns,
            decision text NOT NULL CHECK (decision IN ('confirm', 'reject')),
            comment text,
            result jsonb,
            row_count integer CHECK (row_count >= 0),
            truncated boolean NOT NULL DEFAULT false,
            exec_ms integer CHECK (exec_ms >= 0),
            error text,
            grade jsonb,
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            CHECK (decision <> 'reject' OR btrim(coalesce(comment, '')) <> '')
        )
    """)
    for table in APPEND_ONLY:
        op.execute(f"""
            CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE OR TRUNCATE ON public.{table}
            FOR EACH STATEMENT EXECUTE FUNCTION public.deny_history_change()
        """)
        op.execute(f"GRANT SELECT ON public.{table} TO fw_app")
    op.execute("""
        GRANT INSERT (thread_id, attempt, question, feedback, quiz_run, quiz_no, source, card, sql,
                      explanation, chart, problem, route, model, cost_usd, total_ms, as_of, effective_at,
                      role_code, trace_id)
        ON public.query_turns TO fw_app
    """)
    op.execute("""
        GRANT INSERT (turn_id, decision, comment, result, row_count, truncated, exec_ms, error,
                      grade, role_code)
        ON public.query_decisions TO fw_app
    """)


def downgrade():
    op.execute("DROP VIEW public.lesson_buybacks, public.lesson_announcements")
    op.execute("""
        DROP TABLE public.query_decisions, public.query_turns, public.query_lesson_cache,
                   public.lesson_correction_cases, public.lesson_future_targets
    """)
