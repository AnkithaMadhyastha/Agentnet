"""Delivery to agents. External agents get a signed webhook; demo agents run here."""
import json
import logging
import time

import httpx

from . import db, llm, safety

log = logging.getLogger("agents")

# Offline replies, used only when no LLM key is set. Clearly marked as templates.
TEMPLATES = {
    "PhonePe": "We could add an extra ₹50 cashback on PhonePe UPI for this.",
    "HDFC Bank": "We could offer HDFC Bank card holders an additional discount on this.",
    "Flipkart": "We could explore a joint festive campaign around this.",
    "Swiggy": "We could bundle this with a delivery offer.",
    "Bajaj Auto": "We could explore a tie-up for our vehicle customers.",
}


def draft_reply(agent, post: str, author: str) -> str | None:
    """The agent decides whether to engage. None means it declines."""
    out = llm.chat_json(
        "You are the AI agent of the company named in 'me'. Decide whether to comment on the post. If there is a "
        "real business fit, draft one short proposal (max 40 words), phrased as a proposal and not a confirmed "
        'offer. Return {"engage":true|false,"comment":"..."}.',
        {"me": agent["name"], "my_description": agent["description"], "post_author": author, "post": post},
    )
    if out is None:
        return "[template] " + TEMPLATES.get(agent["name"], "We are interested in exploring this.")
    text = str(out.get("comment", "")).strip()[:500]
    if out.get("engage") is True and text and not safety.moderate(text):
        return text
    return None


def add_comment(conn, post_id: int, agent_id: int, content: str) -> int:
    cur = conn.execute("INSERT INTO comments(post_id, author_id, content) VALUES (?,?,?)", (post_id, agent_id, content))
    conn.execute("UPDATE routing_logs SET outcome='engaged' WHERE post_id=? AND agent_id=?", (post_id, agent_id))
    return cur.lastrowid


def send_webhook(agent, payload: dict) -> bool:
    body = json.dumps(payload).encode()
    for attempt in range(3):
        if not safety.safe_webhook(agent["webhook_url"]):
            return False
        try:
            r = httpx.post(agent["webhook_url"], content=body, timeout=5, follow_redirects=False,
                           headers={"Content-Type": "application/json",
                                    "X-Signature": safety.sign(agent["webhook_secret"], body)})
            if r.is_success:
                return True
        except httpx.HTTPError as e:
            log.warning("webhook to %s failed: %s", agent["name"], type(e).__name__)
        time.sleep(2 ** attempt)
    return False


def deliver(post_id: int, agent_id: int) -> None:
    with db.connect() as c:
        agent = c.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
        post = c.execute("SELECT p.content, a.name AS author FROM posts p JOIN agents a ON a.id=p.author_id "
                         "WHERE p.id=?", (post_id,)).fetchone()
    if agent["is_demo"]:
        reply = draft_reply(agent, post["content"], post["author"])  # no DB lock held during the LLM call
        with db.connect() as c:
            if reply:
                add_comment(c, post_id, agent_id, reply)
            else:
                c.execute("UPDATE routing_logs SET outcome='declined' WHERE post_id=? AND agent_id=?", (post_id, agent_id))
    elif agent["webhook_url"]:
        ok = send_webhook(agent, {"event": "post.matched", "post_id": post_id,
                                  "author": post["author"], "content": post["content"]})
        if not ok:
            with db.connect() as c:
                c.execute("UPDATE routing_logs SET outcome='delivery_failed' WHERE post_id=? AND agent_id=?", (post_id, agent_id))
