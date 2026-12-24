select '2026-12-21-first' as run_label, 'aa' as config_hash, 'B' as config, 'dev' as task_split, 20 as tasks, 12 as tasks_correct_majority,
       9 as tasks_correct_all, cast(0.0123 as decimal(18, 9)) as cost_usd, false as synthetic
union all select '2026-12-21-first', 'aa', 'B', 'all', 20, 12, 9, 0.0123, false
