-- A room is one paired recording session. The operator fills its card once when pairing the
-- two speakers, and each browser is later shown only its own role's half of that fill.
CREATE TABLE rooms (
  session TEXT PRIMARY KEY REFERENCES sessions(id),
  card TEXT NOT NULL,
  card_version INTEGER NOT NULL CHECK (card_version >= 1),
  card_fill TEXT NOT NULL,
  half_a TEXT NOT NULL,
  half_b TEXT NOT NULL
);
