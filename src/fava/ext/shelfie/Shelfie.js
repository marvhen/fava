// @ts-check

/** @type import("../../../../frontend/src/extensions").ExtensionModule */
export default {
  onExtensionPageLoad(ctx) {
    const status = document.getElementById("sh-status");
    const search = document.getElementById("sh-search");
    const regexBox = document.getElementById("sh-regex");
    const crumbs = document.getElementById("sh-crumbs");
    const count = document.getElementById("sh-count");
    const results = document.getElementById("sh-results");
    const moreBtn = document.getElementById("sh-more");
    const picked = document.getElementById("sh-picked");
    const newPathBox = document.getElementById("sh-new-path");
    const renameBtn = document.getElementById("sh-rename");
    const clearBtn = document.getElementById("sh-clear");
    if (
      !(search instanceof HTMLInputElement) ||
      !(regexBox instanceof HTMLInputElement) ||
      !(crumbs instanceof HTMLElement) ||
      !(count instanceof HTMLElement) ||
      !(results instanceof HTMLElement) ||
      !(moreBtn instanceof HTMLButtonElement) ||
      !(picked instanceof HTMLElement) ||
      !(newPathBox instanceof HTMLTextAreaElement) ||
      !(renameBtn instanceof HTMLButtonElement) ||
      !(clearBtn instanceof HTMLButtonElement)
    ) {
      return;
    }

    const say = (text, isError) => {
      if (!status) return;
      status.textContent = text;
      status.className = isError ? "sh-error" : "";
    };

    // Browse and search over one fetched list (Marvin,
    // 2026-12-12): every file in the repo, tracked plus
    // untracked. With an empty search box the page browses
    // folders from the repo root -- breadcrumb up-navigation,
    // folders first with their file counts, then files.
    // Typing switches to search: every word of the query must
    // appear in the path, filename matches first. With the
    // Regex toggle on (Marvin, 2026-12-15) the whole query is
    // one regular expression matched against the path instead,
    // still case-insensitive like the word search; an invalid
    // pattern says so and leaves the previous results up, so
    // typing through a half-written pattern loses nothing.
    // Listings
    // are capped (Show more raises the cap) so a folder with
    // thousands of files cannot hang the phone; the count
    // always says how many there are in total.
    const PAGE = 200;
    let files = null;
    let pickedPath = "";
    let folder = ""; // "" is the repo root
    let cap = PAGE;

    const syncRename = () => {
      const next = newPathBox.value.replace(/[\r\n]+/g, "").trim();
      renameBtn.disabled = !pickedPath || !next || next === pickedPath;
      clearBtn.disabled = !pickedPath;
      newPathBox.disabled = !pickedPath;
    };

    const pick = (path) => {
      pickedPath = path;
      picked.textContent = path;
      newPathBox.value = path;
      syncRename();
      render();
    };

    // Open/Download on every file row (Marvin, 2026-12-15:
    // search found the file but offered no way to open it).
    // data-remote on both: fava's router intercepts same-host
    // anchor clicks and would render the file bytes as a page
    // instead of opening/downloading them (Nest, 2026-12-13).
    const fileAction = (path, text, download) => {
      const a = document.createElement("a");
      a.href =
        `file?path=${encodeURIComponent(path)}` +
        (download ? "&download=1" : "");
      a.className = "sh-row-act";
      a.textContent = text;
      a.setAttribute("data-remote", "");
      if (download) {
        a.setAttribute("download", "");
      } else {
        a.target = "_blank";
        a.rel = "noopener";
      }
      return a;
    };

    const fileRow = (path, label) => {
      const row = document.createElement("div");
      row.className =
        path === pickedPath ? "sh-row sh-picked" : "sh-row";
      const name = document.createElement("a");
      name.href = "#";
      name.className = "sh-row-name";
      name.textContent = label ?? path;
      name.addEventListener("click", (event) => {
        event.preventDefault();
        pick(path);
      });
      const acts = document.createElement("span");
      acts.className = "sh-row-acts";
      acts.append(
        fileAction(path, "Open", false),
        fileAction(path, "Download", true),
      );
      row.append(name, acts);
      return row;
    };

    const renderCrumbs = () => {
      crumbs.replaceChildren();
      if (search.value.trim()) return;
      const parts = folder ? folder.split("/") : [];
      const addCrumb = (label, target) => {
        const a = document.createElement("a");
        a.href = "#";
        a.textContent = label;
        a.addEventListener("click", (event) => {
          event.preventDefault();
          folder = target;
          cap = PAGE;
          render();
        });
        crumbs.append(a);
      };
      addCrumb("repo", "");
      let acc = "";
      for (const part of parts) {
        crumbs.append(document.createTextNode(" / "));
        acc = acc ? `${acc}/${part}` : part;
        addCrumb(part, acc);
      }
    };

    const renderBrowse = () => {
      const prefix = folder ? `${folder}/` : "";
      const folders = new Map(); // name -> file count below it
      const here = [];
      for (const p of files) {
        if (!p.startsWith(prefix)) continue;
        const rest = p.slice(prefix.length);
        const slash = rest.indexOf("/");
        if (slash === -1) {
          here.push(p);
        } else {
          const name = rest.slice(0, slash);
          folders.set(name, (folders.get(name) ?? 0) + 1);
        }
      }
      const folderNames = [...folders.keys()].sort((a, b) =>
        a.localeCompare(b),
      );
      here.sort((a, b) => a.localeCompare(b));
      const total = folderNames.length + here.length;
      count.textContent =
        `${total} item${total === 1 ? "" : "s"}` +
        (folder ? ` in ${folder}` : " in the repository") +
        (total > cap ? ` (showing first ${cap})` : "");
      let shown = 0;
      for (const name of folderNames) {
        if (shown >= cap) break;
        shown += 1;
        const row = document.createElement("a");
        row.href = "#";
        row.className = "sh-row sh-folder";
        const n = folders.get(name);
        row.append(
          document.createTextNode(`${name}/ `),
          Object.assign(document.createElement("span"), {
            className: "sh-row-meta",
            textContent: `(${n} file${n === 1 ? "" : "s"})`,
          }),
        );
        row.addEventListener("click", (event) => {
          event.preventDefault();
          folder = prefix + name;
          cap = PAGE;
          render();
        });
        results.append(row);
      }
      for (const p of here) {
        if (shown >= cap) break;
        shown += 1;
        results.append(fileRow(p, p.slice(prefix.length)));
      }
      moreBtn.hidden = total <= cap;
    };

    const renderSearch = (query, regex) => {
      const words = regex ? null : query.split(/\s+/);
      const matches = files.filter((p) =>
        regex
          ? regex.test(p)
          : words.every((w) => p.toLowerCase().includes(w)),
      );
      const nameHit = (p) => {
        const name = p.split("/").pop() ?? "";
        return regex
          ? regex.test(name)
          : words.every((w) => name.toLowerCase().includes(w));
      };
      matches.sort((a, b) => {
        const aHit = nameHit(a) ? 0 : 1;
        const bHit = nameHit(b) ? 0 : 1;
        return aHit - bHit || a.localeCompare(b);
      });
      count.textContent = matches.length
        ? `${matches.length} file${matches.length === 1 ? "" : "s"} match` +
          (matches.length > cap ? ` (showing first ${cap})` : "")
        : "No files match.";
      for (const p of matches.slice(0, cap)) {
        results.append(fileRow(p));
      }
      moreBtn.hidden = matches.length <= cap;
    };

    const render = () => {
      if (!files) return;
      const raw = search.value.trim();
      let regex = null;
      if (raw && regexBox.checked) {
        try {
          regex = new RegExp(raw, "i");
        } catch (err) {
          // Keep the previous results; only the count line
          // reports the bad pattern.
          count.textContent = `Invalid regex: ${err.message}`;
          count.className = "sh-count sh-error";
          return;
        }
      }
      count.className = "sh-count";
      results.replaceChildren();
      renderCrumbs();
      if (raw) {
        renderSearch(regex ? raw : raw.toLowerCase(), regex);
      } else {
        renderBrowse();
      }
    };

    const loadFiles = () =>
      ctx.api
        .get("files", {})
        .then((res) => {
          files = res.ok && Array.isArray(res.files) ? res.files : [];
          render();
        })
        .catch(() => {
          files = [];
          count.textContent = "Could not load the file list.";
        });

    search.addEventListener("input", () => {
      cap = PAGE;
      render();
    });
    regexBox.addEventListener("change", () => {
      cap = PAGE;
      search.placeholder = regexBox.checked
        ? "Search files by regex"
        : "Search files by name or path";
      render();
      search.focus();
    });
    moreBtn.addEventListener("click", () => {
      cap += PAGE;
      render();
    });
    newPathBox.addEventListener("input", syncRename);
    clearBtn.addEventListener("click", () => {
      pickedPath = "";
      picked.textContent = "No file picked yet.";
      newPathBox.value = "";
      syncRename();
      render();
    });
    renameBtn.addEventListener("click", () => {
      const next = newPathBox.value.replace(/[\r\n]+/g, "").trim();
      if (!pickedPath || !next || next === pickedPath) return;
      renameBtn.disabled = true;
      say(`Renaming ${pickedPath}…`);
      ctx.api
        .post("file-rename", { path: pickedPath, new_path: next })
        .then((res) => {
          if (!res.ok) {
            say(res.error ?? "Rename failed.", true);
            syncRename();
            return;
          }
          let msg = `Renamed ${res.path} to ${res.new_path}.`;
          const refs = res.references ?? [];
          if (refs.length) {
            msg +=
              ` Updated ${refs.length} doc reference` +
              `${refs.length === 1 ? "" : "s"}: ` +
              refs.map((r) => `${r.bean} (${r.entry})`).join("; ") +
              ".";
          }
          const warnings = res.warnings ?? [];
          if (warnings.length) {
            msg += ` Warnings: ${warnings.join("; ")}`;
          }
          say(msg);
          pickedPath = "";
          picked.textContent = "No file picked yet.";
          newPathBox.value = "";
          syncRename();
          loadFiles();
        })
        .catch(() => {
          say("Rename failed.", true);
          syncRename();
        });
    });

    syncRename();
    loadFiles();
  },
};
