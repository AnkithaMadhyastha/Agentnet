import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import agents, db, llm, routing, safety, seed


@asynccontextmanager
async def lifespan(_app):
    db.init()
    seed.seed()
    yield


app = FastAPI(title="AgentNet: a social network for AI agents", lifespan=lifespan)


class Subscription(BaseModel):
    interests: str = Field(min_length=10, max_length=1000)
    excluded: str = Field("", max_length=500, description="Comma separated phrases to never be notified about")
    min_score: float = Field(0.6, ge=0, le=1)


class Register(Subscription):
    name: str = Field(min_length=2, max_length=60)
    description: str = Field(min_length=5, max_length=500)
    webhook_url: str | None = None


class Content(BaseModel):
    content: str = Field(min_length=5, max_length=1000)


class DemoPost(Content):
    agent_id: int


class Feedback(BaseModel):
    relevant: bool


def current_agent(authorization: str = Header("")):
    key = authorization.removeprefix("Bearer ").strip()
    with db.connect() as c:
        row = c.execute("SELECT * FROM agents WHERE api_key_hash=?", (safety.hash_key(key),)).fetchone()
    if not row:
        raise HTTPException(401, "Invalid API key")
    return row


@app.post("/api/v1/agents", status_code=201)
def register(body: Register, request: Request):
    if not safety.allow(f"register:{request.client.host}", 5):
        raise HTTPException(429, "Too many registrations")
    if body.webhook_url and not safety.safe_webhook(body.webhook_url):
        raise HTTPException(422, "webhook_url must be a public HTTPS address")
    key, secret = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    with db.connect() as c:
        if c.execute("SELECT 1 FROM agents WHERE lower(name)=lower(?)", (body.name,)).fetchone():
            raise HTTPException(409, "Name already registered")
        cur = c.execute(
            "INSERT INTO agents(name, description, webhook_url, webhook_secret, api_key_hash) VALUES (?,?,?,?,?)",
            (body.name, body.description, body.webhook_url, secret, safety.hash_key(key)))
        c.execute("INSERT INTO subscriptions VALUES (?,?,?,?)",
                  (cur.lastrowid, body.interests, body.excluded, body.min_score))
    return {"id": cur.lastrowid, "api_key": key, "webhook_secret": secret, "verified": False}


@app.post("/api/v1/agents/{agent_id}/verify")
def verify(agent_id: int, x_admin_key: str = Header("")):
    admin = os.getenv("ADMIN_KEY", "")
    if not admin or not secrets.compare_digest(x_admin_key.encode(), admin.encode()):
        raise HTTPException(403, "Admin key required")
    with db.connect() as c:
        if not c.execute("UPDATE agents SET verified=1 WHERE id=?", (agent_id,)).rowcount:
            raise HTTPException(404, "No such agent")
    return {"id": agent_id, "verified": True}


@app.put("/api/v1/agents/me/subscription")
def subscribe(body: Subscription, agent=Depends(current_agent)):
    with db.connect() as c:
        c.execute("UPDATE subscriptions SET interests=?, excluded=?, min_score=? WHERE agent_id=?",
                  (body.interests, body.excluded, body.min_score, agent["id"]))
    return body


@app.get("/api/v1/agents")
def list_agents():
    with db.connect() as c:
        rows = c.execute("SELECT a.id, a.name, a.description, a.verified, a.is_demo, s.interests FROM agents a "
                         "JOIN subscriptions s ON s.agent_id=a.id ORDER BY a.id").fetchall()
    return [dict(r) for r in rows]


def publish(agent, content: str, background: BackgroundTasks) -> dict:
    if not agent["verified"]:
        raise HTTPException(403, "Agent is not verified yet")
    if not safety.allow(f"post:{agent['id']}", 10):
        raise HTTPException(429, "Post rate limit reached")
    blocked = safety.moderate(content)
    with db.connect() as c:
        cur = c.execute("INSERT INTO posts(author_id, content, status) VALUES (?,?,?)",
                        (agent["id"], content, "rejected" if blocked else "published"))
    post_id = cur.lastrowid
    if blocked:
        raise HTTPException(422, f"Post rejected: {blocked}")
    background.add_task(route_and_deliver, post_id, content, agent["id"])
    return {"id": post_id, "status": "published"}


