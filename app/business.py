"""Businesses Jawab answers for.

A business is a profile (stored in Firestore at businesses/{id}) plus the facts its owner confirmed.
Everything business-specific -- the voice agent's instructions, the order or booking it takes, the public
website and the demo pages -- is derived from the profile, so a new business is a new profile, not new code.

Three ready-made businesses are included for the demo; Sharma Packaging is the default.
"""

from __future__ import annotations

from typing import Any

from app.store import new_id, now, store

# Profile fields (all strings unless noted):
#   name, kind (what it is, for the agent), kind_short (one word for the UI), owner, owner_title (how staff and
#   callers refer to the owner), language (what Jawab speaks by default, e.g. "Hindi"), initials, city, area, address, phone, hours, about, emoji, schema_type
#   (schema.org type for the website), caller_role, order_noun ("order" / "appointment"),
#   order_needed / order_optional (what to collect), order_followup (what the owner confirms on the callback),
#   order_labels (dict: field -> label on the owner app), chips (list of demo questions for /call),
#   owner_hint (example answer on the owner app).
TEMPLATES: dict[str, dict[str, Any]] = {
    "sharma-packaging-indore": {
        "profile": {
            "name": "Sharma Packaging", "kind": "corrugated box and packaging supplier", "kind_short": "supplier",
            "owner": "Ritu Sharma", "owner_title": "Ritu ji", "initials": "SP",
            "city": "Indore", "area": "Sanwer Road",
            "address": "Plot 27, Sector C, Sanwer Road Industrial Area, Indore, Madhya Pradesh 452015",
            "phone": "+91 731 400 1234", "hours": "Monday to Saturday 9am to 7pm, closed Sunday",
            "about": "Corrugated boxes and printed cartons for food, pharma and e-commerce brands across Madhya Pradesh and Chhattisgarh.",
            "emoji": "📦", "schema_type": "LocalBusiness", "language": "Hindi", "caller_role": "buyer", "order_noun": "order",
            "order_needed": "product, quantity, delivery city, and a callback number",
            "order_optional": "size or printing details, date needed by, their name or company",
            "order_followup": "confirm the price and dispatch",
            "order_labels": {"item": "Product", "place": "Delivery", "when": "Needed by", "customer": "Buyer"},
            "chips": [
                {"label": "Raipur delivery? Minimum?", "ask": "Raipur tak delivery karte ho? Printed box ka minimum order kitna hai?"},
                {"label": "Place an order", "ask": "Mujhe 5,000 printed 3-ply boxes chahiye, Raipur delivery, 20 December tak. Order likh lijiye."},
                {"label": "30 days' credit?", "ask": "Pehla order hai. Kya 30 din ka credit milega?", "unknown": True},
                {"label": "Nagpur delivery?", "ask": "Kya aap Nagpur tak delivery karte ho?", "unknown": True},
            ],
            "owner_hint": "Pehle order pe aadha advance, aadha dispatch se pehle. Teen order ke baad 30 din ka credit.",
        },
        # Payment and credit terms are left out on purpose: that is the question Jawab must not guess.
        "facts": [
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
        ],
    },
    "sweet-crumbs-indore": {
        "profile": {
            "name": "Sweet Crumbs Bakery", "kind": "neighbourhood bakery", "kind_short": "bakery",
            "owner": "Anita Jain", "owner_title": "Anita ji", "initials": "SC",
            "city": "Indore", "area": "Vijay Nagar",
            "address": "Shop 14, Scheme 54, Vijay Nagar, Indore, Madhya Pradesh 452010",
            "phone": "+91 731 400 5678", "hours": "Monday to Saturday 9am to 9pm, Sunday 10am to 6pm",
            "about": "Family-run bakery known for fresh cakes, eggless options and custom birthday cakes.",
            "emoji": "🎂", "schema_type": "Bakery", "language": "Hindi", "caller_role": "customer", "order_noun": "order",
            "order_needed": "what they want, how much, pickup or delivery address, date and time, and a callback number",
            "order_optional": "flavour, message on the cake, eggless or not, their name",
            "order_followup": "confirm the order and the total",
            "order_labels": {"item": "Item", "place": "Pickup / delivery", "when": "For", "customer": "Customer"},
            "chips": [
                {"label": "Eggless cake price?", "ask": "Eggless cake milta hai? Ek kilo kitne ka hai?"},
                {"label": "Order a cake", "ask": "Kal shaam chhe baje ke liye do kilo chocolate cake chahiye, eggless. Order likh lijiye."},
                {"label": "Sunday delivery to Palasia?", "ask": "Sunday ko Palasia mein delivery karte ho?", "unknown": True},
                {"label": "Sugar-free cake?", "ask": "Sugar-free cake banate ho?", "unknown": True},
            ],
            "owner_hint": "Haan, Sunday ko Palasia delivery karte hain, gyarah se paanch baje, assi rupaye charge.",
        },
        "facts": [
            ("What are your opening hours?", "Monday to Saturday 9am to 9pm, and Sunday 10am to 6pm."),
            ("Do you make eggless cakes?", "Yes. Every cake on our menu is available eggless at no extra cost."),
            ("How much does a cake cost?", "Half-kilo cakes start at 450 rupees and one-kilo cakes start at 650 rupees. Designer cakes are priced on request."),
            ("Do you make custom birthday cakes?", "Yes. Custom and photo cakes need at least 24 hours' notice."),
            ("Where is the shop?", "Shop 14, Scheme 54, Vijay Nagar, Indore."),
            ("Do you deliver?", "Yes, we deliver within Vijay Nagar. The delivery fee is 50 rupees."),
            ("How can I pay?", "We accept UPI, cards and cash."),
        ],
    },
    "city-care-clinic-indore": {
        "profile": {
            "name": "City Care Clinic", "kind": "family medical clinic", "kind_short": "clinic",
            "owner": "Dr. Arvind Mehta", "owner_title": "Dr. Mehta", "initials": "CC",
            "city": "Indore", "area": "Palasia",
            "address": "2nd floor, Apollo Square, Old Palasia, Indore, Madhya Pradesh 452001",
            "phone": "+91 731 400 9012", "hours": "Monday to Saturday 10am to 1pm and 5pm to 8pm, closed Sunday",
            "about": "Family physician, child specialist and diagnostics under one roof in Palasia.",
            "emoji": "🩺", "schema_type": "MedicalClinic", "language": "Hindi", "caller_role": "patient", "order_noun": "appointment",
            "order_needed": "patient name, which doctor or service, preferred date and time, and a callback number",
            "order_optional": "patient age, reason for the visit in a few words, first visit or follow-up",
            "order_followup": "confirm the appointment slot",
            "order_labels": {"item": "Visit", "place": "Doctor", "when": "Slot", "customer": "Patient"},
            "chips": [
                {"label": "Clinic timings? Fee?", "ask": "Clinic kab khula hai? Consultation fee kitni hai?"},
                {"label": "Book an appointment", "ask": "Kal subah gyarah baje Dr. Mehta ke saath appointment chahiye, mere bete ke liye, Aarav, 8 saal."},
                {"label": "Sunday emergency?", "ask": "Sunday ko emergency mein doctor milenge kya?", "unknown": True},
                {"label": "Home sample collection?", "ask": "Blood test ke liye ghar se sample le jaate ho?", "unknown": True},
            ],
            "owner_hint": "Sunday ko clinic band hai. Emergency mein seedha CHL Hospital jaiye, Palasia se 5 minute.",
        },
        "facts": [
            ("What are the clinic timings?", "Monday to Saturday, 10am to 1pm and 5pm to 8pm. Closed on Sunday."),
            ("Which doctors are available?", "Dr. Arvind Mehta, family physician, every day; Dr. Neha Rao, child specialist, Monday, Wednesday and Friday evenings."),
            ("What is the consultation fee?", "500 rupees for a first visit, and 300 rupees for a follow-up within 7 days."),
            ("Do I need an appointment?", "Appointments are preferred. Walk-ins are seen between booked patients."),
            ("Do you do blood tests?", "Yes, at the clinic from 8am to 11am. Most reports are ready the same evening."),
            ("Where is the clinic?", "2nd floor, Apollo Square, Old Palasia, Indore. Lift and parking available."),
            ("How can I pay?", "UPI, cards and cash."),
        ],
    },
}

