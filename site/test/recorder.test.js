import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { buffer } from "node:stream/consumers";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { chromium } from "playwright";
import contributor from "../contributor.js";
import { page as sitePage, recorderPanel } from "../pages.js";
import { recorderScript } from "../recorder-client.js";

const { SessionClock, Timeline, wav } = await import(
  "data:text/javascript," + encodeURIComponent(recorderScript)
);
// The browser test takes this long to record. 900 is the 15-minute session, in real time.
const liveSeconds = Number(process.env.RECORDING_SECONDS ?? 24);
const repository = fileURLToPath(new URL("../..", import.meta.url));
const measureScript = fileURLToPath(new URL("measure.py", import.meta.url));
let directory;

before(async () => {
  directory = await mkdtemp(join(tmpdir(), "parley-recorder-"));
});
after(() => rm(directory, { recursive: true, force: true }));

// Write the two tracks as ingest's upload, then read them back with ingest's own reader.
async function measure(name, recordings, plan) {
  const tracks = [];
  for (const [index, { audio, offset }] of recordings.entries()) {
    const file = `${name}-${index + 1}.wav`;
    await writeFile(join(directory, file), audio);
    tracks.push({
      id: `T000${index + 1}`,
      speaker: `S000${index + 1}`,
      language: ["en", "es"][index],
      audio: file,
      offset,
    });
  }
  const upload = join(directory, name + ".json");
  await writeFile(upload, JSON.stringify({ session: "SE0001", licence: "CC-BY-4.0", tracks }));
  const { stdout } = await promisify(execFile)(
    "python3",
    [measureScript, upload, JSON.stringify(plan)],
    { env: { ...process.env, PYTHONPATH: repository } },
  );
  return JSON.parse(stdout);
}

// The difference between the two tracks at each cue, in milliseconds.
function residuals([a, b], rates = [a.rate, b.rate]) {
  return a.cues.map((frame, i) => {
    assert.ok(frame !== null && b.cues[i] !== null, `both tracks hold cue ${i + 1}`);
    return 1000 * (a.offset + frame / rates[0] - (b.offset + b.cues[i] / rates[1]));
  });
}

const milliseconds = (values) => values.map((value) => value.toFixed(1) + " ms").join(", ");

// A repeatable stand-in for Math.random.
function random(seed) {
  return () => {
    seed = (seed * 48271) % 2147483647;
    return seed / 2147483647;
  };
}

// One device recording 15 minutes. `audio` and `page` are how fast its two clocks run, in parts
// per million. True time is in seconds from the session's zero.
function device({ rate, audio, page, start, seed, missing }, cues) {
  const chance = random(seed);
  const zero = 1_800_000_000_000;
  const local = (time) => 5000 + time * (1 + page / 1e6);
  const trueRate = rate * (1 + audio / 1e6);
  const clock = new SessionClock(zero);
  const timeline = new Timeline(rate);
  const captured = Math.round(900 * trueRate) - (missing ? Math.round(missing.seconds * trueRate) : 0);
  const lostFrom = missing ? Math.round((missing.at - start) * trueRate) : Infinity;
  const time = (frame) => start + frame / trueRate + (frame > lostFrom ? missing.seconds : 0);

  let busyUntil = 0;
  for (let end = 1024; end <= captured; end += 1024) {
    if (chance() < 0.001) busyUntil = Math.min(time(end) + chance() * 3, time(captured));
    timeline.add(1024, local(Math.max(time(end) + 0.004 + chance() * 0.012, busyUntil)));
  }
  for (let at = start - 1; at < start + 900; at += 30) {
    if (at > 300 && at < 420) continue; // no network, so no answer from the clock
    const up = 0.01 + chance() * 0.03;
    const down = 0.01 + chance() * 0.03;
    clock.add({ sent: local(at), received: local(at + up + down), server: zero + (at + up) * 1000 });
  }

  const pcm = new Int16Array(timeline.frames);
  for (const cue of cues) {
    const first = Math.round((cue - start - (cue > missing?.at ? missing.seconds : 0)) * trueRate);
    for (let i = 0; i < rate / 20; i++) pcm[first + i] = 12000 * Math.sin((2 * Math.PI * 3000 * i) / rate);
  }
  const aligned = timeline.align(clock);
  return { ...aligned, nominal: rate, audio: wav(new Blob([pcm]), aligned) };
}

