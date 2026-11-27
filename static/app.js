const $ = (sel) => document.querySelector(sel);
let state = null;
let editing = false;
let people = []; // everyone, from the overview

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json" },
    body: options.body && JSON.stringify(options.body),
  });
  // Login is handled by tinyauth in front of the app; an expired session gets a 401 here,
  // so reload to let tinyauth show its login page.
  if (res.status === 401) location.reload();
  checkVersion(res.headers.get("X-Dosy-Version"));
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Something went wrong");
  return data;
}

// Phones keep the home-screen app alive for days; reload when the server has newer code.
const myVersion = document.querySelector('meta[name="dosy-version"]').content;
function checkVersion(serverVersion) {
  if (!serverVersion || serverVersion === myVersion) return;
  try {
    // Only once per version, so a stale proxy cache can't cause a reload loop.
    if (sessionStorage.getItem("dosy-reloaded") === serverVersion) return;
    sessionStorage.setItem("dosy-reloaded", serverVersion);
  } catch {
    return;
  }
  location.reload();
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "style") node.style.cssText = value;
    else node.setAttribute(key, value);
  }
  node.append(...children);
  return node;
}

const avatar = (u) => el("span", { class: "avatar", style: `--c:${u.color}` }, u.emoji);
const longDate = (iso) => new Date(iso + "T12:00").toLocaleDateString("en-GB",
  { weekday: "long", day: "numeric", month: "long" });
const userId = () => decodeURIComponent(location.hash.slice(2)); // "#/daniel" -> "daniel"

/* ---------- Routing: "#" = overview, "#/<user>" = that person ---------- */

function route() {
  editing = false;
  return userId() ? load() : showOverview();
}

window.addEventListener("hashchange", route);

/* ---------- Overview ---------- */

async function showOverview() {
  const data = await api("/api/overview");
  $("#app").hidden = true;
  $("#overview").hidden = false;
  people = data.users;
  $("#ov-date").textContent = longDate(data.date);
  $("#logout").hidden = !data.logoutUrl;
  if (data.logoutUrl) $("#logout").href = data.logoutUrl;

  const waiting = data.users.filter((u) => u.state !== "done");
  $("#banner").className = "banner " + (waiting.length ? "waiting" : "all-done");
  $("#banner").textContent = !waiting.length ? "Everyone has taken their pills today 🎉"
    : waiting.length === data.users.length ? "Nobody has taken their pills yet today"
    : `Still waiting for ${waiting.map((u) => u.name).join(" & ")}`;

  $("#people").replaceChildren(...data.users.map((u) => {
    const status = {
      done: `👍 Taken at ${u.takenAt}`,
      partial: `🟡 ${u.taken} of ${u.total} taken`,
      none: "⏳ Not taken yet",
    }[u.state];
    return el("a", { class: `person ${u.state}`, href: `#/${encodeURIComponent(u.id)}` },
      avatar(u),
      el("span", { class: "person-text" },
        el("span", { class: "person-name" }, u.name),
        el("span", { class: "person-status" }, status)),
      el("span", { class: "person-streak" }, `🔥 ${u.streak}`));
  }));
  syncNotify();
}

/* ---------- One person ---------- */

async function load() {
  try {
    render(await api(`/api/u/${encodeURIComponent(userId())}`));
  } catch {
    location.hash = "";
  }
}

