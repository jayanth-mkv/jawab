"""The demo business: a corrugated box supplier in Indore, and the facts its owner starts with."""

from __future__ import annotations

from app.store import new_id, now, store

PROFILE = {
    "name": "Sharma Packaging",
    "kind": "packaging supplier",
    "owner": "Ritu Sharma",
    "initials": "SP",
    "city": "Indore",
    "area": "Sanwer Road",
    "address": "Plot 27, Sector C, Sanwer Road Industrial Area, Indore, Madhya Pradesh 452015",
    "phone": "+91 731 400 1234",
    "hours": "Monday to Saturday 9am to 7pm, closed Sunday",
    "about": "Corrugated boxes and printed cartons for food, pharma and e-commerce brands across Madhya Pradesh and Chhattisgarh.",
}

# Payment and credit terms are left out on purpose: "thirty days' credit on a first order?" is the question
# Jawab must not guess, and the owner answers it by voice note in the demo.
SEED_FACTS = [
    ("What are your working hours?", "Monday to Saturday 9am to 7pm. Closed on Sunday."),
    ("What do you make?", "3-ply and 5-ply corrugated boxes, printed cartons, and food-grade laminated boxes."),
    ("What is the minimum order?", "500 boxes for plain boxes and 1,000 boxes for printed boxes."),
    ("What is the price of a 3-ply box?", "A standard 12x10x8 inch 3-ply box is about 18 to 22 rupees, depending on paper and quantity."),
    ("What is the price of a 5-ply box?", "A standard 18x12x12 inch 5-ply box is about 45 to 55 rupees."),
    ("How much does printing cost?", "Printing adds about 3 to 6 rupees per box, depending on the number of colours."),
    ("Do you deliver outside Indore?", "Yes, across Madhya Pradesh and Chhattisgarh, including Bhopal, Ujjain and Raipur. Transport is charged at actuals."),
    ("How long does an order take?", "5 to 7 working days after the artwork is approved."),
    ("Can I get a sample?", "Yes, one sample box is free. The buyer pays the courier charge."),
    ("Do you give a GST bill?", "Yes, every order comes with a GST invoice."),
    ("Where is the factory?", "Plot 27, Sector C, Sanwer Road Industrial Area, Indore."),
]


async def seed() -> None:
    """Reset the demo to the owner's starting facts, no gaps and no orders."""
    await store.clear()
    for q, a in SEED_FACTS:
        await store.put_fact({
            "id": new_id(), "question": q, "answer": a, "answer_hi": "",
            "source": "owner (setup)", "status": "confirmed", "published": True,
            "gap_id": None, "created_at": now(),
        })