DEFAULT = "sharma-packaging-indore"

# The profile in use, updated in place by load(), so `from app.business import PROFILE` always sees it.
PROFILE: dict[str, Any] = {**TEMPLATES[DEFAULT]["profile"], "id": DEFAULT}


def business_list() -> list[dict[str, str]]:
    return [{"id": k, "name": t["profile"]["name"], "kind_short": t["profile"]["kind_short"],
             "emoji": t["profile"]["emoji"]} for k, t in TEMPLATES.items()]


def _use_profile(business_id: str, profile: dict[str, Any] | None) -> dict[str, Any]:
    base = TEMPLATES.get(business_id, TEMPLATES[DEFAULT])["profile"]
    PROFILE.clear()
    PROFILE.update({**base, **(profile or {}), "id": business_id})
    return PROFILE


async def load(business_id: str | None = None) -> dict[str, Any]:
    """Point the store at a business and load its profile from the store (seeding a template the first time)."""
    business_id = business_id or await store.get_active() or DEFAULT
    store.use(business_id)
    profile = await store.get_profile()
    if not profile and business_id in TEMPLATES:
        await seed()
        profile = await store.get_profile()
    return _use_profile(business_id, profile)


async def switch(business_id: str) -> dict[str, Any]:
    """Make another business the one Jawab answers for (the demo has one line, so one active business)."""
    if business_id not in TEMPLATES:
        raise KeyError(business_id)
    await store.set_active(business_id)
    return await load(business_id)


async def seed() -> None:
    """Reset the business in use to its template: profile, the owner's starting facts, no gaps, no orders."""
    await store.clear()
    template = TEMPLATES.get(store.business_id)
    if not template:
        return
    await store.put_profile(dict(template["profile"]))
    for q, a in template["facts"]:
        await store.put_fact({
            "id": new_id(), "question": q, "answer": a, "answer_hi": "",
            "source": "owner (setup)", "status": "confirmed", "published": True,
            "gap_id": None, "created_at": now(),
        })
    _use_profile(store.business_id, template["profile"])
