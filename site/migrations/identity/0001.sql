CREATE TABLE magic_links (
  email TEXT PRIMARY KEY,
  token_hash TEXT NOT NULL UNIQUE,
  intent_hash TEXT NOT NULL,
  sent_at INTEGER NOT NULL
);

CREATE TABLE logins (
  session_hash TEXT PRIMARY KEY,
  email TEXT NOT NULL,
  expires_at INTEGER NOT NULL
);
CREATE INDEX logins_email ON logins(email);

-- Only the identity database can map a verified email to an assigned code.
CREATE TABLE accounts (
  speaker_number INTEGER PRIMARY KEY AUTOINCREMENT CHECK (speaker_number BETWEEN 1 AND 9999),
  id TEXT NOT NULL UNIQUE,
  email TEXT UNIQUE
);

CREATE TABLE acceptances (
  account_id TEXT NOT NULL REFERENCES accounts(id),
  version TEXT NOT NULL,
  accepted_at INTEGER NOT NULL DEFAULT (unixepoch()),
  PRIMARY KEY (account_id, version)
);
