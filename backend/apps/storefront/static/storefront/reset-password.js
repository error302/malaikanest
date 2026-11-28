(() => {
  const form = document.getElementById("reset-password-form");
  if (!form) return;
  function openResetForm() {
    const token = location.hash.slice(1);
    if (!/^r2\.[A-Za-z0-9_-]{24}\.[a-f0-9]{64}$/.test(token)) return;
    history.replaceState(null, "", location.pathname);
    form.elements.namedItem("token").value = token;
    form.hidden = false;
  }
  window.addEventListener("hashchange", openResetForm);
  openResetForm();
})();
