"use strict";
/* 店员台、现场调试共用的小工具：建元素、请求、提示条、登录。 */
const $ = id => document.getElementById(id);
const el = (tag, attrs = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) k.startsWith("on") ? n.addEventListener(k.slice(2), v) : v === true ? n.setAttribute(k, "") : v !== false && v != null && n.setAttribute(k, v);
  n.append(...kids.flat().filter(x => x != null));
  return n;
};
async function api(path, body, raw) {
  const o = { headers: { "X-Shop": "1" } };
  if (body !== undefined) Object.assign(o, { method: "POST", body: raw ? body : JSON.stringify(body) });
  const r = await fetch(path, { ...o, signal: AbortSignal.timeout ? AbortSignal.timeout(raw ? 60000 : 8000) : undefined });
  const j = await r.json();
  if (r.status === 401) { window.show?.(null); throw Error("请先登录"); }
  if (!r.ok) throw Error(j.why || "没有成功");
  return j;
}
let timer;
function toast(t) { $("toast").textContent = t; $("toast").classList.add("on"); clearTimeout(timer); timer = setTimeout(() => $("toast").classList.remove("on"), 2600); }

/* 登录框：先看看是不是已经登录。enter 登录后执行，leave 登录失效时执行。 */
function login(enter, leave) {
  const box = $("login");
  const show = me => { box.hidden = !!me; $("app").hidden = !me; if (me) enter(me); else { leave?.(); $("pin").focus(); } };
  window.show = show;
  box.onsubmit = async e => {
    e.preventDefault(); $("wrong").hidden = true;
    try { const me = await api("/api/login", { pin: $("pin").value, name: $("name").value }); $("pin").value = ""; localStorage.name = $("name").value; me.role === "view" ? location.href = "/board" : show(me); }
    catch (err) { $("wrong").textContent = err.message; $("wrong").hidden = false; }
  };
  $("name").value = localStorage.name || "";
  (async function look() {
    try { const r = await fetch("/api/me").then(r => r.json()); $("shop").textContent = r.store; if (r.in && r.role === "view") return location.href = "/board"; show(r.in ? r : null); }
    catch (_) { setTimeout(look, 1500); }
  })();
}
