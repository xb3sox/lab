"""Asset provenance for CreatorOS Lite.

Every asset that may be published has to carry its rights metadata: which model
made it, under which licence, where it came from, and the hash of the prompt that
produced it. The legacy ``asset`` table (created by main.py) has those columns as
nullable additions from ``creator_schema.py``::

    ALTER TABLE asset ADD COLUMN IF NOT EXISTS licence text
    ALTER TABLE asset ADD COLUMN IF NOT EXISTS source_url text
    ALTER TABLE asset ADD COLUMN IF NOT EXISTS model text
    ALTER TABLE asset ADD COLUMN IF NOT EXISTS prompt_sha256 text

The table predates tenancy and has NO ``workspace_id`` column, so nothing in this
module filters assets by workspace; ``query``/``tx`` still take the single
workspace id only because db.py pins the session with it.

Integration -- inside the existing transaction of ``POST /generate-image``, after
the ``INSERT ... RETURNING id`` and before ``c.commit()``::

    record_asset(cur, aid, model=CKPT, licence="lab-owned", prompt=i.prompt)

Maintenance::

    missing_provenance()                      # rows still missing rights metadata
    backfill_local_assets(model=CKPT)         # idempotent, returns rows changed
"""
from __future__ import annotations

import hashlib
from typing import Any, Mapping
from urllib.parse import urlsplit

from db import WS, query, tx

# Allowed short licence ids -> human label. "lab-owned" is the only licence for
# images this lab generates itself (ComfyUI); the rest cover imported media.
LICENCES: dict[str, str] = {
    "lab-owned": "Lab-owned - generated locally with ComfyUI",
    "pexels": "Pexels licence",
    "pixabay": "Pixabay licence",
    "cc0": "CC0 1.0 - public domain dedication",
    "cc-by": "CC BY 4.0 - attribution required",
    "provided-by-owner": "Provided by the owner - usage granted",
}

# Same data under the name the dashboard uses; kept separate so a UI cannot
# accidentally mutate the validation table.
LICENCE_LABELS: dict[str, str] = dict(LICENCES)

__all__ = [
    "LICENCES",
    "LICENCE_LABELS",
    "prompt_sha256",
    "record_asset",
    "missing_provenance",
    "backfill_local_assets",
    "record_run",
]

_UPDATE_RUN_SQL = """
update asset
   set recipe = %s,
       seed = %s,
       workflow_sha256 = %s,
       model_sha256 = %s,
       qc = %s::jsonb
 where id = %s
returning id
"""

# --------------------------------------------------------------------------- SQL
# One statement per operation, every value bound: no user text is ever
# interpolated into SQL. ``coalesce`` keeps an existing prompt hash when the
# caller re-records provenance without repeating the prompt.
_UPDATE_ASSET_SQL = """
update asset
   set model = %s,
       licence = %s,
       source_url = %s,
       prompt_sha256 = coalesce(%s, prompt_sha256)
 where id = %s
returning model, licence, source_url, prompt_sha256
"""

_MISSING_PROVENANCE_SQL = """
select id, brand_id, prompt, file, licence, model, source_url, prompt_sha256, created_at
  from asset
 where licence is null or model is null
 order by id
"""

_LEGACY_ROWS_SQL = """
select id, prompt
  from asset
 where licence is null
 order by id
"""

# One round trip for the whole backfill: the ids and their freshly computed
# hashes travel as arrays and are zipped back onto the rows by unnest().
_BACKFILL_SQL = """
update asset as a
   set licence = %s,
       model = %s,
       prompt_sha256 = coalesce(a.prompt_sha256, v.prompt_sha256)
  from unnest(%s::integer[], %s::text[]) as v(id, prompt_sha256)
 where a.id = v.id
   and a.licence is null
"""


# -------------------------------------------------------------- value validation
def _asset_id_value(asset_id: Any) -> int:
    """Accept a real int (not bool) or a digits-only string; refuse the rest."""
    if isinstance(asset_id, bool):
        raise ValueError("asset_id must be a positive integer")
    if isinstance(asset_id, int):
        value = asset_id
    elif isinstance(asset_id, str) and asset_id.strip().isdigit():
        value = int(asset_id.strip())
    else:
        raise ValueError("asset_id must be a positive integer")
    if value <= 0:
        raise ValueError("asset_id must be a positive integer")
    return value


def _model_value(model: Any) -> str:
    if not isinstance(model, str) or not model.strip():
        raise ValueError("model must be a non-empty string")
    return model.strip()


def _licence_value(licence: Any) -> str:
    value = licence.strip() if isinstance(licence, str) else ""
    if value not in LICENCES:
        allowed = ", ".join(sorted(LICENCES))
        raise ValueError(f"unknown licence {licence!r}; allowed: {allowed}")
    return value


def _source_url_value(source_url: Any) -> str | None:
    if source_url is None:
        return None
    if not isinstance(source_url, str) or not source_url.strip():
        raise ValueError("source_url must be an http(s) URL or None")
    value = source_url.strip()
    try:
        parts = urlsplit(value)
    except ValueError:  # malformed URL (e.g. bad IPv6 brackets)
        raise ValueError("source_url must be an http(s) URL or None") from None
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise ValueError("source_url must be an http(s) URL or None")
    return value


# ------------------------------------------------------------ prompt fingerprint
def prompt_sha256(prompt: str) -> str:
    """sha256 of the normalised prompt (trimmed, runs of whitespace collapsed).

    Normalising first means the same request written with different spacing
    hashes identically, so the hash is a stable fingerprint of the prompt text.
    """
    if not isinstance(prompt, str):
        raise ValueError("prompt must be a string")
    normalised = " ".join(prompt.split())
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


