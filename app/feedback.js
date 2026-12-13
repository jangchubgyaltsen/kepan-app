// 反馈：右侧可拖动的小按钮 → 一个输入框 → 发到负责人的 Google 表单（免登录）。
// 附带信息（名字、页面、正在看的内容、版本、设备）由程序自动带上，界面上不写说明。
// 没网或发送失败时存在本机队列里，联网（online 事件）或下次打开时自动补发。
(function(){
"use strict";
// 负责人的 Google 表单：form 填表单的 formResponse 地址，text / info 填两个问题的 entry 编号。
// 还没填的时候，反馈先存在本机，填好发布后会自动补发。
const FB = window.KEPAN_FEEDBACK || {
  form: "https://docs.google.com/forms/d/e/1FAIpQLSeAmidu3lf0kUx0WdSmZ8FAwxFZsScvMJ8y7S2hRzK-gFPMlQ/formResponse",
  text: "entry.319823495",   // 反馈内容
  info: "entry.1199262923"   // 附带信息
};
const QK = "kp-fb-queue", PK = "kp-fb-pos", DK = "kp-fb-draft", NK = "kp-fb-name";
const dev = document.getElementById("device");
if (!dev) return;

const ls = {
  get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }
};
const G = n => { try { return (0, eval)(n); } catch (e) { return undefined; } }; // 读 app.js 里的全局 let/const

function toast(t) { const f = G("toastNow"); if (typeof f === "function") f(t); }

// ---- 附带信息 ----
const PAGE = { home: "书架", reader: "阅读", study: "练习", settings: "设置", import: "导入" };
function nodeTxt(n) { return n ? [n.code, n.title].filter(Boolean).join(" ") : ""; }
function infoText() {
  const ST = G("ST") || {}, BK = G("BK"), CUR = G("CUR"), SS = G("SS");
  const scr = ST.screen || "";
  let page = PAGE[scr] || scr;
  if (scr === "reader" && ST.tocOpen) page += (ST.view === "map" ? " · 导图" : " · 目录");
  let what = "";
  if (scr === "reader" && BK) what = "《" + (BK.title || "") + "》" + (CUR ? " " + nodeTxt(CUR) : "");
  else if (scr === "study" && SS) {
    const t = SS.t, B = SS.B;
    what = (B ? "《" + B.title + "》" : "") + (t && t.n ? " " + nodeTxt(t.n) : "") + (t && t.k ? "（" + t.k + "）" : "") + (SS.q ? " 第" + Math.min(SS.i + 1, SS.q.length) + "/" + SS.q.length + "题" : "");
  } else if (BK) what = "最近的书：《" + (BK.title || "") + "》";
  const sa = matchMedia("(display-mode: standalone)").matches || navigator.standalone ? "主屏幕" : "浏览器";
  const dvc = navigator.userAgent + " | " + screen.width + "×" + screen.height + " @" + (devicePixelRatio || 1) + " | 窗口 " + innerWidth + "×" + innerHeight + " | " + sa + " | " + (navigator.language || "");
  return [
    "名字：" + (ls.get(NK, "") || "（未填）"),
    "页面：" + page,
    "内容：" + (what || "—"),
    "版本：" + (G("APPVER") || "?"),
    "设备：" + dvc,
    "时间：" + new Date().toLocaleString("zh-CN", { hour12: false })
  ].join("\n");
}

// ---- 发送与离线队列 ----
const ready = () => !!(FB.form && FB.text && FB.info);
async function post(item) {
  const body = new URLSearchParams();
  body.set(FB.text, item.text);
  body.set(FB.info, item.info + (item.queued ? "\n（离线时写的，" + new Date(item.at).toLocaleString("zh-CN", { hour12: false }) + "）" : ""));
  // no-cors 拿不到回应；只要请求发出去没报错就算送到
  await fetch(FB.form, { method: "POST", mode: "no-cors", body });
}
let flushing = false;
async function flush() {
  if (flushing || !ready() || navigator.onLine === false) return;
  const q = ls.get(QK, []);
  if (!q.length) return;
  flushing = true;
  const left = [];
  for (const it of q) {
    try { await post(Object.assign({}, it, { queued: true })); } catch (e) { left.push(it); }
  }
  ls.set(QK, left);
  flushing = false;
}
async function send(text) {
  const item = { text, info: infoText(), at: Date.now() };
  if (ready() && navigator.onLine !== false) {
    try { await post(item); return true; } catch (e) {}
  }
  const q = ls.get(QK, []); q.push(item); ls.set(QK, q.slice(-50));
  return false;
}
addEventListener("online", flush);
setTimeout(flush, 4000);

// ---- 浮动按钮（可拖动，松手贴到左右边） ----
const fab = document.createElement("button");
fab.className = "fbk fbk-fab";
fab.type = "button";
fab.setAttribute("aria-label", "反馈");
fab.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M4.5 5.5h15a1.5 1.5 0 0 1 1.5 1.5v9a1.5 1.5 0 0 1-1.5 1.5H10l-4.2 3.2c-.4.3-.8 0-.8-.4V17.5h-.5A1.5 1.5 0 0 1 3 16V7a1.5 1.5 0 0 1 1.5-1.5Z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><circle cx="8.5" cy="11.5" r="1.1" fill="currentColor"/><circle cx="12" cy="11.5" r="1.1" fill="currentColor"/><circle cx="15.5" cy="11.5" r="1.1" fill="currentColor"/></svg>';
dev.appendChild(fab);

let pos = ls.get(PK, { side: "r", y: .7 });
function place() {
  const H = dev.clientHeight, s = fab.offsetHeight || 40;
  const top = Math.max(8, Math.min(H - s - 8, pos.y * H - s / 2));
  fab.style.top = top + "px";
  fab.classList.toggle("l", pos.side === "l");
  fab.style.left = pos.side === "l" ? "0px" : "";
  fab.style.right = pos.side === "l" ? "" : "0px";
}
place();
addEventListener("resize", place);

let drag = null;
fab.addEventListener("pointerdown", e => {
  if (e.button > 0) return;
  const r = dev.getBoundingClientRect(), f = fab.getBoundingClientRect();
  drag = { id: e.pointerId, x0: e.clientX, y0: e.clientY, dx: e.clientX - f.left, dy: e.clientY - f.top, r, moved: false };
  fab.setPointerCapture(e.pointerId);
});
fab.addEventListener("pointermove", e => {
  if (!drag || e.pointerId !== drag.id) return;
  if (!drag.moved && Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) < 6) return;
  drag.moved = true;
  fab.classList.add("drag");
  const s = fab.offsetWidth, r = drag.r;
  const x = Math.max(0, Math.min(r.width - s, e.clientX - r.left - drag.dx));
  const y = Math.max(8, Math.min(r.height - s - 8, e.clientY - r.top - drag.dy));
  fab.style.left = x + "px"; fab.style.right = ""; fab.style.top = y + "px";
});
function endDrag(e) {
  if (!drag || e.pointerId !== drag.id) return;
  const d = drag; drag = null;
  fab.classList.remove("drag");
  if (!d.moved) return;
  fab._moved = true; setTimeout(() => fab._moved = false, 0);
  const f = fab.getBoundingClientRect(), r = d.r;
  pos = { side: (f.left + f.width / 2 - r.left) < r.width / 2 ? "l" : "r", y: (f.top + f.height / 2 - r.top) / r.height };
  ls.set(PK, pos); place();
}
fab.addEventListener("pointerup", endDrag);
fab.addEventListener("pointercancel", endDrag);
fab.addEventListener("click", e => { if (fab._moved) { e.preventDefault(); return; } open(); });

