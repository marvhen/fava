// @ts-check

/** @type import("../../../../frontend/src/extensions").ExtensionModule */
export default {
  onExtensionPageLoad(ctx) {
    const wireStatus = (id, errorClass) => {
      const el = document.getElementById(id);
      return (text, isError) => {
        if (!el) return;
        el.textContent = text;
        el.className = isError ? errorClass : "";
      };
    };

    // Receipt Drop: start the sync, poll until it finishes, reload.
    const saySync = wireStatus("rd-status", "ts-error");
    const runBtn = document.getElementById("rd-run");
    if (runBtn instanceof HTMLButtonElement) {
      runBtn.addEventListener("click", () => {
        runBtn.disabled = true;
        saySync("Starting the sync…");
        ctx.api
          .post("run", {})
          .then((res) => {
            if (!res.ok) {
              saySync(res.error ?? "Could not start the sync.", true);
              runBtn.disabled = false;
              return;
            }
            saySync(
              res.already_running
                ? "A sync is already running…"
                : "Sync running…",
            );
            // Poll the state until the run finishes, then reload so
            // the page shows the new last run and what it copied. The
            // first poll can still see the previous run's idle state,
            // so only accept "not running" from the second poll on.
            let tries = 0;
            const poll = () => {
              ctx.api
                .get("state", {})
                .then((state) => {
                  tries += 1;
                  if ((tries >= 2 && !state.running) || tries > 60) {
                    window.location.reload();
                    return;
                  }
                  window.setTimeout(poll, 2000);
                })
                .catch(() => window.location.reload());
            };
            window.setTimeout(poll, 1500);
          })
          .catch(() => {
            saySync("Could not start the sync.", true);
            runBtn.disabled = false;
          });
      });
    }

    // Booking Flow: record a run request for Muse to pick up.
    const sayFlow = wireStatus("bf-status", "ts-error");
    const bfBtn = document.getElementById("bf-run");
    const bfPhase = document.getElementById("bf-phase");
    if (bfBtn instanceof HTMLButtonElement) {
      bfBtn.addEventListener("click", () => {
        bfBtn.disabled = true;
        if (bfPhase instanceof HTMLSelectElement) bfPhase.disabled = true;
        sayFlow("Sending the request…");
        const phase =
          bfPhase instanceof HTMLSelectElement ? bfPhase.value : "full";
        ctx.api
          .post("bf_run", { phase })
          .then((res) => {
            if (!res.ok) {
              sayFlow(res.error ?? "Could not record the request.", true);
              bfBtn.disabled = false;
              if (bfPhase instanceof HTMLSelectElement)
                bfPhase.disabled = false;
              return;
            }
            sayFlow(
              res.already_requested
                ? "A run is already requested — see Last Manual Request below."
                : "Request recorded.",
            );
            // Reload so the Last Manual Request section shows the
            // new request time.
            window.setTimeout(() => window.location.reload(), 800);
          })
          .catch(() => {
            sayFlow("Could not record the request.", true);
            bfBtn.disabled = false;
            if (bfPhase instanceof HTMLSelectElement)
              bfPhase.disabled = false;
          });
      });
    }
  },
};
