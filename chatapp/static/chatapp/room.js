const room = document.querySelector("[data-chat-room]");
const form = document.querySelector("#message-form");
const input = document.querySelector("#message-input");
const send = document.querySelector("#send-message");
const status = document.querySelector("#connection");
const feedback = document.querySelector("#chat-feedback");
const announcement = document.querySelector("#chat-announcement");
const transcript = document.querySelector("#transcript");
const list = document.querySelector("#message-list");
const empty = document.querySelector("#empty-chat");
const older = document.querySelector("#load-older");
const latest = document.querySelector("#jump-latest");
const members = document.querySelector("[data-members-url]");
const historyUrl = new URL(room.dataset.historyUrl, window.location.href);
const focused = room.dataset.focused === "true";
const socketUrl = new URL("/ws/" + encodeURIComponent(room.dataset.slug) + "/", window.location.href);
socketUrl.protocol = location.protocol === "https:" ? "wss:" : "ws:";

const formatter = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const seen = new Set(Array.from(list.children, item => item.dataset.messageId));
let cursor = list.lastElementChild?.dataset.messageId ?? "0";
let hasOlder = list.dataset.hasOlder === "true";
let socket;
let retryTimer;
let ackTimer;
let attempts = 0;
let pending;
let ready = false;
let ended = false;
let suspended = false;
let syncingSocket;
let syncController;
let readCursor = BigInt(room.dataset.readCursor);
let readTimer;
let savingRead = false;

function showFeedback(message = "") {
    feedback.textContent = message;
    feedback.hidden = !message;
}

function statusChanged(label, state) {
    status.textContent = label;
    status.dataset.state = state;
    ready = state === "online";
    input.disabled = ended;
    send.disabled = !ready || Boolean(pending);
}

function nearBottom() {
    return transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 60;
}

function jumpToLatest() {
    transcript.scrollTop = transcript.scrollHeight;
    latest.hidden = true;
    scheduleRead();
}

function showUnreadMarker() {
    list.querySelector(".unread-marker")?.remove();
    if (readCursor === 0n) return null;
    const first = [...list.children].find(item =>
        !item.classList.contains("own-message") && BigInt(item.dataset.messageId) > readCursor
    );
    if (!first) return null;
    const marker = document.createElement("span");
    marker.className = "unread-marker";
    marker.textContent = "Unread messages";
    first.prepend(marker);
    return first;
}

function scheduleRead() {
    if (focused || ended || !ready || savingRead || syncingSocket || document.hidden || !document.hasFocus() || !nearBottom()) return;
    if (BigInt(list.lastElementChild?.dataset.messageId ?? 0) <= readCursor) return;
    clearTimeout(readTimer);
    readTimer = setTimeout(markRead, 500);
}

async function markRead() {
    if (ended || !ready || document.hidden || !document.hasFocus() || !nearBottom()) return;
    const id = list.lastElementChild?.dataset.messageId;
    if (!id || BigInt(id) <= readCursor) return;
    savingRead = true;
    let saved = false;
    try {
        const response = await fetch(room.dataset.readUrl, {
            method: "POST",
            body: new URLSearchParams({ message_id: id }),
            headers: { "X-CSRFToken": form.elements.csrfmiddlewaretoken.value },
            signal: AbortSignal.timeout(6000),
        });
        if (response.status === 401 || response.status === 404) {
            stopChat(response.status === 401 ? "Signed out" : "Room closed", "You no longer have access to this room.");
        } else if (response.ok && !ended) {
            const data = await response.json();
            readCursor = BigInt(data.last_read_id);
            showUnreadMarker();
            saved = true;
        }
    } catch {
        // Keep the current marker until the next successful read update.
    } finally {
        savingRead = false;
        if (saved) scheduleRead();
    }
}

