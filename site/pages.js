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

// The room page also connects to its own origin for the call (docs/decisions/0001-stack.md).
const policy = (connect = "") =>
  `default-src 'none'; style-src 'unsafe-inline'; script-src 'self';${connect} form-action 'self'; base-uri 'none'; frame-ancestors 'none'`;

export function page(title, body, status = 200, headers = {}, { home = true } = {}) {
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
</style></head><body><header>${home ? '<a href="/">Parley</a>' : "Parley"}</header>
<main><h1>${title}</h1>${body}</main></body></html>`,
    {
      status,
      headers: {
        "Content-Type": "text/html; charset=utf-8",
        "Cache-Control": "no-store",
        "Referrer-Policy": "same-origin",
        "Content-Security-Policy": policy(),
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

// A participant reads the room in the language of their role, like the card itself.
const roomText = {
  en: {
    languages: { en: "English", es: "Spanish" },
    title: "Your recording room",
    role: "Speaker {code}, you are role {role} and you speak {language}. Session {session}.",
    join: [
      "Find a quiet place and wear headphones if you can, so that only your voice is recorded.",
      "Check your microphone. Your browser asks whether it may use it.",
      "When the check passes, join the call and wait for your partner. Then follow your cue card.",
    ],
    check: "Check my microphone",
    checking:
      "Speak as you normally would. We are checking that your microphone picks up your voice.",
    denied:
      "Your browser did not let us use the microphone. To allow it, open this site's settings " +
      "from the padlock or camera icon in the address bar, allow the microphone, then come back here.",
    retry: "Try again",
    passed: "Your microphone works.",
    start: "Join the call",
    waiting: "Waiting for your partner.",
    connecting: "Connecting to your partner.",
    connected: "Connected. You can talk to your partner now.",
    left: "Your partner has left the room.",
    closed: "The connection to the room closed. Reload this page to join again.",
    card: "Your cue card",
    meta: "Card {card}, version {version}, role {role}.",
    goal: "Your goal",
    rules: "Rules",
    details: "Details you can use",
    placeholder:
      "This is a placeholder card: its text has not been checked for a recorded session. ",
    invented:
      "Every detail on this card was invented for this conversation. Never use a real name, " +
      "number or address.",
    javascript: "Enable JavaScript to check your microphone and join the call.",
  },
  es: {
    languages: { en: "inglés", es: "español" },
    title: "Tu sala de grabación",
    role: "Hablante {code}, eres el rol {role} y hablas en {language}. Sesión {session}.",
    join: [
      "Busca un lugar silencioso y usa auriculares si puedes, para que solo se grabe tu voz.",
      "Comprueba tu micrófono. El navegador te pedirá permiso para usarlo.",
      "Cuando la comprobación pase, entra en la llamada y espera a tu pareja. Después sigue tu tarjeta de rol.",
    ],
    check: "Comprobar mi micrófono",
    checking: "Habla con normalidad. Estamos comprobando que tu micrófono capta tu voz.",
    denied:
      "Tu navegador no nos dejó usar el micrófono. Para permitirlo, abre los ajustes de este " +
      "sitio desde el candado o el icono de cámara en la barra de direcciones, permite el " +
      "micrófono y vuelve aquí.",
    retry: "Reintentar",
    passed: "Tu micrófono funciona.",
    start: "Entrar en la llamada",
    waiting: "Esperando a tu pareja.",
    connecting: "Conectando con tu pareja.",
    connected: "Conectado. Ya puedes hablar con tu pareja.",
    left: "Tu pareja ha salido de la sala.",
    closed: "Se cerró la conexión con la sala. Vuelve a cargar esta página para entrar de nuevo.",
    card: "Tu tarjeta de rol",
    meta: "Tarjeta {card}, versión {version}, rol {role}.",
    goal: "Tu objetivo",
    rules: "Normas",
    details: "Datos que puedes usar",
    placeholder:
      "Esta es una tarjeta de marcador de posición: su texto no se ha revisado para una sesión grabada. ",
    invented:
      "Todos los datos de esta tarjeta se inventaron para esta conversación. No uses nunca un " +
      "nombre, un número o una dirección reales.",
    javascript: "Activa JavaScript para comprobar tu micrófono y entrar en la llamada.",
  },
};

// `card` is the stored half of the cue card that this participant's role may see, and nothing
// of the other role. The #room element names the session and the role for the client script
// and the recorder.
export function roomPage({ session, role, code, card }) {
  const text = roomText[card.language] ?? roomText.en;
  const names = {
    code,
    role,
    session,
    language: text.languages[card.language] ?? card.language,
    card: card.card,
    version: card.version,
  };
  const line = (key) => escapeHtml(text[key].replace(/\{(\w+)\}/g, (_, name) => names[name]));
  const paragraph = (status) =>
    `<p data-status="${status}"${status === "waiting" ? "" : " hidden"}>${escapeHtml(text[status])}</p>`;
  const body = `<div lang="${escapeHtml(card.language)}">
  <p>${line("role")}</p>
  <ol>${text.join.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ol>
  <section id="room" data-session="${escapeHtml(session)}" data-role="${role}">
    <div data-step="idle"><button id="check" type="button">${escapeHtml(text.check)}</button></div>
    <div data-step="checking" hidden><p>${escapeHtml(text.checking)}</p>
    <meter id="level" min="0" max="1" value="0"></meter></div>
    <div data-step="denied" hidden><p>${escapeHtml(text.denied)}</p>
    <button id="retry" type="button">${escapeHtml(text.retry)}</button></div>
    <div data-step="passed" hidden><p>${escapeHtml(text.passed)}</p>
    <button id="join" type="button">${escapeHtml(text.start)}</button></div>
    <div data-step="call" hidden>${["waiting", "connecting", "connected", "left", "closed"].map(paragraph).join("")}
    <audio id="peer" autoplay></audio></div>
    <noscript><p>${escapeHtml(text.javascript)}</p></noscript>
  </section>
  <h2>${escapeHtml(text.card)}</h2>
  <p>${line("meta")}</p>
  <h3>${escapeHtml(text.goal)}</h3><p>${escapeHtml(card.goal)}</p>
  <h3>${escapeHtml(text.rules)}</h3><ul>${card.constraints.map((rule) => `<li>${escapeHtml(rule)}</li>`).join("")}</ul>
  <h3>${escapeHtml(text.details)}</h3><dl>${card.details.map((detail) => `<dt>${escapeHtml(detail.label)}</dt><dd>${escapeHtml(detail.text)}</dd>`).join("")}</dl>
  <p>${card.status === "production" ? "" : escapeHtml(text.placeholder)}${escapeHtml(text.invented)}</p>
  </div>
  <script src="/room.js"></script>`;
  return page(text.title, body, 200, { "Content-Security-Policy": policy(" connect-src 'self';") });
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
