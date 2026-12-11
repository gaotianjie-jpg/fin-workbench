"""评测与选型（第 3 到 6 课）：样本集、批量运行、金标、银标、成绩单、自动核查、错误分级、选型。

约定：
- 人做的判定只增（金标核定、银标抽检、错误分级清单、留出那份看过的记录）。
- 批量运行和后台任务是会更新进度的工作表，应用账号可以改它们的状态列。
- 埋的错例（eval_gold_traps）和金标、银标答案不给只读账号：模型写的查询读不到考题答案。
"""

from alembic import op

revision = "102_evals"
down_revision = "101_gateway_extract"
branch_labels = None
depends_on = None

APPEND_ONLY = ("eval_gold_reviews", "eval_silver_checks", "eval_holdout_views",
               "eval_error_levels", "eval_scorecards")
WORKING = ("eval_gold_traps", "eval_sets", "eval_set_items", "eval_runs", "eval_run_items", "eval_gold_prefill",
           "eval_silver", "eval_spot_batches", "eval_check_batches", "eval_check_results",
           "eval_selections", "eval_jobs")


def upgrade():
    # 样本集：gold（金标 20 份）、silver-pool（送去两家模型抽的候选，按随机序）、自定义的。
    op.execute("""
        CREATE TABLE public.eval_sets (
            name text PRIMARY KEY CHECK (name ~ '^[a-z][a-z0-9_-]*$'),
            kind text NOT NULL CHECK (kind IN ('gold', 'pool', 'custom')),
            version text NOT NULL DEFAULT 'v1',
            seed integer,
            params jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(params) = 'object'),
            note text,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE TABLE public.eval_set_items (
            set_name text NOT NULL REFERENCES public.eval_sets,
            announcement_id text NOT NULL REFERENCES public.raw_announcements,
            stratum text NOT NULL,
            ordinal integer NOT NULL,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (set_name, announcement_id)
        )
    """)
    op.execute("CREATE INDEX eval_set_items_order ON public.eval_set_items (set_name, ordinal)")
    # 一次批量运行：对一批公告用同一版提示词、同一条路由抽一遍。
    op.execute("""
        CREATE TABLE public.eval_runs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            kind text NOT NULL DEFAULT 'extract' CHECK (kind ~ '^[a-z][a-z0-9_]*$'),
            label text NOT NULL DEFAULT '',
            group_id text,
            sample_set text NOT NULL,
            prompt_version text NOT NULL,
            route text NOT NULL,
            thinking boolean NOT NULL DEFAULT false,
            dict_version text NOT NULL DEFAULT '',
            variant text NOT NULL DEFAULT '',
            concurrency integer NOT NULL DEFAULT 4 CHECK (concurrency BETWEEN 1 AND 64),
            total integer NOT NULL DEFAULT 0 CHECK (total >= 0),
            status text NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'finished', 'stopped')),
            stop_reason text,
            params jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(params) = 'object'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            finished_at timestamptz
        )
    """)
    op.execute("CREATE INDEX eval_runs_group ON public.eval_runs (group_id, label)")
    op.execute("""
        CREATE TABLE public.eval_run_items (
            run_id bigint NOT NULL REFERENCES public.eval_runs ON DELETE CASCADE,
            announcement_id text NOT NULL,
            status text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'ok', 'failed', 'unavailable')),
            verified boolean,
            raw_verified boolean,
            fields jsonb,
            evidence jsonb,
            problems jsonb,
            errors jsonb,
            detail jsonb,
            model text,
            input_tokens integer,
            output_tokens integer,
            reasoning_tokens integer,
            cost_usd numeric,
            ttft_ms integer,
            total_ms integer,
            attempts integer NOT NULL DEFAULT 0,
            error text,
            trace_id text,
            updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (run_id, announcement_id)
        )
    """)
    op.execute("CREATE INDEX eval_run_items_status ON public.eval_run_items (run_id, status)")
    # 金标：预填的答案（学员看到的那一版，埋的错已经在里面）、埋错位置、逐格核定记录。
    op.execute("""
        CREATE TABLE public.eval_gold_prefill (
            announcement_id text PRIMARY KEY REFERENCES public.raw_announcements,
            run_id bigint REFERENCES public.eval_runs,
            fields jsonb NOT NULL CHECK (jsonb_typeof(fields) = 'object'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE TABLE public.eval_gold_traps (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            announcement_id text NOT NULL REFERENCES public.raw_announcements,
            field text NOT NULL,
            trap_type text NOT NULL,
            planted jsonb,
            truth jsonb,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (announcement_id, field)
        )
    """)
    op.execute("""
        CREATE TABLE public.eval_gold_reviews (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            announcement_id text NOT NULL REFERENCES public.raw_announcements,
            field text NOT NULL,
            action text NOT NULL CHECK (action IN ('confirm', 'correct')),
            value text,
            page integer CHECK (page >= 1),
            quote text,
            note text,
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE INDEX eval_gold_reviews_cell
        ON public.eval_gold_reviews (announcement_id, field, id DESC)
    """)
    # 银标：两家模型各抽一遍、程序核对全过、逐字段一致的公告。split 分日常用和留出两份。
    op.execute("""
        CREATE TABLE public.eval_silver (
            announcement_id text PRIMARY KEY REFERENCES public.raw_announcements,
            split text NOT NULL CHECK (split IN ('daily', 'holdout')),
            fields jsonb NOT NULL CHECK (jsonb_typeof(fields) = 'object'),
            run_main bigint REFERENCES public.eval_runs,
            run_second bigint REFERENCES public.eval_runs,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE TABLE public.eval_spot_batches (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            kind text NOT NULL DEFAULT 'silver',
            seed integer NOT NULL,
            announcement_ids jsonb NOT NULL CHECK (jsonb_typeof(announcement_ids) = 'array'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE TABLE public.eval_silver_checks (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            batch_id bigint NOT NULL REFERENCES public.eval_spot_batches,
            announcement_id text NOT NULL,
            field text NOT NULL,
            verdict text NOT NULL CHECK (verdict IN ('right', 'wrong')),
            note text,
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE INDEX eval_silver_checks_cell
        ON public.eval_silver_checks (batch_id, announcement_id, field, id DESC)
    """)
    # 留出那份银标每个（提示词版本、路由、开不开思考）只看一次。
    op.execute("""
        CREATE TABLE public.eval_holdout_views (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            prompt_version text NOT NULL,
            route text NOT NULL,
            thinking boolean NOT NULL DEFAULT false,
            run_id bigint,
            scores jsonb NOT NULL CHECK (jsonb_typeof(scores) = 'object'),
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (prompt_version, route, thinking)
        )
    """)
    # 成绩单：一次"金标加银标"评测的全部数字，定格保存，前后对比和选型都读它。
    op.execute("""
        CREATE TABLE public.eval_scorecards (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            group_id text,
            label text NOT NULL DEFAULT '',
            prompt_version text NOT NULL,
            route text NOT NULL,
            thinking boolean NOT NULL DEFAULT false,
            dict_version text NOT NULL DEFAULT '',
            gold_run_id bigint,
            silver_run_id bigint,
            payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE INDEX eval_scorecards_version
        ON public.eval_scorecards (prompt_version, route, thinking, id DESC)
    """)
    # 错误分级清单：学员给每种错定级。每保存一次是一个新版本，旧版本留着。
    op.execute("""
        CREATE TABLE public.eval_error_levels (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            list_version integer NOT NULL CHECK (list_version >= 1),
            error_key text NOT NULL,
            level text NOT NULL CHECK (level IN ('fatal', 'serious', 'minor', 'ignore')),
            note text,
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (list_version, error_key)
        )
    """)
    # 四种自动核查：一批样本一个批次，逐格记每种核查过没过、为什么。
    op.execute("""
        CREATE TABLE public.eval_check_batches (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            kind text NOT NULL DEFAULT 'checks' CHECK (kind IN ('checks', 'judge_bias')),
            base_run_id bigint REFERENCES public.eval_runs,
            params jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(params) = 'object'),
            summary jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(summary) = 'object'),
            status text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'finished', 'stopped')),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            finished_at timestamptz
        )
    """)
    op.execute("""
        CREATE TABLE public.eval_check_results (
            batch_id bigint NOT NULL REFERENCES public.eval_check_batches ON DELETE CASCADE,
            announcement_id text NOT NULL,
            field text NOT NULL,
            check_type text NOT NULL CHECK (check_type IN ('rules', 'twice', 'judge', 'paraphrase')),
            variant text NOT NULL DEFAULT '',
            passed boolean NOT NULL,
            reason text,
            detail jsonb,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (batch_id, announcement_id, field, check_type, variant)
        )
    """)
    # 一次选型：几个候选各跑几遍，结果定格在 result 里。
    op.execute("""
        CREATE TABLE public.eval_selections (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            prompt_version text NOT NULL,
            params jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(params) = 'object'),
            result jsonb,
            status text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'finished', 'stopped')),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            finished_at timestamptz
        )
    """)
    # 网页上点的"一键跑"在后台跑，页面按编号查进度。
    op.execute("""
        CREATE TABLE public.eval_jobs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            kind text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]*$'),
            params jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(params) = 'object'),
            status text NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'finished', 'failed', 'stopped')),
            progress jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(progress) = 'object'),
            result jsonb,
            error text,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            heartbeat_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            finished_at timestamptz
        )
    """)
    op.execute("CREATE INDEX eval_jobs_kind ON public.eval_jobs (kind, id DESC)")

    for table in APPEND_ONLY + WORKING:
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC, fw_app, ro_analyst")
    for table in APPEND_ONLY:
        op.execute(f"""
            CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE OR TRUNCATE ON public.{table}
            FOR EACH STATEMENT EXECUTE FUNCTION public.deny_history_change()
        """)
        op.execute(f"GRANT SELECT, INSERT ON public.{table} TO fw_app")
    for table in WORKING:
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON public.{table} TO fw_app")
    # 重做一批核查、重建候选集时要删旧行；金标预填、银标只在没人核过之前允许重装。
    for table in ("eval_run_items", "eval_runs", "eval_check_results", "eval_check_batches",
                  "eval_set_items", "eval_sets", "eval_gold_prefill", "eval_gold_traps", "eval_silver"):
        op.execute(f"GRANT DELETE ON public.{table} TO fw_app")
    # 只读账号只看得到运行和成绩单，看不到答案和埋的错。
    op.execute("GRANT SELECT ON public.eval_runs, public.eval_scorecards TO ro_analyst")

    # 别的工作流（提示词示例、微调训练数据）用它把金标剔出去，不需要读金标表的权限。
    op.execute("""
        CREATE FUNCTION public.eval_is_gold(text) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            SELECT EXISTS (SELECT 1 FROM public.eval_set_items
                           WHERE set_name = 'gold' AND announcement_id = $1)
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.eval_is_gold(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.eval_is_gold(text) TO fw_app, ro_analyst")
    # 每格的金标答案：最新一次核定；确认就取预填值，改正就取改后的值。
    op.execute("""
        CREATE VIEW public.eval_gold_answers AS
        SELECT r.announcement_id, r.field, r.action, r.note, r.role_code, r.created_at AS reviewed_at,
               CASE WHEN r.action = 'confirm' THEN p.fields -> r.field
                    WHEN r.value IS NULL THEN 'null'::jsonb
                    ELSE jsonb_build_object('value', r.value, 'page', r.page, 'quote', r.quote)
               END AS cell
        FROM (SELECT DISTINCT ON (announcement_id, field) *
              FROM public.eval_gold_reviews ORDER BY announcement_id, field, id DESC) r
        JOIN public.eval_gold_prefill p USING (announcement_id)
    """)
    op.execute("REVOKE ALL ON public.eval_gold_answers FROM PUBLIC, ro_analyst")
    op.execute("GRANT SELECT ON public.eval_gold_answers TO fw_app")


def downgrade():
    op.execute("DROP VIEW IF EXISTS public.eval_gold_answers")
    op.execute("DROP FUNCTION IF EXISTS public.eval_is_gold(text)")
    op.execute("""
        DROP TABLE IF EXISTS public.eval_jobs, public.eval_selections, public.eval_check_results, public.eval_check_batches,
            public.eval_error_levels, public.eval_scorecards, public.eval_holdout_views,
            public.eval_silver_checks, public.eval_spot_batches, public.eval_silver,
            public.eval_gold_reviews, public.eval_gold_traps, public.eval_gold_prefill,
            public.eval_run_items, public.eval_runs, public.eval_set_items, public.eval_sets
    """)
