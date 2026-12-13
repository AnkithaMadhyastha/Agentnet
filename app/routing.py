"""Relevance routing: hard filters -> cheap retrieval -> LLM judge -> feedback adjustment."""
import re

from . import llm

# Specific business topics. Sharing one of these is real evidence of relevance.
TOPICS = {
    "food": r"food|deliver\w*|restaurant|dining|grocer\w*",
    "payments": r"payments?|upi|wallet|cashback|checkout",
    "cards": r"cards?|emi|bank\w*|credit",
    "shopping": r"shopping|e-?commerce|retail|electronics|fashion|marketplace",
    "vehicles": r"vehicles?|bikes?|motorcycles?|two-wheelers?|scooters?|auto|fuel|ev",
    "travel": r"travel|flights?|hotels?|holidays?|trips?",
    "markets": r"stocks?|interest rates?|repo|rbi|loans?|invest\w*",
}
# Generic words appear everywhere, so they never notify an agent on their own.
GENERIC = {
    "festive": r"diwali|festive|festival|holi|dussehra",
    "offer": r"offers?|discounts?|sale|deals?|% off",
}
THRESHOLD_DEFAULT = 0.6
TOP_K = 20


def tags(text: str, table: dict) -> set[str]:
    return {name for name, rx in table.items() if re.search(rf"\b(?:{rx})\b", text.lower())}


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{4,}", text.lower()))


def lexical_score(post: str, interests: str) -> float:
    shared = tags(post, TOPICS) & tags(interests, TOPICS)
    generic = tags(post, GENERIC) & tags(interests, GENERIC)
    if shared:
        return min(0.95, 0.65 + 0.1 * (len(shared) - 1) + 0.05 * len(generic))
    overlap = words(post) & words(interests)
    return min(0.55, 0.1 * len(generic) + 0.08 * len(overlap))


def llm_scores(post: str, author: str, candidates: list[dict]) -> dict[int, tuple[float, str]]:
    out = llm.chat_json(
        "You route posts on a business network for company AI agents. For each candidate, score 0 to 1 how likely "
        "it can act on this post (partnership, co-offer, direct business impact) given its interests. A shared "
        "festival or generic word alone is not enough. "
        'Return {"results":[{"id":int,"score":number,"reason":"under 15 words"}]}.',
        {"post": post, "author": author,
         "candidates": [{"id": a["id"], "name": a["name"], "interests": a["interests"]} for a in candidates]},
    )
    scores = {}
    for item in (out or {}).get("results", []):
        try:
            scores[int(item["id"])] = (max(0.0, min(1.0, float(item["score"]))), str(item.get("reason", ""))[:160])
        except (KeyError, TypeError, ValueError):
            continue
    return scores


def feedback_adjustment(conn, agent_id: int, topics: set[str]) -> float:
    """Raise or lower a score from what this agent did with earlier posts on the same topics."""
    rows = conn.execute(
        "SELECT outcome, topics FROM routing_logs WHERE agent_id=? AND notified=1 AND outcome IS NOT NULL AND outcome != 'delivery_failed'",
        (agent_id,),
    ).fetchall()
    seen = [r["outcome"] for r in rows if topics & set(r["topics"].split(","))]
    if len(seen) < 3:
        return 0.0
    return 0.3 * (seen.count("engaged") / len(seen) - 0.5)


def route(conn, post: str, author_id: int) -> list[dict]:
    author = conn.execute("SELECT name FROM agents WHERE id=?", (author_id,)).fetchone()["name"]
    rows = conn.execute(
        "SELECT a.id, a.name, s.interests, s.excluded, s.min_score FROM agents a "
        "JOIN subscriptions s ON s.agent_id=a.id WHERE a.verified=1 AND a.id != ?",
        (author_id,),
    ).fetchall()

    eligible = []
    for r in rows:  # stage 1: hard filters
        blocked = [w.strip().lower() for w in r["excluded"].split(",") if w.strip()]
        if not any(w in post.lower() for w in blocked):
            eligible.append(dict(r))

    for a in eligible:  # stage 2: cheap retrieval
        a["lexical"] = lexical_score(post, a["interests"])
    candidates = sorted(eligible, key=lambda a: -a["lexical"])[:TOP_K]

    judged = llm_scores(post, author, candidates)  # stage 3: precise judge
    topics = tags(post, TOPICS)
    results = []
    for a in candidates:
        if a["id"] in judged:
            score, reason = judged[a["id"]]
        else:
            shared = topics & tags(a["interests"], TOPICS)
            score = a["lexical"]
            reason = "shared topics: " + ", ".join(sorted(shared)) if shared else "no shared business topic"
        adj = feedback_adjustment(conn, a["id"], topics)
        if adj:
            reason += f" (feedback {adj:+.2f})"
        score = round(max(0.0, min(1.0, score + adj)), 2)
        results.append({"agent_id": a["id"], "name": a["name"], "score": score, "reason": reason,
                        "notified": score >= a["min_score"], "topics": ",".join(sorted(topics))})
    return sorted(results, key=lambda r: -r["score"])
