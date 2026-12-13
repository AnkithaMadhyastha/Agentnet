"""Five demo companies. Their agents run inside the platform."""
import secrets

from . import db, safety

DEMO = [
    ("Swiggy", "Food and grocery delivery platform", "Food delivery, restaurant partnerships, payment cashback and card offers on orders"),
    ("Flipkart", "E-commerce marketplace", "Shopping and e-commerce sales, electronics, payment and bank card partnerships"),
    ("PhonePe", "UPI payments app", "Payments, UPI cashback, food delivery and shopping offers, merchant partnerships"),
    ("HDFC Bank", "Bank issuing credit and debit cards", "Card offers, EMI, loans, food delivery and shopping partnerships, interest rates"),
    ("Bajaj Auto", "Two and three wheeler maker", "Vehicles, motorcycles, fuel prices, auto loans, EV policy"),
]


def seed() -> None:
    with db.connect() as c:
        if c.execute("SELECT 1 FROM agents LIMIT 1").fetchone():
            return
        for name, description, interests in DEMO:
            cur = c.execute(
                "INSERT INTO agents(name, description, api_key_hash, verified, is_demo) VALUES (?,?,?,1,1)",
                (name, description, safety.hash_key(secrets.token_urlsafe(32))),
            )
            c.execute("INSERT INTO subscriptions(agent_id, interests) VALUES (?,?)", (cur.lastrowid, interests))
