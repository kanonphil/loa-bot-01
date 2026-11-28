// 알림 설정 격자(settings.html) — 칸·레이드 이름을 누르면 바로 저장한다.
// 폼은 JS 없이도 제출되지만(303 + 토스트), 여기서 가로채 fetch(JSON)로 보내고 화면을 바로 바꾼다.
// 실패하면 서버가 돌려준 실제 상태(없으면 누르기 전 상태)로 되돌리고 토스트를 띄운다.
// 같은 표의 요청은 차례로 보낸다(서버가 현재 저장 상태를 읽고 바꿀 것을 계산하므로).
(function () {
  var ERR_NET = "서버에 연결하지 못했습니다. 잠시 후 다시 시도해주세요.";

  document.querySelectorAll("form.agrid").forEach(function (form) {
    var kind = form.getAttribute("data-agrid");
    var status = form.querySelector(".agrid-status");
    var allNote = kind === "web" ? form.parentNode.querySelector(".agrid-allnote") : null;
    var queue = Promise.resolve();

    function chipsOf(raid) {
      return [].filter.call(form.querySelectorAll(".agrid-chip"), function (b) { return b.dataset.raid === raid; });
    }
    function rowBtn(raid) {
      return [].filter.call(form.querySelectorAll(".agrid-raid"), function (b) { return b.dataset.raid === raid; })[0];
    }
    function setBtn(b, on, diff) {
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
      // JS 없는 제출용 값도 맞춰 둔다("<1|0>:<난이도>:<레이드>")
      b.value = (on ? "0" : "1") + ":" + (diff || "") + ":" + b.dataset.raid;
    }
    function snapshot(raid) {
      return chipsOf(raid).filter(function (b) { return b.classList.contains("is-on"); }).map(function (b) { return b.dataset.diff; });
    }
    function render(raid, onList) {
      var chips = chipsOf(raid);
      chips.forEach(function (b) { setBtn(b, onList.indexOf(b.dataset.diff) >= 0, b.dataset.diff); });
      var row = rowBtn(raid);
      if (row) setBtn(row, chips.length > 0 && onList.length === chips.length, "");
    }
    function setCount(n) {
      if (typeof n !== "number") return;
      form.setAttribute("data-count", String(n));
      if (allNote) allNote.hidden = n > 0;
    }
    function say(text) { if (status) status.textContent = text || ""; }

    function send(body) {
      return fetch(form.action, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Accept": "application/json", "Content-Type": "application/json", "X-Requested-With": "fetch" },
        body: JSON.stringify(body),
      }).then(function (resp) {
        if (resp.status === 401) return { success: false, reason: "로그인이 풀렸습니다. 새로고침한 뒤 다시 시도해주세요." };
        return resp.json().catch(function () { return {}; }).then(function (data) {
          if (data && typeof data.success === "boolean") return data;
          return { success: false, reason: (data && (data.reason || data.detail)) || "저장하지 못했습니다." };
        });
      }).catch(function () { return { success: false, reason: ERR_NET }; });
    }

    form.addEventListener("click", function (e) {
      var b = e.target.closest ? e.target.closest(".agrid-chip, .agrid-raid") : null;
      if (!b || !form.contains(b)) return;
      e.preventDefault();
      var raid = b.dataset.raid;
      var isRow = b.classList.contains("agrid-raid");
      var on = b.getAttribute("aria-pressed") !== "true";
      var before = snapshot(raid);
      // 바로 반영(낙관적)
      if (isRow) {
        render(raid, on ? chipsOf(raid).map(function (c) { return c.dataset.diff; }) : []);
      } else {
        var next = before.filter(function (d) { return d !== b.dataset.diff; });
        if (on) next.push(b.dataset.diff);
        render(raid, next);
      }
      var body = { kind: kind, raid_name: raid, difficulty: isRow ? null : b.dataset.diff, on: on };
      queue = queue.then(function () {
        return send(body).then(function (res) {
          if (res.success) {
            if (res.on) render(raid, res.on);
            setCount(res.count);
            say(res.message || "저장했습니다.");
            return;
          }
          render(raid, res.on || before);
          setCount(res.count);
          say("");
          if (window.showToast) window.showToast("err", res.reason || "저장하지 못했습니다.");
        });
      });
    });
  });
})();
