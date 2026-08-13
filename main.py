from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Dict, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

try:
    from pywebpush import WebPushException, webpush
except ImportError:  # Allows local health/static checks before dependencies are installed.
    WebPushException = Exception
    webpush = None

app = FastAPI(title="Two Person Private Chat")
app.mount("/static", StaticFiles(directory="static"), name="static")

ROOM_TTL_SECONDS = 48 * 60 * 60
MAX_FILE_BASE64_LENGTH = 8_000_000

VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "").strip()
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", "mailto:admin@example.com").strip()


@dataclass
class Room:
    sockets: Dict[str, WebSocket] = field(default_factory=dict)
    subscriptions: Dict[str, dict] = field(default_factory=dict)
    visible: Dict[str, bool] = field(default_factory=dict)
    last_activity: float = field(default_factory=time.time)


rooms: Dict[str, Room] = {}


def cleanup_rooms() -> None:
    now = time.time()
    expired = [rid for rid, room in rooms.items() if now - room.last_activity > ROOM_TTL_SECONDS]
    for rid in expired:
        rooms.pop(rid, None)


def push_configured() -> bool:
    return bool(webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY and VAPID_SUBJECT)


@app.get("/health")
async def health():
    cleanup_rooms()
    return {"status": "ok", "push_configured": push_configured()}


@app.get("/")
async def home():
    return FileResponse("templates/index.html")


@app.get("/chat/{room_id}")
async def chat(room_id: str):
    return FileResponse("templates/chat.html")


