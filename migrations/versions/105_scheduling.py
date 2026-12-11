"""第 10 课的调度尝试、演练结果和按业务日核对修订的入口。"""

from alembic import op

revision = "105_scheduling"
down_revision = "104_sources_parsing"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE public.scheduling_history (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            run_id text NOT NULL, day date NOT NULL, step text NOT NULL,
            attempt integer NOT NULL CHECK (attempt >= 1),
            mode text NOT NULL, slot text NOT NULL,
            state text NOT NULL CHECK (state IN ('running','success','skipped','failed','alert')),
            message text NOT NULL DEFAULT '', result jsonb NOT NULL DEFAULT '{}',
            elapsed_ms bigint CHECK (elapsed_ms >= 0),
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE(run_id, step, attempt, state)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX scheduling_one_final_alert ON public.scheduling_history(run_id,step)
        WHERE state='alert'
    """)
    op.execute("""
        CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE OR TRUNCATE ON public.scheduling_history
        FOR EACH STATEMENT EXECUTE FUNCTION public.deny_history_change()
    """)
    op.execute("REVOKE ALL ON public.scheduling_history FROM PUBLIC, fw_app, ro_analyst")
    op.execute("GRANT SELECT ON public.scheduling_history TO fw_app, ro_analyst")
    op.execute("""
        GRANT INSERT(run_id, day, step, attempt, mode, slot, state, message, result, elapsed_ms)
        ON public.scheduling_history TO fw_app
    """)
    op.execute("""
        CREATE FUNCTION public.scheduling_event_digest(start_at timestamptz, end_at timestamptz)
        RETURNS TABLE(n bigint, digest text)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog SET timezone = 'UTC' AS $$
          SELECT count(*), encode(sha256(convert_to(coalesce(string_agg(
              encode(sha256(convert_to(jsonb_build_array(e, coalesce(d.dictionary_version, 'v0'))::text,
                                       'UTF8')),'hex'),'' ORDER BY e.id
          ),''),'UTF8')),'hex')
          FROM public.pit_buyback_events e JOIN public.raw_announcements a USING(announcement_id)
          LEFT JOIN public.buyback_event_dictionary d ON d.event_id=e.id
          WHERE a.announced_at >= start_at AND a.announced_at < end_at
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.scheduling_event_digest FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.scheduling_event_digest TO fw_app")

    add_extra_digests()


def add_extra_digests():
    op.execute("""
        CREATE FUNCTION public.scheduling_extra_digests(start_at timestamptz, end_at timestamptz)
        RETURNS TABLE(name text, n bigint, digest text)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog SET timezone = 'UTC' AS $$
            SELECT 'kb_document_chunks'::text, count(*), encode(sha256(convert_to(coalesce(
                string_agg(encode(sha256(convert_to(to_jsonb(c)::text,'UTF8')),'hex'),'' ORDER BY c.id),
                ''),'UTF8')),'hex')
            FROM public.kb_document_chunks c JOIN public.raw_announcements a USING(announcement_id)
            WHERE a.announced_at >= start_at AND a.announced_at < end_at
            UNION ALL
            SELECT 'prediction_settlements'::text, count(*), encode(sha256(convert_to(coalesce(
                string_agg(encode(sha256(convert_to(to_jsonb(s)::text,'UTF8')),'hex'),'' ORDER BY s.ledger_id),
                ''),'UTF8')),'hex')
            FROM public.prediction_settlements s
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.scheduling_extra_digests FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.scheduling_extra_digests TO fw_app")


def downgrade():
    op.execute("DROP FUNCTION public.scheduling_extra_digests(timestamptz,timestamptz)")
    op.execute("DROP FUNCTION public.scheduling_event_digest(timestamptz,timestamptz)")
    op.execute("DROP TABLE public.scheduling_history")
