// 원정대 '순서·골드 캐릭터 정하기'.
//  - 목록 하나(골드 캐릭터가 항상 앞)를 화면에서만 바꾸고, 저장 때 전체 순서 + 골드 목록을 폼 한 번으로 보낸다.
//  - 마우스: 끌어서 다른 캐릭터 위(위쪽 절반이면 앞, 아래쪽이면 뒤)나 칸 빈 곳에 놓기.
//  - 휴대폰: 캐릭터를 누르고(집기) 놓을 자리의 캐릭터(그 앞으로)나 칸 제목·빈 곳(그 칸 맨 끝)을 누르기.
//  - 키보드: Enter/Space로 집고 ↑↓로 옮기고(칸 경계를 넘으면 골드 여부가 바뀜) Enter로 놓기, Esc로 취소.
(function () {
  "use strict";

  var root = document.getElementById("exp-order");
  var dataEl = document.getElementById("exp-order-data");
  var openBtn = document.querySelector("[data-order-open]");
  if (!root || !dataEl || !openBtn) return;

  var LIMIT = parseInt(root.getAttribute("data-gold-limit"), 10) || 6;
  var initial;
  try { initial = JSON.parse(dataEl.textContent) || []; } catch (e) { return; }
  var chars = [];
  var picked = null; // 집은 캐릭터 이름(클릭·키보드)
  var dragging = null; // 끌고 있는 캐릭터 이름(마우스)

  var lists = { gold: root.querySelector('[data-list="gold"]'), rest: root.querySelector('[data-list="rest"]') };
  var empties = { gold: root.querySelector('[data-empty="gold"]'), rest: root.querySelector('[data-empty="rest"]') };
  var countEl = root.querySelector("[data-gold-count]");
  var msgEl = root.querySelector("[data-order-msg]");
  var form = root.querySelector("[data-order-form]");
  var normal = [document.getElementById("expedition-groups"), document.querySelector(".exp-page .toolbar"), document.getElementById("expedition-search-noresult")];

  function clone(list) { return list.map(function (c) { return { name: c.name, cls: c.cls, ilvl: c.ilvl, gold: !!c.gold }; }); }
  function snapshot(list) { return JSON.stringify(list.map(function (c) { return [c.name, c.gold]; })); }
  function goldCount() { return chars.filter(function (c) { return c.gold; }).length; }
  function indexOf(name) { for (var i = 0; i < chars.length; i++) if (chars[i].name === name) return i; return -1; }
  function say(t) { msgEl.textContent = t; msgEl.classList.remove("is-warn"); }
  function warn(t) { msgEl.textContent = t; msgEl.classList.add("is-warn"); }
  function normalize() { // 골드 캐릭터를 앞쪽에 모은다(안정 정렬)
    var g = chars.filter(function (c) { return c.gold; }), r = chars.filter(function (c) { return !c.gold; });
    chars = g.concat(r);
  }
  function overLimit(item, toGold) {
    if (toGold && !item.gold && goldCount() >= LIMIT) {
      warn("골드 캐릭터는 " + LIMIT + "개까지입니다. 먼저 하나를 나머지로 빼 주세요.");
      return true;
    }
    return false;
  }

  function render(focusName) {
    lists.gold.textContent = "";
    lists.rest.textContent = "";
    chars.forEach(function (c, i) {
      var li = document.createElement("li");
      var b = document.createElement("button");
      b.type = "button";
      b.className = "exp-order-item" + (picked === c.name ? " is-picked" : "");
      b.draggable = true;
      b.dataset.name = c.name;
      b.setAttribute("aria-pressed", picked === c.name ? "true" : "false");
      b.setAttribute("aria-describedby", "exp-order-help");
      var grip = document.createElement("span"); grip.className = "exp-order-grip"; grip.setAttribute("aria-hidden", "true"); grip.textContent = "⋮⋮";
      var pos = document.createElement("span"); pos.className = "exp-order-pos num"; pos.textContent = String(i + 1);
      var nm = document.createElement("span"); nm.className = "exp-order-name trunc"; nm.textContent = c.name;
      b.appendChild(grip); b.appendChild(pos); b.appendChild(nm);
      if (i === 0) { var rep = document.createElement("span"); rep.className = "exp-order-tag"; rep.textContent = "대표"; b.appendChild(rep); }
      var sub = document.createElement("span"); sub.className = "exp-order-sub"; sub.textContent = (c.cls || "—") + " · " + (c.ilvl || "—");
      b.appendChild(sub);
      b.setAttribute("aria-label", (i + 1) + "번째 " + c.name + (c.gold ? ", 골드 캐릭터" : "") + (i === 0 ? ", 대표" : "") + (picked === c.name ? ", 집음" : ""));
      li.appendChild(b);
      (c.gold ? lists.gold : lists.rest).appendChild(li);
    });
    var g = goldCount();
    countEl.textContent = g + "/" + LIMIT;
    empties.gold.hidden = g > 0;
    empties.rest.hidden = g < chars.length;
    root.classList.toggle("is-picking", picked !== null);
    if (focusName) {
      var el = root.querySelector('.exp-order-item[data-name="' + (window.CSS && CSS.escape ? CSS.escape(focusName) : focusName) + '"]');
      if (el) el.focus();
    }
  }

  // name을 target 캐릭터 앞(after면 뒤)으로, target이 있는 칸의 골드 여부를 따른다
  function moveNear(name, targetName, after) {
    if (name === targetName) { picked = null; render(name); return; }
    var item = chars[indexOf(name)], target = chars[indexOf(targetName)];
    if (!item || !target) return;
    if (overLimit(item, target.gold)) { picked = null; render(name); return; }
    chars.splice(indexOf(name), 1);
    item.gold = target.gold;
    chars.splice(indexOf(targetName) + (after ? 1 : 0), 0, item);
    normalize();
    picked = null;
    say(item.name + "을(를) " + (indexOf(name) + 1) + "번째로 옮겼습니다." + (indexOf(name) === 0 ? " 대표 캐릭터입니다." : ""));
    render(name);
  }

  // name을 칸(gold/rest) 맨 끝으로
  function moveToZone(name, zone) {
    var item = chars[indexOf(name)];
    if (!item) return;
    var toGold = zone === "gold";
    if (overLimit(item, toGold)) { picked = null; render(name); return; }
    var was = item.gold;
    chars.splice(indexOf(name), 1);
    item.gold = toGold;
    if (toGold) {
      var last = -1;
      chars.forEach(function (c, k) { if (c.gold) last = k; });
      chars.splice(last + 1, 0, item);
    } else {
      chars.push(item);
    }
    picked = null;
    if (was !== toGold) say(item.name + (toGold ? "을(를) 골드 캐릭터로 넣었습니다." : "을(를) 골드 캐릭터에서 뺐습니다."));
    else say(item.name + "을(를) " + (toGold ? "골드 칸" : "나머지") + " 맨 끝으로 옮겼습니다.");
    render(name);
  }

  // 키보드 ↑↓ — 칸 경계에서는 자리 대신 골드 여부가 바뀐다
  function step(name, dir) {
    var i = indexOf(name), item = chars[i];
    if (!item) return;
    if (dir < 0) {
      if (i === 0) return;
      if (!item.gold && chars[i - 1].gold) {
        if (overLimit(item, true)) return;
        item.gold = true;
        say(item.name + "을(를) 골드 캐릭터로 넣었습니다.");
      } else {
        chars[i] = chars[i - 1]; chars[i - 1] = item;
        say(item.name + " " + i + "번째");
      }
    } else {
      var next = chars[i + 1];
      if (item.gold && (!next || !next.gold)) {
        item.gold = false;
        say(item.name + "을(를) 골드 캐릭터에서 뺐습니다.");
      } else if (next) {
        chars[i] = next; chars[i + 1] = item;
        say(item.name + " " + (i + 2) + "번째");
      } else return;
    }
    render(name);
  }

  // ── 이벤트(목록은 다시 그려지므로 칸에 위임) ──
  function itemFrom(e) { return e.target.closest && e.target.closest(".exp-order-item"); }

  root.querySelectorAll("[data-zone]").forEach(function (zoneEl) {
    var zone = zoneEl.getAttribute("data-zone");
    zoneEl.addEventListener("click", function (e) {
      var it = itemFrom(e);
      if (it) {
        var name = it.dataset.name;
        if (picked === null) { picked = name; say(name + "을(를) 집었습니다. 놓을 자리를 누르세요."); render(name); }
        else if (picked === name) { picked = null; say("놓기를 취소했습니다."); render(name); }
        else moveNear(picked, name, false);
        return;
      }
      if (picked !== null) moveToZone(picked, zone); // 칸 제목·빈 곳
    });
    zoneEl.addEventListener("keydown", function (e) {
      var it = itemFrom(e);
      if (!it) return;
      var name = it.dataset.name;
      if (e.key === "Escape" && picked !== null) { e.preventDefault(); picked = null; say("놓기를 취소했습니다."); render(name); return; }
      if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
      e.preventDefault();
      if (picked === name) { step(name, e.key === "ArrowUp" ? -1 : 1); return; }
      // 집지 않았으면 위아래 캐릭터로 초점만 옮긴다
      var j = indexOf(name) + (e.key === "ArrowUp" ? -1 : 1);
      if (chars[j]) render(chars[j].name);
    });
    zoneEl.addEventListener("dragstart", function (e) {
      var it = itemFrom(e);
      if (!it) return;
      dragging = it.dataset.name;
      picked = null;
      it.classList.add("is-dragging");
      try { e.dataTransfer.setData("text/plain", dragging); e.dataTransfer.effectAllowed = "move"; } catch (_) { /* 일부 브라우저 */ }
    });
    zoneEl.addEventListener("dragend", function (e) {
      var it = itemFrom(e);
      if (it) it.classList.remove("is-dragging");
      dragging = null;
      root.querySelectorAll(".is-over").forEach(function (el) { el.classList.remove("is-over"); });
    });
    zoneEl.addEventListener("dragover", function (e) {
      if (dragging === null) return;
      e.preventDefault();
      zoneEl.classList.add("is-over");
    });
    zoneEl.addEventListener("dragleave", function (e) {
      if (!zoneEl.contains(e.relatedTarget)) zoneEl.classList.remove("is-over");
    });
    zoneEl.addEventListener("drop", function (e) {
      if (dragging === null) return;
      e.preventDefault();
      zoneEl.classList.remove("is-over");
      var name = dragging;
      dragging = null;
      var it = itemFrom(e);
      if (it && it.dataset.name !== name) {
        var rect = it.getBoundingClientRect();
        moveNear(name, it.dataset.name, e.clientY - rect.top > rect.height / 2);
      } else if (!it) {
        moveToZone(name, zone);
      } else {
        render(name);
      }
    });
  });

  // ── 모드 열기/닫기 ──
  var base = "";
  function setMode(on) {
    root.hidden = !on;
    normal.forEach(function (el) { if (el) el.classList.toggle("exp-order-hidden", on); });
    openBtn.setAttribute("aria-expanded", on ? "true" : "false");
    openBtn.hidden = on;
    if (on) {
      chars = clone(initial);
      normalize();
      base = snapshot(chars);
      picked = null;
      say("");
      render();
      root.scrollIntoView({ block: "start", behavior: "smooth" });
      var first = root.querySelector(".exp-order-item");
      if (first) first.focus({ preventScroll: true });
    } else {
      openBtn.focus();
    }
  }
  openBtn.addEventListener("click", function () { setMode(true); });
  root.querySelector("[data-order-close]").addEventListener("click", function () {
    if (snapshot(chars) === base || !window.uiConfirm) { setMode(false); return; }
    window.uiConfirm({ title: "바꾼 순서를 저장하지 않았습니다", message: "닫으면 바꾼 내용은 사라집니다.", ok: "닫기" })
      .then(function (ok) { if (ok) setMode(false); });
  });
  root.querySelector("[data-order-reset]").addEventListener("click", function () {
    chars = clone(initial);
    normalize();
    picked = null;
    say("처음 순서로 되돌렸습니다.");
    render();
  });
  form.addEventListener("submit", function (e) {
    if (goldCount() > LIMIT) { e.preventDefault(); warn("골드 캐릭터는 " + LIMIT + "개까지입니다."); return; }
    form.querySelector('input[name="order"]').value = JSON.stringify(chars.map(function (c) { return c.name; }));
    form.querySelector('input[name="gold"]').value = JSON.stringify(chars.filter(function (c) { return c.gold; }).map(function (c) { return c.name; }));
  });
  // 홈의 '이번 주 골드' 안내 링크(#order)로 들어오면 바로 연다
  if (window.location.hash === "#order") setMode(true);
  window.addEventListener("hashchange", function () { if (window.location.hash === "#order" && root.hidden) setMode(true); });
})();
