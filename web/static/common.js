// Shared helpers: demo access code, API calls, server-sent events, formatting.
const Jawab = (() => {
  const KEY = "jawab-code";
  const params = new URLSearchParams(location.search);
  // ?embed=1 (used by the Try-it page's side-by-side panes) hides the header and explainer text.
  const embedded = params.get("embed") === "1" || window.self !== window.top;
  if (embedded) document.documentElement.classList.add("embed");
  if (params.get("code")) {
    try { localStorage.setItem(KEY, params.get("code")); } catch {}
  }
  const code = () => {
    try { return localStorage.getItem(KEY) || ""; } catch { return params.get("code") || ""; }
  };
  let asking = false;
  const askCode = (msg) => {
    if (asking) return; asking = true;
    const c = prompt(msg || "Enter the demo access code (it is on the GitHub & Demo slide of the deck)");
    asking = false;
    if (c && c.trim()) { try { localStorage.setItem(KEY, c.trim()); } catch {} location.reload(); }
  };
  // Check the code as soon as the page loads, so a missing/wrong code is caught before the first call.
  if (!embedded) fetch("/api/state", { headers: { "x-access-code": code() } })
    .then((r) => { if (r.status === 401) askCode(code() ? "That access code didn't work. Enter the demo access code" : undefined); })
    .catch(() => {});

  async function api(path, opts = {}) {
    const res = await fetch(path, { ...opts, headers: { "x-access-code": code(), ...(opts.headers || {}) } });
    if (res.status === 401) { askCode(); throw new Error("access code required"); }
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.error || res.statusText);
    return body;
  }

  function events(onMessage) {
    // The server ends each stream after 2 minutes (so closed tabs don't hold a slot) and says
    // "reconnect" first: open the next stream before closing this one, so no message is missed.
    const open = () => {
      const es = new EventSource(`/api/events?code=${encodeURIComponent(code())}`);
      es.onmessage = (e) => {
        let m; try { m = JSON.parse(e.data); } catch { return; }
        if (m.type === "reconnect") { if (!es.replaced) { es.replaced = true; open(); setTimeout(() => es.close(), 3000); } return; }
        if (!es.replaced) try { onMessage(m); } catch {}  // the new stream has it: never handle a message twice
      };
      es.onerror = () => { es.close(); if (!es.replaced) { es.replaced = true; setTimeout(open, 1500); } };
    };
    open();
  }

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const ago = (t) => {
    if (!t) return "";
    const s = Math.max(0, Math.round(Date.now() / 1000 - t));
    return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : `${Math.round(s / 3600)}h ago`;
  };
  const secs = (v) => (v == null ? "—" : v < 90 ? `${Math.round(v)}s` : `${(v / 60).toFixed(1)} min`);

  const STEPS = [
    ["open", "Gap found"],
    ["answered", "Owner answered"],
    ["called_back", "Customer told"],
    ["published", "On website"],
    ["verified", "Verified live"],
  ];

  // The business in use. Pages hold templates like data-biz="Call the {kind_short}" and are filled from its
  // profile, so the same pages serve any business ({Kind} is kind_short capitalised).
  let profile = null;
  const fill = (t) => String(t).replace(/\{(\w+)\}/g, (_, k) =>
    k === "Kind" ? (profile.kind_short || "").replace(/^./, (c) => c.toUpperCase()) : (profile[k] ?? ""));
  const applyProfile = (root = document) => {
    root.querySelectorAll("[data-biz]").forEach((el) => { el.textContent = fill(el.dataset.biz); });
    root.querySelectorAll("[data-biz-html]").forEach((el) => { el.innerHTML = fill(el.dataset.bizHtml); });
  };
  function setProfile(p) { profile = p; applyProfile(); return p; }
  async function loadProfile() { return setProfile((await api("/api/state")).profile); }

  // Any page with business templates fills them in as soon as it loads.
  document.addEventListener("DOMContentLoaded", () => {
    if (!profile && document.querySelector("[data-biz], [data-biz-html]")) loadProfile().catch(() => {});
    bizSelect().catch(() => {});
  });

  // A business dropdown in the header of every page: one portal, any business (switches the demo line).
  async function bizSelect() {
    const top = document.querySelector("header.top");
    if (!top || embedded) return;
    const { active, businesses } = await api("/api/businesses");
    const sel = document.createElement("select");
    sel.className = "bizsel"; sel.title = "Which business Jawab answers for"; sel.setAttribute("aria-label", "Business");
    sel.innerHTML = businesses.map((b) => `<option value="${b.id}"${b.id === active ? " selected" : ""}>${b.emoji} ${esc(b.name)}</option>`).join("");
    sel.onchange = async () => {
      sel.disabled = true;
      await api(`/api/business/${sel.value}`, { method: "POST" });
      location.reload();
    };
    top.querySelector(".brand").after(sel);
  }

  return { api, events, esc, ago, secs, code, askCode, embedded, STEPS, fill, applyProfile, loadProfile, setProfile, get profile() { return profile; } };
})();
