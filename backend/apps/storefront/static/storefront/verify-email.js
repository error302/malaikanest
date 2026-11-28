(() => {
  const form = document.getElementById("verify-email-form");
  if (!form) return;
  function prepareConfirmation() {
    const token = location.hash.slice(1);
    if (!/^v2\.[A-Za-z0-9_-]{24}\.[a-f0-9]{64}$/.test(token)) return;
    history.replaceState(null, "", location.pathname);
    form.elements.namedItem("token").value = token;
    form.hidden = false;
    document.getElementById("verify-email-fallback").hidden = true;
  }
  window.addEventListener("hashchange", prepareConfirmation);
  prepareConfirmation();
})();
