// The browser side of recording: it keeps the contributor's own microphone as PCM, works out
// where the track falls on the session clock, and sends the track to storage. README.md,
// "Record a microphone", has the contract.
// The scripts are strings because a Worker serves them. They hold nothing private to a session.

// Served as /recorder-worklet.js. It runs on the audio thread, so a busy page neither drops audio
// nor delays the time that each batch is stamped with.
export const recorderWorklet = `registerProcessor("parley-capture", class extends AudioWorkletProcessor {
  constructor() {
    super();
    this.batch = new Float32Array(1024);
    this.filled = 0;
    this.open = true;
    this.port.onmessage = () => {
      this.open = false;
      this.send();
      this.port.postMessage(null);
    };
  }
  send() {
    if (this.filled) this.port.postMessage({ samples: this.batch.slice(0, this.filled), at: Date.now() });
    this.filled = 0;
  }
  process([input], [output]) {
    if (!this.open) return false;
    // A source with nothing to give still takes up time, so it is recorded as silence.
    const samples = input[0] || new Float32Array(output[0].length);
    for (const sample of samples) {
      this.batch[this.filled++] = sample;
      if (this.filled === this.batch.length) this.send();
    }
    return true;
  }
});
`;

// Served as /recorder.js, an ES module.
export const recorderScript = `
const PART_BATCHES = 256; // batches of audio in one Blob, which the browser may keep on disk
const SYNC_SECONDS = 30;
const STALL_SECONDS = 2; // without audio for this long, the recording is interrupted
const MIN_GAP_SECONDS = 0.03;
const MAX_DRIFT = 5e-4; // more than the clocks of two working devices ever differ
const USUAL_DRIFT = 5e-5;
const REQUEST_MS = 600000; // a part of 8 MiB on a slow connection is minutes on the way

// Constraints for the one microphone stream that the recorder and the call share. The browser's
// voice processing would change the recording; the call's codec never touches it.
export const microphone = {
  echoCancellation: false,
  noiseSuppression: false,
  autoGainControl: false,
  channelCount: 1,
};

async function serverTime() {
  const response = await fetch("/clock", { cache: "no-store", signal: AbortSignal.timeout(5000) });
  if (!response.ok) throw new Error("The session clock did not answer");
  return (await response.json()).now;
}

const now = () => performance.now() / 1000;

// A weighted straight line through points of x, y and sigma. The slope is a clock drift, so it is
// held near zero until the points span long enough to measure one.
export function fitLine(points) {
  let weight = 0, x0 = 0, y0 = 0;
  for (const { x, y, sigma } of points) {
    const w = 1 / sigma ** 2;
    weight += w;
    x0 += w * x;
    y0 += w * y;
  }
  x0 /= weight;
  y0 /= weight;
  let sxx = 1 / USUAL_DRIFT ** 2, sxy = 0;
  for (const { x, y, sigma } of points) {
    sxx += ((x - x0) / sigma) ** 2;
    sxy += ((x - x0) * (y - y0)) / sigma ** 2;
  }
  return (x) => y0 + (sxy / sxx) * (x - x0);
}

// The session clock: seconds since zero, an instant in server milliseconds that both
// participants are given. Each sync asks the server for its time and keeps the quickest answer.
export class SessionClock {
  constructor(zero) {
    if (!Number.isFinite(zero)) throw new Error("The session clock needs its zero");
    this.zero = zero;
    this.samples = [];
  }

  async sync() {
    let best;
    for (let round = 0; round < 4; round++) {
      const sent = now();
      const server = await serverTime();
      const received = now();
      if (!best || received - sent < best.received - best.sent) best = { sent, received, server };
    }
    this.add(best);
  }

  add({ sent, received, server }) {
    const x = (sent + received) / 2;
    const y = (server - this.zero) / 1000 - x;
    this.samples.push({ x, y, sigma: Math.max((received - sent) / 4, 0.001) });
  }
}

// When the device had captured each batch of audio, in seconds on the page's own clock. A batch
// is never stamped early, only late, so the least delay seen is the one to trust.
export class Timeline {
  constructor(rate) {
    this.rate = rate;
    this.frames = 0;
    this.batches = [];
  }

  add(frames, stamp) {
    this.frames += frames;
    this.batches.push({ end: this.frames, lag: stamp - this.frames / this.rate });
  }

  // Where the device stopped capturing, and how much silence takes the place of what it missed.
  // A device that was only busy catches up again. A real gap delays every later batch.
  align(clock) {
    const { batches, rate } = this;
    const floor = [];
    for (let i = batches.length - 1, least = Infinity; i >= 0; i--) {
      if (i + 1 < batches.length) least += (MAX_DRIFT * (batches[i + 1].end - batches[i].end)) / rate;
      floor[i] = least = Math.min(least, batches[i].lag);
    }
    const gaps = [];
    const points = [];
    const bins = Math.max(1, Math.floor(this.frames / rate / 10));
    let silence = 0;
    let level = floor[0];
    batches.forEach(({ end }, i) => {
      if (i) level += (MAX_DRIFT * (end - batches[i - 1].end)) / rate;
      // In the last second nothing later can tell a gap from a busy device.
      if (floor[i] - level >= MIN_GAP_SECONDS && end <= this.frames - rate) {
        const missed = Math.round((floor[i] - level) * rate);
        gaps.push({ at: batches[i - 1].end, frames: missed });
        silence += missed;
        level = floor[i];
      }
      level = Math.min(level, floor[i]);
      const bin = Math.min(Math.floor(end / rate / 10), bins - 1);
      const y = floor[i] - silence / rate;
      if (!points[bin] || y < points[bin].y) points[bin] = { x: (end + silence) / rate, y, sigma: 0.003 };
    });

    const lag = fitLine(points);
    const ahead = fitLine(clock.samples);
    const sessionTime = (seconds) => {
      const local = seconds + lag(seconds);
      return local + ahead(local);
    };
    const frames = this.frames + silence;
    const start = sessionTime(0);
    const end = sessionTime(frames / rate);
    // The header carries the rate measured against the session clock, so one offset holds for the
    // whole track. It is a whole number: the offset splits what rounding leaves between both ends.
    const sampleRate = Math.round(frames / (end - start));
    const offset = Math.round(((start + end) / 2 - frames / sampleRate / 2) * 1000) / 1000;
    return { gaps, frames, sampleRate, offset, duration: Math.floor((frames * 1000) / sampleRate) / 1000 };
  }
}

// A mono 16-bit WAV of the captured PCM, with silence in each gap.
export function wav(pcm, { gaps, frames, sampleRate }) {
  const header = new DataView(new ArrayBuffer(44));
  const text = (at, value) => [...value].forEach((c, i) => header.setUint8(at + i, c.charCodeAt(0)));
  text(0, "RIFF");
  header.setUint32(4, 36 + frames * 2, true);
  text(8, "WAVEfmt ");
  header.setUint32(16, 16, true);
  header.setUint16(20, 1, true);
  header.setUint16(22, 1, true);
  header.setUint32(24, sampleRate, true);
  header.setUint32(28, sampleRate * 2, true);
  header.setUint16(32, 2, true);
  header.setUint16(34, 16, true);
  text(36, "data");
  header.setUint32(40, frames * 2, true);
  const pieces = [header.buffer];
  let from = 0;
  for (const gap of gaps) {
    pieces.push(pcm.slice(from * 2, gap.at * 2), new Uint8Array(gap.frames * 2));
    from = gap.at;
  }
  return new Blob([...pieces, pcm.slice(from * 2)], { type: "audio/wav" });
}

const keepPage = (event) => event.preventDefault();

// Records one microphone stream. "change" fires when state, connection or seconds changes.
//   state: idle, recording, interrupted, stopped (kept, not yet in storage) or saved
//   connection: connecting, connected or reconnecting
export class Recorder extends EventTarget {
  state = "idle";
  connection = "connecting";
  recording = null;
  #clock; #context; #source; #node; #track; #timeline; #peer; #met; #heard; #timers; #stopping; #lock;
  #batches = [];
  #parts = [];
  #pageEvents = new AbortController();

  constructor(clock) {
    super();
    this.#clock = clock;
    const { signal } = this.#pageEvents;
    for (const name of ["online", "offline"]) addEventListener(name, () => this.#checkConnection(), { signal });
    addEventListener("online", () => this.#sync(), { signal });
    document.addEventListener("visibilitychange", () => this.#stayAwake(), { signal });
  }

  get seconds() {
    return this.#timeline ? this.#timeline.frames / this.#timeline.rate : 0;
  }

  // Pass the stream from getUserMedia, never the partner's. Call this from a tap or click.
  async start(stream) {
    if (this.#context) throw new Error("This recorder has already started");
    // The browser's own rate: Firefox refuses a microphone at any other.
    const context = (this.#context = new AudioContext());
    try {
      this.#track = stream.getAudioTracks()[0];
      await Promise.all([context.resume(), context.audioWorklet.addModule("/recorder-worklet.js"), this.#clock.sync()]);
      this.#node = new AudioWorkletNode(context, "parley-capture", { channelCount: 1, channelCountMode: "explicit" });
      this.#listen();
    } catch (error) {
      this.#context = null;
      context.close();
      throw error;
    }
    this.#timeline = new Timeline(context.sampleRate);
    this.#heard = now();
    this.#node.port.onmessage = ({ data }) => this.#keep(data);
    // The output is silent. Some browsers run only what reaches the destination.
    this.#node.connect(context.destination);
    context.addEventListener("statechange", () => {
      if (context.state === "running") this.#listen();
      this.#checkCapture();
    });
    for (const name of ["mute", "unmute", "ended"]) this.#track.addEventListener(name, () => this.#checkCapture());
    addEventListener("beforeunload", keepPage);
    this.#timers = [
      setInterval(() => {
        this.#checkCapture();
        this.#checkConnection();
      }, 1000),
      setInterval(() => this.#sync(), SYNC_SECONDS * 1000),
    ];
    this.#set("state", "recording");
    this.#stayAwake();
  }

  // Follow the call's connection. Pass each new RTCPeerConnection when the call is made again.
  watch(peer) {
    this.#peer = peer;
    peer.addEventListener("connectionstatechange", () => this.#checkConnection());
    this.#checkConnection();
  }

  // Resolves to the recording: audio (a WAV Blob), duration, offset and sampleRate. It stays in
  // this.recording, to send and send again, until acknowledge(). After that it resolves to null.
  async stop() {
    if (!this.#timeline) throw new Error("Nothing has been recorded");
    // The promise kept here must not hold the recording, or acknowledge() could not let go of it.
    await (this.#stopping ??= this.#finish());
    return this.recording;
  }

  // Call this only when storage has confirmed the whole track. It lets go of the audio.
  acknowledge() {
    if (!this.recording) throw new Error("There is no finished recording to acknowledge");
    this.recording = null;
    this.#parts = [];
    this.#pageEvents.abort();
    removeEventListener("beforeunload", keepPage);
    this.#set("state", "saved");
  }

  // Also after an interruption: the old source still holds sound from before it, which would
  // delay everything that follows by some 40 ms in Chrome.
  #listen() {
    this.#source?.disconnect();
    this.#source = this.#context.createMediaStreamSource(new MediaStream([this.#track]));
    this.#source.connect(this.#node);
  }

  #keep({ samples, at }) {
    this.#heard = now();
    // The audio thread has only the wall clock. Its age on arrival gives the time on the page's.
    this.#timeline.add(samples.length, this.#heard - (Date.now() - at) / 1000);
    this.#batches.push(Int16Array.from(samples, (x) => Math.round(Math.max(-1, Math.min(1, x)) * 32767)));
    if (this.#batches.length === PART_BATCHES) this.#parts.push(new Blob(this.#batches.splice(0)));
  }

  async #finish() {
    this.#timers.forEach(clearInterval);
    this.#lock?.release();
    this.#set("state", "stopped");
    await new Promise((done) => {
      this.#node.port.onmessage = ({ data }) => (data ? this.#keep(data) : done());
      this.#node.port.postMessage("stop");
      setTimeout(done, 1000); // an interrupted audio thread may never answer
    });
    this.#source.disconnect();
    this.#context.close();
    await this.#sync();
    if (!this.#timeline.frames) throw new Error("The microphone gave no audio");
    const { offset, duration, sampleRate, ...layout } = this.#timeline.align(this.#clock);
    const pcm = new Blob([...this.#parts, ...this.#batches.splice(0)]);
    this.#parts = [pcm];
    this.recording = { audio: wav(pcm, { ...layout, sampleRate }), duration, offset, sampleRate };
    this.dispatchEvent(new Event("change"));
  }

  #sync() {
    // Offline there is no answer. The samples from before and after the outage cover it.
    return this.#timeline ? this.#clock.sync().catch(() => {}) : undefined;
  }

  #checkCapture() {
    if (this.#stopping) return;
    if (this.#context.state !== "running") this.#context.resume().catch(() => {});
    const live =
      this.#context.state === "running" &&
      this.#track.readyState === "live" &&
      !this.#track.muted &&
      now() - this.#heard < STALL_SECONDS;
    this.#set("state", live ? "recording" : "interrupted");
  }

  #checkConnection() {
    const up = navigator.onLine && this.#peer?.connectionState === "connected";
    this.#met ||= up;
    this.#set("connection", up ? "connected" : this.#met || !navigator.onLine ? "reconnecting" : "connecting");
  }

  // A phone that locks its screen stops the microphone. A browser may refuse the request.
  #stayAwake() {
    if (document.visibilityState !== "visible" || !this.#timeline || this.#stopping) return;
    navigator.wakeLock?.request("screen").then((lock) => (this.#lock = lock), () => {});
  }

  #set(name, value) {
    this[name] = value;
    this.dispatchEvent(new Event("change"));
  }
}

// Keep the panel from recorderPanel() in pages.js up to date.
export function showStatus(panel, recorder) {
  const show = () => {
    for (const name of ["state", "connection"]) {
      for (const el of panel.querySelectorAll("[data-" + name + "]")) el.hidden = el.dataset[name] !== recorder[name];
    }
    const seconds = Math.floor(recorder.seconds);
    const pad = (value) => String(value).padStart(2, "0");
    panel.querySelector("time").textContent = pad(Math.floor(seconds / 60)) + ":" + pad(seconds % 60);
  };
  recorder.addEventListener("change", show);
  show();
}

// An interruption that trying again can mend: no answer, a request cut off, storage busy, or an
// upload to ask for its state again. Any other refusal is final.
const transient = (error) =>
  !error.fatal && !(error.status >= 400 && error.status < 500 && ![408, 409, 429].includes(error.status));

// Sends a finished recording to storage through the three track routes (README.md, "Recorder and
// storage contract") and says how it goes: progress("sending", share) as storage takes the audio,
// progress("retrying") after an interruption. Every try asks for the track's state first, so an
// upload resumes where storage stopped. It goes on by itself after any interruption and stops
// only at a refusal that trying again cannot change, with the recording still held. Once storage
// has the whole track it calls acknowledge() and resolves to the receipt.
export async function send(
  recorder,
  { session, language, attempt, container = "wav", device_class, room_noise },
  { fetch, progress = () => {}, pause = (ms) => new Promise((done) => setTimeout(done, ms)) } = {},
) {
  if (!device_class || !room_noise) {
    throw new Error("Name the device class and the room noise before the recording is sent.");
  }
  const route = "/track/" + session + "/";
  const request = async (method, path, body, type) => {
    const response = await (fetch ?? globalThis.fetch)(route + path, {
      method,
      body,
      headers: { "Content-Type": type },
      cache: "no-store",
      signal: AbortSignal.timeout(REQUEST_MS),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok)
      throw Object.assign(new Error(data.error || "Storage did not answer"), { status: response.status });
    return data;
  };
  const { audio, duration, offset } = await recorder.stop();
  for (let tries = 0; ; tries++) {
    try {
      const state = await request(
        "POST",
        "start",
        JSON.stringify({ language, container, attempt, device_class, room_noise }),
        "application/json",
      );
      if (state.received > audio.size)
        throw Object.assign(new Error("Storage holds other audio under this attempt."), { fatal: true });
      progress("sending", state.received / audio.size);
      while (!state.completed && state.received < audio.size) {
        const from = state.received;
        const part = await request(
          "PUT",
          "part?attempt=" + encodeURIComponent(attempt) + "&position=" + from,
          audio.slice(from, Math.min(from + state.part_bytes, audio.size)),
          "application/octet-stream",
        );
        if (!(part.received > from))
          throw Object.assign(new Error("Storage did not take the part."), { fatal: true });
        state.received = part.received;
        progress("sending", part.received / audio.size);
      }
      const receipt = state.completed
        ? state.receipt
        : await request(
            "POST",
            "complete",
            JSON.stringify({ attempt, duration, offset, device_class, room_noise }),
            "application/json",
          );
      recorder.acknowledge();
      return receipt;
    } catch (error) {
      if (!transient(error)) throw error;
      progress("retrying");
      await pause(Math.min(1000 * 2 ** tries, 30000));
    }
  }
}
`;
