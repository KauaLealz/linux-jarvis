-- Schema version 1 of jarvis.db.
-- The CREATE TABLE statements below are copied verbatim from the plan (plano.txt 2326-2363).
-- The FTS triggers after them keep memories_fts in sync (plan 2366: "Gatilhos do próprio SQLite").
-- schema_version is managed by memory/db.py. Never edit this file: add a migration in memory/migrations/.

CREATE TABLE turns (           -- um pedido, do começo ao fim
  id INTEGER PRIMARY KEY, started REAL NOT NULL, ended REAL,
  origin TEXT NOT NULL CHECK (origin IN ('voice','cli','offer','schedule')),
  request TEXT NOT NULL, answer TEXT, model TEXT, trips INTEGER DEFAULT 0,
  state TEXT NOT NULL CHECK (state IN ('running','done','cancelled','failed')));

CREATE TABLE actions (         -- cada ação, com a decisão e quem autorizou
  id INTEGER PRIMARY KEY, turn_id INTEGER REFERENCES turns(id) ON DELETE CASCADE,
  at REAL NOT NULL, tool TEXT NOT NULL, app TEXT, category TEXT NOT NULL,
  decision TEXT NOT NULL CHECK (decision IN ('auto','countdown','asked','refused','user_only')),
  decided_by TEXT NOT NULL, summary TEXT NOT NULL, undo TEXT, ok INTEGER);

CREATE TABLE memories (        -- índice dos arquivos de memória
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, about TEXT, body TEXT NOT NULL,
  keywords TEXT NOT NULL DEFAULT '', path TEXT NOT NULL, source TEXT NOT NULL,
  created REAL NOT NULL, updated REAL NOT NULL, uses INTEGER DEFAULT 0, last_used REAL);
CREATE VIRTUAL TABLE memories_fts USING fts5(
  about, body, keywords, content='memories', content_rowid='rowid',
  tokenize="unicode61 remove_diacritics 2");

CREATE TABLE offers (          -- sugestões do olhar proativo
  id INTEGER PRIMARY KEY, at REAL NOT NULL, kind TEXT NOT NULL, app TEXT,
  text TEXT NOT NULL, reply TEXT CHECK (reply IN ('yes','not_now','never','ignored')));

CREATE TABLE captures (        -- chamadas e áudios transcritos
  id INTEGER PRIMARY KEY, app TEXT NOT NULL, title TEXT,
  started REAL NOT NULL, ended REAL, saved_to TEXT);
CREATE TABLE capture_lines (
  capture_id INTEGER NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
  at REAL NOT NULL, speaker TEXT, text TEXT NOT NULL);

CREATE TABLE recipe_runs (
  id INTEGER PRIMARY KEY, recipe TEXT NOT NULL, at REAL NOT NULL,
  ok INTEGER NOT NULL, ms INTEGER, trips INTEGER);

-- Added by the foundation (K02): keep the external-content FTS index in sync.
CREATE TRIGGER memories_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, about, body, keywords)
  VALUES (new.rowid, new.about, new.body, new.keywords);
END;

CREATE TRIGGER memories_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, about, body, keywords)
  VALUES ('delete', old.rowid, old.about, old.body, old.keywords);
END;

CREATE TRIGGER memories_au AFTER UPDATE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, about, body, keywords)
  VALUES ('delete', old.rowid, old.about, old.body, old.keywords);
  INSERT INTO memories_fts(rowid, about, body, keywords)
  VALUES (new.rowid, new.about, new.body, new.keywords);
END;
