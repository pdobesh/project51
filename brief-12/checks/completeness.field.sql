SELECT '${event_type}' AS event_type, '${field}' AS column_name,
           count_if(json_extract_scalar(payload, '$.${field}') IS NULL
                    OR json_extract_scalar(payload, '$.${field}') = '') AS failing_rows,
           count(*) AS row_count,
           CAST(${null_rate_limit} AS DOUBLE) AS limit_value
    FROM batch WHERE event_type = '${event_type}'