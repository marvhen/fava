// @ts-check

/** @type import("../../../../frontend/src/extensions").ExtensionModule */
export default {
  onExtensionPageLoad(ctx) {
    const statusEl = document.getElementById("md-status");
    const savedEl = document.getElementById("md-saved");
    const currentEl = document.getElementById("md-current");
    const saveBtn = document.getElementById("md-save");
    const newBtn = document.getElementById("md-new");
    const newName = document.getElementById("md-new-name");
    const newRow = document.getElementById("md-new-row");
    const selectEl = document.getElementById("md-select");
    const listEl = document.getElementById("md-files");
    const textEl = document.getElementById("md-text");
    if (
      !(statusEl instanceof HTMLElement) ||
      !(savedEl instanceof HTMLElement) ||
      !(currentEl instanceof HTMLElement) ||
      !(saveBtn instanceof HTMLButtonElement) ||
      !(newBtn instanceof HTMLButtonElement) ||
      !(newName instanceof HTMLInputElement) ||
      !(newRow instanceof HTMLElement) ||
      !(selectEl instanceof HTMLSelectElement) ||
      !(listEl instanceof HTMLElement) ||
      !(textEl instanceof HTMLTextAreaElement)
    ) {
      return;
    }

    const say = (text, isError) => {
      statusEl.textContent = text;
      statusEl.className = isError ? "md-error" : "";
    };

    // EasyMDE is loaded by the template from the extension's own
    // vendored copy; it is not a module, it sets a global.
    const EasyMDECtor = /** @type {any} */ (window).EasyMDE;
    if (typeof EasyMDECtor !== "function") {
      say("The Markdown editor failed to load.", true);
      return;
    }
    const editor = new EasyMDECtor({
      element: textEl,
      autoDownloadFontAwesome: false,
      spellChecker: false,
      status: ["lines", "words"],
      minHeight: "480px",
    });

    let currentName = "";
    let currentSha = "";
    let loadedSource = "";

    // The mobile file picker is a dropdown (the card list is
    // desktop-only). Its last option is <create new file>, which
    // reveals the name box; picking a file opens it.
    selectEl.addEventListener("change", () => {
      const value = selectEl.value;
      if (value === "__new__") {
        newRow.classList.add("md-show");
        window.setTimeout(() => editor.codemirror.refresh(), 60);
        newName.focus();
      } else if (value) {
        newRow.classList.remove("md-show");
        openFile(value);
      }
    });

    const dirty = () => currentName !== "" && editor.value() !== loadedSource;

    const markOpen = () => {
      listEl.querySelectorAll("li").forEach((li) => {
        const link = li.querySelector("a[data-name]");
        li.classList.toggle(
          "md-open",
          link instanceof HTMLAnchorElement &&
            link.dataset.name === currentName,
        );
      });
      const hasOption = [...selectEl.options].some(
        (option) => option.value === currentName,
      );
      selectEl.value = hasOption ? currentName : "__new__";
    };

    const openFile = (name) => {
      if (name === currentName) return;
      if (dirty() && !window.confirm("Discard unsaved changes?")) return;
      say(`Loading ${name}…`);
      ctx.api
        .get("read", { name })
        .then((res) => {
          if (!res.ok) {
            say(res.error ?? "Could not open that file.", true);
            return;
          }
          currentName = res.name;
          currentSha = res.sha256sum;
          loadedSource = res.source;
          editor.value(res.source);
          currentEl.textContent = res.name;
          savedEl.textContent = "";
          saveBtn.disabled = false;
          say("");
          markOpen();
        })
        .catch(() => say("Could not open that file.", true));
    };

    listEl.querySelectorAll("a[data-name]").forEach((link) => {
      if (!(link instanceof HTMLAnchorElement)) return;
      link.addEventListener("click", (event) => {
        event.preventDefault();
        if (link.dataset.name) openFile(link.dataset.name);
      });
    });

    saveBtn.addEventListener("click", () => {
      if (!currentName) return;
      saveBtn.disabled = true;
      say("Saving…");
      ctx.api
        .post("save", {
          name: currentName,
          source: editor.value(),
          sha256sum: currentSha,
        })
        .then((res) => {
          saveBtn.disabled = false;
          if (!res.ok) {
            say(res.error ?? "Save failed.", true);
            return;
          }
          const wasNew = currentSha === "";
          currentSha = res.sha256sum;
          loadedSource = editor.value();
          savedEl.textContent = `Saved ${new Date().toLocaleTimeString()}`;
          say("");
          if (wasNew) window.location.reload();
        })
        .catch(() => {
          saveBtn.disabled = false;
          say("Save failed.", true);
        });
    });

    newBtn.addEventListener("click", () => {
      let name = newName.value.trim();
      if (!name) {
        say("Type a name for the new file first.", true);
        return;
      }
      if (name.includes("/") || name.includes("\\")) {
        say("The name cannot contain path separators.", true);
        return;
      }
      if (!name.toLowerCase().endsWith(".md")) name += ".md";
      if (dirty() && !window.confirm("Discard unsaved changes?")) return;
      currentName = name;
      currentSha = "";
      loadedSource = "";
      editor.value("");
      currentEl.textContent = `${name} (new)`;
      savedEl.textContent = "";
      saveBtn.disabled = false;
      say("");
      markOpen();
      editor.codemirror.focus();
    });
  },
};