@app.get("/manifest.webmanifest")
async def manifest():
    return FileResponse("static/manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker():
    return FileResponse("static/sw.js", media_type="application/javascript")


@app.get("/api/push/public-key")
async def push_public_key():
    return {"enabled": push_configured(), "publicKey": VAPID_PUBLIC_KEY if push_configured() else None}


@app.post("/api/room")
async def create_room():
    cleanup_rooms()
    while True:
        pin = f"{secrets.randbelow(1_000_000):06d}"
        if pin not in rooms:
            rooms[pin] = Room()
            return {"room_id": pin, "pin": pin}


@app.post("/api/push/subscribe")
async def subscribe_push(payload: dict):
    room_id = str(payload.get("room_id", "")).strip()
    client_id = str(payload.get("client_id", "")).strip()
    subscription = payload.get("subscription")

    cleanup_rooms()
    room = rooms.get(room_id)
    if not room or not client_id or not isinstance(subscription, dict):
        return JSONResponse({"ok": False, "error": "Invalid or expired room."}, status_code=400)
    if len(room.subscriptions) >= 2 and client_id not in room.subscriptions:
        return JSONResponse({"ok": False, "error": "Chat already has two notification subscribers."}, status_code=403)
    if not subscription.get("endpoint"):
        return JSONResponse({"ok": False, "error": "Invalid push subscription."}, status_code=400)

    room.subscriptions[client_id] = subscription
    room.visible.setdefault(client_id, True)
    room.last_activity = time.time()
    return {"ok": True}


@app.delete("/api/push/subscribe")
async def unsubscribe_push(payload: dict):
    room_id = str(payload.get("room_id", "")).strip()
    client_id = str(payload.get("client_id", "")).strip()
    room = rooms.get(room_id)
    if room and client_id:
        room.subscriptions.pop(client_id, None)
        room.visible.pop(client_id, None)
        room.last_activity = time.time()
    return {"ok": True}


async def send_push(subscription: dict, room_id: str, message: dict) -> bool:
    if not push_configured():
        return False

    notification = {
        "title": "Private Chat",
        "body": (
            message.get("text", "New message")
            if message.get("type") == "text"
            else "📷 Image received"
            if message.get("type") == "image"
            else "🎤 Voice message received"
        ),
        "url": f"/chat/{room_id}",
        "roomId": room_id,
        "tag": f"private-chat-{room_id}",
    }

    try:
        await asyncio.to_thread(
            webpush,
            subscription_info=subscription,
            data=json.dumps(notification),
            vapid_private_key=VAPID_PRIVATE_KEY,
            vapid_claims={"sub": VAPID_SUBJECT},
        )
        return True
    except WebPushException as exc:
        response = getattr(exc, "response", None)
        status_code = getattr(response, "status_code", None)
        if status_code in {404, 410}:
            return False
        print(f"Web Push error: {exc}")
        return False
    except Exception as exc:
        print(f"Web Push error: {exc}")
        return False


async def notify_other_user(room_id: str, sender_client_id: str, message: dict) -> None:
    room = rooms.get(room_id)
    if not room:
        return

    target_ids = [cid for cid in room.subscriptions if cid != sender_client_id]
    for client_id in target_ids:
        # Push is used whenever the recipient is not actively viewing this room.
        socket = room.sockets.get(client_id)
        should_push = socket is None or room.visible.get(client_id, False) is False
        if should_push:
            ok = await send_push(room.subscriptions[client_id], room_id, message)
            if not ok:
                room.subscriptions.pop(client_id, None)


async def broadcast(room_id: str, message: dict, sender_client_id: Optional[str] = None) -> None:
    room = rooms.get(room_id)
    if not room:
        return

    dead = []
    for client_id, ws in list(room.sockets.items()):
        if client_id == sender_client_id:
            continue
        try:
            await ws.send_json(message)
        except Exception:
            dead.append(client_id)

    for client_id in dead:
        room.sockets.pop(client_id, None)
        room.visible.pop(client_id, None)


@app.websocket("/ws/{room_id}")
async def websocket_endpoint(websocket: WebSocket, room_id: str):
    cleanup_rooms()
    client_id = websocket.query_params.get("client_id", "").strip()

    if not client_id:
        await websocket.accept()
        await websocket.send_json({"type": "bad_client"})
        await websocket.close(code=1008)
        return

    if room_id not in rooms:
        await websocket.accept()
        await websocket.send_json({"type": "not_found"})
        await websocket.close(code=1008)
        return

    room = rooms[room_id]

    if client_id not in room.sockets and len(room.sockets) >= 2:
        await websocket.accept()
        await websocket.send_json({"type": "full"})
        await websocket.close(code=1008)
        return

    await websocket.accept()
    room.sockets[client_id] = websocket
    room.visible[client_id] = True
    room.last_activity = time.time()

    position = list(room.sockets).index(client_id) + 1
    await websocket.send_json({"type": "joined", "position": position})
    await broadcast(room_id, {"type": "presence", "online": len(room.sockets) == 2}, sender_client_id=client_id)

    try:
        pending_binary = None
        while True:
            incoming = await websocket.receive()
            room.last_activity = time.time()

            if incoming.get("type") == "websocket.disconnect":
                raise WebSocketDisconnect()

            if incoming.get("bytes") is not None:
                if pending_binary is None:
                    continue
                payload_meta = pending_binary
                pending_binary = None
                content = incoming["bytes"]
                if len(content) > 4 * 1024 * 1024:
                    continue
                message = {
                    "type": "audio",
                    "name": str(payload_meta.get("name", "voice-message.webm"))[:100],
                    "mime": str(payload_meta.get("mime", "audio/webm"))[:100],
                    "data": base64.b64encode(content).decode("ascii"),
                }
                if not message["mime"].startswith("audio/"):
                    continue
                await broadcast(room_id, message, sender_client_id=client_id)
                await notify_other_user(room_id, client_id, message)
                continue

            raw_text = incoming.get("text")
            if raw_text is None:
                continue

            try:
                data = json.loads(raw_text)
            except (TypeError, json.JSONDecodeError):
                continue

            kind = data.get("type")

            if kind == "visibility":
                room.visible[client_id] = bool(data.get("visible", True))
                continue

            if kind == "ping":
                await websocket.send_json({"type": "pong"})
                continue

            if kind == "text":
                text = str(data.get("text", "")).strip()
                if text and len(text) <= 5000:
                    message = {"type": "text", "text": text}
                    await broadcast(room_id, message, sender_client_id=client_id)
                    await notify_other_user(room_id, client_id, message)

            elif kind == "audio_binary_start":
                name = str(data.get("name", "voice-message.webm"))[:100]
                mime = str(data.get("mime", "audio/webm"))[:100]
                if not mime.startswith("audio/"):
                    continue
                pending_binary = {"name": name, "mime": mime}

            elif kind == "image":
                name = str(data.get("name", "shared-file"))[:100]
                mime = str(data.get("mime", "application/octet-stream"))[:100]
                content = data.get("data", "")
                if not isinstance(content, str) or len(content) > MAX_FILE_BASE64_LENGTH:
                    continue
                if not mime.startswith("image/"):
                    continue
                message = {"type": "image", "name": name, "mime": mime, "data": content}
                await broadcast(room_id, message, sender_client_id=client_id)
                await notify_other_user(room_id, client_id, message)

    except WebSocketDisconnect:
        pass
    finally:
        if room.sockets.get(client_id) is websocket:
            room.sockets.pop(client_id, None)
        room.visible.pop(client_id, None)
        room.last_activity = time.time()
        await broadcast(room_id, {"type": "presence", "online": len(room.sockets) == 2})
        # Keep the room/subscriptions alive for up to 48 hours so push can still be delivered.
        if not room.sockets and not room.subscriptions:
            rooms.pop(room_id, None)
