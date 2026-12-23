CREATE TABLE speakers (
  code TEXT PRIMARY KEY CHECK (code GLOB 'S[0-9][0-9][0-9][0-9]'),
  first_language TEXT NOT NULL,
  region TEXT NOT NULL,
  age_band TEXT NOT NULL CHECK (age_band IN ('under-18','18-24','25-34','35-44','45-54','55-64','65-plus')),
  split TEXT NOT NULL DEFAULT 'train' CHECK (split IN ('train','dev','test')),
  release_enabled INTEGER NOT NULL DEFAULT 0 CHECK (release_enabled IN (0,1))
);

-- The recorder registers both participants. Release assembly consumes these references.
CREATE TABLE sessions (
  id TEXT PRIMARY KEY CHECK (id GLOB 'SE[0-9][0-9][0-9][0-9]'),
  speaker_a TEXT NOT NULL REFERENCES speakers(code),
  speaker_b TEXT NOT NULL REFERENCES speakers(code),
  CHECK (speaker_a <> speaker_b)
);

-- Keep this exclusion after cleanup so a speaker code can never be released again.
CREATE TABLE withdrawals (
  code TEXT PRIMARY KEY,
  requested_at INTEGER NOT NULL DEFAULT (unixepoch()),
  attempted_at INTEGER,
  completed_at INTEGER
);

CREATE VIEW exportable_speakers AS
SELECT code, first_language, region, age_band, split FROM speakers
WHERE release_enabled = 1 AND age_band <> 'under-18'
AND NOT EXISTS (SELECT 1 FROM withdrawals WHERE withdrawals.code = speakers.code);