// ---- 弹窗：只有一个输入框 ----
let ov = null;
function open() {
  if (ov) return;
  ov = document.createElement("div");
  ov.className = "fbk fbk-ov";
  ov.innerHTML = '<div class="fbk-d" role="dialog" aria-label="反馈"><div class="fbk-h"><b>反馈</b><button type="button" class="fbk-x" aria-label="关闭">✕</button></div>' +
    '<textarea class="fbk-t" rows="5" placeholder="哪里不对，或者希望怎样，都可以写"></textarea>' +
    '<button type="button" class="fbk-s" disabled>发送</button></div>';
  dev.appendChild(ov);
  const ta = ov.querySelector(".fbk-t"), sb = ov.querySelector(".fbk-s");
  ta.value = ls.get(DK, "");
  const upd = () => { sb.disabled = !ta.value.trim(); };
  upd();
  ta.addEventListener("input", () => { ls.set(DK, ta.value); upd(); });
  ov.addEventListener("click", e => { if (e.target === ov) close(); });
  ov.querySelector(".fbk-x").onclick = close;
  sb.onclick = async () => {
    const t = ta.value.trim(); if (!t) return;
    sb.disabled = true;
    const ok = await send(t);
    ls.set(DK, "");
    close();
    toast(ok ? "已收到，感恩" : "已存好，联网后自动送出");
  };
  setTimeout(() => ta.focus(), 60);
}
function close() { if (!ov) return; ov.remove(); ov = null; }
addEventListener("keydown", e => { if (e.key === "Escape" && ov) close(); });

window.kepanFeedback = { open, flush, infoText };
})();
