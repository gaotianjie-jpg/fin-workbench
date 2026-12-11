"""预测、账本核验、结算和回测要用的表：模型版本、历史回放成绩、三段切分和开封记录、
演练副本、篡改演练记录、链头存档、调权记录、大模型判断、审报告记录、账本规则卡。

账本、结算、行情三张表的结构和触发器不动；只补给应用账号读它们的权限（原先只能写不能读，
结算和核验都要读）。结算按时点从公共事件修订函数取得账本行对应的证券。
"""

from alembic import op

revision = "106_predict_ledger"
down_revision = "105_scheduling"
branch_labels = None
depends_on = None

APPEND_ONLY = (
    "predict_rule_cards", "predict_live_inputs", "predict_models", "predict_runs", "predict_replay_predictions",
    "predict_splits", "predict_seal_openings", "predict_tamper_drills", "predict_chain_anchors",
    "predict_weight_updates", "predict_llm_judgments", "predict_audit_attempts",
)


def upgrade():
    op.execute("""
        GRANT SELECT ON public.pit_daily_market, public.prediction_signal_ledger,
            public.prediction_settlements TO fw_app
    """)
    # 学员定的账本规则。改规则就是再存一版，最新一版生效。
    op.execute("""
        CREATE TABLE public.predict_rule_cards (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            choices jsonb NOT NULL CHECK (jsonb_typeof(choices) = 'object'),
            note text,
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE TABLE public.predict_live_inputs (
            ledger_id bigint PRIMARY KEY REFERENCES public.prediction_signal_ledger,
            announcement_id text NOT NULL REFERENCES public.raw_announcements,
            security_code text NOT NULL,
            available_at timestamptz NOT NULL,
            entry_date date NOT NULL,
            industry text NOT NULL,
            base_probability numeric NOT NULL CHECK (base_probability BETWEEN 0 AND 1),
            llm_probability numeric CHECK (llm_probability BETWEEN 0 AND 1),
            weights jsonb NOT NULL CHECK (jsonb_typeof(weights) = 'object')
        )
    """)
    # 定了版的模型：一个版本、一个期限一行，参数（权重、标准化用的均值方差等）整份存下来。
    op.execute("""
        CREATE TABLE public.predict_models (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            version text NOT NULL CHECK (btrim(version) <> ''),
            kind text NOT NULL CHECK (kind IN ('lr', 'base', 'llm', 'blend')),
            feature_set text NOT NULL DEFAULT '',
            pool text NOT NULL DEFAULT '',
            horizon_days integer NOT NULL CHECK (horizon_days IN (1, 5, 20)),
            params jsonb NOT NULL CHECK (jsonb_typeof(params) = 'object'),
            train_from date,
            train_to date,
            sample_size integer CHECK (sample_size >= 0),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (version, horizon_days)
        )
    """)
    # 试验记录：每跑一次回放、回测、破坏性检验、凭记忆检验都记一行，报成绩时数得出一共试了几次。
    op.execute("""
        CREATE TABLE public.predict_runs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            kind text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]*$'),
            label text NOT NULL DEFAULT '',
            config jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(config) = 'object'),
            summary jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(summary) = 'object'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("CREATE INDEX predict_runs_kind ON public.predict_runs (kind, id DESC)")
    # 历史回放的成绩：以公告为单位，不进账本。
    op.execute("""
        CREATE TABLE public.predict_replay_predictions (
            run_id bigint NOT NULL REFERENCES public.predict_runs,
            announcement_id text NOT NULL,
            security_code text NOT NULL,
            available_at timestamptz NOT NULL,
            entry_date date NOT NULL,
            horizon_days integer NOT NULL CHECK (horizon_days IN (1, 5, 20)),
            segment text NOT NULL,
            probability numeric NOT NULL CHECK (probability BETWEEN 0 AND 1),
            base_probability numeric NOT NULL CHECK (base_probability BETWEEN 0 AND 1),
            outcome smallint NOT NULL CHECK (outcome IN (0, 1)),
            stock_return numeric NOT NULL,
            industry_return numeric NOT NULL,
            PRIMARY KEY (run_id, announcement_id, horizon_days)
        )
    """)
    # 三段切分。日期是公告可用时间的上海日期，两头都含。
    op.execute("""
        CREATE TABLE public.predict_splits (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            pool text NOT NULL,
            train_start date NOT NULL, train_end date NOT NULL,
            tune_start date NOT NULL, tune_end date NOT NULL,
            sealed_start date NOT NULL, sealed_end date NOT NULL,
            gap_trading_days integer NOT NULL CHECK (gap_trading_days >= 0),
            counts jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(counts) = 'object'),
            note text,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            CHECK (train_start <= train_end AND train_end < tune_start AND tune_start <= tune_end
                   AND tune_end < sealed_start AND sealed_start <= sealed_end)
        )
    """)
    # 开封记录。一种切分只能开一次（主键）；任何两次开封的封存日期不许重叠（排他约束），
    # 所以换一个名字重切一遍也开不了第二次。
    op.execute("""
        CREATE TABLE public.predict_seal_openings (
            split_id bigint PRIMARY KEY REFERENCES public.predict_splits,
            sealed_range daterange NOT NULL,
            model_version text NOT NULL,
            result jsonb NOT NULL CHECK (jsonb_typeof(result) = 'object'),
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            opened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            EXCLUDE USING gist (sealed_range WITH &&)
        )
    """)
    # 演练副本：和账本同样的列，没有任何约束和触发器，专门给"模拟篡改"改着玩。
    op.execute("CREATE TABLE public.predict_ledger_drill (LIKE public.prediction_signal_ledger)")
    op.execute("""
        CREATE TABLE public.predict_tamper_drills (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            source text NOT NULL DEFAULT 'live',
            mode text NOT NULL CHECK (mode IN ('value', 'reseal')),
            ledger_rows bigint NOT NULL CHECK (ledger_rows > 0),
            tampered_row bigint NOT NULL,
            old_value text NOT NULL,
            new_value text NOT NULL,
            reported_row bigint,
            head_mismatch boolean NOT NULL DEFAULT false,
            detected boolean NOT NULL,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    # 链头存档：每天结算后把账本行数和最后一行的校验码抄一份，整段重写会和它对不上。
    op.execute("""
        CREATE TABLE public.predict_chain_anchors (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            ledger_rows bigint NOT NULL CHECK (ledger_rows >= 0),
            head_hash text NOT NULL CHECK (head_hash ~ '^[0-9a-f]{64}$'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE TABLE public.predict_weight_updates (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            horizon_days integer NOT NULL CHECK (horizon_days IN (1, 5, 20)),
            source text NOT NULL,
            eta numeric NOT NULL CHECK (eta >= 0),
            max_step numeric NOT NULL CHECK (max_step > 0),
            floor numeric NOT NULL CHECK (floor >= 0),
            ceiling numeric NOT NULL CHECK (ceiling <= 1),
            routes jsonb NOT NULL CHECK (jsonb_typeof(routes) = 'array'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    # 大模型的判断：凭记忆检验的两种问法，以及实时登记时那一路信号的原始判断。
    op.execute("""
        CREATE TABLE public.predict_llm_judgments (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            batch text NOT NULL CHECK (btrim(batch) <> ''),
            announcement_id text NOT NULL,
            variant text NOT NULL CHECK (variant IN ('named', 'masked')),
            repeat integer NOT NULL DEFAULT 1 CHECK (repeat > 0),
            horizon_days integer NOT NULL CHECK (horizon_days IN (1, 5, 20)),
            route text NOT NULL,
            model text,
            judgment smallint CHECK (judgment IN (0, 1)),
            outcome smallint CHECK (outcome IN (0, 1)),
            available_at timestamptz NOT NULL,
            cost_usd numeric,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (batch, announcement_id, variant, repeat, horizon_days)
        )
    """)
    op.execute("""
        CREATE TABLE public.predict_audit_attempts (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            report_run_id bigint NOT NULL REFERENCES public.predict_runs,
            picked jsonb NOT NULL CHECK (jsonb_typeof(picked) = 'array'),
            found integer NOT NULL CHECK (found >= 0),
            planted integer NOT NULL CHECK (planted > 0),
            false_alarms integer NOT NULL CHECK (false_alarms >= 0),
            role_code text NOT NULL REFERENCES public.staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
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
        GRANT INSERT (ledger_id, announcement_id, security_code, available_at, entry_date, industry,
                      base_probability, llm_probability, weights) ON public.predict_live_inputs TO fw_app
    """)
    op.execute("GRANT INSERT (choices, note, role_code) ON public.predict_rule_cards TO fw_app")
    op.execute("""
        GRANT INSERT (version, kind, feature_set, pool, horizon_days, params, train_from, train_to,
                      sample_size) ON public.predict_models TO fw_app
    """)
    op.execute("GRANT INSERT (kind, label, config, summary) ON public.predict_runs TO fw_app")
    op.execute("""
        GRANT INSERT (run_id, announcement_id, security_code, available_at, entry_date, horizon_days,
                      segment, probability, base_probability, outcome, stock_return, industry_return)
        ON public.predict_replay_predictions TO fw_app
    """)
    op.execute("""
        GRANT INSERT (pool, train_start, train_end, tune_start, tune_end, sealed_start, sealed_end,
                      gap_trading_days, counts, note) ON public.predict_splits TO fw_app
    """)
    op.execute("""
        GRANT INSERT (split_id, sealed_range, model_version, result, role_code)
        ON public.predict_seal_openings TO fw_app
    """)
    op.execute("""
        GRANT INSERT (source, mode, ledger_rows, tampered_row, old_value, new_value, reported_row,
                      head_mismatch, detected) ON public.predict_tamper_drills TO fw_app
    """)
    op.execute("GRANT INSERT (ledger_rows, head_hash) ON public.predict_chain_anchors TO fw_app")
    op.execute("""
        GRANT INSERT (horizon_days, source, eta, max_step, floor, ceiling, routes)
        ON public.predict_weight_updates TO fw_app
    """)
    op.execute("""
        GRANT INSERT (batch, announcement_id, variant, repeat, horizon_days, route, model, judgment,
                      outcome, available_at, cost_usd) ON public.predict_llm_judgments TO fw_app
    """)
    op.execute("""
        GRANT INSERT (report_run_id, picked, found, planted, false_alarms, role_code)
        ON public.predict_audit_attempts TO fw_app
    """)
    op.execute("REVOKE ALL ON public.predict_ledger_drill FROM PUBLIC, fw_app, ro_analyst")
    op.execute("""
        GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON public.predict_ledger_drill TO fw_app
    """)
    op.execute("GRANT SELECT ON public.predict_ledger_drill TO ro_analyst")


def downgrade():
    op.execute("""
        DROP TABLE IF EXISTS public.predict_audit_attempts, public.predict_llm_judgments,
            public.predict_weight_updates, public.predict_chain_anchors, public.predict_tamper_drills,
            public.predict_ledger_drill, public.predict_seal_openings, public.predict_splits,
            public.predict_replay_predictions, public.predict_runs, public.predict_models,
            public.predict_rule_cards, public.predict_live_inputs
    """)
    op.execute("""
        REVOKE SELECT ON public.pit_daily_market, public.prediction_signal_ledger,
            public.prediction_settlements FROM fw_app
    """)
