-- Payout records (#13). They are private: no export route and no release reads them, and they
-- name contributors by code only. site/README.md, "Payouts", documents the units.
-- The migration only adds tables. site/rollback/0009_payout.down.sql removes them.

-- The length ingest measured in a stored original. tracks.duration is only the recorder's claim,
-- so a track without a row here is not payable.
CREATE TABLE IF NOT EXISTS track_measurements (
  session TEXT NOT NULL,
  track TEXT NOT NULL,
  seconds REAL NOT NULL CHECK (seconds > 0),
  PRIMARY KEY (session, track),
  FOREIGN KEY (session, track) REFERENCES tracks(session, id)
);

-- A rate applies to work finished on or after its date (UTC), until a later one for that type.
-- The amount is in millionths of the operator's currency, per minute of recording or per segment.
CREATE TABLE IF NOT EXISTS pay_rates (
  task_type TEXT NOT NULL CHECK (task_type IN ('recording','transcription','translation','no_speech','second_pass')),
  effective_from TEXT NOT NULL CHECK (effective_from GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  micros INTEGER NOT NULL CHECK (micros >= 0),
  PRIMARY KEY (task_type, effective_from)
);

-- The operator's decisions. Work without one is undecided and not payable.
CREATE TABLE IF NOT EXISTS work_decisions (
  task_type TEXT NOT NULL,
  session TEXT NOT NULL,
  item TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('accepted','rejected')),
  decided_at INTEGER NOT NULL DEFAULT (unixepoch()),
  PRIMARY KEY (task_type, session, item)
);
