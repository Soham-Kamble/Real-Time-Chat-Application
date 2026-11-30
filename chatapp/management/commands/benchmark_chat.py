import asyncio
import json
import math
import socket
import subprocess
import sys
from contextlib import AsyncExitStack, contextmanager
from tempfile import TemporaryFile
from time import perf_counter, sleep
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.test import Client
from django.urls import reverse

from chatapp.models import ChatRoom

TIMEOUT = 12
HOST = "127.0.0.1"


def local_ports():
    with socket.socket() as first, socket.socket() as second:
        for sock in (first, second):
            sock.bind((HOST, 0))
        return first.getsockname()[1], second.getsockname()[1]


def http_get(port, path, cookie=""):
    request = Request(f"http://{HOST}:{port}{path}", headers={"Cookie": cookie})
    with build_opener(ProxyHandler({})).open(request, timeout=2) as response:
        return response.read()


@contextmanager
def worker(port):
    command = [
        sys.executable, "-m", "daphne", "-b", HOST, "-p", str(port),
        "--websocket-max-message-size", "16384", "mysite.asgi:application",
    ]
    with TemporaryFile() as output:
        process = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = perf_counter() + 20
            while process.poll() is None and perf_counter() < deadline:
                try:
                    http_get(port, reverse("login"))
                    break
                except OSError:
                    sleep(.15)
            else:
                raise CommandError(f"Daphne failed to start on local port {port}.")
            yield
        except Exception:
            output.seek(0)
            sys.stderr.write(output.read().decode("utf-8", errors="replace")[-4000:])
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def connect_to(port, slug, cookie):
    from websockets.asyncio.client import connect

    return connect(
        f"ws://{HOST}:{port}/ws/{slug}/", origin=f"http://{HOST}:{port}",
        additional_headers={"Cookie": cookie}, open_timeout=TIMEOUT, proxy=None,
    )


async def receive(ws, message_type, text):
    frame = json.loads(await asyncio.wait_for(ws.recv(), TIMEOUT))
    if frame.get("type") != message_type or frame.get("message") != text:
        raise CommandError(f"Expected {message_type} for {text}; received {frame.get('type')}.")
    return frame, perf_counter()


async def send(ws, text):
    await ws.send(json.dumps({"message": text, "client_id": str(uuid4())}))
    return (await receive(ws, "ack", text))[0]


async def sample_delivery(port_a, port_b, room, cookies, clients, messages):
    async with AsyncExitStack() as stack:
        left = [
            await stack.enter_async_context(connect_to(port_a, room.slug, cookies[0]))
            for _ in range(clients)
        ]
        right = [
            await stack.enter_async_context(connect_to(port_b, room.slug, cookies[1]))
            for _ in range(clients)
        ]
        # Exercise an idle Redis blocking-read cycle before measuring delivery.
        await asyncio.sleep(6)
        cross_worker_latencies = []
        last_id = None
        for position in range(messages):
            text = f"Benchmark message {position + 1}"
            start = perf_counter()
            ack, *deliveries = await asyncio.gather(
                send(left[0], text),
                *(receive(ws, "message", text) for ws in [*left[1:], *right]),
            )
            last_id = ack["id"]
            if any(frame["id"] != last_id for frame, _ in deliveries):
                raise CommandError("Delivery ID did not match the persisted acknowledgement.")
            cross_worker_latencies.extend(1000 * (arrived - start) for _, arrived in deliveries[-clients:])
            await asyncio.sleep(.5)
        return last_id, sorted(cross_worker_latencies)


async def send_during_restart(port, room, cookie):
    async with connect_to(port, room.slug, cookie) as sender:
        return [(await send(sender, f"Missed during restart {number + 1}"))["id"] for number in range(3)]


async def verify_new_delivery(port_a, port_b, room, cookies):
    async with (
        connect_to(port_a, room.slug, cookies[0]) as sender,
        connect_to(port_b, room.slug, cookies[1]) as receiver,
    ):
        text = "Live after restart"
        ack, (event, _) = await asyncio.gather(send(sender, text), receive(receiver, "message", text))
        if ack["id"] != event["id"]:
            raise CommandError("Cross-worker delivery failed after restart.")


class Command(BaseCommand):
    help = "Measure loopback chat delivery across two Daphne workers backed by PostgreSQL and Redis."

    def add_arguments(self, parser):
        parser.add_argument("--clients-per-worker", default=4, type=int)
        parser.add_argument("--messages", default=20, type=int)

    def handle(self, *args, **options):
        clients, messages = options["clients_per_worker"], options["messages"]
        if not 1 <= clients <= 100 or not 1 <= messages <= 1000:
            raise CommandError("Use 1–100 clients per worker and 1–1000 messages.")
        if not settings.DEBUG or connection.vendor != "postgresql" or not settings.REDIS_URL:
            raise CommandError("Use a disposable PostgreSQL database, Redis and DJANGO_DEBUG=true.")
        try:
            import websockets.asyncio.client  # noqa: F401
        except ImportError as error:
            raise CommandError("Install requirements-benchmark.txt to run the benchmark.") from error

        run = uuid4().hex
        user_ids, session_keys, cookies = [], [], []
        try:
            for role in ("sender", "receiver"):
                user = get_user_model().objects.create_user(username=f"bench-{role}-{run}")
                user_ids.append(user.pk)
                client = Client()
                client.force_login(user)
                session = client.cookies[settings.SESSION_COOKIE_NAME]
                cookies.append(f"{session.key}={session.value}")
                session_keys.append(session.value)
            room = ChatRoom.objects.create(name="Benchmark room", slug=f"bench-{run}", created_by_id=user_ids[0])
            port_a, port_b = local_ports()
            with worker(port_a):
                with worker(port_b):
                    last_id, latencies = asyncio.run(sample_delivery(port_a, port_b, room, cookies, clients, messages))
                missed_ids = asyncio.run(send_during_restart(port_a, room, cookies[0]))
                restart_started = perf_counter()
                with worker(port_b):
                    path = reverse("message_history", args=[room.pk], query={"after": last_id})
                    history = json.loads(http_get(port_b, path, cookies[1]))
                    if [message["id"] for message in history["messages"]] != missed_ids:
                        raise CommandError("Restart recovery did not return all missed messages exactly once.")
                    catch_up_ms = 1000 * (perf_counter() - restart_started)
                    asyncio.run(verify_new_delivery(port_a, port_b, room, cookies))
        finally:
            Session.objects.filter(session_key__in=session_keys).delete()
            get_user_model().objects.filter(pk__in=user_ids).delete()

        self.stdout.write(json.dumps({
            "scenario": "loopback; two Daphne workers; single sender; 500ms delay between delivery rounds",
            "concurrent_connections": clients * 2,
            "messages_sent": messages,
            "cross_worker_deliveries": len(latencies),
            "cross_worker_p95_ms": round(latencies[math.ceil(.95 * len(latencies)) - 1], 2),
            "worker_restart_to_catch_up_ms": round(catch_up_ms, 2),
            "missed_messages_recovered": len(missed_ids),
            "live_delivery_after_restart": True,
        }, indent=2))
