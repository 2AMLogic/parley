-- Payout records (#13). They are private: no export route and no release reads them, and they
-- name contributors by code only. site/README.md, "Payouts", documents the units.

-- The length ingest measured in a stored original. tracks.duration is only the recorder's claim,
-- so a track without a row here is not payable.
CREATE TABLE track_measurements (
  session TEXT NOT NULL,
  track TEXT NOT NULL,
  seconds REAL NOT NULL CHECK (seconds > 0),
  PRIMARY KEY (session, track),
  FOREIGN KEY (session, track) REFERENCES tracks(session, id)
);

-- A rate applies to work finished on or after its date (UTC), until a later one for that type.
-- The amount is in millionths of the operator's currency, per minute of recording or per segment.
CREATE TABLE pay_rates (
  task_type TEXT NOT NULL CHECK (task_type IN ('recording','transcription','translation','no_speech','second_pass')),
  effective_from TEXT NOT NULL CHECK (effective_from GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  micros INTEGER NOT NULL CHECK (micros >= 0),
  PRIMARY KEY (task_type, effective_from)
);

-- The operator's decisions. Work without one is undecided and not payable.
CREATE TABLE work_decisions (
  task_type TEXT NOT NULL,
  session TEXT NOT NULL,
  item TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('accepted','rejected')),
  decided_at INTEGER NOT NULL DEFAULT (unixepoch()),
  PRIMARY KEY (task_type, session, item)
);

-- One row per piece of work, derived from what the recorder and the review workspace saved, so
-- that a retry adds nothing. The item is a track id for a recording and a segment id otherwise.
-- The quantity is measured seconds for a recording (null until measured) and one segment otherwise.
CREATE VIEW payout_work AS
SELECT w.task_type, w.session, w.item, w.contributor, w.quantity,
       date(w.completed_at, 'unixepoch') AS day, COALESCE(d.status, 'undecided') AS status
FROM (
  SELECT 'recording' AS task_type, t.session, t.id AS item, t.speaker AS contributor,
         m.seconds AS quantity, t.completed_at
  FROM tracks t LEFT JOIN track_measurements m ON m.session=t.session AND m.track=t.id
  WHERE t.completed_at IS NOT NULL
  UNION ALL
  SELECT type, session, segment, reviewer, 1, completed_at FROM review_work
) w
LEFT JOIN work_decisions d ON d.task_type=w.task_type AND d.session=w.session AND d.item=w.item;
