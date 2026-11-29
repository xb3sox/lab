"""CreatorOS Lite schema -- idempotent DDL plus the single-workspace seed.

Run once at startup, after main.py's own tables exist (content_version references brand, and
deletion_request references asset)::

    from creator_schema import ensure_creator_schema, seed_workspace

    with db() as c, c.cursor() as cur:      # db() is main.py's psycopg.connect(DATABASE_URL)
        ensure_creator_schema(cur)          # no commit here: the caller owns the transaction
        c.commit()
    with db() as c:
        seed_workspace(c)                   # commits the insert itself

Rules this module keeps:
  * idempotent only: CREATE TABLE IF NOT EXISTS, CREATE INDEX IF NOT EXISTS,
    ALTER TABLE ... ADD COLUMN IF NOT EXISTS. Nothing is dropped or truncated.
  * one statement per STATEMENTS entry, no semicolons inside a body -- safe to split on ';'
    and free of DO $$ blocks.
  * UUID primary keys via gen_random_uuid(), timestamptz defaults now(), money as INTEGER
    minor units, workspace_id on every tenant-owned table (workspace itself is the root and is
    keyed by its own uuid id, so it has no workspace_id column).
  * no RLS yet: workspace_id is stored and indexed, enforcement comes later.
"""
from db import WS

WORKSPACE_NAME = "CreatorOS Lite"
WORKSPACE_TIMEZONE = "Asia/Riyadh"
WORKSPACE_CURRENCY = "USD"

