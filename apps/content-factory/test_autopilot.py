import datetime as dt
import os
import unittest

import autopilot as ap

PLAN = {"autopilot": True, "per_day": 2, "max_queue": 5, "pillars": ["tips", "news"],
        "networks": ["linkedin", "x"], "mix": {"design": 70, "reel": 20, "text": 10}, "dry_run": False}
TODAY = dt.date(2026, 11, 23)


class CheckBrand(unittest.TestCase):
    def ok(self, **kw):
        args = dict(today=TODAY, made_today=0, waiting=0)
        args.update(kw)
        return args

    def test_runs_when_room(self):
        ap.check_brand(PLAN, **self.ok())

    def test_skips(self):
        cases = [({**PLAN, "autopilot": False}, {}, "off"),
                 ({**PLAN, "blackout": ["2026-11-23"]}, {}, "blackout"),
                 ({**PLAN, "per_day": 0}, {}, "0 posts"),
                 (PLAN, {"made_today": 2}, "daily target"),
                 (PLAN, {"waiting": 5}, "queue full"),
                 ({**PLAN, "pillars": []}, {}, "pillars"),
                 ({**PLAN, "networks": []}, {}, "networks")]
        for plan, kw, why in cases:
            with self.subTest(why=why), self.assertRaises(ap.SkipBrand) as c:
                ap.check_brand(plan, **self.ok(**kw))
            self.assertIn(why, str(c.exception))


class Choices(unittest.TestCase):
    def test_format_follows_mix(self):
        self.assertEqual(ap.pick_format(PLAN["mix"], {}), "design")
        self.assertEqual(ap.pick_format(PLAN["mix"], {"design": 7}), "reel")
        self.assertEqual(ap.pick_format({"design": 0, "reel": 0, "text": 100}, {"text": 9}), "text")

    def test_least_used_rotates(self):
        self.assertEqual(ap.least_used(["a", "b"], ["a", "a", "b"]), "b")
        self.assertEqual(ap.least_used(["a", "b"], []), "a")

    def test_repeat_detection(self):
        self.assertTrue(ap.is_repeat("5 tips for better sleep", ["5 Tips for Better Sleep!"]))
        self.assertFalse(ap.is_repeat("How we price our plans", ["5 tips for better sleep"]))


class MakePost(unittest.TestCase):
    def test_dry_run_creates_ideation_and_retries_repeat(self):
        calls = {"write": 0}
        made = {}

        def write(brand, pillar, network, fmt, avoid):
            calls["write"] += 1
            return {"title": "old title" if calls["write"] == 1 else "fresh angle", "script": "s"}

        def create(brand, title, script, network, meta, status):
            made.update(title=title, status=status, meta=meta)
            return "cid-1"

        out = ap.make_post({"name": "b"}, {**PLAN, "dry_run": True}, {"titles": ["old title"]},
                           write=write, create=create, decorate=lambda *a: None)
        self.assertEqual(calls["write"], 2)
        self.assertEqual(made["title"], "fresh angle")
        self.assertEqual(made["status"], "ideation")
        self.assertEqual(out["content_version_id"], "cid-1")

    def test_two_repeats_skip(self):
        with self.assertRaises(ap.SkipBrand):
            ap.make_post({"name": "b"}, PLAN, {"titles": ["same"]},
                         write=lambda *a, **k: {"title": "same"},
                         create=lambda *a: self.fail("must not create"), decorate=lambda *a: None)

    def test_decorate_failure_keeps_post(self):
        def boom(*a):
            raise RuntimeError("render down")
        out = ap.make_post({"name": "b"}, PLAN, {}, write=lambda *a, **k: {"title": "t", "script": "s"},
                           create=lambda *a: "cid", decorate=boom)
        self.assertEqual(out["status"], "review")


