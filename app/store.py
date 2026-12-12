"""Facts ledger and gap tracker, backed by Firestore (prod) or memory (dev/tests).

A *fact* is something the owner has confirmed; only confirmed facts may be spoken.
An *order* is what a caller asked to buy, read back to them and saved for the owner to call back.
A *gap* is a customer question the agent could not answer from confirmed facts. Its
status moves forward through the Missed-Answer Loop:

    open -> answered -> called_back -> published -> verified
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from app import config

GAP_FLOW = ["open", "answered", "called_back", "published", "verified"]


def now() -> float:
    return time.time()


def new_id() -> str:
    return uuid.uuid4().hex[:12]


class MemoryStore:
    """Per-business data in memory: profile, facts, gaps and orders of the business in use."""

    def __init__(self) -> None:
        self.business_id = config.BUSINESS_ID
        self._data: dict[str, dict[str, Any]] = {}
        self._active: str | None = None
        self.use(self.business_id)

    def use(self, business_id: str) -> None:
        self.business_id = business_id
        d = self._data.setdefault(business_id, {"profile": None, "facts": {}, "gaps": {}, "orders": {}, "calls": {}})
        self.facts, self.gaps, self.orders, self.calls = d["facts"], d["gaps"], d["orders"], d["calls"]

    async def get_profile(self) -> dict[str, Any] | None:
        return self._data[self.business_id]["profile"]

    async def put_profile(self, profile: dict[str, Any]) -> None:
        self._data[self.business_id]["profile"] = profile

    async def get_active(self) -> str | None:
        return self._active

    async def set_active(self, business_id: str) -> None:
        self._active = business_id

    async def list_facts(self) -> list[dict[str, Any]]:
        return sorted(self.facts.values(), key=lambda f: f["created_at"])

    async def put_fact(self, fact: dict[str, Any]) -> dict[str, Any]:
        self.facts[fact["id"]] = fact
        return fact

    async def get_fact(self, fact_id: str) -> dict[str, Any] | None:
        return self.facts.get(fact_id)

    async def list_gaps(self) -> list[dict[str, Any]]:
        return sorted(self.gaps.values(), key=lambda g: g["created_at"], reverse=True)

    async def put_gap(self, gap: dict[str, Any]) -> dict[str, Any]:
        self.gaps[gap["id"]] = gap
        return gap

    async def get_gap(self, gap_id: str) -> dict[str, Any] | None:
        return self.gaps.get(gap_id)

    async def list_orders(self) -> list[dict[str, Any]]:
        return sorted(self.orders.values(), key=lambda o: o["created_at"], reverse=True)

    async def put_order(self, order: dict[str, Any]) -> dict[str, Any]:
        self.orders[order["id"]] = order
        return order

    async def put_call(self, call: dict[str, Any]) -> None:
        self.calls[call["id"]] = call

    async def calls_of(self, caller_key: str, limit: int = 3) -> list[dict[str, Any]]:
        mine = [c for c in self.calls.values() if c.get("caller_key") == caller_key]
        return sorted(mine, key=lambda c: c["created_at"], reverse=True)[:limit]

    async def clear(self) -> None:
        self.facts.clear()
        self.gaps.clear()
        self.orders.clear()
        self.calls.clear()


class FirestoreStore:
    def __init__(self) -> None:
        from google.cloud import firestore

        self.db = firestore.AsyncClient(project=config.PROJECT or None)
        self.use(config.BUSINESS_ID)

    def use(self, business_id: str) -> None:
        """Point at businesses/{business_id}: its profile doc and its facts, gaps and orders."""
        self.business_id = business_id
        self.root = self.db.collection("businesses").document(business_id)
        self.facts_col = self.root.collection("facts")
        self.gaps_col = self.root.collection("gaps")
        self.orders_col = self.root.collection("orders")
        self.calls_col = self.root.collection("calls")

    async def get_profile(self) -> dict[str, Any] | None:
        snap = await self.root.get()
        return (snap.to_dict() or {}).get("profile") if snap.exists else None

    async def put_profile(self, profile: dict[str, Any]) -> None:
        await self.root.set({"profile": profile}, merge=True)

    async def get_active(self) -> str | None:
        snap = await self.db.collection("settings").document("demo").get()
        return (snap.to_dict() or {}).get("business_id") if snap.exists else None

    async def set_active(self, business_id: str) -> None:
        await self.db.collection("settings").document("demo").set({"business_id": business_id}, merge=True)

    async def list_facts(self) -> list[dict[str, Any]]:
        docs = [d.to_dict() async for d in self.facts_col.stream()]
        return sorted(docs, key=lambda f: f["created_at"])

    async def put_fact(self, fact: dict[str, Any]) -> dict[str, Any]:
        await self.facts_col.document(fact["id"]).set(fact)
        return fact

    async def get_fact(self, fact_id: str) -> dict[str, Any] | None:
        snap = await self.facts_col.document(fact_id).get()
        return snap.to_dict() if snap.exists else None

    async def list_gaps(self) -> list[dict[str, Any]]:
        docs = [d.to_dict() async for d in self.gaps_col.stream()]
        return sorted(docs, key=lambda g: g["created_at"], reverse=True)

    async def put_gap(self, gap: dict[str, Any]) -> dict[str, Any]:
        await self.gaps_col.document(gap["id"]).set(gap)
        return gap

    async def get_gap(self, gap_id: str) -> dict[str, Any] | None:
        snap = await self.gaps_col.document(gap_id).get()
        return snap.to_dict() if snap.exists else None

    async def list_orders(self) -> list[dict[str, Any]]:
        docs = [d.to_dict() async for d in self.orders_col.stream()]
        return sorted(docs, key=lambda o: o["created_at"], reverse=True)

    async def put_order(self, order: dict[str, Any]) -> dict[str, Any]:
        await self.orders_col.document(order["id"]).set(order)
        return order

    async def put_call(self, call: dict[str, Any]) -> None:
        await self.calls_col.document(call["id"]).set(call)

    async def calls_of(self, caller_key: str, limit: int = 3) -> list[dict[str, Any]]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        query = self.calls_col.where(filter=FieldFilter("caller_key", "==", caller_key))
        docs = [d.to_dict() async for d in query.stream()]
        return sorted(docs, key=lambda c: c["created_at"], reverse=True)[:limit]

    async def clear(self) -> None:
        batch, n = self.db.batch(), 0
        for col in (self.facts_col, self.gaps_col, self.orders_col, self.calls_col):
            async for d in col.stream():
                batch.delete(d.reference)
                n += 1
                if n % 400 == 0:
                    await batch.commit()
                    batch = self.db.batch()
        await batch.commit()


store: MemoryStore | FirestoreStore = FirestoreStore() if config.STORE == "firestore" else MemoryStore()


def advance(gap: dict[str, Any], status: str) -> dict[str, Any]:
    """Move a gap forward (never backward) and stamp the time it reached `status`."""
    if GAP_FLOW.index(status) > GAP_FLOW.index(gap["status"]):
        gap["status"] = status
    gap.setdefault("times", {})[status] = now()
    return gap
