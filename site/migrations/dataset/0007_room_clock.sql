-- The start of the session clock, in server milliseconds. Both recorders count their offsets
-- from it. It is set when a participant first opens the room, so it precedes both recordings.
ALTER TABLE rooms ADD COLUMN clock_zero INTEGER;