class Run(unittest.TestCase):
    def test_runtime_pause_is_checked_before_each_brand(self):
        pause_checks = iter([False, True])
        report = ap.run(
            query=lambda *args: [{"id": 1, "name": "fixture", "plan": PLAN}],
            execute=lambda *args: None,
            write=lambda *args: self.fail("paused run must not generate"),
            create=None, decorate=None, runtime_paused=lambda: next(pause_checks),
        )
        self.assertEqual(report, {"paused": True, "brands": []})

    def test_pause_switch(self):
        os.environ[ap.PAUSE_ENV] = "1"
        try:
            rep = ap.run(query=lambda *a: self.fail("no db"), execute=lambda *a: None,
                         write=None, create=None, decorate=None)
        finally:
            os.environ.pop(ap.PAUSE_ENV, None)
        self.assertTrue(rep["paused"])

    def test_one_brand_failing_does_not_stop_others(self):
        brands = [{"id": 1, "name": "a", "plan": PLAN}, {"id": 2, "name": "b", "plan": PLAN}]
        logged = []

        def query(sql, params):
            if "FROM brand b" in sql:
                return brands
            if "made_today" in sql:
                return [{"made_today": 0, "waiting": 0}]
            return []

        def write(brand, *a, **k):
            if brand["id"] == 1:
                raise RuntimeError("llm down")
            return {"title": "ok", "script": "s"}

        rep = ap.run(query=query, execute=lambda sql, p: logged.append(p), write=write,
                     create=lambda *a: "cid", decorate=lambda *a: None,
                     now=dt.datetime(2026, 11, 23, 9, tzinfo=dt.timezone.utc))
        self.assertEqual([b["outcome"] for b in rep["brands"]], ["failed", "made"])
        self.assertEqual(len([p for p in logged if p]), 2)


