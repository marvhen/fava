// @ts-check

/** @type import("../../../../frontend/src/extensions").ExtensionModule */
export default {
  onExtensionPageLoad(ctx) {
    const statusEl = document.getElementById("cn-status");
    const rebuildBtn = document.getElementById("cn-rebuild");
    const resultsEl = document.getElementById("cn-results");
    const selectAll = document.getElementById("cn-select-all");
    const selectNone = document.getElementById("cn-select-none");
    if (
      !(statusEl instanceof HTMLElement) ||
      !(rebuildBtn instanceof HTMLButtonElement) ||
      !(resultsEl instanceof HTMLElement)
    ) {
      return;
    }

    const say = (text, isError) => {
      statusEl.textContent = text;
      statusEl.className = isError ? "cn-error" : "";
    };

    const boxes = () =>
      [...document.querySelectorAll(".cn-check")].filter(
        (box) => box instanceof HTMLInputElement,
      );

    const setAll = (checked) => (event) => {
      event.preventDefault();
      for (const box of boxes()) box.checked = checked;
    };
    selectAll?.addEventListener("click", setAll(true));
    selectNone?.addEventListener("click", setAll(false));

    const renderResult = (result) => {
      const li = document.createElement("li");
      if (!result.ok) {
        li.className = "cn-error";
        li.textContent = `${result.prefix}: ${result.error ?? "rebuild failed"}`;
        return li;
      }
      const years = result.years ?? [];
      const range =
        years.length > 1
          ? `${years[0]}–${years[years.length - 1]}`
          : `${years[0] ?? ""}`;
      const link = document.createElement("a");
      // Fava slugifies the ledger title to lowercase.
      link.href = `/${result.prefix}all/`;
      // data-remote keeps fava's router from intercepting the click:
      // the All book is a different ledger, outside this ledger's
      // base_url, so the SPA router cannot render it and the click
      // would silently do nothing. Same as the ledger switcher.
      link.setAttribute("data-remote", "");
      link.textContent = result.file;
      li.append(
        link,
        document.createTextNode(
          `: ${range}, ${result.transactions} transactions, ` +
            `${result.balances ?? 0} balance assertions, ` +
            `${result.size_text}` +
            (result.skipped_opening
              ? ` (${result.skipped_opening} Opening Balances left out)`
              : ""),
        ),
      );
      for (const warning of result.warnings ?? []) {
        const warn = document.createElement("div");
        warn.className = "cn-warn";
        warn.textContent = warning;
        li.append(warn);
      }
      const state = document.getElementById(`cn-state-${result.prefix}`);
      if (state) {
        state.textContent =
          `${result.file}: ${result.size_text}, built just now`;
      }
      return li;
    };

    rebuildBtn.addEventListener("click", () => {
      const prefixes = boxes()
        .filter((box) => box.checked)
        .map((box) => box.value);
      if (!prefixes.length) {
        say("Check at least one book first.", true);
        return;
      }
      rebuildBtn.disabled = true;
      resultsEl.replaceChildren();
      say(`Rebuilding ${prefixes.join(", ")}…`);
      ctx.api
        .post("rebuild", { prefixes })
        .then((res) => {
          rebuildBtn.disabled = false;
          if (!res.ok) {
            say(res.error ?? "Rebuild failed.", true);
            return;
          }
          say("");
          for (const result of res.results ?? []) {
            resultsEl.append(renderResult(result));
          }
        })
        .catch(() => {
          rebuildBtn.disabled = false;
          say("Rebuild failed.", true);
        });
    });
  },
};
