import { activeTime } from "./active-time.js";

const el = (id) => document.getElementById(id);
const select = el("segments");
const session = location.pathname;
const languages = { en: "English", es: "Spanish" };
const buffers = new Map();
let context, buffer, source, started, from, until, cursor;
let task,
  pending,
  latest,
  clock = activeTime(),
  busy = false,
  dirty = false;

function notice(message) {
  el("notice").textContent = message;
}

async function get(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw Error("This session is unavailable. Check access and reopen it from All sessions.");
  return response;
}

function position() {
  return source ? Math.min(until, from + context.currentTime - started) : cursor;
}

function stop() {
  if (!source) return;
  clock.act();
  cursor = position();
  source.onended = null;
  source.stop();
  source.disconnect();
  source = null;
}

function waveform() {
  const canvas = el("wave");
  const draw = canvas.getContext("2d");
  const samples = buffer.getChannelData(0);
  const start = Math.round(task.start * buffer.sampleRate);
  const end = Math.min(samples.length, Math.round(task.end * buffer.sampleRate));
  const step = (end - start) / canvas.width;
  draw.clearRect(0, 0, canvas.width, canvas.height);
  draw.strokeStyle = "#185748";
  draw.beginPath();
  for (let x = 0; x < canvas.width; x++) {
    let min = 0,
      max = 0;
    for (let i = start + Math.floor(x * step); i < start + Math.ceil((x + 1) * step); i++) {
      min = Math.min(min, samples[i]);
      max = Math.max(max, samples[i]);
    }
    draw.moveTo(x, 50 - max * 49);
    draw.lineTo(x, 51 - min * 49);
  }
  draw.stroke();
}

async function play(replay) {
  if (busy || !buffer) return;
  if (source && !replay) {
    stop();
    return;
  }
  stop();
  const current = position();
  if (replay && current <= task.start) return;
  const end = replay ? current : task.end;
  const begin = replay ? Math.max(task.start, end - 2) : current >= task.end ? task.start : current;
  await context.resume();
  if (busy || !buffer) return;
  stop();
  source = context.createBufferSource();
  source.buffer = buffer;
  source.connect(context.destination);
  from = begin;
  until = end;
  started = context.currentTime;
  source.onended = () => {
    clock.act();
    cursor = end;
    source.disconnect();
    source = null;
  };
  source.start(0, begin, end - begin);
  clock.act();
}

function show(record) {
  task = record;
  const target = record.language === "en" ? "es" : "en";
  el("direction").textContent = languages[record.language] + " → " + languages[target];
  el("source-label").textContent = "Transcript · " + languages[record.language];
  el("target-label").textContent = "Translation · " + languages[target];
  el("transcript").lang = record.language;
  el("translation").lang = target;
  el("transcript").value = record.transcript?.text ?? "";
  el("translation").value = record.translation?.text ?? "";
  el("bounds").textContent =
    record.track + " · " + record.start.toFixed(3) + " – " + record.end.toFixed(3) + " s";
  const status = record.no_speech
    ? "Done · No usable speech"
    : record.completed_at
      ? "Done"
      : record.pass === 2
        ? "Second pass in progress"
        : "In progress";
  const testSegment =
    "Test segment: no draft is shown. Write the transcript from the recording and the translation " +
    "from your own transcript. ";
  el("state").textContent = record.closed
    ? "A second reviewer has taken this segment. Its first pass is closed."
    : record.translation_stale
      ? "Check the translation against the changed transcript."
      : record.next_pass === 2
        ? "Second pass: check the first reviewer's texts against the audio and change only what is wrong. " +
          status
        : (record.test ? testSegment : "") + status;
  const second = record.next_pass === 2 && record.second_completed_at === null;
  select.selectedOptions[0].textContent =
    record.segment + (record.completed_at ? " · Done" : "") + (second ? " · Second pass" : "");
  el("next").disabled = select.selectedIndex === select.length - 1;
}

function lock(value) {
  busy = value;
  el("editor").disabled = value || !task || task.closed;
  select.disabled = value;
}

