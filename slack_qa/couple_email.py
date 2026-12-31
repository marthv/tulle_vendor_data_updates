"""An email to one couple, drafted on request and sent only on Approve (BOT_OPEN=1). The rating-reply machinery
(detractor.Replies) with its own prompt, store, buttons, send switch and endpoint. The couple's address never reaches
the bot's card or disk: Xano looks it up from the account id at send time."""
from __future__ import annotations

import logging
import re
import time

import config
import reports
import sanitize
from detractor import (ACT_APPROVE, Replies, ReplyStore, SCHEMA, SIGNATURE, XanoSender, check_draft, layout, now_iso,
                       unslack, _RULES)

log = logging.getLogger("slack_qa.couple_email")
ACT_EM_APPROVE, ACT_EM_CHANGE, ACT_EM_REJECT = "tb_em_approve", "tb_em_change", "tb_em_reject"
DAY_S = 86400

SYSTEM = """You write ONE short plain-text email from Des at Tulle Together to a couple with an account. Tulle Together \
shows couples real wedding vendor pricing, much of it from vendors' pricing PDFs. The team member says what the email \
is about. Start with "Hi,", say it plainly, and end with exactly this signature on its own line: """ + SIGNATURE + """
Claim only what the team member or the thread states. Add no new promise unless the request states it. Under 100 words.

""" + _RULES


class CoupleSender(XanoSender):
    def configured(self) -> bool:
        return bool(config.couple_mail_url() and config.couple_mail_secret())

    def send(self, user_id: int, subject: str, body: str, mode: str, test_to: str) -> tuple[str, str]:
        import requests
        post = self._post or requests.post
        try:
            r = post(config.couple_mail_url(), timeout=30,
                     json={"secret": config.couple_mail_secret(), "user_id": user_id, "subject": subject, "body": body,
                           "mode": mode, "test_to": test_to})
        except requests.ConnectTimeout:
            return "refused", "Xano could not be reached"
        except requests.RequestException as e:
            return "unknown", f"no answer ({type(e).__name__})"
        try:
            data = r.json()
        except ValueError:
            data = {}
        msg = sanitize.scrub_text(str(data.get("message") or ""))[:200]
        if 400 <= r.status_code < 500:
            return "refused", msg or f"HTTP {r.status_code}"
        if r.status_code != 200 or data.get("outcome") not in ("sent", "refused"):
            return "unknown", msg or f"HTTP {r.status_code}"
        return data["outcome"], msg or str(data.get("status") or "")


class _Sender:
    """The reply class sends by its record key; this turns that key back into the account id."""

    def __init__(self, owner, inner):
        self.owner, self.inner = owner, inner

    def configured(self) -> bool:
        return self.inner.configured()

    def send(self, key: int, subject: str, body: str, mode: str, test_to: str) -> tuple[str, str]:
        rec = self.owner.store.get(str(key)) or {}
        return self.inner.send(int(rec["uid"]), subject, body, mode, test_to)


