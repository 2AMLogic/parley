// The browser side of a room (site/room.js): the microphone check, the WebRTC call, the recording
// and its upload. It is served as /room.js to every participant, so it holds nothing private to a
// session. It is an ES module, so it imports the recorder (site/recorder-client.js) instead of a
// copy, and the two share the one microphone stream.
export const roomClient = `import { Recorder, SessionClock, microphone, send, showStatus } from "/recorder.js";

const root = document.getElementById("room");
const element = (id) => document.getElementById(id);
const panel = document.querySelector(".recorder");
const role = root.dataset.role;
const session = root.dataset.session;
const questions = ["device-class", "room-noise"].map(element);
const conditions = () => ({ device_class: questions[0].value, room_noise: questions[1].value });
const step = (name) => {
  for (const el of root.querySelectorAll("[data-step]")) el.hidden = el.dataset.step !== name;
};
const status = (name) => {
  for (const el of root.querySelectorAll("[data-status]")) el.hidden = el.dataset.status !== name;
};

// The recorder panel: recording, connection and, once the recording is finished, its upload.
const recorder = new Recorder(new SessionClock(Number(root.dataset.zero)));
showStatus(panel, recorder);
const upload = (state, share) => {
  for (const el of panel.querySelectorAll("[data-upload]")) {
    el.hidden = el.dataset.upload !== state;
    const percent = el.querySelector("[data-percent]");
    if (percent) percent.textContent = Math.floor(share * 100);
  }
};
upload();

let stream, socket, peer, options, queued = [], remoteReady = false, restarted = false;
let attempts = 0, timer, opening = false, attempt, refusal = "";

async function checkMicrophone() {
  step("checking");
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: microphone });
  } catch (error) {
    step("denied");
    return;
  }
  const audio = new AudioContext();
  await audio.resume();
  const analyser = audio.createAnalyser();
  analyser.fftSize = 1024;
  audio.createMediaStreamSource(stream).connect(analyser);
  const samples = new Float32Array(analyser.fftSize);
  const meter = element("level");
  (function measure() {
    analyser.getFloatTimeDomainData(samples);
    let sum = 0;
    for (const sample of samples) sum += sample * sample;
    meter.value = Math.sqrt(sum / samples.length);
    if (meter.value > 0.02) {
      audio.close();
      step("passed");
    } else requestAnimationFrame(measure);
  })();
}

function transmit(message) {
  if (socket && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
}

function hangUp() {
  if (peer) peer.close();
  peer = null;
  queued = [];
  remoteReady = false;
  restarted = false;
  element("peer").srcObject = null;
}

// Nothing was recorded. The microphone is given back and the page says to reload.
function endCall() {
  clearTimeout(timer);
  socket?.close();
  socket = null;
  hangUp();
  for (const track of stream.getTracks()) track.stop();
  status("closed");
}

// The room is out of reach. The recording is not affected: the microphone stays open and the
// room is joined again, after a wait that doubles each time, up to half a minute.
function lostRoom() {
  const stale = socket;
  socket = null;
  stale?.close();
  hangUp();
  status("reconnecting");
  clearTimeout(timer);
  timer = setTimeout(rejoin, Math.min(1000 * 2 ** attempts++, 30000));
}

function connect() {
  if (peer) return peer;
  const connection = (peer = new RTCPeerConnection(options));
  recorder.watch(connection);
  connection.addEventListener("icecandidate", (event) => {
    if (event.candidate) transmit({ type: "candidate", candidate: event.candidate.toJSON() });
  });
  connection.addEventListener("track", (event) => {
    const audio = element("peer");
    audio.srcObject = event.streams[0];
    audio.play().catch(() => {
      audio.controls = true;
    });
  });
  connection.addEventListener("connectionstatechange", () => {
    // A connection that was hung up says nothing about the call.
    if (connection !== peer) return;
    const state = connection.connectionState;
    if (state === "connected") status("connected");
    else if (state === "failed" && role === "A" && !restarted) {
      restarted = true;
      offer({ iceRestart: true });
    }
  });
  for (const track of stream.getTracks()) connection.addTrack(track, stream);
  status("connecting");
  return connection;
}

async function offer(iceRestart) {
  const connection = connect();
  await connection.setLocalDescription(await connection.createOffer(iceRestart));
  transmit({ type: "offer", sdp: connection.localDescription.sdp });
}

async function flush(connection) {
  remoteReady = true;
  for (const candidate of queued) connection.addIceCandidate(candidate).catch(() => {});
  queued = [];
}

async function receive(message) {
  if (message.type === "peer") {
    if (message.state === "left") {
      status("left");
      hangUp();
    } else {
      // A participant joined, or came back: the call is made again from the start.
      hangUp();
      status("waiting");
      if (role === "A") offer();
    }
    return;
  }
  const connection = connect();
  if (message.type === "offer") {
    await connection.setRemoteDescription({ type: "offer", sdp: message.sdp });
    await connection.setLocalDescription(await connection.createAnswer());
    transmit({ type: "answer", sdp: connection.localDescription.sdp });
    await flush(connection);
  } else if (message.type === "answer") {
    await connection.setRemoteDescription({ type: "answer", sdp: message.sdp }).catch(() => {});
    await flush(connection);
  } else if (message.type === "candidate") {
    if (remoteReady) connection.addIceCandidate(message.candidate).catch(() => {});
    else queued.push(message.candidate);
  }
}

// Joins the room: first its connection details, then the signalling socket. Any failure counts
// as the room being out of reach, and nothing that was recorded is lost by it.
async function rejoin() {
  if (opening || socket) return;
  opening = true;
  clearTimeout(timer);
  try {
    const response = await fetch("/room/" + session + "/card", { cache: "no-store" });
    if (!response.ok) throw new Error("The room did not answer");
    const config = await response.json();
    options = { iceServers: config.iceServers, iceTransportPolicy: config.iceTransportPolicy };
    const scheme = location.protocol === "https:" ? "wss://" : "ws://";
    const made = (socket = new WebSocket(scheme + location.host + "/room/" + session + "/signal"));
    made.addEventListener("open", () => {
      if (socket !== made) return;
      attempts = 0;
      status("waiting");
    });
    made.addEventListener("message", (event) => {
      if (socket !== made) return;
      try {
        receive(JSON.parse(event.data)).catch(() => {
          // A message that cannot be applied is ignored.
        });
      } catch (error) {
        // A message that is not JSON is ignored.
      }
    });
    made.addEventListener("close", () => {
      if (socket === made) lostRoom();
    });
  } catch (error) {
    lostRoom();
  } finally {
    opening = false;
  }
}

async function join() {
  if (recorder.state !== "idle") return;
  if (!questions.every((select) => select.reportValidity())) return;
  step("call");
  status("waiting");
  try {
    // From the click, where alone a browser may start audio. The recorder holds the microphone
    // before the room is joined, so a join that fails loses nothing that was recorded.
    await recorder.start(stream);
  } catch (error) {
    return endCall();
  }
  element("finish").hidden = false;
  rejoin();
}

// Ends the recording and sends it to storage. A refusal that trying again cannot change leaves
// the recording in the page, with a way to try again and to report the problem.
async function finish() {
  element("finish").hidden = true;
  element("again").hidden = true;
  attempt ??= crypto.randomUUID();
  try {
    await send(
      recorder,
      { session, language: root.dataset.language, attempt, ...conditions() },
      { progress: upload },
    );
    refusal = "";
    upload();
  } catch (error) {
    refusal = error.message;
    upload("failed");
    element("again").hidden = false;
  }
}

// The report is sent from this page without leaving it, so a recording still held here is not
// lost. What the page showed at the time travels with it.
const form = element("report-form");
form?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const note = (name) => {
    for (const el of form.querySelectorAll("[data-report]")) el.hidden = el.dataset.report !== name;
  };
  const button = form.querySelector("button");
  note();
  button.disabled = true;
  form.querySelector('[name="status"]').value = [
    "recording: " + recorder.state,
    "connection: " + recorder.connection,
    refusal && "upload: " + refusal,
  ]
    .filter(Boolean)
    .join("; ")
    .slice(0, 300);
  let sent = false;
  try {
    const response = await fetch("/report", {
      method: "POST",
      cache: "no-store",
      body: new URLSearchParams(new FormData(form)),
    });
    sent = response.ok;
  } catch (error) {
    // The note below says that the report did not leave.
  }
  note(sent ? "sent" : "failed");
  button.disabled = false;
});

element("check").addEventListener("click", checkMicrophone);
element("retry").addEventListener("click", checkMicrophone);
element("join").addEventListener("click", join);
element("finish").addEventListener("click", finish);
element("again").addEventListener("click", finish);
// The network leaving is the room out of reach. Its return joins the room again at once.
addEventListener("offline", () => {
  if (recorder.state !== "idle") lostRoom();
});
addEventListener("online", () => {
  if (recorder.state !== "idle" && !socket) {
    clearTimeout(timer);
    rejoin();
  }
});
`;