function render(data) {
  state = data;
  $("#overview").hidden = true;
  $("#app").hidden = false;

  $("#who").replaceChildren(data.user.emoji + " " + data.user.name);
  $("#streak").textContent = `🔥 ${data.streak}`;
  $("#date").textContent = longDate(data.date);

  const big = $("#big");
  big.className = "big " + data.state;
  const taken = data.meds.filter((m) => m.taken).length;
  if (data.state === "done") {
    big.querySelector(".big-emoji").textContent = "👍";
    big.querySelector(".big-label").textContent = "Done!";
    $("#sub").textContent = `Taken at ${data.takenAt}` +
      (data.streak > 1 ? ` · ${data.streak} days in a row!` : "");
  } else if (data.state === "partial") {
    big.querySelector(".big-emoji").textContent = "💊";
    big.querySelector(".big-label").textContent = "Take the rest";
    $("#sub").textContent = `${taken} of ${data.meds.length} taken`;
  } else {
    big.querySelector(".big-emoji").textContent = "💊";
    big.querySelector(".big-label").textContent = "Took them!";
    $("#sub").textContent = "Not taken yet today";
  }
  $("#undo").hidden = data.state === "none";

  renderMeds(data);

  $("#best").textContent = `Best streak: ${data.best} ${data.best === 1 ? "day" : "days"}`;
  // Past days are buttons, so a day missed (e.g. app was down) can be filled in afterwards.
  $("#cal").replaceChildren(...data.history.map((d) => d.today ? el("div", {
    class: `${d.state} today`, title: d.date,
  }, d.day) : el("button", {
    class: d.state, title: d.date, onclick: () => fixDay(d),
  }, d.day)));
}

function fixDay(d) {
  const when = longDate(d.date);
  const taken = d.state !== "done";
  if (confirm(taken ? `Mark ${when} as taken?` : `Clear ${when}? It will count as missed.`)) {
    act(`/day/${d.date}`, "POST", { taken });
  }
}

function renderMeds(data) {
  const items = data.meds.map((m) => el("li", {},
    el("button", {
      class: "check" + (m.taken ? " on" : ""),
      "aria-label": (m.taken ? "Untick " : "Tick ") + m.name,
      onclick: () => act(`/meds/${m.id}/toggle`),
    }, m.taken ? "✓" : ""),
    el("span", { class: "med-name" }, m.name),
    editing ? el("button", {
      class: "remove", "aria-label": "Remove " + m.name,
      onclick: () => confirm(`Remove ${m.name}?`) && act(`/meds/${m.id}`, "DELETE"),
    }, "✕") : ""));
  if (!items.length) {
    items.push(el("li", { class: "empty-note" },
      "No medicines yet. Tap Edit to add the ones taken each morning."));
  }
  $("#meds").replaceChildren(...items);
  $("#add").hidden = !editing;
  $("#edit").textContent = editing ? "Done" : "Edit";
}

async function act(path, method = "POST", body) {
  try {
    render(await api(`/api/u/${encodeURIComponent(state.user.id)}${path}`, { method, body }));
  } catch (err) {
    alert(err.message);
  }
}

$("#big").addEventListener("click", async () => {
  if (state.state === "done") return;
  await act("/take");
  if (state.state === "done") celebrate();
});
$("#undo").addEventListener("click", () => act("/undo"));
$("#edit").addEventListener("click", () => {
  editing = !editing;
  renderMeds(state);
  if (editing) $("#add-name").focus();
});
$("#add").addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = $("#add-name").value.trim();
  if (!name) return;
  await act("/meds", "POST", { name });
  $("#add-name").value = "";
});

/* ---------- Push reminders ---------- */

const pushSupported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
const swReady = pushSupported ? navigator.serviceWorker.register("sw.js") : null;
let pushKey = null;

async function currentSub() {
  const reg = await swReady;
  return reg && reg.pushManager.getSubscription();
}

function showNotify(userIds) {
  const names = userIds.map((id) => people.find((u) => u.id === id)?.name).filter(Boolean);
  $("#notify").checked = names.length > 0;
  $("#notify-who").textContent = names.length ? "For " + names.join(" & ") : "Off";
}

// Show whether this phone is subscribed, and for whom (the server is the source of truth).
async function syncNotify() {
  if (!pushSupported) return showNotify([]);
  try {
    const sub = await currentSub();
    if (!sub || Notification.permission !== "granted") return showNotify([]);
    showNotify((await api("/api/push/status", { method: "POST", body: { endpoint: sub.endpoint } })).users);
  } catch {
    showNotify([]);
  }
}