# Every element is exactly one SQL statement (no semicolons, no DO blocks).
# Order matters only for foreign keys: workspace first, then content_version, approval,
# publication, jobs, usage_entry (references jobs), the publication consumers, then outbox and
# deletion_request; the legacy `asset` columns are added last.
STATEMENTS: tuple[str, ...] = (
    # -- tenant root ----------------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS workspace (
        id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        name       text NOT NULL,
        timezone   text NOT NULL DEFAULT 'Asia/Riyadh',
        currency   text NOT NULL DEFAULT 'USD',
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "ALTER TABLE workspace ADD COLUMN IF NOT EXISTS automation_paused boolean NOT NULL DEFAULT false",
    # -- content: one row per version of a post the pipeline moves ------------------
    """
    CREATE TABLE IF NOT EXISTS content_version (
        id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        workspace_id   uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
        brand_id       integer REFERENCES brand(id) ON DELETE SET NULL,
        title          text NOT NULL DEFAULT '',
        script         text NOT NULL DEFAULT '',
        status         text NOT NULL DEFAULT 'ideation' CONSTRAINT content_version_status_chk CHECK (status IN ('ideation','producing','review','approved','scheduled','published','archived')),
        version        integer NOT NULL DEFAULT 1,
        channel        text NOT NULL DEFAULT '',
        asset_ids      integer[] NOT NULL DEFAULT '{}'::integer[],
        prompt_sha256  text,
        content_sha256 text,
        meta           jsonb NOT NULL DEFAULT '{}'::jsonb,
        created_by     text NOT NULL DEFAULT '',
        created_at     timestamptz NOT NULL DEFAULT now(),
        updated_at     timestamptz NOT NULL DEFAULT now()
    )
    """,
    # -- human approval bound to one exact snapshot --------------------------------
    """
    CREATE TABLE IF NOT EXISTS approval (
        id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        workspace_id       uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
        content_version_id uuid NOT NULL REFERENCES content_version(id) ON DELETE CASCADE,
        status             text NOT NULL DEFAULT 'pending' CONSTRAINT approval_status_chk CHECK (status IN ('pending','approved','rejected','expired','revoked')),
        snapshot_sha256    text NOT NULL,
        requested_by       text NOT NULL DEFAULT '',
        decided_by         text,
        note               text NOT NULL DEFAULT '',
        expires_at         timestamptz,
        approved_at        timestamptz,
        created_at         timestamptz NOT NULL DEFAULT now(),
        updated_at         timestamptz NOT NULL DEFAULT now()
    )
    """,
    # -- publication: outbound post state machine ----------------------------------
    """
    CREATE TABLE IF NOT EXISTS publication (
        id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        workspace_id       uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
        content_version_id uuid NOT NULL REFERENCES content_version(id) ON DELETE CASCADE,
        approval_id        uuid REFERENCES approval(id) ON DELETE SET NULL,
        channel            text NOT NULL DEFAULT '',
        state              text NOT NULL DEFAULT 'scheduled' CONSTRAINT publication_state_chk CHECK (state IN ('scheduled','dispatching','processing','confirmed','failed','unknown')),
        due_at             timestamptz,
        provider_id        text,
        external_url       text,
        snapshot_sha256    text,
        attempts           integer NOT NULL DEFAULT 0,
        last_error         text,
        confirmed_at       timestamptz,
        created_at         timestamptz NOT NULL DEFAULT now(),
        updated_at         timestamptz NOT NULL DEFAULT now()
    )
    """,
    "ALTER TABLE publication ADD COLUMN IF NOT EXISTS owner_retry_safe boolean NOT NULL DEFAULT false",
    "ALTER TABLE publication ADD COLUMN IF NOT EXISTS owner_retry_used boolean NOT NULL DEFAULT false",
    "ALTER TABLE publication ADD COLUMN IF NOT EXISTS issue_dismissed boolean NOT NULL DEFAULT false",
    # -- jobs: Postgres-backed queue (claimed FOR UPDATE SKIP LOCKED by jobs.py) ----
    """
    CREATE TABLE IF NOT EXISTS jobs (
        id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        workspace_id uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
        kind         text NOT NULL,
        payload      jsonb NOT NULL DEFAULT '{}'::jsonb,
        status       text NOT NULL DEFAULT 'queued' CONSTRAINT jobs_status_chk CHECK (status IN ('queued','running','done','failed')),
        attempts     integer NOT NULL DEFAULT 0,
        run_after    timestamptz NOT NULL DEFAULT now(),
        last_error   text,
        locked_at    timestamptz,
        created_at   timestamptz NOT NULL DEFAULT now(),
        updated_at   timestamptz NOT NULL DEFAULT now()
    )
    """,
    # -- usage/cost ledger: reserved = estimate, settled = actual -------------------
    """
    CREATE TABLE IF NOT EXISTS usage_entry (
        id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        workspace_id       uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
        content_version_id uuid REFERENCES content_version(id) ON DELETE SET NULL,
        job_id             uuid REFERENCES jobs(id) ON DELETE SET NULL,
        kind               text NOT NULL DEFAULT 'other' CONSTRAINT usage_entry_kind_chk CHECK (kind IN ('llm','image','embedding','render','storage','other')),
        unit               text NOT NULL DEFAULT 'request' CONSTRAINT usage_entry_unit_chk CHECK (unit IN ('token','image','second','request','byte','other')),
        quantity           integer NOT NULL DEFAULT 0,
        reserved_minor     integer NOT NULL DEFAULT 0,
        settled_minor      integer NOT NULL DEFAULT 0,
        currency           text NOT NULL DEFAULT 'USD',
        provider           text NOT NULL DEFAULT '',
        model              text NOT NULL DEFAULT '',
        occurred_at        timestamptz NOT NULL DEFAULT now(),
        created_at         timestamptz NOT NULL DEFAULT now()
    )
    """,
    # -- inbound performance/inbox signals (open kind vocabulary) ------------------
    """
    CREATE TABLE IF NOT EXISTS signal (
        id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        workspace_id   uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
        publication_id uuid REFERENCES publication(id) ON DELETE SET NULL,
        kind           text NOT NULL DEFAULT 'unknown',
        value          integer NOT NULL DEFAULT 0,
        unit           text NOT NULL DEFAULT 'count',
        currency       text NOT NULL DEFAULT 'USD',
        source         text NOT NULL DEFAULT '',
        occurred_at    timestamptz NOT NULL DEFAULT now(),
        meta           jsonb NOT NULL DEFAULT '{}'::jsonb,
        created_at     timestamptz NOT NULL DEFAULT now()
    )
    """,
    # -- money events: integer minor units, refunds negative -----------------------
    """
    CREATE TABLE IF NOT EXISTS commercial_event (
        id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        workspace_id       uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
        publication_id     uuid REFERENCES publication(id) ON DELETE SET NULL,
        content_version_id uuid REFERENCES content_version(id) ON DELETE SET NULL,
        kind               text NOT NULL DEFAULT 'sale' CONSTRAINT commercial_event_kind_chk CHECK (kind IN ('sale','refund','payout','fee','adjustment')),
        amount_minor       integer NOT NULL DEFAULT 0,
        currency           text NOT NULL DEFAULT 'USD',
        provider           text NOT NULL DEFAULT '',
        provider_id        text,
        description        text NOT NULL DEFAULT '',
        occurred_at        timestamptz NOT NULL DEFAULT now(),
        meta               jsonb NOT NULL DEFAULT '{}'::jsonb,
        created_at         timestamptz NOT NULL DEFAULT now()
    )
    """,
    # -- learnings captured from results -------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS learning_note (
        id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        workspace_id       uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
        content_version_id uuid REFERENCES content_version(id) ON DELETE SET NULL,
        title              text NOT NULL DEFAULT '',
        body               text NOT NULL DEFAULT '',
        tags               text[] NOT NULL DEFAULT '{}'::text[],
        source             text NOT NULL DEFAULT 'human',
        created_at         timestamptz NOT NULL DEFAULT now(),
        updated_at         timestamptz NOT NULL DEFAULT now()
    )
    """,
    # -- transactional outbox: (operation_id, request_sha256) is the idempotency key
    """
    CREATE TABLE IF NOT EXISTS outbox (
        id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        workspace_id       uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
        content_version_id uuid REFERENCES content_version(id) ON DELETE SET NULL,
        operation_id       text NOT NULL,
        request_sha256     text NOT NULL,
        kind               text NOT NULL DEFAULT '',
        state              text NOT NULL DEFAULT 'pending' CONSTRAINT outbox_state_chk CHECK (state IN ('pending','processing','sent','confirmed','failed','unknown')),
        payload            jsonb NOT NULL DEFAULT '{}'::jsonb,
        attempts           integer NOT NULL DEFAULT 0,
        next_attempt_at    timestamptz NOT NULL DEFAULT now(),
        last_error         text,
        response_status    integer,
        created_at         timestamptz NOT NULL DEFAULT now(),
        updated_at         timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT outbox_operation_request_uidx UNIQUE (workspace_id, operation_id, request_sha256)
    )
    """,
    # -- deletion requests: the request row must outlive the data it deletes -------
    """
    CREATE TABLE IF NOT EXISTS deletion_request (
        id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        workspace_id       uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
        content_version_id uuid REFERENCES content_version(id) ON DELETE SET NULL,
        asset_id           integer REFERENCES asset(id) ON DELETE SET NULL,
        subject            text NOT NULL DEFAULT '',
        reason             text NOT NULL DEFAULT '',
        status             text NOT NULL DEFAULT 'pending' CONSTRAINT deletion_request_status_chk CHECK (status IN ('pending','approved','completed','rejected','cancelled')),
        requested_by       text NOT NULL DEFAULT '',
        handled_by         text,
        completed_at       timestamptz,
        created_at         timestamptz NOT NULL DEFAULT now(),
        updated_at         timestamptz NOT NULL DEFAULT now()
    )
    """,
    # -- existing legacy table: add columns only, never touch what is there ---------
    """
    ALTER TABLE asset ADD COLUMN IF NOT EXISTS licence text
    """,
    """
    ALTER TABLE asset ADD COLUMN IF NOT EXISTS source_url text
    """,
    """
    ALTER TABLE asset ADD COLUMN IF NOT EXISTS model text
    """,
    """
    ALTER TABLE asset ADD COLUMN IF NOT EXISTS prompt_sha256 text
    """,
    # reproducibility + QC (recipes.py / qc.py): recipe id@version, seed, graph hash, model hash
    """
    ALTER TABLE asset ADD COLUMN IF NOT EXISTS recipe text
    """,
    """
    ALTER TABLE asset ADD COLUMN IF NOT EXISTS seed bigint
    """,
    """
    ALTER TABLE asset ADD COLUMN IF NOT EXISTS workflow_sha256 text
    """,
    """
    ALTER TABLE asset ADD COLUMN IF NOT EXISTS model_sha256 text
    """,
    """
    ALTER TABLE asset ADD COLUMN IF NOT EXISTS qc jsonb
    """,
    # -- indexes: tenant column leads every one of them ----------------------------
    """
    CREATE INDEX IF NOT EXISTS content_version_ws_status_idx
        ON content_version (workspace_id, status, created_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS content_version_ws_created_idx
        ON content_version (workspace_id, created_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS approval_ws_status_idx
        ON approval (workspace_id, status, created_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS approval_ws_content_idx
        ON approval (workspace_id, content_version_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS publication_ws_state_due_idx
        ON publication (workspace_id, state, due_at)
    """,
    """
    CREATE INDEX IF NOT EXISTS publication_ws_content_idx
        ON publication (workspace_id, content_version_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS jobs_ws_status_run_idx
        ON jobs (workspace_id, status, run_after)
    """,
    """
    CREATE INDEX IF NOT EXISTS usage_entry_ws_kind_occurred_idx
        ON usage_entry (workspace_id, kind, occurred_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS signal_ws_kind_occurred_idx
        ON signal (workspace_id, kind, occurred_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS commercial_event_ws_kind_occurred_idx
        ON commercial_event (workspace_id, kind, occurred_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS learning_note_ws_created_idx
        ON learning_note (workspace_id, created_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS outbox_ws_state_next_idx
        ON outbox (workspace_id, state, next_attempt_at)
    """,
    """
    CREATE INDEX IF NOT EXISTS outbox_ws_operation_idx
        ON outbox (workspace_id, operation_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS deletion_request_ws_status_idx
        ON deletion_request (workspace_id, status, created_at DESC)
    """,
)


def ensure_creator_schema(cur) -> None:
    """Apply every statement in order on an open cursor.

    The caller owns the transaction: commit (or roll back) after calling this. Running it
    twice is a no-op thanks to the IF NOT EXISTS forms above.
    """
    for statement in STATEMENTS:
        cur.execute(statement)


def seed_workspace(conn) -> str:
    """Insert the single workspace row if it is missing; return its id.

    Commits, so a caller that just ran ensure_creator_schema on the same connection can rely on
    this call sealing both the DDL and the seed. The id comes from db.WS (env WORKSPACE_ID,
    default 00000000-0000-4000-8000-000000000001) so every tenant query agrees on it.
    """
    with conn.cursor() as cur:
        cur.execute(
            "insert into workspace (id, name, timezone, currency) values (%s, %s, %s, %s) "
            "on conflict (id) do nothing",
            (WS, WORKSPACE_NAME, WORKSPACE_TIMEZONE, WORKSPACE_CURRENCY),
        )
    conn.commit()
    return WS