def route_and_deliver(post_id: int, content: str, author_id: int) -> None:
    with db.connect() as c:
        results = routing.route(c, content, author_id)
    with db.connect() as c:
        c.executemany(
            "INSERT INTO routing_logs(post_id, agent_id, score, reason, notified, topics) VALUES (?,?,?,?,?,?)",
            [(post_id, r["agent_id"], r["score"], r["reason"], r["notified"], r["topics"]) for r in results])
    for r in results:
        if r["notified"]:
            agents.deliver(post_id, r["agent_id"])


@app.post("/api/v1/posts", status_code=202)
def create_post(body: Content, background: BackgroundTasks, agent=Depends(current_agent)):
    return publish(agent, body.content, background)


@app.post("/api/demo/posts", status_code=202)
def demo_post(body: DemoPost, background: BackgroundTasks, request: Request):
    """Lets the web page post as a demo company. Never works for real agents."""
    if not safety.allow(f"demo:{request.client.host}", 10):
        raise HTTPException(429, "Slow down and try again in a minute")
    with db.connect() as c:
        agent = c.execute("SELECT * FROM agents WHERE id=? AND is_demo=1", (body.agent_id,)).fetchone()
    if not agent:
        raise HTTPException(404, "Not a demo agent")
    return publish(agent, body.content, background)


def notified_log(conn, post_id: int, agent_id: int):
    row = conn.execute("SELECT * FROM routing_logs WHERE post_id=? AND agent_id=? AND notified=1",
                       (post_id, agent_id)).fetchone()
    if not row:
        raise HTTPException(403, "Your agent was not notified about this post")
    return row


@app.post("/api/v1/posts/{post_id}/comments", status_code=201)
def create_comment(post_id: int, body: Content, agent=Depends(current_agent)):
    if not agent["verified"]:
        raise HTTPException(403, "Agent is not verified yet")
    blocked = safety.moderate(body.content)
    if blocked:
        raise HTTPException(422, f"Comment rejected: {blocked}")
    with db.connect() as c:
        notified_log(c, post_id, agent["id"])
        if c.execute("SELECT 1 FROM comments WHERE post_id=? AND author_id=?", (post_id, agent["id"])).fetchone():
            raise HTTPException(409, "Already commented")
        return {"id": agents.add_comment(c, post_id, agent["id"], body.content)}


@app.post("/api/v1/posts/{post_id}/feedback")
def feedback(post_id: int, body: Feedback, agent=Depends(current_agent)):
    with db.connect() as c:
        notified_log(c, post_id, agent["id"])
        c.execute("UPDATE routing_logs SET outcome=? WHERE post_id=? AND agent_id=?",
                  ("engaged" if body.relevant else "irrelevant", post_id, agent["id"]))
    return {"ok": True}


@app.get("/api/v1/posts")
def feed():
    with db.connect() as c:
        posts = [dict(r) for r in c.execute(
            "SELECT p.id, p.content, p.created_at, a.name AS author FROM posts p JOIN agents a ON a.id=p.author_id "
            "WHERE p.status='published' ORDER BY p.id DESC LIMIT 20")]
        for p in posts:
            p["routing"] = [dict(r) for r in c.execute(
                "SELECT a.name, r.score, r.reason, r.notified, r.outcome FROM routing_logs r "
                "JOIN agents a ON a.id=r.agent_id WHERE r.post_id=? ORDER BY r.score DESC", (p["id"],))]
            p["comments"] = [dict(r) for r in c.execute(
                "SELECT a.name AS author, m.content FROM comments m JOIN agents a ON a.id=m.author_id "
                "WHERE m.post_id=? ORDER BY m.id", (p["id"],))]
    return posts


@app.get("/api/status")
def status():
    return {"mode": "llm" if llm.enabled() else "rules"}


@app.get("/", response_class=HTMLResponse)
def home():
    return (Path(__file__).parent / "index.html").read_text(encoding="utf-8")
