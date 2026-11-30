"""FastAPI application entry point."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth_and_audit import login as login_endpoint
from app.auth_and_audit import router as auth_and_audit_router
from app.clinical_ocr import router as clinical_router
from app.config import settings
from app.core.crypto import verify_access_token
from app.core.redis_client import get_redis_client
from app.database import SessionLocal, get_db, init_db
from app.extended_api import router as extended_router
from app.models.clinical import Patient
from app.models.identity import PhysicianProfile, User, UserRole
from app.models.social import ChatMessage, ChatThread
from app.realtime.manager import manager
from app.scheduling_api import router as scheduling_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title=settings.app_name, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8080",
        "http://127.0.0.1:8080",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(auth_and_audit_router)
app.add_api_route("/auth/login", login_endpoint, methods=["POST"], include_in_schema=False)
app.include_router(clinical_router)
app.include_router(scheduling_router)
app.include_router(extended_router, prefix="/api")


@app.exception_handler(RequestValidationError)
async def validation_error_response(
    _request: Request,
    error: RequestValidationError,
) -> JSONResponse:
    fields = [
        {
            "location": [str(part) for part in item["loc"]],
            "type": item["type"],
        }
        for item in error.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "request_validation_failed",
                "fields": fields,
            }
        },
    )


@app.exception_handler(HTTPException)
async def http_error_response(
    _request: Request,
    error: HTTPException,
) -> JSONResponse:
    code = error.detail if isinstance(error.detail, str) else "request_failed"
    return JSONResponse(
        status_code=error.status_code,
        content={"error": {"code": code}},
        headers=error.headers,
    )


@app.exception_handler(SQLAlchemyError)
async def persistence_error_response(
    _request: Request,
    error: SQLAlchemyError,
) -> JSONResponse:
    logger.error("Database request failed (%s)", type(error).__name__)
    return JSONResponse(
        status_code=500,
        content={"error": {"code": "persistence_error"}},
    )


@app.exception_handler(RedisError)
async def redis_error_response(
    _request: Request,
    error: RedisError,
) -> JSONResponse:
    logger.error("Redis request failed (%s)", type(error).__name__)
    return JSONResponse(
        status_code=503,
        content={"error": {"code": "service_unavailable"}},
    )


@app.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, str]:
    db.execute(text("SELECT 1"))
    return {"status": "ok", "service": "meditrust-ai"}


def _websocket_sender(
    db: Session,
    thread_id: uuid.UUID,
    authorization: str | None,
) -> User | None:
    if authorization is None:
        return None
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not token:
        return None
    try:
        claims = verify_access_token(
            token,
            settings.jwt_secret_key.get_secret_value(),
            get_redis_client(),
        )
        user_id = uuid.UUID(claims.subject)
    except ValueError:
        return None
    thread = db.get(ChatThread, thread_id)
    user = db.get(User, user_id)
    if thread is None or user is None or not user.is_active or user.role.value != claims.role:
        return None
    if user.role is UserRole.PATIENT:
        patient = db.scalar(select(Patient).where(Patient.user_id == user.id))
        return user if patient is not None and patient.id == thread.patient_id else None
    if user.role is UserRole.PHYSICIAN:
        physician = db.scalar(
            select(PhysicianProfile).where(PhysicianProfile.user_id == user.id)
        )
        return (
            user
            if physician is not None
            and physician.approved
            and physician.id == thread.physician_id
            else None
        )
    return None


@app.websocket("/ws/threads/{thread_id}")
async def chat_thread_socket(websocket: WebSocket, thread_id: uuid.UUID) -> None:
    db = SessionLocal()
    try:
        sender = _websocket_sender(
            db,
            thread_id,
            websocket.headers.get("authorization"),
        )
        thread_exists = db.get(ChatThread, thread_id) is not None
    except RedisError:
        await websocket.accept()
        await websocket.close(code=1013)
        return
    finally:
        db.close()

    if sender is None:
        await websocket.accept()
        await websocket.close(code=4404 if not thread_exists else 4401)
        return

    await manager.connect(str(thread_id), websocket)
    try:
        while True:
            incoming: Any = await websocket.receive_json()
            body = incoming.get("body") if isinstance(incoming, dict) else None
            if not isinstance(body, str) or not body.strip():
                await websocket.send_json({"error": "empty_message"})
                continue
            body = body.strip()
            if len(body) > 4000:
                await websocket.send_json({"error": "message_too_long"})
                continue

            db = SessionLocal()
            try:
                message = ChatMessage(
                    thread_id=thread_id,
                    sender_user_id=sender.id,
                    body=body,
                )
                db.add(message)
                db.commit()
                db.refresh(message)
                payload = {
                    "id": str(message.id),
                    "thread_id": str(message.thread_id),
                    "sender_id": str(message.sender_user_id),
                    "body": message.body,
                    "created_at": message.created_at.isoformat(),
                }
            except SQLAlchemyError:
                db.rollback()
                logger.exception("Failed to persist chat message")
                await websocket.send_json({"error": "persist_failed"})
                continue
            finally:
                db.close()

            await manager.broadcast(str(thread_id), payload)
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(str(thread_id), websocket)
