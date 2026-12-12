-- One snapshot of a fresh stack. Keep retries and nullable timestamps in raw evidence.
WITH commands_raw AS (
    SELECT command_id::text AS id, device_id, status,
           (extract(epoch FROM created_at)*1000000)::bigint AS created_us,
           (extract(epoch FROM updated_at)*1000000)::bigint AS updated_us
    FROM commands
), attempts_raw AS (
    SELECT command_id::text AS id, attempt,
           (extract(epoch FROM routed_at)*1000000)::bigint AS routed_us,
           (extract(epoch FROM attempt_deadline)*1000000)::bigint AS deadline_us
    FROM command_attempts
), outbox_raw AS (
    SELECT aggregate_id AS id, business_key, kind, payload->>'status' AS status,
           (extract(epoch FROM created_at)*1000000)::bigint AS created_us,
           (extract(epoch FROM published_at)*1000000)::bigint AS published_us
    FROM outbox WHERE kind IN ('command.created','command.delivery','command.status')
)
SELECT json_build_object('table',table_name,'row',row_data)::text
FROM (
    SELECT 'commands' AS table_name, id, '' AS sort_key, row_to_json(c) AS row_data FROM commands_raw c
    UNION ALL SELECT 'command_attempts',id,attempt::text,row_to_json(a) FROM attempts_raw a
    UNION ALL SELECT 'outbox',id,business_key,row_to_json(o) FROM outbox_raw o
) observations ORDER BY id,table_name,sort_key
