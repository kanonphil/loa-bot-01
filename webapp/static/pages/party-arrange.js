// 공대 상세 "자리 배치" 모드 — 파티장(또는 관리자 모드)에게만 실린다.
//   · 카드를 다른 자리로 끌어 놓기(PC) / 두 칸을 차례로 누르기(휴대폰·키보드 Enter) → 다른 사람이면 맞바꾸고 빈칸이면 옮긴다.
//   · 바뀐 자리를 모아 "배치 저장" 한 번에 전체 자리표를 보낸다(POST /parties/{id}/arrange, JSON).
//   · 옆의 "초대할 수 있는 길드원"을 빈자리로 끌어 놓거나(누른 뒤 빈자리 누르기) → 기존 초대(/parties/{id}/invite)를 그대로 부른다.
// party-live.js가 .page-content를 바꿔 끼우면 이 스크립트가 다시 실행된다 — 리스너는 패널 안 요소에만 단다.
(function () {
  "use strict";
  var root = document.querySelector('[data-pt="detail"]');
  var panel = root && root.querySelector("[data-pa]");
  var opener = root && root.querySelector("[data-pa-open]");
  if (!panel || !opener) return;

  var mid = panel.getAttribute("data-party");
  var groupsEl = root.querySelector("#slot-groups");
  var board = panel.querySelector("#pa-board");
  var poolList = panel.querySelector("#pa-pool-list");
  var statusEl = panel.querySelector("#pa-status");
  var saveBtn = panel.querySelector("[data-pa-save]");
  var resetBtn = panel.querySelector("[data-pa-reset]");
  var closeBtn = panel.querySelector("[data-pa-close]");

  var data = { users: [], invitable_slots: [] };
  try { data = JSON.parse(root.querySelector("#pa-data").textContent) || data; } catch (e) { /* 초대 목록 없이 배치만 */ }

  function toast(kind, msg) { if (window.showToast) window.showToast(kind, msg); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  // ── 지금 자리표를 화면(서버가 그린 #slot-groups)에서 읽는다 ──
  var groups = [];      // [{no, slots:[slot_number...]}]
  var start = {};       // slot_number → member | null (저장된 상태)
  var reserved = {};    // slot_number → true (초대 대기 중 — 옮겨 놓을 수 없음)
  var invitable = {};
  (data.invitable_slots || []).forEach(function (n) { invitable[n] = true; });
  [].forEach.call(groupsEl.querySelectorAll(".pt-group"), function (g, gi) {
    var grp = { no: Number(g.getAttribute("data-group")) || gi + 1, slots: [] };
    [].forEach.call(g.querySelectorAll(".pt-slot[data-slot]"), function (s) {
      var n = Number(s.getAttribute("data-slot"));
      grp.slots.push(n);
      if (s.classList.contains("filled")) {
        start[n] = {
          id: s.getAttribute("data-discord-id"),
          name: s.getAttribute("data-character-name"),
          cls: s.getAttribute("data-class") || "",
          sup: s.getAttribute("data-role") === "support",
          leader: s.hasAttribute("data-leader"),
          guest: s.hasAttribute("data-guest"),
        };
      } else {
        start[n] = null;
        if (!invitable[n]) reserved[n] = true;
      }
    });
    groups.push(grp);
  });
  var multi = groups.length > 1;
  var users = (data.users || []).slice();

  var slots = {};       // 지금 화면의 배치
  var picked = null;    // {kind:"slot", n} | {kind:"user", id}
  var drag = null;      // 끌고 있는 것 — picked와 같은 모양
  var busy = false;

  function resetSlots() { slots = {}; Object.keys(start).forEach(function (k) { slots[k] = start[k]; }); }
  resetSlots();

  function idOf(m) { return m ? m.id : null; }
  function changedCount() {
    var n = 0;
    Object.keys(slots).forEach(function (k) { if (idOf(slots[k]) !== idOf(start[k])) n++; });
    return n;
  }
  function label(n) {
    for (var i = 0; i < groups.length; i++) {
      var j = groups[i].slots.indexOf(n);
      if (j >= 0) return (multi ? groups[i].no + "파티 " : "") + (j + 1) + "번";
    }
    return n + "번";
  }

  // ── 그리기 ───────────────────────────────────────────
  function render(focusKey) {
    board.textContent = "";
    groups.forEach(function (g) {
      var box = el("section", "pa-party");
      var sup = 0, cnt = 0;
      g.slots.forEach(function (n) { if (slots[n]) { cnt++; if (slots[n].sup) sup++; } });
      var head = el("div", "pa-party-h");
      head.appendChild(el("b", "", multi ? g.no + "파티" : "파티원"));
      // 서포터는 파티마다 1명 — 사람이 있는데 0명이거나 2명 이상이면 노란색으로 알린다(저장은 막지 않는다)
      var bad = cnt > 0 && sup !== 1;
      var line = el("span", bad ? "pa-warn" : "pt-meta", "서포터 " + sup + "명 · " + cnt + "/" + g.slots.length);
      if (bad) line.setAttribute("title", sup === 0 ? "이 파티에 서포터가 없습니다" : "이 파티에 서포터가 2명 이상입니다");
      head.appendChild(line);
      box.appendChild(head);
      var grid = el("div", "pa-grid");
      g.slots.forEach(function (n) { grid.appendChild(slotEl(n)); });
      box.appendChild(grid);
      board.appendChild(box);
    });
    var c = changedCount();
    statusEl.textContent = c ? "바뀐 자리 " + c + "칸 · 아직 저장 안 됨" : "바뀐 자리 없음";
    saveBtn.disabled = resetBtn.disabled = !c || busy;
    panel.classList.toggle("is-picking-user", !!(picked && picked.kind === "user"));
    renderPool();
    if (focusKey) focus(focusKey);
  }

  function slotEl(n) {
    var cell = el("div", "pa-slot");
    cell.setAttribute("data-n", n);
    var m = slots[n];
    var btn;
    if (m) {
      btn = el("button", "pa-card");
      btn.type = "button";
      btn.draggable = true;
      if (idOf(start[n]) !== m.id) btn.classList.add("is-moved");
      if (picked && picked.kind === "slot" && picked.n === n) btn.classList.add("is-picked");
      var nm = el("span", "pa-nm", m.name);
      var meta = el("span", "pa-cl");
      meta.appendChild(el("span", "pa-cls", m.cls));
      meta.appendChild(el("span", "pa-role" + (m.sup ? " is-sup" : ""), m.sup ? "서포터" : "딜러"));
      if (m.leader) meta.appendChild(el("span", "pa-tag", "파티장"));
      if (m.guest) meta.appendChild(el("span", "pa-tag", "게스트"));
      btn.appendChild(nm);
      btn.appendChild(meta);
      btn.setAttribute("aria-label", m.name + " " + m.cls + (m.sup ? " 서포터" : " 딜러") + ", " + label(n) + " 자리");
      btn.addEventListener("dragstart", function (e) {
        drag = { kind: "slot", n: n };
        picked = null;
        btn.classList.add("is-dragging");
        try { e.dataTransfer.setData("text/plain", "slot:" + n); e.dataTransfer.effectAllowed = "move"; } catch (err) { /* 일부 브라우저 */ }
      });
      btn.addEventListener("dragend", function () { drag = null; btn.classList.remove("is-dragging"); clearOver(); });
    } else if (reserved[n]) {
      cell.classList.add("is-reserved");
      btn = el("span", "pa-empty", "초대 중");
      btn.setAttribute("title", "초대 응답을 기다리는 자리라 옮겨 놓을 수 없습니다");
    } else {
      btn = el("button", "pa-empty", "빈자리");
      btn.type = "button";
      btn.setAttribute("aria-label", label(n) + " 빈자리");
    }
    if (btn.tagName === "BUTTON") btn.addEventListener("click", function () { onSlotClick(n); });
    if (!reserved[n] || m) {
      cell.addEventListener("dragover", function (e) {
        if (!drag) return;
        if (drag.kind === "user" && slots[n]) return; // 초대는 빈자리에만
        e.preventDefault();
        cell.classList.add("is-over");
      });
      cell.addEventListener("dragleave", function () { cell.classList.remove("is-over"); });
      cell.addEventListener("drop", function (e) {
        e.preventDefault();
        cell.classList.remove("is-over");
        var d = drag;
        drag = null;
        if (!d) return;
        if (d.kind === "slot") move(d.n, n);
        else if (d.kind === "user") invite(d.id, n);
      });
    }
    cell.appendChild(btn);
    return cell;
  }
  function clearOver() { [].forEach.call(board.querySelectorAll(".is-over"), function (c) { c.classList.remove("is-over"); }); }

  function renderPool() {
    poolList.textContent = "";
    if (!users.length) {
      poolList.appendChild(el("span", "pt-meta", "초대할 수 있는 길드원이 없습니다."));
      return;
    }
    users.forEach(function (u) {
      var b = el("button", "pa-user", u.representative || u.discord_id);
      b.type = "button";
      b.draggable = true;
      b.setAttribute("data-user", u.discord_id);
      b.setAttribute("aria-pressed", picked && picked.kind === "user" && picked.id === u.discord_id ? "true" : "false");
      b.setAttribute("aria-label", (u.representative || u.discord_id) + " 초대 — 누른 뒤 빈자리를 누르세요");
      b.addEventListener("click", function () {
        picked = picked && picked.kind === "user" && picked.id === u.discord_id ? null : { kind: "user", id: u.discord_id };
        render("u:" + u.discord_id);
      });
      b.addEventListener("dragstart", function (e) {
        drag = { kind: "user", id: u.discord_id };
        picked = null;
        b.classList.add("is-dragging");
        try { e.dataTransfer.setData("text/plain", "user:" + u.discord_id); e.dataTransfer.effectAllowed = "copy"; } catch (err) { /* 일부 브라우저 */ }
      });
      b.addEventListener("dragend", function () { drag = null; b.classList.remove("is-dragging"); clearOver(); });
      poolList.appendChild(b);
    });
  }

  function focus(key) {
    var t = key.charAt(0) === "u"
      ? poolList.querySelector('[data-user="' + key.slice(2) + '"]')
      : board.querySelector('.pa-slot[data-n="' + key.slice(2) + '"] button');
    if (t) t.focus();
  }

  // ── 동작 ─────────────────────────────────────────────
  function onSlotClick(n) {
    if (busy) return;
    if (picked && picked.kind === "user") {
      if (slots[n]) { toast("info", "초대는 빈자리에만 할 수 있습니다."); return; }
      var id = picked.id;
      picked = null;
      invite(id, n);
      return;
    }
    if (!picked) {
      if (!slots[n]) return; // 빈칸을 먼저 누르면 아무 일도 없다
      picked = { kind: "slot", n: n };
      render("s:" + n);
      return;
    }
    var from = picked.n;
    picked = null;
    if (from === n) { render("s:" + n); return; }
    move(from, n);
  }

  function move(from, to) {
    if (busy || from === to || reserved[to] && !slots[to]) { render(); return; }
    var t = slots[from];
    slots[from] = slots[to];
    slots[to] = t;
    render("s:" + to);
  }

  function invite(userId, n) {
    if (busy) return;
    if (slots[n] || start[n] || reserved[n]) { toast("info", "초대는 빈자리에만 할 수 있습니다."); render(); return; }
    if (changedCount()) {
      toast("info", "바꾼 자리를 먼저 저장하거나 처음대로 돌린 뒤 초대해 주세요.");
      render();
      return;
    }
    var u = users.filter(function (x) { return x.discord_id === userId; })[0];
    if (!u) return;
    setBusy(true);
    var body = new URLSearchParams({ target_discord_id: userId, slot_number: String(n) });
    // 기존 초대 폼과 같은 엔드포인트 — 303으로 상세 화면에 돌아오며, 결과는 주소의 toast / join_error에 실린다
    fetch("/parties/" + encodeURIComponent(mid) + "/invite", {
      method: "POST", body: body, credentials: "same-origin",
      headers: { "X-Requested-With": "fetch" },
    })
      .then(function (resp) {
        var url = new URL(resp.url || window.location.href, window.location.href);
        var err = url.searchParams.get("join_error");
        if (!resp.ok || err) throw new Error(err || "초대를 보내지 못했습니다.");
        reserved[n] = true;
        users = users.filter(function (x) { return x.discord_id !== userId; });
        dirtyPage = true;
        toast("ok", (u.representative || "길드원") + " 님에게 " + label(n) + " 자리 초대를 보냈습니다.");
      })
      .catch(function (e) {
        toast("err", e && e.message && e.message !== "Failed to fetch" ? e.message : "초대를 보내지 못했습니다.");
      })
      .then(function () { setBusy(false); render(); });
  }

  function save() {
    if (busy || !changedCount()) return;
    var payload = {};
    Object.keys(slots).forEach(function (k) { payload[k] = idOf(slots[k]); });
    setBusy(true);
    fetch("/parties/" + encodeURIComponent(mid) + "/arrange", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify({ slots: payload }),
    })
      .then(function (resp) {
        if (resp.status === 401) return { success: false, reason: "로그인이 풀렸습니다. 새로고침한 뒤 다시 시도해주세요." };
        return resp.json().catch(function () { return { success: false }; });
      })
      .catch(function () { return { success: false, reason: "봇 서버와 통신하지 못했습니다. 잠시 후 다시 시도해주세요." }; })
      .then(function (res) {
        setBusy(false);
        if (res && res.success) {
          toast("ok", "자리 배치를 저장했습니다.");
          refreshPage(true);
          return;
        }
        var reason = (res && res.reason) || "자리 배치를 저장하지 못했습니다.";
        toast("err", reason);
        if (reason.indexOf("인원이 바뀌었") >= 0) refreshPage(true); // 새 인원으로 다시 불러온다
        else render();
      });
  }

  function setBusy(on) {
    busy = on;
    panel.classList.toggle("is-busy", on);
    panel.setAttribute("aria-busy", on ? "true" : "false");
    saveBtn.disabled = resetBtn.disabled = on || !changedCount();
  }

  // ── 열고 닫기 ────────────────────────────────────────
  var dirtyPage = false; // 초대를 보냈으면 닫을 때 화면을 새로 받는다
  function open() {
    resetSlots();
    picked = null;
    panel.hidden = false;
    groupsEl.hidden = true;
    opener.setAttribute("aria-expanded", "true");
    opener.classList.add("is-on");
    // party-live.js는 "작성 중인 폼"이 있으면 화면을 갈아엎지 않고 배너로 알린다 — 배치 중인 자리를 잃지 않게
    panel.setAttribute("data-live-dirty", "1");
    render();
    var first = board.querySelector(".pa-card") || closeBtn;
    if (first) first.focus();
  }
  function close() {
    if (changedCount() && window.uiConfirm) {
      window.uiConfirm({ title: "저장하지 않고 닫을까요?", message: "바꾼 자리는 저장되지 않습니다.", ok: "닫기" })
        .then(function (ok) { if (ok) doClose(); });
      return;
    }
    doClose();
  }
  function doClose() {
    panel.hidden = true;
    groupsEl.hidden = false;
    panel.removeAttribute("data-live-dirty");
    opener.setAttribute("aria-expanded", "false");
    opener.classList.remove("is-on");
    picked = null;
    if (dirtyPage) refreshPage(false);
    else opener.focus();
  }

  opener.addEventListener("click", function () { if (panel.hidden) open(); else close(); });
  closeBtn.addEventListener("click", close);
  resetBtn.addEventListener("click", function () {
    resetSlots();
    picked = null;
    render();
    toast("info", "처음 배치로 돌렸습니다.");
  });
  saveBtn.addEventListener("click", save);
  panel.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && picked) { e.preventDefault(); e.stopPropagation(); picked = null; render(); }
  });

  // ── 저장·초대 뒤 .page-content만 다시 받는다(party-live.js와 같은 방식) ──
  var nonceHolder = document.querySelector("script[nonce]");
  var pageNonce = nonceHolder ? (nonceHolder.nonce || nonceHolder.getAttribute("nonce")) : "";
  function refreshPage(reopen) {
    var url = window.location.pathname;
    fetch(url, { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.text(); })
      .then(function (html) {
        var doc = new DOMParser().parseFromString(html, "text/html");
        var fresh = doc.querySelector(".page-content");
        var old = document.querySelector(".page-content");
        if (!fresh || !old) { window.location.reload(); return; }
        window.__paReopen = !!reopen;
        old.replaceWith(fresh);
        fresh.querySelectorAll("script").forEach(function (s) {
          // 이미 읽은 라이브러리(달력)는 다시 실행하지 않는다 — 전역 const를 다시 선언하다 오류가 난다
          if (/flatpickr|party-datetime/.test(s.getAttribute("src") || "")) return;
          var n = document.createElement("script");
          Array.prototype.forEach.call(s.attributes, function (a) { n.setAttribute(a.name, a.value); });
          n.textContent = s.textContent;
          if (pageNonce) n.nonce = pageNonce;
          s.replaceWith(n);
        });
        if (window.htmx) window.htmx.process(fresh);
        if (window.refreshNavBadges) window.refreshNavBadges();
        if (window.initThemedSelects) window.initThemedSelects();
      })
      .catch(function () { window.location.reload(); });
  }

  // 저장 직후 새로 받은 화면이면 배치 모드를 그대로 다시 연다
  if (window.__paReopen) {
    window.__paReopen = false;
    open();
  }
})();
