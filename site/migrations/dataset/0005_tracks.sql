-- One row per track a recorder stores for a session, keyed by speaker code: nothing here names
-- a person. An open upload names its multipart upload in R2. A completed one also holds what
-- ingest and payout (#13) need. Duration and upload state stay in the site.
CREATE TABLE IF NOT EXISTS tracks (
  session TEXT NOT NULL REFERENCES sessions(id),
  id TEXT NOT NULL CHECK (id GLOB 'T[0-9][0-9][0-9][0-9]'),
  speaker TEXT NOT NULL REFERENCES speakers(code),
  attempt TEXT NOT NULL,
  language TEXT NOT NULL CHECK (language IN ('en','es')),
  container TEXT NOT NULL,
  upload_id TEXT NOT NULL,
  duration REAL CHECK (duration > 0),
  offset REAL,
  completed_at INTEGER,
  receipt TEXT,
  PRIMARY KEY (session, id),
  UNIQUE (session, speaker),
  CHECK ((completed_at IS NULL) = (duration IS NULL AND offset IS NULL AND receipt IS NULL))
);

-- The parts stored so far, each where it continues the track. R2 needs every part's etag to
-- assemble the original, and the sizes say how much of the track is in storage.
CREATE TABLE IF NOT EXISTS track_parts (
  session TEXT NOT NULL,
  track TEXT NOT NULL,
  position INTEGER NOT NULL CHECK (position >= 0),
  size INTEGER NOT NULL CHECK (size > 0),
  etag TEXT NOT NULL,
  PRIMARY KEY (session, track, position),
  FOREIGN KEY (session, track) REFERENCES tracks(session, id) ON DELETE CASCADE
);
