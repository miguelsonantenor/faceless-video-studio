-- The written guideline of an inspiration set (INS-4): what Claude learnt from studying the
-- set's videos and what the creator asked for, kept so every later conversation reads it
-- here. Each set's guideline has a number the creator can say ("follow guideline 2") and a
-- new version at every save. Keyed by the set's name, not its row, so a guideline outlives
-- its folder being moved away and brought back.
CREATE TABLE inspiration_guidelines (
    set_name    TEXT NOT NULL,
    version     INTEGER NOT NULL,
    number      INTEGER NOT NULL,
    text        TEXT NOT NULL,
    author      TEXT NOT NULL CHECK (author IN ('claude', 'creator')),
    created_at  TEXT NOT NULL,
    PRIMARY KEY (set_name, version)
);

-- The inspiration set whose guideline a project follows, when one was named for it.
ALTER TABLE projects ADD COLUMN guideline TEXT;
