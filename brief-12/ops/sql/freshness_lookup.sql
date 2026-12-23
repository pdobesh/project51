-- freshness_lookup: how many of the listed sources are stale, and the stalest one (PLAN.md D14).
-- Always one row, no NULLs: stale_count, source, last_landed_at, age_seconds; the last three are
-- empty strings when nothing is stale. A source that never landed has no row here and is not
-- counted. "Stale" is age_seconds > window in whole seconds, the diagnoser's own comparison.
SELECT
    count(*) AS stale_count,
    coalesce(max(CASE WHEN rn = 1 THEN source END), '') AS source,
    coalesce(max(CASE WHEN rn = 1
                      THEN replace(substr(CAST(last_landed_at AS VARCHAR), 1, 19), ' ', 'T') || 'Z'
                 END), '') AS last_landed_at,
    coalesce(max(CASE WHEN rn = 1 THEN CAST(age_seconds AS VARCHAR) END), '') AS age_seconds
FROM (
    SELECT source, last_landed_at, age_seconds,
           row_number() OVER (ORDER BY age_seconds DESC, source) AS rn
    FROM (
        SELECT source,
               max(landed_at) AS last_landed_at,
               date_diff('second', max(landed_at), ${now_lit}) AS age_seconds
        FROM ${batches_table}
        WHERE source IN (${source_list})
        GROUP BY source
    ) newest
    WHERE age_seconds > ${window_seconds}
) stale