function renderMessage(message, animate = false) {
    if (seen.has(message.id)) return false;
    seen.add(message.id);
    const item = document.createElement("li");
    item.className = "message";
    if (animate) item.classList.add("message-enter");
    if (message.sender_id === room.dataset.userId) item.classList.add("own-message");
    item.dataset.messageId = message.id;
    item.id = "message-" + message.id;

    const meta = document.createElement("div");
    meta.className = "message-meta";
    const avatar = document.createElement("span");
    avatar.className = "message-avatar";
    avatar.textContent = Array.from(message.username)[0]?.toUpperCase() ?? "";
    avatar.setAttribute("aria-hidden", "true");
    const author = document.createElement("strong");
    author.textContent = message.username;
    const timestamp = document.createElement("time");
    timestamp.dateTime = message.timestamp;
    timestamp.textContent = formatter.format(new Date(message.timestamp));
    meta.append(avatar, author, timestamp);
    const body = document.createElement("p");
    body.className = "message-text";
    body.textContent = message.message;
    item.append(meta, body);

    const id = BigInt(message.id);
    let previous = list.lastElementChild;
    while (previous && BigInt(previous.dataset.messageId) > id) previous = previous.previousElementSibling;
    if (previous) previous.after(item);
    else list.prepend(item);
    empty.hidden = true;
    return true;
}

function showIncoming(message, ownAcknowledgement = false, animate = false) {
    const follow = ownAcknowledgement || nearBottom();
    if (!renderMessage(message, animate)) return;
    if (follow) jumpToLatest();
    else {
        latest.hidden = false;
        if (!list.querySelector(".unread-marker")) showUnreadMarker();
    }
    if (!ownAcknowledgement) announcement.textContent = message.username + " sent a message.";
}

function stopChat(label, detail) {
    ended = true;
    clearTimeout(retryTimer);
    clearTimeout(ackTimer);
    clearTimeout(readTimer);
    syncController?.abort();
    socket?.close();
    list.replaceChildren();
    older.hidden = true;
    latest.hidden = true;
    empty.hidden = true;
    if (members) members.hidden = true;
    statusChanged(label, "offline");
    showFeedback(detail);
}

async function loadHistory(parameter, id, signal) {
    const url = new URL(historyUrl);
    url.searchParams.set(parameter, id);
    const response = await fetch(url, {
        cache: "no-store",
        headers: { Accept: "application/json" },
        signal,
    });
    if (response.status === 401) {
        stopChat("Signed out", "Sign in again to continue chatting.");
        return null;
    }
    if (response.status === 404) {
        stopChat("Room closed", "This room is no longer available.");
        return null;
    }
    if (!response.ok) throw new Error("Failed to load history");
    return response.json();
}

async function syncHistory(connection) {
    if (syncingSocket === connection) return;
    syncingSocket = connection;
    syncController?.abort();
    const controller = new AbortController();
    syncController = controller;
    try {
        let page = await loadHistory("after", cursor, controller.signal);
        while (page && socket === connection && connection.readyState === WebSocket.OPEN) {
            for (const message of page.messages) {
                showIncoming(message);
                cursor = message.id;
            }
            if (!page.has_more) break;
            page = await loadHistory("after", cursor, controller.signal);
        }
        if (page && socket === connection && connection.readyState === WebSocket.OPEN && !ready) {
            attempts = 0;
            statusChanged("Live", "online");
            showFeedback();
            if (pending) sendPending();
        }
    } catch (error) {
        if (error.name !== "AbortError" && socket === connection) connection.close();
    } finally {
        if (syncingSocket === connection) syncingSocket = null;
        scheduleRead();
    }
}

function sendPending() {
    if (!ready || socket?.readyState !== WebSocket.OPEN) return;
    socket.send(JSON.stringify({ message: pending.message, client_id: pending.id }));
    send.disabled = true;
    clearTimeout(ackTimer);
    ackTimer = setTimeout(() => socket?.close(), 8000);
}

function handleMessage(event) {
    const message = JSON.parse(event.data);
    if (message.type === "error") {
        clearTimeout(ackTimer);
        pending = null;
        send.disabled = !ready;
        showFeedback(message.detail);
        return;
    }
    if (message.type === "ack") {
        if (pending?.id === message.client_id) {
            if (input.value.trim() === pending.message) input.value = "";
            clearTimeout(ackTimer);
            pending = null;
            send.disabled = !ready;
            showFeedback();
        }
        showIncoming(message, true, true);
    } else if (message.type === "message") {
        showIncoming(message, false, true);
    }
}

