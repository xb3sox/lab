"""Approval decisions and practice feedback in the owner's Telegram chat.

Same gate as the /review page, nothing new: a tap calls the shared approval path
(creator_ui._approval_id_for + approval.decide). Safety:

* only the owner can decide: the tap's ``from.id`` AND the message chat must equal
  ``TELEGRAM_CHAT_ID`` (the owner's private chat); anything else is answered "not allowed";
* every button is signed: ``ap:<action>:<content_version_id>:<hmac16>``, key derived from the
  bot token, so callback data cannot be forged or re-targeted to another post;
* the database allows one feedback vote per practice draft. A thumbs-down reply must use
  a signed reason prompt and come from the owner's private chat;
* the bot token is only in Telegram's own API path (outbound), never logged.

Polling is a long-poll ``getUpdates`` thread (no public URL, so no webhook). Set
``TELEGRAM_APPROVE=0`` to switch it off.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Callable

log = logging.getLogger("creator.tgapprove")
API = "https://api.telegram.org"
PREFIX = "ap"
REJECT_REASON_PROMPT = "Rejected. Optional: reply with one line about what to avoid.\n"
REASON_PROMPT = "Reply with one reason for the thumbs down.\n"


def _token() -> str:
    return (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()


def _owner() -> str:
    return (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()


def enabled() -> bool:
    return bool(_token() and _owner()) and (os.environ.get("TELEGRAM_APPROVE") or "1").strip() != "0"


def notify(text: str, call: Callable | None = None) -> bool:
    """Plain owner alert (no buttons). False when Telegram is not configured or the send failed."""
    if not (_token() and _owner()):
        return False
    try:
        (call or _call)("sendMessage", {"chat_id": _owner(), "text": " ".join(str(text).split())[:1000]})
        return True
    except Exception:
        return False


# ------------------------------------------------------------------ signing (pure)
def _key(token: str) -> bytes:
    return hashlib.sha256(b"tgapprove|" + token.encode()).digest()


def sign(action: str, cid: str, token: str) -> str:
    mac = hmac.new(_key(token), f"{action}|{cid}".encode(), hashlib.sha256).hexdigest()[:16]
    return f"{PREFIX}:{action}:{cid}:{mac}"          # 2+1+1+1+36+1+16 = 58 bytes (limit 64)


def verify(data: str, token: str) -> tuple[str, str] | None:
    """Return (action, content_version_id) for a valid signed button, else None."""
    parts = str(data or "").split(":")
    if len(parts) != 4 or parts[0] != PREFIX or parts[1] not in ("a", "r", "p", "n"):
        return None
    try:
        cid = str(uuid.UUID(parts[2]))
    except ValueError:
        return None
    if not hmac.compare_digest(sign(parts[1], cid, token), str(data)):
        return None
    return parts[1], cid


def keyboard(cid: str, token: str, *, practice: bool = False) -> dict:
    if practice:
        return {"inline_keyboard": [[{"text": "👍", "callback_data": sign("p", cid, token)},
                                     {"text": "👎", "callback_data": sign("n", cid, token)}]]}
    return {"inline_keyboard": [[{"text": "✅ Approve", "callback_data": sign("a", cid, token)},
                                 {"text": "✖ Reject", "callback_data": sign("r", cid, token)}]]}


# ------------------------------------------------------------------ transport
def _call(method: str, fields: dict, file: Path | None = None, timeout: float = 35) -> dict:
    url = f"{API}/bot{_token()}/{method}"
    if file is None:
        req = urllib.request.Request(url, data=json.dumps(fields).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    else:
        b = uuid.uuid4().hex
        body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                        for k, v in fields.items())
        body += (f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="{file.name}"\r\n'
                 f"Content-Type: application/octet-stream\r\n\r\n").encode() + file.read_bytes()
        body += f"\r\n--{b}--\r\n".encode()
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:   # never include the URL (it holds the token)
        raise RuntimeError(f"telegram {method}: HTTP {getattr(e, 'code', 0)}") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise RuntimeError(f"telegram {method}: transport error") from None
    if not out.get("ok"):
        raise RuntimeError(f"telegram {method}: not ok")
    return out.get("result") or {}


# ------------------------------------------------------------------ send
def send_for_approval(cid: str, *, brand: str, network: str, title: str, text: str,
                      image: Path | None = None, call: Callable = _call, note: str = "", practice: bool = False) -> str:
    """Post the preview with Approve/Reject buttons to the owner. Returns the message id.

    ``note`` (e.g. the editor score) goes on its own line under the header."""
    tok = _token()
    status = "practice draft · feedback only" if practice else "waiting for review"
    head = f"[{brand} → {network}] {status}"
    if note:
        head += "\n" + " ".join(str(note).split())[:300]
    caption = f"{head}\n\n{title}\n\n{text}"
    markup = keyboard(cid, tok, practice=practice)
    if image is not None and image.is_file():
        res = call("sendPhoto", {"chat_id": _owner(), "caption": caption[:1024],
                                 "reply_markup": json.dumps(markup)}, image)
    else:
        res = call("sendMessage", {"chat_id": _owner(), "text": caption[:4096], "reply_markup": markup})
    return str(res.get("message_id") or "")


# ------------------------------------------------------------------ handle one tap
def handle_callback(cq: dict, *, decide: Callable[[str, bool], str | None], feedback=None,
                    call: Callable = _call) -> str:
    """Decide one callback query. Returns a short outcome word (for tests and logs)."""
    tok, owner = _token(), _owner()
    msg = cq.get("message") or {}
    chat = str((msg.get("chat") or {}).get("id") or "")
    sender = str((cq.get("from") or {}).get("id") or "")

    def answer(text: str) -> None:
        try:
            call("answerCallbackQuery", {"callback_query_id": cq.get("id"), "text": text[:190]})
        except Exception:
            pass

    if not owner or sender != owner or chat != owner:
        answer("Not allowed.")
        return "denied"
    parsed = verify(cq.get("data") or "", tok)
    if not parsed:
        answer("Invalid button.")
        return "invalid"
    action, cid = parsed
    if action in ("p", "n") and feedback is None:
        answer("Practice feedback is unavailable.")
        return "refused"
    if action == "n":
        call("sendMessage", {"chat_id": chat, "text": REASON_PROMPT + cq["data"],
                             "reply_markup": {"force_reply": True}})
        answer("Reply with your reason.")
        return "reason_requested"
    approval_id = None
    try:
        if action == "p":
            feedback(cid, True)
            outcome = "feedback"
        else:
            approval_id = decide(cid, action == "a")
            outcome = "approved" if action == "a" else "rejected"
    except ValueError as exc:   # e.g. no longer in review, expired
        answer(str(exc)[:190] or "Cannot decide this post.")
        outcome = "refused"
    else:
        answer({"p": "Feedback recorded.", "a": "Approved. It will be scheduled.", "r": "Rejected."}[action])
    try:  # single use: remove the buttons either way
        call("editMessageReplyMarkup", {"chat_id": chat, "message_id": msg.get("message_id"),
                                        "reply_markup": {"inline_keyboard": []}})
    except Exception:
        pass
    if outcome == "rejected" and approval_id:
        fields = {"chat_id": chat, "text": REJECT_REASON_PROMPT + sign("reason", approval_id, tok),
                  "reply_markup": {"force_reply": True}}
        if msg.get("message_id"):
            fields["reply_parameters"] = {"message_id": msg["message_id"], "allow_sending_without_reply": True}
        call("sendMessage", fields)
    return outcome


def _record_reason_reply(msg: dict, record_reason: Callable[[str, str], None], call: Callable) -> None:
    owner, token = _owner(), _token()
    if not owner or not token or any(str((msg.get(field) or {}).get("id") or "") != owner for field in ("chat", "from")):
        return
    reply = msg.get("reply_to_message") or {}
    prompt = reply.get("text") or ""
    if not (reply.get("from") or {}).get("is_bot") or not prompt.startswith(REJECT_REASON_PROMPT):
        return
    data = prompt.removeprefix(REJECT_REASON_PROMPT)
    try:
        aid = str(uuid.UUID(data.split(":")[2]))
    except (IndexError, ValueError):
        return
    if not hmac.compare_digest(sign("reason", aid, token), data):
        return
    try:
        record_reason(aid, msg.get("text") or "")
    except ValueError as exc:
        text = str(exc)
    except Exception:
        text = "Could not save the reason. Reply again to retry."
    else:
        text = "Saved to Brands → Lessons."
    call("sendMessage", {"chat_id": owner, "text": text})


# ------------------------------------------------------------------ poller
class Poller:
    def __init__(self, decide: Callable[[str, bool], str | None], call: Callable = _call, *,
                 record_reason=None, feedback=None):
        self.decide, self.call, self.offset = decide, call, None
        self.record_reason = record_reason
        self.feedback = feedback
        self._stop = threading.Event()

    def _feedback_reply(self, msg: dict) -> None:
        owner = _owner()
        if not self.feedback or not owner or any(
            str((msg.get(field) or {}).get("id") or "") != owner for field in ("chat", "from")
        ):
            return
        reply = msg.get("reply_to_message") or {}
        prompt = reply.get("text") or ""
        if not (reply.get("from") or {}).get("is_bot") or not prompt.startswith(REASON_PROMPT):
            return
        parsed = verify(prompt.removeprefix(REASON_PROMPT), _token())
        if not parsed or parsed[0] != "n":
            return
        try:
            self.feedback(parsed[1], False, msg.get("text") or "")
        except ValueError as exc:
            text = str(exc)
        else:
            text = "Feedback recorded."
        self.call("sendMessage", {"chat_id": owner, "text": text})

    def once(self, timeout: int = 25) -> int:
        fields = {"timeout": timeout, "allowed_updates": ["callback_query", "message"]}
        if self.offset is not None:
            fields["offset"] = self.offset
        updates = self.call("getUpdates", fields, None, timeout + 10) or []
        for u in updates:
            self.offset = int(u.get("update_id", 0)) + 1
            cq = u.get("callback_query")
            if cq and str(cq.get("data") or "").startswith(PREFIX + ":"):
                log.info("telegram approval: %s", handle_callback(
                    cq, decide=self.decide, feedback=self.feedback, call=self.call))
            elif u.get("message"):
                message = u["message"]
                if self.record_reason:
                    _record_reason_reply(message, self.record_reason, self.call)
                self._feedback_reply(message)
        return len(updates)

    def run(self) -> None:
        backoff = 5
        while not self._stop.is_set():
            try:
                self.once()
                backoff = 5
            except Exception as exc:   # 409 = another consumer; network blips
                log.warning("telegram poller: %s", str(exc)[:120])
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 300)

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.run, name="tgapprove", daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()
