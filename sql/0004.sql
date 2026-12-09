-- sql/0004.sql
-- Each stashed message records the envelope sender (used as MAIL FROM when
-- it is released) and the header From address. A NULL envelope_from means
-- the sender column, which is how rows stashed before this were released.
ALTER TABLE stash ADD COLUMN IF NOT EXISTS envelope_from TEXT;
ALTER TABLE stash ADD COLUMN IF NOT EXISTS header_from TEXT;
ALTER TABLE stash_static ADD COLUMN IF NOT EXISTS envelope_from TEXT;
ALTER TABLE stash_static ADD COLUMN IF NOT EXISTS header_from TEXT;

UPDATE config SET value = '4' WHERE name = 'schema';
