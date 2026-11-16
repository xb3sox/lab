"""Unit tests for provenance.py.

Stdlib ``unittest`` only -- no pytest, no network, no Postgres. Run from the app
directory with::

    python -m unittest test_provenance -v

The suite installs a fake database by monkeypatching ``db.query`` / ``db.tx``
(and the names ``provenance`` imported from ``db``), so no connection is ever
opened. When the real psycopg driver is not installed (e.g. the plain host
Python), a stub module is registered before ``db`` is imported; the fake DB is
what the functions actually call either way.

Covers: the licence vocabulary, prompt normalisation/fingerprinting,
record_asset (validation, stored columns, no commit, single parameterized
statement), missing_provenance (NULL licence/model, no workspace predicate) and
backfill_local_assets (hash correctness, idempotency, existing provenance
preserved, one transaction). Assertions also pin the safety rules: no DDL, no
interpolated values, every placeholder bound. Fixtures use fake data, no secrets.
"""

from __future__ import annotations

import contextlib
import hashlib
import pathlib
import sys
import types
import unittest
from unittest import mock


def _stub_psycopg_if_missing() -> None:
    """Register a psycopg stub only when the real driver is unavailable."""
    try:
        import psycopg  # noqa: F401
        import psycopg.rows  # noqa: F401
    except ModuleNotFoundError:
        psycopg_stub = types.ModuleType("psycopg")
        rows_stub = types.ModuleType("psycopg.rows")
        rows_stub.dict_row = lambda cursor: dict  # exported name only, never used
        psycopg_stub.rows = rows_stub
        psycopg_stub.connect = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("test_provenance: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


_stub_psycopg_if_missing()

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import db  # noqa: E402  (after the psycopg stub)
import provenance  # noqa: E402

WS = db.WS

REQUIRED_LICENCES = (
    "lab-owned",
    "pexels",
    "pixabay",
    "cc0",
    "cc-by",
    "provided-by-owner",
)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalise(sql) -> str:
    return " ".join(str(sql).split()).lower()


def placeholders(sql) -> int:
    return str(sql).count("%s")


# --------------------------------------------------------------------- fake DB
class FakeCursor:
    """Minimal dict-row cursor: execute() + fetchone()/fetchall()/rowcount."""

    def __init__(self, fake: "FakeDB", ws: str):
        self._fake = fake
        self._ws = ws
        self._rows: list[dict] = []
        self.rowcount = -1

    def execute(self, sql, params=()):
        self._fake._record("cursor", self._ws, sql, params)
        if self._fake.fail:
            raise RuntimeError("fake database unavailable")
        self._rows, self.rowcount = self._fake.dispatch(sql, params)

    def fetchone(self):
        return dict(self._rows[0]) if self._rows else None

    def fetchall(self):
        return [dict(row) for row in self._rows]


class FakeDB:
    """In-memory stand-in for db.py covering only provenance.py's statements.

    ``asset`` rows are plain dicts keyed by int id. The SQL is dispatched by
    shape and parameter order, which is exactly the contract provenance.py is
    tested against; an unexpected statement fails loudly instead of silently
    returning nothing.
    """

    def __init__(self):
        self.workspace_id = WS
        self.assets: dict[int, dict] = {}
        self.calls: list[dict] = []
        self._next_id = 1
        self.fail = False

    # -- fixtures ----------------------------------------------------------
    def add_asset(
        self,
        *,
        prompt: str = "a lighthouse at dusk",
        licence=None,
        model=None,
        source_url=None,
        prompt_sha256=None,
        brand_id: int = 1,
        asset_id: int | None = None,
    ) -> dict:
        asset_id = int(asset_id if asset_id is not None else self._next_id)
        self._next_id = max(self._next_id, asset_id + 1)
        row = {
            "id": asset_id,
            "brand_id": brand_id,
            "prompt": prompt,
            "file": f"cf_{asset_id}.png",
            "width": 768,
            "height": 768,
            "steps": 5,
            "licence": licence,
            "model": model,
            "source_url": source_url,
            "prompt_sha256": prompt_sha256,
            "status": "pending",
            "created_at": "2026-01-01T00:00:00+00:00",
        }
        self.assets[asset_id] = row
        return row

    # -- patched db API ----------------------------------------------------
    def query(self, ws, sql, params=()):
        self._record("query", ws, sql, params)
        if self.fail:
            raise RuntimeError("fake database unavailable")
        return self.dispatch(sql, params)[0]

    @contextlib.contextmanager
    def tx(self, ws):
        self._record("tx", ws, "", ())
        if self.fail:
            raise RuntimeError("fake database unavailable")
        yield FakeCursor(self, ws)

    # -- recording / assertions -------------------------------------------
    def _record(self, kind, ws, sql, params):
        self.calls.append(
            {
                "kind": kind,
                "ws": ws,
                "sql": normalise(sql),
                "raw_sql": str(sql),
                "params": tuple(params) if isinstance(params, (list, tuple)) else (params,),
            }
        )

    def statements(self) -> list[dict]:
        return [call for call in self.calls if call["kind"] != "tx"]

    def tx_calls(self) -> list[dict]:
        return [call for call in self.calls if call["kind"] == "tx"]

    # -- SQL dispatch ------------------------------------------------------
    def dispatch(self, sql, params):
        normalized = normalise(sql)
        if not normalized.startswith(("select", "update")):
            raise AssertionError(f"FakeDB: unexpected statement: {normalized[:160]}")

        if normalized.startswith("select") and "from asset" in normalized:
            if "where licence is null or model is null" in normalized:
                rows = self._select_missing()
                return rows, len(rows)
            if "where licence is null" in normalized:
                rows = self._select_legacy()
                return rows, len(rows)
            raise AssertionError(f"FakeDB: unexpected select: {normalized[:160]}")

        if normalized.startswith("update asset") and "returning" in normalized:
            if "coalesce(%s, prompt_sha256)" not in normalized:
                raise AssertionError("FakeDB: record_asset must keep an existing prompt hash")
            if not normalized.endswith("where id = %s returning model, licence, source_url, prompt_sha256"):
                raise AssertionError(f"FakeDB: unexpected record_asset SQL: {normalized[:160]}")
            return self._record_asset(params)

        if normalized.startswith("update asset") and "from unnest(" in normalized:
            if "and a.licence is null" not in normalized:
                raise AssertionError("FakeDB: backfill must not overwrite an existing licence")
            return [], self._backfill(params)

        raise AssertionError(f"FakeDB: unexpected SQL: {normalized[:160]}")

    def _select_missing(self) -> list[dict]:
        return [
            dict(row)
            for _, row in sorted(self.assets.items())
            if row.get("licence") is None or row.get("model") is None
        ]

    def _select_legacy(self) -> list[dict]:
        return [
            {"id": row["id"], "prompt": row["prompt"]}
            for _, row in sorted(self.assets.items())
            if row.get("licence") is None
        ]

    def _record_asset(self, params):
        model, licence, source_url, digest, asset_id = params
        row = self.assets.get(int(asset_id))
        if row is None:
            return [], 0
        row["model"] = model
        row["licence"] = licence
        row["source_url"] = source_url
        if digest is not None:
            row["prompt_sha256"] = digest
        projected = {
            "model": row["model"],
            "licence": row["licence"],
            "source_url": row["source_url"],
            "prompt_sha256": row["prompt_sha256"],
        }
        return [dict(projected)], 1

    def _backfill(self, params) -> int:
        licence, model, asset_ids, digests = params
        changed = 0
        for asset_id, digest in zip(asset_ids, digests):
            row = self.assets.get(int(asset_id))
            if row is None or row.get("licence") is not None:
                continue
            row["licence"] = licence
            row["model"] = model
            if row.get("prompt_sha256") is None:
                row["prompt_sha256"] = digest
            changed += 1
        return changed


class _FakeDBTestCase(unittest.TestCase):
    """Base class that swaps db.query / db.tx (and provenance's imported names)."""

    def setUp(self):
        self.fake = FakeDB()
        patches = [
            mock.patch.object(db, "query", self.fake.query),
            mock.patch.object(db, "tx", self.fake.tx),
            mock.patch.object(provenance, "query", self.fake.query),
            mock.patch.object(provenance, "tx", self.fake.tx),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)


class _TupleCursor:
    """Cursor that returns tuple rows, like main.py's own default row factory."""

    def __init__(self, row):
        self._row = row
        self.rowcount = 1
        self.executed: list[tuple[object, tuple]] = []

    def execute(self, sql, params=()):
        self.executed.append((sql, params))

    def fetchone(self):
        return self._row


# ---------------------------------------------------------------- vocabulary
class LicenceVocabularyTests(unittest.TestCase):
    def test_required_licences_present(self):
        for licence_id in REQUIRED_LICENCES:
            self.assertIn(licence_id, provenance.LICENCES)

    def test_labels_are_non_empty_strings(self):
        for licence_id, label in provenance.LICENCES.items():
            self.assertIsInstance(licence_id, str)
            self.assertTrue(licence_id.strip(), licence_id)
            self.assertIsInstance(label, str)
            self.assertTrue(label.strip(), licence_id)

    def test_lab_owned_identifies_local_comfyui(self):
        self.assertIn("comfyui", provenance.LICENCES["lab-owned"].lower())

    def test_licence_labels_cover_every_licence(self):
        self.assertEqual(set(provenance.LICENCE_LABELS), set(provenance.LICENCES))
        for licence_id, label in provenance.LICENCES.items():
            self.assertEqual(provenance.LICENCE_LABELS[licence_id], label)

    def test_licence_labels_are_an_independent_mapping(self):
        self.assertIsNot(provenance.LICENCE_LABELS, provenance.LICENCES)


# --------------------------------------------------------------- prompt hash
class PromptHashTests(unittest.TestCase):
    def test_known_vector_after_normalisation(self):
        # "  two  spaces " normalises to "two spaces"
        self.assertEqual(provenance.prompt_sha256("  two  spaces "), sha("two spaces"))

    def test_tabs_and_newlines_collapse(self):
        self.assertEqual(
            provenance.prompt_sha256("a\tb\n  c\r\n"),
            provenance.prompt_sha256("a b c"),
        )

    def test_unicode_prompt(self):
        self.assertEqual(
            provenance.prompt_sha256("  café   au  lait "),
            sha("café au lait"),
        )

    def test_blank_prompt_hashes_the_empty_string(self):
        self.assertEqual(provenance.prompt_sha256("   \n\t "), sha(""))
        self.assertEqual(provenance.prompt_sha256(""), sha(""))

    def test_output_is_lowercase_hex_sha256(self):
        digest = provenance.prompt_sha256("a lighthouse")
        self.assertEqual(len(digest), 64)
        self.assertEqual(digest, digest.lower())
        int(digest, 16)  # raises if it is not hex

    def test_deterministic_across_calls(self):
        self.assertEqual(
            provenance.prompt_sha256("same prompt"),
            provenance.prompt_sha256("same prompt"),
        )

    def test_non_string_rejected(self):
        for bad in (None, 42, b"prompt", ["prompt"]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                provenance.prompt_sha256(bad)


# --------------------------------------------------------------- record_asset
class RecordAssetTests(_FakeDBTestCase):
    def setUp(self):
        super().setUp()
        self.asset = self.fake.add_asset(asset_id=7, prompt="a lighthouse at dusk")

    def test_writes_all_columns_in_one_statement(self):
        result = provenance.record_asset(
            self.fake_cursor(),
            7,
            model="comfyui/RealVisXL_V5.0",
            licence="lab-owned",
            source_url="https://example.test/a.png",
            prompt="  a lighthouse   at dusk ",
        )
        self.assertEqual(len(self.fake.statements()), 1)
        self.assertEqual(
            self.fake.statements()[0]["params"],
            (
                "comfyui/RealVisXL_V5.0",
                "lab-owned",
                "https://example.test/a.png",
                sha("a lighthouse at dusk"),
                7,
            ),
        )
        row = self.fake.assets[7]
        self.assertEqual(row["model"], "comfyui/RealVisXL_V5.0")
        self.assertEqual(row["licence"], "lab-owned")
        self.assertEqual(row["source_url"], "https://example.test/a.png")
        self.assertEqual(row["prompt_sha256"], sha("a lighthouse at dusk"))
        self.assertEqual(
            result,
            {
                "asset_id": 7,
                "model": "comfyui/RealVisXL_V5.0",
                "licence": "lab-owned",
                "source_url": "https://example.test/a.png",
                "prompt_sha256": sha("a lighthouse at dusk"),
            },
        )

    def test_returned_dict_has_exactly_the_documented_keys(self):
        result = provenance.record_asset(
            self.fake_cursor(), 7, model="comfyui/realvis", licence="lab-owned"
        )
        self.assertEqual(
            set(result),
            {"asset_id", "model", "licence", "source_url", "prompt_sha256"},
        )

    def test_source_url_defaults_to_none(self):
        result = provenance.record_asset(
            self.fake_cursor(), 7, model="comfyui/realvis", licence="lab-owned"
        )
        self.assertIsNone(result["source_url"])
        self.assertIsNone(self.fake.assets[7]["source_url"])

    def test_https_source_url_accepted(self):
        result = provenance.record_asset(
            self.fake_cursor(),
            7,
            model="pexels-sourced",
            licence="pexels",
            source_url="https://images.pexels.test/photo.jpg",
        )
        self.assertEqual(result["source_url"], "https://images.pexels.test/photo.jpg")

    def test_source_url_is_stripped(self):
        result = provenance.record_asset(
            self.fake_cursor(),
            7,
            model="pixabay-sourced",
            licence="pixabay",
            source_url="  http://images.pixabay.test/x.jpg  ",
        )
        self.assertEqual(result["source_url"], "http://images.pixabay.test/x.jpg")

    def test_prompt_optional_keeps_existing_hash(self):
        existing = "f" * 64
        self.fake.assets[7]["prompt_sha256"] = existing
        result = provenance.record_asset(
            self.fake_cursor(), 7, model="comfyui/realvis", licence="lab-owned"
        )
        self.assertEqual(self.fake.assets[7]["prompt_sha256"], existing)
        self.assertEqual(result["prompt_sha256"], existing)
        self.assertIsNone(self.fake.statements()[0]["params"][3])

    def test_prompt_computes_hash(self):
        result = provenance.record_asset(
            self.fake_cursor(),
            7,
            model="comfyui/realvis",
            licence="lab-owned",
            prompt="A Red\nLighthouse",
        )
        self.assertEqual(result["prompt_sha256"], provenance.prompt_sha256("A Red\nLighthouse"))
        self.assertEqual(result["prompt_sha256"], sha("A Red Lighthouse"))

    def test_does_not_commit_or_open_a_transaction(self):
        provenance.record_asset(
            self.fake_cursor(), 7, model="comfyui/realvis", licence="lab-owned"
        )
        self.assertEqual(self.fake.tx_calls(), [])
        self.assertEqual(len(self.fake.statements()), 1)

    def test_works_on_a_tuple_row_cursor(self):
        cursor = _TupleCursor(("comfyui/realvis", "lab-owned", None, "a" * 64))
        result = provenance.record_asset(
            cursor,
            7,
            model="comfyui/realvis",
            licence="lab-owned",
            prompt="x",
        )
        self.assertEqual(len(cursor.executed), 1)
        self.assertEqual(
            result,
            {
                "asset_id": 7,
                "model": "comfyui/realvis",
                "licence": "lab-owned",
                "source_url": None,
                "prompt_sha256": "a" * 64,
            },
        )

    def test_string_asset_id_accepted(self):
        result = provenance.record_asset(
            self.fake_cursor(), "7", model="comfyui/realvis", licence="lab-owned"
        )
        self.assertEqual(result["asset_id"], 7)
        self.assertEqual(self.fake.assets[7]["licence"], "lab-owned")

    def test_unknown_licence_rejected_before_any_sql(self):
        with self.assertRaises(ValueError):
            provenance.record_asset(
                self.fake_cursor(), 7, model="comfyui/realvis", licence="unlicensed"
            )
        self.assertEqual(self.fake.calls, [])

    def test_non_string_licence_rejected(self):
        for bad in (None, 42, ["lab-owned"]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                provenance.record_asset(
                    self.fake_cursor(), 7, model="comfyui/realvis", licence=bad
                )
        self.assertEqual(self.fake.calls, [])

    def test_blank_model_rejected(self):
        for bad in ("", "   ", None, 42):
            with self.assertRaises(ValueError, msg=repr(bad)):
                provenance.record_asset(
                    self.fake_cursor(), 7, model=bad, licence="lab-owned"
                )
        self.assertEqual(self.fake.calls, [])

    def test_model_is_stripped(self):
        provenance.record_asset(
            self.fake_cursor(), 7, model="  comfyui/realvis  ", licence="lab-owned"
        )
        self.assertEqual(self.fake.assets[7]["model"], "comfyui/realvis")

    def test_invalid_source_url_rejected(self):
        for bad in (
            "ftp://example.test/a.png",
            "example.test/a.png",
            "javascript:alert(1)",
            "http://",
            "",
            "   ",
            42,
        ):
            with self.assertRaises(ValueError, msg=repr(bad)):
                provenance.record_asset(
                    self.fake_cursor(),
                    7,
                    model="comfyui/realvis",
                    licence="lab-owned",
                    source_url=bad,
                )
        self.assertEqual(self.fake.calls, [])

    def test_invalid_asset_id_rejected(self):
        for bad in (0, -3, "abc", None, True, 1.5):
            with self.assertRaises(ValueError, msg=repr(bad)):
                provenance.record_asset(
                    self.fake_cursor(), bad, model="comfyui/realvis", licence="lab-owned"
                )
        self.assertEqual(self.fake.calls, [])

    def test_missing_asset_row_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            provenance.record_asset(
                self.fake_cursor(), 999, model="comfyui/realvis", licence="lab-owned"
            )
        self.assertIn("999", str(ctx.exception))

    def test_non_string_prompt_rejected(self):
        with self.assertRaises(ValueError):
            provenance.record_asset(
                self.fake_cursor(),
                7,
                model="comfyui/realvis",
                licence="lab-owned",
                prompt=42,
            )
        self.assertEqual(self.fake.calls, [])

    def test_model_and_licence_are_keyword_only(self):
        with self.assertRaises(TypeError):
            provenance.record_asset(self.fake_cursor(), 7, "comfyui/realvis", "lab-owned")

    def test_sql_is_parameterized(self):
        licence = "provided-by-owner"
        provenance.record_asset(
            self.fake_cursor(),
            7,
            model="owner-phone-camera",
            licence=licence,
            prompt="owner shot",
        )
        call = self.fake.statements()[0]
        self.assertNotIn(licence, call["sql"])
        self.assertNotIn("owner-phone-camera", call["sql"])
        self.assertNotIn("owner shot", call["sql"])
        self.assertEqual(placeholders(call["raw_sql"]), len(call["params"]))

    def fake_cursor(self) -> FakeCursor:
        return FakeCursor(self.fake, WS)


# ---------------------------------------------------------- missing_provenance
class MissingProvenanceTests(_FakeDBTestCase):
    def test_lists_rows_missing_licence_or_model(self):
        complete = self.fake.add_asset(
            asset_id=1,
            licence="lab-owned",
            model="comfyui/realvis",
            prompt_sha256=sha("x"),
        )
        no_licence = self.fake.add_asset(asset_id=2, model="comfyui/realvis")
        no_model = self.fake.add_asset(asset_id=3, licence="lab-owned")
        neither = self.fake.add_asset(asset_id=4)
        rows = provenance.missing_provenance()
        self.assertEqual({row["id"] for row in rows}, {2, 3, 4})
        self.assertNotIn(complete["id"], {row["id"] for row in rows})
        self.assertEqual(rows, sorted(rows, key=lambda row: row["id"]))
        self.assertIsNone(no_licence["licence"])
        self.assertIsNone(no_model["model"])
        self.assertIsNone(neither["licence"])

    def test_includes_provenance_columns_for_the_report(self):
        self.fake.add_asset(asset_id=5, prompt="a slug")
        row = provenance.missing_provenance()[0]
        for column in (
            "id",
            "brand_id",
            "prompt",
            "file",
            "licence",
            "model",
            "source_url",
            "prompt_sha256",
            "created_at",
        ):
            self.assertIn(column, row)

    def test_empty_table_returns_empty_list(self):
        self.assertEqual(provenance.missing_provenance(), [])

    def test_query_pins_workspace_but_has_no_workspace_predicate(self):
        self.fake.add_asset(asset_id=9)
        provenance.missing_provenance()
        call = self.fake.statements()[0]
        self.assertTrue(call["sql"].startswith("select"))
        self.assertEqual(call["ws"], WS)
        self.assertNotIn("workspace_id", call["sql"])

    def test_read_only_no_writes_or_ddl(self):
        self.fake.add_asset(asset_id=9)
        provenance.missing_provenance()
        for call in self.fake.statements():
            self.assertTrue(call["sql"].startswith("select"), call["sql"][:80])


# ------------------------------------------------------ backfill_local_assets
class BackfillTests(_FakeDBTestCase):
    def test_backfills_legacy_rows(self):
        first = self.fake.add_asset(asset_id=1, prompt="  a  red lighthouse ")
        second = self.fake.add_asset(asset_id=2, prompt="a green meadow")
        count = provenance.backfill_local_assets("comfyui/RealVisXL_V5.0")
        self.assertEqual(count, 2)
        for row in (first, second):
            self.assertEqual(row["licence"], "lab-owned")
            self.assertEqual(row["model"], "comfyui/RealVisXL_V5.0")
            self.assertEqual(row["prompt_sha256"], provenance.prompt_sha256(row["prompt"]))
        self.assertEqual(first["prompt_sha256"], sha("a red lighthouse"))

    def test_idempotent_second_run_returns_zero(self):
        self.fake.add_asset(asset_id=1, prompt="a red lighthouse")
        self.assertEqual(provenance.backfill_local_assets("comfyui/realvis"), 1)
        before = {asset_id: dict(row) for asset_id, row in self.fake.assets.items()}
        self.assertEqual(provenance.backfill_local_assets("comfyui/realvis"), 0)
        self.assertEqual(
            before, {asset_id: dict(row) for asset_id, row in self.fake.assets.items()}
        )
        updates = [c for c in self.fake.statements() if "from unnest(" in c["sql"]]
        self.assertEqual(len(updates), 1)

    def test_leaves_existing_provenance_untouched(self):
        done = self.fake.add_asset(
            asset_id=1,
            licence="pexels",
            model="pexels-camera",
            source_url="https://images.pexels.test/x.jpg",
            prompt_sha256="e" * 64,
        )
        legacy = self.fake.add_asset(asset_id=2, prompt="legacy prompt")
        self.assertEqual(provenance.backfill_local_assets("comfyui/realvis"), 1)
        self.assertEqual(done["licence"], "pexels")
        self.assertEqual(done["model"], "pexels-camera")
        self.assertEqual(done["prompt_sha256"], "e" * 64)
        self.assertEqual(legacy["licence"], "lab-owned")

    def test_preserves_existing_prompt_hash_on_a_legacy_row(self):
        row = self.fake.add_asset(asset_id=1, prompt="old prompt", prompt_sha256="a" * 64)
        provenance.backfill_local_assets("comfyui/realvis")
        self.assertEqual(row["prompt_sha256"], "a" * 64)
        self.assertEqual(row["licence"], "lab-owned")

    def test_custom_licence_and_model_are_used(self):
        row = self.fake.add_asset(asset_id=1, prompt="owner shot")
        self.assertEqual(provenance.backfill_local_assets("phone", licence="provided-by-owner"), 1)
        self.assertEqual(row["licence"], "provided-by-owner")
        self.assertEqual(row["model"], "phone")

    def test_default_licence_is_lab_owned(self):
        row = self.fake.add_asset(asset_id=1, prompt="x")
        provenance.backfill_local_assets("comfyui/realvis")
        self.assertEqual(row["licence"], "lab-owned")

    def test_source_url_is_not_invented(self):
        row = self.fake.add_asset(asset_id=1, prompt="x")
        provenance.backfill_local_assets("comfyui/realvis")
        self.assertIsNone(row["source_url"])

    def test_no_rows_means_no_update(self):
        self.assertEqual(provenance.backfill_local_assets("comfyui/realvis"), 0)
        self.assertEqual(len(self.fake.statements()), 1)  # the select only
        self.assertTrue(self.fake.statements()[0]["sql"].startswith("select"))

    def test_uses_exactly_one_transaction(self):
        self.fake.add_asset(asset_id=1, prompt="x")
        provenance.backfill_local_assets("comfyui/realvis")
        self.assertEqual(len(self.fake.tx_calls()), 1)
        self.assertEqual(len(self.fake.statements()), 2)  # select + update, same cursor

    def test_empty_model_rejected_before_any_sql(self):
        self.fake.add_asset(asset_id=1, prompt="x")
        with self.assertRaises(ValueError):
            provenance.backfill_local_assets("  ")
        self.assertEqual(self.fake.calls, [])

    def test_invalid_licence_rejected_before_any_sql(self):
        self.fake.add_asset(asset_id=1, prompt="x")
        with self.assertRaises(ValueError):
            provenance.backfill_local_assets("comfyui/realvis", licence="mine")
        self.assertEqual(self.fake.calls, [])

    def test_hashes_each_row_from_its_own_prompt(self):
        first = self.fake.add_asset(asset_id=1, prompt="alpha   beta")
        second = self.fake.add_asset(asset_id=2, prompt="gamma\tdelta")
        provenance.backfill_local_assets("comfyui/realvis")
        self.assertEqual(first["prompt_sha256"], sha("alpha beta"))
        self.assertEqual(second["prompt_sha256"], sha("gamma delta"))
        self.assertNotEqual(first["prompt_sha256"], second["prompt_sha256"])

    def test_sql_is_parameterized(self):
        self.fake.add_asset(asset_id=1, prompt="a secret-ish prompt")
        provenance.backfill_local_assets("comfyui/realvis", licence="cc0")
        update = [c for c in self.fake.statements() if "from unnest(" in c["sql"]][0]
        self.assertNotIn("cc0", update["sql"])
        self.assertNotIn("comfyui/realvis", update["sql"])
        self.assertNotIn("a secret-ish prompt", update["sql"])
        self.assertEqual(placeholders(update["raw_sql"]), len(update["params"]))
        self.assertEqual(len(update["params"]), 4)


# ------------------------------------------------------------------- safety
class SafetyTests(_FakeDBTestCase):
    def test_no_ddl_or_delete_in_any_statement(self):
        self.fake.add_asset(asset_id=1, prompt="x")
        provenance.record_asset(
            self.fake_cursor(), 1, model="comfyui/realvis", licence="lab-owned", prompt="x"
        )
        provenance.missing_provenance()
        self.fake.add_asset(asset_id=2, prompt="y")
        provenance.backfill_local_assets("comfyui/realvis")
        banned = ("create ", "alter ", "drop ", "truncate", "delete ", "grant ", "insert into")
        for call in self.fake.statements():
            self.assertTrue(call["sql"].startswith(("select", "update")), call["sql"][:100])
            for word in banned:
                self.assertNotIn(word, call["sql"], call["sql"][:100])

    def test_every_placeholder_is_bound(self):
        self.fake.add_asset(asset_id=1, prompt="x")
        provenance.record_asset(
            self.fake_cursor(), 1, model="comfyui/realvis", licence="lab-owned", prompt="x"
        )
        self.fake.add_asset(asset_id=2, prompt="y")
        provenance.backfill_local_assets("comfyui/realvis")
        provenance.missing_provenance()
        for call in self.fake.statements():
            self.assertEqual(
                placeholders(call["raw_sql"]),
                len(call["params"]),
                msg=call["sql"][:100],
            )

    def fake_cursor(self) -> FakeCursor:
        return FakeCursor(self.fake, WS)


if __name__ == "__main__":
    unittest.main()