test("two devices whose clocks drift apart stay aligned through a 15-minute session", async (t) => {
  const cues = [6, 890];
  const recordings = [
    device({ rate: 48000, audio: 70, page: -20, start: 0.4, seed: 11 }, cues),
    device(
      { rate: 44100, audio: -60, page: 35, start: 3.1, seed: 12, missing: { at: 500, seconds: 1.3 } },
      cues,
    ),
  ];
  const files = await Promise.all(
    recordings.map(async (r) => ({ ...r, audio: Buffer.from(await r.audio.arrayBuffer()) })),
  );
  const measured = await measure("long", files, { cues, tracks: [{}, {}] });
  const found = residuals(measured);
  t.diagnostic("difference between the tracks at each cue: " + milliseconds(found));
  for (const residual of found) assert.ok(Math.abs(residual) <= 50, milliseconds(found));

  assert.deepEqual(recordings[0].gaps, []);
  assert.equal(recordings[1].gaps.length, 1);
  assert.ok(Math.abs(recordings[1].gaps[0].frames / 44100 - 1.3) < 0.05);
  measured.forEach((track, i) => {
    assert.equal(track.duration, recordings[i].duration);
    assert.ok(Math.abs(track.duration - 900) < 0.1, `${track.duration} s`);
    assert.ok(Math.abs(track.offset - [0.4, 3.1][i]) < 0.03, `${track.offset} s`);
  });
  // The clocks differ enough for the test to mean something: one offset at the nominal rates fails.
  const uncorrected = residuals(measured, [48000, 44100]);
  assert.ok(Math.abs(uncorrected[1] - uncorrected[0]) > 100, milliseconds(uncorrected));
});

// ---- Two browsers, a real call and the served scripts ----

const slot = 0.5;
const own = [400, 500, 600, 700, 800, 900];
const partner = [1250, 1350, 1450, 1550, 1650, 1750];
const sequence = (seed, slots) => {
  const chance = random(seed);
  return Array.from({ length: slots }, () => Math.floor(chance() * 6));
};

// The fixture's microphone. It plays a tone sequence and the cues at set host times, which both
// pages share. After a stall it goes on from the right place, so a stall leaves only a blank.
const microphoneWorklet = `registerProcessor("fixture-microphone", class extends AudioWorkletProcessor {
  constructor({ processorOptions }) {
    super();
    Object.assign(this, processorOptions, { ahead: Infinity, phase: 0 });
  }
  process(inputs, [[output]]) {
    // Context time moves in steps, so the least distance to the host's clock is the true one.
    const ahead = Date.now() / 1000 - currentTime;
    if (ahead < this.ahead || ahead > this.ahead + 0.05) this.ahead = ahead;
    for (let i = 0; i < output.length; i++) {
      const time = this.ahead + currentTime + i / sampleRate;
      const tone = this.tones[this.order[Math.floor((time - this.start) / this.slot)]];
      if (tone) this.phase += (2 * Math.PI * tone) / sampleRate;
      output[i] = tone ? 0.2 * Math.sin(this.phase) : 0;
      for (const cue of this.cues) {
        if (time >= cue && time < cue + 0.05) output[i] += 0.4 * Math.sin(2 * Math.PI * 3000 * (time - cue));
      }
    }
    return true;
  }
});`;

// Runs in the page.
async function openFixture({ zero, ...sequence }) {
  const { Recorder, SessionClock, showStatus } = await import("/recorder.js");
  const sound = new AudioContext();
  await Promise.all([sound.resume(), sound.audioWorklet.addModule("/fixture-microphone.js")]);
  const microphone = sound.createMediaStreamDestination();
  const source = { numberOfInputs: 0, processorOptions: sequence };
  new AudioWorkletNode(sound, "fixture-microphone", source).connect(microphone);

  const recorder = new Recorder(new SessionClock(zero));
  showStatus(document.querySelector(".recorder"), recorder);
  window.fixture = {
    recorder,
    stream: microphone.stream,
    // The loudest of `hz` in what arrives from the partner.
    async heard(hz) {
      const node = new AnalyserNode(sound, { fftSize: 8192 });
      sound.createMediaStreamSource(this.remote).connect(node);
      await new Promise((done) => setTimeout(done, 700));
      const bins = new Float32Array(node.frequencyBinCount);
      node.getFloatFrequencyData(bins);
      return Math.max(...hz.map((f) => bins[Math.round((f * node.fftSize) / sound.sampleRate)]));
    },
    async call(offer) {
      this.peer?.close();
      const peer = (this.peer = new RTCPeerConnection());
      recorder.watch(peer);
      for (const track of this.stream.getTracks()) peer.addTrack(track, this.stream);
      peer.addEventListener("track", ({ streams }) => {
        this.remote = streams[0];
        const audio = new Audio();
        audio.srcObject = streams[0];
        audio.muted = true;
        audio.play();
      });
      if (offer) await peer.setRemoteDescription(offer);
      await peer.setLocalDescription();
      while (peer.iceGatheringState !== "complete") await new Promise((done) => setTimeout(done, 20));
      return peer.localDescription.toJSON();
    },
    async send(name) {
      const { audio, duration, offset, sampleRate } = recorder.recording;
      const response = await fetch("/store/" + name, { method: "PUT", body: audio });
      if (!response.ok) throw new Error("storage refused");
      return { duration, offset, sampleRate };
    },
  };
}

