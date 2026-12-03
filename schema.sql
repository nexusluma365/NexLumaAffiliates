-- Nexus Luma Affiliate Partner Hub — database schema (SQLite)
-- server.py runs this file on every start; every statement is idempotent.

PRAGMA foreign_keys = ON;

-- Admin users and roles: owner (everything, incl. team) > admin (products, emails) > reviewer (applications)
CREATE TABLE IF NOT EXISTS users (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  email          TEXT NOT NULL UNIQUE COLLATE NOCASE,
  name           TEXT NOT NULL DEFAULT '',
  role           TEXT NOT NULL CHECK (role IN ('owner', 'admin', 'reviewer')),
  password_hash  TEXT NOT NULL,
  active         INTEGER NOT NULL DEFAULT 1,
  created_at     TEXT NOT NULL,
  last_login_at  TEXT
);

-- Server-side sessions; only a SHA-256 hash of the cookie token is stored.
CREATE TABLE IF NOT EXISTS sessions (
  token_hash  TEXT PRIMARY KEY,
  user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at  TEXT NOT NULL,
  expires_at  TEXT NOT NULL
);

-- Products. `id` is a stable, never-changing key (e.g. prd_3f9a1c2b7d10), so renaming is safe.
CREATE TABLE IF NOT EXISTS products (
  id                   TEXT PRIMARY KEY,
  name                 TEXT NOT NULL,
  brand                TEXT NOT NULL DEFAULT '',
  category             TEXT NOT NULL,
  price_cents          INTEGER NOT NULL CHECK (price_cents > 0),
  commission_bps       INTEGER NOT NULL CHECK (commission_bps > 0 AND commission_bps <= 9000), -- 5000 = 50%
  commission_verified  INTEGER NOT NULL DEFAULT 0,  -- 0 = shown publicly as "Proposed"
  summary              TEXT NOT NULL DEFAULT '',
  details              TEXT NOT NULL DEFAULT '',
  image_path           TEXT NOT NULL DEFAULT '',
  learn_more_url       TEXT NOT NULL DEFAULT '',
  onboarding_url       TEXT NOT NULL DEFAULT '',     -- private: only sent to approved partners
  affiliate_platform   TEXT NOT NULL DEFAULT 'ClickBank',
  active               INTEGER NOT NULL DEFAULT 1,
  sort_order           INTEGER NOT NULL DEFAULT 100,
  created_at           TEXT NOT NULL,
  updated_at           TEXT NOT NULL
);

-- Applications keep a snapshot of the product terms at the moment of applying.
CREATE TABLE IF NOT EXISTS applications (
  id                       INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at               TEXT NOT NULL,
  updated_at               TEXT NOT NULL,
  full_name                TEXT NOT NULL,
  email                    TEXT NOT NULL COLLATE NOCASE,
  profile_url              TEXT NOT NULL DEFAULT '',
  product_id               TEXT NOT NULL REFERENCES products(id),
  product_name_snapshot    TEXT NOT NULL,
  price_cents_snapshot     INTEGER NOT NULL,
  commission_bps_snapshot  INTEGER NOT NULL,
  consent_at               TEXT NOT NULL,
  status                   TEXT NOT NULL DEFAULT 'new'
                           CHECK (status IN ('new','under_review','approved','rejected','onboarding','active')),
  admin_notes              TEXT NOT NULL DEFAULT '',
  onboarding_sent_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_applications_status  ON applications(status);
CREATE INDEX IF NOT EXISTS idx_applications_product ON applications(product_id);
CREATE INDEX IF NOT EXISTS idx_applications_email   ON applications(email);

-- Audit trail of status changes (who, when, from, to).
CREATE TABLE IF NOT EXISTS application_events (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  application_id  INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  at              TEXT NOT NULL,
  actor_user_id   INTEGER REFERENCES users(id),
  from_status     TEXT,
  to_status       TEXT NOT NULL,
  note            TEXT NOT NULL DEFAULT ''
);

-- Every email attempt, including ones skipped because SMTP isn't configured.
CREATE TABLE IF NOT EXISTS email_log (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  at              TEXT NOT NULL,
  kind            TEXT NOT NULL CHECK (kind IN ('new_application_notice', 'onboarding')),
  to_addr         TEXT NOT NULL,
  application_id  INTEGER REFERENCES applications(id) ON DELETE SET NULL,
  status          TEXT NOT NULL CHECK (status IN ('sent', 'failed', 'not_configured')),
  detail          TEXT NOT NULL DEFAULT ''
);

-- Every attempt to copy an application (or a status change) to the Google Sheet.
CREATE TABLE IF NOT EXISTS sheet_sync_log (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  at              TEXT NOT NULL,
  action          TEXT NOT NULL CHECK (action IN ('new_application', 'status_update')),
  application_id  INTEGER REFERENCES applications(id) ON DELETE SET NULL,
  status          TEXT NOT NULL CHECK (status IN ('synced', 'failed', 'not_configured')),
  detail          TEXT NOT NULL DEFAULT ''
);