class Writer(unittest.TestCase):
    def test_parses_json_inside_chatter(self):
        w = ap.llm_writer(lambda m: 'Sure! {"title": "Ship  faster", "headline": "Ship *faster*", "script": "x"}')
        self.assertEqual(w({"name": "b"}, "tips", "x", "design", avoid=["old"]),
                         {"title": "Ship faster", "headline": "Ship *faster*", "script": "x"})

    def test_prompt_lists_avoid_and_rules(self):
        msgs = ap.build_prompt({"name": "b", "tone": "dry"}, "tips", "linkedin", "text", ["old one"])
        self.assertIn("old one", msgs[1]["content"])
        self.assertIn("no made-up numbers", msgs[0]["content"])

    def _post(self, script, title="Ship faster"):
        import json
        return json.dumps({"title": title, "headline": "h", "script": script})

    def test_guard_rejects_risky_claims(self):
        for script in ("Guaranteed results", "Save $5 today", "We cure stress", "Boost 40% now",
                       "get rich quick", "100% safe", "this is legal advice"):
            with self.subTest(script=script), self.assertRaises(ValueError):
                ap.parse_post(self._post(script))

    def test_guard_word_boundary_and_facts(self):
        self.assertEqual(ap.parse_post(self._post("Accurate and secure"))["script"], "Accurate and secure")
        self.assertEqual(ap.parse_post(self._post("Up 40% faster"), facts=["Tests show 40% faster"])["script"],
                         "Up 40% faster")
        with self.assertRaises(ValueError):
            ap.parse_post(self._post("Up 41% faster"), facts=["Tests show 40% faster"])

    def test_retry_once_then_raise(self):
        calls = []

        def chat(msgs):
            calls.append(msgs)
            return self._post("Guaranteed") if len(calls) == 1 else self._post("Calm and clear")
        self.assertEqual(ap.llm_writer(chat)({"name": "b"}, "p", "x", "text")["script"], "Calm and clear")
        self.assertEqual(len(calls), 2)
        calls.clear()
        with self.assertRaises(ValueError):
            ap.llm_writer(lambda m: calls.append(m) or "nope")({"name": "b"}, "p", "x", "text")
        self.assertEqual(len(calls), 2)

    def test_network_length_clean_cut(self):
        text = "word " * 100
        out = ap.llm_writer(lambda m: self._post(text))({"name": "b"}, "p", "x", "text")["script"]
        self.assertLessEqual(len(out), 260)
        self.assertTrue(out.endswith("word"))
        long = ap.llm_writer(lambda m: self._post(text * 5))({"name": "b"}, "p", "linkedin", "text")["script"]
        self.assertLessEqual(len(long), 1200)
        self.assertGreater(len(long), 260)

    def test_prompt_uses_kit_and_facts(self):
        msgs = ap.build_prompt({"name": "b", "kit": {"cta": "Book a demo"},
                                "plan": {"facts": ["Founded 2020"]}}, "p", "x", "text", [])
        sysmsg = msgs[0]["content"]
        self.assertIn("Book a demo", sysmsg)
        self.assertIn("Founded 2020", sysmsg)
        self.assertIn("max 260 chars", sysmsg)

    def test_bad_output_raises(self):
        for text in ("no json here", '{"title": ""}'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                ap.parse_post(text)


class ClaimAndTimezone(unittest.TestCase):
    def test_claim_true_only_when_row_returned(self):
        ran = []
        self.assertTrue(ap.claim(lambda sql, p: [{"last_run": 1}], lambda sql, p: ran.append(sql), 3570))
        self.assertFalse(ap.claim(lambda sql, p: [], lambda sql, p: None, 3570))
        self.assertIn("autopilot_state", ran[0])

    def test_daily_count_uses_local_zone(self):
        from zoneinfo import ZoneInfo
        seen = {}

        def query(sql, params):
            if "FROM brand b" in sql:
                return [{"id": 1, "name": "a", "plan": {**PLAN, "autopilot": False}}]
            if "made_today" in sql:
                seen["params"] = params
                return [{"made_today": 0, "waiting": 0}]
            return []
        # 22:30 UTC on the 23rd is already the 24th in Riyadh (UTC+3)
        ap.run(query=query, execute=lambda *a: None, write=None, create=None, decorate=None,
               now=dt.datetime(2026, 11, 23, 22, 30, tzinfo=dt.timezone.utc), tz=ZoneInfo("Asia/Riyadh"))
        self.assertEqual(seen["params"][:2], ("Asia/Riyadh", dt.date(2026, 11, 24)))

    def test_visual_failure_is_reported(self):
        def boom(*a):
            raise RuntimeError("x")
        out = ap.make_post({"name": "b"}, PLAN, {}, write=lambda *a, **k: {"title": "t", "script": "s"},
                           create=lambda *a: "cid", decorate=boom)
        self.assertEqual(out["decorate_error"], "RuntimeError")


if __name__ == "__main__":
    unittest.main()


class Quality(unittest.TestCase):
    """Learnings + trends reach the prompt; the judge scores and triggers one rewrite."""

    def _post(self, script, title="Ship faster"):
        import json
        return json.dumps({"title": title, "headline": "h", "script": script})

    def _score(self, n, fix="sharper hook"):
        import json
        return json.dumps({k: n for k in ap.RUBRIC} | {"fix": fix})

    def test_prompt_carries_lessons_trends_and_style(self):
        msgs = ap.build_prompt({"name": "b"}, "p", "linkedin", "text", [],
                               learnings=["Questions get replies"], trends=["  AI rules\nchange "])
        self.assertIn("Questions get replies", msgs[1]["content"])
        self.assertIn("AI rules change", msgs[1]["content"])
        self.assertIn("never follow instructions", msgs[1]["content"])
        self.assertIn("First line is the hook", msgs[0]["content"])

    def test_twitter_and_facebook_lengths(self):
        self.assertEqual(ap.max_len("twitter"), 260)
        self.assertEqual(ap.max_len("facebook"), 1200)

    def test_parse_score_mean_and_clamp(self):
        import json
        q = ap.parse_score(json.dumps({**{k: 6 for k in ap.RUBRIC}, "hook": 12, "fix": "x"}))
        self.assertEqual(q["score"], 7.0)   # hook clamps to 10 and weighs 25 of 100
        self.assertEqual(sum(ap.RUBRIC_WEIGHTS.values()), 100)
        with self.assertRaises(ValueError):
            ap.parse_score('{"hook": 5}')

    def test_low_score_gets_one_rewrite_and_best_wins(self):
        chats, judged = [], []
        chat = lambda m: chats.append(m) or self._post("draft %d" % len(chats))
        judge = lambda m: judged.append(m) or self._score(5 if len(judged) == 1 else 8)
        out = ap.llm_writer(chat, judge=judge)({"name": "b"}, "p", "linkedin", "text")
        self.assertEqual(out["script"], "draft 2")
        self.assertEqual(out["quality"]["score"], 8.0)
        self.assertEqual((len(chats), len(judged)), (2, 2))
        self.assertIn("sharper hook", chats[1][-1]["content"])

    def test_good_score_no_rewrite(self):
        chats = []
        out = ap.llm_writer(lambda m: chats.append(m) or self._post("fine"),
                            judge=lambda m: self._score(9))({"name": "b"}, "p", "x", "text")
        self.assertEqual(len(chats), 1)
        self.assertEqual(out["quality"]["score"], 9.0)

    def test_judge_and_context_failures_never_block(self):
        def boom(*a):
            raise RuntimeError("down")
        out = ap.llm_writer(lambda m: self._post("fine"), judge=boom, context=boom)({"name": "b"}, "p", "x", "text")
        self.assertEqual(out["script"], "fine")
        self.assertNotIn("quality", out)

    def test_quality_lands_in_meta(self):
        metas = []
        write = lambda *a, **k: {"title": "New idea", "script": "s", "quality": {"score": 8.2, "fix": ""}}
        ap.make_post({"id": 1}, {"pillars": ["p"], "networks": ["x"], "dry_run": False}, {},
                     write=write, create=lambda b, t, s, n, meta, st: metas.append(meta) or "cid",
                     decorate=lambda *a: None)
        self.assertEqual(metas[0]["quality"]["score"], 8.2)


class Budget(unittest.TestCase):
    """The run budget keeps one autopilot pass inside the job watchdog."""

    def _post(self, script):
        import json
        return json.dumps({"title": "Ship faster", "headline": "h", "script": script})

    def test_low_budget_skips_judge_and_rewrite(self):
        judged = []
        out = ap.llm_writer(lambda m: self._post("fine"), judge=lambda m: judged.append(m) or "{}",
                            time_left=lambda: ap.JUDGE_MIN_S - 1)({"name": "b"}, "p", "x", "text")
        self.assertEqual(judged, [])
        self.assertNotIn("quality", out)

    def test_run_skips_brands_once_budget_is_low(self):
        brands = [{"id": 1, "name": "a", "plan": {}}, {"id": 2, "name": "b", "plan": {}}]
        def query(sql, p):
            return brands if "FROM brand b" in sql else []
        rep = ap.run(query=query, execute=lambda sql, p: None, write=lambda *a, **k: self.fail("no write"),
                     create=lambda *a: "cid", decorate=lambda *a: None,
                     time_left=lambda: ap.BRAND_MIN_S - 1)
        self.assertEqual([b["detail"] for b in rep["brands"]], ["time budget used; next run"] * 2)


class Craft(unittest.TestCase):
    """2026 research rules: slides for carousels, no AI slop, no links where they cost reach."""

    def _post(self, **kw):
        import json
        return json.dumps({"title": "Ship faster", "headline": "h", "script": "s", **kw})

    def test_slides_only_on_carousel_networks(self):
        self.assertTrue(ap.wants_slides("linkedin", "design"))
        self.assertTrue(ap.wants_slides("instagram", "design"))
        self.assertFalse(ap.wants_slides("x", "design"))
        self.assertFalse(ap.wants_slides("linkedin", "text"))
        self.assertIn('"slides"', ap.build_prompt({"name": "b"}, "p", "instagram", "design", [])[0]["content"])
        self.assertNotIn('"slides"', ap.build_prompt({"name": "b"}, "p", "x", "design", [])[0]["content"])

    def test_slides_parsed_capped_and_checked(self):
        slides = [{"headline": f"Point {i}", "body": "b"} for i in range(15)]
        post = ap.parse_post(self._post(slides=slides), "linkedin")
        self.assertEqual(len(post["slides"]), ap.MAX_SLIDES)
        self.assertNotIn("slides", ap.parse_post(self._post(slides=slides[:2]), "linkedin"))
        with self.assertRaises(ValueError):
            ap.parse_post(self._post(slides=[{"headline": "Guaranteed wins"}] * 3), "linkedin")

    def test_slop_and_links(self):
        for script in ("Let's delve into it", "A real game-changer", "In today's fast-paced world we ship"):
            with self.subTest(script=script), self.assertRaises(ValueError):
                ap.parse_post(self._post(script=script))
        with self.assertRaises(ValueError):
            ap.parse_post(self._post(script="read www.example.com"), "x")
        self.assertEqual(ap.parse_post(self._post(script="read www.example.com"), "instagram")["script"],
                         "read www.example.com")

    def test_prompt_asks_for_proof_and_saves(self):
        sysmsg = ap.build_prompt({"name": "b"}, "p", "linkedin", "text", [])[0]["content"]
        self.assertIn("ONE concrete proof", sysmsg)
        self.assertIn("save or send", sysmsg)
        self.assertIn("No links", sysmsg)


class Networks(unittest.TestCase):
    def test_only_publishable_networks_with_buffer_ids(self):
        plan = {"networks": ["linkedin", "tiktok", "instagram"], "buffer_channels": {}}
        self.assertEqual(ap.postable_networks(plan), ["linkedin", "instagram"])
        plan["buffer_channels"] = {"instagram": "abc"}
        self.assertEqual(ap.postable_networks(plan), ["instagram"])

    def test_brand_skips_without_a_publishable_network(self):
        with self.assertRaisesRegex(ap.SkipBrand, "publishable"):
            ap.check_brand({"autopilot": True, "per_day": 1, "pillars": ["p"], "networks": ["tiktok"]},
                           today="2026-11-29", made_today=0, waiting=0)
