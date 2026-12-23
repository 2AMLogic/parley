-- One row per track a recorder stores for a session, keyed by speaker code: nothing here names
-- a person. A row names its multipart upload in R2 and the object that upload makes, which no
-- other upload shares. A completed one also holds what ingest and payout (#13) need. Duration
-- and upload state stay in the site.
CREATE TABLE IF NOT EXISTS tracks (
  session TEXT NOT NULL REFERENCES sessions(id),
  id TEXT NOT NULL CHECK (id GLOB 'T[0-9][0-9][0-9][0-9]'),
  speaker TEXT NOT NULL REFERENCES speakers(code),
  attempt TEXT NOT NULL,
  language TEXT NOT NULL CHECK (language IN ('en','es')),
  container TEXT NOT NULL,
  upload_id TEXT NOT NULL UNIQUE,
  object_key TEXT NOT NULL UNIQUE,
  duration REAL CHECK (duration > 0),
  offset REAL,
  completed_at INTEGER,
  receipt TEXT,
  PRIMARY KEY (session, id),
  UNIQUE (session, speaker),
  CHECK ((completed_at IS NULL) = (duration IS NULL AND offset IS NULL AND receipt IS NULL))
);

-- The parts an upload has stored so far, each where it continues the track. R2 needs every
-- part's etag to assemble the original, and the sizes say how much of the track is in storage.
CREATE TABLE IF NOT EXISTS track_parts (
  upload_id TEXT NOT NULL REFERENCES tracks(upload_id) ON DELETE CASCADE,
  position INTEGER NOT NULL CHECK (position >= 0),
  size INTEGER NOT NULL CHECK (size > 0),
  etag TEXT NOT NULL,
  PRIMARY KEY (upload_id, position)
);
