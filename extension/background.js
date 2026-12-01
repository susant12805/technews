// Service worker: refreshes the feed cache every 15 minutes.
importScripts("config.js"); // defines FEED_URL

const ALARM_NAME = "refreshFeed";

async function refreshFeed() {
  try {
    const response = await fetch(FEED_URL, { cache: "no-store" });
    if (!response.ok) throw new Error("HTTP " + response.status);
    const feed = await response.json();
    await chrome.storage.local.set({ feed, lastUpdate: Date.now() });
    console.log("[news] feed cached:", (feed.posts || []).length, "posts");
  } catch (err) {
    console.warn("[news] refresh failed:", err); // logged, never thrown
  }
}

function ensureAlarm() {
  chrome.alarms.get(ALARM_NAME, (alarm) => {
    if (!alarm) chrome.alarms.create(ALARM_NAME, { periodInMinutes: 15 });
  });
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create(ALARM_NAME, { periodInMinutes: 15 });
  refreshFeed();
});

// Alarms usually survive restarts, but re-create defensively.
chrome.runtime.onStartup.addListener(ensureAlarm);

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM_NAME) refreshFeed();
});