test("each browser keeps only its own microphone, through an outage, until storage has it", async (t) => {
  const stored = {};
  let refuse = true;
  await using server = createServer(async (req, res) => {
    const url = new URL(req.url, "http://" + req.headers.host);
    let response;
    if (url.pathname === "/session") {
      response = sitePage("Your session", recorderPanel("en") + "<p>Cue card</p>".repeat(60), 200, {
        "Content-Security-Policy":
          "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'",
      });
    } else if (url.pathname === "/fixture-microphone.js") {
      response = new Response(microphoneWorklet, { headers: { "Content-Type": "text/javascript" } });
    } else if (req.method === "PUT") {
      const body = await buffer(req);
      if (!refuse) stored[url.pathname.slice(7)] = body;
      response = new Response(null, { status: refuse ? 503 : 204 });
    } else {
      response = await contributor.fetch(new Request(url), { SITE_ORIGIN: url.origin });
    }
    res.writeHead(response.status, Object.fromEntries(response.headers));
    res.end(Buffer.from(await response.arrayBuffer()));
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");

  await using browser = await chromium.launch({
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"],
  });
  const zero = Date.now() - 5000;
  const pages = await Promise.all(
    [{ width: 390, height: 844 }, { width: 1366, height: 768 }].map(async (viewport) => {
      const context = await browser.newContext({ viewport });
      const page = await context.newPage();
      // Keep the recorder's audio context within reach, to interrupt it as a phone would.
      await page.addInitScript(() => {
        const Context = window.AudioContext;
        window.contexts = [];
        window.AudioContext = class extends Context {
          constructor(...options) {
            super(...options);
            window.contexts.push(this);
          }
        };
      });
      await page.goto(`http://127.0.0.1:${server.address().port}/session`);
      return page;
    }),
  );
  const [phone, laptop] = pages;
  const start = Date.now() / 1000 + 4;
  const slots = Math.floor((liveSeconds - 5) / slot);
  const orders = [sequence(21, slots), sequence(22, slots)];
  const cues = [3.25, liveSeconds - 7.25].map((at) => start + at);
  const tones = [own, partner];
  await Promise.all(
    pages.map((page, i) =>
      page.evaluate(openFixture, { zero, start, slot, tones: tones[i], order: orders[i], cues }),
    ),
  );
  const call = async () => {
    const offer = await phone.evaluate(() => fixture.call());
    const answer = await laptop.evaluate((offer) => fixture.call(offer), offer);
    await phone.evaluate((answer) => fixture.peer.setRemoteDescription(answer), answer);
  };
  const shows = async (page, text) => {
    const line = page.getByRole("region", { name: "Recording status" }).getByText(text);
    await line.waitFor({ timeout: 15_000 });
    const box = await line.boundingBox();
    const { width, height } = page.viewportSize();
    assert.ok(box.y >= 0 && box.y + box.height <= height && box.x + box.width <= width, text);
  };
  const until = (seconds) =>
    new Promise((done) => setTimeout(done, (start + seconds) * 1000 - Date.now()));

  // The constraints turn the browser's voice processing off on a real capture.
  const settings = await phone.evaluate(async () => {
    const { microphone } = await import("/recorder.js");
    const stream = await navigator.mediaDevices.getUserMedia({ audio: microphone });
    const [track] = stream.getAudioTracks();
    track.stop();
    return track.getSettings();
  });
  for (const name of ["echoCancellation", "noiseSuppression", "autoGainControl"]) {
    assert.equal(settings[name], false, name);
  }

  await shows(phone, "Not recording yet.");
  await shows(phone, "Connecting to your partner.");
  // The laptop starts later, so that the two offsets differ.
  await phone.evaluate(() => fixture.recorder.start(fixture.stream));
  await until(-1);
  await laptop.evaluate(() => fixture.recorder.start(fixture.stream));
  await call();
  for (const page of pages) {
    await page.evaluate(() => scrollTo(0, 800));
    await shows(page, "Recording your microphone.");
    await shows(page, "Connected to your partner.");
  }
  await until(3.5);
  // The partner's sound does reach the phone. It must not reach the phone's recording.
  assert.ok((await phone.evaluate((hz) => fixture.heard(hz), partner)) > -60);

  // The phone loses its network and the call. The laptop's audio is interrupted for a while.
  await phone.context().setOffline(true);
  await laptop.evaluate(() => fixture.peer.close());
  await shows(phone, "Connection lost.");
  // A page too busy to take the audio for a while loses none of it.
  await phone.evaluate(() => {
    const from = performance.now();
    while (performance.now() - from < 1000);
  });
  const offlineFrom = Date.now() / 1000 - start;
  await laptop.evaluate(async () => {
    const context = window.contexts[1];
    const resume = context.resume;
    context.resume = () => Promise.reject(new Error("still interrupted"));
    await context.suspend();
    setTimeout(() => delete context.resume, 1500);
    if (context.resume === resume) throw new Error("the interruption was not set up");
  });
  await shows(laptop, "Your microphone has stopped.");
  await shows(phone, "Recording your microphone.");
  await shows(laptop, "Recording your microphone.");
  const outage = Math.max(5, liveSeconds / 10);
  await until(offlineFrom + outage);
  const offlineTo = Date.now() / 1000 - start;
  await phone.context().setOffline(false);
  await call();
  for (const page of pages) await shows(page, "Connected to your partner.");

  await until(liveSeconds - 4.5);
  for (const page of pages) await page.evaluate(() => fixture.recorder.stop());

  // The first transfer fails, and the same audio is there for the next one.
  const recordings = [];
  for (const [i, page] of pages.entries()) {
    await shows(page, "Keep this page open until your recording is stored.");
    refuse = true;
    await assert.rejects(page.evaluate((name) => fixture.send(name), String(i)), /storage refused/);
    refuse = false;
    const metadata = await page.evaluate((name) => fixture.send(name), String(i));
    recordings.push({ ...metadata, audio: stored[i] });
    // Until storage confirms the track, stopping again gives the same recording.
    assert.equal(
      await page.evaluate(async () => {
        const { recorder } = fixture;
        return recorder.recording !== null && (await recorder.stop()) === recorder.recording;
      }),
      true,
    );
    assert.equal(
      await page.evaluate(() => !dispatchEvent(new Event("beforeunload", { cancelable: true }))),
      true,
    );
    await page.evaluate(() => fixture.recorder.acknowledge());
    await shows(page, "You can close this page.");
    assert.equal(await page.evaluate(() => fixture.recorder.recording), null);
    // Nothing the recorder still holds leads back to the audio.
    assert.equal(await page.evaluate(async () => (await fixture.recorder.stop()) === null), true);
    assert.equal(
      await page.evaluate(() => dispatchEvent(new Event("beforeunload", { cancelable: true }))),
      true,
    );
  }

  const first = start - zero / 1000;
  const measured = await measure("live", recordings, {
    cues: cues.map((at) => at - zero / 1000),
    tracks: [
      { start: first, slot, slots, tones: own, partner },
      { start: first, slot, slots, tones: partner, partner: own },
    ],
  });
  const found = residuals(measured);
  t.diagnostic(
    `${measured.map((track) => track.duration + " s").join(" and ")}; difference at each cue: ${milliseconds(found)}`,
  );
  for (const residual of found) assert.ok(Math.abs(residual) <= 50, milliseconds(found));
  // The interruption between the cues must not leave the laptop's later audio behind.
  assert.ok(Math.abs(found[1] - found[0]) <= 25, milliseconds(found));

  measured.forEach((track, i) => {
    assert.equal(track.channels, 1);
    assert.equal(track.duration, recordings[i].duration);
    assert.equal(track.rate, recordings[i].sampleRate);
    assert.ok(track.own > 0.15, `own microphone at ${track.own}`);
    assert.ok(track.partner < 0.005, `partner at ${track.partner}`);
  });
  // Every tone is where it was played, those from the phone's time offline among them. The laptop
  // lacks what the interruption took. A busy test machine can stall and blank a few slots.
  assert.ok(offlineTo - offlineFrom >= 4);
  assert.ok(offlineFrom > slot && offlineTo < slots * slot);
  const blanks = measured.map((track, i) => {
    const wrong = track.slots.filter((tone, n) => tone !== null && tone !== orders[i][n]);
    assert.deepEqual(wrong, [], `misplaced tones on track ${i + 1}`);
    return track.slots.filter((tone) => tone === null).length;
  });
  t.diagnostic(`blank slots of ${slots}: ${blanks.join(" and ")}`);
  const stalled = Math.max(2, slots / 50);
  assert.ok(blanks[0] <= stalled, `${blanks[0]} blank slots on the phone`);
  assert.ok(blanks[1] >= 1 && blanks[1] <= 5 + stalled, `${blanks[1]} blank slots on the laptop`);
});
