-- When a set's study was last redone from scratch (fvs_inspiration redo). A guideline saved
-- before it was written from the old study, so Claude is told to write a new one.
ALTER TABLE inspiration_sets ADD COLUMN study_redone_at TEXT;
