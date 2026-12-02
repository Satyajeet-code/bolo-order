-- 0007: three tables from 0006 are not needed.
--  * turn_metrics   : per-turn latency is stored in audit_log (kind 'turn', latency_ms, data.source).
--  * eval_runs / eval_results : the noise evaluation writes JSON/CSV and a Markdown report into backend/eval/results/.
-- IF EXISTS keeps this safe on databases that never had them.

DROP TABLE IF EXISTS eval_results;
DROP TABLE IF EXISTS eval_runs;
DROP TABLE IF EXISTS turn_metrics;
