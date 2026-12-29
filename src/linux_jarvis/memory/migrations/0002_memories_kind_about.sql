-- The profile, app notes and app names are read by kind on every request (memory request 14).
-- IF NOT EXISTS: memory/index.py created the same index before this migration existed.
CREATE INDEX IF NOT EXISTS memories_kind_about ON memories (kind, about COLLATE NOCASE);
