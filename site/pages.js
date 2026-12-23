export const adultBands = ["18-24", "25-34", "35-44", "45-54", "55-64", "65-plus"];
export const deviceClasses = ["phone", "tablet", "laptop", "desktop", "other"];
export const roomNoise = ["quiet", "moderate", "loud"];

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
  input,select,textarea{display:block;max-width:100%;padding:.4rem .6rem;border:1px solid #718c80;border-radius:.25rem}
  button{border:0;border-radius:.25rem;background:#185748;color:white;padding:.55rem 1rem;cursor:pointer}
  button:disabled{opacity:.6;cursor:default} #room button{margin:.4rem .4rem .4rem 0}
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

// `rooms` are the paired sessions this speaker belongs to. They are offered only to a speaker
// who may record: the room itself refuses everyone else.
export function accountPage(code, open, eligible, rooms = []) {
  const status = eligible ? "You are eligible to record." : "Recording is unavailable.";
  const yourRooms = eligible
    ? rooms
        .map(
          ({ session }) =>
            `<p>Session ${escapeHtml(session)}. <a href="/room/${escapeHtml(session)}">Enter your recording room</a>.</p>`,
        )
        .join("")
    : "";
  return page(
    "Contributor account",
    `<p>Speaker <strong>${escapeHtml(code)}</strong>. ${status}</p>
    ${open ? '<p><a href="/terms">Review contributor terms</a></p>' : ""}
    ${yourRooms ? `<section><h2>Your recording room</h2>${yourRooms}</section>` : ""}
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
    upload: {
      sending: "Sending your recording: {percent}%.",
      retrying: "The upload was interrupted. Keep this page open: it starts again by itself.",
      failed: "Storage refused the recording. Report the problem below and keep this page open.",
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
    upload: {
      sending: "Enviando tu grabación: {percent}%.",
      retrying: "El envío se interrumpió. Deja esta página abierta: vuelve a empezar solo.",
      failed:
        "El almacenamiento rechazó la grabación. Informa del problema abajo y deja esta página abierta.",
    },
  },
};

// The recorder's place on the session screen. It stays in view while the cue card scrolls, and
// showStatus() in recorder-client.js fills it in. The time is outside the announced lines. The
// upload line stays hidden until the page sends the recording.
export function recorderPanel(language) {
  const text = recorderText[language] ?? recorderText.en;
  const words = (name, value) =>
    text[name][value].replace("{percent}", '<span data-percent>0</span>');
  const line = (name, first, trouble) =>
    `<p role="status">${Object.keys(text[name])
      .map(
        (value) =>
          `<span data-${name}="${value}"${value === trouble ? ' class="trouble"' : ""}${value === first ? "" : " hidden"}>${words(name, value)}</span>`,
      )
      .join("")}</p>`;
  return `<section class="recorder" aria-label="${text.label}">${line("state", "idle", "interrupted")}
    ${line("connection", "connecting", "reconnecting")}${line("upload", null, "failed")}
    <p>${text.time} <time>00:00</time></p></section>`;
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
      "When the check passes, answer two questions about your recording and join the call. Wait for your partner, then follow your cue card.",
      "When the conversation is over, finish the recording. Wait until it is stored before you close this page.",
    ],
    check: "Check my microphone",
    checking:
      "Speak as you normally would. We are checking that your microphone picks up your voice.",
    denied:
      "Your browser did not let us use the microphone. To allow it, open this site's settings " +
      "from the padlock or camera icon in the address bar, allow the microphone, then come back here.",
    retry: "Try again",
    passed: "Your microphone works.",
    about:
      "Two questions about your recording. Your answers are stored with it, under your speaker code.",
    device: "What are you recording on?",
    devices: {
      phone: "A phone",
      tablet: "A tablet",
      laptop: "A laptop",
      desktop: "A desktop computer",
      other: "Something else",
    },
    room: "How noisy is the place you are recording in?",
    noise: { quiet: "Quiet", moderate: "Some noise", loud: "A lot of noise" },
    choose: "Choose one",
    start: "Join the call",
    waiting: "Waiting for your partner.",
    connecting: "Connecting to your partner.",
    connected: "Connected. You can talk to your partner now.",
    left: "Your partner has left the room.",
    reconnecting:
      "The connection to the room was lost. Your recording is safe on this device, and this page joins the room again by itself.",
    closed: "The recording could not start. Reload this page to join again.",
    finish: "Finish and send your recording",
    again: "Try the upload again",
    report: "Report a problem privately",
    reportIntro:
      "If something went wrong, tell the Parley team here. Your report goes only to the team, with your session reference {session}.",
    reportLabel: "What went wrong?",
    reportSend: "Send report",
    reportSent: "Your report was sent to the team.",
    reportFailed: "Your report was not sent. Check your connection and try again in a minute.",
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
      "Cuando la comprobación pase, responde dos preguntas sobre tu grabación y entra en la llamada. Espera a tu pareja y después sigue tu tarjeta de rol.",
      "Cuando termine la conversación, termina la grabación. Espera a que esté guardada antes de cerrar esta página.",
    ],
    check: "Comprobar mi micrófono",
    checking: "Habla con normalidad. Estamos comprobando que tu micrófono capta tu voz.",
    denied:
      "Tu navegador no nos dejó usar el micrófono. Para permitirlo, abre los ajustes de este " +
      "sitio desde el candado o el icono de cámara en la barra de direcciones, permite el " +
      "micrófono y vuelve aquí.",
    retry: "Reintentar",
    passed: "Tu micrófono funciona.",
    about:
      "Dos preguntas sobre tu grabación. Tus respuestas se guardan con ella, bajo tu código de hablante.",
    device: "¿Con qué estás grabando?",
    devices: {
      phone: "Un teléfono",
      tablet: "Una tableta",
      laptop: "Un portátil",
      desktop: "Un ordenador de sobremesa",
      other: "Otra cosa",
    },
    room: "¿Cuánto ruido hay en el lugar donde grabas?",
    noise: { quiet: "Silencio", moderate: "Algo de ruido", loud: "Mucho ruido" },
    choose: "Elige una",
    start: "Entrar en la llamada",
    waiting: "Esperando a tu pareja.",
    connecting: "Conectando con tu pareja.",
    connected: "Conectado. Ya puedes hablar con tu pareja.",
    left: "Tu pareja ha salido de la sala.",
    reconnecting:
      "Se perdió la conexión con la sala. Tu grabación está a salvo en este dispositivo y esta página vuelve a conectar sola.",
    closed: "No se pudo iniciar la grabación. Vuelve a cargar esta página para entrar de nuevo.",
    finish: "Terminar y enviar mi grabación",
    again: "Reintentar el envío",
    report: "Informar de un problema en privado",
    reportIntro:
      "Si algo salió mal, cuéntaselo al equipo de Parley aquí. Tu informe llega solo al equipo, con tu referencia de sesión {session}.",
    reportLabel: "¿Qué ha pasado?",
    reportSend: "Enviar el informe",
    reportSent: "Tu informe se ha enviado al equipo.",
    reportFailed: "Tu informe no se ha enviado. Comprueba tu conexión y vuelve a intentarlo en un minuto.",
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
// of the other role. The #room element names the session, the role, the language the speaker
// records in and the zero of the session clock for the client script and the recorder.
// `report` says whether the operator has an address for problem reports.
export function roomPage({ session, role, code, card, zero, report }) {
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
  const button = (id, words) => `<button id="${id}" type="button" hidden>${escapeHtml(words)}</button>`;
  const question = (id, words, values, names) =>
    `<label>${escapeHtml(words)}<select id="${id}" required>` +
      `<option value="">${escapeHtml(text.choose)}</option>` +
      values.map((value) => `<option value="${value}">${escapeHtml(names[value])}</option>`).join("") +
      "</select></label>";
  const reportForm = report
    ? `<section id="report"><h2>${escapeHtml(text.report)}</h2>
    <p>${line("reportIntro")}</p>
    <form id="report-form" method="post" action="/report">
    <input type="hidden" name="session" value="${escapeHtml(session)}"><input type="hidden" name="status" value="">
    <label>${escapeHtml(text.reportLabel)}<textarea name="text" maxlength="2000" rows="4" required></textarea></label>
    <button>${escapeHtml(text.reportSend)}</button>
    <p role="status"><span data-report="sent" hidden>${escapeHtml(text.reportSent)}</span>
    <span data-report="failed" class="trouble" hidden>${escapeHtml(text.reportFailed)}</span></p></form></section>`
    : "";
  const body = `<div lang="${escapeHtml(card.language)}">
  <p>${line("role")}</p>
  <ol>${text.join.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ol>
  ${recorderPanel(card.language)}
  <section id="room" data-session="${escapeHtml(session)}" data-role="${role}" data-language="${escapeHtml(card.language)}" data-zero="${zero}">
    <div data-step="idle"><button id="check" type="button">${escapeHtml(text.check)}</button></div>
    <div data-step="checking" hidden><p>${escapeHtml(text.checking)}</p>
    <meter id="level" min="0" max="1" value="0"></meter></div>
    <div data-step="denied" hidden><p>${escapeHtml(text.denied)}</p>
    <button id="retry" type="button">${escapeHtml(text.retry)}</button></div>
    <div data-step="passed" hidden><p>${escapeHtml(text.passed)}</p>
    <div id="conditions"><p>${escapeHtml(text.about)}</p>
    ${question("device-class", text.device, deviceClasses, text.devices)}
    ${question("room-noise", text.room, roomNoise, text.noise)}</div>
    <button id="join" type="button">${escapeHtml(text.start)}</button></div>
    <div data-step="call" hidden>${["waiting", "connecting", "connected", "reconnecting", "left", "closed"].map(paragraph).join("")}
    <audio id="peer" autoplay></audio>${button("finish", text.finish)}${button("again", text.again)}</div>
    <noscript><p>${escapeHtml(text.javascript)}</p></noscript>
  </section>
  <h2>${escapeHtml(text.card)}</h2>
  <p>${line("meta")}</p>
  <h3>${escapeHtml(text.goal)}</h3><p>${escapeHtml(card.goal)}</p>
  <h3>${escapeHtml(text.rules)}</h3><ul>${card.constraints.map((rule) => `<li>${escapeHtml(rule)}</li>`).join("")}</ul>
  <h3>${escapeHtml(text.details)}</h3><dl>${card.details.map((detail) => `<dt>${escapeHtml(detail.label)}</dt><dd>${escapeHtml(detail.text)}</dd>`).join("")}</dl>
  <p>${card.status === "production" ? "" : escapeHtml(text.placeholder)}${escapeHtml(text.invented)}</p>
  ${reportForm}</div>
  <script type="module" src="/room.js"></script>`;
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
