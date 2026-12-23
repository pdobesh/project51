-- q901 (example): drills detected within the limit in the week 2026-12-14 to 2026-12-20.
SELECT COUNT(*)
FROM rl_serve.srv_drill_runs
WHERE run_date BETWEEN DATE '2026-12-14' AND DATE '2026-12-20'
  AND detection_within_limit