# ----------------------------------------------------------------- result readers
def _fetchone(cur: Any) -> Any:
    fetchone = getattr(cur, "fetchone", None)
    if fetchone is None:
        return None
    return fetchone()


def _fetchall(cur: Any) -> list[Any]:
    fetchall = getattr(cur, "fetchall", None)
    if fetchall is None:
        return []
    return list(fetchall() or [])


def _row_value(row: Any, index: int, key: str, default: Any = None) -> Any:
    """Read a column from a dict-row or a tuple-row cursor result."""
    if isinstance(row, Mapping):
        value = row.get(key)
    else:
        try:
            value = row[index]
        except (TypeError, IndexError, KeyError):
            return default
    return default if value is None else value


# --------------------------------------------------------------------- public API
def record_asset(
    cur,
    asset_id: int,
    *,
    model: str,
    licence: str,
    source_url: str | None = None,
    prompt: str | None = None,
) -> dict:
    """Write provenance columns on one asset row using the caller's cursor.

    Cursor-based and single-statement so the lead can call it inside the
    ``/generate-image`` transaction, right after the asset INSERT: it neither
    opens a connection nor commits (the caller owns the transaction).

    ``prompt_sha256`` is computed only when ``prompt`` is given; an existing hash
    is otherwise left alone. Raises ValueError on invalid input (unknown licence,
    blank model, non-http(s) source_url, bad asset id) or when the asset row does
    not exist.
    """
    asset_id_value = _asset_id_value(asset_id)
    model_value = _model_value(model)
    licence_value = _licence_value(licence)
    source_url_value = _source_url_value(source_url)
    digest = prompt_sha256(prompt) if prompt is not None else None

    cur.execute(
        _UPDATE_ASSET_SQL,
        (model_value, licence_value, source_url_value, digest, asset_id_value),
    )
    row = _fetchone(cur)
    if row is None:
        if getattr(cur, "rowcount", -1) == 0:  # update matched no row
            raise ValueError(f"asset {asset_id_value} not found")
        # Recording cursor without a result set: report what we asked to store.
        return {
            "asset_id": asset_id_value,
            "model": model_value,
            "licence": licence_value,
            "source_url": source_url_value,
            "prompt_sha256": digest,
        }
    return {
        "asset_id": asset_id_value,
        "model": _row_value(row, 0, "model", model_value),
        "licence": _row_value(row, 1, "licence", licence_value),
        "source_url": _row_value(row, 2, "source_url", source_url_value),
        "prompt_sha256": _row_value(row, 3, "prompt_sha256", digest),
    }


def record_run(
    cur,
    asset_id: int,
    *,
    recipe: str,
    seed: int,
    workflow_sha256: str,
    model_sha256: str | None = None,
    qc: Mapping[str, Any] | None = None,
) -> dict:
    """Write how an asset was made (recipe@version, seed, graph hash, model hash, QC).

    Same contract as :func:`record_asset`: the caller's cursor and transaction, one
    statement, no commit. With these fields, re-running ``recipe`` with ``seed`` on
    the same model files rebuilds a workflow with the same ``workflow_sha256``.
    """
    import json

    asset_id_value = _asset_id_value(asset_id)
    if not isinstance(recipe, str) or not recipe.strip():
        raise ValueError("recipe must be a non-empty string")
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError("seed must be a non-negative integer")
    if not isinstance(workflow_sha256, str) or len(workflow_sha256) != 64:
        raise ValueError("workflow_sha256 must be a sha256 hex digest")
    qc_json = json.dumps(dict(qc)) if qc is not None else None
    cur.execute(_UPDATE_RUN_SQL,
                (recipe.strip(), seed, workflow_sha256, model_sha256, qc_json, asset_id_value))
    if _fetchone(cur) is None and getattr(cur, "rowcount", -1) == 0:
        raise ValueError(f"asset {asset_id_value} not found")
    return {"asset_id": asset_id_value, "recipe": recipe.strip(), "seed": seed,
            "workflow_sha256": workflow_sha256, "model_sha256": model_sha256,
            "qc": dict(qc) if qc is not None else None}


def missing_provenance() -> list[dict]:
    """Assets still missing rights metadata, oldest id first.

    Workspace-agnostic on purpose: the legacy ``asset`` table has no
    ``workspace_id`` column. This is the feed for the dashboard report and the
    input list for :func:`backfill_local_assets`.
    """
    return [dict(row) for row in query(WS, _MISSING_PROVENANCE_SQL)]


def backfill_local_assets(model: str, licence: str = "lab-owned") -> int:
    """Give legacy rows with a NULL licence their provenance; return rows changed.

    The prompt already stored on each row is hashed with :func:`prompt_sha256`,
    so the backfilled fingerprint is identical to what a fresh generation would
    record. Idempotent: rows that already have a licence are never touched, so a
    second run returns 0. ``source_url`` is left as-is (local generations have
    no external source).
    """
    model_value = _model_value(model)
    licence_value = _licence_value(licence)

    with tx(WS) as cur:
        cur.execute(_LEGACY_ROWS_SQL)
        rows = _fetchall(cur)
        if not rows:
            return 0

        asset_ids: list[int] = []
        digests: list[str | None] = []
        for row in rows:
            row_id = _row_value(row, 0, "id")
            if row_id is None:
                continue
            prompt = _row_value(row, 1, "prompt")
            asset_ids.append(int(row_id))
            digests.append(prompt_sha256(prompt) if isinstance(prompt, str) else None)
        if not asset_ids:  # pragma: no cover - defensive
            return 0

        cur.execute(_BACKFILL_SQL, (licence_value, model_value, asset_ids, digests))
        affected = getattr(cur, "rowcount", -1)
        if isinstance(affected, int) and affected >= 0:
            return affected
        return len(asset_ids)  # cursor without a usable rowcount
