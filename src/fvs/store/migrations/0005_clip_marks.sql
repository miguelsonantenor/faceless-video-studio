-- Marks on a clip: a named moment (one time) or a named range (from, to). One recording
-- that holds several videos gets a range for each; a moment worth landing on, such as the
-- instant something happens, gets a name an Edit Spec can refer to.
CREATE TABLE clip_marks (
    clip_id     TEXT NOT NULL REFERENCES clips (id) ON DELETE CASCADE,
    name        TEXT NOT NULL COLLATE NOCASE,
    start_s     REAL NOT NULL,
    end_s       REAL,
    note        TEXT,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (clip_id, name)
);

-- The range of the clip a project is made from, when it does not use the whole clip.
ALTER TABLE project_clips ADD COLUMN mark TEXT;
