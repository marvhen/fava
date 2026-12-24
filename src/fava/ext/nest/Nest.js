// @ts-check

/** @type import("../../../../frontend/src/extensions").ExtensionModule */
export default {
  onExtensionPageLoad(ctx) {
    const initNest = () => {
    // Raw file URLs carry no worktree token: the picker always
    // operates on the clone fava displays.
    const wtq = "";

    const status = document.getElementById("bp-status");
    const say = (text, isError) => {
      if (!status) return;
      status.textContent = text;
      status.className = isError ? "bp-error" : "";
    };
    // A result worth reading after the reload an operation
    // ends with (commit all lists what it committed) rides
    // sessionStorage across it, shown once here.
    try {
      const flash = sessionStorage.getItem("bp-flash");
      if (flash) {
        sessionStorage.removeItem("bp-flash");
        say(flash);
      }
    } catch {
      // No storage: nothing to restore.
    }

    // Busy indicator (Marvin, 2026-12-23): every button or
    // link that triggers an operation/reload shows a spinner
    // and locks itself while the work runs, restored on
    // completion or error; a second tap while busy is ignored
    // (busy() returns null and the caller stands down).
    const busy = (el) => {
      const target =
        el instanceof HTMLElement
          ? el
          : document.activeElement instanceof HTMLElement &&
              (document.activeElement instanceof HTMLButtonElement ||
                document.activeElement instanceof HTMLAnchorElement)
            ? document.activeElement
            : null;
      if (!target || target.dataset.bpBusy) return null;
      target.dataset.bpBusy = "1";
      target.classList.add("bp-busy");
      target.setAttribute("aria-busy", "true");
      if (target instanceof HTMLButtonElement) {
        target.disabled = true;
      }
      const spinner = document.createElement("span");
      spinner.className = "bp-busy-spinner";
      spinner.setAttribute("aria-hidden", "true");
      target.append(spinner);
      return () => {
        delete target.dataset.bpBusy;
        target.classList.remove("bp-busy");
        target.removeAttribute("aria-busy");
        if (target instanceof HTMLButtonElement) {
          target.disabled = false;
        }
        spinner.remove();
      };
    };
    // Spin the header logo the way fava itself does for slow
    // work (its is_loading store is internal to the router, so
    // mirror the HeaderIcon styling on the logo element
    // directly). Shared by every slow operation on this page --
    // switch/create, soft reset, moving a commit -- so the
    // working signal is always the same.
    const logo =
      document.querySelector("header > svg") ??
      document.querySelector("header svg");
    if (!document.getElementById("bp-spin-style")) {
      const spinStyle = document.createElement("style");
      spinStyle.id = "bp-spin-style";
      spinStyle.textContent = `
      @keyframes bp-spinner { to { transform: rotate(360deg); } }
      .bp-loading { padding: 0; border-top: 2px solid var(--header-color, #888); border-radius: 50%; animation: bp-spinner 1s linear infinite; }
      .bp-loading path { opacity: 0; }
      .bp-busy { opacity: 0.65; pointer-events: none; }
      .bp-busy-spinner { display: inline-block; width: 0.8em; height: 0.8em; margin-left: 0.45em; vertical-align: -0.1em; border: 2px solid currentColor; border-top-color: transparent; border-radius: 50%; animation: bp-spinner 0.8s linear infinite; }
    `;
      document.head.appendChild(spinStyle);
    }
    const spinStart = () => {
      if (logo) logo.classList.add("bp-loading");
    };
    const spinStop = () => {
      if (logo) logo.classList.remove("bp-loading");
    };
    // Init runs on page load and after every async refresh
    // swap -- both idle moments. Clear any stale spin left
    // on the header (which the async refresh preserves):
    // before async refresh, the full reload that ended an
    // operation cleared it, so success paths never called
    // spinStop and the logo spun forever (Marvin,
    // 2026-12-23).
    spinStop();

    // Async refresh (Marvin, 2026-12-23): operations used to
    // end in a full page reload. Instead fetch the page,
    // swap only the Nest root (#bp-root) for the fresh
    // server render, and re-wire it -- the fava chrome, the
    // header, and the scroll position stay put. Landing
    // rules ride the URL exactly as before (?stash= set
    // before the refresh, solo layout applied by init).
    // Section expansion, expanded check parents, and scroll
    // are restored where they still apply. If the fetch or
    // parse fails, fall back to the old full reload -- the
    // operation already succeeded server-side, so the page
    // must show its result either way.
    const refreshNest = (flashText, opts = {}) => {
      const root = document.getElementById("bp-root");
      const fullReload = () => {
        if (flashText) {
          try {
            sessionStorage.setItem("bp-flash", flashText);
          } catch {
            // No storage: the reload still shows the change.
          }
        }
        window.location.reload();
      };
      if (!root || !window.fetch || !window.DOMParser) {
        spinStop();
        fullReload();
        return Promise.resolve(false);
      }
      const scrollY = window.scrollY;
      const reopenCommits =
        (() => {
          try {
            return sessionStorage.getItem("bp-reopen") === "commits";
          } catch {
            return false;
          }
        })();
      const sectionState = [
        "bp-commits",
        "bp-staged-list",
        "bp-changes-list",
        "bp-stashes",
      ].map((id) => [id, document.getElementById(id)?.hidden]);
      const openChecks = new Set(
        [...document.querySelectorAll(".bp-stash")].flatMap(
          (card) =>
            [...card.querySelectorAll(".bp-check-node")]
              .filter((node) => {
                const box = node.querySelector(
                  ":scope > .bp-check-children",
                );
                return box && !box.hidden;
              })
              .map(
                (node) =>
                  `${card.dataset.name}\0${node.dataset.checkId}`,
              ),
        ),
      );
      return fetch(window.location.href)
        .then((res) => {
          if (!res.ok) throw new Error("refresh failed");
          return res.text();
        })
        .then((html) => {
          const parsed = new DOMParser().parseFromString(
            html,
            "text/html",
          );
          const fresh = parsed.getElementById("bp-root");
          if (!fresh) throw new Error("no Nest root");
          root.replaceWith(document.importNode(fresh, true));
          initNest();
          const solo = new URLSearchParams(
            window.location.search,
          ).has("stash");
          if (!solo) {
            for (const [id, hidden] of sectionState) {
              const el = document.getElementById(id);
              if (el && hidden !== undefined) el.hidden = hidden;
            }
          }
          for (const card of document.querySelectorAll(
            ".bp-stash",
          )) {
            for (const node of card.querySelectorAll(
              ".bp-check-node",
            )) {
              if (
                !openChecks.has(
                  `${card.dataset.name}\0${node.dataset.checkId}`,
                )
              ) {
                continue;
              }
              const box = node.querySelector(
                ":scope > .bp-check-children",
              );
              const toggle = node.querySelector(
                ":scope > .bp-check-row > .bp-check-toggle",
              );
              if (box) box.hidden = false;
              if (toggle) {
                toggle.setAttribute("aria-expanded", "true");
                const chevron = toggle.querySelector(
                  ".bp-check-chevron",
                );
                if (chevron) chevron.textContent = "▾";
              }
            }
          }
          if (opts.scrollTop) {
            window.scrollTo(0, 0);
          } else if (!reopenCommits) {
            window.scrollTo(0, scrollY);
          }
          if (flashText) {
            const freshStatus =
              document.getElementById("bp-status");
            if (freshStatus) {
              freshStatus.textContent = flashText;
              freshStatus.className = "";
            }
          }
          // The fava header's branch label lives outside
          // Nest; it refreshes on window focus.
          window.dispatchEvent(new Event("focus"));
          spinStop();
          return true;
        })
        .catch(() => {
          spinStop();
          fullReload();
          return false;
        });
    };

    const select = document.getElementById("bp-branch-select");
    const switchBtn = document.getElementById("bp-switch");
    const pushBtn = document.getElementById("bp-push");
    const deleteBtn = document.getElementById("bp-delete");
    if (
      select instanceof HTMLSelectElement &&
      switchBtn instanceof HTMLButtonElement &&
      pushBtn instanceof HTMLButtonElement &&
      deleteBtn instanceof HTMLButtonElement
    ) {
      // The option the server pre-selected is the checked-out branch.
      const currentBranch = select.value;
      const sync = () => {
        switchBtn.disabled = select.value === currentBranch;
        // Push acts on the checked-out branch -- main
        // included, which pushes directly with no PR
        // (Marvin, 2026-11-30).
        pushBtn.hidden = !(select.value === currentBranch);
        // The server marks options for branches that carry no
        // changes (tree identical to main's); only those may be
        // deleted, so only they show the Delete button.
        const opt = select.selectedOptions[0];
        deleteBtn.hidden = !(opt && opt.dataset.deletable);
      };

      // While a switch or create runs: spin the header logo
      // (see spinStart above), hide the changes list at once --
      // it still describes the branch being left -- and lock the
      // controls. On failure everything is restored; on success
      // the page reloads onto the new branch.
      const changesBox = document.getElementById("bp-changes");
      let restoreBranchBusy = null;
      const beginOp = (btn) => {
        restoreBranchBusy = busy(btn);
        if (changesBox) changesBox.hidden = true;
        select.disabled = true;
        switchBtn.disabled = true;
        pushBtn.disabled = true;
        deleteBtn.disabled = true;
        spinStart();
      };
      const endOp = () => {
        restoreBranchBusy?.();
        restoreBranchBusy = null;
        if (changesBox) changesBox.hidden = false;
        select.disabled = false;
        pushBtn.disabled = false;
        deleteBtn.disabled = false;
        spinStop();
        sync();
      };

      select.addEventListener("change", sync);
      sync();
      switchBtn.addEventListener("click", () => {
        // The dropdown's last item is not a branch: it creates one
        // (named b<highest b number + 1>, local only -- no push,
        // no PR until the branch is pushed) and switches to it.
        if (select.value === "__create_new_branch__") {
          beginOp(switchBtn);
          say("Creating the next branch…");
          ctx.api
            .post("create", {})
            .then((res) => {
              if (res.ok) {
                refreshNest();
              } else {
                say(res.error ?? "Create failed.", true);
                endOp();
              }
            })
            .catch(() => {
              say("Create failed.", true);
              endOp();
            });
          return;
        }
        const branch = select.value;
        beginOp(switchBtn);
        say(`Switching to ${branch}…`);
        ctx.api
          .post("switch", { branch })
          .then((res) => {
            if (res.ok) {
              refreshNest();
            } else {
              say(res.error ?? "Switch failed.", true);
              endOp();
            }
          })
          .catch(() => {
            say("Switch failed.", true);
            endOp();
          });
      });
      pushBtn.addEventListener("click", () => {
        // Push the checked-out branch and open its PR if it has
        // none. Nothing else on the page changes, so no reload.
        beginOp(pushBtn);
        say(`Pushing ${currentBranch}…`);
        ctx.api
          .post("push", {})
          .then((res) => {
            if (res.ok) {
              let msg = res.pr_number
                ? `Pushed ${currentBranch} — PR #${res.pr_number} is open.`
                : `Pushed ${currentBranch}.`;
              if (res.uncommitted) {
                msg += " Uncommitted changes were not pushed.";
              }
              say(msg);
            } else {
              say(res.error ?? "Push failed.", true);
            }
            endOp();
          })
          .catch(() => {
            say("Push failed.", true);
            endOp();
          });
      });
      deleteBtn.addEventListener("click", () => {
        const branch = select.value;
        if (
          !window.confirm(
            `Delete branch ${branch}? If it exists on the remote, it is deleted there too.`,
          )
        ) {
          return;
        }
        beginOp(deleteBtn);
        say(`Deleting ${branch}…`);
        ctx.api
          .post("delete", { branch })
          .then((res) => {
            if (res.ok) {
              refreshNest();
            } else {
              say(res.error ?? "Delete failed.", true);
              endOp();
            }
          })
          .catch(() => {
            say("Delete failed.", true);
            endOp();
          });
      });
      // Commits: the section is rendered by the server under an
      // "N Commits on <branch>" heading that is always visible;
      // tapping the heading expands or collapses the list. Each
      // file in a commit is a link that opens the diff that
      // commit made to that file, rendered with line numbers
      // like the change cards' diffs (without editor links --
      // the numbers are the file's at that commit, not at the
      // working tree the editor would open).
      const commitsHead = document.getElementById("bp-commits-head");
      const commitsPanel = document.getElementById("bp-commits");
      if (commitsHead && commitsPanel instanceof HTMLElement) {
        commitsHead.addEventListener("click", () => {
          commitsPanel.hidden = !commitsPanel.hidden;
        });
        const renderCommitDiff = (pre, diff) => {
          pre.replaceChildren();
          const addRow = (number, cls, text) => {
            const row = document.createElement("span");
            row.className = "bp-row";
            const gutter = document.createElement("span");
            gutter.className = "bp-lno";
            if (number !== null) gutter.textContent = String(number);
            const code = document.createElement("span");
            code.className = cls ? `bp-code ${cls}` : "bp-code";
            code.textContent = text;
            row.append(gutter, code);
            pre.appendChild(row);
          };
          let newLine = 0;
          (diff || "(no diff)").split("\n").forEach((line, idx, all) => {
            if (line === "" && idx === all.length - 1) return;
            if (line.startsWith("@@")) {
              const m = /\+(\d+)/.exec(line);
              if (m) newLine = parseInt(m[1], 10);
              addRow(null, "bp-hdr", line);
            } else if (line.startsWith("+") && !line.startsWith("+++")) {
              addRow(newLine, "bp-add", line);
              newLine += 1;
            } else if (line.startsWith("-") && !line.startsWith("---")) {
              addRow(null, "bp-del", line);
            } else if (line.startsWith(" ")) {
              addRow(newLine, "", line);
              newLine += 1;
            } else {
              addRow(null, "bp-hdr", line);
            }
          });
        };
        // A bean file's stash preview: the same rows as a
        // commit diff, plus the entry markers -- each changed
        // entry gets an edit button (the Part-by-Part Editor,
        // saving back into the stash) and an undo button that
        // reverses just that entry inside the stash.
        const renderStashBeanDiff = (
          pre,
          diff,
          stashHash,
          path,
          entries,
        ) => {
          pre.replaceChildren();
          const stashPost = (endpoint, body, busyText, el) => {
            const restoreBusy = busy(el);
            if (!restoreBusy) return;
            say(busyText);
            ctx.api
              .post(endpoint, body)
              .then((res) => {
                if (res.ok) {
                  refreshNest();
                } else {
                  restoreBusy();
                  say(res.error ?? "Operation failed.", true);
                }
              })
              .catch(() => {
                restoreBusy();
                say("Operation failed.", true);
              });
          };
          const addRow = (number, cls, text) => {
            const row = document.createElement("span");
            row.className = "bp-row";
            const gutter = document.createElement("span");
            gutter.className = "bp-lno";
            if (number !== null) gutter.textContent = String(number);
            const code = document.createElement("span");
            code.className = cls ? `bp-code ${cls}` : "bp-code";
            code.textContent = text;
            row.append(gutter, code);
            pre.appendChild(row);
          };
          const addEntryRow = (marker) => {
            const row = document.createElement("span");
            row.className = "bp-row";
            const gutter = document.createElement("span");
            gutter.className = "bp-lno";
            const code = document.createElement("span");
            code.className = "bp-code";
            if (
              marker.change !== "removed" &&
              (marker.kind === "transaction" || marker.kind === "open")
            ) {
              const editBtn = document.createElement("button");
              editBtn.type = "button";
              editBtn.className = "bp-doc-op";
              editBtn.textContent = "edit";
              editBtn.addEventListener("click", (event) => {
                event.preventDefault();
                event.stopPropagation();
                say("Loading the entry…");
                ctx.api
                  .post("stash-entry-get", {
                    hash: stashHash,
                    path,
                    entry_id: marker.id,
                  })
                  .then((res2) => {
                    if (!res2.ok) {
                      say(
                        res2.error ?? "Could not load the entry.",
                        true,
                      );
                      return;
                    }
                    say("");
                    const seedItems = (res2.docs ?? []).map(
                      (d) => d.path ?? d.value,
                    );
                    loadPartEditor(
                      seedItems,
                      `Editing the entry from ${path} inside the stash, lines ${res2.start_line}–${res2.end_line}. Saving overwrites those lines in the stash.`,
                      (payload) => {
                        if (res2.kind === "open") {
                          stashPost(
                            "stash-open-edit",
                            {
                              hash: stashHash,
                              path,
                              entry_id: marker.id,
                              start_line: res2.start_line,
                              end_line: res2.end_line,
                              original_block: res2.original_block,
                              date: payload.date,
                              account: payload.open_account,
                              currency: payload.open_currency,
                              docs: payload.docs ?? [],
                            },
                            "Saving the entry…",
                          );
                          return;
                        }
                        stashPost(
                          "stash-entry-edit",
                          {
                            hash: stashHash,
                            path,
                            entry_id: marker.id,
                            start_line: res2.start_line,
                            end_line: res2.end_line,
                            original_block: res2.original_block,
                            date: payload.date,
                            payee: payload.payee,
                            narrative: payload.narrative,
                            amount: payload.amount,
                            from_account: payload.from_account,
                            to_account: payload.to_account,
                            docs: payload.docs ?? [],
                            postings: payload.postings ?? null,
                            plaid_lines: payload.plaid_lines ?? "",
                          },
                          "Saving the entry…",
                        );
                      },
                      res2,
                      stashHash,
                      pre,
                    );
                  })
                  .catch(() => {
                    say("Could not load the entry.", true);
                  });
              });
              code.append(editBtn, document.createTextNode(" "));
            }
            if (
              marker.change === "added" &&
              marker.kind === "transaction" &&
              !marker.at_bottom
            ) {
              // An added transaction that is not the file's
              // last entry can be moved to the bottom, where
              // new entries belong (Marvin, 2026-12-01).
              const moveBtn = document.createElement("button");
              moveBtn.type = "button";
              moveBtn.className = "bp-doc-op";
              moveBtn.textContent = "move to bottom";
              moveBtn.addEventListener("click", (event) => {
                event.preventDefault();
                event.stopPropagation();
                stashPost(
                  "stash-entry-move-bottom",
                  { hash: stashHash, path, entry_id: marker.id },
                  "Moving the entry to the bottom…",
                  moveBtn,
                );
              });
              code.append(moveBtn, document.createTextNode(" "));
            }
            const undoBtn = document.createElement("button");
            undoBtn.type = "button";
            undoBtn.className = "bp-doc-op";
            undoBtn.textContent = "undo";
            undoBtn.addEventListener("click", (event) => {
              event.preventDefault();
              event.stopPropagation();
              if (
                window.confirm(
                  "Undo this entry's change inside the stash? Only this entry is reversed.",
                )
              ) {
                stashPost(
                  "stash-entry-undo",
                  { hash: stashHash, path, entry_id: marker.id },
                  "Undoing the entry…",
                  undoBtn,
                );
              }
            });
            code.append(undoBtn);
            row.append(gutter, code);
            pre.appendChild(row);
          };
          // Every touched entry in full, above the diff
          // (Marvin, 2026-12-18): the diff alone shows only
          // changed lines, so an edited entry looked like a
          // single posting. Added lines green, removed red,
          // the rest of the entry plain -- the whole entry
          // reads top to bottom, then the diff below it.
          if (entries?.length) {
            addRow(
              null,
              "bp-hdr bp-full-entry-head",
              entries.length === 1 ? "Full entry" : "Full entries",
            );
            for (const entry of entries) {
              addRow(
                null,
                "bp-hdr bp-full-entry-label",
                `${entry.change} ${entry.kind}` +
                  (entry.summary ? ` — ${entry.summary}` : ""),
              );
              for (const line of entry.lines ?? []) {
                const sign =
                  line.status === "add"
                    ? "+ "
                    : line.status === "del"
                      ? "- "
                      : "  ";
                addRow(
                  line.number ?? null,
                  line.status === "add"
                    ? "bp-add"
                    : line.status === "del"
                      ? "bp-del"
                      : "",
                  sign + line.text,
                );
              }
            }
            addRow(null, "bp-hdr bp-full-entry-head", "Diff");
          }
          let newLine = 0;
          (diff || "(no diff)").split("\n").forEach((line, idx, all) => {
            if (line === "" && idx === all.length - 1) return;
            if (line.startsWith("\x01ENTRY\t")) {
              let marker = null;
              try {
                marker = JSON.parse(line.slice(7));
              } catch {
                marker = null;
              }
              if (marker) {
                addEntryRow(marker);
                return;
              }
            }
            if (line.startsWith("@@")) {
              const m = /\+(\d+)/.exec(line);
              if (m) newLine = parseInt(m[1], 10);
              addRow(null, "bp-hdr", line);
            } else if (line.startsWith("+") && !line.startsWith("+++")) {
              addRow(newLine, "bp-add", line);
              newLine += 1;
            } else if (line.startsWith("-") && !line.startsWith("---")) {
              addRow(null, "bp-del", line);
            } else if (line.startsWith(" ")) {
              addRow(newLine, "", line);
              newLine += 1;
            } else {
              addRow(null, "bp-hdr", line);
            }
          });
        };
        for (const link of commitsPanel.querySelectorAll(
          ".bp-commit-file",
        )) {
          if (!(link instanceof HTMLAnchorElement)) continue;
          link.addEventListener("click", (event) => {
            event.preventDefault();
            const pre = link.parentElement?.nextElementSibling;
            if (!(pre instanceof HTMLElement)) return;
            if (!pre.hidden) {
              pre.hidden = true;
              return;
            }
            pre.hidden = false;
            if (pre.dataset.loaded) return;
            pre.textContent = "Loading…";
            ctx.api
              .post("commit-diff", {
                hash: link.dataset.hash ?? "",
                path: link.dataset.path ?? "",
              })
              .then((res) => {
                pre.dataset.loaded = "1";
                if (!res.ok) {
                  pre.textContent = res.error ?? "Diff failed.";
                  return;
                }
                if (res.kind === "pdf" || res.kind === "image") {
                  // A document in a commit renders as the
                  // document itself (the version that commit
                  // left), not as git's binary diff.
                  const src =
                    `file?path=${encodeURIComponent(link.dataset.path ?? "")}` +
                    `&commit=${encodeURIComponent(link.dataset.hash ?? "")}` + wtq;
                  pre.replaceChildren();
                  if (res.kind === "pdf") {
                    const embed = document.createElement("embed");
                    embed.className = "bp-media";
                    embed.type = "application/pdf";
                    embed.src = src;
                    pre.appendChild(embed);
                  } else {
                    const img = document.createElement("img");
                    img.className = "bp-media";
                    img.alt = link.dataset.path ?? "";
                    img.src = src;
                    pre.appendChild(img);
                  }
                  return;
                }
                if (res.kind === "other") {
                  const src =
                    `file?path=${encodeURIComponent(link.dataset.path ?? "")}` +
                    `&commit=${encodeURIComponent(link.dataset.hash ?? "")}` +
                    `&download=1` + wtq;
                  pre.replaceChildren();
                  const a = document.createElement("a");
                  a.href = src;
                  // data-remote: fava's router intercepts
                  // same-host anchor clicks and would render
                  // the file bytes as a page instead of
                  // downloading (Marvin, 2026-12-13).
                  a.setAttribute("data-remote", "");
                  a.textContent =
                    "Download the file as this commit left it";
                  pre.appendChild(a);
                  return;
                }
                renderCommitDiff(pre, res.diff);
              })
              .catch(() => {
                pre.textContent = "Diff failed.";
              });
          });
        }
        // Stash preview: tapping a file in a stash entry shows
        // what the stash holds for it -- the text diff for a
        // text file, the document itself for a pdf or image --
        // mirroring the commit files above.
        for (const link of document.querySelectorAll(".bp-stash-file")) {
          if (!(link instanceof HTMLAnchorElement)) continue;
          link.addEventListener("click", (event) => {
            event.preventDefault();
            // A document file's rename/delete buttons live
            // right before its preview (Marvin, 2026-12-11:
            // above the pdf or image, not below it) and
            // follow its visibility: they show only while
            // the file is expanded (Marvin, 2026-11-30).
            // Bean and deleted files have no buttons, so
            // their preview follows the file button directly.
            const after = link.parentElement?.nextElementSibling;
            const fileActs =
              after instanceof HTMLElement &&
              after.classList.contains("bp-stash-file-actions")
                ? after
                : null;
            // The rename/move forms sit between the buttons
            // and the preview (Marvin, 2026-12-18), so scan
            // forward for the preview instead of assuming it
            // is the next sibling -- assuming so rendered the
            // document into the rename form, above the move
            // form.
            let pre = after;
            while (
              pre instanceof HTMLElement &&
              !pre.classList.contains("bp-commit-diff") &&
              !pre.classList.contains("bp-commit-files")
            ) {
              pre = pre.nextElementSibling;
            }
            if (
              pre instanceof HTMLElement &&
              !pre.classList.contains("bp-commit-diff")
            ) {
              pre = null;
            }
            if (!(pre instanceof HTMLElement)) return;
            if (!pre.hidden) {
              pre.hidden = true;
              if (fileActs) fileActs.hidden = true;
              const card = link.closest(".bp-stash");
              for (const f of card?.querySelectorAll(
                ".bp-stash-file-rename-form, .bp-stash-file-move-form",
              ) ?? []) {
                if (
                  f instanceof HTMLElement &&
                  f.dataset.path === (link.dataset.path ?? "")
                ) {
                  f.hidden = true;
                }
              }
              return;
            }
            pre.hidden = false;
            if (fileActs) fileActs.hidden = false;
            if (pre.dataset.loaded) return;
            pre.textContent = "Loading\u2026";
            ctx.api
              .post("stash-diff", {
                hash: link.dataset.hash ?? "",
                path: link.dataset.path ?? "",
              })
              .then((res) => {
                pre.dataset.loaded = "1";
                if (!res.ok) {
                  pre.textContent = res.error ?? "Preview failed.";
                  return;
                }
                if (res.kind === "pdf" || res.kind === "image") {
                  const src =
                    `file?path=${encodeURIComponent(link.dataset.path ?? "")}` +
                    `&stash=${encodeURIComponent(link.dataset.hash ?? "")}` + wtq;
                  pre.replaceChildren();
                  if (res.kind === "pdf") {
                    const embed = document.createElement("embed");
                    embed.className = "bp-media";
                    embed.type = "application/pdf";
                    embed.src = src;
                    pre.appendChild(embed);
                  } else {
                    const img = document.createElement("img");
                    img.className = "bp-media";
                    img.alt = link.dataset.path ?? "";
                    img.src = src;
                    pre.appendChild(img);
                  }
                  return;
                }
                if (res.kind === "other") {
                  const src =
                    `file?path=${encodeURIComponent(link.dataset.path ?? "")}` +
                    `&stash=${encodeURIComponent(link.dataset.hash ?? "")}` +
                    `&download=1` + wtq;
                  pre.replaceChildren();
                  const a = document.createElement("a");
                  a.href = src;
                  a.setAttribute("data-remote", "");
                  a.textContent = "Download the file as this stash left it";
                  pre.appendChild(a);
                  return;
                }
                try {
                  if ((link.dataset.path ?? "").endsWith(".bean")) {
                    renderStashBeanDiff(
                      pre,
                      res.diff,
                      link.dataset.hash ?? "",
                      link.dataset.path ?? "",
                      res.entries ?? [],
                    );
                  } else {
                    renderCommitDiff(pre, res.diff);
                  }
                } catch {
                  // If the row renderer ever trips on a diff,
                  // the raw text is still the preview Marvin
                  // asked for.
                  pre.textContent = res.diff ?? "Preview failed.";
                }
              })
              .catch((err) => {
                pre.textContent = `Preview failed: ${err?.message ?? err}`;
              });
          });
        }
        // Linked documents: a committed file a stash's bean
        // changes reference by doc-n, previewed inline right
        // in the stash (Marvin, 2026-12-12) -- no t/ copy in
        // the stash, no new tab. Preview only: the file is
        // not part of the stash, so no rename/delete/stage.
        for (const link of document.querySelectorAll(".bp-linked-doc")) {
          if (!(link instanceof HTMLAnchorElement)) continue;
          link.addEventListener("click", (event) => {
            event.preventDefault();
            const pre = link.parentElement?.nextElementSibling;
            if (!(pre instanceof HTMLElement)) return;
            if (!pre.hidden) {
              pre.hidden = true;
              return;
            }
            pre.hidden = false;
            if (pre.dataset.loaded) return;
            pre.dataset.loaded = "1";
            const path = link.dataset.path ?? "";
            const src =
              `file?path=${encodeURIComponent(path)}&committed=1` + wtq;
            pre.replaceChildren();
            if (link.dataset.kind === "pdf") {
              const embed = document.createElement("embed");
              embed.className = "bp-media";
              embed.type = "application/pdf";
              embed.src = src;
              pre.appendChild(embed);
            } else if (link.dataset.kind === "image") {
              const img = document.createElement("img");
              img.className = "bp-media";
              img.alt = path;
              img.src = src;
              pre.appendChild(img);
            } else if (link.dataset.kind === "text") {
              pre.textContent = "Loading\u2026";
              fetch(src)
                .then((res) =>
                  res.ok ? res.text() : Promise.reject(res.status),
                )
                .then((text) => {
                  pre.textContent = text;
                })
                .catch(() => {
                  pre.textContent = "Preview failed.";
                });
            } else {
              const a = document.createElement("a");
              a.href = src + "&download=1";
              a.setAttribute("data-remote", "");
              a.textContent = "Download the committed file";
              pre.appendChild(a);
            }
          });
        }
        // Soft reset: un-commit the chosen commit and every
        // commit after it (the ones listed above it), keeping
        // their changes as uncommitted changes.
        const commitCards = [
          ...commitsPanel.querySelectorAll(".bp-commit"),
        ];
        for (const link of commitsPanel.querySelectorAll(
          ".bp-soft-reset",
        )) {
          if (!(link instanceof HTMLAnchorElement)) continue;
          link.addEventListener("click", (event) => {
            event.preventDefault();
            const card = link.closest(".bp-commit");
            const count = card ? commitCards.indexOf(card) + 1 : 1;
            const subject = link.dataset.subject ?? "";
            const what =
              count === 1
                ? `Un-commit "${subject}"?`
                : `Un-commit ${count} commits, from "${subject}" up to the newest?`;
            if (
              !window.confirm(
                `Soft reset: ${what} Their changes become staged changes.`,
              )
            ) {
              return;
            }
            const restoreBusy = busy(link);
            if (!restoreBusy) return;
            say("Soft resetting…");
            spinStart();
            ctx.api
              .post("soft-reset", { hash: link.dataset.hash ?? "" })
              .then((res) => {
                if (res.ok) {
                  // Reload like every other op, and land back
                  // on the Commits section, reopened: a plain
                  // reload restarts at the top of the page with
                  // the section collapsed, which reads as
                  // nothing having happened.
                  try {
                    sessionStorage.setItem("bp-reopen", "commits");
                  } catch {
                    // Storage unavailable: the reload still runs.
                  }
                  refreshNest();
                } else {
                  spinStop();
                  restoreBusy();
                  say(res.error ?? "Soft reset failed.", true);
                }
              })
              .catch(() => {
                spinStop();
                restoreBusy();
                say("Soft reset failed.", true);
              });
          });
        }
        // Move the tip commit to another branch: two buttons,
        // one per way of landing its changes there as staged
        // changes -- a cherry-pick, or appending its added
        // lines to the ends of the target's files. Either way
        // the commit is deleted from this branch, and the page
        // reloads on the target branch.
        for (const btn of commitsPanel.querySelectorAll(
          ".bp-move-btn",
        )) {
          if (!(btn instanceof HTMLButtonElement)) continue;
          btn.addEventListener("click", (event) => {
            event.preventDefault();
            const card = btn.closest(".bp-commit");
            const select = card?.querySelector(".bp-move-target");
            const target =
              select instanceof HTMLSelectElement
                ? select.value
                : "";
            if (!target) return;
            const mode = btn.dataset.mode ?? "pick";
            const subject = btn.dataset.subject ?? "";
            // The dropdown's last item creates the target branch
            // (a new b<N> from main) as part of the move.
            const targetLabel =
              target === "__create_new_branch__"
                ? "a new branch"
                : target;
            const how =
              mode === "append"
                ? `The lines it added are appended to the ends of ${targetLabel}'s files (files it added are copied over)`
                : `Its changes become staged changes on ${targetLabel}`;
            if (
              !window.confirm(
                `Move "${subject}" to ${targetLabel}? ${how}, the commit is deleted from this branch, and you end up on ${targetLabel}.`,
              )
            ) {
              return;
            }
            const restoreBusy = busy(btn);
            if (!restoreBusy) return;
            say("Moving the commit…");
            spinStart();
            ctx.api
              .post("move-tip", {
                hash: btn.dataset.hash ?? "",
                target,
                mode,
              })
              .then((res) => {
                if (res.ok) {
                  try {
                    sessionStorage.setItem("bp-reopen", "commits");
                  } catch {
                    // Storage unavailable: the reload still runs.
                  }
                  refreshNest();
                } else {
                  spinStop();
                  restoreBusy();
                  say(res.error ?? "Move failed.", true);
                }
              })
              .catch(() => {
                spinStop();
                restoreBusy();
                say("Move failed.", true);
              });
          });
        }
        // A soft reset reloads the page; reopen the Commits
        // section and scroll to it so the result is in view.
        try {
          if (sessionStorage.getItem("bp-reopen") === "commits") {
            sessionStorage.removeItem("bp-reopen");
            commitsPanel.hidden = false;
            commitsHead.scrollIntoView({ block: "start" });
          }
        } catch {
          // No storage: nothing to restore.
        }
      }
    }

    // Multi-select: a checkbox on each card; with 2 or more files
    // selected the bulk bar appears with delete / rename / move for
    // the whole selection. Bulk rename picks only the parts the
    // files share -- entity and payee -- and keeps each file's name.
    const bulkBar = document.getElementById("bp-bulk");
    const bulkCount = document.getElementById("bp-bulk-count");
    const bulkStageAll = document.getElementById("bp-bulk-stage-all");
    const bulkStageSelected = document.getElementById(
      "bp-bulk-stage-selected",
    );
    const bulkStashLink = document.getElementById("bp-bulk-stash");
    const bulkCommitAll = document.getElementById(
      "bp-bulk-commit-all",
    );
    const bulkCommitForm = bulkBar?.querySelector(
      ".bp-bulk-commit-form",
    );
    const bulkStashForm = bulkBar?.querySelector(".bp-bulk-stash-form");
    const bulkRenameForm = bulkBar?.querySelector(".bp-bulk-rename-form");
    const bulkMoveForm = bulkBar?.querySelector(".bp-bulk-move-form");
    const hideBulkForms = (includeCommit = true) => {
      if (bulkRenameForm instanceof HTMLElement) bulkRenameForm.hidden = true;
      if (bulkMoveForm instanceof HTMLElement) bulkMoveForm.hidden = true;
      // The commit-all form ignores the selection, so the
      // selection-driven refresh below must not close it.
      if (includeCommit && bulkCommitForm instanceof HTMLElement) {
        bulkCommitForm.hidden = true;
      }
    };
    // The bulk buttons stay hidden until the bulk card is
    // expanded by tapping its "N selected" head, like the
    // stash cards' buttons (Marvin, 2026-12-13). Collapsing
    // hides any open bulk form too; expanding shows only
    // the buttons, never resurrecting a form.
    const bulkActions = bulkBar?.querySelector(":scope > .bp-actions");
    const bulkHead = document.getElementById("bp-bulk-head");
    bulkHead?.addEventListener("click", () => {
      if (!(bulkActions instanceof HTMLElement)) return;
      bulkActions.hidden = !bulkActions.hidden;
      const chevron = bulkHead.querySelector(".bp-card-chevron");
      if (chevron) chevron.textContent = bulkActions.hidden ? "▸" : "▾";
      if (bulkActions.hidden) {
        hideBulkForms();
        if (bulkStashForm instanceof HTMLElement)
          bulkStashForm.hidden = true;
      }
    });
    const selectedBoxes = () =>
      [...document.querySelectorAll(".bp-check")].filter(
        (c) => c instanceof HTMLInputElement && c.checked,
      );
    const selectedPaths = () =>
      selectedBoxes()
        .map((c) => c.closest(".bp-file")?.dataset.path ?? "")
        .filter(Boolean);
    const refreshBulk = () => {
      const n = selectedBoxes().length;
      if (bulkBar instanceof HTMLElement) {
        bulkBar.classList.toggle("bp-disabled", n < 2);
      }
      if (bulkCount) bulkCount.textContent = `${n} selected`;
      // Stage all ignores the selection: it is enabled
      // whenever any unstaged file exists and carries
      // bp-link-disabled only when the list is empty
      // (Marvin, 2026-12-10 -- it looked disabled but still
      // clicked). Stage selected works with one file; the
      // other bulk operations need two, hence the bar's own
      // bp-disabled at n < 2, which dims only the gated
      // links, with exceptions for select all, stage all
      // and stage selected, the last carrying
      // bp-link-disabled until n >= 1.
      bulkStageAll?.classList.toggle(
        "bp-link-disabled",
        !document.querySelector("#bp-changes-list .bp-file"),
      );
      bulkStageSelected?.classList.toggle("bp-link-disabled", n < 1);
      // Stash works from the unstaged selection too, one
      // file enough (Marvin, 2026-12-11: no staging just to
      // stash); its form stays open at n = 1, unlike the
      // two-file bulk forms.
      bulkStashLink?.classList.toggle("bp-link-disabled", n < 1);
      // Commit all ignores the selection too: enabled
      // whenever an unstaged TRACKED change exists (status
      // "?" is untracked, never committed by commit -a).
      const tracked = [
        ...document.querySelectorAll("#bp-changes-list .bp-file"),
      ].some((c) => c.dataset.status !== "?");
      bulkCommitAll?.classList.toggle("bp-link-disabled", !tracked);
      if (!tracked && bulkCommitForm instanceof HTMLElement) {
        bulkCommitForm.hidden = true;
      }
      if (n < 1 && bulkStashForm instanceof HTMLElement) {
        bulkStashForm.hidden = true;
      }
      if (n < 2) hideBulkForms(false);
    };
    for (const box of document.querySelectorAll(".bp-check")) {
      box.addEventListener("click", (event) => event.stopPropagation());
      box.addEventListener("change", refreshBulk);
    }
    refreshBulk();
    // Select all in the bulk box: every bulk checkbox. A
    // second tap, with everything already selected, clears.
    document
      .getElementById("bp-bulk-select-all")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        const boxes = [
          ...document.querySelectorAll(".bp-check"),
        ].filter((c) => c instanceof HTMLInputElement);
        const target = boxes.some((b) => !b.checked);
        for (const b of boxes) b.checked = target;
        refreshBulk();
      });
    // Stage all: every unstaged change, bean files included --
    // they carry no bulk checkbox (the bulk operations do not
    // apply to them), so select all can never reach them, but
    // staging the whole list is a common need (Marvin,
    // 2026-12-02). The stage endpoint already takes a path list.
    document
      .getElementById("bp-bulk-stage-all")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        const paths = [
          ...document.querySelectorAll("#bp-changes-list .bp-file"),
        ]
          .map((c) => c.dataset.path ?? "")
          .filter(Boolean);
        if (!paths.length) return;
        const restoreBusy = busy(event.currentTarget);
        if (!restoreBusy) return;
        say(`Staging ${paths.length} files…`);
        ctx.api
          .post("stage", { paths })
          .then((res) => {
            if (res.ok) {
              refreshNest();
            } else {
              restoreBusy();
              say(res.error ?? "Staging failed.", true);
            }
          })
          .catch(() => {
            restoreBusy();
            say("Staging failed.", true);
          });
      });
    // Stage selected: exactly the checked files, deleted
    // ones included -- staging a deletion is the point, and
    // the stage endpoint's git add -A handles it. Works with
    // one file selected, unlike the bulk operations further
    // down, which need two (Marvin, 2026-12-10).
    document
      .getElementById("bp-bulk-stage-selected")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        const paths = selectedPaths();
        if (!paths.length) return;
        const restoreBusy = busy(event.currentTarget);
        if (!restoreBusy) return;
        say(`Staging ${paths.length} files…`);
        ctx.api
          .post("stage", { paths })
          .then((res) => {
            if (res.ok) {
              refreshNest();
            } else {
              restoreBusy();
              say(res.error ?? "Staging failed.", true);
            }
          })
          .catch(() => {
            restoreBusy();
            say("Staging failed.", true);
          });
      });
    // Commit all (Marvin, 2026-12-12): every tracked change,
    // staged and unstaged together, as one commit -- no
    // staging first, no confirmation dialog (undoable, like
    // Apply & Commit). The link opens a form whose message
    // field is prefilled with the branch name, the picker's
    // commit convention; blank means the branch name too.
    // Untracked files are never included.
    bulkCommitAll?.addEventListener("click", (event) => {
      event.preventDefault();
      hideBulkForms();
      if (bulkCommitForm instanceof HTMLElement) {
        bulkCommitForm.hidden = false;
      }
    });
    bulkCommitForm
      ?.querySelector(".bp-cancel")
      ?.addEventListener("click", () => {
        if (bulkCommitForm instanceof HTMLElement) {
          bulkCommitForm.hidden = true;
        }
      });
    bulkCommitForm
      ?.querySelector(".bp-submit")
      ?.addEventListener("click", (event) => {
        const restoreBusy = busy(event.currentTarget);
        if (!restoreBusy) return;
        const input = bulkCommitForm.querySelector(
          ".bp-commit-message",
        );
        const message =
          input instanceof HTMLInputElement ? input.value.trim() : "";
        say("Committing all tracked changes…");
        ctx.api
          .post("commit-all", { message })
          .then((res) => {
            if (res.ok) {
              refreshNest(
                `Committed ${res.files} file(s) as ` +
                  `${String(res.commit).slice(0, 7)} ` +
                  `("${res.message}") on ${res.branch}: ` +
                  `${(res.paths ?? []).join(", ")}`,
              );
            } else {
              restoreBusy();
              say(res.error ?? "Commit failed.", true);
            }
          })
          .catch(() => {
            restoreBusy();
            say("Commit failed.", true);
          });
      });
    // A delegated refresh for staged selections, bound here
    // with the wiring that is known to run: a staged checkbox
    // change anywhere in the list refreshes the staged tools,
    // even if the per-box binding further down is ever missed.
    document
      .getElementById("bp-staged-list")
      ?.addEventListener("change", () => refreshStagedBulk());
    // The Stashes section: apply (pop) or drop an entry. The
    // page carries each entry's commit hash, which stays valid
    // as the stack's numbering shifts. A null confirmText
    // skips the confirmation: Apply and Apply & Commit run
    // straight away (Marvin, 2026-12-10 -- the changes can be
    // undone, and the dialogs only slow him down); Drop and
    // Submit-all still ask.
    // Deep link to a stash (Marvin, 2026-12-18):
    // ?stash=<name> (URL-encoded) opens that stash in its
    // own page -- only that card shown, expanded, with a
    // back link to the full list -- alongside any other
    // params (?wt= and friends ride along untouched).
    // Expanding a stash in the list writes its name into
    // the URL with replaceState, so the address bar always
    // holds a link to the open stash without piling up
    // history entries; collapsing it marks the URL as the
    // list (?list=1). Each stash also gets a copy-link
    // action, and its name link's href is the deep link
    // itself, so long-press / right-click copy works too.
    //
    // Nest starts on the solo page with the newest stash
    // (Marvin, 2026-12-18): no ?stash= and no ?list=1
    // means solo-newest, and the back link is what asks
    // for the list. Cards render in queue order, oldest
    // last-activity at the top and newest at the bottom
    // (core.sort_stashes_queue), so the newest stash is
    // the last card -- the same end of the dropdown.
    let soloStashName = null;
    let staleStashName = null;
    const stashDeepLink = (name) => {
      const url = new URL(window.location.href);
      if (name) {
        url.searchParams.set("stash", name);
        url.searchParams.delete("list");
      } else {
        url.searchParams.delete("stash");
        url.searchParams.set("list", "1");
      }
      return url;
    };
    const stashCardNames = (excludeName = null) =>
      [...document.querySelectorAll(".bp-stash")]
        .filter(
          (el) =>
            el instanceof HTMLElement &&
            el.dataset.name &&
            el.dataset.name !== excludeName,
        )
        .map((el) => el.dataset.name);
    const newestStashName = (excludeName = null) => {
      const names = stashCardNames(excludeName);
      return names.length ? names[names.length - 1] : null;
    };
    // Cards render in queue order, so the first card is
    // the top of the queue (oldest last-activity).
    const firstStashName = (excludeName = null) => {
      const names = stashCardNames(excludeName);
      return names.length ? names[0] : null;
    };
    const setStashParam = (name) => {
      try {
        window.history.replaceState(
          null,
          "",
          stashDeepLink(name).href,
        );
      } catch {
        // History unavailable; the page still works.
      }
    };
    const stashEntryOp = (
      cls,
      endpoint,
      confirmText,
      busyText,
      landing = "newest",
    ) => {
      for (const link of document.querySelectorAll(cls)) {
        link.addEventListener("click", (event) => {
          event.preventDefault();
          if (!(link instanceof HTMLElement)) return;
          const name = link.dataset.name ?? "";
          if (confirmText && !window.confirm(confirmText(name))) return;
          const restoreBusy = busy(link);
          if (!restoreBusy) return;
          say(busyText);
          ctx.api
            .post(endpoint, { hash: link.dataset.hash ?? "" })
            .then((res) => {
              if (res.ok) {
                // The stash is gone after apply/commit/drop:
                // land on a remaining stash's solo page, or
                // the list when none remain. Apply and Drop
                // land on the next newest (Marvin,
                // 2026-12-18); Apply & Commit lands on the
                // first stash in the list, the top of the
                // queue (Marvin, 2026-12-23). Submit-all
                // keeps its stash, so it stays put.
                if (endpoint !== "stash-submit-all") {
                  setStashParam(
                    landing === "first"
                      ? firstStashName(name)
                      : newestStashName(name),
                  );
                }
                refreshNest(null, {
                  scrollTop: endpoint !== "stash-submit-all",
                });
              } else {
                restoreBusy();
                say(res.error ?? "Operation failed.", true);
              }
            })
            .catch(() => {
              restoreBusy();
              say("Operation failed.", true);
            });
        });
      }
    };
    stashEntryOp(
      ".bp-stash-pop",
      "stash-pop",
      null,
      "Applying the stash…",
    );
    stashEntryOp(
      ".bp-stash-apply-commit",
      "stash-apply-commit",
      null,
      "Applying and committing the stash…",
      "first",
    );
    stashEntryOp(
      ".bp-stash-drop",
      "stash-drop",
      (name) => `Drop the stash “${name}”? Its changes will be gone.`,
      "Dropping the stash…",
    );
    // The ReceiptDrop stash gets a stash-level Submit to
    // Muse: every file in it that is not already submitted
    // goes to Muse, one submission per file (Marvin,
    // 2026-12-01). The link renders only on that stash.
    stashEntryOp(
      ".bp-stash-submit-all",
      "stash-submit-all",
      (name) =>
        `Submit every file in the “${name}” stash that is not already submitted to Muse? Muse deciphers each one and files it inside the stash.`,
      "Submitting the stash's files…",
    );
    const stashCardOp = (endpoint, body, busyText, onOk, el) => {
      const restoreBusy = busy(el);
      if (!restoreBusy) return;
      say(busyText);
      ctx.api
        .post(endpoint, body)
        .then((res) => {
          if (res.ok) {
            if (onOk) onOk();
            refreshNest();
          } else {
            restoreBusy();
            say(res.error ?? "Operation failed.", true);
          }
        })
        .catch(() => {
          restoreBusy();
          say("Operation failed.", true);
        });
    };
    // Each stash card collapses: tapping its name toggles the
    // file list (Marvin, 2026-11-30). The open stash's hash is
    // kept in sessionStorage so a reload (every stash op
    // reloads the page) leaves it open.
    const stashOpenKey = "bp-stash-open";
    const setStashOpen = (card, open, syncUrl = false) => {
      const body = card.querySelector(".bp-stash-body");
      const chevron = card.querySelector(".bp-stash-chevron");
      if (body instanceof HTMLElement) body.hidden = !open;
      if (chevron) chevron.textContent = open ? "▾" : "▸";
      try {
        if (open) {
          sessionStorage.setItem(
            stashOpenKey,
            card.dataset.hash ?? "",
          );
        } else if (
          sessionStorage.getItem(stashOpenKey) ===
          (card.dataset.hash ?? "")
        ) {
          sessionStorage.removeItem(stashOpenKey);
        }
      } catch {
        // Storage unavailable; the toggle still works.
      }
      if (syncUrl) {
        if (open) {
          setStashParam(card.dataset.name ?? "");
        } else if (
          new URLSearchParams(window.location.search).get(
            "stash",
          ) ===
          (card.dataset.name ?? "")
        ) {
          setStashParam(null);
        }
      }
    };
    for (const link of document.querySelectorAll(".bp-stash-toggle")) {
      const card = link.closest(".bp-stash");
      if (card && link instanceof HTMLAnchorElement) {
        // The name link IS the deep link (long-press copy);
        // a plain tap still just toggles in place.
        link.href = stashDeepLink(
          card.dataset.name ?? "",
        ).href;
      }
      link.addEventListener("click", (event) => {
        event.preventDefault();
        // In its own page the stash stays expanded: there
        // is no list around it to collapse back into, and
        // the back link is the way out.
        if (
          soloStashName &&
          card?.dataset.name === soloStashName
        ) {
          return;
        }
        const body = card?.querySelector(".bp-stash-body");
        if (card && body instanceof HTMLElement) {
          setStashOpen(card, body.hidden, true);
        }
      });
    }
    // A real link to the stash's solo page, in the
    // expanded card just before the copy-link button
    // (Marvin, 2026-12-19). No click handler: it
    // navigates, unlike the name toggle above and the
    // copy-link action below.
    for (const link of document.querySelectorAll(
      ".bp-stash-solo-link",
    )) {
      const card = link.closest(".bp-stash");
      if (card && link instanceof HTMLAnchorElement) {
        link.href = stashDeepLink(
          card.dataset.name ?? "",
        ).href;
      }
    }
    for (const link of document.querySelectorAll(
      ".bp-stash-copy-link",
    )) {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        const card = link.closest(".bp-stash");
        const name = card?.dataset.name ?? "";
        const url = stashDeepLink(name).href;
        const done = () =>
          say(`Link to “${name}” copied.`);
        if (navigator.clipboard?.writeText) {
          navigator.clipboard
            .writeText(url)
            .then(done)
            .catch(() => window.prompt("Copy this link:", url));
        } else {
          window.prompt("Copy this link:", url);
        }
      });
    }
    // A ?stash=<name> deep link wins over the sessionStorage
    // restore: it names the stash to show alone in its own
    // page, expanded. With neither ?stash= nor ?list=1,
    // Nest starts solo on the newest stash (Marvin,
    // 2026-12-18); ?list=1 is the explicit full list,
    // where the restore behaves as before.
    const pageParams = new URLSearchParams(
      window.location.search,
    );
    const linkedStash =
      pageParams.get("stash") ??
      (pageParams.has("list") ? null : newestStashName());
    // Show one stash alone, expanded. Used for the deep
    // link on load and for the stash dropdown, which
    // switches in place instead of navigating: a full
    // navigation reloads the whole page, and on Marvin's
    // phone the picked stash then only flashed on screen
    // before disappearing (2026-12-18) -- the reload
    // re-renders every section collapsed and the solo
    // card is at the mercy of scroll restoration and
    // Fava's auto-reload re-render. In place, nothing
    // reloads; the URL still syncs to the deep link, so
    // a manual reload lands on the same stash.
    // Own page: hide every other section. The editor
    // section is left alone -- it relocates under the
    // button row that opens it, inside the chosen card.
    // Never hide an ancestor of the chosen card: the
    // stashes once nested inside #bp-changes (template
    // closed it after them), so hiding that section hid
    // the card too -- dropdown and heading showed, body
    // blank (Marvin, 2026-12-18). The section heads/lists
    // are hidden by name so unhiding an ancestor
    // container cannot resurrect them. With no card
    // (stale deep link) every section hides, leaving a
    // blank area below the dropdown.
    const hideSoloSections = (card) => {
      for (const el of document.querySelectorAll(
        ".bp-branch-row, #bp-commits-head, #bp-commits," +
          " #bp-staged, #bp-staged-head, #bp-staged-list," +
          " #bp-changes, #bp-changes-head," +
          " #bp-changes-list, #bp-stashes-head",
      )) {
        if (
          el instanceof HTMLElement &&
          !(card && el.contains(card))
        ) {
          el.hidden = true;
        }
      }
    };
    // Instead of the branch dropdown (hidden above), a
    // stash dropdown switches stash to stash (Marvin,
    // 2026-12-18), in place -- see applySoloStash. With
    // no name selected (stale deep link) a blank option
    // stands in, so the dropdown shows nothing selected
    // until Marvin picks a stash from it.
    const showStashSwitch = (selectedName) => {
      const back = document.getElementById("bp-stash-back");
      const backLink = back?.querySelector("a");
      if (back instanceof HTMLElement) back.hidden = false;
      if (backLink instanceof HTMLAnchorElement) {
        backLink.href = stashDeepLink(null).href;
      }
      const stashSwitch =
        document.getElementById("bp-stash-switch");
      const stashSelect =
        document.getElementById("bp-stash-select");
      if (stashSwitch instanceof HTMLElement) {
        stashSwitch.hidden = false;
      }
      if (stashSelect instanceof HTMLSelectElement) {
        let placeholder = stashSelect.querySelector(
          'option[value=""]',
        );
        if (!selectedName && !placeholder) {
          placeholder = document.createElement("option");
          placeholder.value = "";
          placeholder.textContent = "";
          stashSelect.prepend(placeholder);
        }
        if (selectedName && placeholder) {
          placeholder.remove();
        }
        stashSelect.value = selectedName ?? "";
        if (!stashSelect.dataset.bpWired) {
          stashSelect.dataset.bpWired = "1";
          stashSelect.addEventListener("change", () => {
            const picked = stashSelect.value;
            if (!picked) return;
            setStashParam(picked);
            if (applySoloStash(picked)) {
              // Clear any stale-link error; the picked
              // stash is on screen now.
              say("");
              // The card swapped under the dropdown;
              // bring the dropdown (and the card right
              // below it) back to the top of the view
              // instead of leaving the scroll wherever
              // the previous card had it.
              stashSwitch?.scrollIntoView({ block: "start" });
            }
          });
        }
      }
    };
    const applySoloStash = (name) => {
      const card = [
        ...document.querySelectorAll(".bp-stash"),
      ].find(
        (el) =>
          el instanceof HTMLElement && el.dataset.name === name,
      );
      if (!card) return false;
      soloStashName = name;
      staleStashName = null;
      for (
        let a = card.parentElement;
        a && a !== document.body;
        a = a.parentElement
      ) {
        if (a instanceof HTMLElement) a.hidden = false;
      }
      hideSoloSections(card);
      for (const other of document.querySelectorAll(
        ".bp-stash",
      )) {
        if (other instanceof HTMLElement) {
          other.hidden = other !== card;
        }
      }
      const stashesBox =
        document.getElementById("bp-stashes");
      if (stashesBox) stashesBox.hidden = false;
      showStashSwitch(name);
      setStashOpen(card, true);
      return true;
    };
    // A stale deep link (that stash was committed,
    // dropped, or renamed since the link was made --
    // Booking Amazon 29.95, Marvin, 2026-12-18) shows
    // the stash dropdown with nothing selected, a blank
    // area below it, and a red message that the stash
    // does not exist (Marvin, 2026-12-18, superseding
    // the fall-back-to-newest behavior). Picking a stash
    // from the dropdown then shows it solo. The stale
    // ?stash= stays in the URL, so a reload lands here
    // again rather than silently switching stashes.
    const applyStaleStash = (name) => {
      soloStashName = null;
      staleStashName = name;
      hideSoloSections(null);
      for (const other of document.querySelectorAll(
        ".bp-stash",
      )) {
        if (other instanceof HTMLElement) {
          other.hidden = true;
        }
      }
      const stashesBox =
        document.getElementById("bp-stashes");
      if (stashesBox) stashesBox.hidden = true;
      const editorSection = document.getElementById(
        "bp-editor-section",
      );
      if (editorSection instanceof HTMLElement) {
        editorSection.hidden = true;
      }
      showStashSwitch(null);
      say(`Stash “${name}” does not exist.`, true);
    };
    if (linkedStash) {
      if (applySoloStash(linkedStash)) {
        setStashParam(linkedStash);
      } else if (pageParams.has("stash")) {
        applyStaleStash(linkedStash);
      }
      // A bfcache restore can bring back the page as it
      // was before the solo layout ran; re-assert it.
      window.__bpPageshow = (event) => {
        if (!event.persisted) return;
        if (soloStashName) {
          applySoloStash(soloStashName);
        } else if (staleStashName) {
          applyStaleStash(staleStashName);
        }
      };
      if (!window.__bpPageshowBound) {
        window.__bpPageshowBound = true;
        window.addEventListener("pageshow", (event) =>
          window.__bpPageshow?.(event),
        );
      }
    } else {
      try {
        const openHash = sessionStorage.getItem(stashOpenKey);
        if (openHash) {
          const card = document.querySelector(
            `.bp-stash[data-hash="${openHash}"]`,
          );
          if (card) {
            setStashOpen(card, true);
            // Sections start collapsed now (Marvin,
            // 2026-11-30); a stash restored open unhides
            // its list too, so the card a reload means to
            // show is actually visible.
            const stashesBox =
              document.getElementById("bp-stashes");
            if (stashesBox) stashesBox.hidden = false;
          }
        }
      } catch {
        // Storage unavailable; all stashes start collapsed.
      }
    }

    // Rename a stash: the form under its heading carries the
    // new name (Marvin, 2026-11-30). Opening the form expands
    // the card so the form is visible.
    for (const link of document.querySelectorAll(".bp-stash-rename")) {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        const card = link.closest(".bp-stash");
        const form = card?.querySelector(".bp-stash-rename-form");
        if (form instanceof HTMLElement) {
          if (form.hidden && card)
            setStashOpen(card, true, true);
          form.hidden = !form.hidden;
          // The name box is NOT focused on open (Marvin,
          // 2026-12-01): focusing pops the phone keyboard,
          // which shifts the screen and disorients. He taps
          // the box himself when he wants to type.
        }
      });
    }
    for (const form of document.querySelectorAll(
      ".bp-stash-rename-form",
    )) {
      if (!(form instanceof HTMLElement)) continue;
      const input = form.querySelector(".bp-stash-rename-name");
      const submit = () => {
        const name =
          input instanceof HTMLInputElement ? input.value.trim() : "";
        if (!name) {
          say("A stash name is required.", true);
          return;
        }
        const oldName =
          form.closest(".bp-stash")?.dataset.name ?? "";
        stashCardOp(
          "stash-rename",
          { hash: form.dataset.hash ?? "", name },
          "Renaming the stash…",
          () => {
            // A deep link naming the old name follows the
            // rename across the reload.
            if (
              new URLSearchParams(
                window.location.search,
              ).get("stash") === oldName
            ) {
              setStashParam(name);
            }
          },
        );
      };
      // The reason buttons set the name's leading reason
      // code: tapping one replaces the code the name starts
      // with, or adds the code when it has none (Marvin,
      // 2026-12-01). The name itself is not submitted --
      // Rename still does that.
      for (const btn of form.querySelectorAll(".bp-reason")) {
        btn.addEventListener("click", () => {
          if (!(input instanceof HTMLInputElement)) return;
          const code =
            btn instanceof HTMLElement ? btn.dataset.prefix ?? "" : "";
          if (!code) return;
          const rest = input.value
            .trim()
            .replace(/^(?:Nn|Nr|Ne|Np|Rdy)(?:\s+|$)/, "");
          input.value = rest ? `${code} ${rest}` : code;
        });
      }
      form.querySelector(".bp-submit")?.addEventListener("click", submit);
      input?.addEventListener("keydown", (event) => {
        if (event instanceof KeyboardEvent && event.key === "Enter") {
          event.preventDefault();
          submit();
        }
      });
      form.querySelector(".bp-cancel")?.addEventListener("click", () => {
        form.hidden = true;
      });
    }
    // Documents inside a stash: delete, and rename through an
    // inline form carrying the full path.
    for (const link of document.querySelectorAll(
      ".bp-stash-file-delete",
    )) {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        const path = link.dataset.path ?? "";
        if (
          !window.confirm(
            `Remove ${path} from this stash? The stash keeps everything else.`,
          )
        ) {
          return;
        }
        stashCardOp(
          "stash-file-delete",
          { hash: link.dataset.hash ?? "", path },
          "Removing the file from the stash…",
          null,
          link,
        );
      });
    }
    // Browse the saved Plaid transactions from a stash card:
    // check the bank's details against a transaction in the
    // stash (Marvin, 2026-11-30). The file's text loads on
    // first open and is shared by every card's panel.
    let plaidText = null;
    for (const link of document.querySelectorAll(".bp-plaid-toggle")) {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        const card = link.closest(".bp-stash");
        const panel = card?.querySelector(".bp-plaid-panel");
        if (!(panel instanceof HTMLElement)) return;
        if (!panel.hidden) {
          panel.hidden = true;
          return;
        }
        panel.hidden = false;
        if (plaidText !== null) {
          panel.textContent = plaidText;
          return;
        }
        panel.textContent = "Loading…";
        ctx.api
          .get("plaid_transactions", {})
          .then((res) => {
            plaidText = res.ok
              ? (res.text ?? "")
              : (res.error ?? "Plaid transactions failed to load.");
            panel.textContent = plaidText;
          })
          .catch(() => {
            panel.textContent = "Plaid transactions failed to load.";
          });
      });
    }
    // Submit a stashed document to Muse: Muse deciphers
    // it, renames it within the stash, and creates or updates
    // its entry in the stash's bean file (Marvin, 2026-11-30).
    for (const link of document.querySelectorAll(
      ".bp-stash-file-submit",
    )) {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        const path = link.dataset.path ?? "";
        if (
          !window.confirm(
            `Submit ${path} to Muse to decipher it, rename it, and create or update its entry in this stash?`,
          )
        ) {
          return;
        }
        stashCardOp(
          "stash-file-submit",
          { hash: link.dataset.hash ?? "", path },
          `Submitting ${path}…`,
          null,
          link,
        );
      });
    }
    // Stash checks (Marvin, 2026-12-21): the hierarchical
    // checklist where the message list used to display.
    // Parent badges aggregate their immediate children
    // (all n/a -> gray, all non-n/a green -> green, all
    // non-n/a red -> red, any other mixture -> yellow) and
    // clicking a parent badge or row expands it
    // recursively: every descendant parent whose Marvin
    // aggregate is not green expands too, so one tap on
    // "ready" shows every not-green check; green
    // descendant parents stay collapsed (Marvin,
    // 2026-12-23). Clicking an expanded parent collapses
    // it. A leaf badge tap cycles its status red ->
    // yellow -> green -> does-not-apply (gray) -> red,
    // entered at the auto color so green always follows
    // yellow; once tapped it stays manual. Clicking a leaf
    // row expands its message editor (<= 200 characters,
    // stored per stash; Send to Muse also sends it with
    // the stash/check context, which is how the old
    // message box's job survives). "Edit checks" configures
    // the global definitions: add, edit (name, description,
    // parent), delete (children move up to the parent).
    //
    // Leaf taps run through the same small store the badges
    // used: optimistic render (ancestors re-aggregate at
    // once), never disabled, per-check debounce sending
    // only the final explicit state, pagehide flush.
    const CHECK_CYCLE = ["red", "yellow", "green", "na"];
    const CHECK_DEBOUNCE_MS = 700;
    // Saved check messages carry a trailing date/time
    // stamp (Marvin, 2026-12-23; appended server-side).
    // The typed text is the message without that stamp:
    // it is what the 200 cap counts and what Send to
    // Muse sends, so an empty send still reaches the
    // server empty and gets its synthesized instruction.
    const stripCheckStamp = (text) => {
      let out = text.trim();
      for (;;) {
        const stripped = out
          .replace(
            /(?:^|\s)(?:Sent to Muse )?\d{4}-\d{2}-\d{2} \d{2}:\d{2} [A-Z]{2,5}$/,
            "",
          )
          .trim();
        if (stripped === out) return out;
        out = stripped;
      }
    };
    const checkNext = (override, baseState) => {
      const current = override ?? baseState;
      const idx = CHECK_CYCLE.indexOf(current);
      if (idx < 0) return "red";
      return CHECK_CYCLE[(idx + 1) % CHECK_CYCLE.length];
    };
    const checkAggregate = (states) => {
      const live = states.filter((state) => state !== "na");
      if (!live.length) return "na";
      if (live.every((state) => state === "green")) {
        return "green";
      }
      if (live.every((state) => state === "red")) return "red";
      return "yellow";
    };
    const paintCheckBadge = (btn, state, title) => {
      btn.dataset.state = state;
      btn.classList.remove(
        "bp-badge-na",
        "bp-badge-green",
        "bp-badge-yellow",
        "bp-badge-red",
      );
      btn.classList.add(`bp-badge-${state}`);
      btn.title = title;
    };
    const recomputeCheckAncestors = (node) => {
      let child = node;
      for (;;) {
        const childrenBox = child.parentElement?.closest(
          ".bp-check-children",
        );
        const parent = childrenBox?.parentElement?.closest(
          ".bp-check-node",
        );
        if (!childrenBox || !parent) return;
        const kids = [
          ...childrenBox.querySelectorAll(
            ":scope > .bp-check-node",
          ),
        ];
        const state = checkAggregate(
          kids.map((kid) => kid.dataset.state ?? "red"),
        );
        parent.dataset.state = state;
        const btn = parent.querySelector(
          ":scope > .bp-check-row > .bp-check-badge",
        );
        if (btn instanceof HTMLButtonElement) {
          paintCheckBadge(
            btn,
            state,
            "Marvin — " +
              (btn.dataset.description
                ? `${btn.dataset.description} — `
                : "") +
              `${btn.dataset.label ?? ""}: ${state} ` +
              "(from its children; tap to expand)",
          );
        }
        const museState = checkAggregate(
          kids.map((kid) => kid.dataset.museState ?? "red"),
        );
        parent.dataset.museState = museState;
        const museBtn = parent.querySelector(
          ":scope > .bp-check-row > .bp-check-badge-muse",
        );
        if (museBtn instanceof HTMLButtonElement) {
          paintCheckBadge(
            museBtn,
            museState,
            "Muse — " +
              (museBtn.dataset.description
                ? `${museBtn.dataset.description} — `
                : "") +
              `${museBtn.dataset.label ?? ""}: ${museState} ` +
              "(from its children; tap to expand)",
          );
        }
        child = parent;
      }
    };
    const checkStore = {
      entries: new Map(),
      listeners: new Set(),
      subscribe(fn) {
        this.listeners.add(fn);
      },
      dispatch(action) {
        const entry = this.entries.get(action.key);
        if (!entry) return;
        if (action.type === "tap") {
          entry.pending = checkNext(
            entry.pending,
            entry.baseState,
          );
          entry.version += 1;
        } else if (action.type === "saved") {
          entry.confirmed = action.state;
          entry.inFlight = false;
        } else if (action.type === "failed") {
          entry.inFlight = false;
          if (entry.version === action.version) {
            entry.pending = entry.confirmed;
          }
        }
        for (const fn of this.listeners) fn(entry, action);
      },
    };
    const checkRender = (entry) => {
      const manual = entry.pending != null;
      const state = manual ? entry.pending : entry.baseState;
      entry.node.dataset.state = state;
      paintCheckBadge(
        entry.btn,
        state,
        "Marvin — " +
          (entry.description ? `${entry.description} — ` : "") +
          `${entry.label}: ${state} ` +
          `(${manual ? "manual" : "auto"}; tap to cycle ` +
          "red, yellow, green, does-not-apply, red)",
      );
      recomputeCheckAncestors(entry.node);
    };
    const checkFlush = (entry, useBeacon = false) => {
      if (entry.timer != null) {
        clearTimeout(entry.timer);
        entry.timer = null;
      }
      if (entry.pending === entry.confirmed) return;
      if (entry.inFlight) {
        entry.flushDue = true;
        return;
      }
      const state = entry.pending;
      const version = entry.version;
      const body = {
        name: entry.name,
        check_id: entry.checkId,
        status: state ?? "auto",
      };
      if (useBeacon && navigator.sendBeacon) {
        const queued = navigator.sendBeacon(
          "stash-check-set-status",
          new Blob([JSON.stringify(body)], {
            type: "application/json",
          }),
        );
        if (queued) {
          checkStore.dispatch({
            type: "saved",
            key: entry.key,
            state,
          });
          return;
        }
      }
      entry.inFlight = true;
      ctx.api
        .post("stash-check-set-status", body)
        .then((res) => {
          if (!res.ok) {
            say(res.error ?? "Check update failed.", true);
            checkStore.dispatch({
              type: "failed",
              key: entry.key,
              version,
            });
            return;
          }
          checkStore.dispatch({
            type: "saved",
            key: entry.key,
            state: res.override ?? null,
          });
          // A check change touches the stash, sending it
          // to the bottom of the queue (Marvin,
          // 2026-12-23): re-sort the cards in place, as
          // after a Send to Muse. (Defined below; only
          // called after page load, so the closure is
          // ready.)
          reloadStashOrder().catch(() => {
            say(
              "Check saved — the stash list did not " +
                "re-sort; reload to see the new order.",
              true,
            );
          });
        })
        .catch(() => {
          say("Check update failed.", true);
          checkStore.dispatch({
            type: "failed",
            key: entry.key,
            version,
          });
        })
        .finally(() => {
          if (
            entry.flushDue &&
            entry.pending !== entry.confirmed
          ) {
            entry.flushDue = false;
            checkFlush(entry);
          }
        });
    };
    const checkSchedule = (entry) => {
      if (entry.timer != null) clearTimeout(entry.timer);
      entry.timer = setTimeout(
        () => checkFlush(entry),
        CHECK_DEBOUNCE_MS,
      );
    };
    checkStore.subscribe((entry, action) => {
      checkRender(entry);
      if (action.type === "tap") checkSchedule(entry);
    });
    window.__bpFlushChecks = (useBeacon) => {
      for (const entry of checkStore.entries.values()) {
        checkFlush(entry, useBeacon);
      }
    };
    if (!window.__bpFlushBound) {
      window.__bpFlushBound = true;
      window.addEventListener("pagehide", () =>
        window.__bpFlushChecks?.(true),
      );
      document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "hidden") {
          window.__bpFlushChecks?.(false);
        }
      });
    }
    // Re-sort stash cards into queue order in place after
    // anything that touches a stash -- a Send to Muse
    // (Marvin, 2026-12-13) or a check change: badge tap,
    // Save message (Marvin, 2026-12-23) -- so it goes to
    // the bottom. Existing card elements move, never
    // re-render.
    const applyStashOrder = (order) => {
      const rank = new Map(
        order.map((hash, index) => [hash, index]),
      );
      const byRank = (hashOf) => (a, b) =>
        (rank.get(hashOf(a)) ?? order.length) -
        (rank.get(hashOf(b)) ?? order.length);
      const list = document.getElementById("bp-stashes");
      if (list) {
        const cards = [...list.querySelectorAll(".bp-stash")];
        cards.sort(byRank((card) => card.dataset.hash ?? ""));
        for (const card of cards) list.append(card);
      }
      for (const select of document.querySelectorAll(
        ".bp-stash-target, .bp-stash-file-move-target",
      )) {
        if (!(select instanceof HTMLSelectElement)) continue;
        const options = [...select.options].filter(
          (option) => option.value,
        );
        if (options.length < 2) continue;
        const selected = select.value;
        options.sort(byRank((option) => option.value));
        for (const option of options) select.append(option);
        select.value = selected;
      }
    };
    const reloadStashOrder = () =>
      ctx.api.get("stash_order", {}).then((res) => {
        if (!res.ok || !Array.isArray(res.order)) {
          throw new Error(res.error ?? "stash order failed");
        }
        applyStashOrder(res.order);
      });
    const flashAndReload = (text, opts) =>
      refreshNest(text, opts);
    // The check-definition editor, built lazily per stash
    // card from the definitions the server rendered into
    // the container. Definitions are global, so a save
    // reloads the page to re-render every stash's tree;
    // the open stash stays open across the reload.
    const buildCheckConfig = (container, panel) => {
      let definitions = [];
      try {
        definitions = JSON.parse(
          container.dataset.definitions ?? "[]",
        );
      } catch {
        definitions = [];
      }
      const childrenOf = (parentId) =>
        definitions.filter(
          (d) => (d.parent_id ?? null) === parentId,
        );
      const flatten = (parentId, depth, out) => {
        for (const definition of childrenOf(parentId)) {
          out.push({ definition, depth });
          flatten(definition.id, depth + 1, out);
        }
        return out;
      };
      const descendantIds = (id) => {
        const out = new Set();
        const walk = (parentId) => {
          for (const child of childrenOf(parentId)) {
            out.add(child.id);
            walk(child.id);
          }
        };
        walk(id);
        return out;
      };
      const renderList = () => {
        panel.replaceChildren();
        const hint = document.createElement("div");
        hint.className = "bp-meta";
        hint.textContent =
          "Checks apply to every stash. Deleting a check " +
          "moves its children up to its parent.";
        panel.append(hint);
        const addBtn = document.createElement("button");
        addBtn.type = "button";
        addBtn.className = "bp-doc-op";
        addBtn.textContent = "Add check";
        addBtn.addEventListener("click", () =>
          showForm({ parent_id: null }),
        );
        const addRow = document.createElement("div");
        addRow.className = "bp-check-config-row";
        addRow.append(addBtn);
        panel.append(addRow);
        for (const { definition, depth } of flatten(
          null,
          0,
          [],
        )) {
          const row = document.createElement("div");
          row.className = "bp-check-config-row";
          row.style.marginLeft = `${depth * 14}px`;
          const name = document.createElement("span");
          name.className = "bp-check-config-name";
          name.textContent = definition.name;
          const desc = document.createElement("span");
          desc.className = "bp-check-config-desc";
          desc.textContent = definition.description ?? "";
          row.append(name, desc);
          const mkBtn = (label, fn) => {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "bp-doc-op";
            btn.textContent = label;
            btn.addEventListener("click", fn);
            return btn;
          };
          row.append(
            mkBtn("Add child", () =>
              showForm({ parent_id: definition.id }),
            ),
            mkBtn("Edit", () => showForm(definition)),
            mkBtn("Delete", () => {
              if (
                !window.confirm(
                  `Delete the "${definition.name}" check? ` +
                    "Its children move up to its parent, " +
                    "and its status/message on every stash " +
                    "are removed.",
                )
              ) {
                return;
              }
              const restoreBusy = busy(
                document.activeElement,
              );
              if (!restoreBusy) return;
              ctx.api
                .post("stash-check-delete", {
                  check_id: definition.id,
                })
                .then((res) => {
                  if (res.ok) {
                    flashAndReload(
                      `Check "${definition.name}" deleted`,
                    );
                  } else {
                    restoreBusy();
                    say(
                      res.error ?? "Deleting check failed.",
                      true,
                    );
                  }
                })
                .catch(() => {
                  restoreBusy();
                  say("Deleting check failed.", true);
                });
            }),
          );
          panel.append(row);
        }
      };
      const showForm = (initial) => {
        renderList();
        const form = document.createElement("div");
        form.className = "bp-check-config-form";
        const mkField = (labelText, control) => {
          const label = document.createElement("label");
          label.textContent = labelText;
          label.append(control);
          return label;
        };
        const nameInput = document.createElement("input");
        nameInput.type = "text";
        nameInput.value = initial.name ?? "";
        const descInput = document.createElement("textarea");
        descInput.rows = 2;
        descInput.value = initial.description ?? "";
        const parentSelect = document.createElement("select");
        const top = document.createElement("option");
        top.value = "";
        top.textContent = "(top level)";
        parentSelect.append(top);
        const banned = initial.id
          ? descendantIds(initial.id)
          : new Set();
        if (initial.id) banned.add(initial.id);
        for (const { definition, depth } of flatten(
          null,
          0,
          [],
        )) {
          if (banned.has(definition.id)) continue;
          const option = document.createElement("option");
          option.value = definition.id;
          option.textContent =
            "\u00a0\u00a0".repeat(depth) + definition.name;
          parentSelect.append(option);
        }
        parentSelect.value = initial.parent_id ?? "";
        const saveBtn = document.createElement("button");
        saveBtn.type = "button";
        saveBtn.className = "bp-submit";
        saveBtn.textContent = initial.id
          ? "Save check"
          : "Add check";
        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "bp-cancel";
        cancelBtn.textContent = "Cancel";
        cancelBtn.addEventListener("click", renderList);
        saveBtn.addEventListener("click", () => {
          const body = {
            name: nameInput.value,
            description: descInput.value,
            parent_id: parentSelect.value,
          };
          if (initial.id) body.check_id = initial.id;
          const restoreBusy = busy(saveBtn);
          if (!restoreBusy) return;
          ctx.api
            .post(
              initial.id
                ? "stash-check-edit"
                : "stash-check-add",
              body,
            )
            .then((res) => {
              if (res.ok) {
                flashAndReload(
                  initial.id
                    ? `Check "${body.name}" saved`
                    : `Check "${body.name}" added`,
                );
              } else {
                restoreBusy();
                say(res.error ?? "Saving check failed.", true);
              }
            })
            .catch(() => {
              restoreBusy();
              say("Saving check failed.", true);
            });
        });
        const row = document.createElement("div");
        row.className = "bp-check-config-form-row";
        row.append(saveBtn, cancelBtn);
        form.append(
          mkField("Name", nameInput),
          mkField("Description", descInput),
          mkField("Parent", parentSelect),
          row,
        );
        panel.append(form);
      };
      renderList();
    };
    for (const container of document.querySelectorAll(
      ".bp-stash-checks",
    )) {
      const stashName = container.dataset.name ?? "";
      const stashHash = container.dataset.hash ?? "";
      for (const node of container.querySelectorAll(
        ".bp-check-node",
      )) {
        const badge = node.querySelector(
          ":scope > .bp-check-row > .bp-check-badge",
        );
        const toggle = node.querySelector(
          ":scope > .bp-check-row > .bp-check-toggle",
        );
        const museBadge = node.querySelector(
          ":scope > .bp-check-row > .bp-check-badge-muse",
        );
        if (
          !(badge instanceof HTMLButtonElement) ||
          !(toggle instanceof HTMLButtonElement)
        ) {
          continue;
        }
        const chevron = toggle.querySelector(
          ".bp-check-chevron",
        );
        const setExpanded = (panel, open) => {
          panel.hidden = !open;
          toggle.setAttribute(
            "aria-expanded",
            open ? "true" : "false",
          );
          if (chevron) {
            chevron.textContent = open ? "▾" : "▸";
          }
        };
        if (node.dataset.parent === "1") {
          const childrenBox = node.querySelector(
            ":scope > .bp-check-children",
          );
          if (!childrenBox) continue;
          // Expanding a parent expands, recursively, every
          // descendant parent that is not green on Marvin's
          // aggregate (gray n/a counts as not green), so
          // all not-green checks show in one tap; a green
          // descendant parent stays collapsed and stops the
          // recursion under it (Marvin, 2026-12-23).
          const expandNotGreen = (box) => {
            for (const kid of box.querySelectorAll(
              ":scope > .bp-check-node",
            )) {
              if (
                kid.dataset.parent !== "1" ||
                kid.dataset.state === "green"
              ) {
                continue;
              }
              const kidBox = kid.querySelector(
                ":scope > .bp-check-children",
              );
              const kidToggle = kid.querySelector(
                ":scope > .bp-check-row > .bp-check-toggle",
              );
              if (!kidBox || !kidToggle) continue;
              kidBox.hidden = false;
              kidToggle.setAttribute("aria-expanded", "true");
              const kidChevron = kidToggle.querySelector(
                ".bp-check-chevron",
              );
              if (kidChevron) kidChevron.textContent = "▾";
              expandNotGreen(kidBox);
            }
          };
          const flip = (event) => {
            event.preventDefault();
            event.stopPropagation();
            const opening = childrenBox.hidden;
            setExpanded(childrenBox, opening);
            if (opening) expandNotGreen(childrenBox);
          };
          badge.addEventListener("click", flip);
          toggle.addEventListener("click", flip);
          if (museBadge instanceof HTMLButtonElement) {
            museBadge.addEventListener("click", flip);
          }
          continue;
        }
        // Leaf: badge tap cycles status; row tap expands
        // the message editor.
        const checkId = node.dataset.checkId ?? "";
        const baseState = badge.dataset.baseState ?? "red";
        const manual = badge.dataset.manual === "1";
        const override = manual
          ? (badge.dataset.state ?? baseState)
          : null;
        const entry = {
          key: `${stashName}\0${checkId}`,
          node,
          btn: badge,
          name: stashName,
          checkId,
          baseState,
          label: badge.dataset.label ?? checkId,
          description: badge.dataset.description ?? "",
          confirmed: override,
          pending: override,
          version: 0,
          timer: null,
          inFlight: false,
          flushDue: false,
        };
        checkStore.entries.set(entry.key, entry);
        badge.addEventListener("click", (event) => {
          event.preventDefault();
          event.stopPropagation();
          checkStore.dispatch({ type: "tap", key: entry.key });
        });
        const editor = node.querySelector(
          ":scope > .bp-check-editor",
        );
        if (!editor) continue;
        toggle.addEventListener("click", (event) => {
          event.preventDefault();
          setExpanded(editor, editor.hidden);
        });
        // Muse's badge is hers to change (server-side);
        // tapping it here only expands the editor.
        if (museBadge instanceof HTMLButtonElement) {
          museBadge.addEventListener("click", (event) => {
            event.preventDefault();
            event.stopPropagation();
            setExpanded(editor, editor.hidden);
          });
        }
        const textarea = editor.querySelector(
          ".bp-check-message",
        );
        const count = editor.querySelector(
          ".bp-check-message-count",
        );
        const saveBtn = editor.querySelector(
          ".bp-check-message-save",
        );
        const sendBtn = editor.querySelector(
          ".bp-check-message-send",
        );
        if (
          !(textarea instanceof HTMLTextAreaElement) ||
          !(saveBtn instanceof HTMLButtonElement) ||
          !(sendBtn instanceof HTMLButtonElement)
        ) {
          continue;
        }
        const showCount = () => {
          if (count) {
            count.textContent =
              `${stripCheckStamp(textarea.value).length}/200`;
          }
        };
        textarea.addEventListener("input", showCount);
        showCount();
        // stamp: "save" appends the date/time, "sent"
        // appends "Sent to Muse <date/time>" (server-side).
        const saveMessage = (stamp) =>
          ctx.api
            .post("stash-check-set-message", {
              name: stashName,
              check_id: checkId,
              message: textarea.value,
              stamp,
            })
            .then((res) => {
              if (!res.ok) {
                say(
                  res.error ?? "Saving message failed.",
                  true,
                );
                return false;
              }
              textarea.value = res.message ?? "";
              showCount();
              let preview = toggle.querySelector(
                ".bp-check-message-preview",
              );
              if (textarea.value) {
                if (!preview) {
                  preview = document.createElement("span");
                  preview.className =
                    "bp-check-message-preview";
                  toggle.append(preview);
                }
                preview.textContent = textarea.value;
              } else if (preview) {
                preview.remove();
              }
              return true;
            })
            .catch(() => {
              say("Saving message failed.", true);
              return false;
            });
        saveBtn.addEventListener("click", () => {
          const restoreBusy = busy(saveBtn);
          if (!restoreBusy) return;
          saveMessage("save").then((ok) => {
            restoreBusy();
            if (ok) {
              say("Check message saved");
              // Collapse on success (Marvin, 2026-12-21);
              // a failed save stays open with text kept.
              setExpanded(editor, false);
              // Saving a check message is a check change:
              // the stash goes to the bottom of the queue
              // (Marvin, 2026-12-23).
              reloadStashOrder().catch(() => {
                say(
                  "Check message saved — the stash list " +
                    "did not re-sort; reload to see the " +
                    "new order.",
                  true,
                );
              });
            }
          });
        });
        sendBtn.addEventListener("click", () => {
          // No typed message required (Marvin, 2026-12-21):
          // the check sent on -- stash, check path/label,
          // status -- is sufficient instruction, and the
          // server synthesizes the default message.
          const labels = [];
          for (
            let n = node;
            n;
            n = n.parentElement?.closest(".bp-check-node")
          ) {
            const b = n.querySelector(
              ":scope > .bp-check-row > .bp-check-badge",
            );
            if (b instanceof HTMLButtonElement) {
              labels.unshift(b.dataset.label ?? "");
            }
          }
          const checkPath = labels.filter(Boolean).join(" / ");
          const checkStatus = node.dataset.state ?? "unknown";
          // Capture the typed text before saving stamps it:
          // Muse gets Marvin's words (or empty, for the
          // synthesized instruction), never the stamp.
          const typed = stripCheckStamp(textarea.value);
          const restoreBusy = busy(sendBtn);
          if (!restoreBusy) return;
          saveMessage("sent")
            .then((ok) => {
              if (!ok) return null;
              return ctx.api.post("send-to-Muse", {
                message: typed,
                context: {
                  source: "stash-check",
                  stash: stashHash,
                  stash_name: stashName,
                  check_id: checkId,
                  check_name: entry.label,
                  check_path: checkPath,
                  check_status: checkStatus,
                  page_url: window.location.href,
                },
              });
            })
            .then((res) => {
              if (!res) {
                restoreBusy();
                return;
              }
              if (res.ok) {
                // Do not collapse the editor here (Marvin,
                // 2026-12-24): it stays open with the busy
                // spinner visible while the stash switches
                // to the next one, so the wait is seen. The
                // async refresh swap replaces this DOM, so
                // the editor closes with the switch itself.
                // The sent stash goes to the bottom of
                // the queue; switch to the stash now at
                // the top of the list, solo (Marvin,
                // 2026-12-23). Re-sort first so the top
                // is read from the new order; even if
                // that fetch fails, the first card that
                // is not the sent stash is the new top,
                // since touching one stash does not
                // reorder the rest. The only stash
                // stays put.
                reloadStashOrder()
                  .catch(() => {})
                  .then(() => {
                    const top = firstStashName(stashName);
                    if (!top) {
                      // No switch coming (only stash): the
                      // wait is over, so collapse as before.
                      restoreBusy();
                      setExpanded(editor, false);
                      say("Sent to Muse");
                      return;
                    }
                    setStashParam(top);
                    flashAndReload("Sent to Muse", { scrollTop: true });
                  });
              } else {
                restoreBusy();
                say(
                  res.error ?? "Sending to Muse failed.",
                  true,
                );
              }
            })
            .catch(() => {
              restoreBusy();
              say("Sending to Muse failed.", true);
            });
        });
      }
      const editLink = container.querySelector(
        ".bp-check-config-edit",
      );
      const panel = container.querySelector(".bp-check-config");
      if (editLink && panel) {
        let built = false;
        editLink.addEventListener("click", (event) => {
          event.preventDefault();
          panel.hidden = !panel.hidden;
          if (!panel.hidden && !built) {
            built = true;
            buildCheckConfig(container, panel);
          }
        });
      }
    }
    // Stash links (Marvin, 2026-12-11): external links in
    // each stash's action row. The server renders them (a
    // match-pattern hit prominent, all of them in the
    // expandable Links menu); this wires the menu's "Edit
    // links" editor, backed by a plain-text file on mhm
    // (label | url | match per line), and re-renders every
    // stash's links in place after a save -- no reload.
    // Anchors stay plain <a href> opening in a new tab,
    // styled like the neighboring action buttons
    // (Marvin, 2026-12-11).
    const buildStashLinks = (stashName, links) => {
      const wrap = document.createElement("span");
      wrap.className = "bp-stash-links";
      for (const link of links) {
        let prominent = false;
        if (link.match) {
          try {
            prominent = new RegExp(link.match, "i").test(
              stashName,
            );
          } catch {
            prominent = false;
          }
        }
        if (!prominent) continue;
        const a = document.createElement("a");
        a.href = link.url;
        a.target = "_blank";
        a.rel = "noopener";
        a.className = "bp-doc-op bp-stash-link-prominent";
        a.textContent = link.label;
        wrap.append(a);
      }
      const menu = document.createElement("details");
      menu.className = "bp-links-menu";
      const summary = document.createElement("summary");
      summary.textContent = "Links";
      const panel = document.createElement("span");
      panel.className = "bp-links-panel";
      for (const link of links) {
        const a = document.createElement("a");
        a.href = link.url;
        a.target = "_blank";
        a.rel = "noopener";
        a.className = "bp-doc-op bp-stash-link";
        a.textContent = link.label;
        panel.append(a);
      }
      const edit = document.createElement("a");
      edit.href = "#";
      edit.className = "bp-doc-op bp-links-edit";
      edit.textContent = "Edit links";
      panel.append(edit);
      menu.append(summary, panel);
      wrap.append(menu);
      return wrap;
    };
    window.__bpLinksClick = (event) => {
      const editLink = event.target.closest?.(".bp-links-edit");
      if (!editLink) return;
      event.preventDefault();
      document
        .querySelectorAll(".bp-links-editor-form")
        .forEach((f) => f.remove());
      const form = document.createElement("div");
      form.className = "bp-form bp-links-editor-form";
      const hint = document.createElement("div");
      hint.className = "bp-meta";
      hint.textContent =
        "One link per line: label | url | match. Match is a " +
        "pattern tested against the stash name; a hit shows " +
        "the link prominently in that stash. Blank match = " +
        "Links menu only.";
      const text = document.createElement("textarea");
      text.rows = 6;
      text.className = "bp-links-editor-text";
      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.className = "bp-submit";
      saveBtn.textContent = "Save links";
      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "bp-cancel";
      cancelBtn.textContent = "Cancel";
      form.append(hint, text, saveBtn, cancelBtn);
      const actions = editLink.closest(".bp-actions");
      (actions ?? editLink).after(form);
      let linksPath = "";
      ctx.api
        .get("stash_links", {})
        .then((res) => {
          if (!res.ok) return;
          linksPath = res.path ?? "";
          if (linksPath) {
            hint.textContent +=
              " Saved to " +
              linksPath +
              " — edit it there directly if you prefer.";
          }
          text.value = (res.links ?? [])
            .map((l) =>
              l.match
                ? `${l.label} | ${l.url} | ${l.match}`
                : `${l.label} | ${l.url}`,
            )
            .join("\n");
        })
        .catch(() => {});
      text.focus();
      cancelBtn.addEventListener("click", () => form.remove());
      saveBtn.addEventListener("click", () => {
        const restoreBusy = busy(saveBtn);
        if (!restoreBusy) return;
        ctx.api
          .post("stash-links-save", { text: text.value })
          .then((res) => {
            restoreBusy();
            if (!res.ok) {
              say(res.error ?? "Saving links failed.", true);
              return;
            }
            for (const card of document.querySelectorAll(
              ".bp-stash",
            )) {
              const old = card.querySelector(".bp-stash-links");
              if (old) {
                old.replaceWith(
                  buildStashLinks(
                    card.dataset.name ?? "",
                    res.links ?? [],
                  ),
                );
              }
            }
            form.remove();
            say("Links saved");
          })
          .catch(() => {
            restoreBusy?.();
            say("Saving links failed.", true);
          });
      });
    };
    if (!window.__bpLinksBound) {
      window.__bpLinksBound = true;
      document.addEventListener("click", (event) =>
        window.__bpLinksClick?.(event),
      );
    }
    // Create an entry for a stashed document, inside the
    // stash: the Part-by-Part Editor opens in create mode
    // seeded from the file's name, and saving files the
    // document under the entry's canonical name in the stash
    // and appends the entry to the bean file in the stash --
    // no need to apply the stash and unstage first (Marvin,
    // 2026-12-01).
    for (const link of document.querySelectorAll(
      ".bp-stash-file-create",
    )) {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        const hash = link.dataset.hash ?? "";
        const path = link.dataset.path ?? "";
        loadPartEditor(
          [path],
          "Creates ONE entry for this file inside the stash: the file is renamed in the stash to the entry's canonical name and the entry is appended to the entity's bean file in the stash (the bean file joins the stash if it is not there yet). From is charged the amount and To is credited it; leave both unset for an entry with no postings yet. Type Balance instead makes a balance directive for a statement: it is filed under the account's folder and the directive goes into the account's section of the bean file, in date order.",
          (payload) =>
            payload.kind === "balance"
              ? stashCardOp(
                  "stash-create-balance",
                  {
                    hash,
                    book: payload.book,
                    date: payload.date,
                    amount: payload.amount,
                    account: payload.balance_account,
                    docs: payload.paths.map((p) => ({
                      path: p,
                      style: "full",
                    })),
                  },
                  "Creating the balance entry in the stash…",
                )
              : stashCardOp(
                  "stash-create-entry",
                  {
                    hash,
                    book: payload.book,
                    date: payload.date,
                    amount: payload.amount,
                    payee: payload.payee,
                    narrative: payload.narrative,
                    from_account: payload.from_account,
                    to_account: payload.to_account,
                    docs: payload.paths.map((p, i) => ({
                      path: p,
                      style: payload.doc_styles[i] ?? "full",
                    })),
                    plaid_lines: payload.plaid_lines,
                  },
                  "Creating the entry in the stash…",
                ),
          undefined,
          hash,
          link.closest(".bp-actions") ?? link,
        );
      });
    }
    // Move a stashed document to another stash: the button
    // opens a form whose dropdown lists every other stash
    // (Marvin, 2026-11-30).
    for (const link of document.querySelectorAll(
      ".bp-stash-file-move",
    )) {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        const card = link.closest(".bp-stash");
        const forms = card?.querySelectorAll(
          ".bp-stash-file-move-form",
        );
        const form = [...(forms ?? [])].find(
          (f) =>
            f instanceof HTMLElement &&
            f.dataset.path === link.dataset.path,
        );
        if (form instanceof HTMLElement) {
          form.hidden = !form.hidden;
        }
      });
    }
    for (const form of document.querySelectorAll(
      ".bp-stash-file-move-form",
    )) {
      if (!(form instanceof HTMLElement)) continue;
      const select = form.querySelector(".bp-stash-file-move-target");
      form.querySelector(".bp-submit")?.addEventListener("click", () => {
        const target =
          select instanceof HTMLSelectElement ? select.value : "";
        if (!target) {
          say("Pick the stash to move the file to.", true);
          return;
        }
        stashCardOp(
          "stash-file-move",
          {
            hash: form.dataset.hash ?? "",
            path: form.dataset.path ?? "",
            target,
          },
          "Moving the file…",
        );
      });
      form.querySelector(".bp-cancel")?.addEventListener("click", () => {
        form.hidden = true;
      });
    }
    for (const link of document.querySelectorAll(
      ".bp-stash-file-rename",
    )) {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        const card = link.closest(".bp-stash");
        const forms = card?.querySelectorAll(
          ".bp-stash-file-rename-form",
        );
        const form = [...(forms ?? [])].find(
          (f) =>
            f instanceof HTMLElement &&
            f.dataset.path === link.dataset.path,
        );
        if (form instanceof HTMLElement) {
          form.hidden = !form.hidden;
          const input = form.querySelector(
            ".bp-stash-file-rename-path",
          );
          if (!form.hidden && input instanceof HTMLTextAreaElement) {
            if (!form.dataset.seeded) {
              form.dataset.seeded = "1";
              form._bpSeedParts?.();
            }
            form._bpGrow?.();
            input.focus();
            input.select();
          }
        }
      });
    }
    for (const form of document.querySelectorAll(
      ".bp-stash-file-rename-form",
    )) {
      if (!(form instanceof HTMLElement)) continue;
      const input = form.querySelector(".bp-stash-file-rename-path");
      // Like the working-tree rename box: iOS Safari has no
      // textarea resize handle, so grow the box to fit the
      // (possibly wrapped) path as it is shown and edited.
      const autogrow = () => {
        if (!(input instanceof HTMLTextAreaElement)) return;
        input.style.height = "auto";
        input.style.height = `${input.scrollHeight + 2}px`;
      };
      form._bpGrow = autogrow;
      input?.addEventListener("input", autogrow);
      // Rename by parts, like the working-tree rename form:
      // entity, date, amount, payee and narrative, seeded
      // from the current name, recomposing the path in the
      // box below as the parts are edited. The box itself
      // stays directly editable for anything the parts do
      // not fit.
      const path = form.dataset.path ?? "";
      const partBook = form.querySelector(".bp-part-book");
      const partDate = form.querySelector(".bp-part-date");
      const partAmount = form.querySelector(".bp-part-amount");
      const partPayee = form.querySelector(".bp-part-payee");
      const partNarrative = form.querySelector(".bp-part-narrative");
      const extOf = (p) => {
        const base = p.split("/").pop() ?? "";
        const dot = base.lastIndexOf(".");
        return dot > 0 ? base.slice(dot) : "";
      };
      const normExt = (e) => {
        const lower = e.toLowerCase();
        return lower === ".jpeg" ? ".jpg" : lower;
      };
      const composeTarget = () => {
        if (!(input instanceof HTMLTextAreaElement)) return;
        const book =
          partBook instanceof HTMLSelectElement ? partBook.value : "";
        const date =
          partDate instanceof HTMLInputElement ? partDate.value.trim() : "";
        const amount =
          partAmount instanceof HTMLInputElement
            ? partAmount.value.trim()
            : "";
        const payee =
          partPayee instanceof HTMLInputElement
            ? partPayee.value.replace(/\s+/g, "")
            : "";
        const narrative =
          partNarrative instanceof HTMLInputElement
            ? partNarrative.value.replace(/\s+/g, "")
            : "";
        const rawExt = extOf(path);
        const ext = normExt(rawExt);
        const base = path.split("/").pop() ?? "";
        const stem = rawExt ? base.slice(0, -rawExt.length) : base;
        const amountText =
          amount === ""
            ? "0.00"
            : Number.isFinite(Number(amount))
              ? Number(amount).toFixed(2)
              : amount;
        if (date && (payee || narrative)) {
          const segments = [`${date}_$${amountText}`];
          if (payee) segments.push(payee);
          if (narrative) segments.push(narrative);
          const folder =
            book === "t"
              ? "t/"
              : payee
                ? `f/${book}/${payee}/`
                : path.slice(0, path.lastIndexOf("/") + 1);
          input.value = `${folder}${segments.join("_")}${ext}`;
        } else if (payee) {
          input.value =
            book === "t"
              ? `t/${stem}${ext}`
              : `f/${book}/${payee}/${stem}${ext}`;
        } else {
          return;
        }
        autogrow();
      };
      form._bpSeedParts = () => {
        const base = path.split("/").pop() ?? "";
        const ext = extOf(path);
        const stem = ext ? base.slice(0, -ext.length) : base;
        const parts = { date: "", amount: "", payee: "", narrative: "" };
        const m = stem.match(
          /^(\d{4}-\d{2}-\d{2})_\$([0-9]+(?:\.[0-9]{2})?)_(.+)$/,
        );
        if (m) {
          parts.date = m[1];
          parts.amount = m[2];
          const rest = m[3].split("_");
          parts.payee = rest[0] ?? "";
          parts.narrative = rest.slice(1).join("_");
        } else {
          const dm = stem.match(/(\d{4})-(\d{2})-(\d{2})/);
          if (dm) parts.date = `${dm[1]}-${dm[2]}-${dm[3]}`;
        }
        const seg = path.split("/");
        if (!parts.payee && seg[0] === "f" && seg.length >= 4) {
          parts.payee = seg[seg.length - 2] ?? "";
        }
        if (partDate instanceof HTMLInputElement)
          partDate.value = parts.date;
        if (partAmount instanceof HTMLInputElement)
          partAmount.value = parts.amount;
        if (partBook instanceof HTMLSelectElement && seg[0] === "f" && seg[1]) {
          partBook.value = seg[1];
        }
        if (partBook instanceof HTMLSelectElement && seg[0] === "t") {
          partBook.value = "t";
        }
        if (partPayee instanceof HTMLInputElement)
          partPayee.value = parts.payee;
        if (partNarrative instanceof HTMLInputElement)
          partNarrative.value = parts.narrative;
      };
      for (const el of form.querySelectorAll(
        ".bp-part-date, .bp-part-amount, .bp-part-payee, .bp-part-narrative",
      )) {
        el.addEventListener("input", composeTarget);
      }
      if (partBook instanceof HTMLSelectElement) {
        partBook.addEventListener("change", composeTarget);
      }
      const submit = () => {
        const newPath =
          input instanceof HTMLTextAreaElement
            ? input.value.replace(/[\r\n]+/g, "").trim()
            : "";
        if (!newPath) {
          say("A new path is required.", true);
          return;
        }
        stashCardOp(
          "stash-file-rename",
          {
            hash: form.dataset.hash ?? "",
            path: form.dataset.path ?? "",
            new_path: newPath,
          },
          "Renaming the file in the stash…",
        );
      };
      form.querySelector(".bp-submit")?.addEventListener("click", submit);
      input?.addEventListener("keydown", (event) => {
        if (event instanceof KeyboardEvent && event.key === "Enter") {
          event.preventDefault();
          submit();
        }
      });
      form.querySelector(".bp-cancel")?.addEventListener("click", () => {
        form.hidden = true;
      });
    }
    // The checkbox sits in a full-height caboose at the end of
    // the card header; tapping anywhere in it toggles the
    // checkbox (it is a label), and the tap must not also
    // open or close the card's preview.
    for (const caboose of document.querySelectorAll(".bp-caboose")) {
      caboose.addEventListener("click", (event) => event.stopPropagation());
    }
    refreshBulk();
    // Staged multi-select: a checkbox on each staged card and
    // an "unstage selected" action in the staged heading -- the
    // server unstages a whole list at once. Kept separate from
    // the unstaged selection above: the bulk bar's operations
    // act on working-tree files, not on the index.
    const stagedBulk = document.getElementById("bp-staged-bulk");
    const stagedStashSpan = document.getElementById("bp-staged-stash");
    const stagedStashForm = document.querySelector(".bp-stash-form");
    const stagedBoxes = () =>
      [...document.querySelectorAll(".bp-check-staged")].filter(
        (c) => c instanceof HTMLInputElement && c.checked,
      );
    const stagedSelectedPaths = () =>
      stagedBoxes()
        .map((c) => c.closest(".bp-file")?.dataset.path ?? "")
        .filter(Boolean);
    const refreshStagedBulk = () => {
      const n = stagedBoxes().length;
      if (stagedBulk instanceof HTMLElement) {
        stagedBulk.classList.toggle("bp-disabled", n < 1);
      }
      if (stagedStashSpan instanceof HTMLElement) {
        stagedStashSpan.classList.toggle("bp-disabled", n < 1);
      }
      if (n < 1 && stagedStashForm instanceof HTMLElement) {
        stagedStashForm.hidden = true;
      }
    };
    for (const box of document.querySelectorAll(".bp-check-staged")) {
      box.addEventListener("click", (event) => event.stopPropagation());
      box.addEventListener("change", refreshStagedBulk);
    }
    refreshStagedBulk();
    document
      .getElementById("bp-staged-select-all")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        const all = [...document.querySelectorAll(".bp-check-staged")].filter(
          (c) => c instanceof HTMLInputElement,
        );
        const target = all.some((b) => !b.checked);
        for (const b of all) b.checked = target;
        refreshStagedBulk();
      });
    // The stash form (Marvin, 2026-11-30): it stashes the
    // selected files' changes, nothing else. A reason button
    // composes the name as "<code> <amount> <payee>", the
    // amount and payee read from the first selected file
    // whose name carries them (the usual document naming);
    // the box stays editable for the exceptions, and Stash /
    // Cancel close it. The target dropdown defaults to <new
    // stash>, or an existing stash to add the files to -- in
    // which case the name controls hide and the submit button
    // reads Add. The same form serves the staged section
    // (staged layer) and the unstaged bulk bar (working-tree
    // content, unstaged: true -- Marvin, 2026-12-11: no
    // staging just to stash).
    const wireStashForm = (form, getPaths, unstaged) => {
      if (!form) return;
      const targetSelect = form.querySelector(".bp-stash-target");
      const nameControls = [
        ...form.querySelectorAll(".bp-stash-name-controls"),
      ];
      const nameInput = form.querySelector(".bp-stash-name");
      const refreshTarget = () => {
        const existing =
          targetSelect instanceof HTMLSelectElement &&
          targetSelect.value !== "";
        for (const el of nameControls) {
          if (el instanceof HTMLElement) el.hidden = existing;
        }
        const submitBtn = form.querySelector(".bp-submit");
        if (submitBtn) submitBtn.textContent = existing ? "Add" : "Stash";
      };
      targetSelect?.addEventListener("change", refreshTarget);
      const suggestion = (prefix) => {
        let amount = "";
        let payee = "";
        for (const path of getPaths()) {
          const base = path.split("/").pop() ?? "";
          const m = base.match(/_\$([0-9][0-9,]*(?:\.[0-9]{2})?)_([^_]+)_/);
          if (m) {
            amount = m[1];
            payee = m[2];
            break;
          }
        }
        return [prefix, amount, payee].filter(Boolean).join(" ");
      };
      const submit = () => {
        const paths = getPaths();
        if (!paths.length) return;
        const restoreBusy = busy(
          form.querySelector(".bp-submit"),
        );
        if (!restoreBusy) return;
        const target =
          targetSelect instanceof HTMLSelectElement
            ? targetSelect.value
            : "";
        if (target) {
          say(`Adding ${paths.length} file(s) to the stash…`);
          ctx.api
            .post("stash-add", { paths, target, unstaged })
            .then((res) => {
              if (res.ok) {
                refreshNest();
              } else {
                restoreBusy();
                say(res.error ?? "Adding to the stash failed.", true);
              }
            })
            .catch(() => {
              restoreBusy();
              say("Adding to the stash failed.", true);
            });
          return;
        }
        const name =
          nameInput instanceof HTMLInputElement
            ? nameInput.value.trim()
            : "";
        if (!name) {
          restoreBusy();
          say("A stash name is required.", true);
          return;
        }
        say(`Stashing ${paths.length} file(s)…`);
        ctx.api
          .post("stash-selected", { paths, name, unstaged })
          .then((res) => {
            if (res.ok) {
              refreshNest();
            } else {
              restoreBusy();
              say(res.error ?? "Stash failed.", true);
            }
          })
          .catch(() => {
            restoreBusy();
            say("Stash failed.", true);
          });
      };
      for (const btn of form.querySelectorAll(".bp-reason")) {
        btn.addEventListener("click", () => {
          if (
            btn instanceof HTMLElement &&
            nameInput instanceof HTMLInputElement
          ) {
            nameInput.value = suggestion(btn.dataset.prefix ?? "");
            nameInput.focus();
          }
        });
      }
      form.querySelector(".bp-submit")?.addEventListener("click", submit);
      form.querySelector(".bp-cancel")?.addEventListener("click", () => {
        if (form instanceof HTMLElement) form.hidden = true;
      });
      nameInput?.addEventListener("keydown", (event) => {
        if (event instanceof KeyboardEvent && event.key === "Enter") {
          event.preventDefault();
          submit();
        }
      });
      return { targetSelect, nameInput, refreshTarget };
    };
    const openStashForm = (form, wired) => {
      if (form instanceof HTMLElement) {
        form.hidden = false;
        if (wired?.targetSelect instanceof HTMLSelectElement)
          wired.targetSelect.value = "";
        wired?.refreshTarget();
        if (wired?.nameInput instanceof HTMLInputElement)
          wired.nameInput.focus();
      }
    };
    const stagedStashWired = wireStashForm(
      stagedStashForm,
      stagedSelectedPaths,
      false,
    );
    document
      .getElementById("bp-staged-stash-link")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        if (!stagedSelectedPaths().length) return;
        openStashForm(stagedStashForm, stagedStashWired);
      });
    const bulkStashWired = wireStashForm(
      bulkStashForm,
      selectedPaths,
      true,
    );
    bulkStashLink?.addEventListener("click", (event) => {
      event.preventDefault();
      if (!selectedPaths().length) return;
      openStashForm(bulkStashForm, bulkStashWired);
    });
    document
      .getElementById("bp-bulk-unstage")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        const paths = stagedSelectedPaths();
        if (!paths.length) return;
        const restoreBusy = busy(event.currentTarget);
        if (!restoreBusy) return;
        say(
          `Unstaging ${paths.length} file${paths.length === 1 ? "" : "s"}…`,
        );
        ctx.api
          .post("unstage", { paths })
          .then((res) => {
            if (res.ok) {
              refreshNest();
            } else {
              restoreBusy();
              say(res.error ?? "Operation failed.", true);
            }
          })
          .catch(() => {
            restoreBusy();
            say("Operation failed.", true);
          });
      });
    // A reusable file picker: a filter box (a "contains"
    // search on the filename) over a tree of the repository's
    // files and folders. The file list is fetched once and
    // shared by every picker on the page. wireFilePicker
    // fills a .bp-picker panel (a .bp-picker-filter input and
    // a .bp-picker-tree box) inside the given root element
    // and calls back with the chosen path. The rename form
    // uses it to copy name parts from an existing file; any
    // other control that needs to choose a file can build
    // the same panel and wire it the same way.
    let repoFilesPromise = null;
    const loadRepoFiles = () => {
      if (!repoFilesPromise) {
        repoFilesPromise = ctx.api
          .get("files", {})
          .then((res) =>
            res.ok && Array.isArray(res.files) ? res.files : [],
          )
          .catch(() => []);
      }
      return repoFilesPromise;
    };
    const buildFileTree = (files) => {
      const root = new Map();
      for (const p of files) {
        const segs = p.split("/");
        let node = root;
        for (const seg of segs.slice(0, -1)) {
          if (!node.has(seg)) node.set(seg, new Map());
          node = node.get(seg);
        }
        node.set(segs[segs.length - 1], p);
      }
      return root;
    };
    const renderPickerTree = (container, files, filter, onPick) => {
      container.replaceChildren();
      const query = filter.trim().toLowerCase();
      if (query) {
        // Filtered: a flat list of the files whose name
        // contains the text, shown with their folders.
        const matches = files.filter((p) =>
          (p.split("/").pop() ?? "").toLowerCase().includes(query),
        );
        const note = document.createElement("div");
        note.className = "bp-meta";
        note.textContent = matches.length
          ? `${matches.length} file${matches.length === 1 ? "" : "s"} match`
          : "No files match.";
        container.append(note);
        for (const p of matches.slice(0, 200)) {
          const row = document.createElement("a");
          row.href = "#";
          row.className = "bp-picker-file";
          row.textContent = p;
          row.addEventListener("click", (event) => {
            event.preventDefault();
            onPick(p);
          });
          container.append(row);
        }
        return;
      }
      const renderNode = (node, parent) => {
        const entries = [...node.entries()].sort((a, b) =>
          a[0].localeCompare(b[0]),
        );
        for (const [name, value] of entries) {
          if (value instanceof Map) {
            const details = document.createElement("details");
            const summary = document.createElement("summary");
            // The disclosure triangle is drawn as an
            // inline element beside the name, not the
            // native summary marker: on iOS the native
            // marker renders on top of the folder name.
            const arrow = document.createElement("span");
            arrow.className = "bp-tree-arrow";
            arrow.textContent = "\u25b8";
            const label = document.createElement("span");
            label.textContent = name;
            summary.append(arrow, label);
            details.addEventListener("toggle", () => {
              arrow.textContent = details.open ? "\u25be" : "\u25b8";
            });
            details.append(summary);
            renderNode(value, details);
            parent.append(details);
          } else {
            const row = document.createElement("a");
            row.href = "#";
            row.className = "bp-picker-file";
            row.textContent = name;
            row.addEventListener("click", (event) => {
              event.preventDefault();
              onPick(value);
            });
            parent.append(row);
          }
        }
      };
      renderNode(buildFileTree(files), container);
    };
    const wireFilePicker = (root, onPick) => {
      const filterInput =
        root instanceof HTMLElement
          ? root.querySelector(".bp-picker-filter")
          : null;
      const treeBox =
        root instanceof HTMLElement
          ? root.querySelector(".bp-picker-tree")
          : null;
      if (!(treeBox instanceof HTMLElement)) return;
      let files = null;
      const render = () => {
        if (files) {
          renderPickerTree(
            treeBox,
            files,
            filterInput instanceof HTMLInputElement
              ? filterInput.value
              : "",
            onPick,
          );
        }
      };
      filterInput?.addEventListener("input", render);
      loadRepoFiles().then((list) => {
        files = list;
        render();
      });
    };
    // Tapping the staged heading expands or collapses the
    // staged list, like the commits heading above it. The
    // commit link lives in the heading; its taps are not
    // toggles.
    const stagedHead = document.getElementById("bp-staged-head");
    const stagedList = document.getElementById("bp-staged-list");
    if (stagedHead && stagedList instanceof HTMLElement) {
      stagedHead.addEventListener("click", () => {
        stagedList.hidden = !stagedList.hidden;
      });
    }
    // The Unstaged changes heading collapses and expands its
    // list too; a tap on the heading's stash action is not a
    // toggle.
    const changesHead = document.getElementById("bp-changes-head");
    const changesList = document.getElementById("bp-changes-list");
    if (changesHead && changesList instanceof HTMLElement) {
      changesHead.addEventListener("click", () => {
        changesList.hidden = !changesList.hidden;
      });
    }
    // The Stashes heading collapses and expands its list, the
    // same way the staged heading does (Marvin, 2026-11-30).
    const stashesHead = document.getElementById("bp-stashes-head");
    const stashesList = document.getElementById("bp-stashes");
    if (stashesHead && stashesList instanceof HTMLElement) {
      stashesHead.addEventListener("click", () => {
        stashesList.hidden = !stashesList.hidden;
      });
    }
    // The staged section's commit link: commits everything in
    // the index as one commit on this branch. The link renders
    // disabled when nothing is staged.
    document
      .getElementById("bp-commit-staged")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        if (
          !window.confirm(
            "Commit everything staged, as one commit on this branch?",
          )
        ) {
          return;
        }
        const restoreBusy = busy(event.currentTarget);
        if (!restoreBusy) return;
        say("Committing the staged changes…");
        ctx.api
          .post("commit-staged", {})
          .then((res) => {
            if (res.ok) {
              refreshNest();
            } else {
              restoreBusy();
              say(res.error ?? "Operation failed.", true);
            }
          })
          .catch(() => {
            restoreBusy();
            say("Operation failed.", true);
          });
      });
    const runBulkOp = (endpoint, payload, busyText, el) => {
      if (selectedBoxes().length < 2) return;
      const restoreBusy = busy(el);
      if (!restoreBusy) return;
      say(busyText);
      ctx.api
        .post(endpoint, payload)
        .then((res) => {
          if (!res.ok) {
            restoreBusy();
            say(res.error ?? "Operation failed.", true);
            return;
          }
          const errors = res.errors ?? [];
          if (errors.length) {
            restoreBusy();
            say(
              `Done with errors: ${errors
                .map((e) => `${e.path}: ${e.error}`)
                .join("; ")}`,
              true,
            );
          } else {
            refreshNest();
          }
        })
        .catch(() => {
          restoreBusy();
          say("Operation failed.", true);
        });
    };
    document
      .getElementById("bp-bulk-delete")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        const paths = selectedPaths();
        if (
          paths.length &&
          window.confirm(`Delete ${paths.length} files from this branch?`)
        ) {
          runBulkOp(
            "bulk-delete",
            { paths },
            `Deleting ${paths.length} files…`,
            event.currentTarget,
          );
        }
      });
    document
      .getElementById("bp-bulk-rename")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        hideBulkForms();
        if (bulkRenameForm instanceof HTMLElement)
          bulkRenameForm.hidden = false;
      });
    document
      .getElementById("bp-bulk-move")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        hideBulkForms();
        if (bulkMoveForm instanceof HTMLElement) bulkMoveForm.hidden = false;
      });
    document
      .getElementById("bp-bulk-create-entry")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        hideBulkForms();
        const paths = selectedPaths();
        if (paths.length) {
          loadPartEditor(
            paths,
            "Creates ONE entry with all the selected files as its documents: each file is renamed to the entry's canonical name (duplicates numbered 2, 3, …) and the entry is appended to the entity's bean file for the date's year. From is charged the amount and To is credited it; leave both unset for an entry with no postings yet.",
            (payload) =>
              payload.kind === "balance"
                ? runBulkOp(
                    "create-balance",
                    {
                      paths: payload.paths,
                      book: payload.book,
                      date: payload.date,
                      amount: payload.amount,
                      account: payload.balance_account,
                    },
                    `Creating a balance entry for ${payload.paths.length} files…`,
                  )
                : runBulkOp(
                    "create-entry",
                    payload,
                    `Creating one entry for ${payload.paths.length} files…`,
                  ),
            undefined,
            undefined,
            bulkActions,
          );
        }
      });
    document
      .getElementById("bp-bulk-submit-separate")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        const paths = selectedPaths();
        if (
          paths.length &&
          window.confirm(
            `Submit ${paths.length} files to Muse, each deciphered and placed separately?`,
          )
        ) {
          runBulkOp(
            "bulk-submit",
            { paths },
            `Submitting ${paths.length} files…`,
            event.currentTarget,
          );
        }
      });
    document
      .getElementById("bp-bulk-submit-together")
      ?.addEventListener("click", (event) => {
        event.preventDefault();
        const paths = selectedPaths();
        if (
          paths.length &&
          window.confirm(
            `Submit ${paths.length} files to Muse as ONE entry, with all of them as its documents?`,
          )
        ) {
          runBulkOp(
            "bulk-submit-together",
            { paths },
            `Submitting ${paths.length} files as one entry…`,
            event.currentTarget,
          );
        }
      });
    const wirePayeeList = (bookSel, payeeInput) => {
      if (
        bookSel instanceof HTMLSelectElement &&
        payeeInput instanceof HTMLInputElement
      ) {
        const sync = () =>
          payeeInput.setAttribute("list", `bp-payees-${bookSel.value}`);
        bookSel.addEventListener("change", sync);
        sync();
      }
    };
    // The narrative combobox: its suggestions are the narratives
    // already in use for the entered payee (per entity), and the
    // list follows the entity and payee fields as they change.
    const wireNarrativeList = (bookSel, payeeInput, narrativeInput) => {
      if (!(narrativeInput instanceof HTMLInputElement)) return;
      const sync = () => {
        const book =
          bookSel instanceof HTMLSelectElement ? bookSel.value : "";
        const payee =
          payeeInput instanceof HTMLInputElement
            ? payeeInput.value.replace(/\s+/g, "")
            : "";
        const list = document.getElementById(`bp-narr-${book}-${payee}`);
        if (list) {
          narrativeInput.setAttribute("list", list.id);
        } else {
          narrativeInput.removeAttribute("list");
        }
      };
      bookSel?.addEventListener("change", sync);
      payeeInput?.addEventListener("input", sync);
      payeeInput?.addEventListener("change", sync);
      sync();
    };
    // CreateEntry helpers: the create forms (per-file and bulk)
    // share their fields -- entity, date, amount, payee,
    // narrative, and the From/To accounts -- prefilled from the
    // file's name the same way the rename parts are.
    const parseFileParts = (p) => {
      const base = p.split("/").pop() ?? "";
      const dot = base.lastIndexOf(".");
      const stem = dot > 0 ? base.slice(0, dot) : base;
      const parts = { date: "", amount: "", payee: "", narrative: "", book: "" };
      const m = stem.match(
        /^(\d{4}-\d{2}-\d{2})_\$([0-9]+(?:\.[0-9]{2})?)_(.+)$/,
      );
      if (m) {
        parts.date = m[1];
        parts.amount = m[2];
        const rest = m[3].split("_");
        parts.payee = rest[0] ?? "";
        parts.narrative = rest.slice(1).join("_");
      } else {
        const dm = stem.match(/(\d{4})-(\d{2})-(\d{2})/);
        if (dm) parts.date = `${dm[1]}-${dm[2]}-${dm[3]}`;
      }
      const seg = p.split("/");
      if (seg[0] === "f" && seg[1]) parts.book = seg[1];
      if (!parts.payee && seg[0] === "f" && seg.length >= 4) {
        parts.payee = seg[seg.length - 2] ?? "";
      }
      return parts;
    };
    // CreateEntry: the form shows the entry exactly as it will
    // land in the bean file, in a <pre>; every editable part of
    // it (entity, date, amount, payee, narrative, the two
    // accounts) is a link, and tapping one opens an edit control
    // for just that part below the <pre>. Submit and Cancel
    // follow the control. One factory serves the per-file form
    // and the bulk form; they differ only in which files the
    // entry covers.
    const setupCreateForm = (form, getPaths, hide, run, getStash) => {
      if (!(form instanceof HTMLElement)) return null;
      // The form serves two loads: creating an entry from
      // files, and editing an existing entry (seeded from it
      // via open's second argument). state.editMode says which
      // load is current. Editing keeps the documents' files
      // and names, and the submit payload carries them as
      // document references rather than files to file.
      const pre = form.querySelector(".bp-create-pre");
      const fieldsEl = form.querySelector(".bp-fields");
      // The bc Syntax button shows or hides the entry's text,
      // exactly as it will land in the file.
      const syntaxBtn = form.querySelector(".bp-syntax-toggle");
      syntaxBtn?.addEventListener("click", () => {
        if (!(pre instanceof HTMLElement)) return;
        pre.hidden = !pre.hidden;
        syntaxBtn.textContent = pre.hidden
          ? "bc Syntax"
          : "Hide bc Syntax";
      });
      const state = {
        book: "",
        date: "",
        amount: "",
        payee: "",
        narrative: "",
        from: "",
        to: "",
        order: null,
        docStyle: {},
        editMode: false,
        flag: "*",
        suffix: "",
        otherMeta: [],
        plaidLines: "",
        rawPostings: null,
        // Edit mode's postings as an editable list of
        // {account, amount} (signed amount strings), or null
        // when the entry's postings are preserved verbatim
        // (rawPostings) or the form is creating.
        postings: null,
        // Documents removed in the editor, and documents added
        // in the editor (typed references): orderedPaths
        // reconciles the live selection against both.
        removed: new Set(),
        added: [],
        // Open directives (account definitions) edit a
        // different shape: a root account type, the subaccount
        // after it, and a currency, with doc lines but no
        // postings.
        openMode: false,
        openRoot: "",
        openSub: "",
        openCurrency: "",
        // Balance directives (Marvin, 2026-12-02): creating
        // from an end-of-month statement makes a balance
        // entry instead of a transaction -- a date, one
        // account and the amount, with the documents as its
        // doc lines and no postings.
        balanceMode: false,
        balanceAccount: "",
      };
      const squash = (s) => s.replace(/\s+/g, "");
      // The entry form of a narrative: words separated by
      // spaces, split from the spaceless CamelCase filename
      // form on its case boundaries.
      const spacedNarrative = (s) =>
        s
          .split(/[_\s]+/)
          .filter(Boolean)
          .map((token) =>
            token
              .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
              .replace(/([A-Z])([A-Z][a-z])/g, "$1 $2"),
          )
          .join(" ");
      const esc = (s) =>
        s
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;");
      const amountText = () => {
        const n = Number(state.amount);
        return state.amount !== "" && Number.isFinite(n)
          ? n.toFixed(2)
          : state.amount;
      };
      // Posting amounts are worked in integer cents so the
      // balance arithmetic is exact.
      const centsOf = (s) => {
        const m = /^(-?)(\d+)(?:\.(\d{1,2}))?$/.exec(
          String(s).trim(),
        );
        if (!m) return null;
        const cents =
          Number(m[2]) * 100 +
          Number((m[3] ?? "").padEnd(2, "0") || 0);
        return m[1] === "-" ? -cents : cents;
      };
      const fmtCents = (c) =>
        `${c < 0 ? "-" : ""}${Math.floor(Math.abs(c) / 100)}.${String(Math.abs(c) % 100).padStart(2, "0")}`;
      // The postings' balance: 0 when they sum to zero, the
      // signed remainder when they do not, null when an amount
      // does not parse.
      const postingsBalance = () => {
        if (!state.postings || !state.postings.length) return 0;
        let total = 0;
        for (const p of state.postings) {
          const c = centsOf(p.amount);
          if (c === null) return null;
          total += c;
        }
        return total;
      };
      // Set one posting's amount. With exactly two postings,
      // the other posting takes the same value with the
      // opposite sign, so the pair stays balanced; with any
      // other count the other amounts stay as they are.
      const setPostingAmount = (idx, valueStr) => {
        if (!state.postings || !state.postings[idx]) return;
        const cents = centsOf(valueStr);
        if (cents === null) return;
        state.postings[idx].amount = fmtCents(cents);
        if (state.postings.length === 2) {
          const other = state.postings[1 - idx];
          if (other) other.amount = fmtCents(-cents);
        }
      };
      const extOf = (p) => {
        const base = p.split("/").pop() ?? "";
        const dot = base.lastIndexOf(".");
        let ext = dot > 0 ? base.slice(dot).toLowerCase() : "";
        if (ext === ".jpeg") ext = ".jpg";
        return ext;
      };
      const nameFor = (p, claimed, narr) => {
        const ext = extOf(p);
        const segs = [`${state.date}_$${amountText()}`];
        if (squash(state.payee)) segs.push(squash(state.payee));
        if (narr) segs.push(narr);
        let name = segs.join("_") + ext;
        if (claimed.has(name)) {
          const stem = name.slice(0, name.length - ext.length);
          let n = 2;
          while (claimed.has(`${stem}${n}${ext}`)) n += 1;
          name = `${stem}${n}${ext}`;
        }
        claimed.add(name);
        return name;
      };
      const link = (part, text, placeholder, oob) =>
        `<a href="#" class="bp-part-link${placeholder ? " bp-part-ph" : ""}${oob ? " bp-oob" : ""}" data-part="${part}">${esc(text)}</a>`;
      const postingHtml = (part, account, signed, amountPart, oob) => {
        const shown =
          account || (part === "from" ? "(From account)" : "(To account)");
        const prefix = `  ${shown}`;
        const start = 53 - (signed.startsWith("-") ? 1 : 0);
        const pad =
          prefix.length >= start
            ? "  "
            : " ".repeat(start - prefix.length);
        // The amount is a part link here, in the posting lines --
        // inside a doc line it would fight the doc line's own
        // link, so the filenames carry it as plain text.
        return `  ${link(part, shown, !account, oob)}${pad}${link(amountPart ?? "amount", signed, false, oob)} USD`;
      };
      // The documents' order in the entry: starts as the
      // selection order and is kept in state so the form's
      // up/down links can reorder it. It reconciles with the
      // live selection on every use -- files unchecked since
      // drop out, newly checked files append at the end.
      const orderedPaths = () => {
        const live = getPaths();
        const current = [
          ...live.filter((p) => !state.removed.has(p)),
          ...state.added.filter(
            (p) => !state.removed.has(p) && !live.includes(p),
          ),
        ];
        const kept = (state.order ?? []).filter((p) =>
          current.includes(p),
        );
        const added = current.filter((p) => !kept.includes(p));
        state.order = [...kept, ...added];
        return state.order;
      };
      // A document's reference style: "name" (filename only)
      // when the file already sits in the payee's folder --
      // f/<book>/<Payee>/ -- and "full" (the whole path)
      // otherwise. The doc line's buttons override the style
      // for that document.
      const effStyle = (p) => {
        // A balance's documents are always referenced by
        // their full path, as the books' statements are.
        if (state.balanceMode) return "full";
        const override = state.docStyle[p];
        if (override) return override;
        const payeeFolder = squash(state.payee)
          ? `f/${state.book}/${squash(state.payee)}/`
          : null;
        const folder = p.slice(0, p.lastIndexOf("/") + 1);
        return payeeFolder && folder === payeeFolder
          ? "name"
          : "full";
      };
      // The entry exactly as it will land in the file, as
      // plain text lines. Editing happens in the form's
      // fields; this text is only shown, by the bc Syntax
      // button, so it carries no placeholder affordances --
      // just the entry itself.
      const postingText = (account, signed, emptyLabel) => {
        const shown = account || emptyLabel || "(account)";
        const prefix = `  ${shown}`;
        const start = 53 - (signed.startsWith("-") ? 1 : 0);
        const pad =
          prefix.length >= start
            ? "  "
            : " ".repeat(start - prefix.length);
        return `${prefix}${pad}${signed} USD`;
      };
      // Each document's reference as it will be written, in
      // order: the filename only, or the full path, per the
      // document's style. In create mode the names are minted
      // from the parts: when the files carry different
      // narratives in their own names, each doc keeps its own
      // narrative, mirroring the server; otherwise every doc
      // takes the entry's narrative.
      const docRefs = () => {
        const paths = orderedPaths();
        if (state.editMode) {
          return paths.map((p) => {
            const isFile = p.startsWith("f/");
            return effStyle(p) === "name"
              ? `"${p.split("/").pop() ?? p}"`
              : isFile
                ? `"/${p.slice(2)}"`
                : `"${p}"`;
          });
        }
        if (state.balanceMode) {
          // A balance's documents are filed under the
          // account's folder with their statement names,
          // mirroring the server.
          const leaf =
            (state.balanceAccount.split(":").pop() ?? "") ||
            "Account";
          const claimedB = new Set();
          return paths.map((p) => {
            const own = parseFileParts(p).date || state.date;
            const amt = (amountText() || "0.00").replace(
              /^-/,
              "",
            );
            let name = `${own}_$${amt}_${leaf}_Statement${extOf(p)}`;
            if (claimedB.has(name)) {
              const ext = extOf(p);
              const stem = name.slice(0, name.length - ext.length);
              let n = 2;
              while (claimedB.has(`${stem}${n}${ext}`)) n += 1;
              name = `${stem}${n}${ext}`;
            }
            claimedB.add(name);
            return `"/${state.book}/${leaf}/${name}"`;
          });
        }
        const payee = squash(state.payee);
        const narrativeFile = squash(state.narrative);
        const ownNarr = paths.map((p) =>
          squash(parseFileParts(p).narrative),
        );
        const perFile = new Set(ownNarr.filter(Boolean)).size > 1;
        const effNarr = (i) =>
          perFile && ownNarr[i] ? ownNarr[i] : narrativeFile;
        const claimed = new Set();
        return paths.map((p, i) => {
          const folder = payee
            ? `${state.book}/${payee}/`
            : `${state.book}/`;
          let name;
          if (i === 0) {
            name = `${state.date}_$${amountText() || "Amount"}`;
            if (payee) name += `_${payee}`;
            if (effNarr(i)) name += `_${effNarr(i)}`;
            name += extOf(p);
          } else {
            name = nameFor(p, claimed, effNarr(i));
          }
          if (i === 0) claimed.add(nameFor(p, new Set(), effNarr(0)));
          if (effStyle(p) === "name") return `"${name}"`;
          if (i === 0) {
            return `"/${state.book}/${folder.slice(state.book.length + 1)}${name}"`;
          }
          return `"/${folder}${name}"`;
        });
      };
      const entryTextLines = () => {
        const payee = squash(state.payee);
        const narrative = state.narrative.replace(/\s+/g, " ").trim();
        const dispAmt = amountText() || "0.00";
        const lines = [];
        if (state.balanceMode) {
          // A balance directive: the amount right-aligned
          // to end at column 59, as the books' balance
          // lines run (the server aligns it to the file's
          // own lines).
          const acct = state.balanceAccount || "(account)";
          const prefix = `${state.date || "YYYY-MM-DD"} balance ${acct}`;
          const start = 59 - dispAmt.length;
          const pad =
            prefix.length >= start
              ? "  "
              : " ".repeat(start - prefix.length);
          lines.push(`${prefix}${pad}${dispAmt} USD`);
          docRefs().forEach((ref, i) => {
            lines.push(`  doc-${i + 1}: ${ref}`);
          });
          return lines;
        }
        let header;
        if (state.openMode) {
          header = `${state.date || "YYYY-MM-DD"} open ${state.openRoot || "Root"}:${state.openSub || "Subaccount"}`;
          if (state.openCurrency) header += ` ${state.openCurrency}`;
          header += state.suffix;
        } else {
          header = `${state.date || "YYYY-MM-DD"} ${state.flag} "${payee || "Payee"}"`;
          if (narrative) header += ` "${narrative}"`;
          header += state.suffix;
        }
        lines.push(header);
        const refs = docRefs();
        refs.forEach((ref, i) => {
          lines.push(`  doc-${i + 1}: ${ref}`);
        });
        if (!state.openMode) {
          state.plaidLines
            .split("\n")
            .map((s) => s.trim().replace(/"/g, "'"))
            .filter(Boolean)
            .forEach((line, i) => {
              lines.push(`  plaid-${i + 1}: "${line}"`);
            });
        }
        for (const metaLine of state.otherMeta) {
          lines.push(metaLine);
        }
        if (state.openMode) {
          // An open directive has no postings.
        } else if (state.rawPostings) {
          for (const rawLine of state.rawPostings) {
            lines.push(rawLine);
          }
        } else if (state.editMode && state.postings) {
          state.postings.forEach((posting) => {
            const cents = centsOf(posting.amount);
            const signed =
              cents !== null ? fmtCents(cents) : posting.amount;
            lines.push(postingText(posting.account, signed));
          });
        } else if (state.from || state.to) {
          lines.push(
            postingText(state.from, `-${dispAmt}`, "(From account)"),
          );
          lines.push(
            postingText(state.to, dispAmt, "(To account)"),
          );
        }
        return lines;
      };
      const renderPre = () => {
        if (pre instanceof HTMLElement) {
          pre.textContent = entryTextLines().join("\n");
        }
      };
      // The selected document renders in the form's viewer
      // area, by the same kinds the file cards use: PDFs and
      // images inline (photos are converted on the server),
      // text as text, anything else as a download.
      const viewer = form.querySelector(".bp-create-viewer");
      const hideViewer = () => {
        if (viewer instanceof HTMLElement) {
          viewer.hidden = true;
          viewer.replaceChildren();
        }
      };
      const kindOf = (p) => {
        const base = p.split("/").pop() ?? "";
        const dot = base.lastIndexOf(".");
        const ext = dot > 0 ? base.slice(dot).toLowerCase() : "";
        if (ext === ".pdf") return "pdf";
        if (
          [
            ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp",
            ".svg", ".heic", ".heif",
          ].includes(ext)
        )
          return "image";
        if (
          ext === "" ||
          [
            ".bean", ".md", ".txt", ".py", ".js", ".ts", ".css",
            ".html", ".json", ".csv", ".yaml", ".yml", ".toml",
            ".xml", ".sh", ".ps1", ".ini", ".cfg",
          ].includes(ext)
        )
          return "text";
        return "other";
      };
      const showDoc = (p) => {
        if (!(viewer instanceof HTMLElement)) return;
        viewer.hidden = false;
        viewer.replaceChildren();
        const kind = kindOf(p);
        // Inside a stash the document lives in the stash, not
        // the working tree: the file endpoint needs the stash
        // hash to find it (Marvin, 2026-12-02 -- the Truist
        // statement in its stash previewed as nothing without
        // it). The endpoint's stash lookup falls back to the
        // stash's parent tree, so documents the entry shares
        // with the branch still resolve.
        const stashHash =
          typeof getStash === "function" ? getStash() : "";
        const url =
          `file?path=${encodeURIComponent(p)}` +
          (stashHash
            ? `&stash=${encodeURIComponent(stashHash)}`
            : "") +
          wtq;
        if (kind === "pdf") {
          const embed = document.createElement("embed");
          embed.className = "bp-viewer-media";
          embed.type = "application/pdf";
          embed.src = url;
          viewer.append(embed);
        } else if (kind === "image") {
          const img = document.createElement("img");
          img.className = "bp-viewer-media";
          img.src = url;
          img.alt = p;
          viewer.append(img);
        } else if (kind === "text") {
          const docPre = document.createElement("pre");
          docPre.className = "bp-viewer-text";
          docPre.textContent = "Loading…";
          viewer.append(docPre);
          fetch(url)
            .then((r) => r.text())
            .then((text) => {
              docPre.textContent = text;
            })
            .catch(() => {
              docPre.textContent = "Could not load the file.";
            });
        } else {
          const para = document.createElement("p");
          para.className = "bp-download";
          const a = document.createElement("a");
          a.href = `${url}&download=1`;
          a.setAttribute("download", "");
          a.setAttribute("data-remote", "");
          a.textContent = `Download ${p}`;
          para.append(a);
          viewer.append(para);
        }
      };
      const showMissingNote = () => {
        if (!(viewer instanceof HTMLElement)) return;
        viewer.hidden = false;
        viewer.replaceChildren();
        const note = document.createElement("p");
        note.className = "bp-meta";
        note.textContent =
          "This document does not resolve to a file.";
        viewer.append(note);
      };
      // The form itself: one labeled control per part, at a
      // comfortable size. Every control applies its value as
      // soon as it is changed -- a dropdown on selection, a
      // text field when it loses focus -- and the form
      // re-renders, so the bc Syntax text and the document
      // names always show the current parts. The form's
      // Submit saves the entry; Cancel closes the form.
      let openDoc = null;
      const renderAll = () => {
        renderForm();
        renderPre();
      };
      const fieldRow = (labelText, control) => {
        const wrap = document.createElement("div");
        wrap.className = "bp-field";
        const lab = document.createElement("label");
        lab.textContent = labelText;
        wrap.append(lab, control);
        return wrap;
      };
      const growTextarea = (ta) => {
        ta.style.height = "auto";
        ta.style.height = `${ta.scrollHeight + 2}px`;
      };
      // A textbox is a textarea that grows to fit its text,
      // so long values wrap and stay fully visible instead of
      // scrolling sideways. Applying a value re-renders the
      // form, except for the narrative: its buttons sit beside
      // the box and must survive the box losing focus, so the
      // narrative only refreshes the bc Syntax text.
      const textInput = (value, onApply, fullRender = true) => {
        const ta = document.createElement("textarea");
        ta.rows = 1;
        ta.value = value;
        ta.addEventListener("input", () => growTextarea(ta));
        ta.addEventListener("change", () => {
          // A textbox may hold line breaks; a part never does.
          onApply(ta.value.replace(/\s*\n\s*/g, ""));
          if (fullRender) {
            renderAll();
          } else {
            renderPre();
          }
        });
        setTimeout(() => growTextarea(ta), 0);
        return ta;
      };
      const buildSelect = (options, value, onPick) => {
        const sel = document.createElement("select");
        for (const [v, label] of options) {
          const o = document.createElement("option");
          o.value = v;
          o.textContent = label;
          sel.appendChild(o);
        }
        sel.value = value;
        sel.addEventListener("change", () => onPick(sel));
        return sel;
      };
      const datalistOptions = (id) => {
        const values = [];
        const listEl = document.getElementById(id);
        if (listEl instanceof HTMLDataListElement) {
          for (const opt of listEl.options) {
            if (opt.value && !values.includes(opt.value)) {
              values.push(opt.value);
            }
          }
        }
        return values;
      };
      const bookOptions = () => {
        const opts = [];
        const src = document.querySelector(".bp-bulk-book");
        if (src instanceof HTMLSelectElement) {
          for (const opt of src.options) {
            opts.push([opt.value, opt.textContent ?? opt.value]);
          }
        }
        if (
          state.book &&
          !opts.some(([v]) => v === state.book)
        ) {
          opts.push([state.book, state.book]);
        }
        return opts;
      };
      // The narrative's field: the textbox plus the buttons
      // that rewrite its text. These buttons are the ONLY
      // transformations a narrative gets -- the text is
      // submitted exactly as it stands in the box.
      let docNarrNext = 1;
      const narrativeField = () => {
        const holder = document.createElement("div");
        const ta = textInput(
          state.narrative,
          (v) => {
            state.narrative = v;
          },
          false,
        );
        holder.append(ta);
        const row = document.createElement("div");
        row.className = "bp-narr-btns";
        const mkBtn = (label, fn) => {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "bp-doc-op";
          b.textContent = label;
          b.addEventListener("click", (event) => {
            event.preventDefault();
            fn();
          });
          row.append(b);
        };
        // Pull a document's own narrative, from its filename,
        // into the box; the number cycles across the current
        // documents with each use.
        mkBtn(`doc-${docNarrNext} narrative`, () => {
          const ps = orderedPaths();
          if (!ps.length) return;
          const idx = (docNarrNext - 1) % ps.length;
          state.narrative = parseFileParts(ps[idx]).narrative.replace(
            /_/g,
            " ",
          );
          docNarrNext = idx + 2 > ps.length ? 1 : idx + 2;
          renderAll();
        });
        mkBtn("Add spaces after words based on camel casing", () => {
          state.narrative = spacedNarrative(ta.value);
          renderAll();
        });
        mkBtn("add spaces after commas", () => {
          state.narrative = ta.value.replace(/,(?=\S)/g, ", ");
          renderAll();
        });
        holder.append(row);
        return holder;
      };
      // A dropdown of the entity's payee folders (a text
      // input's suggestion list does not appear on iOS). The
      // current payee is always among the options, and
      // <new payee> swaps in a text field for a payee the
      // entity does not have yet.
      const payeeField = () => {
        const holder = document.createElement("div");
        const options = [["", ""]];
        for (const v of datalistOptions(`bp-payees-${state.book}`)) {
          options.push([v, v]);
        }
        if (
          state.payee &&
          !options.some(([v]) => v === state.payee)
        ) {
          options.push([state.payee, state.payee]);
        }
        options.push(["__new__", "<new payee>"]);
        const sel = buildSelect(options, state.payee, (s) => {
          if (s.value === "__new__") {
            const ta = textInput("", (v) => {
              state.payee = v.trim();
            });
            holder.replaceChildren(ta);
            ta.focus();
            return;
          }
          state.payee = s.value;
          renderAll();
        });
        holder.append(sel);
        return holder;
      };
      // The entity's accounts in a tree picker (Marvin,
      // 2026-12-01): the flat account list grouped by its
      // colon segments -- Assets, then what hangs under it,
      // then what hangs under that -- with a filter box that
      // does a contains search across the whole account
      // name. Serves the From/To accounts and each posting's
      // account; a posting's picker also carries
      // <delete this posting>.
      const accountField = (current, apply, postingIdx = null) => {
        const holder = document.createElement("div");
        holder.className = "bp-acct";
        const accounts = datalistOptions(`bp-accounts-${state.book}`);
        if (current && !accounts.includes(current)) {
          accounts.push(current);
        }
        const newNode = (name, full) => ({
          name,
          full,
          isAccount: false,
          children: new Map(),
        });
        const root = newNode("", "");
        for (const acct of accounts) {
          let node = root;
          let full = "";
          for (const part of acct.split(":")) {
            full = full ? `${full}:${part}` : part;
            if (!node.children.has(part)) {
              node.children.set(part, newNode(part, full));
            }
            node = node.children.get(part);
          }
          node.isAccount = true;
        }
        const expanded = new Set();
        const toggle = document.createElement("button");
        toggle.type = "button";
        toggle.className = "bp-acct-toggle";
        toggle.textContent = current ? `${current} \u25be` : `\u2014 pick an account \u2014 \u25be`;
        let panel = null;
        toggle.addEventListener("click", (event) => {
          event.preventDefault();
          event.stopPropagation();
          if (panel) {
            panel.remove();
            panel = null;
            return;
          }
          panel = document.createElement("div");
          panel.className = "bp-acct-panel";
          const filter = document.createElement("input");
          filter.type = "text";
          filter.className = "bp-acct-filter";
          filter.placeholder = "Filter accounts\u2026";
          const list = document.createElement("div");
          list.className = "bp-acct-list";
          const pick = (value) => {
            apply(value);
            renderAll();
          };
          const renderList = () => {
            const query = filter.value.trim().toLowerCase();
            list.replaceChildren();
            if (query) {
              // A contains search across the whole account
              // name: the matches list flat, by full name.
              let hits = 0;
              for (const acct of accounts) {
                if (!acct.toLowerCase().includes(query)) continue;
                hits += 1;
                const r = document.createElement("div");
                r.className = "bp-acct-row";
                const label = document.createElement("span");
                label.className = "bp-acct-label";
                label.textContent = acct;
                label.addEventListener("click", (ev) => {
                  ev.preventDefault();
                  ev.stopPropagation();
                  pick(acct);
                });
                r.append(label);
                list.append(r);
              }
              if (!hits) {
                const none = document.createElement("div");
                none.className = "bp-acct-none";
                none.textContent = "No account contains that text.";
                list.append(none);
              }
              return;
            }
            const treeRow = (node, depth) => {
              const r = document.createElement("div");
              r.className = "bp-acct-row";
              r.style.paddingLeft = `${8 + depth * 18}px`;
              const arrow = document.createElement("span");
              arrow.className = "bp-acct-arrow";
              arrow.textContent = node.children.size
                ? expanded.has(node.full)
                  ? "\u25be"
                  : "\u25b8"
                : "";
              const flip = (ev) => {
                ev.preventDefault();
                ev.stopPropagation();
                if (!node.children.size) return;
                if (expanded.has(node.full)) {
                  expanded.delete(node.full);
                } else {
                  expanded.add(node.full);
                }
                renderList();
              };
              arrow.addEventListener("click", flip);
              const label = document.createElement("span");
              label.className =
                "bp-acct-label" +
                (node.isAccount ? "" : " bp-acct-group");
              label.textContent = node.name;
              label.addEventListener("click", (ev) => {
                ev.preventDefault();
                ev.stopPropagation();
                if (node.isAccount) {
                  pick(node.full);
                } else {
                  flip(ev);
                }
              });
              r.append(arrow, label);
              return r;
            };
            const walk = (node, depth) => {
              const kids = [...node.children.values()].sort((a, b) =>
                a.name.localeCompare(b.name),
              );
              for (const child of kids) {
                list.append(treeRow(child, depth));
                if (child.children.size && expanded.has(child.full)) {
                  walk(child, depth + 1);
                }
              }
            };
            walk(root, 0);
          };
          filter.addEventListener("input", renderList);
          const actions = document.createElement("div");
          actions.className = "bp-acct-actions";
          const addAction = (label, fn) => {
            const b = document.createElement("button");
            b.type = "button";
            b.className = "bp-doc-op";
            b.textContent = label;
            b.addEventListener("click", (ev) => {
              ev.preventDefault();
              ev.stopPropagation();
              fn();
            });
            actions.append(b);
          };
          addAction("(no account)", () => pick(""));
          addAction("<new account>", () => {
            const ta = textInput("", (v) => apply(v.trim()));
            holder.replaceChildren(ta);
            ta.focus();
          });
          if (postingIdx !== null) {
            addAction("<delete this posting>", () => {
              state.postings?.splice(postingIdx, 1);
              renderAll();
            });
          }
          panel.append(filter, list, actions);
          holder.append(panel);
          renderList();
          filter.focus();
        });
        holder.append(toggle);
        return holder;
      };
      // Add a typed document reference to the entry's
      // documents: a repo path ("f/...") becomes a document
      // file item; anything else is carried by its value (a
      // filename, or a full path when it starts with "/").
      const addDocItem = (v) => {
        if (v.startsWith("f/")) {
          const folder = v.slice(0, v.lastIndexOf("/") + 1);
          state.docStyle[v] =
            folder === `f/${state.book}/${squash(state.payee)}/`
              ? "name"
              : "full";
        } else {
          state.docStyle[v] = v.startsWith("/") ? "full" : "name";
        }
        state.removed.delete(v);
        if (!state.added.includes(v)) state.added.push(v);
        orderedPaths();
      };
      // The selected document's operations: move it up or
      // down -- the doc-n numbers and the numbered filenames
      // follow the order -- remove it, or switch its
      // reference between the full path and filename only.
      // Like the form's controls, they apply at once.
      const docOps = (idx, p) => {
        const ops = document.createElement("div");
        ops.className = "bp-doc-ops";
        const paths = orderedPaths();
        const addBtn = (label, fn, show = true) => {
          if (!show) return;
          const b = document.createElement("button");
          b.type = "button";
          b.className = "bp-doc-op";
          b.textContent = label;
          b.addEventListener("click", (event) => {
            event.preventDefault();
            // The doc row itself toggles the preview; an op
            // button's tap must not also toggle it.
            event.stopPropagation();
            fn();
          });
          ops.append(b);
        };
        const swap = (j) => {
          const order = orderedPaths();
          [order[idx], order[j]] = [order[j], order[idx]];
          openDoc = j;
          renderAll();
        };
        addBtn("move up", () => swap(idx - 1), idx > 0);
        addBtn(
          "move down",
          () => swap(idx + 1),
          idx < paths.length - 1,
        );
        addBtn("remove", () => {
          state.removed.add(p);
          openDoc = null;
          hideViewer();
          renderAll();
        });
        // A document carried by its value (it resolves to no
        // file) flips style by rewriting the value itself: the
        // full path form is the entry book's payee folder, the
        // name form its basename.
        const isFile = p.startsWith("f/");
        addBtn(
          "full path",
          () => {
            if (isFile) {
              state.docStyle[p] = "full";
            } else {
              const payee = squash(state.payee);
              if (!payee) return;
              const nv = `/${state.book}/${payee}/${p.split("/").pop() ?? p}`;
              orderedPaths()[idx] = nv;
              state.docStyle[nv] = "full";
              delete state.docStyle[p];
            }
            renderAll();
          },
          effStyle(p) === "name" &&
            (isFile || !!squash(state.payee)),
        );
        addBtn(
          "name only",
          () => {
            if (isFile) {
              state.docStyle[p] = "name";
            } else {
              const base = p.split("/").pop() ?? p;
              orderedPaths()[idx] = base;
              state.docStyle[base] = "name";
              delete state.docStyle[p];
            }
            renderAll();
          },
          effStyle(p) === "full" &&
            (isFile ? !!squash(state.payee) : true),
        );
        return ops;
      };
      const docsSection = () => {
        const wrap = document.createElement("div");
        wrap.className = "bp-field";
        const lab = document.createElement("label");
        lab.textContent = "Documents";
        wrap.append(lab);
        const paths = orderedPaths();
        const refs = docRefs();
        paths.forEach((p, i) => {
          const row = document.createElement("div");
          row.className =
            "bp-doc-row" + (openDoc === i ? " bp-selected" : "");
          const ref = document.createElement("span");
          ref.className =
            "bp-doc-ref" + (p.startsWith("f/") ? "" : " bp-doc-missing");
          ref.textContent = `doc-${i + 1}: ${refs[i] ?? ""}`;
          // The whole row is the toggle, not just the text:
          // with a single document Marvin's taps landed on
          // the row outside the span and the preview would
          // not close (2026-12-02). Tapping the selected
          // document's row again unselects it and hides the
          // viewer; the op buttons stop propagation.
          row.addEventListener("click", () => {
            if (openDoc === i) {
              openDoc = null;
              hideViewer();
            } else {
              openDoc = i;
              if (p.startsWith("f/")) {
                showDoc(p);
              } else {
                showMissingNote();
              }
            }
            renderForm();
          });
          row.append(ref);
          if (openDoc === i) row.append(docOps(i, p));
          wrap.append(row);
        });
        // Add a document: the button opens the file picker --
        // choosing a file adds it at once -- and a reference
        // can also be typed by hand (a filename, a full path
        // ("/gg/Payee/file"), or a file's repo path
        // ("f/gg/Payee/file")).
        const addRow = document.createElement("div");
        addRow.className = "bp-doc-add";
        const addBtn = document.createElement("button");
        addBtn.type = "button";
        addBtn.className = "bp-doc-op";
        addBtn.textContent = "Add document";
        const pickerHolder = document.createElement("div");
        addBtn.addEventListener("click", () => {
          if (pickerHolder.childNodes.length) {
            pickerHolder.replaceChildren();
            return;
          }
          const pickerPanel = document.createElement("div");
          pickerPanel.className = "bp-picker";
          const pickerFilter = document.createElement("input");
          pickerFilter.type = "text";
          pickerFilter.className = "bp-picker-filter";
          pickerFilter.placeholder = "Filter by filename";
          const pickerTree = document.createElement("div");
          pickerTree.className = "bp-picker-tree";
          pickerPanel.append(pickerFilter, pickerTree);
          pickerHolder.append(pickerPanel);
          wireFilePicker(pickerHolder, (picked) => {
            addDocItem(picked);
            renderAll();
          });
        });
        const typed = document.createElement("input");
        typed.type = "text";
        typed.className = "bp-doc-typed";
        typed.placeholder = "or type a reference";
        const typedBtn = document.createElement("button");
        typedBtn.type = "button";
        typedBtn.className = "bp-doc-op";
        typedBtn.textContent = "Add";
        typedBtn.addEventListener("click", () => {
          const v = typed.value.replace(/\s*\n\s*/g, "").trim();
          if (v) {
            addDocItem(v);
            renderAll();
          }
        });
        addRow.append(addBtn, typed, typedBtn);
        // In a stash, a renamed document leaves the entry's
        // reference pointing at the old spelling. The stash's
        // own files are the truth, and 99.9% of the time the
        // entry wants all of them: one tap replaces the
        // document list with every document in the stash,
        // and any extra can be removed afterwards.
        if (
          state.editMode &&
          Array.isArray(state.stashDocs) &&
          state.stashDocs.length
        ) {
          const stashRow = document.createElement("div");
          stashRow.className = "bp-doc-add";
          const stashBtn = document.createElement("button");
          stashBtn.type = "button";
          stashBtn.className = "bp-doc-op bp-stash-docs-btn";
          stashBtn.textContent =
            `Use all documents in this stash (${state.stashDocs.length})`;
          stashBtn.addEventListener("click", () => {
            for (const p of orderedPaths()) state.removed.add(p);
            state.added = [];
            for (const p of state.stashDocs) addDocItem(p);
            state.order = [...state.stashDocs];
            openDoc = null;
            hideViewer();
            renderAll();
          });
          stashRow.append(stashBtn);
          wrap.append(stashRow);
        }
        wrap.append(addRow, pickerHolder);
        return wrap;
      };
      const postingsSection = () => {
        const wrap = document.createElement("div");
        wrap.className = "bp-field";
        const lab = document.createElement("label");
        lab.textContent = "Postings";
        wrap.append(lab);
        const balance = postingsBalance();
        const oob = balance !== 0;
        (state.postings ?? []).forEach((posting, i) => {
          const row = document.createElement("div");
          row.className = "bp-posting-row";
          const acc = accountField(
            posting.account,
            (v) => {
              const p = state.postings?.[i];
              if (p) p.account = v;
            },
            i,
          );
          const amt = document.createElement("input");
          amt.type = "number";
          amt.step = "0.01";
          amt.setAttribute("inputmode", "decimal");
          amt.className =
            "bp-posting-amt" + (oob ? " bp-oob-input" : "");
          amt.value = posting.amount;
          amt.addEventListener("change", () => {
            setPostingAmount(i, amt.value);
            renderAll();
          });
          row.append(acc, amt);
          wrap.append(row);
        });
        if (balance !== null && balance !== 0) {
          // Out of balance: say by how much, and offer to
          // balance it by adjusting the last posting.
          const hint = document.createElement("div");
          hint.className = "bp-oob-hint";
          hint.append(
            `Out of balance by ${fmtCents(balance)}. `,
          );
          if (state.postings?.length) {
            const b = document.createElement("button");
            b.type = "button";
            b.className = "bp-doc-op";
            b.textContent = "Balance the last posting";
            b.addEventListener("click", () => {
              const postings = state.postings;
              if (!postings?.length) return;
              const last = postings.length - 1;
              const cur = centsOf(postings[last].amount);
              if (cur !== null) {
                postings[last].amount = fmtCents(cur - balance);
                renderAll();
              }
            });
            hint.append(b);
          }
          wrap.append(hint);
        }
        // A posting can always be added, however many there
        // already are: the new posting's amount balances what
        // is there -- the entry amount negated for the first
        // posting, the first posting negated for the second,
        // zero after that.
        const addBtn = document.createElement("button");
        addBtn.type = "button";
        addBtn.className = "bp-doc-op";
        addBtn.textContent = "Add posting";
        addBtn.addEventListener("click", () => {
          if (!state.postings) state.postings = [];
          const idx = state.postings.length;
          let amount = "0.00";
          if (idx === 0) {
            const c = centsOf(state.amount);
            amount = c !== null && c !== 0 ? fmtCents(-c) : "0.00";
          } else if (idx === 1) {
            const c0 = centsOf(state.postings[0].amount);
            amount = c0 !== null ? fmtCents(-c0) : "0.00";
          }
          state.postings.push({ account: "", amount });
          renderAll();
        });
        wrap.append(addBtn);
        return wrap;
      };
      const renderForm = () => {
        if (!(fieldsEl instanceof HTMLElement)) return;
        fieldsEl.replaceChildren();
        const dateInput = document.createElement("input");
        dateInput.type = "date";
        dateInput.value = state.date;
        dateInput.addEventListener("change", () => {
          state.date = dateInput.value;
          renderAll();
        });
        fieldsEl.append(fieldRow("Date", dateInput));
        if (!state.editMode) {
          // Creating chooses what to create: a transaction,
          // or a balance directive for an end-of-month
          // statement (Marvin, 2026-12-02) -- the balance
          // lands in the account's own section of the bean
          // file, in date order, not at the bottom.
          const typeWrap = document.createElement("div");
          for (const [label, isBalance] of [
            ["Transaction", false],
            ["Balance", true],
          ]) {
            const b = document.createElement("button");
            b.type = "button";
            b.className =
              "bp-doc-op" +
              (state.balanceMode === isBalance
                ? " bp-type-on"
                : "");
            b.textContent = label;
            b.addEventListener("click", () => {
              state.balanceMode = isBalance;
              renderAll();
            });
            typeWrap.append(b);
          }
          fieldsEl.append(fieldRow("Type", typeWrap));
        }
        if (state.openMode) {
          // An open directive: the account type is one of
          // beancount's five roots, then the subaccount after
          // it, and a currency.
          const rootSel = buildSelect(
            [
              ["", ""],
              ...[
                "Assets",
                "Expenses",
                "Income",
                "Liabilities",
                "Equity",
              ].map((r) => [r, r]),
            ],
            state.openRoot,
            (s) => {
              state.openRoot = s.value;
              renderAll();
            },
          );
          fieldsEl.append(fieldRow("Account type", rootSel));
          fieldsEl.append(
            fieldRow(
              "Subaccount",
              textInput(state.openSub, (v) => {
                state.openSub = v.trim();
              }),
            ),
          );
          fieldsEl.append(
            fieldRow(
              "Currency",
              textInput(state.openCurrency, (v) => {
                state.openCurrency = v.trim();
              }),
            ),
          );
        } else if (state.balanceMode) {
          // A balance directive: one account and the
          // amount; no payee, narrative or postings.
          if (!state.editMode) {
            fieldsEl.append(
              fieldRow(
                "Book",
                buildSelect(bookOptions(), state.book, (s) => {
                  state.book = s.value;
                  renderAll();
                }),
              ),
            );
          }
          fieldsEl.append(
            fieldRow(
              "Account",
              accountField(state.balanceAccount, (v) => {
                state.balanceAccount = v;
              }),
            ),
          );
          const balAmt = document.createElement("input");
          balAmt.type = "number";
          balAmt.step = "0.01";
          balAmt.setAttribute("inputmode", "decimal");
          balAmt.value = state.amount;
          balAmt.addEventListener("change", () => {
            state.amount = balAmt.value;
            renderAll();
          });
          fieldsEl.append(fieldRow("Amount", balAmt));
        } else {
          if (!state.editMode) {
            fieldsEl.append(
              fieldRow(
                "Book",
                buildSelect(bookOptions(), state.book, (s) => {
                  state.book = s.value;
                  renderAll();
                }),
              ),
            );
          }
          fieldsEl.append(fieldRow("Payee", payeeField()));
          fieldsEl.append(fieldRow("Narrative", narrativeField()));
        }
        fieldsEl.append(docsSection());
        if (!state.openMode && !state.balanceMode) {
          // The entry's Plaid transactions (Marvin,
          // 2026-11-30): the whole line from the Plaid
          // transactions list per transaction, written as
          // plaid-n metadata lines after the doc lines,
          // before the postings. One line per transaction.
          const plaidInput = document.createElement("textarea");
          plaidInput.className = "bp-plaid-input";
          plaidInput.rows = 3;
          plaidInput.placeholder =
            "One whole Plaid transaction line per line";
          plaidInput.value = state.plaidLines;
          plaidInput.addEventListener("change", () => {
            state.plaidLines = plaidInput.value;
            renderAll();
          });
          fieldsEl.append(fieldRow("Plaid transactions", plaidInput));
        }
        if (state.openMode || state.balanceMode) {
          // An open or balance directive has no postings.
        } else if (state.rawPostings) {
          // Postings that cannot be offered as parts are
          // shown as they are and preserved, not edited.
          const wrap = document.createElement("div");
          wrap.className = "bp-field";
          const lab = document.createElement("label");
          lab.textContent = "Postings (kept as they are)";
          const rawPre = document.createElement("pre");
          rawPre.className = "bp-raw-postings";
          rawPre.textContent = state.rawPostings.join("\n");
          wrap.append(lab, rawPre);
          fieldsEl.append(wrap);
        } else if (state.editMode && state.postings) {
          fieldsEl.append(postingsSection());
        } else {
          // Creating, or an entry whose postings are the
          // From/To pair: one amount and the two accounts it
          // moves between.
          const amt = document.createElement("input");
          amt.type = "number";
          amt.step = "0.01";
          amt.min = "0";
          amt.setAttribute("inputmode", "decimal");
          amt.value = state.amount;
          amt.addEventListener("change", () => {
            state.amount = amt.value;
            renderAll();
          });
          fieldsEl.append(fieldRow("Amount", amt));
          fieldsEl.append(
            fieldRow(
              "From account",
              accountField(state.from, (v) => {
                state.from = v;
              }),
            ),
          );
          fieldsEl.append(
            fieldRow(
              "To account",
              accountField(state.to, (v) => {
                state.to = v;
              }),
            ),
          );
        }
      };
      form
        .querySelector(".bp-submit")
        ?.addEventListener("click", () => {
          const paths = orderedPaths();
          if (!paths.length && !state.editMode) return;
          run({
            paths,
            doc_styles: paths.map((p) => effStyle(p)),
            docs: paths.map((p) =>
              p.startsWith("f/")
                ? { path: p, style: effStyle(p) }
                : { value: p },
            ),
            postings:
              state.editMode && state.postings
                ? state.postings.map((p) => ({
                    account: p.account,
                    amount: p.amount,
                  }))
                : undefined,
            book: state.book,
            plaid_lines: state.plaidLines,
            date: state.date,
            amount: state.amount,
            payee: state.payee,
            narrative: state.narrative,
            from_account: state.from,
            to_account: state.to,
            open_account: state.openMode
              ? `${state.openRoot}:${state.openSub}`
              : "",
            open_currency: state.openMode ? state.openCurrency : "",
            kind: state.balanceMode
              ? "balance"
              : state.openMode
                ? "open"
                : "transaction",
            balance_account: state.balanceAccount,
          });
        });
      form.querySelector(".bp-cancel")?.addEventListener("click", () => {
        hide();
      });
      const open = (p, seed) => {
        if (seed) {
          // Edit mode: seed every part from the existing entry.
          state.editMode = true;
          state.balanceMode = false;
          state.balanceAccount = "";
          state.book = seed.book;
          state.date = seed.date;
          if (seed.kind === "open") {
            // An open directive: the account splits into its
            // root and the subaccount after it; there are no
            // transaction parts or postings.
            state.openMode = true;
            const acct = seed.account ?? "";
            const cut = acct.indexOf(":");
            state.openRoot = cut > 0 ? acct.slice(0, cut) : acct;
            state.openSub = cut > 0 ? acct.slice(cut + 1) : "";
            state.openCurrency = seed.currency ?? "";
            state.amount = "";
            state.payee = "";
            state.narrative = "";
            state.from = "";
            state.to = "";
            state.postings = null;
            state.rawPostings = null;
          } else {
            state.openMode = false;
            state.openRoot = "";
            state.openSub = "";
            state.openCurrency = "";
            state.amount = seed.amount;
            state.payee = seed.payee;
            state.narrative = seed.narration;
            state.from = seed.from_account;
            state.to = seed.to_account;
            // The postings list when the entry's postings can
            // be offered as parts; verbatim otherwise.
            state.postings = seed.postings ?? null;
            state.rawPostings =
              seed.postings == null
                ? (seed.raw_postings ?? null)
                : null;
          }
          state.flag = seed.flag || "*";
          state.suffix = seed.suffix || "";
          state.otherMeta = seed.other_meta ?? [];
          state.plaidLines = (seed.plaid_lines ?? []).join("\n");
          state.stashDocs = seed.stash_docs ?? null;
          state.removed = new Set();
          state.added = [];
          state.order = (seed.docs ?? []).map(
            (d) => d.path ?? d.value,
          );
          state.docStyle = {};
          for (const d of seed.docs ?? []) {
            state.docStyle[d.path ?? d.value] = d.style;
          }
        } else {
          state.editMode = false;
          state.openMode = false;
          state.balanceMode = false;
          state.balanceAccount = "";
          const parts = parseFileParts(p);
          const src = document.querySelector(".bp-bulk-book");
          state.book =
            parts.book ||
            (src instanceof HTMLSelectElement ? src.value : "");
          // A statement filed under an account's own folder
          // (f/<book>/<AccountLeaf>/...) names its account:
          // prefill the balance account with the book's
          // account whose last part is that folder, when
          // exactly one matches.
          {
            const seg = (p ?? "").split("/");
            if (seg[0] === "f" && seg.length > 3) {
              const matches = datalistOptions(
                `bp-accounts-${state.book}`,
              ).filter(
                (a) => a.split(":").pop() === seg[2],
              );
              if (matches.length === 1) {
                state.balanceAccount = matches[0];
              }
            }
          }
          state.date = parts.date;
          state.amount = parts.amount;
          state.payee = parts.payee;
          // The narrative starts as the file's own narrative,
          // exactly as it stands in the filename; the
          // narrative buttons reshape it from there.
          state.narrative = parts.narrative.replace(/_/g, " ");
          state.from = "";
          state.to = "";
          // A Transfer whose narrative is xToY names its two
          // accounts by their last part (Dpos1806ToMain3288):
          // prefill From with the book's account ending in x
          // and To with the one ending in y, when each matches
          // exactly one account.
          if (state.payee === "Transfer") {
            const tm = squash(state.narrative).match(/^(.+?)To(.+)$/);
            if (tm) {
              const list = document.getElementById(
                `bp-accounts-${state.book}`,
              );
              const accounts = list
                ? [...list.querySelectorAll("option")].map(
                    (o) => o.value,
                  )
                : [];
              const byLastPart = (seg) => {
                const hits = accounts.filter(
                  (a) => (a.split(":").pop() ?? "") === seg,
                );
                return hits.length === 1 ? hits[0] : "";
              };
              state.from = byLastPart(tm[1]);
              state.to = byLastPart(tm[2]);
            }
          }
          state.flag = "*";
          state.suffix = "";
          state.otherMeta = [];
          state.plaidLines = "";
          state.stashDocs = null;
          state.rawPostings = null;
          state.postings = null;
          state.removed = new Set();
          state.added = [];
          state.order = [...getPaths()];
          state.docStyle = {};
        }
        openDoc = null;
        docNarrNext = 1;
        hideViewer();
        renderAll();
        form.hidden = false;
      };
      return { open };
    };
    // The Part-by-Part Editor: one editor section shared by
    // creating an entry (from one file, or from the bulk
    // selection) and editing an existing entry loaded from a
    // diff. The session records what the editor is loaded
    // with -- the files its documents come from, and what its
    // Submit runs -- and the form's closures read the session
    // when Submit is tapped. An edited entry is addressed by
    // the line numbers it was loaded from: the save overwrites
    // exactly those lines, guarded by the original text.
    const editorForm = document.getElementById("bp-editor");
    const editorSection = document.getElementById("bp-editor-section");
    const editorNote = document.getElementById("bp-editor-note");
    const editorSession = { paths: [], run: null, stash: "" };
    const closePartEditor = () => {
      if (editorForm instanceof HTMLElement) editorForm.hidden = true;
      if (editorSection instanceof HTMLElement) {
        editorSection.hidden = true;
      }
      editorSession.paths = [];
      editorSession.run = null;
      editorSession.stash = "";
    };
    const partEditor = setupCreateForm(
      editorForm,
      () => editorSession.paths,
      closePartEditor,
      (payload) => {
        editorSession.run?.(payload);
      },
      () => editorSession.stash,
    );
    // The editor section is a single shared node; move it
    // directly under the button row that triggered it
    // (Marvin, 2026-12-18) instead of leaving it at the top
    // of the page, far from the button. Entry-edit buttons
    // live inside a diff preview, so their anchor is that
    // preview: the editor lands right under it.
    const loadPartEditor = (
      paths,
      note,
      run,
      seed,
      stashHash,
      anchor,
    ) => {
      if (
        anchor instanceof Element &&
        editorSection instanceof HTMLElement
      ) {
        anchor.after(editorSection);
      }
      editorSession.paths = [...paths];
      editorSession.run = run;
      editorSession.stash = stashHash ?? "";
      partEditor?.open(seed ? "" : paths[0], seed);
      if (editorNote) editorNote.textContent = note;
      if (editorSection instanceof HTMLElement) {
        editorSection.hidden = false;
      }
      if (editorForm instanceof HTMLElement) {
        editorForm.scrollIntoView({ block: "start" });
      }
    };
    if (bulkRenameForm instanceof HTMLElement) {
      wirePayeeList(
        bulkRenameForm.querySelector(".bp-bulk-book"),
        bulkRenameForm.querySelector(".bp-bulk-payee"),
      );
      wireNarrativeList(
        bulkRenameForm.querySelector(".bp-bulk-book"),
        bulkRenameForm.querySelector(".bp-bulk-payee"),
        bulkRenameForm.querySelector(".bp-bulk-narrative"),
      );
      bulkRenameForm
        .querySelector(".bp-cancel")
        ?.addEventListener("click", hideBulkForms);
      bulkRenameForm
        .querySelector(".bp-submit")
        ?.addEventListener("click", () => {
          const book = bulkRenameForm.querySelector(".bp-bulk-book");
          const dateInput = bulkRenameForm.querySelector(".bp-bulk-date");
          const payee = bulkRenameForm.querySelector(".bp-bulk-payee");
          const amount = bulkRenameForm.querySelector(".bp-bulk-amount");
          const narrative =
            bulkRenameForm.querySelector(".bp-bulk-narrative");
          const paths = selectedPaths();
          // A part applies only when something is entered in it;
          // blank parts keep each file's own value.
          if (book instanceof HTMLSelectElement && paths.length) {
            runBulkOp(
              "bulk-rename",
              {
                paths,
                book: book.value,
                date:
                  dateInput instanceof HTMLInputElement
                    ? dateInput.value.trim()
                    : "",
                payee:
                  payee instanceof HTMLInputElement ? payee.value.trim() : "",
                amount:
                  amount instanceof HTMLInputElement
                    ? amount.value.trim()
                    : "",
                narrative:
                  narrative instanceof HTMLInputElement
                    ? narrative.value.trim()
                    : "",
              },
              `Renaming ${paths.length} files…`,
            );
          }
        });
    }
    if (bulkMoveForm instanceof HTMLElement) {
      bulkMoveForm
        .querySelector(".bp-cancel")
        ?.addEventListener("click", hideBulkForms);
      bulkMoveForm
        .querySelector(".bp-submit")
        ?.addEventListener("click", () => {
          const target = bulkMoveForm.querySelector(".bp-move-select");
          const paths = selectedPaths();
          if (
            target instanceof HTMLSelectElement &&
            target.value &&
            paths.length
          ) {
            runBulkOp(
              "bulk-move",
              { paths, target: target.value },
              `Moving ${paths.length} files…`,
            );
          }
        });
    }
    refreshBulk();

    for (const file of document.querySelectorAll(".bp-file")) {
      if (!(file instanceof HTMLElement)) continue;
      const head = file.querySelector(".bp-file-head");
      if (!head) continue;
      const kind = file.dataset.kind ?? "text";
      const path = file.dataset.path ?? "";
      const stagedCard = file.dataset.staged === "1";
      // Per-file actions for non-.bean files (the server renders the
      // links and forms only for those): delete asks for a
      // confirmation, rename and move open a small inline form with
      // Submit and Cancel buttons. On success the page reloads.
      const renameForm = file.querySelector(".bp-rename-form");
      const moveForm = file.querySelector(".bp-move-form");
      // Every unstaged card carries its own stash button and
      // form (.bean cards 2026-12-12, since they have no bulk
      // checkbox; all unstaged files 2026-12-13, so one file
      // can be stashed without selecting it in the bulk bar).
      // Same form and endpoint as the bulk bar, working-tree
      // content (unstaged: true), this file only.
      const fileStashForm = file.querySelector(".bp-file-stash-form");
      const fileStashWired = fileStashForm
        ? wireStashForm(fileStashForm, () => [path], true)
        : null;
      // Like BranchReview's comment box: iOS Safari has no textarea
      // resize handle, so grow the rename box to fit the (possibly
      // wrapped) path as it is shown and edited.
      const autogrow = (ta) => {
        ta.style.height = "auto";
        ta.style.height = `${ta.scrollHeight + 2}px`;
      };
      const entryPanel = file.querySelector(".bp-entry-panel");
      // The card's action buttons stay hidden until the card
      // is expanded (the same tap that opens the preview),
      // like the stash cards' buttons (Marvin, 2026-12-13).
      // Collapsing hides the buttons and any open form.
      const cardActions = head.querySelector(".bp-actions");
      const cardChevron = head.querySelector(".bp-card-chevron");
      const setCardOpen = (open) => {
        if (cardActions instanceof HTMLElement)
          cardActions.hidden = !open;
        if (cardChevron) cardChevron.textContent = open ? "▾" : "▸";
        if (!open) hideForms();
      };
      const hideForms = () => {
        if (renameForm instanceof HTMLElement) renameForm.hidden = true;
        if (moveForm instanceof HTMLElement) moveForm.hidden = true;
        if (fileStashForm instanceof HTMLElement)
          fileStashForm.hidden = true;
        if (entryPanel instanceof HTMLElement) entryPanel.hidden = true;
      };
      // "add to entry": list the branch's changed entries in
      // the card's panel; tapping one appends this file to
      // that entry as its next doc-n line.
      const toggleEntryPanel = () => {
        if (!(entryPanel instanceof HTMLElement)) return;
        if (!entryPanel.hidden) {
          entryPanel.hidden = true;
          return;
        }
        entryPanel.hidden = false;
        entryPanel.textContent = "Loading entries…";
        ctx.api
          .post("entry-candidates", {})
          .then((res) => {
            entryPanel.replaceChildren();
            if (!res.ok) {
              entryPanel.textContent =
                res.error ?? "Could not load the entries.";
              return;
            }
            const cands = res.candidates ?? [];
            if (!cands.length) {
              entryPanel.textContent =
                "No changed entries to add it to — an entry appears here once it is added or changed on this branch.";
              return;
            }
            const head = document.createElement("div");
            head.className = "bp-meta";
            head.textContent = "Add this document to:";
            entryPanel.append(head);
            for (const cand of cands) {
              const row = document.createElement("button");
              row.type = "button";
              row.className = "bp-doc-op bp-entry-cand";
              row.textContent = `${cand.date} ${cand.payee}${cand.narrative ? ` "${cand.narrative}"` : ""} — ${cand.bean_path}${cand.staged ? " (staged)" : ""}`;
              row.addEventListener("click", () => {
                const restoreBusy = busy(row);
                if (!restoreBusy) return;
                ctx.api
                  .post("entry-add-doc", {
                    bean_path: cand.bean_path,
                    entry_id: cand.entry_id,
                    staged: cand.staged,
                    doc_path: path,
                  })
                  .then((res2) => {
                    if (res2.ok) {
                      refreshNest();
                    } else {
                      restoreBusy();
                      say(
                        res2.error ?? "Could not add the document.",
                        true,
                      );
                    }
                  })
                  .catch(() => {
                    restoreBusy();
                    say("Could not add the document.", true);
                  });
              });
              entryPanel.append(row);
            }
          })
          .catch(() => {
            entryPanel.textContent = "Could not load the entries.";
          });
      };
      // Rename by parts: the form breaks the target into entity,
      // date, amount, payee and narrative, prefilled from the
      // current name when it follows the convention (or from a
      // scan's embedded date), and recomposes the target path in
      // the box below as the parts are edited. The box itself
      // stays directly editable for anything the parts do not fit.
      const partsTa =
        renameForm instanceof HTMLElement
          ? renameForm.querySelector(".bp-rename-input")
          : null;
      const partBook = renameForm?.querySelector(".bp-part-book");
      const partDate = renameForm?.querySelector(".bp-part-date");
      const partAmount = renameForm?.querySelector(".bp-part-amount");
      const partPayee = renameForm?.querySelector(".bp-part-payee");
      const partNarrative = renameForm?.querySelector(".bp-part-narrative");
      const extOf = (p) => {
        const base = p.split("/").pop() ?? "";
        const dot = base.lastIndexOf(".");
        return dot > 0 ? base.slice(dot) : "";
      };
      // Extensions are normalized when a name is composed:
      // lower case, and .jpg preferred over .jpeg.
      const normExt = (e) => {
        const lower = e.toLowerCase();
        return lower === ".jpeg" ? ".jpg" : lower;
      };
      const composeTarget = () => {
        if (!(partsTa instanceof HTMLTextAreaElement)) return;
        const book =
          partBook instanceof HTMLSelectElement ? partBook.value : "";
        const date =
          partDate instanceof HTMLInputElement ? partDate.value.trim() : "";
        const amount =
          partAmount instanceof HTMLInputElement
            ? partAmount.value.trim()
            : "";
        const payee =
          partPayee instanceof HTMLInputElement
            ? partPayee.value.replace(/\s+/g, "")
            : "";
        const narrative =
          partNarrative instanceof HTMLInputElement
            ? partNarrative.value.replace(/\s+/g, "")
            : "";
        const rawExt = extOf(path);
        const ext = normExt(rawExt);
        const base = path.split("/").pop() ?? "";
        const stem = rawExt ? base.slice(0, -rawExt.length) : base;
        // An amount is written with two decimals: an integer
        // gains ".00", and a blank amount is 0.00.
        const amountText =
          amount === ""
            ? "0.00"
            : Number.isFinite(Number(amount))
              ? Number(amount).toFixed(2)
              : amount;
        if (date && (payee || narrative)) {
          // The narrative is optional, and so is the payee: the
          // name is built from whichever parts are present, and
          // without a payee the file keeps its current folder.
          const segments = [`${date}_$${amountText}`];
          if (payee) segments.push(payee);
          if (narrative) segments.push(narrative);
          // The t folder is a special case: the entity "t"
          // keeps the file in t/ itself, flat -- the payee
          // stays a name segment, not a folder.
          const folder =
            book === "t"
              ? "t/"
              : payee
                ? `f/${book}/${payee}/`
                : path.slice(0, path.lastIndexOf("/") + 1);
          partsTa.value = `${folder}${segments.join("_")}${ext}`;
        } else if (payee) {
          partsTa.value =
            book === "t"
              ? `t/${stem}${ext}`
              : `f/${book}/${payee}/${stem}${ext}`;
        } else {
          return;
        }
        autogrow(partsTa);
      };
      // The name parts (date, amount, payee, narrative) a
      // path's name carries, parsed the same way for the file
      // being renamed and for a file picked to copy parts
      // from. The payee is presumed to be the folder the file
      // sits in when its name does not carry one.
      const parseNameParts = (p) => {
        const base = p.split("/").pop() ?? "";
        const ext = extOf(p);
        const stem = ext ? base.slice(0, -ext.length) : base;
        const parts = { date: "", amount: "", payee: "", narrative: "" };
        const m = stem.match(
          /^(\d{4}-\d{2}-\d{2})_\$([0-9]+(?:\.[0-9]{2})?)_(.+)$/,
        );
        if (m) {
          parts.date = m[1];
          parts.amount = m[2];
          const rest = m[3].split("_");
          parts.payee = rest[0] ?? "";
          parts.narrative = rest.slice(1).join("_");
        } else {
          const dm = stem.match(/(\d{4})-(\d{2})-(\d{2})/);
          if (dm) parts.date = `${dm[1]}-${dm[2]}-${dm[3]}`;
        }
        const seg = p.split("/");
        if (!parts.payee && seg[0] === "f" && seg.length >= 4) {
          parts.payee = seg[seg.length - 2];
        }
        return parts;
      };
      // Copy-parts state: each part shows either the file's
      // own (original) value or the picked file's value, and
      // its toggle button swaps between the two.
      let origParts = { date: "", amount: "", payee: "", narrative: "" };
      let altParts = null;
      const partSource = {
        date: "orig",
        amount: "orig",
        payee: "orig",
        narrative: "orig",
      };
      const toggleButtons =
        renameForm instanceof HTMLElement
          ? [...renameForm.querySelectorAll(".bp-part-toggle")]
          : [];
      const setPart = (part) => {
        const input =
          part === "date"
            ? partDate
            : part === "amount"
              ? partAmount
              : part === "payee"
                ? partPayee
                : partNarrative;
        if (input instanceof HTMLInputElement) {
          input.value =
            partSource[part] === "alt" && altParts
              ? altParts[part]
              : origParts[part];
        }
      };
      for (const btn of toggleButtons) {
        if (!(btn instanceof HTMLButtonElement)) continue;
        btn.addEventListener("click", () => {
          const part = btn.dataset.part ?? "";
          if (!altParts || !(part in partSource)) return;
          partSource[part] = partSource[part] === "alt" ? "orig" : "alt";
          btn.classList.toggle("bp-alt", partSource[part] === "alt");
          setPart(part);
          composeTarget();
        });
      }
      const initParts = () => {
        const parts = parseNameParts(path);
        if (partDate instanceof HTMLInputElement)
          partDate.value = parts.date;
        if (partAmount instanceof HTMLInputElement)
          partAmount.value = parts.amount;
        const seg = path.split("/");
        if (
          partBook instanceof HTMLSelectElement &&
          seg[0] === "f" &&
          seg[1]
        ) {
          partBook.value = seg[1];
        }
        if (partBook instanceof HTMLSelectElement && seg[0] === "t") {
          partBook.value = "t";
        }
        if (partPayee instanceof HTMLInputElement)
          partPayee.value = parts.payee;
        if (partNarrative instanceof HTMLInputElement)
          partNarrative.value = parts.narrative;
        origParts = { ...parts };
        for (const part of Object.keys(partSource)) {
          partSource[part] = "orig";
        }
        for (const btn of toggleButtons) {
          btn.classList.remove("bp-alt");
        }
        wirePayeeList(partBook, partPayee);
        wireNarrativeList(partBook, partPayee, partNarrative);
      };
      // The "copy parts from another file" picker: choosing a
      // file loads its parts as the toggles' other value and
      // enables the toggle buttons.
      const pickPanel =
        renameForm instanceof HTMLElement
          ? renameForm.querySelector(".bp-picker")
          : null;
      const pickName =
        renameForm instanceof HTMLElement
          ? renameForm.querySelector(".bp-pick-name")
          : null;
      let pickerWired = false;
      renameForm
        ?.querySelector(".bp-pick-open")
        ?.addEventListener("click", () => {
          if (!(pickPanel instanceof HTMLElement)) return;
          pickPanel.hidden = !pickPanel.hidden;
          if (pickPanel.hidden || pickerWired) return;
          pickerWired = true;
          wireFilePicker(renameForm, (picked) => {
            altParts = parseNameParts(picked);
            if (pickName instanceof HTMLElement) {
              pickName.textContent = picked;
            }
            for (const btn of toggleButtons) {
              if (btn instanceof HTMLButtonElement) btn.disabled = false;
            }
            for (const part of Object.keys(partSource)) {
              if (partSource[part] === "alt") setPart(part);
            }
            pickPanel.hidden = true;
            composeTarget();
          });
        });

      if (renameForm instanceof HTMLElement) {
        wirePayeeList(partBook, partPayee);
        wireNarrativeList(partBook, partPayee, partNarrative);
        for (const el of renameForm.querySelectorAll(
          ".bp-part-date, .bp-part-amount, .bp-part-payee, .bp-part-narrative",
        )) {
          el.addEventListener("input", composeTarget);
        }
        if (partBook instanceof HTMLSelectElement) {
          partBook.addEventListener("change", composeTarget);
        }
      }
      const runFileOp = (endpoint, payload, busyText, el) => {
        const restoreBusy = busy(el);
        if (!restoreBusy) return;
        say(busyText);
        ctx.api
          .post(endpoint, payload)
          .then((res) => {
            if (res.ok) {
              refreshNest();
            } else {
              restoreBusy();
              say(res.error ?? "Operation failed.", true);
            }
          })
          .catch(() => {
            restoreBusy();
            say("Operation failed.", true);
          });
      };
      for (const link of file.querySelectorAll(".bp-act")) {
        if (!(link instanceof HTMLElement)) continue;
        link.addEventListener("click", (event) => {
          // Keep the file head's viewer toggle out of this.
          const act = link.dataset.act;
          if (act === "download") {
            // The anchor's own href + download attribute do
            // the work; just keep the head's toggle out.
            event.stopPropagation();
            return;
          }
          event.preventDefault();
          event.stopPropagation();
          if (act === "delete") {
            if (window.confirm(`Delete ${path} from this branch?`)) {
              runFileOp("file-delete", { path }, `Deleting ${path}…`, link);
            }
          } else if (act === "rename") {
            hideForms();
            if (renameForm instanceof HTMLElement) {
              renameForm.hidden = false;
              initParts();
              const ta = renameForm.querySelector("textarea");
              if (ta instanceof HTMLTextAreaElement) {
                // The form was hidden, so any earlier measurement is
                // stale; size the box to the wrapped path now.
                autogrow(ta);
                ta.focus();
              }
            }
          } else if (act === "move") {
            hideForms();
            if (moveForm instanceof HTMLElement) moveForm.hidden = false;
          } else if (act === "create-entry") {
            hideForms();
            loadPartEditor(
              [path],
              "Files the document under the entry's canonical name and appends the entry to the entity's bean file for the date's year. From is charged the amount and To is credited it; leave both unset for an entry with no postings yet.",
              (payload) =>
                payload.kind === "balance"
                  ? runFileOp(
                      "create-balance",
                      {
                        paths: payload.paths,
                        book: payload.book,
                        date: payload.date,
                        amount: payload.amount,
                        account: payload.balance_account,
                      },
                      `Creating a balance entry for ${path}…`,
                    )
                  : runFileOp(
                      "create-entry",
                      payload,
                      `Creating an entry for ${path}…`,
                    ),
              undefined,
              undefined,
              head,
            );
          } else if (act === "add-to-entry") {
            hideForms();
            toggleEntryPanel();
          } else if (act === "submit") {
            if (
              window.confirm(
                `Submit ${path} to Muse to decipher and place it?`,
              )
            ) {
              runFileOp("file-submit", { path }, `Submitting ${path}…`, link);
            }
          } else if (act === "stash") {
            hideForms();
            openStashForm(fileStashForm, fileStashWired);
          } else if (act === "stage") {
            runFileOp("stage", { paths: [path] }, `Staging ${path}…`, link);
          } else if (act === "unstage") {
            runFileOp(
              "unstage",
              { paths: [path] },
              `Unstaging ${path}…`,
              link,
            );
          }
        });
      }
      if (renameForm instanceof HTMLElement) {
        renameForm
          .querySelector(".bp-cancel")
          ?.addEventListener("click", hideForms);
        const renameTa = renameForm.querySelector(".bp-rename-input");
        if (renameTa instanceof HTMLTextAreaElement) {
          renameTa.addEventListener("input", () => autogrow(renameTa));
        }
        renameForm
          .querySelector(".bp-submit")
          ?.addEventListener("click", () => {
            // A path is a single line: drop any line breaks the
            // multiline box may have picked up.
            const newPath =
              renameTa instanceof HTMLTextAreaElement
                ? renameTa.value.replace(/[\r\n]+/g, "").trim()
                : "";
            if (newPath) {
              runFileOp(
                "file-rename",
                { path, new_path: newPath },
                `Renaming ${path}…`,
              );
            }
          });
      }
      if (moveForm instanceof HTMLElement) {
        moveForm
          .querySelector(".bp-cancel")
          ?.addEventListener("click", hideForms);
        moveForm
          .querySelector(".bp-submit")
          ?.addEventListener("click", () => {
            const target = moveForm.querySelector(".bp-move-select");
            if (target instanceof HTMLSelectElement && target.value) {
              runFileOp(
                "file-move",
                { path, target: target.value },
                `Moving ${path}…`,
              );
            }
          });
      }
      if (kind === "pdf" || kind === "image") {
        // Non-text files render inline; the bytes load on first open.
        const media = file.querySelector(".bp-media");
        if (!(media instanceof HTMLElement)) continue;
        head.addEventListener("click", () => {
          if (!media.hidden) {
            media.hidden = true;
            setCardOpen(false);
            return;
          }
          media.hidden = false;
          setCardOpen(true);
          if (!media.getAttribute("src")) {
            media.setAttribute(
              "src",
              `file?path=${encodeURIComponent(path)}${stagedCard ? "&staged=1" : ""}`,
            );
          }
        });
        continue;
      }
      if (kind === "other") {
        // Not renderable in the page: offer the file as a download.
        const box = file.querySelector(".bp-download");
        if (!(box instanceof HTMLElement)) continue;
        head.addEventListener("click", () => {
          box.hidden = !box.hidden;
          setCardOpen(!box.hidden);
        });
        continue;
      }
      const pre = file.querySelector("pre");
      if (!pre) continue;
      head.addEventListener("click", () => {
        if (!pre.hidden) {
          pre.hidden = true;
          setCardOpen(false);
          return;
        }
        pre.hidden = false;
        setCardOpen(true);
        if (pre.dataset.loaded) return;
        pre.textContent = "Loading…";
        ctx.api
          .get("diff", {
            path: file.dataset.path ?? "",
            ...(stagedCard ? { staged: "1" } : {}),
          })
          .then((res) => {
            pre.dataset.loaded = "1";
            pre.textContent = "";
            if (!res.ok) {
              pre.textContent = res.error ?? "Diff failed.";
              return;
            }
            // Render the diff as rows with a line-number gutter, so
            // every code line is indented past the numbers. Context
            // and added lines exist in the current file: their
            // new-file numbers (tracked from the @@ hunk headers)
            // link to fava's editor at that line for .bean files --
            // under a ledger that includes the file, since the editor
            // can only open files in its own ledger's source list: a
            // yearly file's own ledger, an Accounts file's book ledger
            // for the current year, otherwise the ledger this page
            // belongs to. Removed lines have no number.
            const stem = /^b\/([a-z]{2}\d+)\.bean$/.exec(path);
            const acct = /^b\/([a-z]{2})Accounts\.bean$/.exec(path);
            let editorBase = "../../editor/";
            if (stem) {
              editorBase = `/${stem[1]}/editor/`;
            } else if (acct) {
              const yy = String(new Date().getFullYear()).slice(2);
              editorBase = `/${acct[1]}${yy}/editor/`;
            }
            const linkable =
              path.endsWith(".bean") && typeof res.abspath === "string";
            const addRow = (number, cls, text) => {
              const row = document.createElement("span");
              row.className = "bp-row";
              const gutter = document.createElement(
                linkable && number !== null ? "a" : "span",
              );
              gutter.className = "bp-lno";
              if (number !== null) {
                gutter.textContent = String(number);
                if (linkable) {
                  gutter.setAttribute(
                    "href",
                    `${editorBase}?file_path=${encodeURIComponent(res.abspath)}&line=${number}`,
                  );
                  // data-remote keeps fava's router from intercepting
                  // the click: on an in-app navigation the editor
                  // fetches the source through the CURRENT ledger's
                  // API, which fails (blank page) for any file that
                  // ledger does not include. A full page load boots
                  // the editor under the link's own ledger instead.
                  gutter.setAttribute("data-remote", "");
                }
              }
              const code = document.createElement("span");
              code.className = cls ? `bp-code ${cls}` : "bp-code";
              code.textContent = text;
              row.append(gutter, code);
              pre.appendChild(row);
            };
            // Entry markers in a bean file's diff: a button row
            // under each changed entry, with no line number --
            // the gutter pauses there and resumes after it.
            // Edit loads the entry into the Part-by-Part
            // Editor section; undo reverses just that entry's
            // change in this layer (the staged index, or the
            // working tree); on an unstaged card, stage applies
            // just that entry's change to the index.
            const addEntryRow = (marker) => {
              const row = document.createElement("span");
              row.className = "bp-row";
              const gutter = document.createElement("span");
              gutter.className = "bp-lno";
              const code = document.createElement("span");
              code.className = "bp-code";
              if (
                marker.change !== "removed" &&
                (marker.kind === "transaction" ||
                  marker.kind === "open")
              ) {
                const editBtn = document.createElement("button");
                editBtn.type = "button";
                editBtn.className = "bp-doc-op";
                editBtn.textContent = "edit";
                editBtn.addEventListener("click", (event) => {
                  event.preventDefault();
                  event.stopPropagation();
                  say("Loading the entry…");
                  ctx.api
                    .post("entry-get", {
                      path,
                      entry_id: marker.id,
                      staged: stagedCard,
                    })
                    .then((res2) => {
                      if (!res2.ok) {
                        say(
                          res2.error ?? "Could not load the entry.",
                          true,
                        );
                        return;
                      }
                      say("");
                      const seedItems = (res2.docs ?? []).map(
                        (d) => d.path ?? d.value,
                      );
                      loadPartEditor(
                        seedItems,
                        `Editing the ${stagedCard ? "staged" : "unstaged"} entry from ${path}, lines ${res2.start_line}–${res2.end_line}. Saving overwrites those lines.`,
                        (payload) => {
                          if (res2.kind === "open") {
                            runFileOp(
                              "open-edit",
                              {
                                path,
                                entry_id: marker.id,
                                staged: stagedCard,
                                start_line: res2.start_line,
                                end_line: res2.end_line,
                                original_block: res2.original_block,
                                date: payload.date,
                                account: payload.open_account,
                                currency: payload.open_currency,
                                docs: payload.docs ?? [],
                              },
                              "Saving the entry…",
                            );
                            return;
                          }
                          runFileOp(
                            "entry-edit",
                            {
                              path,
                              entry_id: marker.id,
                              staged: stagedCard,
                              start_line: res2.start_line,
                              end_line: res2.end_line,
                              original_block: res2.original_block,
                              date: payload.date,
                              payee: payload.payee,
                              narrative: payload.narrative,
                              amount: payload.amount,
                              from_account: payload.from_account,
                              to_account: payload.to_account,
                              docs: payload.docs ?? [],
                              postings: payload.postings ?? null,
                              plaid_lines: payload.plaid_lines ?? "",
                            },
                            "Saving the entry…",
                          );
                        },
                        res2,
                        undefined,
                        pre,
                      );
                    })
                    .catch(() => {
                      say("Could not load the entry.", true);
                    });
                });
                code.append(editBtn, document.createTextNode(" "));
              }
              const undoBtn = document.createElement("button");
              undoBtn.type = "button";
              undoBtn.className = "bp-doc-op";
              undoBtn.textContent = "undo";
              undoBtn.addEventListener("click", (event) => {
                event.preventDefault();
                event.stopPropagation();
                if (
                  window.confirm(
                    "Undo this entry's change? Only this entry is reversed.",
                  )
                ) {
                  runFileOp(
                    "entry-undo",
                    { path, entry_id: marker.id, staged: stagedCard },
                    "Undoing the entry…",
                    undoBtn,
                  );
                }
              });
              code.append(undoBtn);
              if (!stagedCard) {
                const stageBtn = document.createElement("button");
                stageBtn.type = "button";
                stageBtn.className = "bp-doc-op";
                stageBtn.textContent = "stage";
                stageBtn.addEventListener("click", (event) => {
                  event.preventDefault();
                  event.stopPropagation();
                  runFileOp(
                    "entry-stage",
                    { path, entry_id: marker.id },
                    "Staging the entry…",
                    stageBtn,
                  );
                });
                code.append(document.createTextNode(" "), stageBtn);
              }
              row.append(gutter, code);
              pre.appendChild(row);
            };
            const lines = (res.diff || "(no diff)").split("\n");
            let newLine = 0;
            lines.forEach((line, idx) => {
              if (line === "" && idx === lines.length - 1) return;
              if (line.startsWith("\x01ENTRY\t")) {
                let marker = null;
                try {
                  marker = JSON.parse(line.slice(7));
                } catch {
                  marker = null;
                }
                if (marker) {
                  addEntryRow(marker);
                  return;
                }
              }
              if (line.startsWith("@@")) {
                const m = /\+(\d+)/.exec(line);
                if (m) newLine = parseInt(m[1], 10);
                addRow(null, "bp-hdr", line);
              } else if (line.startsWith("+") && !line.startsWith("+++")) {
                addRow(newLine, "bp-add", line);
                newLine += 1;
              } else if (line.startsWith("-") && !line.startsWith("---")) {
                addRow(null, "bp-del", line);
              } else if (line.startsWith(" ")) {
                addRow(newLine, "", line);
                newLine += 1;
              } else {
                addRow(null, "bp-hdr", line);
              }
            });
          })
          .catch(() => {
            pre.textContent = "Diff failed.";
          });
      });
    }
    };
    initNest();
  },
};
