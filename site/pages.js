export const adultBands = ["18-24", "25-34", "35-44", "45-54", "55-64", "65-plus"];

export function escapeHtml(value) {
  return value.replace(
    /[&<>"']/g,
    (ch) =>
      ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      })[ch],
  );
}

export function page(title, body, status = 200, headers = {}) {
  return new Response(
    `<!doctype html>
<html lang="en" translate="no"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${title} · Parley</title>
<style>
  :root{font:112.5%/1.5 system-ui;color:#182e2a;background:#f9faf6}
  body{max-width:35rem;margin:0 auto;padding:2rem 1.25rem 4rem}
  header{border-bottom:1px solid #abc0b5;padding-bottom:1rem;font-weight:700}
  h1{font:2.2rem/1.15 Georgia,serif} h2{font-size:1.25rem} a{color:#185748}
  label{display:block;margin:1rem 0} input,select,button{font:inherit;box-sizing:border-box}
  input,select{display:block;max-width:100%;padding:.4rem .6rem;border:1px solid #718c80;border-radius:.25rem}
  button{border:0;border-radius:.25rem;background:#185748;color:white;padding:.55rem 1rem;cursor:pointer}
  .terms{white-space:pre-wrap;overflow-wrap:anywhere} section{margin-top:2.5rem}
  .recorder{position:sticky;top:0;margin:1rem 0;padding:.6rem 1rem;border:1px solid #718c80;border-radius:.25rem;background:#f9faf6}
  .recorder p{margin:.2rem 0} .recorder .trouble{color:#8f2d12;font-weight:700}
</style></head><body><header><a href="/">Parley</a></header>
<main><h1>${title}</h1>${body}</main></body></html>`,
    {
      status,
      headers: {
        "Content-Type": "text/html; charset=utf-8",
        "Cache-Control": "no-store",
        "Referrer-Policy": "same-origin",
        "Content-Security-Policy":
          "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        "X-Content-Type-Options": "nosniff",
        ...headers,
      },
    },
  );
}

export function signInPage(open) {
  return page(
    open ? "Contribute to Parley" : "Contributor sign-in",
    `
    <p>${open ? "Contributors must be 18 or older." : "New sign-ups are paused."}
    Open the email link in this browser to continue.</p>
    <form method="post" action="/link"><label>Contact email
    <input type="email" name="email" maxlength="254" autocomplete="email" required></label>
    <button>Send sign-in link</button></form>`,
  );
}

export function profilePage() {
  return page(
    "Create your speaker profile",
    `
    <p>Your language, region and age band will appear under a speaker code in the dataset.</p>
    <form method="post" action="/signup">
    <label>First language (language tag, such as en, es or pt-BR)
    <input name="first_language" maxlength="63" required></label>
    <label>Region where you grew up (broad region only)
    <input name="region" maxlength="100" required></label>
    <label>Age band<select name="age_band" required><option value="">Choose an age band</option>
    ${["under-18", ...adultBands].map((band) => `<option>${band}</option>`).join("")}</select></label>
    <button>Create speaker profile</button></form>`,
  );
}

export function accountPage(code, open, eligible) {
  const status = eligible ? "You are eligible to record." : "Recording is unavailable.";
  return page(
    "Contributor account",
    `<p>Speaker <strong>${escapeHtml(code)}</strong>. ${status}</p>
    ${open ? '<p><a href="/terms">Review contributor terms</a></p>' : ""}
    <section><h2>Withdraw recordings</h2>
    <p>Withdrawal deletes your stored tracks and excludes your speaker code and sessions from future releases.</p>
    <form method="post" action="/withdraw"><button>Withdraw and delete my recordings</button></form></section>`,
  );
}

export function termsPage(terms) {
  if (!terms)
    return page(
      "Contributor terms",
      "<p>Placeholder — the operator has not supplied contributor terms yet. Recording is unavailable.</p>",
    );
  return page(
    "Contributor terms",
    `<p>Version ${escapeHtml(terms.version)}</p>
    <div class="terms">${escapeHtml(terms.text)}</div><form method="post" action="/consent">
    <input type="hidden" name="version" value="${escapeHtml(terms.version)}">
    <button>Accept this version</button></form>`,
  );
}

const recorderText = {
  en: {
    label: "Recording status",
    time: "Recorded on this device:",
    state: {
      idle: "Not recording yet.",
      recording: "Recording your microphone.",
      interrupted: "Your microphone has stopped. Keep this page open and check your microphone.",
      stopped: "Recording finished. Keep this page open until your recording is stored.",
      saved: "Your recording is stored. You can close this page.",
    },
    connection: {
      connecting: "Connecting to your partner.",
      connected: "Connected to your partner.",
      reconnecting: "Connection lost. Keep this page open while it reconnects.",
    },
  },
  es: {
    label: "Estado de la grabación",
    time: "Grabado en este dispositivo:",
    state: {
      idle: "Todavía no se está grabando.",
      recording: "Grabando tu micrófono.",
      interrupted: "Tu micrófono se ha detenido. Deja esta página abierta y revisa el micrófono.",
      stopped: "Grabación terminada. Deja esta página abierta hasta que tu grabación esté guardada.",
      saved: "Tu grabación está guardada. Ya puedes cerrar esta página.",
    },
    connection: {
      connecting: "Conectando con tu pareja.",
      connected: "Conectado con tu pareja.",
      reconnecting: "Se perdió la conexión. Deja esta página abierta mientras se recupera.",
    },
  },
};

// The recorder's place on the session screen. It stays in view while the cue card scrolls, and
// showStatus() in recorder-client.js fills it in. The time is outside the announced lines.
export function recorderPanel(language) {
  const text = recorderText[language] ?? recorderText.en;
  const line = (name, first, trouble) =>
    `<p role="status">${Object.entries(text[name])
      .map(
        ([value, words]) =>
          `<span data-${name}="${value}"${value === trouble ? ' class="trouble"' : ""}${value === first ? "" : " hidden"}>${words}</span>`,
      )
      .join("")}</p>`;
  return `<section class="recorder" aria-label="${text.label}">${line("state", "idle", "interrupted")}
    ${line("connection", "connecting", "reconnecting")}<p>${text.time} <time>00:00</time></p></section>`;
}

export function verifyPage() {
  return page(
    "Confirm sign-in",
    `
    <form method="post" action="/verify"><input type="hidden" name="token">
    <button disabled>Sign in to Parley</button></form>
    <noscript>Enable JavaScript to open this sign-in link.</noscript>
    <script src="/verify.js"></script>`,
  );
}

// Read the fragment in the browser so the bearer token never enters request URLs.
export const verifyScript = `const token = location.hash.slice(1);
history.replaceState(null, "", location.pathname);
if (/^[a-f0-9]{64}$/.test(token)) {
  document.querySelector('[name="token"]').value = token;
  document.querySelector('button').disabled = false;
}`;