$("#notify").addEventListener("change", async (e) => {
  const turnOn = e.target.checked;
  e.target.checked = !turnOn; // keep the old state until it actually changed
  if (!turnOn) {
    const sub = await currentSub();
    if (sub) {
      await api("/api/push/unsubscribe", { method: "POST", body: { endpoint: sub.endpoint } });
      await sub.unsubscribe();
    }
    return showNotify([]);
  }
  if (!pushSupported) {
    return alert("Notifications need Dosy opened from the Home Screen icon (iOS 16.4 or newer).");
  }
  if (Notification.permission === "denied") {
    return alert("Notifications are blocked. Allow them in Settings → Notifications → Dosy.");
  }
  if (!pushKey) pushKey = await api("/api/push/key").catch(() => null);
  $("#notify-info").textContent = `This phone gets a reminder at ${pushKey?.remindAt || "12:00"} ` +
    "if they haven't taken their pills.";
  $("#notify-error").textContent = "";
  $("#notify-people").replaceChildren(...people.map((u) => el("label", { class: "pick-item" },
    el("input", { type: "checkbox", value: u.id }), avatar(u), el("span", {}, u.name))));
  $("#notify-dialog").showModal();
});

$("#notify-save").addEventListener("click", async (e) => {
  e.preventDefault();
  const users = [...document.querySelectorAll("#notify-people input:checked")].map((i) => i.value);
  const error = $("#notify-error");
  if (!users.length) return (error.textContent = "Pick at least one person.");
  const save = e.currentTarget;
  save.disabled = true;
  try {
    // Ask first, straight from the tap: iOS only shows the prompt for a direct user action.
    if (await Notification.requestPermission() !== "granted") {
      throw new Error("Notifications weren't allowed. Turn them on in Settings → Notifications → Dosy.");
    }
    if (!pushKey) pushKey = await api("/api/push/key");
    const reg = await swReady;
    const sub = await reg.pushManager.getSubscription() ||
      await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: pushKey.key });
    const res = await api("/api/push/subscribe", { method: "POST", body: { subscription: sub.toJSON(), users } });
    showNotify(res.users);
    $("#notify-dialog").close();
  } catch (err) {
    error.textContent = err.message;
  } finally {
    save.disabled = false;
  }
});

function celebrate() {
  if (navigator.vibrate) navigator.vibrate(60);
  const emojis = ["🎉", "✨", "💊", "⭐", "💜"];
  for (let i = 0; i < 28; i++) {
    const c = el("span", {
      class: "confetti",
      style: `left:${Math.random() * 100}vw; animation-duration:${1.6 + Math.random() * 1.4}s;` +
        `animation-delay:${Math.random() * 0.3}s`,
    }, emojis[i % emojis.length]);
    document.body.append(c);
    c.addEventListener("animationend", () => c.remove());
  }
}

/* ---------- Pull to refresh (iOS home-screen apps have none built in) ---------- */

const PULL_AT = 80;
const ptr = el("div", { class: "ptr", "aria-hidden": "true" }, "↻");
document.body.prepend(ptr);
let pullStart = null;
let pulled = 0;

function setPull(px) {
  ptr.style.transform = `translate(-50%, ${Math.min(px, 120) * 0.7}px) rotate(${px * 3}deg)`;
  ptr.style.opacity = Math.min(1, px / PULL_AT);
  ptr.classList.toggle("ready", px >= PULL_AT);
}

addEventListener("touchstart", (e) => {
  const atTop = scrollY <= 0 && !document.querySelector("dialog[open]");
  pullStart = atTop && e.touches.length === 1 ? e.touches[0].clientY : null;
  pulled = 0;
}, { passive: true });
addEventListener("touchmove", (e) => {
  if (pullStart === null) return;
  pulled = Math.max(0, e.touches[0].clientY - pullStart);
  setPull(pulled);
}, { passive: true });
addEventListener("touchend", () => {
  if (pullStart === null) return;
  pullStart = null;
  if (pulled >= PULL_AT) {
    ptr.classList.add("spin");
    location.reload(); // index.html is no-cache and links hashed CSS/JS, so styling is fresh too
  } else {
    setPull(0);
  }
}, { passive: true });

// Refresh when coming back to the app (new day, someone else ticked).
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !editing) route();
});

route();
