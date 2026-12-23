SELECT '${event_type}' AS event_type, '${field}' AS column_name,
           approx_percentile(TRY_CAST(json_extract_scalar(payload, '$.${field}') AS DOUBLE), 0.5) AS bmed,
           count(*) AS row_count
    FROM batch WHERE event_type = '${event_type}'