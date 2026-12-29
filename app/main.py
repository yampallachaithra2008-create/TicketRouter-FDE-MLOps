import os
import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app.database import get_connection, init_db
from app.predictor import TicketPredictor


CONFIDENCE_THRESHOLD = 0.60


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    app.state.predictor = TicketPredictor()
    yield


app = FastAPI(
    title="TicketRouter API",
    description="AI-powered customer support ticket management",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in os.getenv(
            "TICKETROUTER_CORS_ORIGINS",
            "http://127.0.0.1:5173,http://localhost:5173,https://ticketrouter-frontend-ha9j.onrender.com"
        ).split(",")
        if origin.strip()
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class TicketCreate(BaseModel):
    subject: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=5)
    customer_name: str = Field(min_length=2, max_length=100)
    customer_email: str = Field(min_length=5, max_length=200)
    priority: str = "Medium"


@app.get("/health")
def health():
    return {
        "status": "healthy",
        "service": "TicketRouter",
        "model_loaded": hasattr(app.state, "predictor"),
    }


@app.post("/api/tickets", status_code=201)
def create_ticket(ticket: TicketCreate):
    if ticket.priority not in ["Low", "Medium", "High", "Urgent"]:
        raise HTTPException(status_code=400, detail="Invalid priority")

    predictor = app.state.predictor

    prediction = predictor.predict(
        ticket.subject + " " + ticket.description
    )

    needs_review = (
        prediction["confidence"] < CONFIDENCE_THRESHOLD
    )

    assigned_queue = (
        "Manual Review"
        if needs_review
        else prediction["predicted_queue"]
    )

    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO tickets (
                subject, description, customer_name,
                customer_email, priority, predicted_queue,
                confidence, top_predictions, assigned_queue,
                needs_review, model_version, inference_latency_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ticket.subject,
                ticket.description,
                ticket.customer_name,
                ticket.customer_email,
                ticket.priority,
                prediction["predicted_queue"],
                prediction["confidence"],
                json.dumps(prediction["top_predictions"]),
                assigned_queue,
                int(needs_review),
                prediction["model_version"],
                prediction["inference_latency_ms"],
            ),
        )

        ticket_id = cursor.lastrowid
        ticket_number = f"TKT-{ticket_id:06d}"

        connection.execute(
            "UPDATE tickets SET ticket_number = ? WHERE id = ?",
            (ticket_number, ticket_id),
        )

        row = connection.execute(
            "SELECT * FROM tickets WHERE id = ?",
            (ticket_id,),
        ).fetchone()

    return dict(row) | {
        "top_predictions": prediction["top_predictions"],
        "needs_review": needs_review,
    }


@app.get("/api/tickets")
def list_tickets(
    status: str | None = None,
    queue: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
):
    query = "SELECT * FROM tickets WHERE 1=1"
    params = []

    if status:
        query += " AND status = ?"
        params.append(status)

    if queue:
        query += " AND assigned_queue = ?"
        params.append(queue)

    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)

    with get_connection() as connection:
        rows = connection.execute(query, params).fetchall()

    results = []

    for row in rows:
        item = dict(row)
        item["top_predictions"] = json.loads(
            item["top_predictions"] or "[]"
        )
        item["needs_review"] = bool(item["needs_review"])
        results.append(item)

    return {"count": len(results), "tickets": results}


@app.get("/api/tickets/{ticket_id}")
def get_ticket(ticket_id: int):
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM tickets WHERE id = ?",
            (ticket_id,),
        ).fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Ticket not found")

    result = dict(row)
    result["top_predictions"] = json.loads(
        result["top_predictions"] or "[]"
    )
    result["needs_review"] = bool(result["needs_review"])

    return result


class TicketUpdate(BaseModel):
    status: str | None = None
    priority: str | None = None
    assigned_queue: str | None = None
    assigned_agent: str | None = None


