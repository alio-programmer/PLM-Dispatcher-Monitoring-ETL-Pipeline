/* Interactive behaviors: sortable tables, JSON dialog, source switcher, theme override */
(function () {
  "use strict";

  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

  function showToast(message) {
    let el = document.querySelector(".toast");
    if (!el) {
      el = document.createElement("div");
      el.className = "toast";
      el.setAttribute("role", "status");
      el.setAttribute("aria-live", "polite");
      document.body.appendChild(el);
    }
    el.textContent = message;
    el.hidden = false;
    clearTimeout(el._timer);
    el._timer = setTimeout(() => {
      el.hidden = true;
    }, 3200);
  }

  /* 1. Accessible sortable tables */
  function initSortableTable(table) {
    const tbody = table.tBodies[0];
    if (!tbody || !table.tHead) return;
    const status = document.getElementById("table-sort-status");

    function sortBy(button) {
      const th = button.closest("th");
      if (!th) return;
      const direction = th.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
      for (const header of table.tHead.rows[0].cells) {
        header.removeAttribute("aria-sort");
      }
      th.setAttribute("aria-sort", direction);

      const index = th.cellIndex;
      const type = th.dataset.type || "text";
      const factor = direction === "ascending" ? 1 : -1;

      const rows = [...tbody.rows];
      const keyed = rows.map((row) => {
        const cell = row.cells[index];
        const raw = cell ? (cell.dataset.value ?? cell.textContent.trim()) : "";
        return { row, raw };
      });

      keyed.sort((a, b) => {
        if (type === "number") {
          const av = a.raw === "" || a.raw === "N/A" ? Number.NEGATIVE_INFINITY : Number(a.raw);
          const bv = b.raw === "" || b.raw === "N/A" ? Number.NEGATIVE_INFINITY : Number(b.raw);
          if (Number.isNaN(av) && Number.isNaN(bv)) return 0;
          if (Number.isNaN(av)) return 1;
          if (Number.isNaN(bv)) return -1;
          return factor * (av - bv);
        }
        return factor * collator.compare(a.raw, b.raw);
      });

      const reorder = () => {
        for (const item of keyed) {
          if (typeof tbody.moveBefore === "function") {
            tbody.moveBefore(item.row, null);
          } else {
            tbody.appendChild(item.row);
          }
        }
      };
      reorder();

      if (status) {
        status.textContent = `Sorted by ${button.textContent.trim()}, ${direction}, ${rows.length} rows`;
      }
    }

    table.addEventListener("command", (event) => {
      if (event.command === "--sort" && event.source) {
        sortBy(event.source);
      }
    });

    if (!("commandForElement" in HTMLButtonElement.prototype)) {
      for (const button of table.tHead.querySelectorAll('button[command="--sort"]')) {
        button.addEventListener("click", () => sortBy(button));
      }
    }
  }

  /* 2. Theme override (system / light / dark) */
  function initThemeControls() {
    const meta = document.querySelector('meta[name="color-scheme"]');
    const buttons = document.querySelectorAll(".theme-btn[data-theme-choice]");
    if (!meta || !buttons.length) return;

    function getStored() {
      try {
        return localStorage.getItem("color-scheme") || "system";
      } catch {
        return "system";
      }
    }

    function applyTheme(choice, persist = false) {
      const value = choice === "light" || choice === "dark" ? choice : "system";
      const root = document.documentElement;
      root.setAttribute("data-theme-switching", "");
      meta.content = value === "system" ? "light dark" : value;
      if (persist) {
        try {
          if (value === "system") localStorage.removeItem("color-scheme");
          else localStorage.setItem("color-scheme", value);
        } catch {
          // Storage blocked; meta still applies for this session.
        }
      }
      for (const btn of buttons) {
        btn.setAttribute("aria-pressed", String(btn.dataset.themeChoice === value));
      }
      if (window.PLMCharts) window.PLMCharts.renderAll();
      requestAnimationFrame(() => root.removeAttribute("data-theme-switching"));
    }

    applyTheme(getStored(), false);
    for (const btn of buttons) {
      btn.addEventListener("click", () => applyTheme(btn.dataset.themeChoice, true));
    }
    window.addEventListener("storage", (e) => {
      if (e.key === "color-scheme") applyTheme(getStored(), false);
    });
  }

  /* 3. Data-source selector & refresh button */
  function initSourceControls() {
    const select = document.getElementById("source-select");
    if (select) {
      select.addEventListener("change", () => {
        const url = new URL(window.location.href);
        url.searchParams.set("source", select.value);
        // Reset date bounds when switching datasets so different date windows show cleanly.
        url.searchParams.delete("start_date");
        url.searchParams.delete("end_date");
        window.location.assign(url.toString());
      });
    }

    const refreshBtn = document.getElementById("refresh-source-btn");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", async () => {
        const active = refreshBtn.dataset.activeSource || "demo";
        refreshBtn.disabled = true;
        refreshBtn.textContent = "Refreshing…";
        try {
          const resp = await fetch(`/api/refresh?source=${encodeURIComponent(active)}`, {
            method: "POST",
          });
          if (!resp.ok) throw new Error("Refresh failed");
          showToast("Warehouse cache rebuilt idempotently. Reloading…");
          setTimeout(() => window.location.reload(), 450);
        } catch {
          showToast("Could not refresh source. Check server logs.");
          refreshBtn.disabled = false;
          refreshBtn.textContent = "Rebuild cache";
        }
      });
    }
  }

  /* 4. Station strip jump-to-row highlight on Dispatcher Health */
  function initStationJump() {
    const links = document.querySelectorAll(".station-tile[data-highlight-row]");
    if (!links.length) return;
    for (const link of links) {
      link.addEventListener("click", (e) => {
        const targetId = link.dataset.highlightRow;
        const row = targetId ? document.getElementById(targetId) : null;
        if (!row) return;
        e.preventDefault();
        for (const r of document.querySelectorAll(".row-highlight")) {
          r.classList.remove("row-highlight");
        }
        row.classList.add("row-highlight");
        row.scrollIntoView({ behavior: "smooth", block: "center" });
        setTimeout(() => row.classList.remove("row-highlight"), 2800);
      });
    }
  }

  /* 5. Native <dialog> Raw JSON Quarantine Inspector */
  function initJsonInspector() {
    const dialog = document.getElementById("json-inspector");
    if (!dialog) return;
    const fileEl = document.getElementById("dlg-file");
    const rowEl = document.getElementById("dlg-row");
    const runEl = document.getElementById("dlg-run");
    const errEl = document.getElementById("dlg-errors");
    const jsonEl = document.getElementById("dlg-json");
    const closeBtn = document.getElementById("dlg-close");

    document.addEventListener("click", (e) => {
      const trigger = e.target.closest(".inspect-json-btn");
      if (!trigger) return;
      fileEl.textContent = trigger.dataset.file || "";
      rowEl.textContent = trigger.dataset.row || "";
      runEl.textContent = trigger.dataset.run || "";
      errEl.textContent = trigger.dataset.errors || "";
      const raw = trigger.dataset.raw || "";
      try {
        const parsed = JSON.parse(raw);
        jsonEl.textContent = typeof parsed === "string" ? parsed : JSON.stringify(parsed, null, 2);
      } catch {
        jsonEl.textContent = raw;
      }
      dialog.showModal();
    });

    if (closeBtn) {
      closeBtn.addEventListener("click", () => dialog.close());
    }
    dialog.addEventListener("click", (e) => {
      const rect = dialog.getBoundingClientRect();
      const inside = e.clientX >= rect.left && e.clientX <= rect.right && e.clientY >= rect.top && e.clientY <= rect.bottom;
      if (!inside) dialog.close();
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("table.sortable").forEach(initSortableTable);
    initThemeControls();
    initSourceControls();
    initStationJump();
    initJsonInspector();
  });
})();
