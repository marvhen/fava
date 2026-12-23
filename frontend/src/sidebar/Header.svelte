<script lang="ts">
  import { onMount } from "svelte";

  import { keyboard_shortcut } from "../keyboard-shortcuts.ts";
  import { router } from "../router.ts";
  import { ledger_data } from "../stores/index.ts";
  import { ledger_title } from "../stores/options.ts";
  import FilterForm from "./FilterForm.svelte";
  import HeaderIcon from "./HeaderIcon.svelte";
  import PageTitle from "./PageTitle.svelte";
  import { has_changes } from "./page-title.ts";

  let other_ledgers = $derived($ledger_data.other_ledgers);
  let has_dropdown = $derived(other_ledgers.length);

  // The books' current branch, from the Nest
  // extension: shown as a plain link before the book title,
  // with a dropdown to switch branches, like the book title's.
  let branch = $state("");
  let branch_url = $state("");
  let branch_base = $state("");
  let branches = $state<string[]>([]);
  let branch_worktrees = $state<Record<string, string>>({});
  let current_deletable = $state(false);
  let menu_open = $state(false);
  let busy = $state(false);
  function refresh_branch() {
    const segment = window.location.pathname.split("/")[1] || "";
    const bases: string[] = [];
    if (segment) bases.push(`/${segment}/extension/Nest/`);
    if (!bases.includes("/branch-review/extension/Nest/")) {
      bases.push("/branch-review/extension/Nest/");
    }
    const attempt = (idx: number): Promise<void> => {
      if (idx >= bases.length) return Promise.resolve();
      return fetch(bases[idx] + "current")
        .then((res) => {
          if (!res.ok) throw new Error("unavailable");
          return res.json();
        })
        .then(
          (data: {
            branch?: string;
            branches?: string[];
            branch_worktrees?: Record<string, string>;
            current_deletable?: boolean;
          }) => {
            if (data.branch) {
              branch = data.branch;
              branch_base = bases[idx];
              branch_url = bases[idx];
              if (data.branches) branches = data.branches;
              if (data.branch_worktrees)
                branch_worktrees = data.branch_worktrees;
              current_deletable = !!data.current_deletable;
            }
          },
        )
        .catch(() => attempt(idx + 1));
    };
    void attempt(0);
  }
  function toggle_menu(event: MouseEvent) {
    event.preventDefault();
    if (busy) return;
    menu_open = !menu_open;
    if (menu_open) refresh_branch();
  }
  // Busy spinner on the branch link while a switch/create/
  // delete runs and the page reloads (Marvin, 2026-12-23).
  // Plain DOM so the same code patches into the built
  // bundle; hidden again on error (success reloads).
  function show_branch_busy(on: boolean) {
    const link = document.querySelector(".branch-link");
    if (!link) return;
    link.querySelector(".branch-busy-spinner")?.remove();
    if (!on) return;
    if (!document.getElementById("branch-busy-style")) {
      const style = document.createElement("style");
      style.id = "branch-busy-style";
      style.textContent =
        "@keyframes branch-busy-spin { to { transform: rotate(360deg); } }" +
        ".branch-busy-spinner { display: inline-block; width: 0.8em; height: 0.8em; margin-left: 0.45em; vertical-align: -0.1em; border: 2px solid currentColor; border-top-color: transparent; border-radius: 50%; animation: branch-busy-spin 0.8s linear infinite; }";
      document.head.appendChild(style);
    }
    const spinner = document.createElement("span");
    spinner.className = "branch-busy-spinner";
    spinner.setAttribute("aria-hidden", "true");
    link.appendChild(spinner);
  }
  function switch_to(name: string) {
    if (busy || name === branch) return;
    busy = true;
    show_branch_busy(true);
    fetch(branch_base + "switch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ branch: name }),
    })
      .then((res) => res.json())
      .then((data: { ok?: boolean; error?: string }) => {
        if (data.ok) {
          window.location.reload();
        } else {
          busy = false; show_branch_busy(false);
          menu_open = false;
          window.alert(data.error || "switch failed");
        }
      })
      .catch(() => {
        busy = false; show_branch_busy(false);
        menu_open = false;
        window.alert("switch failed");
      });
  }
  function create_new() {
    if (busy) return;
    busy = true;
    show_branch_busy(true);
    fetch(branch_base + "create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    })
      .then((res) => res.json())
      .then((data: { ok?: boolean; error?: string }) => {
        if (data.ok) {
          window.location.reload();
        } else {
          busy = false; show_branch_busy(false);
          menu_open = false;
          window.alert(data.error || "create failed");
        }
      })
      .catch(() => {
        busy = false; show_branch_busy(false);
        menu_open = false;
        window.alert("create failed");
      });
  }
  function delete_current() {
    if (busy) return;
    if (
      !window.confirm(
        `Delete branch ${branch}? It has no commits or changes. ` +
          "If it exists on the remote, it is deleted there too.",
      )
    ) {
      return;
    }
    busy = true;
    show_branch_busy(true);
    fetch(branch_base + "delete-current", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    })
      .then((res) => res.json())
      .then((data: { ok?: boolean; error?: string }) => {
        if (data.ok) {
          window.location.reload();
        } else {
          busy = false; show_branch_busy(false);
          menu_open = false;
          window.alert(data.error || "delete failed");
        }
      })
      .catch(() => {
        busy = false; show_branch_busy(false);
        menu_open = false;
        window.alert("delete failed");
      });
  }
  onMount(() => {
    refresh_branch();
    window.addEventListener("focus", refresh_branch);
    return () => window.removeEventListener("focus", refresh_branch);
  });