@app.patch("/api/tickets/{ticket_id}")
def update_ticket(ticket_id: int, update: TicketUpdate):

    allowed_statuses = [
        "Open", "In Progress", "Pending", "Resolved", "Closed"
    ]

    allowed_priorities = ["Low", "Medium", "High", "Urgent"]

    changes = update.model_dump(exclude_unset=True)

    if not changes:
        raise HTTPException(status_code=400, detail="No updates provided")

    if "status" in changes and changes["status"] not in allowed_statuses:
        raise HTTPException(status_code=400, detail="Invalid status")

    if "priority" in changes and changes["priority"] not in allowed_priorities:
        raise HTTPException(status_code=400, detail="Invalid priority")

    with get_connection() as connection:

        existing = connection.execute(
            "SELECT * FROM tickets WHERE id = ?",
            (ticket_id,),
        ).fetchone()

        if not existing:
            raise HTTPException(status_code=404, detail="Ticket not found")

        fields = []
        values = []

        for field, value in changes.items():
            fields.append(f"{field} = ?")
            values.append(value)

        fields.append("updated_at = CURRENT_TIMESTAMP")

        if changes.get("assigned_queue"):
            fields.append("needs_review = 0")

        if changes.get("status") in ["Resolved", "Closed"]:
            fields.append("resolved_at = CURRENT_TIMESTAMP")

        elif changes.get("status"):
            fields.append("resolved_at = NULL")

        values.append(ticket_id)

        connection.execute(
            f"UPDATE tickets SET {', '.join(fields)} WHERE id = ?",
            values,
        )

        updated = connection.execute(
            "SELECT * FROM tickets WHERE id = ?",
            (ticket_id,),
        ).fetchone()

    result = dict(updated)
    result["top_predictions"] = json.loads(
        result["top_predictions"] or "[]"
    )
    result["needs_review"] = bool(result["needs_review"])

    return result


@app.get("/api/reports/summary")
def report_summary():

    with get_connection() as connection:

        totals = connection.execute("""
            SELECT
                COUNT(*) AS total_tickets,
                SUM(CASE WHEN status = 'Open' THEN 1 ELSE 0 END) AS open_tickets,
                SUM(CASE WHEN status = 'In Progress' THEN 1 ELSE 0 END) AS in_progress,
                SUM(CASE WHEN status = 'Pending' THEN 1 ELSE 0 END) AS pending,
                SUM(CASE WHEN status = 'Resolved' THEN 1 ELSE 0 END) AS resolved,
                SUM(CASE WHEN status = 'Closed' THEN 1 ELSE 0 END) AS closed,
                SUM(CASE WHEN needs_review = 1 THEN 1 ELSE 0 END) AS needs_review
            FROM tickets
        """).fetchone()

        resolution = connection.execute("""
            SELECT AVG(
                (julianday(resolved_at) - julianday(created_at)) * 24
            ) AS average_resolution_hours
            FROM tickets
            WHERE resolved_at IS NOT NULL
        """).fetchone()

        daily = connection.execute("""
            SELECT
                DATE(created_at) AS date,
                COUNT(*) AS ticket_count
            FROM tickets
            WHERE created_at >= DATE('now', '-6 days')
            GROUP BY DATE(created_at)
            ORDER BY date
        """).fetchall()

    return {
        "summary": dict(totals),
        "average_resolution_hours": (
            round(resolution["average_resolution_hours"], 2)
            if resolution["average_resolution_hours"] is not None
            else None
        ),
        "daily_volume": [dict(row) for row in daily],
    }


@app.get("/api/reports/queues")
def report_queues():

    with get_connection() as connection:

        rows = connection.execute("""
            SELECT
                COALESCE(assigned_queue, 'Unassigned') AS queue,
                COUNT(*) AS total_tickets,
                SUM(CASE WHEN status = 'Open' THEN 1 ELSE 0 END) AS open_tickets,
                SUM(CASE WHEN status = 'In Progress' THEN 1 ELSE 0 END) AS in_progress,
                SUM(CASE WHEN status = 'Resolved' THEN 1 ELSE 0 END) AS resolved,
                AVG(confidence) AS average_ai_confidence
            FROM tickets
            GROUP BY assigned_queue
            ORDER BY total_tickets DESC
        """).fetchall()

    results = []

    for row in rows:
        item = dict(row)

        if item["average_ai_confidence"] is not None:
            item["average_ai_confidence"] = round(
                item["average_ai_confidence"], 4
            )

        results.append(item)

    return {
        "queue_count": len(results),
        "queues": results,
    }
@app.delete("/api/tickets/clear-test")
def clear_test_ticket():
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM tickets WHERE id = 1"
        )
        connection.commit()

    return {
        "message": "Test ticket deleted",
        "deleted_count": cursor.rowcount
    }
