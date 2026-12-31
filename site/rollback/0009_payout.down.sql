-- Undoes migrations/dataset/0009_payout.sql. It deletes the stored rates, decisions and measured
-- durations, so read site/README.md, "Undo the payout migration", before running it.
-- It is not in migrations/, where Wrangler would apply it as a forward migration.
DROP TABLE IF EXISTS track_measurements;
DROP TABLE IF EXISTS pay_rates;
DROP TABLE IF EXISTS work_decisions;

DELETE FROM d1_migrations WHERE name = '0009_payout.sql';
