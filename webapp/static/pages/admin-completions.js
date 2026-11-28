// 관리자 숙제 격자(/admin/completions) — 칸을 누를 때마다 없음 → 난이도1 → 난이도2 … → 없음으로 바꾸고,
// 바뀐 칸은 점선으로 표시했다가 "바뀐 칸 저장"으로 요청 1번에 보낸다(POST /admin/completions/batch).
// 봇이 관리자 권한을 다시 검사하고 관리자 활동 기록(되돌리기 가능)을 남긴다.
(function () {
  var grid = document.querySelector("[data-acg]");
  if (!grid || grid.__acg) return;
  grid.__acg = true;

  var saveBtn = grid.querySelector("[data-acg-save]");
  var resetBtn = grid.querySelector("[data-acg-reset]");
  var msg = grid.querySelector("[data-acg-msg]");
  var saving = false;

  function cells() { return [].slice.call(grid.querySelectorAll("[data-acg-cell]")); }
  function split(v) { return v ? v.split("|") : []; }
  function toast(kind, text) { if (window.showToast) window.showToast(kind, text); }

  function render(cell) {
    var cur = cell.dataset.cur || "";
    var on = !!cur;
    cell.classList.toggle("on", on);
    cell.classList.toggle("changed", cur !== (cell.dataset.base || ""));
    cell.textContent = on ? split(cur).join("+") : "—";
    cell.setAttribute("aria-pressed", on ? "true" : "false");
    cell.setAttribute("aria-label", cell.dataset.char + " · " + cell.dataset.short + ": " + (on ? split(cur).join("+") : "기록 없음") +
      (cur !== (cell.dataset.base || "") ? " (저장 안 됨)" : ""));
  }

  function changedCells() { return cells().filter(function (c) { return (c.dataset.cur || "") !== (c.dataset.base || ""); }); }

  function sync() {
    var n = changedCells().length;
    saveBtn.disabled = saving || !n;
    resetBtn.disabled = saving || !n;
    msg.textContent = n ? "바뀐 칸 " + n + "개 — 아직 저장하지 않았습니다." : "";
  }

  function cycle(cell) {
    var diffs = split(cell.dataset.diffs), cur = cell.dataset.cur || "";
    var states = [""].concat(diffs);
    var i = cur.indexOf("|") >= 0 ? -1 : states.indexOf(cur); // 난이도가 여러 개 겹친 옛 기록이면 다음은 비움
    cell.dataset.cur = i < 0 ? "" : states[(i + 1) % states.length];
    render(cell);
    sync();
  }

  function itemsOf(cell) {
    var base = split(cell.dataset.base), cur = split(cell.dataset.cur), out = [];
    base.forEach(function (d) { if (cur.indexOf(d) < 0) out.push({ character_name: cell.dataset.char, raid_name: cell.dataset.raid, difficulty: d, done: false }); });
    cur.forEach(function (d) { if (base.indexOf(d) < 0) out.push({ character_name: cell.dataset.char, raid_name: cell.dataset.raid, difficulty: d, done: true }); });
    return out;
  }

  function shake(els) {
    els.forEach(function (el) {
      el.classList.remove("is-err");
      void el.offsetWidth;
      el.classList.add("is-err");
      setTimeout(function () { el.classList.remove("is-err"); }, 900);
    });
  }

  function save() {
    var list = changedCells();
    if (!list.length || saving) return;
    var items = [];
    list.forEach(function (c) { items = items.concat(itemsOf(c)); });
    saving = true;
    sync();
    msg.textContent = "저장하는 중…";
    fetch("/admin/completions/batch", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify({ target_discord_id: grid.dataset.target, week_key: grid.dataset.week, items: items }),
    })
      .then(function (r) {
        return r.json().catch(function () { return null; }).then(function (data) {
          if (data && typeof data.success === "boolean") return data;
          return { success: false, reason: r.status === 403 ? "관리자 모드가 꺼져 있거나 권한이 없습니다." : "저장하지 못했습니다." };
        });
      })
      .catch(function () { return { success: false, reason: "연결하지 못했습니다. 잠시 후 다시 시도해주세요." }; })
      .then(function (res) {
        saving = false;
        var failedKeys = {}, reasons = {};
        (res.results || []).forEach(function (r) {
          if (!r.success) {
            var k = r.character_name + "\n" + r.raid_name;
            failedKeys[k] = true;
            reasons[k] = r.reason;
          }
        });
        var bad = [];
        list.forEach(function (c) {
          var k = c.dataset.char + "\n" + c.dataset.raid;
          if (!res.results || failedKeys[k]) { bad.push(c); c.title = reasons[k] || res.reason || "저장하지 못했습니다."; return; }
          c.dataset.base = c.dataset.cur || "";
          c.removeAttribute("title");
          render(c);
        });
        sync();
        if (bad.length) {
          shake(bad);
          toast("err", (res.results ? bad.length + "칸은 저장하지 못했습니다. " : "") + (res.reason || reasons[bad[0].dataset.char + "\n" + bad[0].dataset.raid] || "저장하지 못했습니다."));
        } else {
          toast("ok", list.length + "칸을 저장했습니다. 관리자 활동 기록에 남았습니다.");
          msg.textContent = list.length + "칸 저장 · 작업 기록에서 되돌릴 수 있습니다.";
        }
      });
  }

  grid.addEventListener("click", function (e) {
    var cell = e.target.closest && e.target.closest("[data-acg-cell]");
    if (cell && !saving) { cycle(cell); return; }
    if (e.target.closest("[data-acg-save]")) { save(); return; }
    if (e.target.closest("[data-acg-reset]")) {
      changedCells().forEach(function (c) { c.dataset.cur = c.dataset.base || ""; c.removeAttribute("title"); render(c); });
      sync();
    }
  });

  // 저장하지 않은 칸이 있으면 다른 사람·주차로 넘어가기 전에 묻는다
  window.addEventListener("beforeunload", function (e) {
    if (changedCells().length) { e.preventDefault(); e.returnValue = ""; }
  });
})();
