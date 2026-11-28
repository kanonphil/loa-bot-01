/* 관리 › 레이드 맨 위 초안 카드(_admin_raid_drafts.html).
 * 카드 영역은 htmx로 나중에 끼워지므로, 끼워진 뒤 테마 드롭다운을 다시 입히고
 * "새 카테고리 만들기"를 고르면 새 카테고리 이름 칸을 보여준다. */
(function () {
  function syncNewCategory(select) {
    var input = document.getElementById(select.getAttribute("data-rd-cat"));
    if (!input) return;
    var isNew = select.value === "__new__";
    input.hidden = !isNew;
    input.required = isNew;
  }

  function bind(root) {
    if (window.initThemedSelects) window.initThemedSelects();
    root.querySelectorAll("select[data-rd-cat]").forEach(function (select) {
      if (select.dataset.rdBound) return;
      select.dataset.rdBound = "1";
      select.addEventListener("change", function () { syncNewCategory(select); });
      syncNewCategory(select);
    });
  }

  document.addEventListener("htmx:afterSwap", function (e) {
    var el = document.getElementById("raid-drafts");
    if (el) bind(el);
  });
  document.addEventListener("DOMContentLoaded", function () {
    var el = document.getElementById("raid-drafts");
    if (el) bind(el);
  });
})();
