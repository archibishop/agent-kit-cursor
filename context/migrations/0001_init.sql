CREATE TABLE IF NOT EXISTS files (
    path       TEXT PRIMARY KEY,
    lang       TEXT NOT NULL,
    summary    TEXT NOT NULL,
    signatures TEXT NOT NULL,
    size       INTEGER NOT NULL,
    mtime_ns   INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_files_lang ON files(lang);
