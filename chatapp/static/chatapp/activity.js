const roomBadges = [...document.querySelectorAll("[data-room-count]")];
const inboxBadge = document.querySelector("#inbox-count");
const activityUrl = new URL(document.body.dataset.activityUrl, window.location.href);

for (const badge of roomBadges) activityUrl.searchParams.append("room", badge.dataset.roomCount);

let refreshing = false;

function showCount(badge, count, label) {
    badge.hidden = !count;
    if (!count) return;
    const accessibleLabel = document.createElement("span");
    accessibleLabel.className = "sr-only";
    accessibleLabel.textContent = " " + label;
    badge.replaceChildren(count > 99 ? "99+" : String(count), accessibleLabel);
}

async function refreshActivity() {
    if (refreshing || document.hidden) return;
    refreshing = true;
    try {
        const response = await fetch(activityUrl, { cache: "no-store", signal: AbortSignal.timeout(6000) });
        if (!response.ok) return;
        const data = await response.json();
        showCount(inboxBadge, data.inbox_count, "new items");
        for (const badge of roomBadges) {
            const id = badge.dataset.roomCount;
            if (!(id in data.room_counts)) {
                badge.closest("li").hidden = true;
            } else {
                showCount(badge, data.room_counts[id], "unread");
            }
        }
    } catch {
        // Keep the last known counts while offline.
    } finally {
        refreshing = false;
    }
}

refreshActivity();
setInterval(refreshActivity, 12000);
window.addEventListener("focus", refreshActivity);
document.addEventListener("visibilitychange", refreshActivity);
