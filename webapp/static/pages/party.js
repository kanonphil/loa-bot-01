// 공대 화면 스크립트 — 목록(참여 칸) · 공대 열기 · 상세(참여 줄, 팝오버)를 한 파일에서 data-pt 값으로 나눠 쓴다.
// party-live.js가 .page-content를 통째로 바꿔 끼우고 <script>를 다시 실행하므로, 이 파일은 여러 번 실행돼도
// document 전체에 리스너를 겹쳐 달지 않고 root 안의 요소에만 붙인다.
(function () {
  "use strict";
  var root = document.querySelector("[data-pt]");
  if (!root) return;
  var kind = root.getAttribute("data-pt");

  function $(sel, scope) { return (scope || root).querySelector(sel); }
  function $$(sel, scope) { return [].slice.call((scope || root).querySelectorAll(sel)); }
  function fire(el) { el.dispatchEvent(new Event("change", { bubbles: true })); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  // ── 목록: 고른 캐릭터에 맞춰 역할·파티를 채운다 ───────────────
  function initList() {
    $$("[data-pt-join]").forEach(function (form) {
      var select = form.elements.character_name;
      var role = form.elements.role;
      var group = form.elements.party_group;
      function sync() {
        var opt = select.options[select.selectedIndex];
        if (!opt) return;
        role.value = opt.getAttribute("data-role") || "dps";
        var g = opt.getAttribute("data-group");
        group.value = g || "";
        group.disabled = !g; // 비활성 필드는 제출되지 않는다 — 분할 없는 공대는 party_group을 보내지 않는다
      }
      select.addEventListener("change", sync);
      sync();
    });
  }

  // ── 상세 ────────────────────────────────────────────────
  function initDetail() {
    // 참여 줄: 캐릭터 → 역할 → 파티 순으로 자동 채움
    var charSelect = $("#join-character-select");
    if (charSelect) {
      var roleSelect = $("#join-role-select");
      var groupSelect = $("#join-group-select");
      var mapEl = $("#join-support-map");
      var isSupport = {};
      try { isSupport = JSON.parse(mapEl.textContent); } catch (e) { /* 없으면 전부 딜러 */ }
      var supportOption = roleSelect.querySelector('option[value="support"]');
      var syncRole = function () {
        var sup = !!isSupport[charSelect.value];
        supportOption.disabled = !sup;
        if (sup) roleSelect.value = "support";
        else if (roleSelect.value === "support") roleSelect.value = "dps";
        fire(roleSelect);
      };
      // 서포터는 서포터 없는 파티를, 딜러는 서포터가 있는 파티를 먼저 — 직접 바꿀 수 있다(기본값일 뿐)
      var syncGroup = function () {
        if (!groupSelect) return;
        var open = [].slice.call(groupSelect.options).filter(function (o) { return !o.disabled; });
        var want = roleSelect.value === "support"
          ? open.filter(function (o) { return o.dataset.hasSupport !== "1"; })
          : open.filter(function (o) { return o.dataset.hasSupport === "1"; });
        var pick = (want[0] || open[0]);
        if (pick && groupSelect.value !== pick.value) { groupSelect.value = pick.value; fire(groupSelect); }
      };
      charSelect.addEventListener("change", function () { syncRole(); syncGroup(); });
      roleSelect.addEventListener("change", syncGroup);
      syncRole();
      syncGroup();

      // 빈 자리를 누르면 그 파티로 참여 칸을 채운다
      $$("[data-pick-group]").forEach(function (slot) {
        function pick() {
          if (!groupSelect) return;
          groupSelect.value = slot.getAttribute("data-pick-group");
          fire(groupSelect);
          $$("[data-pick-group]").forEach(function (s) { s.classList.remove("is-picked"); });
          slot.classList.add("is-picked");
          var bar = $("#join");
          if (bar && bar.scrollIntoView) bar.scrollIntoView({ block: "nearest", behavior: "smooth" });
        }
        slot.classList.add("is-pickable");
        slot.addEventListener("click", pick);
        slot.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
      });
    }

    // 팝오버(일정 변경 · 초대) — 한 번에 하나, Esc·바깥 클릭으로 닫고 연 버튼으로 포커스가 돌아온다
    function place(pop, opener) {
      var base = root.getBoundingClientRect();
      var r = opener.getBoundingClientRect();
      var width = pop.offsetWidth || 320;
      var left = Math.max(0, Math.min(r.left - base.left, base.width - width));
      pop.style.left = left + "px";
      pop.style.top = (r.bottom - base.top + 6) + "px";
    }
    function openPop(pop, opener) {
      if (!pop) return;
      pop.hidden = false;
      opener.setAttribute("aria-expanded", "true");
      place(pop, opener);
      if (window.uiPopup) {
        window.uiPopup.open({
          el: pop, opener: opener,
          close: function () { pop.hidden = true; opener.setAttribute("aria-expanded", "false"); },
        });
      }
      var first = pop.querySelector("input:not([type=hidden]), select, button");
      if (first) first.focus();
    }
    $$("[data-pop-open]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var pop = document.getElementById(btn.getAttribute("data-pop-open"));
        if (pop && !pop.hidden && window.uiPopup) { window.uiPopup.close(true); return; }
        openPop(pop, btn);
      });
    });
    $$("[data-invite-slot]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var pop = $("#invite-pop");
        if (!pop) return;
        if (!pop.hidden && window.uiPopup) { window.uiPopup.close(true); return; }
        var slot = $("#invite-slot");
        if (slot) slot.value = btn.getAttribute("data-invite-slot");
        var title = $("#invite-title");
        if (title) title.textContent = btn.getAttribute("data-invite-label") + " 자리 초대";
        openPop(pop, btn);
      });
    });
    $$("[data-pop-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { if (window.uiPopup) window.uiPopup.close(true); });
    });

    // 일정 변경 폼 — 날짜 선택기는 팝오버 안에 붙인다(static)
    var dtInput = $("#reschedule-datetime-input");
    if (dtInput && window.flatpickr && window.initPartyDatetimePicker) {
      var picker = window.initPartyDatetimePicker("#reschedule-datetime-input", { minDate: null, static: true });
      var initial = dtInput.getAttribute("data-initial");
      if (initial) picker.setDate(new Date(initial), true);
      window.attachQuickAdjustButtons(picker, "#reschedule-quick-adjust");
      var form = $("#reschedule-form");
      form.addEventListener("submit", function (e) {
        if (!dtInput.value) {
          e.preventDefault();
          if (window.showToast) window.showToast("err", "일정을 선택해 주세요.");
        }
      }, true);
    }
  }

  // ── 공대 열기 ───────────────────────────────────────────
  function initCreate() {
    var data = {};
    try { data = JSON.parse($("#pt-create-data").textContent); } catch (e) { /* 빈 값 */ }
    var form = $("#party-create-form");
    var raidIn = $("#raid-name-input"), diffIn = $("#difficulty-input"), profIn = $("#proficiency-input"), roleIn = $("#role-input");
    var memoIn = $("#memo-input");
    var dtIn = $("#scheduled-datetime-input");
    var submit = $("#party-create-submit"), hint = $("#submit-hint");
    var charList = $("#char-list");
    var picker = window.flatpickr ? window.initPartyDatetimePicker("#scheduled-datetime-input", { static: true }) : null;
    var state = { slots: 0, split: 0, req: "", short: "", options: [], userPicked: false, custom: false };
    var checkTimer = null, checkCtl = null;

    function pad(n) { return String(n).padStart(2, "0"); }
    function formatValue(d) { return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + "T" + pad(d.getHours()) + ":" + pad(d.getMinutes()); }
    function dtValue() { return dtIn.value || ""; }

    // 단계 번호 표시
    function markSteps() {
      $("#k1").classList.toggle("is-done", !!raidIn.value);
      $("#k2").classList.toggle("is-done", !!dtValue());
      var ready = !!(raidIn.value && diffIn.value && dtValue());
      submit.disabled = !ready;
      hint.hidden = ready;
    }

    // 레이드·난이도
    function pickDifficulty(btn) {
      $$(".pt-rcard .seg > button[aria-pressed='true']").forEach(function (b) { b.setAttribute("aria-pressed", "false"); });
      $$(".pt-rcard.is-on").forEach(function (c) { c.classList.remove("is-on"); });
      btn.setAttribute("aria-pressed", "true");
      btn.closest(".pt-rcard").classList.add("is-on");
      // 카드 제목 옆에 고른 난이도의 입장 조건(전투력 · 레벨)을 보여준다
      $$("[data-card-req]").forEach(function (s) { s.textContent = s.dataset.default; });
      var req = btn.closest(".pt-rcard").querySelector("[data-card-req]");
      if (req && btn.dataset.req) req.textContent = btn.dataset.req;
      raidIn.value = btn.dataset.raid;
      diffIn.value = btn.dataset.diff;
      state.slots = Number(btn.dataset.slots);
      state.split = Number(btn.dataset.split);
      state.req = btn.dataset.req || "";
      state.short = btn.dataset.short;
      refresh();
    }
    $$(".pt-rcard .seg > button").forEach(function (b) { b.addEventListener("click", function () { if (!b.disabled) pickDifficulty(b); }); });

    function findDiffButton(raid, diff) {
      return $$(".pt-rcard .seg > button").filter(function (b) { return b.dataset.raid === raid && b.dataset.diff === diff && !b.disabled; })[0];
    }

    // 일정 프리셋
    var presetBtns = $$("[data-preset]");
    var customBtn = $("[data-preset-custom]");
    var customBox = $("#custom-when");
    function syncPresetUi() {
      var v = dtValue();
      var hit = false;
      presetBtns.forEach(function (b) {
        var on = !state.custom && b.dataset.preset === v;
        hit = hit || on;
        b.classList.toggle("on", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
      var customOn = state.custom || (!!v && !hit);
      customBtn.classList.toggle("on", customOn);
      customBtn.setAttribute("aria-pressed", customOn ? "true" : "false");
      customBox.hidden = !customOn;
    }
    function setTime(value) {
      if (picker) picker.setDate(value, true); else dtIn.value = value;
      refresh();
    }
    presetBtns.forEach(function (b) {
      b.addEventListener("click", function () { state.custom = false; setTime(b.dataset.preset); });
    });
    customBtn.addEventListener("click", function () {
      state.custom = true;
      syncPresetUi();
      if (picker) picker.open();
    });
    if (picker) picker.config.onChange.push(function () { refresh(); });
    else dtIn.addEventListener("change", refresh);

    // 숙련도
    $$("[data-prof]", $(".pt-chips")).forEach(function (b) {
      b.addEventListener("click", function () { setProf(b.dataset.prof); });
    });
    function setProf(v) {
      profIn.value = v;
      $$(".pt-chips [data-prof]").forEach(function (b) {
        var on = b.dataset.prof === v;
        b.classList.toggle("on", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
      renderPreview();
    }

    // 다시 열기
    $$("[data-reopen]").forEach(function (b) {
      b.addEventListener("click", function () {
        var btn = findDiffButton(b.dataset.raid, b.dataset.diff);
        if (btn) pickDifficulty(btn);
        if (b.dataset.prof) setProf(b.dataset.prof);
        memoIn.value = b.dataset.memo || "";
        state.custom = false;
        setTime(b.dataset.time);
        state.userPicked = false;
      });
    });

    // 캐릭터 목록(추천·불가 사유)
    function currentChoice() {
      var c = charList.querySelector("input:checked");
      return c ? c.value : "";
    }
    function renderChars(options) {
      var keep = state.userPicked ? currentChoice() : null;
      charList.textContent = "";
      var chosen = null;
      var ordered = options.slice();
      ordered.forEach(function (o) {
        var label = el("label", "pt-copt" + (o.ok ? "" : " is-dis"));
        var input = el("input");
        input.type = "radio"; input.name = "character_name"; input.value = o.name;
        input.disabled = !o.ok;
        input.dataset.role = o.role;
        // 서버가 그린 목록과 같은 두 줄: 이름 + 역할 뱃지 / 직업 · 레벨 · 전투력. 길면 줄을 바꾸고 자르지 않는다
        var tags = el("span", "pt-copt-tags");
        if (o.recommended) tags.appendChild(el("span", "ui-chip is-accent", "추천"));
        tags.appendChild(el("span", "ui-chip" + (o.is_support ? " is-ok" : ""), o.is_support ? "서포터" : "딜러"));
        var line = el("span", "pt-copt-l2");
        line.appendChild(el("span", "", o.cls));
        var add = function (label, value) {
          var s = el("span", "", label + " ");
          s.appendChild(el("span", "val", value));
          line.appendChild(s);
        };
        add("Lv.", o.level != null ? Number(o.level).toFixed(2) : "—");
        if (o.combat_power) add("전투력", Number(o.combat_power).toLocaleString("ko-KR", { maximumFractionDigits: 0 }));
        if (!o.ok || o.note) line.appendChild(el("span", "pt-copt-why", o.ok ? o.note : o.reason));
        label.appendChild(input); label.appendChild(el("span", "pt-dot")); label.appendChild(el("b", "pt-copt-name", o.name));
        label.appendChild(tags); label.appendChild(line);
        charList.appendChild(label);
        if (o.ok && ((keep && keep === o.name) || (keep === null && o.recommended))) chosen = input;
      });
      var later = el("label", "pt-copt");
      var li = el("input"); li.type = "radio"; li.name = "character_name"; li.value = "";
      later.appendChild(li); later.appendChild(el("span", "pt-dot"));
      later.appendChild(el("b", "pt-copt-name", "나중에 직접 참여"));
      later.appendChild(el("span", "pt-copt-l2", "파티장만 하고 자리는 비워 둡니다"));
      charList.appendChild(later);
      if (keep === "") chosen = li;
      if (!chosen) chosen = li;
      chosen.checked = true;
      syncChars();
    }
    function syncChars() {
      $$(".pt-copt", charList).forEach(function (l) {
        var i = l.querySelector("input");
        l.classList.toggle("is-on", i.checked);
      });
      var c = charList.querySelector("input:checked");
      roleIn.value = c && c.value && c.dataset.role ? c.dataset.role : "dps";
      renderPreview();
    }
    charList.addEventListener("change", function () { state.userPicked = true; syncChars(); });

    // 일정·중복 안내 + 추천 계산 — 서버가 한 번에 계산한다
    function refresh() {
      markSteps();
      syncPresetUi();
      renderPreview();
      clearTimeout(checkTimer);
      checkTimer = setTimeout(runCheck, 150);
    }
    function runCheck() {
      if (checkCtl) checkCtl.abort();
      var raid = raidIn.value, diff = diffIn.value, when = dtValue();
      if (!raid && !when) return;
      checkCtl = window.AbortController ? new AbortController() : null;
      var url = "/parties/create/check?raid_name=" + encodeURIComponent(raid) + "&difficulty=" + encodeURIComponent(diff) + "&scheduled_datetime=" + encodeURIComponent(when);
      fetch(url, { headers: { "X-Requested-With": "XMLHttpRequest" }, signal: checkCtl ? checkCtl.signal : undefined })
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
        .then(applyCheck)
        .catch(function () { /* 안내가 없어도 열 수는 있다 */ });
    }
    function applyCheck(res) {
      $("#reset-label").textContent = res.reset.label;
      $("#warn-reset").hidden = !res.reset.next_week;
      var dup = $("#warn-dup");
      if (res.duplicates && res.duplicates.length) {
        var d = res.duplicates[0];
        var span = dup.querySelector("span");
        span.textContent = "";
        span.appendChild(el("b", "", "같은 시간대에 " + d.title + "이 이미 모집 중"));
        span.appendChild(document.createTextNode(" · " + (d.leader ? d.leader + " 님 공대 " : "") + d.filled + "/" + d.total + " · " + d.when + (res.duplicates.length > 1 ? " 외 " + (res.duplicates.length - 1) + "개" : "")));
        dup.querySelector("a").href = "/parties/" + encodeURIComponent(d.message_id);
        dup.hidden = false;
      } else {
        dup.hidden = true;
      }
      var subs = $("#prev-subs"), n = raidIn.value ? res.subscribers : null;
      if (subs) {
        // 숫자를 모르면(봇 응답 없음) 원래 안내 문구 그대로
        subs.textContent = n > 0 ? "열면 구독자 " + n + "명에게 DM이 갑니다"
          : (n === 0 ? "이 난이도 구독자가 없어 DM은 가지 않습니다" : subs.getAttribute("data-default"));
      }
      if (res.has_summary && raidIn.value) {
        state.options = res.options;
        renderChars(res.options);
      }
    }

    // 미리보기
    function renderPreview() {
      var set = function (sel, text) { $(sel).textContent = text; };
      var picked = !!raidIn.value;
      set("#prev-title", picked ? raidIn.value + " " + diffIn.value : "레이드를 고르세요");
      var prof = $("#prev-prof");
      prof.textContent = "";
      if (profIn.value) prof.appendChild(el("span", "ui-chip", profIn.value));
      var d = picker && picker.selectedDates[0];
      set("#prev-when", d ? (d.getMonth() + 1) + "/" + d.getDate() + " (" + "일월화수목금토"[d.getDay()] + ") " + pad(d.getHours()) + ":" + pad(d.getMinutes()) : "–");
      set("#prev-req", picked && state.req ? state.req : "–");
      var choice = charList.querySelector("input:checked");
      var me = choice && choice.value ? { name: choice.value, role: choice.dataset.role || "dps" } : null;
      set("#prev-char", me ? me.name + " (" + (me.role === "support" ? "서포터" : "딜러") + ")" : "나중에 직접 참여");
      var memo = memoIn.value.trim();
      $("#prev-memo-row").hidden = !memo;
      set("#prev-memo", memo);
      // 자리: 파티(보통 4명)마다 마지막 칸이 서포터
      var total = picked ? state.slots : 0, supTotal = total ? Math.max(1, Math.floor(total / 4)) : 0, dpsTotal = total - supTotal;
      var slots = $("#prev-slots"), per = supTotal ? total / supTotal : 1;
      slots.textContent = "";
      var mine = me ? (me.role === "support" ? per - 1 : 0) : -1;
      for (var i = 0; i < total; i++) {
        var isSup = i % per === per - 1;
        slots.appendChild(el("span", (isSup ? "is-sup" : "") + (i === mine ? " is-me" : ""), i === mine ? "나" : isSup ? "폿" : "딜"));
      }
      var dps = total && me && me.role !== "support" ? 1 : 0, sup = total && me && me.role === "support" ? 1 : 0;
      set("#prev-comp", "딜 " + dps + "/" + dpsTotal + " · 폿 " + sup + "/" + supTotal);
    }
    memoIn.addEventListener("input", renderPreview);

    form.addEventListener("submit", function (e) {
      // flatpickr가 원본 입력을 숨겨 브라우저 required 말풍선이 안 뜬다 — 직접 확인
      if (!raidIn.value) { e.preventDefault(); if (window.showToast) window.showToast("err", "레이드와 난이도를 골라 주세요."); return; }
      if (!dtValue()) { e.preventDefault(); if (window.showToast) window.showToast("err", "일정을 선택해 주세요."); }
    });

    // 처음 상태: 실패 후 되돌아온 값 → 없으면 비어 있음
    var preset = data.preset || {};
    if (preset.raid) {
      var btn = findDiffButton(preset.raid, preset.difficulty);
      if (btn) pickDifficulty(btn);
    }
    if (preset.scheduled_datetime) { setTime(preset.scheduled_datetime); }
    if (preset.character_name) state.userPicked = true;
    refresh();
    if (preset.character_name) {
      var want = [].slice.call(charList.querySelectorAll("input")).filter(function (i) { return i.value === preset.character_name; })[0];
      if (want && !want.disabled) { want.checked = true; syncChars(); }
    }
  }

  if (kind === "list") initList();
  else if (kind === "detail") initDetail();
  else if (kind === "create") initCreate();
})();
