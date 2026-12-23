-- q903 (example), reading b: drill runs in the 30 days 2026-11-21 to 2026-12-20.
SELECT COUNT(*)
FROM rl_serve.srv_drill_runs
WHERE run_date BETWEEN DATE '2026-11-21' AND DATE '2026-12-20'
