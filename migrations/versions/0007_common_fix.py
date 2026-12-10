"""公共层返工：流没传完的状态、非有限数值的约束、告警去重由数据库把关、读取已入库的回购事件。"""

from alembic import op

revision = "0007_common_fix"
down_revision = "0006_common"
branch_labels = None
depends_on = None

STATUSES = "'ok', 'timeout', 'rate_limited', 'gateway_error', 'bad_response', 'not_configured', 'aborted'"
# numeric 里 NaN 比任何数都大，所以"小于正无穷"同时挡住 NaN 和正无穷。
FINITE = "{column} > '-Infinity'::numeric AND {column} < 'Infinity'::numeric"
BUYBACK_AMOUNTS = ("amount_lower", "amount_upper", "price_cap", "repurchased_amount")


def upgrade():
    # 流式回答没有正常结束就断了，单独一种状态。
    op.execute("ALTER TABLE public.llm_calls DROP CONSTRAINT llm_calls_status_check")
    op.execute(f"""
        ALTER TABLE public.llm_calls ADD CONSTRAINT llm_calls_status_check
            CHECK (status IN ({STATUSES}, 'incomplete'))
    """)
    # NaN 和无穷大能通过 ">= 0" 这类检查，读出来却会让接口和统计出错。旧行不追查，新行一律挡住。
    op.execute(f"""
        ALTER TABLE public.llm_calls ADD CONSTRAINT llm_calls_cost_finite
            CHECK ({FINITE.format(column="cost_usd")}) NOT VALID
    """)
    op.execute(f"""
        ALTER TABLE public.effect_metrics ADD CONSTRAINT effect_metrics_value_finite
            CHECK ({FINITE.format(column="value")}) NOT VALID
    """)
    for column in BUYBACK_AMOUNTS:
        op.execute(f"""
            ALTER TABLE public.pit_buyback_events ADD CONSTRAINT pit_buyback_{column}_finite
                CHECK ({FINITE.format(column=column)}) NOT VALID
        """)

    # 同一个去重键还有没确认的告警时，新的插入被跳过。同键的插入用事务级咨询锁排队，
    # 后来的要等前一个事务结束、看到它的结果再判断，并发也插不出两条。
    op.execute("""
        CREATE FUNCTION public.skip_duplicate_alert() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF NEW.dedup_key IS NULL THEN
                RETURN NEW;
            END IF;
            PERFORM pg_advisory_xact_lock(74692, hashtext(NEW.dedup_key));
            IF EXISTS (
                SELECT FROM public.alerts a
                WHERE a.dedup_key = NEW.dedup_key
                  AND NOT EXISTS (SELECT FROM public.alert_acks k WHERE k.alert_id = a.id)
            ) THEN
                RETURN NULL;
            END IF;
            RETURN NEW;
        END; $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.skip_duplicate_alert() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER skip_duplicate BEFORE INSERT ON public.alerts
        FOR EACH ROW EXECUTE FUNCTION public.skip_duplicate_alert()
    """)
    op.execute("ALTER TABLE public.alerts ADD CONSTRAINT alerts_dedup_key_not_blank CHECK (btrim(dedup_key) <> '')")
    op.execute("CREATE INDEX alerts_dedup_key ON public.alerts (dedup_key, id DESC) WHERE dedup_key IS NOT NULL")

    # 应用账号不能直接读事件表。重复抽取没有写入时，要把库里已有的那一行读出来和本次的值分开给。
    op.execute("""
        CREATE FUNCTION public.fn_buyback_event_stored(p_announcement_id text, p_prompt_version text, p_model text)
        RETURNS SETOF public.pit_buyback_events
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
            SELECT e.* FROM public.pit_buyback_events e
            WHERE e.announcement_id = p_announcement_id AND e.prompt_version = p_prompt_version
              AND e.model = p_model
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.fn_buyback_event_stored(text, text, text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.fn_buyback_event_stored(text, text, text) TO fw_app")


def downgrade():
    op.execute("DROP FUNCTION public.fn_buyback_event_stored(text, text, text)")
    op.execute("DROP INDEX public.alerts_dedup_key")
    op.execute("ALTER TABLE public.alerts DROP CONSTRAINT alerts_dedup_key_not_blank")
    op.execute("DROP TRIGGER skip_duplicate ON public.alerts")
    op.execute("DROP FUNCTION public.skip_duplicate_alert()")
    for column in BUYBACK_AMOUNTS:
        op.execute(f"ALTER TABLE public.pit_buyback_events DROP CONSTRAINT pit_buyback_{column}_finite")
    op.execute("ALTER TABLE public.effect_metrics DROP CONSTRAINT effect_metrics_value_finite")
    op.execute("ALTER TABLE public.llm_calls DROP CONSTRAINT llm_calls_cost_finite")
    op.execute("ALTER TABLE public.llm_calls DROP CONSTRAINT llm_calls_status_check")
    # 已经记下的 incomplete 行不满足旧约束，回退时只约束之后写入的行。
    op.execute(f"""
        ALTER TABLE public.llm_calls ADD CONSTRAINT llm_calls_status_check
            CHECK (status IN ({STATUSES})) NOT VALID
    """)
