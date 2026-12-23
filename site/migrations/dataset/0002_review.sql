-- A retry can finish an interrupted import. Only a complete import enters the queue.
CREATE TABLE review_imports (
  session TEXT PRIMARY KEY REFERENCES sessions(id),
  fingerprint TEXT NOT NULL,
  ready INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE review_tracks (
  session TEXT NOT NULL REFERENCES review_imports(session),
  track TEXT NOT NULL,
  speaker TEXT NOT NULL REFERENCES speakers(code),
  language TEXT NOT NULL CHECK (language IN ('en','es')),
  PRIMARY KEY (session, track)
);

CREATE TABLE review_tasks (
  session TEXT NOT NULL,
  segment TEXT NOT NULL,
  track TEXT NOT NULL,
  start REAL NOT NULL CHECK (start >= 0),
  end REAL NOT NULL CHECK (end > start),
  PRIMARY KEY (session, segment),
  FOREIGN KEY (session, track) REFERENCES review_tracks(session, track)
);

CREATE TABLE review_versions (
  session TEXT NOT NULL,
  segment TEXT NOT NULL,
  version INTEGER NOT NULL CHECK (version >= 1),
  reviewer TEXT CHECK (reviewer GLOB 'R[0-9][0-9][0-9][0-9]'),
  save_key TEXT,
  saved_at INTEGER NOT NULL DEFAULT (unixepoch()),
  transcript TEXT,
  translation TEXT,
  translation_stale INTEGER NOT NULL DEFAULT 0 CHECK (translation_stale IN (0,1)),
  no_speech INTEGER NOT NULL DEFAULT 0 CHECK (no_speech IN (0,1)),
  completed_at INTEGER,
  PRIMARY KEY (session, segment, version),
  UNIQUE (session, segment, reviewer, save_key),
  CHECK ((reviewer IS NOT NULL AND save_key IS NOT NULL) OR
         (reviewer IS NULL AND save_key IS NULL AND version=1 AND completed_at IS NULL)),
  FOREIGN KEY (session, segment) REFERENCES review_tasks(session, segment)
);

CREATE VIEW reviewable_sessions AS
SELECT s.id FROM sessions s JOIN review_imports i ON i.session=s.id
WHERE i.ready=1 AND NOT EXISTS (
  SELECT 1 FROM withdrawals WHERE code IN (s.speaker_a, s.speaker_b)
);

CREATE VIEW current_review_tasks AS
SELECT t.*, k.language, v.version, v.transcript, v.translation,
       v.translation_stale, v.no_speech, v.completed_at
FROM review_tasks t JOIN reviewable_sessions s ON s.id=t.session
JOIN review_tracks k ON k.session=t.session AND k.track=t.track
LEFT JOIN review_versions v ON v.session=t.session AND v.segment=t.segment AND v.version=(
  SELECT MAX(version) FROM review_versions WHERE session=t.session AND segment=t.segment
);