class Emails(Replies):
    ACTS = (ACT_EM_APPROVE, ACT_EM_CHANGE, ACT_EM_REJECT)
    TAG = "em"
    TWO_BUTTONS = False
    SEND_SWITCH = "COUPLE_EMAIL_SEND"

    def __init__(self, slack, claude=None, state=None, limiter=None, store=None, sender=None):
        if store is None:
            root = config.state_dir() / "couple_email"
            root.mkdir(parents=True, exist_ok=True)
            store = ReplyStore(root)
        super().__init__(slack, claude=claude, state=state, limiter=limiter, store=store)
        self.sender = _Sender(self, sender or CoupleSender())

    def mode(self) -> str:
        return config.couple_send_mode()

    def on(self) -> bool:
        return config.bot_open()

    def title(self, rec: dict) -> str:
        return f"Draft email to account {rec['uid']}"

    def notice(self, rec: dict) -> str:
        return self.title(rec)

    def write_draft(self, meta: dict, channel: str, thread: str, current: tuple | None = None,
                    instruction: str = "", words: str = "", name: str = "") -> tuple[str, str] | None:
        """Change: the couple-email prompt, with no rating context at all."""
        return self.write(meta, instruction, "", current=current)

    def words_of(self, rid: str) -> str:
        return ""

    def _done_text(self, rec: dict) -> str:
        if rec.get("status") == "sent":
            return "That email was already sent. One send per draft; ask for a new one in a new thread."
        return ("A send was started and I don't know whether it went: check the hello@ inbox for the copy. "
                "I won't send it again.")

    def click(self, aid: str, value: str, user: str, channel: str, msg_ts: str, thread: str | None) -> str:
        aid = aid.replace("tb_em_", "tb_dr_")               # the parent knows its own three actions
        rid = str(value or "").partition("|")[0]
        if aid == ACT_APPROVE and user in config.reply_approvers() and config.bot_open():
            rec = self.store.get(rid)
            if rec and self.mode() == "live" and self._sent_today(rec):
                self.slack.post_ephemeral(channel, user, "That account already got an email from me in the last 24 hours. "
                                                         "Nothing was sent.", thread_ts=thread)
                return "email:too-soon"
        return super().click(aid, value, user, channel, msg_ts, thread)

    def _sent_today(self, rec: dict) -> bool:
        from datetime import datetime
        now = time.time()
        for r in self.store._load().values():
            if (r.get("uid") == rec.get("uid") and r.get("rid") != rec.get("rid") and r.get("mode") == "live"
                    and r.get("status") in ("sent", "sending", "unknown")
                    and now - datetime.fromisoformat(r["at"]).timestamp() < DAY_S):
                return True
        return False

    def draft(self, channel: str, thread: str, uid: int, about: str, context: str, email: str = "") -> str:
        """Post a draft card in the thread. One draft record per thread."""
        mode = self.mode()
        if reports.is_internal(uid, email) and mode == "live":
            self.say(channel, thread, "That's a team or test account, so I'm not drafting an email while sending is live.")
            return "email:internal"
        rid = re.sub(r"\D", "", str(thread))
        rec = self.store.get(rid)
        if rec and self._done(rec):
            self.say(channel, thread, self._done_text(rec))
            return "email:already-done"
        meta = {"rid": rid, "uid": int(uid), "made_in": mode, "score": 0, "channel": channel, "thread": thread,
                "page": "", "cohort": "free"}
        draft = self.write(meta, about, context)
        if draft is None:
            return "email:no-draft"

        def create(old):
            version = int((old or {}).get("version", 0)) + 1
            return dict(meta, subject=draft[0], body=draft[1], version=version, status="drafted", edited=False,
                        history=(old or {}).get("history", []) + [{"action": "drafted", "at": now_iso(),
                                                                   "version": version}]), None
        rec, _ = self.store.update(rid, create)
        self.post_card(rec)
        return "email:drafted"

    def write(self, meta: dict, about: str, context: str, current: tuple | None = None) -> tuple[str, str] | None:
        if self.state is not None and self.state.over_budget():
            self.say(meta["channel"], meta["thread"], "I've hit today's spending cap, so I can't write a draft until tomorrow (UTC).")
            return None
        if current:
            user = (f"<current_draft>\nSubject: {current[0]}\n\n{current[1]}\n</current_draft>\n"
                    f"<change_request>\n{sanitize.scrub_text(about)[:1000]}\n</change_request>\n"
                    "Rewrite the draft as asked, keeping every rule.")
        else:
            user = (f"<team_request>\n{sanitize.scrub_text(unslack(about))[:1000]}\n</team_request>\n"
                    f"<thread>\n{sanitize.scrub_text(unslack(context))[:2000] or '(nothing else)'}\n</thread>")
        problems: list[str] = []
        for _ in range(3):
            ask = user + (f"\n\nYour last draft was refused because {'; '.join(problems)}. Write it again without that."
                          if problems else "")
            try:
                data, usd = self.claude.draft_reply(SYSTEM, ask, SCHEMA)
            except Exception:  # noqa: BLE001
                log.exception("draft call failed")
                self.say(meta["channel"], meta["thread"], "I couldn't write a draft just now. Ask me again in a minute.")
                return None
            if self.state is not None:
                self.state.add_spend(usd)
            s, b = str(data.get("subject") or "").strip(), layout(data.get("body"))
            problems = check_draft(s, b)
            if not problems:
                return s, b
        self.say(meta["channel"], meta["thread"], "I couldn't write a draft that keeps the email rules ("
                 + "; ".join(problems) + "). Nothing was sent.")
        return None


def on_thread_message(emails: Emails, ev: dict, bot_uid: str | None) -> str | None:
    """New wording for a draft somebody pressed Change on. None = not that."""
    channel, ts, thread, user = ev.get("channel"), ev.get("ts"), ev.get("thread_ts"), ev.get("user")
    if not channel or not thread or thread == ts or not user or user == bot_uid or ev.get("bot_id"):
        return None
    if ev.get("subtype") not in (None, "thread_broadcast") or user not in config.reply_approvers():
        return None
    raw = ev.get("text") or ""
    if ev.get("type") == "message" and bot_uid and f"<@{bot_uid}" in raw:
        return None                              # the app_mention event for the same message handles it
    waiting = emails.store.find_changing(channel, thread, user)
    if not waiting:
        return None
    text = re.sub(rf"<@{re.escape(bot_uid)}(?:\|[^>]*)?>", " ", raw) if bot_uid else raw
    if re.search(r"<@[UW][A-Z0-9]+", text):
        return None
    return emails.change_text(waiting, unslack(text))
