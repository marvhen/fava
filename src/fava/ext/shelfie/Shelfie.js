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
    const modePayeesBtn = document.getElementById("sh-mode-payees");
    const modeBrowseBtn = document.getElementById("sh-mode-browse");
    const searchPayeeBtn = document.getElementById("sh-search-payee");
    const searchFileBtn = document.getElementById("sh-search-file");
    const searchPathBtn = document.getElementById("sh-search-path");
    const regexLabel = document.getElementById("sh-regex-label");
    const groupBox = document.getElementById("sh-group");
    const renameBox = document.getElementById("sh-rename-box");
    const cancelRenameBtn = document.getElementById("sh-rename-cancel");
    const preview = document.getElementById("sh-preview");
    const card = document.getElementById("sh-card");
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
      !(clearBtn instanceof HTMLButtonElement) ||
      !(modePayeesBtn instanceof HTMLButtonElement) ||
      !(modeBrowseBtn instanceof HTMLButtonElement) ||
      !(searchPayeeBtn instanceof HTMLButtonElement) ||
      !(searchFileBtn instanceof HTMLButtonElement) ||
      !(searchPathBtn instanceof HTMLButtonElement) ||
      !(renameBox instanceof HTMLElement) ||
      !(cancelRenameBtn instanceof HTMLButtonElement) ||
      !(preview instanceof HTMLElement) ||
      !(groupBox instanceof HTMLInputElement)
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
    // Payees first (Marvin, 2026-12-28): the page opens on
    // this book's payee folders (f/<book>/<Payee>/), grouped
    // A-Z; browsing b/, t/, or the repo root is the explicit
    // "Browse repo" mode, not the default. The book prefix
    // comes from the template (ledger stem minus year); the
    // URL segment (mb26) is the fallback.
    let mode = "payees"; // "payees" | "browse"
    let payee = null; // selected payee folder name, or null
    // Inside a payee, files group into dynamic year folders
    // (Marvin, 2026-12-28), derived from the filename's
    // leading date, like the A-Z letter folders above them.
    // Tapping a year goes into it; back returns to the
    // payee's year list, then to all payees.
    let year = null; // selected year folder, or null
    // A-Z groups are dynamic folders (Marvin, 2026-12-28):
    // tapping a letter navigates into it, like tapping a
    // year inside a payee -- no expand-in-place. Back chain:
    // year -> payee (years) -> letter (payees) -> letters.
    // The Group checkbox (Marvin, 2026-12-28, checked by
    // default) controls whether the A-Z and year groupings
    // are shown at all; unchecked, the raw list appears --
    // flat payees at the top, flat files inside a payee.
    // Unchecking drops the grouping layer the user is
    // inside (letter -> raw payees, year -> the payee's raw
    // files); rechecking restores the grouping at that
    // level. Filter results follow the same rule: group
    // headings over matches when checked, flat when not.
    let letter = null; // selected A-Z letter folder, or null
    // Search kinds (Marvin, 2026-12-28): "payee filter"
    // filters the payee list by name and is the default at
    // the payee list; "file filter" filters files by name
    // within the current payee/year (or browse folder) and
    // is the default inside a payee and inside a year
    // folder; "path filter" is the explicit option for the
    // global word/regex search over every path in the repo.
    // Navigating into a context resets to its default;
    // switching kind manually holds until the next such
    // navigation.
    let searchKind = "payee"; // "payee" | "file" | "path"
    // Rename box hidden until a row's Rename button (beside
    // Open/Download) is clicked (Marvin, 2026-12-28).
    let renameShown = false;
    const book =
      (card instanceof HTMLElement && card.dataset.book) ||
      (location.pathname.split("/").filter(Boolean)[0] ?? "").replace(
        /(All|\d+)$/,
        "",
      );

    const syncRename = () => {
      const next = newPathBox.value.replace(/[\r\n]+/g, "").trim();
      renameBtn.disabled = !pickedPath || !next || next === pickedPath;
      clearBtn.disabled = !pickedPath;
      newPathBox.disabled = !pickedPath;
      renameBox.hidden = !renameShown || !pickedPath;
    };

    // Document previewer (Marvin, 2026-12-28), modeled on
    // fava's own documents page (DocumentPreview.svelte):
    // PDF in an <object>, images in an <img>, HTML in a
    // sandboxed <iframe>, plain text as text. The pane sits
    // below the existing layout in desktop and mobile alike
    // (Marvin, 2026-12-28; template CSS). Bytes come from the
    // existing `file`
    // endpoint, so HEIC arrives as JPEG like Open does.
    const TEXT_EXTS = new Set([
      "bean", "csv", "json", "log", "md", "ps1", "py", "qfx",
      "sh", "txt", "xml", "yaml", "yml",
    ]);
    const IMAGE_EXTS = new Set([
      "bmp", "gif", "heic", "heif", "ico", "jpeg", "jpg",
      "png", "svg", "webp",
    ]);
    const fileUrl = (path, download) =>
      `file?path=${encodeURIComponent(path)}` +
      (download ? "&download=1" : "");
    const renderPreview = () => {
      preview.replaceChildren();
      if (!pickedPath) {
        const hint = document.createElement("div");
        hint.className = "sh-preview-hint";
        hint.textContent = "Pick a document to preview it here.";
        preview.append(hint);
        return;
      }
      const ext = (pickedPath.split(".").pop() ?? "").toLowerCase();
      const url = fileUrl(pickedPath, false);
      if (ext === "pdf") {
        const obj = document.createElement("object");
        obj.title = pickedPath;
        obj.data = url;
        obj.className = "sh-preview-frame";
        preview.append(obj);
      } else if (IMAGE_EXTS.has(ext)) {
        const img = document.createElement("img");
        img.src = url;
        img.alt = pickedPath;
        img.className = "sh-preview-img";
        preview.append(img);
      } else if (ext === "html" || ext === "htm") {
        const frame = document.createElement("iframe");
        frame.src = url;
        frame.title = pickedPath;
        frame.setAttribute("sandbox", "");
        frame.className = "sh-preview-frame";
        preview.append(frame);
      } else if (TEXT_EXTS.has(ext)) {
        const pre = document.createElement("pre");
        pre.className = "sh-preview-text";
        pre.textContent = "Loading…";
        preview.append(pre);
        const wanted = pickedPath;
        fetch(url)
          .then((res) => res.text())
          .then((text) => {
            if (pickedPath !== wanted) return;
            pre.textContent =
              text.length > 200000
                ? `${text.slice(0, 200000)}\n… (truncated)`
                : text;
          })
          .catch(() => {
            if (pickedPath === wanted) {
              pre.textContent = "Could not load the preview.";
            }
          });
      } else {
        const hint = document.createElement("div");
        hint.className = "sh-preview-hint";
        hint.textContent =
          `No preview for .${ext} files — use Open or Download.`;
        preview.append(hint);
      }
    };

    const pick = (path, showRename = false) => {
      pickedPath = path;
      picked.textContent = path;
      newPathBox.value = path;
      renameShown = showRename;
      syncRename();
      renderPreview();
      render();
      if (showRename) newPathBox.focus();
    };

    // Open/Download on every file row (Marvin, 2026-12-15:
    // search found the file but offered no way to open it).
    // data-remote on both: fava's router intercepts same-host
    // anchor clicks and would render the file bytes as a page
    // instead of opening/downloading them (Nest, 2026-12-13).
    const fileAction = (path, text, download) => {
      const a = document.createElement("a");
      a.href = fileUrl(path, download);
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
      const renameRowBtn = document.createElement("button");
      renameRowBtn.type = "button";
      renameRowBtn.className = "sh-row-act sh-row-rename";
      renameRowBtn.textContent = "Rename";
      renameRowBtn.addEventListener("click", () => pick(path, true));
      acts.append(
        fileAction(path, "Open", false),
        fileAction(path, "Download", true),
        renameRowBtn,
      );
      row.append(name, acts);
      return row;
    };

    const renderCrumbs = () => {
      crumbs.replaceChildren();
      if (search.value.trim() || mode !== "browse") return;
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

    // Payee folders of this book: f/<book>/<Payee>/... The
    // two-digit year folders (f/mb/26, the documents root)
    // are not payees. Files directly under f/<book>/, if
    // any ever appear, group under "(book root)".
    const payeeCounts = () => {
      const prefix = `f/${book}/`;
      const counts = new Map();
      for (const p of files) {
        if (!p.startsWith(prefix)) continue;
        const rest = p.slice(prefix.length);
        const slash = rest.indexOf("/");
        if (slash === -1) {
          counts.set("(book root)", (counts.get("(book root)") ?? 0) + 1);
          continue;
        }
        const name = rest.slice(0, slash);
        if (/^\d{2}$/.test(name)) continue;
        counts.set(name, (counts.get(name) ?? 0) + 1);
      }
      return counts;
    };

    const letterOf = (name) =>
      /^[a-z]/i.test(name) ? name[0].toUpperCase() : "#";

    // filterWords: null for the plain list, else the payee
    // filter's words. Grouped plain list: letter folders,
    // or one letter's payees when navigated in. Grouped
    // filter: matches under letter headings. Ungrouped:
    // the raw payee list either way.
    const payeeRow = (name, counts, indented) => {
      const row = document.createElement("a");
      row.href = "#";
      row.className =
        "sh-row sh-folder" + (indented ? " sh-payee-row" : "");
      const n = counts.get(name);
      row.append(
        document.createTextNode(`${name} `),
        Object.assign(document.createElement("span"), {
          className: "sh-row-meta",
          textContent: `(${n} file${n === 1 ? "" : "s"})`,
        }),
      );
      row.addEventListener("click", (event) => {
        event.preventDefault();
        payee = name;
        letter = letterOf(name);
        year = null;
        mode = "payees";
        search.value = "";
        searchKind = "file";
        cap = PAGE;
        syncMode();
        syncSearchKind();
        render();
      });
      return row;
    };

    const groupHead = (text) => {
      const head = document.createElement("div");
      head.className = "sh-row sh-group-head";
      head.textContent = text;
      return head;
    };

    const renderPayees = (filterWords = null) => {
      if (payee !== null && !filterWords) {
        renderPayeeDocs();
        return;
      }
      const counts = payeeCounts();
      let names = [...counts.keys()].sort((a, b) =>
        a.localeCompare(b, undefined, { sensitivity: "base" }),
      );
      if (filterWords) {
        names = names.filter((name) =>
          filterWords.every((w) => name.toLowerCase().includes(w)),
        );
      } else if (groupBox.checked && letter !== null) {
        names = names.filter((name) => letterOf(name) === letter);
      }
      moreBtn.hidden = true;
      if (!names.length) {
        count.textContent = filterWords
          ? "No payees match the filter."
          : `No payee folders under f/${book}/.`;
        if (!filterWords && groupBox.checked && letter !== null) {
          results.append(backRow("← All payees", goLetters));
        }
        return;
      }
      if (!groupBox.checked) {
        count.textContent = filterWords
          ? `${names.length} payee${names.length === 1 ? "" : "s"} ` +
            `match the filter in f/${book}/.`
          : `${names.length} payee${names.length === 1 ? "" : "s"} ` +
            `in f/${book}/.`;
        for (const name of names) {
          results.append(payeeRow(name, counts, false));
        }
        return;
      }
      const groups = new Map(); // letter -> [payee names]
      for (const name of names) {
        const l = letterOf(name);
        if (!groups.has(l)) groups.set(l, []);
        groups.get(l).push(name);
      }
      if (filterWords) {
        count.textContent =
          `${names.length} payee${names.length === 1 ? "" : "s"} ` +
          `match the filter in f/${book}/.`;
        for (const [l, groupNames] of groups) {
          results.append(groupHead(`${l}/`));
          for (const name of groupNames) {
            results.append(payeeRow(name, counts, true));
          }
        }
        return;
      }
      if (letter !== null) {
        count.textContent =
          `${names.length} payee${names.length === 1 ? "" : "s"} ` +
          `under ${letter} in f/${book}/.`;
        results.append(backRow("← All payees", goLetters));
        for (const name of names) {
          results.append(payeeRow(name, counts, false));
        }
        return;
      }
      count.textContent =
        `${names.length} payee${names.length === 1 ? "" : "s"} ` +
        `in f/${book}/ — open a letter, or filter above.`;
      for (const [l, groupNames] of groups) {
        const fileTotal = groupNames.reduce(
          (sum, name) => sum + counts.get(name),
          0,
        );
        const row = document.createElement("a");
        row.href = "#";
        row.className = "sh-row sh-folder sh-letter";
        row.id = `sh-letter-${l}`;
        row.append(
          document.createTextNode(`${l}/ `),
          Object.assign(document.createElement("span"), {
            className: "sh-row-meta",
            textContent:
              `(${groupNames.length} payee` +
              `${groupNames.length === 1 ? "" : "s"}, ` +
              `${fileTotal} file${fileTotal === 1 ? "" : "s"})`,
          }),
        );
        row.addEventListener("click", (event) => {
          event.preventDefault();
          letter = l;
          search.value = "";
          searchKind = "payee";
          cap = PAGE;
          syncSearchKind();
          render();
        });
        results.append(row);
      }
    };

    const payeePrefix = () =>
      payee === "(book root)" ? `f/${book}/` : `f/${book}/${payee}/`;

    const payeeDocs = () => {
      const prefix = payeePrefix();
      return files
        .filter((p) => {
          if (!p.startsWith(prefix)) return false;
          if (payee !== "(book root)") return true;
          return !p.slice(prefix.length).includes("/");
        })
        .sort((a, b) => a.localeCompare(b));
    };

    // Year folder of a file, from the filename's leading
    // date (YYYY-...); anything else is "No date".
    const yearOf = (path) => {
      const name = path.split("/").pop() ?? "";
      const m = /^(\d{4})[-_]/.exec(name);
      return m ? m[1] : "No date";
    };

    const backRow = (label, go) => {
      const back = document.createElement("a");
      back.href = "#";
      back.className = "sh-row sh-folder";
      back.textContent = label;
      back.addEventListener("click", (event) => {
        event.preventDefault();
        go();
      });
      return back;
    };

    const goLetters = () => {
      letter = null;
      payee = null;
      year = null;
      search.value = "";
      searchKind = "payee";
      cap = PAGE;
      syncSearchKind();
      render();
    };

    // Back from a payee: to its letter's payees when
    // grouped, else to the raw payee list.
    const goAllPayees = () => {
      payee = null;
      year = null;
      search.value = "";
      searchKind = "payee";
      cap = PAGE;
      syncSearchKind();
      render();
    };

    const payeeBackRow = () =>
      groupBox.checked && letter !== null
        ? backRow(`← ${letter}`, goAllPayees)
        : backRow("← All payees", goAllPayees);

    const goPayeeYears = () => {
      year = null;
      search.value = "";
      searchKind = "file";
      cap = PAGE;
      syncSearchKind();
      render();
    };

    // Inside a payee: dynamic year folders, newest year
    // first, "No date" last (Marvin, 2026-12-28).
    const renderPayeeDocs = () => {
      const docs = payeeDocs();
      const prefix = payeePrefix();
      if (!groupBox.checked) {
        count.textContent =
          `${docs.length} file${docs.length === 1 ? "" : "s"} ` +
          `for ${payee}` +
          (docs.length > cap ? ` (showing first ${cap})` : "");
        results.append(payeeBackRow());
        for (const p of docs.slice(0, cap)) {
          results.append(fileRow(p, p.slice(prefix.length)));
        }
        moreBtn.hidden = docs.length <= cap;
        return;
      }
      if (year === null) {
        const years = new Map(); // year -> file count
        for (const p of docs) {
          const y = yearOf(p);
          years.set(y, (years.get(y) ?? 0) + 1);
        }
        const yearNames = [...years.keys()].sort((a, b) => {
          if (a === "No date") return 1;
          if (b === "No date") return -1;
          return b.localeCompare(a);
        });
        count.textContent =
          `${docs.length} file${docs.length === 1 ? "" : "s"} ` +
          `for ${payee} in ${yearNames.length} year` +
          `${yearNames.length === 1 ? "" : "s"} — open a year, ` +
          `or filter above.`;
        results.append(payeeBackRow());
        for (const y of yearNames) {
          const row = document.createElement("a");
          row.href = "#";
          row.className = "sh-row sh-folder sh-year";
          const n = years.get(y);
          row.append(
            document.createTextNode(`${y}/ `),
            Object.assign(document.createElement("span"), {
              className: "sh-row-meta",
              textContent: `(${n} file${n === 1 ? "" : "s"})`,
            }),
          );
          row.addEventListener("click", (event) => {
            event.preventDefault();
            year = y;
            search.value = "";
            searchKind = "file";
            cap = PAGE;
            syncSearchKind();
            render();
          });
          results.append(row);
        }
        moreBtn.hidden = true;
        return;
      }
      const inYear = docs.filter((p) => yearOf(p) === year);
      count.textContent =
        `${inYear.length} file${inYear.length === 1 ? "" : "s"} ` +
        `for ${payee} in ${year}` +
        (inYear.length > cap ? ` (showing first ${cap})` : "");
      results.append(backRow(`← ${payee}`, goPayeeYears));
      for (const p of inYear.slice(0, cap)) {
        results.append(fileRow(p, p.slice(prefix.length)));
      }
      moreBtn.hidden = inYear.length <= cap;
    };

    // File filter: files by name (basename words) within
    // the current scope -- the selected year, else the
    // selected payee, else this book's payee files, or in
    // browse mode the current folder. Default inside a
    // payee/year (Marvin, 2026-12-28).
    const renderFileFilter = (words) => {
      let scoped; // [{path, label}]
      let scopeText;
      if (mode === "browse") {
        const prefix = folder ? `${folder}/` : "";
        scoped = files
          .filter((p) => p.startsWith(prefix))
          .map((p) => ({ path: p, label: p.slice(prefix.length) || p }));
        scopeText = folder ? `in ${folder}` : "in the repository";
      } else if (payee !== null) {
        const prefix = payeePrefix();
        scoped = payeeDocs()
          .filter((p) => year === null || yearOf(p) === year)
          .map((p) => ({ path: p, label: p.slice(prefix.length) }));
        scopeText =
          year === null ? `for ${payee}` : `for ${payee} in ${year}`;
      } else {
        const prefix = `f/${book}/`;
        scoped = files
          .filter((p) => {
            if (!p.startsWith(prefix)) return false;
            const rest = p.slice(prefix.length);
            const slash = rest.indexOf("/");
            return slash !== -1 && !/^\d{2}$/.test(rest.slice(0, slash));
          })
          .map((p) => ({ path: p, label: p.slice(prefix.length) }));
        scopeText = `in f/${book}/`;
      }
      const matches = scoped
        .filter(({ path }) => {
          const name = (path.split("/").pop() ?? "").toLowerCase();
          return words.every((w) => name.includes(w));
        })
        .sort((a, b) => a.label.localeCompare(b.label));
      count.textContent = matches.length
        ? `${matches.length} file${matches.length === 1 ? "" : "s"} ` +
          `match the filter ${scopeText}` +
          (matches.length > cap ? ` (showing first ${cap})` : "")
        : `No files match the filter ${scopeText}.`;
      if (mode === "payees" && payee !== null) {
        results.append(
          year === null
            ? payeeBackRow()
            : backRow(`← ${payee}`, goPayeeYears),
        );
      }
      const shown = matches.slice(0, cap);
      if (
        groupBox.checked &&
        mode === "payees" &&
        payee !== null &&
        year === null
      ) {
        // Matches span the payee's years: year headings
        // over them, newest first, "No date" last.
        const byYear = new Map();
        for (const m of shown) {
          const y = yearOf(m.path);
          if (!byYear.has(y)) byYear.set(y, []);
          byYear.get(y).push(m);
        }
        const yearNames = [...byYear.keys()].sort((a, b) => {
          if (a === "No date") return 1;
          if (b === "No date") return -1;
          return b.localeCompare(a);
        });
        for (const y of yearNames) {
          results.append(groupHead(`${y}/`));
          for (const { path, label } of byYear.get(y)) {
            results.append(fileRow(path, label));
          }
        }
      } else {
        for (const { path, label } of shown) {
          results.append(fileRow(path, label));
        }
      }
      moreBtn.hidden = matches.length <= cap;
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
      if (raw && searchKind === "path" && regexBox.checked) {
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
      if (raw && searchKind === "payee") {
        renderPayees(raw.toLowerCase().split(/\s+/));
      } else if (raw && searchKind === "file") {
        renderFileFilter(raw.toLowerCase().split(/\s+/));
      } else if (raw) {
        renderSearch(regex ? raw : raw.toLowerCase(), regex);
      } else if (mode === "payees") {
        renderPayees();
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
    groupBox.addEventListener("change", () => {
      // Unchecking drops the grouping layer in view:
      // letter -> raw payees, year -> the payee's raw
      // files. Rechecking regroups at the current level.
      if (!groupBox.checked) {
        letter = null;
        year = null;
      } else if (payee !== null) {
        letter = letterOf(payee);
      }
      cap = PAGE;
      render();
    });
    const syncSearchKind = () => {
      const kinds = [
        [searchPayeeBtn, "payee"],
        [searchFileBtn, "file"],
        [searchPathBtn, "path"],
      ];
      for (const [btn, kind] of kinds) {
        btn.classList.toggle("sh-mode-on", searchKind === kind);
        btn.setAttribute(
          "aria-pressed",
          searchKind === kind ? "true" : "false",
        );
      }
      if (regexLabel instanceof HTMLElement) {
        regexLabel.hidden = searchKind !== "path";
      }
      search.placeholder =
        searchKind === "payee"
          ? "Filter payees by name"
          : searchKind === "file"
            ? payee !== null && year !== null
              ? `Filter ${payee} ${year} files by name`
              : payee !== null
                ? `Filter ${payee} files by name`
                : "Filter files by name"
            : regexBox.checked
              ? "Search files by regex"
              : "Search files by name or path";
    };
    const pickSearchKind = (kind) => () => {
      searchKind = kind;
      cap = PAGE;
      syncSearchKind();
      render();
      search.focus();
    };
    searchPayeeBtn.addEventListener("click", pickSearchKind("payee"));
    searchFileBtn.addEventListener("click", pickSearchKind("file"));
    searchPathBtn.addEventListener("click", pickSearchKind("path"));
    regexBox.addEventListener("change", () => {
      cap = PAGE;
      syncSearchKind();
      render();
      search.focus();
    });
    const syncMode = () => {
      modePayeesBtn.classList.toggle("sh-mode-on", mode === "payees");
      modeBrowseBtn.classList.toggle("sh-mode-on", mode === "browse");
      modePayeesBtn.setAttribute(
        "aria-pressed",
        mode === "payees" ? "true" : "false",
      );
      modeBrowseBtn.setAttribute(
        "aria-pressed",
        mode === "browse" ? "true" : "false",
      );
    };
    modePayeesBtn.addEventListener("click", () => {
      mode = "payees";
      cap = PAGE;
      syncMode();
      render();
    });
    modeBrowseBtn.addEventListener("click", () => {
      mode = "browse";
      folder = "";
      cap = PAGE;
      syncMode();
      render();
    });
    moreBtn.addEventListener("click", () => {
      cap += PAGE;
      render();
    });
    newPathBox.addEventListener("input", syncRename);
    cancelRenameBtn.addEventListener("click", () => {
      renameShown = false;
      newPathBox.value = pickedPath;
      syncRename();
    });
    clearBtn.addEventListener("click", () => {
      renameShown = false;
      pickedPath = "";
      picked.textContent = "No file picked yet.";
      newPathBox.value = "";
      syncRename();
      renderPreview();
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
          renameShown = false;
          pickedPath = "";
          picked.textContent = "No file picked yet.";
          newPathBox.value = "";
          syncRename();
          renderPreview();
          loadFiles();
        })
        .catch(() => {
          say("Rename failed.", true);
          syncRename();
        });
    });

    syncRename();
    syncMode();
    syncSearchKind();
    renderPreview();
    loadFiles();
  },
};