</script>

<header>
  <HeaderIcon />
  {#if branch}
    <span class="branch-menu">
      <a class="branch-link" href={branch_url} onclick={toggle_menu}
        >{branch}&nbsp;▾</a
      >
      {#if menu_open}
        <button
          type="button"
          class="branch-backdrop"
          aria-label="Close branch menu"
          onclick={() => (menu_open = false)}
        ></button>
        <div class="branch-list">
          <ul>
            {#each branches as name}
              <li>
                {#if name === branch}
                  <span class="branch-current"
                    >{name} (current){#if branch_worktrees[name]}
                      (in {branch_worktrees[name]}){/if}</span
                  >
                {:else}
                  <a
                    href={branch_url}
                    onclick={(event: MouseEvent) => {
                      event.preventDefault();
                      switch_to(name);
                    }}>{name}{#if branch_worktrees[name]}
                      (in {branch_worktrees[name]}){/if}</a
                  >
                {/if}
              </li>
            {/each}
            <li>
              <a
                href={branch_url}
                onclick={(event: MouseEvent) => {
                  event.preventDefault();
                  create_new();
                }}>{"<create a new branch>"}</a
              >
            </li>
            {#if current_deletable}
              <li>
                <a
                  href={branch_url}
                  onclick={(event: MouseEvent) => {
                    event.preventDefault();
                    delete_current();
                  }}>{"<delete this branch>"}</a
                >
              </li>
            {/if}
            <li>
              <a href={branch_url}>Nest…</a>
            </li>
          </ul>
        </div>
      {/if}
    </span>
  {/if}
  <h1>
    {$ledger_title}{#if has_dropdown}&nbsp;▾{/if}<PageTitle />
    {#if has_dropdown}
      <div class="beancount-files">
        <ul>
          {#each other_ledgers as [name, url] (url)}
            <li>
              <a href={url} data-remote>{name}</a>
            </li>
          {/each}
        </ul>
      </div>
    {/if}
  </h1>
  <button
    type="button"
    hidden={!$has_changes}
    class="reload-page"
    {@attach keyboard_shortcut("r")}
    onclick={router.reload}
  >
    &#8635;
  </button>
  <span class="spacer"></span>
  <FilterForm />
</header>

<style>
  .reload-page {
    color: var(--dark-gray);
    background-color: var(--warning);
  }

  a.branch-link,
  a.branch-link:link,
  a.branch-link:visited {
    color: var(--header-color);
    font-size: 16px;
    text-decoration: none;
    white-space: nowrap;
  }

  .branch-menu {
    position: relative;
  }

  .branch-backdrop {
    position: fixed;
    inset: 0;
    z-index: var(--z-index-floating-ui);
    padding: 0;
    background: transparent;
    border: 0;
  }

  .branch-list {
    position: absolute;
    top: 100%;
    left: 0;
    z-index: var(--z-index-floating-ui);
    width: 20em;
    margin-top: 0.25em;
    color: var(--link-color);
    background-color: var(--background);
    border: 1px solid var(--border);
    box-shadow: var(--box-shadow-dropdown);
  }

  .branch-list ul {
    max-height: 400px;
    margin-bottom: 0;
    overflow-y: auto;
  }

  .branch-list a,
  .branch-list .branch-current {
    display: block;
    padding: 8px 12px 8px 28px;
    cursor: pointer;
  }

  .branch-list a,
  .branch-list a:link,
  .branch-list a:visited {
    color: var(--link-color);
  }

  .branch-list a:hover {
    color: var(--background);
    background-color: var(--link-color);
  }

  .branch-list .branch-current {
    font-weight: bold;
    cursor: default;
  }

  h1 {
    display: inline-block;
    padding: 0.5rem;
    margin: 0;
    overflow: hidden;
    font-size: 16px;
    font-weight: normal;
  }

  a:hover,
  a:link,
  a:visited {
    color: inherit;
  }

  .beancount-files {
    position: absolute;
    z-index: var(--z-index-floating-ui);
    display: none;
    width: 20em;
    margin-top: 0.25em;
    color: var(--link-color);
    background-color: var(--background);
    border: 1px solid var(--border);
    box-shadow: var(--box-shadow-dropdown);
  }

  .beancount-files a {
    display: block;
    padding: 8px 12px 8px 28px;
    cursor: pointer;
  }

  h1:hover .beancount-files {
    display: block;
  }

  .beancount-files ul {
    max-height: 400px;
    margin-bottom: 0;
    overflow-y: auto;
  }

  .beancount-files a:hover {
    color: var(--background);
    background-color: var(--link-color);
  }
</style>
