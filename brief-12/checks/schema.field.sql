SELECT '${event_type}' AS event_type, '${field}' AS column_name, 'missing_rows' AS metric_name,
           count_if(json_extract(payload, '$.${field}') IS NULL) AS failing_rows,
           count(*) AS row_count
    FROM batch WHERE event_type = '${event_type}'
    UNION ALL
    SELECT '${event_type}', '${field}', 'retyped_rows',
           CASE WHEN ${is_numeric}
                THEN count_if(json_extract_scalar(payload, '$.${field}') IS NOT NULL
                              AND TRY_CAST(json_extract_scalar(payload, '$.${field}') AS DOUBLE) IS NULL)
                ELSE 0 END,
           count(*)
    FROM batch WHERE event_type = '${event_type}'