// Popup: live fetch -> fall back to cache -> friendly offline message.
const MAX_ITEMS = 15;
const listEl = document.getElementById("list");
const statusEl = document.getElementById("status");

function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function relativeTime(iso) {
  const seconds = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (isNaN(seconds)) return "";
  if (seconds < 60) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return minutes + "m ago";
  const hours = Math.round(minutes / 60);
  if (hours < 24) return hours + "h ago";
  return Math.round(hours / 24) + "d ago";
}

async function fetchLive() {
  // Abort if the network hangs, so we fall back to cache quickly.
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch(FEED_URL, { cache: "no-store", signal: controller.signal });
    if (!response.ok) throw new Error("HTTP " + response.status);
    const feed = await response.json();
    chrome.storage.local.set({ feed, lastUpdate: Date.now() }); // keep cache fresh
    return feed;
  } finally {
    clearTimeout(timer);
  }
}

async function loadCache() {
  const { feed } = await chrome.storage.local.get("feed");
  return feed || null;
}

// Only open links that point at our own domain.
function postUrl(post) {
  const url = post.post_url || "";
  if (url.startsWith(SITE_DOMAIN + "/")) return url;
  return SITE_DOMAIN + "/?slug=" + encodeURIComponent(post.id || "");
}

function render(feed, cached) {
  const posts = (Array.isArray(feed.posts) ? feed.posts : []).slice(0, MAX_ITEMS);
  statusEl.innerHTML = escapeHtml(posts.length + " stories")
    + (cached ? '<span class="cached">(cached)</span>' : "");

  if (!posts.length) {
    listEl.innerHTML = '<div class="message">No stories yet. Check back soon.</div>';
    return;
  }

  listEl.innerHTML = posts.map((post, i) => `
    <button class="item" data-index="${i}">
      <span class="${post.category === "ai" ? "badge ai" : "badge"}">${escapeHtml(post.category)}</span>${post.hot === true ? '<span class="hot">&#128293; Hot</span>' : ""}
      <div class="headline">${escapeHtml(post.headline)}</div>
      <div class="meta">${escapeHtml(relativeTime(post.created_at))} · ${escapeHtml(post.source_name)}</div>
    </button>`).join("");

  listEl.querySelectorAll(".item").forEach((el) => {
    el.addEventListener("click", () => {
      chrome.tabs.create({ url: postUrl(posts[Number(el.dataset.index)]) });
    });
  });
}

async function start() {
  try {
    render(await fetchLive(), false);
    return;
  } catch (err) {
    console.warn("[news] live fetch failed, trying cache:", err);
  }
  try {
    const cached = await loadCache();
    if (cached) {
      render(cached, true);
      return;
    }
  } catch (err) {
    console.warn("[news] cache read failed:", err);
  }
  statusEl.textContent = "Offline";
  listEl.innerHTML = '<div class="message">You appear to be offline and nothing is cached yet.<br>Try again in a moment.</div>';
}

start();