async function openSegment(id) {
  if (dirty && !window.confirm("Discard your unsaved changes to this segment?")) {
    select.value = task.segment;
    return;
  }
  stop();
  lock(true);
  task = null;
  buffer = null;
  dirty = false;
  pending = null;
  latest = null;
  clock = activeTime();
  el("conflict").hidden = true;
  select.value = id;
  notice("Loading segment…");
  try {
    const record = await (await get(session + "/" + id)).json();
    context ??= new AudioContext({ sampleRate: 16000 });
    if (!buffers.has(record.track)) {
      const audio = await get(session + "/" + record.track + ".flac");
      buffers.set(record.track, await context.decodeAudioData(await audio.arrayBuffer()));
    }
    buffer = buffers.get(record.track);
    cursor = record.start;
    show(record);
    clock.act();
    waveform();
    history.replaceState(null, "", "#" + id);
    notice("");
  } catch (error) {
    buffers.clear();
    el("transcript").value = el("translation").value = "";
    el("wave").getContext("2d").clearRect(0, 0, el("wave").width, el("wave").height);
    notice(error.message);
  } finally {
    lock(false);
  }
}

async function save(action) {
  if (!task || task.closed || busy) return;
  if (
    action === "no-speech" &&
    (el("transcript").value || el("translation").value) &&
    !confirm("Complete this segment without text? Earlier saved versions will be kept.")
  )
    return;
  const fields = new URLSearchParams({
    action,
    version: String(task.version),
    transcript: el("transcript").value,
    translation: el("translation").value,
  });
  const payload = fields.toString();
  // A retry resends the key and the active time of its first attempt.
  if (pending?.payload !== payload) {
    clock.act();
    pending = { payload, key: crypto.randomUUID(), seconds: clock.take() };
  }
  fields.set("key", pending.key);
  fields.set("seconds", String(pending.seconds));
  lock(true);
  notice("Saving…");
  const url = session + "/" + task.segment;
  try {
    const response = await fetch(url, { method: "POST", body: fields });
    if (response.status === 403 || response.status === 404) {
      stop();
      buffers.clear();
      buffer = null;
      throw Error("Access to this task is unavailable.");
    }
    const result = await response.json();
    if (response.status === 409) {
      latest = await (await get(url)).json();
      if (latest.closed) {
        task.closed = true;
        notice(result.error);
        return;
      }
      el("comparison").textContent =
        `Version ${latest.version}\nTranscript: ${latest.transcript?.text ?? "—"}\nTranslation: ${latest.translation?.text ?? "—"}`;
      el("conflict").hidden = false;
      notice(result.error);
      return;
    }
    if (!response.ok) throw Error(result.error || "Save failed. Your text is still here.");
    const current = await (await get(url)).json();
    show(current);
    dirty = false;
    pending = null;
    notice(
      current.version === result.version
        ? "Saved version " + result.version + "."
        : "Saved version " + result.version + ". Showing the newer version " + current.version + ".",
    );
  } catch (error) {
    notice(error.message + " You can retry or copy your edits.");
  } finally {
    lock(false);
  }
}

function next() {
  if (busy || el("next").disabled) return;
  openSegment(select.options[select.selectedIndex + 1].value);
}

select.onchange = () => openSegment(select.value);
el("reconcile").onclick = () => {
  task = latest;
  pending = null;
  el("conflict").hidden = true;
  dirty = true;
  notice("Working from version " + task.version + ". Reconcile the text before saving.");
};
el("play").onclick = () => play(false).catch((error) => notice(error.message));
el("replay").onclick = () => play(true).catch((error) => notice(error.message));
el("next").onclick = next;
for (const action of ["save", "done", "no-speech"]) el(action).onclick = () => save(action);
for (const field of ["transcript", "translation"])
  el(field).oninput = () => {
    dirty = true;
    clock.act();
  };
window.addEventListener("beforeunload", (event) => {
  if (dirty) event.preventDefault();
});
document.addEventListener("keydown", (event) => {
  if (!event.altKey || event.ctrlKey || event.shiftKey || event.metaKey) return;
  const button = { KeyP: "play", KeyR: "replay", KeyN: "next" }[event.code];
  if (!button) return;
  event.preventDefault();
  if (!event.repeat && !busy) el(button).click();
});
const requested = location.hash.slice(1);
openSegment([...select.options].some((opt) => opt.value === requested) ? requested : select.value);
