// 홈(/main) 동작 — 숙제 칸 체크·문지르기(여러 칸)·난이도(▾) 저장·보기 전환·익스트림·공대 탭·초대 수락 보조.
// 메뉴(난이도·레이드 고르기·익스트림 캐릭터·공대 참여 캐릭터)는 ui.js의 [data-menu-trigger] 위임(↑↓·Esc·포커스 복귀)을 쓴다.
// 모든 핸들러는 document 위임이다: party-live.js가 SSE로 .page-content를 통째로 바꿔 끼워도 그대로 동작한다.
// 바꿔 끼우면 이 스크립트가 다시 실행되므로 보기 설정(applyPrefs)은 가드 앞에서 매번 다시 적용한다.
(function () {
  var PREF_KEY = "loa.homeHw"; // {view: "card"|"list"|"raid", left: bool, more: bool} — 이 브라우저에서만 기억하는 보기 설정

  function readPrefs() {
    try { return JSON.parse(localStorage.getItem(PREF_KEY) || "{}") || {}; } catch (e) { return {}; }
  }
  function writePrefs(p) {
    try { localStorage.setItem(PREF_KEY, JSON.stringify(p)); } catch (e) { /* 저장 못 해도 이번 화면에서는 바뀐다 */ }
  }
  function setView(view) {
    var hw = document.getElementById("hw");
    if (!hw) return;
    [].forEach.call(hw.querySelectorAll("[data-hw-view]"), function (b) {
      b.setAttribute("aria-pressed", b.dataset.hwView === view ? "true" : "false");
    });
    // 카드와 목록은 같은 칸을 CSS로 다르게 놓은 것 — 레이드별만 다른 판이다
    var panel = view === "raid" ? "raid" : "char";
    [].forEach.call(hw.querySelectorAll("[data-hw-panel]"), function (p) { p.hidden = p.dataset.hwPanel !== panel; });
    var home = document.getElementById("home");
    if (home) home.classList.toggle("is-list", view === "list");
  }
  function setLeft(on) {
    var hw = document.getElementById("hw");
    if (!hw) return;
    hw.classList.toggle("is-left", on);
    var b = hw.querySelector("[data-hw-left]");
    if (b) b.setAttribute("aria-pressed", on ? "true" : "false");
  }
  // 자세히: 레벨·전투력·귀속 골드처럼 가끔 보는 값(.is-detail)을 함께 보여준다
  function setMore(on) {
    var home = document.getElementById("home");
    if (!home) return;
    home.classList.toggle("is-more", on);
    var b = home.querySelector("[data-hw-more]");
    if (b) b.setAttribute("aria-pressed", on ? "true" : "false");
  }
  function applyPrefs() {
    var p = readPrefs();
    setView(p.view === "raid" || p.view === "list" ? p.view : "card"); // 예전 값 "char"는 카드로
    setMore(!!p.more);
    setLeft(!!p.left);
    bindScrubTouch();
    bindRail();
    if (window.uiPlaceThumbs) window.uiPlaceThumbs();
  }
  // 옆 칸(공대·받은 초대)은 페이지와 함께 움직이다가 머리줄 아래에서 멈춘다. 화면보다 길면 아래 끝이 보이는 곳에서
  // 멈춘다 — 안쪽에 스크롤을 하나 더 만들지 않으려고.
  function placeRail() {
    var rail = document.querySelector(".home-rail");
    if (rail) rail.style.setProperty("--rail-top", Math.min(88, window.innerHeight - rail.offsetHeight - 24) + "px");
  }
  function bindRail() {
    placeRail();
    var rail = document.querySelector(".home-rail");
    if (!rail || rail.__sized || !window.ResizeObserver) return;
    rail.__sized = true;
    new ResizeObserver(placeRail).observe(rail);
  }
  // 휴대폰 문지르기 중에는 화면이 스크롤되지 않게 — 문서 전체가 아니라 숙제표에만 non-passive로 붙인다
  // (.page-content가 통째로 바뀌면 #hw도 새것이라 그때마다 다시 붙인다).
  function bindScrubTouch() {
    var hw = document.getElementById("hw");
    if (!hw || hw.__scrubTouch) return;
    hw.__scrubTouch = true;
    hw.addEventListener("touchmove", function (e) {
      if (window.__hwScrubbing) e.preventDefault();
    }, { passive: false });
  }
  function calm() { return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches); }
  // 보기 전환을 부드럽게 — 캐릭터마다 이름을 붙여 두면 브라우저가 옛 자리에서 새 자리로 옮겨 준다
  function morph(change) {
    if (!document.startViewTransition || calm()) { change(); return; }
    var rows = [].slice.call(document.querySelectorAll("#hw .hw-set > .hw-crow"));
    rows.forEach(function (r, i) { r.style.viewTransitionName = "hw-row-" + i; });
    var clear = function () { rows.forEach(function (r) { r.style.viewTransitionName = ""; }); };
    document.startViewTransition(change).finished.then(clear, clear);
  }
  // 닫은 공지는 다시 안 띄운다 — 새 공지가 올라오면 key가 달라져 다시 뜬다
  var NOTICE_KEY = "loa.noticeClosed";
  function applyNotice() {
    var n = document.querySelector("[data-notice]");
    if (!n) return;
    try { if (localStorage.getItem(NOTICE_KEY) === n.dataset.notice) n.hidden = true; } catch (e) { /* 저장소가 막히면 계속 보인다 */ }
  }
  applyNotice();
  window.homeApplyPrefs = applyPrefs;
  applyPrefs();

  if (window.__homeInit) return;
  window.__homeInit = true;
  window.addEventListener("resize", placeRail);
  // 막대가 차오르는 건 페이지를 처음 열 때 한 번만(실시간 갱신 때마다 다시 차오르면 산만하다)
  var firstGauge = document.getElementById("gold-gauge");
  if (firstGauge) firstGauge.classList.add("is-first");

  var ERR_NET = "연결하지 못했습니다. 잠시 후 다시 시도해주세요.";
  var busy = {};

  // ── 공통 ──────────────────────────────────────────────
  function toast(kind, msg, opts) { if (window.showToast) window.showToast(kind, msg, opts); }
  function esc(v) { return String(v).replace(/\\/g, "\\\\").replace(/"/g, '\\"'); }
  function all(sel, root) { return [].slice.call((root || document).querySelectorAll(sel)); }

  // 응답을 {success, reason, ...}로 통일한다. 네트워크·로그인 만료·서버 오류도 같은 모양으로.
  function post(url, body, asJson) {
    var headers = { "Accept": "application/json", "X-Requested-With": "fetch" };
    var payload;
    if (asJson) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
    else { payload = new URLSearchParams(body); }
    return fetch(url, { method: "POST", headers: headers, body: payload, credentials: "same-origin" })
      .then(function (resp) {
        if (resp.status === 401) return { success: false, reason: "로그인이 풀렸습니다. 새로고침한 뒤 다시 시도해주세요." };
        return resp.json().catch(function () { return {}; }).then(function (data) {
          if (data && typeof data.success === "boolean") return data;
          return { success: false, reason: (data && (data.reason || data.detail)) || "처리하지 못했습니다." };
        });
      })
      .catch(function () { return { success: false, reason: ERR_NET }; });
  }

  function shake(els) {
    els.forEach(function (el) {
      el.classList.remove("is-err");
      void el.offsetWidth; // 연달아 실패해도 다시 흔들리게
      el.classList.add("is-err");
      setTimeout(function () { el.classList.remove("is-err"); }, 900);
    });
  }

  // party-live.js와 같은 방식으로 .page-content만 새로 받아 바꾼다(익스트림처럼 여러 칸이 한꺼번에 바뀔 때).
  function refreshContent() {
    return fetch("/main", { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.text(); })
      .then(function (html) {
        var doc = new DOMParser().parseFromString(html, "text/html");
        var fresh = doc.querySelector(".page-content");
        var old = document.querySelector(".page-content");
        if (!fresh || !old) { window.location.reload(); return; }
        old.replaceWith(fresh);
        applyPrefs();
        if (window.refreshNavBadges) window.refreshNavBadges();
        if (window.initThemedSelects) window.initThemedSelects();
      })
      .catch(function () { window.location.reload(); });
  }

  // ── 숙제 칸·칩 상태 ───────────────────────────────────
  // 같은 캐릭터·레이드의 칸(캐릭터별)과 칩(레이드별)은 항상 같이 바뀐다.
  function itemsFor(char, raid) {
    return all("[data-hw-item]").filter(function (el) { return el.dataset.char === char && el.dataset.raid === raid; });
  }
  function hitOf(el) { return el.matches("[data-hw-hit]") ? el : el.querySelector("[data-hw-hit]"); }

  function hitLabel(el, diff) {
    return el.dataset.char + " · " + el.dataset.raid + " " + diff + " 완료";
  }

  function setDone(char, raid, doneDiff) {
    itemsFor(char, raid).forEach(function (el) {
      if (doneDiff) el.dataset.diff = doneDiff;
      el.dataset.done = doneDiff || "";
      el.classList.toggle("is-done", !!doneDiff);
      var hit = hitOf(el);
      if (hit) hit.setAttribute("aria-pressed", doneDiff ? "true" : "false");
      var diff = el.dataset.diff;
      var lbl = el.querySelector("[data-done-label]");
      if (lbl) lbl.textContent = diff + " 클리어";
      syncDiffLabels(el, diff);
      if (el.classList.contains("hw-tile")) renderTileGold(el);
    });
    // 끝낸 레이드의 "모집 중" 표시는 숨긴다
    all("[data-rec-raid]").forEach(function (a) {
      if (a.dataset.recChar === char && a.dataset.recRaid === raid) a.hidden = !!doneDiff;
    });
    syncRaidRow(raid);
  }

  function syncDiffLabels(el, diff) {
    var small = el.querySelector("[data-chip-diff]");
    if (small) small.textContent = diff;
    var dd = el.querySelector(".hw-dd");
    if (dd) {
      var l = dd.querySelector("[data-dd-label]");
      if (l) l.textContent = diff; else dd.textContent = diff;
      if (dd.tagName === "BUTTON") dd.setAttribute("aria-label", el.dataset.raid + " 난이도: " + diff);
      var menu = dd.getAttribute("aria-controls") && document.getElementById(dd.getAttribute("aria-controls"));
      if (menu) all("[data-hw-pick]", menu).forEach(function (m) {
        m.setAttribute("aria-checked", m.dataset.hwPick === diff ? "true" : "false");
      });
    }
    var hit = el.classList.contains("hw-tile") ? hitOf(el) : null;
    if (hit) hit.setAttribute("aria-label", hitLabel(el, diff));
  }

  function setDiff(char, raid, diff) {
    itemsFor(char, raid).forEach(function (el) {
      el.dataset.diff = diff;
      syncDiffLabels(el, diff);
      if (el.classList.contains("hw-tile")) renderTileGold(el);
    });
  }

  function setBusy(char, raid, on) {
    itemsFor(char, raid).forEach(function (el) {
      // aria-busy는 쓰지 않는다 — 공용 규칙이 버튼(칩)의 글자를 숨기고 자체 스피너를 그린다. 원 스피너는 .is-busy로.
      el.classList.toggle("is-busy", on);
    });
  }

  function doneFromCompletions(raid, completions) {
    for (var i = 0; i < completions.length; i++) {
      var k = completions[i], cut = k.lastIndexOf("_");
      if (cut > 0 && k.slice(0, cut) === raid) return k.slice(cut + 1);
    }
    return "";
  }

  // 레이드별 보기 한 줄의 "남은 캐릭터 N"과 다 끝남 표시
  function syncRaidRow(raid) {
    all("[data-hw-raid]").forEach(function (row) {
      if (row.dataset.hwRaid !== raid) return;
      var chips = all(".hw-chip", row), left = chips.filter(function (c) { return !c.dataset.done; }).length;
      var n = row.querySelector("[data-left]");
      if (n) n.textContent = left;
      row.classList.toggle("is-clear", left === 0);
      // 공대 카드의 "남은 숙제로 공대 열기" 줄
      all("[data-need-raid]").forEach(function (need) {
        if (need.dataset.needRaid !== raid) return;
        need.querySelector("[data-need-left]").textContent = left;
        need.hidden = left === 0;
      });
    });
  }

  // 캐릭터 줄의 숫자와 화면 제목의 숙제 수
  function updateCounts(char, done, total) {
    all("[data-row]").forEach(function (row) {
      if (row.dataset.row !== char) return;
      if (typeof done !== "number" || typeof total !== "number") {
        var tiles = all(".hw-tile[data-hw-item]", row);
        total = tiles.length;
        done = tiles.filter(function (t) { return !!t.dataset.done; }).length;
      }
      row.dataset.done = done; row.dataset.total = total;
      var c = row.querySelector("[data-char-count]");
      if (c) { c.textContent = done + "/" + total; c.setAttribute("aria-label", "완료 " + done + "/" + total); }
    });
    var d = 0, t = 0;
    all("[data-hw-panel='char'] [data-row]").forEach(function (row) {
      d += Number(row.dataset.done) || 0; t += Number(row.dataset.total) || 0;
    });
    var dEl = document.querySelector("[data-hw-done]"), tEl = document.querySelector("[data-hw-total]");
    if (dEl) dEl.textContent = d;
    if (tEl) tEl.textContent = t;
  }

  // 칸의 골드 글자 — 고른 난이도의 합계와 그중 귀속, 주 2회를 넘는 칸은 "골드 없음"
  function renderTileGold(tile) {
    var label = tile.querySelector("[data-gold-label]");
    if (!label) return;
    var map = {};
    try { map = JSON.parse(tile.dataset.gold || "{}"); } catch (e) { map = {}; }
    var g = map[tile.dataset.diff];
    label.textContent = "";
    function add(text, cls) {
      var span = document.createElement("span");
      if (cls) span.className = cls;
      span.textContent = text;
      label.appendChild(span);
    }
    if (tile.hasAttribute("data-unpaid")) add("골드 없음");
    else if (g) {
      add((g[0] + g[1]).toLocaleString("ko-KR"), "hw-g");
      if (g[1]) add(g[0] ? "귀속 " + g[1].toLocaleString("ko-KR") : "전액 귀속", "hw-gb");
    }
  }

  function applyGold(part) {
    all("[data-gold-char]", part).forEach(function (li) {
      var name = li.dataset.goldChar, unpaid = li.dataset.unpaid.split("|");
      all("[data-row-gold]").forEach(function (el) {
        if (el.dataset.rowGold !== name) return;
        el.querySelector("[data-row-earned]").textContent = Number(li.dataset.earned).toLocaleString("ko-KR");
        el.querySelector("[data-row-total]").textContent = Number(li.dataset.total).toLocaleString("ko-KR");
      });
      all(".hw-tile[data-hw-item]").forEach(function (tile) {
        if (tile.dataset.char !== name) return;
        tile.toggleAttribute("data-unpaid", unpaid.indexOf(tile.dataset.raid) >= 0);
        renderTileGold(tile);
      });
    });
  }

  // 막대를 새 비율로 밀고, 받은 골드 숫자를 0.4초 동안 올린다
  function moveGold(fresh, from) {
    var bar = document.querySelector("#gold-gauge i");
    if (bar) bar.style.setProperty("--p", (Number(fresh.dataset.pct) || 0) + "%");
    var num = fresh.querySelector(".hm-sum b"), to = Number(fresh.dataset.earned) || 0;
    if (!num || from === to || calm() || !window.requestAnimationFrame) return;
    var start = null;
    function step(now) {
      if (start === null) start = now;
      var k = Math.min((now - start) / 400, 1), eased = 1 - Math.pow(1 - k, 3);
      num.textContent = Math.round(from + (to - from) * eased).toLocaleString("ko-KR");
      if (k < 1) window.requestAnimationFrame(step);
    }
    num.textContent = from.toLocaleString("ko-KR");
    window.requestAnimationFrame(step);
  }

  function refreshGold() {
    if (!document.getElementById("home-gold")) return;
    fetch("/main/gold", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.text() : null; })
      .then(function (html) {
        if (!html || !html.trim()) return;
        var tpl = document.createElement("template");
        tpl.innerHTML = html.trim();
        var fresh = tpl.content.firstElementChild;
        var cur = document.getElementById("home-gold");
        if (fresh && cur) { cur.replaceWith(fresh); applyGold(fresh); moveGold(fresh, Number(cur.dataset.earned) || 0); }
      })
      .catch(function () { /* 골드 카드는 부가 정보 — 실패해도 체크 결과는 그대로 */ });
  }

  function toggleRequest(char, raid, diff) {
    return post("/raid-check/toggle", { character_name: char, raid_name: raid, difficulty: diff });
  }

  function commit(char, raid, res) {
    if (res.completions) setDone(char, raid, doneFromCompletions(raid, res.completions));
    updateCounts(char, res.done, res.total);
    refreshGold();
  }

  // 다른 난이도로 바꾸면 봇이 기존 체크를 대체한다 — 되돌리기는 새 체크를 끄고 이전 난이도를 다시 켠다.
  function undoToggle(char, raid, diff, prevDone, completed, label) {
    var chain = toggleRequest(char, raid, diff);
    if (completed && prevDone && prevDone !== diff) {
      chain = chain.then(function (res) { return res.success ? toggleRequest(char, raid, prevDone) : res; });
    }
    chain.then(function (res) {
      if (!res.success) { toast("err", res.reason || "되돌리지 못했습니다."); return; }
      commit(char, raid, res);
      toast("info", label + " 되돌렸습니다.");
    });
  }

  // 칸을 누르면 바로 체크된 모양으로 바꾸고(처리 중엔 원이 돈다), 실패하면 되돌리고 흔든 뒤 토스트.
  function doToggle(item) {
    var char = item.dataset.char, raid = item.dataset.raid, short = item.dataset.short || raid;
    var key = char + "\n" + raid;
    if (busy[key]) return;
    busy[key] = true;
    var prevDone = item.dataset.done || "";
    var diff = prevDone || item.dataset.diff;
    setDone(char, raid, prevDone ? "" : diff);
    setBusy(char, raid, true);
    toggleRequest(char, raid, diff).then(function (res) {
      setBusy(char, raid, false);
      delete busy[key];
      if (!res.success) {
        setDone(char, raid, prevDone);
        shake(itemsFor(char, raid));
        toast("err", res.reason || "체크하지 못했습니다.");
        return;
      }
      commit(char, raid, res);
      var label = char + " · " + short + " " + diff;
      toast(res.completed ? "ok" : "info", label + (res.completed ? " 완료" : " 완료 취소"), {
        actionLabel: "되돌리기",
        onAction: function () { undoToggle(char, raid, diff, prevDone, res.completed, label); },
      });
    });
  }

  // ── 문지르기(여러 칸 한 번에) ─────────────────────────
  // PC: 누른 채로 다른 칸까지 지나가면 시작. 휴대폰: 0.35초 길게 누른 뒤에만 시작(그 전에 움직이면 스크롤).
  // 첫 칸이 꺼져 있었으면 지나간 칸을 모두 켜고, 켜져 있었으면 모두 끈다. 손을 떼면 바뀐 칸을 요청 1번으로 저장.
  // 한 번 탭(움직이지 않음)은 아래 click 위임의 한 칸 체크(doToggle)가 그대로 처리한다.
  var LONG_PRESS_MS = 350, MOVE_SLOP = 8;
  var scrub = null, suppressClick = false, suppressTimer = null;

  function scrubItemAt(x, y) {
    var el = document.elementFromPoint(x, y);
    return (el && el.closest && el.closest("[data-hw-scrub] [data-hw-item]")) || null;
  }

  function scrubBegin() {
    scrub.painting = true;
    window.__hwScrubbing = true;
    scrub.val = !scrub.start.dataset.done;
    var hw = document.getElementById("hw");
    if (hw) hw.classList.add("is-scrubbing");
    scrubPaint(scrub.start);
  }

  function scrubPaint(item) {
    var char = item.dataset.char, raid = item.dataset.raid, key = char + "\n" + raid;
    if (scrub.touched[key]) return;
    scrub.touched[key] = true;
    if (busy[key]) return;
    var prev = item.dataset.done || "";
    if (!!prev === scrub.val) return; // 이미 그 상태
    var diff = scrub.val ? item.dataset.diff : prev;
    setDone(char, raid, scrub.val ? diff : "");
    scrub.changes.push({ char: char, raid: raid, short: item.dataset.short || raid, diff: diff, prev: prev, done: scrub.val });
  }

  function scrubEnd(save) {
    if (!scrub) return;
    var s = scrub;
    scrub = null;
    if (s.timer) clearTimeout(s.timer);
    if (!s.painting) return;
    window.__hwScrubbing = false;
    var hw = document.getElementById("hw");
    if (hw) hw.classList.remove("is-scrubbing");
    // 손을 뗄 때 따라오는 click이 첫 칸을 한 번 더 토글하지 않게
    suppressClick = true;
    clearTimeout(suppressTimer);
    suppressTimer = setTimeout(function () { suppressClick = false; }, 400);
    if (save && s.changes.length) saveBatch(s.changes, false);
    else s.changes.forEach(function (c) { setDone(c.char, c.raid, c.prev); });
  }

  function batchLabel(changes) {
    if (changes.length === 1) {
      var c = changes[0];
      return c.char + " · " + c.short + " " + c.diff + (c.done ? " 완료" : " 완료 취소");
    }
    var on = changes.filter(function (c) { return c.done; }).length;
    if (on === changes.length) return changes.length + "칸 완료";
    if (on === 0) return changes.length + "칸 완료 취소";
    return changes.length + "칸 바꿈";
  }

  // changes: [{char, raid, short, diff, prev, done}] — 화면은 이미 바꿔 둔 상태. 실패한 칸만 원래대로 + 흔들기.
  function saveBatch(changes, isUndo) {
    changes.forEach(function (c) { busy[c.char + "\n" + c.raid] = true; setBusy(c.char, c.raid, true); });
    var items = changes.map(function (c) {
      return { character_name: c.char, raid_name: c.raid, difficulty: c.diff, done: c.done };
    });
    post("/raid-check/batch", { items: items }, true).then(function (res) {
      var results = res.results || [];
      var ok = [], bad = [], reason = null;
      changes.forEach(function (c, i) {
        delete busy[c.char + "\n" + c.raid];
        setBusy(c.char, c.raid, false);
        var r = results[i];
        if (r && r.success) ok.push(c);
        else { bad.push(c); reason = reason || (r && r.reason) || res.reason; }
      });
      bad.forEach(function (c) { setDone(c.char, c.raid, c.prev); shake(itemsFor(c.char, c.raid)); });
      var chars = res.characters || {};
      ok.forEach(function (c) {
        var p = chars[c.char];
        if (p && p.completions) setDone(c.char, c.raid, doneFromCompletions(c.raid, p.completions));
      });
      var seen = {};
      changes.forEach(function (c) {
        if (seen[c.char]) return;
        seen[c.char] = true;
        var p = chars[c.char];
        updateCounts(c.char, p ? p.done : undefined, p ? p.total : undefined);
      });
      if (ok.length) refreshGold();
      if (!ok.length) { toast("err", reason || "체크하지 못했습니다."); return; }
      if (isUndo) {
        if (bad.length) toast("err", ok.length + "칸 되돌림 · " + bad.length + "칸 실패(" + (reason || "오류") + ")");
        else toast("info", batchLabel(ok) + " 되돌렸습니다.");
        return;
      }
      var msg = batchLabel(ok) + (bad.length ? " · " + bad.length + "칸은 저장하지 못했습니다(" + (reason || "오류") + ")" : "");
      toast(bad.length ? "err" : (ok.some(function (c) { return c.done; }) ? "ok" : "info"), msg, {
        actionLabel: "되돌리기",
        onAction: function () { undoBatch(ok); },
      });
    });
  }

  function undoBatch(saved) {
    var back = saved.filter(function (c) { return !busy[c.char + "\n" + c.raid]; }).map(function (c) {
      return { char: c.char, raid: c.raid, short: c.short, diff: c.diff, prev: c.done ? c.diff : "", done: !c.done };
    });
    if (!back.length) return;
    back.forEach(function (c) { setDone(c.char, c.raid, c.done ? c.diff : ""); });
    saveBatch(back, true);
  }

  document.addEventListener("pointerdown", function (e) {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    var hit = e.target.closest && e.target.closest("[data-hw-hit]");
    if (!hit || !hit.closest("[data-hw-scrub]")) return;
    var item = hit.closest("[data-hw-item]");
    if (!item) return;
    scrubEnd(false);
    scrub = { start: item, id: e.pointerId, type: e.pointerType, x: e.clientX, y: e.clientY,
              painting: false, val: true, touched: {}, changes: [], timer: null };
    if (e.pointerType !== "mouse") {
      scrub.timer = setTimeout(function () {
        if (!scrub || scrub.painting) return;
        scrub.timer = null;
        scrubBegin();
        if (navigator.vibrate) { try { navigator.vibrate(15); } catch (err) { /* 진동 없음 */ } }
      }, LONG_PRESS_MS);
    }
  });

  document.addEventListener("pointermove", function (e) {
    if (!scrub || e.pointerId !== scrub.id) return;
    if (!scrub.painting) {
      if (scrub.type === "mouse") {
        if (!(e.buttons & 1)) { scrub = null; return; }
        var first = scrubItemAt(e.clientX, e.clientY);
        if (first && first !== scrub.start) { scrubBegin(); scrubPaint(first); }
      } else if (Math.abs(e.clientX - scrub.x) > MOVE_SLOP || Math.abs(e.clientY - scrub.y) > MOVE_SLOP) {
        scrubEnd(false); // 길게 누르기 전에 움직였다 — 스크롤
      }
      return;
    }
    if (scrub.type === "mouse" && !(e.buttons & 1)) { scrubEnd(true); return; } // 창 밖에서 뗐다
    e.preventDefault();
    var item = scrubItemAt(e.clientX, e.clientY);
    if (item) scrubPaint(item);
  });

  document.addEventListener("pointerup", function (e) { if (scrub && e.pointerId === scrub.id) scrubEnd(true); });
  document.addEventListener("pointercancel", function (e) { if (scrub && e.pointerId === scrub.id) scrubEnd(true); });
  // 길게 누르는 동안 휴대폰 문맥 메뉴(링크 미리보기·복사)가 뜨지 않게
  document.addEventListener("contextmenu", function (e) {
    if (scrub && scrub.type !== "mouse" && e.target.closest && e.target.closest("[data-hw-scrub]")) e.preventDefault();
  });

  // ── 난이도(▾) 고르기 — 바로 바꾸고 저장, 실패하면 되돌린다 ──
  function pickDifficulty(item, diff) {
    var menu = item.closest(".menu");
    var trigger = menu && document.querySelector('[aria-controls="' + esc(menu.id) + '"]');
    var tile = trigger && trigger.closest("[data-hw-item]");
    if (window.uiPopup) window.uiPopup.close(true);
    if (!tile) return;
    var char = tile.dataset.char, raid = tile.dataset.raid, prev = tile.dataset.diff;
    if (prev === diff) return;
    var key = "d\n" + char + "\n" + raid;
    if (busy[key]) return;
    busy[key] = true;
    setDiff(char, raid, diff);
    post("/raid-check/difficulty-pref", { character_name: char, raid_name: raid, difficulty: diff }, true).then(function (res) {
      delete busy[key];
      if (!res.success) {
        setDiff(char, raid, prev);
        shake(itemsFor(char, raid));
        toast("err", res.reason || "난이도를 저장하지 못했습니다.");
        return;
      }
      refreshGold();
    });
  }

  // ── 익스트림(원정대 주 1회) ───────────────────────────
  function extremeSet(tile, diff, char, quiet) {
    var raid = tile.dataset.xRaid, short = tile.dataset.short || raid;
    var key = "x\n" + raid;
    if (busy[key]) return;
    busy[key] = true;
    tile.classList.add("is-busy");
    post("/raid-check/extreme/set", { raid_name: raid, difficulty: diff, character_name: char }).then(function (res) {
      tile.classList.remove("is-busy");
      delete busy[key];
      if (!res.success) { shake([tile]); toast("err", res.reason || "체크하지 못했습니다."); return; }
      refreshContent().then(function () {
        if (quiet) { toast("info", short + " " + diff + " 클리어를 다시 기록했습니다."); return; }
        toast("ok", short + " " + diff + " 원정대 클리어 — " + char, {
          actionLabel: "되돌리기",
          onAction: function () {
            post("/raid-check/extreme/clear", { raid_name: raid }).then(function (r) {
              if (!r.success) { toast("err", r.reason || "되돌리지 못했습니다."); return; }
              refreshContent().then(function () { toast("info", short + " 클리어를 되돌렸습니다."); });
            });
          },
        });
      });
    });
  }

  function extremeClear(tile) {
    var raid = tile.dataset.xRaid, short = tile.dataset.short || raid;
    var prevDiff = tile.dataset.diff, prevChar = tile.dataset.xBy;
    var key = "x\n" + raid;
    if (busy[key]) return;
    busy[key] = true;
    tile.classList.add("is-busy");
    post("/raid-check/extreme/clear", { raid_name: raid }).then(function (res) {
      tile.classList.remove("is-busy");
      delete busy[key];
      if (!res.success) { shake([tile]); toast("err", res.reason || "해제하지 못했습니다."); return; }
      refreshContent().then(function () {
        toast("info", short + " 클리어 기록을 해제했습니다.", {
          actionLabel: "되돌리기",
          onAction: function () {
            var fresh = all(".hw-tile[data-x-raid]").filter(function (s) { return s.dataset.xRaid === raid && s.dataset.diff === prevDiff; })[0];
            if (fresh && prevChar) extremeSet(fresh, prevDiff, prevChar, true);
          },
        });
      });
    });
  }

  // ── 클릭 위임 ─────────────────────────────────────────
  document.addEventListener("click", function (e) {
    var t = e.target;
    if (!t.closest) return;

    if (suppressClick) {
      suppressClick = false;
      if (t.closest("[data-hw-scrub]")) return; // 방금 끝난 문지르기의 click
    }

    var pick = t.closest("[data-hw-pick]");
    if (pick) { pickDifficulty(pick, pick.dataset.hwPick); return; }

    var xpick = t.closest("[data-x-pick]");
    if (xpick) {
      var xm = xpick.closest(".menu");
      var xtrig = xm && document.querySelector('[aria-controls="' + esc(xm.id) + '"]');
      if (window.uiPopup) window.uiPopup.close(false);
      var xt = xtrig && xtrig.closest(".hw-tile");
      if (xt) extremeSet(xt, xpick.dataset.xDiff, xpick.dataset.xPick);
      return;
    }

    var xhit = t.closest(".hw-tile[data-x-raid] .hw-hit");
    if (xhit) {
      var xtile = xhit.closest(".hw-tile");
      if (xhit.getAttribute("aria-disabled") === "true") return;
      if (xhit.hasAttribute("data-x-clear")) extremeClear(xtile);
      else if (xhit.dataset.xChar) extremeSet(xtile, xtile.dataset.diff, xhit.dataset.xChar);
      return; // 캐릭터가 여럿이면 ui.js가 메뉴를 연다
    }

    var hit = t.closest("[data-hw-hit]");
    if (hit) { doToggle(hit.closest("[data-hw-item]")); return; }

    var view = t.closest("[data-hw-view]");
    if (view) {
      if (view.getAttribute("aria-pressed") === "true") return;
      morph(function () { setView(view.dataset.hwView); });
      var p = readPrefs(); p.view = view.dataset.hwView; writePrefs(p);
      return;
    }

    var left = t.closest("[data-hw-left]");
    if (left) {
      var on = left.getAttribute("aria-pressed") !== "true";
      setLeft(on);
      var lp = readPrefs(); lp.left = on; writePrefs(lp);
      return;
    }

    if (t.closest("[data-notice-close]")) {
      var notice = t.closest("[data-notice]");
      try { localStorage.setItem(NOTICE_KEY, notice.dataset.notice); } catch (err) { /* 이번 화면에서만 닫힌다 */ }
      notice.hidden = true;
      return;
    }

    var more = t.closest("[data-hw-more]");
    if (more) {
      var mon = more.getAttribute("aria-pressed") !== "true";
      morph(function () { setMore(mon); });
      var mp = readPrefs(); mp.more = mon; writePrefs(mp);
      return;
    }

    var ptab = t.closest("[data-hp-tab]");
    if (ptab) {
      var card = ptab.closest(".hc-party");
      all("[data-hp-tab]", card).forEach(function (b) { b.setAttribute("aria-pressed", b === ptab ? "true" : "false"); });
      all("[data-hp-panel]", card).forEach(function (pn) { pn.hidden = pn.dataset.hpPanel !== ptab.dataset.hpTab; });
      return;
    }


    var inv = t.closest("[data-inv-toggle]");
    if (inv) {
      var form = inv.closest(".inv-form"), panel = form.querySelector(".inv-pick");
      panel.hidden = !panel.hidden;
      inv.setAttribute("aria-expanded", panel.hidden ? "false" : "true");
      syncInvite(form);
      return;
    }

    if (t.closest("#home-reload")) refreshContent();
  });

  // ── 초대 수락: 캐릭터에 맞춰 역할 기본값 ───────────────
  function syncInvite(form) {
    var map = {};
    try { map = JSON.parse(form.dataset.supports || "{}"); } catch (err) { map = {}; }
    var cs = form.querySelector('select[name="character_name"]'), rs = form.querySelector('select[name="role"]');
    if (!cs || !rs) return;
    var isSupport = !!map[cs.value];
    var opt = rs.querySelector('option[value="support"]');
    if (opt) opt.disabled = !isSupport;
    if (!form.dataset.roleTouched) rs.value = isSupport ? "support" : "dps";
    else if (!isSupport && rs.value === "support") rs.value = "dps";
    form.__syncing = true;
    rs.dispatchEvent(new Event("change"));
    form.__syncing = false;
    var label = form.parentNode.querySelector("[data-inv-char]");
    if (label) label.textContent = cs.value;
  }
  document.addEventListener("change", function (e) {
    var form = e.target.closest && e.target.closest(".inv-form");
    if (!form) return;
    if (e.target.name === "role" && !form.__syncing) form.dataset.roleTouched = "1";
    if (e.target.name === "character_name") syncInvite(form);
  });
  // 선택칸을 한 번도 안 열고 바로 수락해도 역할이 캐릭터에 맞게 들어간다
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (form.classList && form.classList.contains("inv-form")) syncInvite(form);
  }, true);
})();
