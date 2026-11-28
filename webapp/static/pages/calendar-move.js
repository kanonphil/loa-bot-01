// 캘린더에서 일정 옮기기 — 내가 파티장인 공대(.cmove-party)를 다른 날(.calendar-cell[data-date])로 옮긴다.
//   PC: 끌어다 놓기. 휴대폰·키보드: "눌러서 옮기기"를 켜고 공대를 누른 뒤 날짜를 누른다
//   (키보드는 공대에서 Space로 바로 집을 수도 있다). Esc로 취소.
// 놓으면 바로 바꾸지 않고 확인 시트(새 날짜, 시간, DM 받는 인원, 주간 리셋 경고)를 띄운 뒤
// POST /calendar/move(기존 일정 변경 기능을 그대로 부름)로 저장하고 새로고침한다.
(function () {
  var grid = document.querySelector(".cmove-grid");
  if (!grid) return;
  var modeBtn = document.getElementById("cmove-mode");
  var statusEl = document.getElementById("cmove-status");
  var picked = null;     // 집은 공대 요소
  var dragging = false;
  var sheetOpen = false;
  var WD = ["일", "월", "화", "수", "목", "금", "토"];

  function say(text) { if (statusEl) statusEl.textContent = text || ""; }
  function cells() { return [].slice.call(grid.querySelectorAll(".calendar-cell[data-date]")); }
  function parties() { return [].slice.call(grid.querySelectorAll(".cmove-party")); }
  function modeOn() { return grid.classList.contains("cmove-on"); }

  // ── 날짜 계산(KST 문자열을 UTC 필드로 다뤄 브라우저 시간대와 무관하게) ──
  function toUtc(date, time) {
    var d = date.split("-"), t = (time || "00:00").split(":");
    return Date.UTC(+d[0], +d[1] - 1, +d[2], +t[0], +t[1]);
  }
  // 수요일 06:00 KST 주간 리셋 기준 주 시작 — webapp/routes/feat_calendar_move.py week_start_of와 같은 계산
  function weekStart(ms) {
    var dt = new Date(ms);
    var since = (dt.getUTCDay() - 3 + 7) % 7;
    var start = Date.UTC(dt.getUTCFullYear(), dt.getUTCMonth(), dt.getUTCDate() - since, 6, 0);
    if (start > ms) start -= 7 * 86400000;
    return start;
  }
  function resetWarning(oldMs, newMs) {
    var a = weekStart(oldMs), b = weekStart(newMs);
    if (a === b) return "";
    return b > a
      ? "수요일 06:00 주간 리셋을 넘어가 다음 주 일정이 됩니다. 이번 주 숙제로는 기록되지 않습니다."
      : "수요일 06:00 주간 리셋 전으로 옮겨 지난 주 일정이 됩니다.";
  }
  function nowKstMs() { return Date.now() + 9 * 3600000; }
  function dayLabel(date) {
    var d = new Date(toUtc(date, "00:00"));
    return (d.getUTCMonth() + 1) + "/" + d.getUTCDate() + " (" + WD[d.getUTCDay()] + ")";
  }

  // ── 집기/놓기 상태 ──
  function setPicked(el) {
    parties().forEach(function (p) { p.classList.toggle("is-picked", p === el); p.setAttribute("aria-pressed", p === el ? "true" : "false"); });
    picked = el;
    grid.classList.toggle("cmove-has-pick", !!el);
    cells().forEach(function (c) {
      if (el) { c.setAttribute("tabindex", "0"); c.setAttribute("role", "button"); c.setAttribute("aria-label", (c.getAttribute("data-label") || c.dataset.date) + "로 옮기기"); }
      else { c.removeAttribute("tabindex"); c.removeAttribute("role"); c.removeAttribute("aria-label"); }
    });
    if (el) say(el.dataset.moveTitle + " — 옮길 날짜를 누르세요. Esc로 취소합니다.");
  }
  function setMode(on) {
    grid.classList.toggle("cmove-on", on);
    if (modeBtn) { modeBtn.setAttribute("aria-pressed", on ? "true" : "false"); modeBtn.textContent = on ? "옮기기 끝내기" : "눌러서 옮기기"; }
    if (!on) setPicked(null);
    say(on ? "옮길 공대를 누르세요." : "");
  }
  if (modeBtn) {
    modeBtn.hidden = false;
    modeBtn.addEventListener("click", function () { setMode(!modeOn()); });
  }

  function cellOf(target) { return target && target.closest ? target.closest(".calendar-cell[data-date]") : null; }

  function drop(party, cell) {
    if (!party || !cell) return;
    if (cell.dataset.date === party.dataset.moveDate) {
      say("같은 날이라 옮기지 않았습니다.");
      setPicked(null);
      return;
    }
    openSheet(party, cell);
  }

  // ── PC 끌어다 놓기 ──
  parties().forEach(function (p) {
    p.addEventListener("dragstart", function (e) {
      dragging = true;
      picked = p;
      p.classList.add("is-dragging");
      grid.classList.add("cmove-dragging");
      try { e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", p.dataset.moveId); } catch (_) {}
    });
    p.addEventListener("dragend", function () {
      dragging = false;
      p.classList.remove("is-dragging");
      grid.classList.remove("cmove-dragging");
      cells().forEach(function (c) { c.classList.remove("cmove-over"); });
      if (!sheetOpen && !modeOn()) picked = null;
    });
  });
  grid.addEventListener("dragover", function (e) {
    if (!dragging) return;
    var c = cellOf(e.target);
    if (!c) return;
    e.preventDefault();
    try { e.dataTransfer.dropEffect = "move"; } catch (_) {}
    cells().forEach(function (x) { x.classList.toggle("cmove-over", x === c); });
  });
  grid.addEventListener("dragleave", function (e) {
    var c = cellOf(e.target);
    if (c && !c.contains(e.relatedTarget)) c.classList.remove("cmove-over");
  });
  grid.addEventListener("drop", function (e) {
    if (!dragging || !picked) return;
    var c = cellOf(e.target);
    if (!c) return;
    e.preventDefault();
    c.classList.remove("cmove-over");
    var p = picked;
    dragging = false;
    drop(p, c);
  });

  // ── 눌러서 옮기기(휴대폰·키보드) ──
  grid.addEventListener("click", function (e) {
    if (!modeOn() || sheetOpen) return;
    var p = e.target.closest ? e.target.closest(".cmove-party") : null;
    if (p && p !== picked) { e.preventDefault(); setPicked(p); return; }
    if (p && p === picked) { e.preventDefault(); setPicked(null); say("옮길 공대를 누르세요."); return; }
    var c = cellOf(e.target);
    if (!c) return;
    if (picked) {
      e.preventDefault(); // 다른 공대 링크 위를 눌러도 이동하지 않고 그날로 놓는다
      drop(picked, c);
    } else if (e.target.closest && e.target.closest("a.calendar-party")) {
      e.preventDefault();
      say("내가 파티장인 공대(굵은 테두리)만 옮길 수 있습니다.");
    }
  });
  grid.addEventListener("keydown", function (e) {
    if (sheetOpen) return;
    var p = e.target.closest ? e.target.closest(".cmove-party") : null;
    if (p && (e.key === " " || (e.key === "Enter" && modeOn()))) {
      e.preventDefault();
      if (!modeOn()) setMode(true);
      setPicked(p === picked ? null : p);
      return;
    }
    var c = e.target.classList && e.target.classList.contains("calendar-cell") ? e.target : null;
    if (c && picked && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); drop(picked, c); }
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" || sheetOpen) return;
    if (picked) { var back = picked; setPicked(null); say("옮기기를 취소했습니다."); back.focus(); }
    else if (modeOn()) setMode(false);
  });

  // ── 확인 시트 ──
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function openSheet(party, cell) {
    sheetOpen = true;
    var opener = party;
    var oldDate = party.dataset.moveDate, oldTime = party.dataset.moveTime || "20:00";
    var newDate = cell.dataset.date;
    var members = parseInt(party.dataset.moveMembers || "0", 10) || 0;

    var back = el("div", "dlg-back");
    var dlg = el("div", "dlg cmove-sheet");
    dlg.setAttribute("role", "dialog");
    dlg.setAttribute("aria-modal", "true");
    dlg.setAttribute("aria-labelledby", "cmove-sheet-t");
    var h = el("h2", null, "일정 옮기기");
    h.id = "cmove-sheet-t";
    dlg.appendChild(h);

    var line = el("p", "cmove-sheet-line");
    line.appendChild(el("b", null, party.dataset.moveTitle));
    line.appendChild(document.createTextNode(" · " + dayLabel(oldDate) + " " + oldTime + " → "));
    line.appendChild(el("b", "cmove-sheet-new", dayLabel(newDate)));
    dlg.appendChild(line);

    var row = el("label", "cmove-sheet-row");
    row.appendChild(el("span", "cmove-sheet-label", "시간"));
    var time = el("input", "field cmove-sheet-time");
    time.type = "time";
    time.value = oldTime;
    time.required = true;
    row.appendChild(time);
    dlg.appendChild(row);

    dlg.appendChild(el("p", "cmove-sheet-dm", members > 0
      ? "파티원 " + members + "명에게 일정 변경 DM이 갑니다."
      : "아직 다른 파티원이 없어 DM은 가지 않습니다."));
    var warn = el("p", "cmove-sheet-warn");
    warn.setAttribute("role", "status");
    dlg.appendChild(warn);

    var acts = el("div", "acts");
    var cancel = el("button", "btn", "취소");
    cancel.type = "button";
    var ok = el("button", "btn pri", "옮기기");
    ok.type = "button";
    acts.appendChild(cancel);
    acts.appendChild(ok);
    dlg.appendChild(acts);
    back.appendChild(dlg);
    document.body.appendChild(back);

    function refresh() {
      var t = time.value;
      var msgs = [];
      var past = false;
      if (t) {
        var ms = toUtc(newDate, t);
        if (ms < nowKstMs()) { past = true; msgs.push("지난 시각으로는 옮길 수 없습니다."); }
        var w = resetWarning(toUtc(oldDate, oldTime), ms);
        if (w) msgs.push(w);
      }
      warn.textContent = msgs.join(" ");
      warn.hidden = !msgs.length;
      ok.disabled = !t || past;
    }
    time.addEventListener("input", refresh);
    time.addEventListener("change", refresh);
    refresh();

    function close() {
      back.remove();
      document.removeEventListener("keydown", onKey, true);
      sheetOpen = false;
      setPicked(null);
      if (modeOn()) say("옮길 공대를 누르세요.");
      if (opener && document.contains(opener)) opener.focus();
    }
    function onKey(e) {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); say("옮기기를 취소했습니다."); return; }
      if (e.key !== "Tab") return;
      var f = [time, cancel, ok].filter(function (x) { return !x.disabled; });
      var i = f.indexOf(document.activeElement);
      if (i < 0) { e.preventDefault(); f[0].focus(); return; }
      if (e.shiftKey && i === 0) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus(); }
    }
    document.addEventListener("keydown", onKey, true);
    back.addEventListener("mousedown", function (e) { back.dataset.down = e.target === back ? "1" : ""; });
    back.addEventListener("click", function (e) { if (e.target === back && back.dataset.down === "1") close(); });
    cancel.addEventListener("click", function () { close(); say("옮기기를 취소했습니다."); });
    ok.addEventListener("click", function () {
      if (ok.disabled) return;
      ok.disabled = true;
      cancel.disabled = true;
      ok.textContent = "옮기는 중";
      post({ message_id: party.dataset.moveId, date: newDate, time: time.value }).then(function (res) {
        if (res.success) {
          var url = location.pathname + location.search;
          url = url.replace(/([?&])toast(_type)?=[^&]*/g, "$1").replace(/[?&]+$/, "");
          url += (url.indexOf("?") >= 0 ? "&" : "?") + "toast=" + encodeURIComponent(res.message || "일정을 옮겼습니다.") + "&toast_type=success";
          location.href = url;
          return;
        }
        ok.disabled = false;
        cancel.disabled = false;
        ok.textContent = "옮기기";
        refresh();
        if (window.showToast) window.showToast("err", res.reason || "일정을 옮기지 못했습니다.");
      });
    });
    time.focus();
  }

  function post(body) {
    return fetch("/calendar/move", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Accept": "application/json", "Content-Type": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify(body),
    }).then(function (resp) {
      if (resp.status === 401) return { success: false, reason: "로그인이 풀렸습니다. 새로고침한 뒤 다시 시도해주세요." };
      return resp.json().catch(function () { return {}; }).then(function (data) {
        if (data && typeof data.success === "boolean") return data;
        return { success: false, reason: (data && (data.reason || data.detail)) || "일정을 옮기지 못했습니다." };
      });
    }).catch(function () { return { success: false, reason: "서버에 연결하지 못했습니다. 잠시 후 다시 시도해주세요." }; });
  }
})();
