import os
import unittest
from unittest import mock

import tgapprove as tg

TOKEN, OWNER = "123:abc", "4242"
CID = "8c1d6d7e-0b0a-4f6e-9b1a-2f6a1e0b9c11"


class Base(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": OWNER})
        p.start()
        self.addCleanup(p.stop)
        self.calls = []

    def call(self, method, fields, file=None, timeout=None):
        self.calls.append((method, fields))
        return {"message_id": 7}

    def cq(self, data, sender=OWNER, chat=OWNER):
        return {"id": "q1", "data": data, "from": {"id": int(sender)},
                "message": {"message_id": 7, "chat": {"id": int(chat)}}}


class Signing(Base):
    def test_roundtrip_and_fits_telegram_limit(self):
        data = tg.sign("a", CID, TOKEN)
        self.assertLessEqual(len(data.encode()), 64)
        self.assertEqual(tg.verify(data, TOKEN), ("a", CID))

    def test_forged_or_retargeted_rejected(self):
        data = tg.sign("r", CID, TOKEN)
        other = "00000000-0000-4000-8000-000000000000"
        for bad in (data.replace(CID, other), data.replace(":r:", ":a:"), data[:-1] + "0",
                    tg.sign("a", CID, "other-token"), "ap:a:not-a-uuid:00", ""):
            with self.subTest(bad=bad):
                self.assertIsNone(tg.verify(bad, TOKEN))


class Callback(Base):
    def test_reject_prompts_after_decision_and_only_signed_owner_reply_records(self):
        approval_id = "10000000-0000-4000-8000-000000000001"
        decide = mock.Mock(return_value=approval_id)
        record = mock.Mock()
        result = tg.handle_callback(self.cq(tg.sign("r", CID, TOKEN)), decide=decide, call=self.call)
        self.assertEqual(result, "rejected")
        decide.assert_called_once_with(CID, False)
        fields = next(fields for method, fields in self.calls if method == "sendMessage")
        self.assertEqual(fields["reply_markup"], {"force_reply": True})
        self.assertEqual(fields["reply_parameters"]["message_id"], 7)
        prompt = fields["text"]
        reply = {"chat": {"id": int(OWNER)}, "from": {"id": 999},
                 "text": "Too formal", "reply_to_message": {"from": {"is_bot": True}, "text": prompt}}
        tg._record_reason_reply(reply, record, self.call)
        reply["from"]["id"] = int(OWNER)
        reply["reply_to_message"]["text"] = tg.REJECT_REASON_PROMPT + tg.sign("r", approval_id, TOKEN)
        tg._record_reason_reply(reply, record, self.call)
        record.assert_not_called()
        reply["reply_to_message"]["text"] = prompt
        practice = {**reply, "text": "Too long", "reply_to_message": {
            "from": {"is_bot": True}, "text": tg.REASON_PROMPT + tg.sign("n", CID, TOKEN),
        }}
        updates = [{"update_id": 1, "message": reply}, {"update_id": 2, "message": practice}]
        call = mock.Mock(side_effect=lambda method, *args: updates if method == "getUpdates" else {})
        feedback = mock.Mock()
        tg.Poller(decide, call=call, record_reason=record, feedback=feedback).once(timeout=0)
        record.assert_called_once_with(approval_id, "Too formal")
        feedback.assert_called_once_with(CID, False, "Too long")

    def test_owner_approves(self):
        seen = []
        out = tg.handle_callback(self.cq(tg.sign("a", CID, TOKEN)),
                                 decide=lambda c, ok: seen.append((c, ok)), call=self.call)
        self.assertEqual(out, "approved")
        self.assertEqual(seen, [(CID, True)])
        self.assertIn("editMessageReplyMarkup", [m for m, _ in self.calls])

    def test_stranger_denied_without_deciding(self):
        for sender, chat in (("999", OWNER), (OWNER, "-100555")):
            with self.subTest(sender=sender, chat=chat):
                out = tg.handle_callback(self.cq(tg.sign("a", CID, TOKEN), sender, chat),
                                         decide=lambda *a: self.fail("must not decide"), call=self.call)
                self.assertEqual(out, "denied")

    def test_invalid_signature(self):
        out = tg.handle_callback(self.cq("ap:a:" + CID + ":0000000000000000"),
                                 decide=lambda *a: self.fail("must not decide"), call=self.call)
        self.assertEqual(out, "invalid")

    def test_refused_state_still_removes_buttons(self):
        def decide(c, ok):
            raise ValueError("content version is approved, not in review")
        out = tg.handle_callback(self.cq(tg.sign("a", CID, TOKEN)), decide=decide, call=self.call)
        self.assertEqual(out, "refused")
        self.assertIn("editMessageReplyMarkup", [m for m, _ in self.calls])


class SendAndPoll(Base):
    def test_practice_preview_and_reason_never_call_approval(self):
        tg.send_for_approval(CID, brand="b", network="x", title="t", text="s",
                             practice=True, call=self.call)
        markup = self.calls[0][1]["reply_markup"]["inline_keyboard"][0]
        self.assertEqual([button["text"] for button in markup], ["👍", "👎"])
        decide = mock.Mock()
        feedback = mock.Mock()
        result = tg.handle_callback(self.cq(markup[1]["callback_data"]), decide=decide,
                                    feedback=feedback, call=self.call)
        self.assertEqual(result, "reason_requested")
        feedback.assert_not_called()
        prompt = next(fields["text"] for method, fields in self.calls[1:] if method == "sendMessage")
        poller = tg.Poller(decide, call=self.call, feedback=feedback)
        reply = {"text": "Too formal", "chat": {"id": int(OWNER)}, "from": {"id": 999},
                 "reply_to_message": {"text": prompt, "from": {"is_bot": True}}}
        poller._feedback_reply(reply)
        feedback.assert_not_called()
        reply["from"]["id"] = int(OWNER)
        poller._feedback_reply(reply)
        feedback.assert_called_once_with(CID, False, "Too formal")
        decide.assert_not_called()

    def test_text_preview_has_buttons(self):
        tg.send_for_approval(CID, brand="b", network="x", title="t", text="s", call=self.call)
        method, fields = self.calls[0]
        self.assertEqual(method, "sendMessage")
        self.assertEqual(fields["chat_id"], OWNER)
        self.assertEqual(len(fields["reply_markup"]["inline_keyboard"][0]), 2)

    def test_note_goes_under_the_header(self):
        tg.send_for_approval(CID, brand="b", network="x", title="t", text="s", call=self.call,
                             note="Editor score 6.5/10 · fix: sharper hook")
        text = self.calls[0][1]["text"]
        self.assertTrue(text.splitlines()[1].startswith("Editor score 6.5/10"))

    def test_notify_sends_plain_owner_alert(self):
        self.assertTrue(tg.notify("Autopilot  failed\nfor every brand", call=self.call))
        method, fields = self.calls[-1]
        self.assertEqual(method, "sendMessage")
        self.assertEqual(fields["chat_id"], OWNER)
        self.assertEqual(fields["text"], "Autopilot failed for every brand")

    def test_poller_advances_offset_and_ignores_other_updates(self):
        seen = []
        batch = [{"update_id": 10, "callback_query": self.cq(tg.sign("r", CID, TOKEN))},
                 {"update_id": 11, "callback_query": self.cq("other:data")}]

        def call(method, fields, file=None, timeout=None):
            if method == "getUpdates":
                return batch
            return {}
        p = tg.Poller(lambda c, ok: seen.append(ok), call=call)
        self.assertEqual(p.once(timeout=0), 2)
        self.assertEqual(p.offset, 12)
        self.assertEqual(seen, [False])

    def test_disabled_without_env_or_switch(self):
        self.assertTrue(tg.enabled())
        with mock.patch.dict(os.environ, {"TELEGRAM_APPROVE": "0"}):
            self.assertFalse(tg.enabled())


if __name__ == "__main__":
    unittest.main()
