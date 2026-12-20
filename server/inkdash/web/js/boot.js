// inkdash web UI: Starts the page once everything is loaded.
// Plain scripts sharing one global scope, loaded in this order by index.html:
// core.js, dashboards.js, library.js, setup.js, boot.js.

// ------------------------------------------------------------------ boot
(async () => {
  S.settings = await json("/api/settings");
  await renderDashboards();
  loadSummary();
  setInterval(loadStatus, 30000);
  setInterval(loadSummary, 60000);
})();
