const form = document.querySelector("form");
const code = location.hash.slice(1);
if (/^[A-Za-z0-9_-]{43}$/.test(code)) {
  history.replaceState(null, "", location.pathname);
  form.elements.verification_code.value = code;
  form.requestSubmit();
}
