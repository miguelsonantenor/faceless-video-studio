-- The Edit Spec version a render was made from. A render's spec_hash also covers the
-- output settings (Settings → Video) in force when it was made, so after a setting changes
-- it no longer equals the hash saved with that version; the version still links them.
ALTER TABLE renders ADD COLUMN spec_version INTEGER;
UPDATE renders SET spec_version = (
    SELECT MAX(e.version) FROM edit_specs e
    WHERE e.project_id = renders.project_id AND e.spec_hash = renders.spec_hash);
