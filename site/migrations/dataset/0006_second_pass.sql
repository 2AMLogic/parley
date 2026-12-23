-- Every version records the pass it belongs to and the active seconds claimed for it.
-- Versions saved before this migration belong to the first pass and carry no time.
ALTER TABLE review_versions ADD COLUMN pass INTEGER NOT NULL DEFAULT 1 CHECK (pass IN (1,2));
ALTER TABLE review_versions ADD COLUMN active_seconds INTEGER NOT NULL DEFAULT 0 CHECK (active_seconds BETWEEN 0 AND 3600);

-- Each segment keeps one fixed number between 0 and 1, so a retry selects the same segments
-- and a higher second-pass rate adds segments whose first pass finished earlier.
DROP VIEW current_review_tasks;
CREATE VIEW current_review_tasks AS
SELECT t.*, k.language, a.version, a.pass, a.transcript, a.translation,
       a.translation_stale, a.no_speech, a.completed_at,
       b.completed_at AS first_completed_at, c.completed_at AS second_completed_at,
       EXISTS (SELECT 1 FROM speakers p WHERE p.code=k.speaker AND p.split='test') AS test,
       CAST((CAST(substr(t.session,3) AS INTEGER)*10000 + CAST(substr(t.segment,3) AS INTEGER))
            * 2654435761 % 4294967296 AS REAL) / 4294967296 AS sample
FROM review_tasks t JOIN reviewable_sessions s ON s.id=t.session
JOIN review_tracks k ON k.session=t.session AND k.track=t.track
LEFT JOIN review_versions a ON a.session=t.session AND a.segment=t.segment AND a.version=(
  SELECT MAX(version) FROM review_versions WHERE session=t.session AND segment=t.segment)
LEFT JOIN review_versions b ON b.session=t.session AND b.segment=t.segment AND b.pass=1 AND b.version=(
  SELECT MAX(version) FROM review_versions WHERE session=t.session AND segment=t.segment AND pass=1)
LEFT JOIN review_versions c ON c.session=t.session AND c.segment=t.segment AND c.pass=2 AND c.version=(
  SELECT MAX(version) FROM review_versions WHERE session=t.session AND segment=t.segment AND pass=2);

-- One row per piece of work, from the first version of a pass that was marked done.
-- A text is counted in its own language. It reads the saved versions, so it does not
-- change when a speaker withdraws.
CREATE VIEW review_work AS
SELECT v.session, v.segment, k.language, 'no_speech' AS type, v.reviewer, v.completed_at
FROM review_versions v
JOIN review_tasks t ON t.session=v.session AND t.segment=v.segment
JOIN review_tracks k ON k.session=t.session AND k.track=t.track
WHERE v.pass=1 AND v.no_speech=1 AND v.completed_at IS NOT NULL
AND v.version=(SELECT MIN(version) FROM review_versions w WHERE w.session=v.session AND w.segment=v.segment
  AND w.pass=1 AND w.completed_at IS NOT NULL)
UNION ALL
SELECT v.session, v.segment, k.language, 'transcription', COALESCE(
  (SELECT substr(j.value, 7) FROM json_each(v.transcript, '$.provenance') j
   WHERE j.value LIKE 'human:%' ORDER BY j.key DESC LIMIT 1), v.reviewer), v.completed_at
FROM review_versions v
JOIN review_tasks t ON t.session=v.session AND t.segment=v.segment
JOIN review_tracks k ON k.session=t.session AND k.track=t.track
WHERE v.pass=1 AND v.no_speech=0 AND v.completed_at IS NOT NULL AND v.transcript IS NOT NULL
AND v.version=(SELECT MIN(version) FROM review_versions w WHERE w.session=v.session AND w.segment=v.segment
  AND w.pass=1 AND w.completed_at IS NOT NULL)
UNION ALL
SELECT v.session, v.segment, CASE k.language WHEN 'en' THEN 'es' ELSE 'en' END, 'translation', COALESCE(
  (SELECT substr(j.value, 7) FROM json_each(v.translation, '$.provenance') j
   WHERE j.value LIKE 'human:%' ORDER BY j.key DESC LIMIT 1), v.reviewer), v.completed_at
FROM review_versions v
JOIN review_tasks t ON t.session=v.session AND t.segment=v.segment
JOIN review_tracks k ON k.session=t.session AND k.track=t.track
WHERE v.pass=1 AND v.no_speech=0 AND v.completed_at IS NOT NULL AND v.translation IS NOT NULL
AND v.version=(SELECT MIN(version) FROM review_versions w WHERE w.session=v.session AND w.segment=v.segment
  AND w.pass=1 AND w.completed_at IS NOT NULL)
UNION ALL
SELECT v.session, v.segment, k.language, 'second_pass', v.reviewer, v.completed_at
FROM review_versions v
JOIN review_tasks t ON t.session=v.session AND t.segment=v.segment
JOIN review_tracks k ON k.session=t.session AND k.track=t.track
WHERE v.pass=2 AND v.completed_at IS NOT NULL
AND v.version=(SELECT MIN(version) FROM review_versions w WHERE w.session=v.session AND w.segment=v.segment
  AND w.pass=2 AND w.completed_at IS NOT NULL);

-- The texts the agreement report compares: the last first-pass version with the first second-pass
-- version marked done. A session with a withdrawn speaker is left out.
CREATE VIEW second_pass_pairs AS
SELECT s.session, s.segment, k.language, f.reviewer AS first_reviewer, s.reviewer AS second_reviewer,
       f.no_speech AS first_no_speech, f.transcript AS first_transcript, f.translation AS first_translation,
       s.no_speech AS second_no_speech, s.transcript AS second_transcript, s.translation AS second_translation
FROM review_versions s
JOIN reviewable_sessions r ON r.id=s.session
JOIN review_tasks t ON t.session=s.session AND t.segment=s.segment
JOIN review_tracks k ON k.session=t.session AND k.track=t.track
JOIN review_versions f ON f.session=s.session AND f.segment=s.segment AND f.pass=1
  AND f.version=(SELECT MAX(version) FROM review_versions WHERE session=s.session AND segment=s.segment AND pass=1)
WHERE s.pass=2 AND s.completed_at IS NOT NULL
AND s.version=(SELECT MIN(version) FROM review_versions w WHERE w.session=s.session AND w.segment=s.segment
  AND w.pass=2 AND w.completed_at IS NOT NULL);
