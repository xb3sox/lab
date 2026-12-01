"""Real SQL coverage. Run with scripts/test-postgres-api.ps1."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

if os.environ.get("LAB_DISPOSABLE_API_TEST") != "1":
    raise unittest.SkipTest("Requires the disposable PostgreSQL runner")

import psycopg
from fastapi.testclient import TestClient

import postiz
import publisher
import reconcile
from creator_schema import ensure_creator_schema, seed_workspace
from db import WS, execute, query
from main import app


class PostgresApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dsn = os.environ["DATABASE_URL"]
        if dsn != "postgresql://postgres@127.0.0.1/lab_api_test":
            raise RuntimeError("The API test requires its disposable database")
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            # The real migration starts after the legacy brand and asset tables exist.
            cur.execute("create table brand (id serial primary key, name text unique not null, "
                        "tone text, kit jsonb, plan jsonb)")
            cur.execute("create table asset (id serial primary key, file text, status text)")
            ensure_creator_schema(cur)
            seed_workspace(conn)
        # The production lifespan starts background worker chains.
        cls.client = TestClient(app, headers={
            "x-api-key": "api-test-fixture", "accept": "application/json",
        })
        cls.addClassCleanup(cls.client.close)

    def create_content(self, title):
        response = self.client.post("/creator/content", json={"title": title, "script": "Fixture", "channel": "linkedin"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["content_version_id"]

    def approve(self, cid):
        response = self.client.post(f"/creator/approve/{cid}", data={"note": "fixture approval"})
        self.assertEqual(response.status_code, 200, response.text)

    def test_approved_content_is_scheduled_once_and_visible_through_api(self):
        cid = self.create_content("Approved fixture")
        self.approve(cid)
        path = f"/creator/schedule/{cid}"
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: self.client.post(path, json={}), range(2)))
        self.assertEqual(sorted(response.status_code for response in responses), [200, 422],
                         [response.text for response in responses])
        detail = self.client.get(f"/creator/content/{cid}")
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["approval"]["status"], "approved")
        self.assertEqual([p["state"] for p in detail.json()["publications"]], ["scheduled"])

    def test_edit_after_approval_prevents_scheduling(self):
        cid = self.create_content("Editable fixture")
        self.approve(cid)
        execute(WS, "update content_version set script = %s where workspace_id = %s and id = %s",
                ("Edited after approval", WS, cid))
        response = self.client.post(f"/creator/schedule/{cid}", json={})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(query(WS, "select id from publication where workspace_id = %s and content_version_id = %s",
                               (WS, cid)), [])

    def schedule_postiz_fixture(self, name):
        cid = self.create_content(name)
        brand = query(WS, "insert into brand(name, plan) values (%s, %s::jsonb) returning id",
                      (name, '{"postiz_channels":{"linkedin":"approved-account"}}'))[0]["id"]
        execute(WS, "update content_version set brand_id = %s where workspace_id = %s and id = %s",
                (brand, WS, cid))
        self.approve(cid)
        scheduled = self.client.post(f"/creator/schedule/{cid}", json={})
        self.assertEqual(scheduled.status_code, 200, scheduled.text)
        return brand, scheduled.json()["publication_id"]

    def test_changed_postiz_destination_cannot_send_a_queued_approval(self):
        brand, publication_id = self.schedule_postiz_fixture("Postiz route fixture")
        execute(WS, "update brand set plan = %s::jsonb where id = %s",
                ('{"postiz_channels":{"linkedin":"different-account"}}', brand))

        with patch.object(publisher, "get_publisher") as adapter:
            with self.assertRaisesRegex(publisher.PublishError, "approval is no longer valid"):
                publisher.handle_publish({"publication_id": publication_id})
        adapter.assert_not_called()
        row = query(WS, "select state, provider_id from publication where workspace_id = %s and id = %s",
                    (WS, publication_id))[0]
        self.assertEqual(row, {"state": "failed", "provider_id": None})

    def test_postiz_publication_is_claimed_once_and_confirmed_by_readback(self):
        _, publication_id = self.schedule_postiz_fixture("Postiz delivery fixture")
        account = {"id": "approved-account", "service": "linkedin"}
        with patch.dict(os.environ, {"PUBLISH_DRY_RUN": "0"}), \
                patch.object(postiz, "list_channels", return_value=[account]), \
                patch.object(postiz, "create_post", return_value="postiz-fixture-id") as send, \
                patch.object(postiz, "get_status", return_value="published") as status, \
                patch.object(publisher.BufferPublisher, "create_post") as buffer:
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda _: publisher.handle_publish({"publication_id": publication_id}), range(2)))
            send.assert_called_once_with("approved-account", "linkedin", "Fixture", [])
            buffer.assert_not_called()
            prefixed_id = "postiz:postiz-fixture-id"
            sql = "select state, provider_id from publication where workspace_id = %s and id = %s"
            self.assertEqual(query(WS, sql, (WS, publication_id))[0],
                             {"state": "processing", "provider_id": prefixed_id})
            self.assertEqual(reconcile.reconcile_processing()["confirmed"], 1)
            status.assert_called_once()
            self.assertEqual(status.call_args.args[0], "postiz-fixture-id")
            self.assertEqual(query(WS, sql, (WS, publication_id))[0],
                             {"state": "confirmed", "provider_id": prefixed_id})

    def test_foreign_workspace_cannot_be_read_or_scheduled(self):
        tenant, cid = str(uuid4()), str(uuid4())
        execute(tenant, "insert into workspace (id, name) values (%s, 'Other workspace')", (tenant,))
        execute(tenant, "insert into content_version (id, workspace_id, status) values (%s, %s, 'review')",
                (cid, tenant))
        self.assertEqual(self.client.get(f"/creator/content/{cid}").status_code, 404)
        self.assertEqual(self.client.post(f"/creator/schedule/{cid}", json={}).status_code, 404)
        listing = self.client.get("/creator/content")
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertNotIn(cid, {row["content_version_id"] for row in listing.json()})

    def test_postiz_discovery_requires_factory_auth_and_filters_unsupported_accounts(self):
        anonymous = TestClient(app)
        self.addCleanup(anonymous.close)
        path = "/brands/postiz-channels"
        channels = [
            {"id": "page", "name": "Example page", "service": "linkedin-page"},
            {"id": "other", "name": "Unsupported", "service": "discord"},
        ]
        with patch.dict(os.environ, {"POSTIZ_API_KEY": "fixture-key"}), \
                patch("postiz.list_channels", return_value=channels) as discover:
            self.assertEqual(anonymous.get(path).status_code, 401)
            discover.assert_not_called()
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), [{"id": "page", "name": "Example page", "service": "linkedin"}])

    def test_unconfigured_postiz_discovery_has_no_upstream_call(self):
        with patch.dict(os.environ, {"POSTIZ_API_KEY": ""}), patch("postiz.list_channels") as discover:
            response = self.client.get("/brands/postiz-channels")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json())
        discover.assert_not_called()

    def test_legacy_brand_save_cannot_erase_postiz_route(self):
        name = "Postiz protection fixture"
        account = {"linkedin": "postiz-account"}
        plan = {"networks": ["linkedin"], "postiz_channels": account}
        response = self.client.post("/brands", json={"name": name, "plan": plan})
        self.assertEqual(response.status_code, 200, response.text)

        legacy_plan = {"networks": ["linkedin"], "buffer_channels": {"linkedin": "buffer-account"}}
        response = self.client.post("/brands", json={"name": name, "plan": legacy_plan})
        self.assertEqual(response.status_code, 409, response.text)
        saved = next(brand for brand in self.client.get("/brands").json() if brand["name"] == name)
        self.assertEqual(saved["plan"]["postiz_channels"], account)

        response = self.client.post("/brands", json={"name": name, "plan": {**legacy_plan, "postiz_channels": {}}})
        self.assertEqual(response.status_code, 200, response.text)
        saved = next(brand for brand in self.client.get("/brands").json() if brand["name"] == name)
        self.assertEqual(saved["plan"]["postiz_channels"], {})
        self.assertEqual(saved["plan"]["buffer_channels"], {"linkedin": "buffer-account"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
