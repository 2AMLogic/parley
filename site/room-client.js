// The browser side of a room (site/room.js): the microphone check and the WebRTC call. It is
// served as /room.js to every participant, so it holds nothing private to a session.
export const roomClient = `"use strict";
(function () {
  const root = document.getElementById("room");
  if (!root) return;
  const element = (id) => document.getElementById(id);
  const role = root.dataset.role;
  const session = root.dataset.session;
  const step = (name) => {
    for (const el of root.querySelectorAll("[data-step]")) el.hidden = el.dataset.step !== name;
  };
  const status = (name) => {
    for (const el of root.querySelectorAll("[data-status]")) el.hidden = el.dataset.status !== name;
  };

  let stream, socket, peer, options, queued = [], remoteReady = false, restarted = false;

  async function checkMicrophone() {
    step("checking");
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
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

  function send(message) {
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

  function endCall() {
    hangUp();
    for (const track of stream.getTracks()) track.stop();
    status("closed");
  }

  function connect() {
    if (peer) return peer;
    peer = new RTCPeerConnection(options);
    peer.addEventListener("icecandidate", (event) => {
      if (event.candidate) send({ type: "candidate", candidate: event.candidate.toJSON() });
    });
    peer.addEventListener("track", (event) => {
      const audio = element("peer");
      audio.srcObject = event.streams[0];
      audio.play().catch(() => {
        audio.controls = true;
      });
    });
    peer.addEventListener("connectionstatechange", () => {
      const state = peer.connectionState;
      if (state === "connected") status("connected");
      else if (state === "failed" && role === "A" && !restarted) {
        restarted = true;
        offer({ iceRestart: true });
      }
    });
    for (const track of stream.getTracks()) peer.addTrack(track, stream);
    status("connecting");
    return peer;
  }

  async function offer(iceRestart) {
    const connection = connect();
    await connection.setLocalDescription(await connection.createOffer(iceRestart));
    send({ type: "offer", sdp: connection.localDescription.sdp });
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
      } else if (role === "A") {
        hangUp();
        offer();
      }
      return;
    }
    const connection = connect();
    if (message.type === "offer") {
      await connection.setRemoteDescription({ type: "offer", sdp: message.sdp });
      await connection.setLocalDescription(await connection.createAnswer());
      send({ type: "answer", sdp: connection.localDescription.sdp });
      await flush(connection);
    } else if (message.type === "answer") {
      await connection.setRemoteDescription({ type: "answer", sdp: message.sdp }).catch(() => {});
      await flush(connection);
    } else if (message.type === "candidate") {
      if (remoteReady) connection.addIceCandidate(message.candidate).catch(() => {});
      else queued.push(message.candidate);
    }
  }

  async function join() {
    step("call");
    status("waiting");
    try {
      const response = await fetch("/room/" + session + "/card");
      if (!response.ok) return endCall();
      const config = await response.json();
      options = { iceServers: config.iceServers, iceTransportPolicy: config.iceTransportPolicy };
      const scheme = location.protocol === "https:" ? "wss://" : "ws://";
      socket = new WebSocket(scheme + location.host + "/room/" + session + "/signal");
    } catch {
      return endCall();
    }
    socket.addEventListener("message", (event) => {
      try {
        receive(JSON.parse(event.data));
      } catch (error) {
        // A message that is not JSON, or that cannot be applied, is ignored.
      }
    });
    socket.addEventListener("close", endCall);
  }

  element("check").addEventListener("click", checkMicrophone);
  element("retry").addEventListener("click", checkMicrophone);
  element("join").addEventListener("click", join);
})();
`;
