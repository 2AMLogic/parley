ALTER TABLE accounts ADD COLUMN prolific_pid TEXT CHECK (prolific_pid IS NULL OR email IS NULL);
CREATE UNIQUE INDEX accounts_prolific_pid ON accounts(prolific_pid);

CREATE TABLE logins_replaced (
  session_hash TEXT PRIMARY KEY,
  email TEXT,
  prolific_pid TEXT,
  expires_at INTEGER NOT NULL,
  CHECK ((email IS NULL) <> (prolific_pid IS NULL))
);
INSERT INTO logins_replaced(session_hash, email, expires_at)
SELECT session_hash, email, expires_at FROM logins;
DROP TABLE logins;
ALTER TABLE logins_replaced RENAME TO logins;
CREATE INDEX logins_email ON logins(email);
CREATE INDEX logins_prolific_pid ON logins(prolific_pid);

CREATE TABLE entries (
  session_id TEXT PRIMARY KEY,
  session_hash TEXT NOT NULL UNIQUE,
  entered_at INTEGER NOT NULL DEFAULT (unixepoch())
);

CREATE VIEW login_accounts AS
SELECT l.session_hash, l.expires_at, a.id AS account_id, a.speaker_number
FROM logins l JOIN accounts a
  ON (l.email IS NOT NULL AND a.email = l.email)
  OR (l.prolific_pid IS NOT NULL AND a.prolific_pid = l.prolific_pid);
