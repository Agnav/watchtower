from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(title="Watchtower mock tools")
tickets_by_key: dict[str, dict[str, str]] = {}
request_counts_by_key: dict[str, int] = {}


class TicketRequest(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=4000)


@app.post("/tools/create_ticket")
async def create_ticket(
    body: TicketRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, str]:
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Idempotency-Key is required")
    request_counts_by_key[idempotency_key] = request_counts_by_key.get(idempotency_key, 0) + 1
    existing = tickets_by_key.get(idempotency_key)
    if existing is not None:
        return existing
    ticket = {
        "ticket_id": str(uuid4()),
        "subject": body.subject,
        "status": "created",
    }
    tickets_by_key[idempotency_key] = ticket
    return ticket


@app.get("/__chaos__/ticket-stats")
async def ticket_stats() -> dict[str, int]:
    """Expose idempotency counts to the local chaos-test harness."""
    return request_counts_by_key.copy()


@app.get("/healthz")
async def health() -> dict[str, str]:
    return {"status": "ok"}
