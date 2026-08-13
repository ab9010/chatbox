# Two-Person Private Chat — PWA + Web Push

A small temporary chat for exactly two people. No accounts and no passwords.

## Features

- Create a 6-digit PIN room.
- The second person joins with that PIN.
- Exactly two active participants per room.
- Real-time text, image, and voice messages.
- Chat history is stored on each user's device for 48 hours.
- Web Push notifications can arrive while the app/tab is closed.
- Installable PWA (when the browser offers installation).
- Server keeps room/push subscription metadata in memory for up to 48 hours; it does not permanently store chat messages or media.

## Local run

```bash
python -m venv .venv
# Windows PowerShell
.venv\Scripts\Activate.ps1
# macOS/Linux
# source .venv/bin/activate

pip install -r requirements.txt
uvicorn main:app --reload
```

For local Web Push testing, use an HTTPS origin such as a local HTTPS proxy. Browsers require secure contexts for push subscription.

## Configure Web Push on Render

Web Push needs a VAPID key pair. Generate one locally:

```bash
python generate_vapid_keys.py
```

You will get:

```text
VAPID_PRIVATE_KEY=...
VAPID_PUBLIC_KEY=...
VAPID_SUBJECT=mailto:your-email@example.com
```

In Render, open your service → **Environment** and add these three variables. Do not commit the private key to GitHub. Render supports environment variables for secrets.

Redeploy after saving the variables.

## Notification behavior

Users click **Enable Notifications** inside the chat. The browser creates a PushSubscription and the app registers it with the room. When the other user sends a message and the recipient is not actively viewing the room, the server sends a Web Push notification. A service worker displays the notification and opens the chat when tapped.

This uses the standard Push API + Notifications API + Service Worker model. Push is designed to wake the service worker when a message arrives, even when the web app is not running.

Push subscription requires a secure HTTPS context and a P-256 application server key.

## Render

This project remains a single FastAPI web service and continues to use Render's WebSocket support for active chat. Render terminates HTTPS and supports inbound WebSockets for web services.

The Free plan can be used for this hobby/testing project, but free services can spin down after 15 minutes without inbound traffic and have ephemeral filesystems, so this app deliberately keeps chat history on the user's device rather than relying on server files.

## Privacy model

- Messages and media are relayed through the FastAPI server while chatting.
- The application does not write message history to a server database.
- Local history is kept in IndexedDB for 48 hours on each device.
- Push subscriptions are stored in server memory for the temporary room so notifications can be sent.
- Rooms and subscription metadata expire after 48 hours of inactivity or when the process restarts.
