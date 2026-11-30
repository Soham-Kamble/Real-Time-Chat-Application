# WaveChat

WaveChat is a real-time chat app built with Django, Channels, and Daphne. Start an open conversation or invite people to an access-controlled private room. The app keeps unread state across devices, supports in-room search and mentions, and catches up on missed messages after a disconnect.

## Run locally

Use Python 3.13 and run these commands in the directory containing `manage.py`.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
$env:DJANGO_DEBUG = "true"
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py runserver
```

On macOS or Linux, use `.venv/bin/python` and replace the two PowerShell environment lines with `test -f .env || cp .env.example .env` and `export DJANGO_DEBUG=true`. Open [http://127.0.0.1:8000/](http://127.0.0.1:8000/).

| Setting | Purpose |
| --- | --- |
| `DJANGO_DEBUG` | Enables local development defaults. Defaults to false. |
| `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS` | Production secret and comma-separated hostnames. |
| `DJANGO_DATABASE_URL` | PostgreSQL connection URL. SQLite is the fallback when the URL and legacy `DB_NAME` are absent. |
| `DJANGO_REDIS_URL` | Enables the Redis channel layer and is required when debug mode is off. |
| `DJANGO_TRUST_PROXY` | Enable behind a trusted proxy that sets and strips `X-Forwarded-Proto`. |

Existing PostgreSQL `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, and `DB_PORT` still work. Set `DJANGO_DATABASE_URL=sqlite:///db.local.sqlite3` to select a fresh local SQLite database explicitly. Back up a populated database before running migrations there. Existing rooms remain open. Rooms that predate creator tracking retain an unset creator, which an administrator can review in Django admin.

## Two-user demo

1. Register Alice and Bob in separate browser sessions. Alice creates a private room and invites Bob using **Manage members**. Bob accepts the invitation in **Inbox**.
2. Open Bob's account in a second browser session on the room directory. Disconnect Bob's first session, then send a message with `@bob` from Alice. Reconnect Bob's first session and check that it loads the missed message. Reading it at the latest part of the transcript clears the room badge on both devices after the directory refreshes. The mention stays unread in Inbox until Bob opens it.
3. Search the room and jump to the message in context. Have Alice remove Bob while Bob is back in live chat. His socket closes and the room's page, history, and search become inaccessible to him.

## How the app works

- **Access.** A private room's owner can invite or remove members. Invitations go to existing accounts and expire after seven days. The room directory, message history, search, inbox, and WebSocket enforce the same access rule.
- **Delivery.** Daphne routes authenticated WebSockets to Channels. The consumer validates and persists each message before broadcasting it. Retrying with the same client UUID returns the saved row. The browser catches up through cursor-based HTTP history after reconnecting and periodically checks for missed events.
- **Read state.** Each user and room has a monotonic last-read message ID. The browser advances it when the active tab reaches the latest messages. The directory refreshes unread counts while visible and on focus.
- **Search and mentions.** PostgreSQL uses ranked full-text search with a GIN expression index. SQLite uses substring matching. Mentions are recorded in the same transaction as a new message and deduplicated for each recipient. Opening a mention takes the user to its message in context.

## Run checks and benchmark

```text
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py collectstatic --noinput
python manage.py test
node --check chatapp/static/chatapp/room.js
node --check chatapp/static/chatapp/activity.js
```

Set `DJANGO_DATABASE_URL=sqlite://:memory:` and leave `DJANGO_REDIS_URL` empty to run the lightweight checks. CI also tests PostgreSQL with Redis and runs a cross-worker smoke benchmark.

For a repeatable local benchmark, start the disposable PostgreSQL and Redis services and run the following in PowerShell. On macOS or Linux, export the same environment variables.

```powershell
docker compose up -d --wait
$env:DJANGO_DEBUG = "true"
$env:DJANGO_ALLOWED_HOSTS = "127.0.0.1"
$env:DJANGO_DATABASE_URL = "postgresql://wavechat:wavechat-local@127.0.0.1:55432/wavechat"
$env:DJANGO_REDIS_URL = "redis://127.0.0.1:56379/0"
python -m pip install -r requirements-benchmark.txt
python manage.py migrate --noinput
python manage.py benchmark_chat --clients-per-worker 12 --messages 20
```

The benchmark launches two loopback Daphne workers, connects authenticated clients to both, and measures elapsed time from a send to receipt on the other worker. It restarts the receiving worker, verifies three missed messages through HTTP catch-up, and checks that live delivery resumes. It reports the observed connection count, p95 delivery latency, and restart-to-catch-up time as JSON.

A local Windows run with PostgreSQL 18 and Redis 7 on WSL used 24 concurrent connections and one sender, with a 500 ms delay between delivery rounds. Across 20 messages and 240 cross-worker deliveries, enabling Django's PostgreSQL connection pool reduced observed p95 latency from 1,763 ms to 204 ms. The pooled run recovered all three missed messages in 3.88 seconds from the start of the receiving worker's restart and verified live delivery afterward. These figures describe the local test workload. [Django connection pooling](https://docs.djangoproject.com/en/5.2/ref/databases/#connection-pool)

## Deploy

Provision PostgreSQL and Redis, set the production environment, and terminate TLS at a trusted reverse proxy. Forward WebSocket upgrades and HTTP to Daphne. Run migrations once per release, collect static files, and run `python manage.py check --deploy`. WhiteNoise serves the collected assets.

```sh
daphne -b 127.0.0.1 -p 8000 --websocket-max-message-size 16384 --websocket-max-frame-size 16384 mysite.asgi:application
```

See the [Django deployment checklist](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/) and [Channels Redis guidance](https://channels.readthedocs.io/en/stable/topics/channel_layers.html).
