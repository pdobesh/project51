-- lookup_sha: is this object's SHA-256 already registered (PLAN.md D2, D27)?
-- known: other batches with these bytes whose latest status is not error, so this object is a
-- duplicate. A batch that ended in error was never judged, so its bytes may come again under a new key.
-- own: this very batch, so EventBridge delivered the same event again. Only "0" in both continues.
SELECT
    count(CASE WHEN batch_id <> '${batch_id}' AND status IS DISTINCT FROM 'error' THEN 1 END) AS known,
    count(CASE WHEN batch_id = '${batch_id}' THEN 1 END) AS own
FROM ${status_view}
WHERE object_sha256 = '${object_sha256}'