function connect() {
    if (ended || suspended) return;
    const connection = new WebSocket(socketUrl);
    socket = connection;
    connection.addEventListener("open", () => syncHistory(connection));
    connection.addEventListener("message", event => {
        if (socket === connection && !ended && !suspended) handleMessage(event);
    });
    connection.addEventListener("close", async (event) => {
        if (socket !== connection || ended || suspended) return;
        syncController?.abort();
        clearTimeout(ackTimer);
        if (event.code === 4401) {
            stopChat("Signed out", "Sign in again to continue chatting.");
            return;
        }
        if (event.code === 4404) {
            stopChat("Room closed", "This room is no longer available.");
            return;
        }
        if (event.code === 4429) showFeedback("Messages were sent too quickly. Reconnecting shortly.");
        statusChanged("Reconnecting", "pending");
        // A browser can report a rejected handshake as 1006. Check the HTTP status for details.
        if (event.code === 1006) {
            try {
                await loadHistory("after", cursor, AbortSignal.timeout(4000));
            } catch {
                // Keep retrying while offline.
            }
        }
        if (!ended && !suspended && socket === connection) {
            const delay = event.code === 4429 ? 5500 : Math.min(1000 * 2 ** attempts++, 15000);
            retryTimer = setTimeout(connect, delay + Math.random() * 400);
        }
    });
}

older.hidden = !hasOlder;
older.addEventListener("click", async () => {
    older.disabled = true;
    const first = list.firstElementChild;
    try {
        const page = await loadHistory("before", first.dataset.messageId);
        if (!page || ended) return;
        const anchor = first.getBoundingClientRect().top;
        for (const message of [...page.messages].reverse()) renderMessage(message);
        hasOlder = page.has_more;
        older.hidden = !hasOlder;
        transcript.scrollTop += first.getBoundingClientRect().top - anchor;
        if (older.hidden) transcript.focus({ preventScroll: true });
    } catch {
        showFeedback("Earlier messages could not be loaded. Try again.");
    } finally {
        older.disabled = false;
    }
});

function messageId() {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

form.addEventListener("submit", event => {
    event.preventDefault();
    const message = input.value.trim();
    if (!ready || !message || pending || socket?.readyState !== WebSocket.OPEN) return;
    pending = { id: messageId(), message };
    sendPending();
    input.focus();
});
input.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        form.requestSubmit();
    }
});
transcript.addEventListener("scroll", () => {
    if (nearBottom()) latest.hidden = true;
    scheduleRead();
});
latest.addEventListener("click", () => {
    jumpToLatest();
    transcript.focus({ preventScroll: true });
});

for (const timestamp of list.querySelectorAll("time")) {
    timestamp.textContent = formatter.format(new Date(timestamp.dateTime));
}
if (focused) {
    jumpToLatest();
} else {
    input.disabled = false;
    const firstUnread = showUnreadMarker();
    if (firstUnread) transcript.scrollTop += firstUnread.getBoundingClientRect().top - transcript.getBoundingClientRect().top - 16;
    else jumpToLatest();
    connect();
    setInterval(() => {
        if (!ended && !suspended && socket?.readyState === WebSocket.OPEN) syncHistory(socket);
    }, 30000);
}

window.addEventListener("focus", scheduleRead);
document.addEventListener("visibilitychange", scheduleRead);
window.addEventListener("online", () => {
    if (!ended && !suspended && socket?.readyState === WebSocket.CLOSED) {
        clearTimeout(retryTimer);
        attempts = 0;
        connect();
    }
});

async function refreshMembers() {
    if (!members.open || ended || document.hidden) return;
    try {
        const response = await fetch(members.dataset.membersUrl, { cache: "no-store", signal: AbortSignal.timeout(5000) });
        if (!response.ok || ended) return;
        const html = new DOMParser().parseFromString(await response.text(), "text/html");
        const updated = html.querySelector("[data-member-list]");
        const current = members.querySelector("[data-member-list]");
        if (updated && !current.contains(document.activeElement)) current.replaceWith(updated);
    } catch {
        // Keep the last member list while offline.
    }
}

if (members) {
    members.addEventListener("toggle", refreshMembers);
    window.addEventListener("focus", refreshMembers);
    setInterval(refreshMembers, 12000);
}

window.addEventListener("pagehide", () => {
    suspended = true;
    clearTimeout(retryTimer);
    clearTimeout(ackTimer);
    clearTimeout(readTimer);
    syncController?.abort();
    socket?.close();
});
window.addEventListener("pageshow", event => {
    if (event.persisted && focused) {
        location.reload();
    } else if (event.persisted && !ended) {
        suspended = false;
        statusChanged("Connecting", "pending");
        connect();
    }
});
