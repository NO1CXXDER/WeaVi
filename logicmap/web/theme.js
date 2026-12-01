(() => {
  const key = "logicmap.theme";
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  let preference = "system";
  try {
    const saved = localStorage.getItem(key);
    if (saved === "dark" || saved === "light") preference = saved;
  } catch {
    // The selector still works when the browser blocks persistent storage.
  }

  function apply() {
    const dark = preference === "dark" || (preference === "system" && system.matches);
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    document.querySelector('meta[name="theme-color"]').content = dark ? "#212121" : "#ffffff";
  }

  apply();
  system.addEventListener("change", apply);
  document.addEventListener("DOMContentLoaded", () => {
    const selector = document.getElementById("theme");
    selector.value = preference;
    selector.addEventListener("change", () => {
      preference = selector.value;
      apply();
      try {
        localStorage.setItem(key, preference);
      } catch {
        // Keep the current page's preference for this visit.
      }
    });
  });
})();
