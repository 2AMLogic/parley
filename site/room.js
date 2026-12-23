// A room is one paired session (site/pair.js). A contributor's browser receives only its own
// role's half of the card, and a Durable Object relays the WebRTC signalling between the two
// browsers, which send audio to each other directly (docs/decisions/0001-stack.md).
import { page, roomPage } from "./pages.js";

const roles = ["A", "B"];
const sessionFormat = /^SE\d{4}$/;
const signals = ["offer", "answer", "candidate"];

export class Room {
  constructor() {
    this.peers = {};
  }

  // The Worker has authorized the request and names the caller's role in X-Parley-Role.
  async fetch(request) {
    const role = request.headers.get("X-Parley-Role");
    if (!roles.includes(role) || request.headers.get("Upgrade") !== "websocket") {
      return new Response(null, { status: 400 });
    }
    const [client, server] = Object.values(new WebSocketPair());
    this.peers[role]?.close(4000, "Replaced by a newer connection");
    this.peers[role] = server;
    server.accept();
    server.addEventListener("message", (event) => this.relay(role, event));
    server.addEventListener("close", () => this.leave(role, server));
    server.addEventListener("error", () => this.leave(role, server));
    if (this.peers[role === "A" ? "B" : "A"]) this.announce("joined");
    return new Response(null, { status: 101, webSocket: client });
  }

  announce(state) {
    const message = JSON.stringify({ type: "peer", state });
    for (const socket of Object.values(this.peers)) this.send(socket, message);
  }

  send(socket, message) {
    try {
      socket.send(message);
    } catch {
      // A socket that is closing gets no more messages.
    }
  }

  relay(role, event) {
    const other = this.peers[role === "A" ? "B" : "A"];
    if (!other || typeof event.data !== "string" || event.data.length > 65536) return;
    let message;
    try {
      message = JSON.parse(event.data);
    } catch {
      return;
    }
    if (signals.includes(message?.type)) this.send(other, event.data);
  }

  leave(role, socket) {
    // A newer connection for the same role has replaced this one: the peer is still there.
    if (this.peers[role] !== socket) return;
    delete this.peers[role];
    if (Object.keys(this.peers).length) this.announce("left");
  }
}

// The caller's role in the session, with only that role's half of the card.
async function assignment(env, id, code) {
  if (!sessionFormat.test(id)) return null;
  const row = await env.DATASET.prepare(
    `
    SELECT s.id AS session,
           CASE WHEN s.speaker_a=? THEN 'A' ELSE 'B' END AS role,
           CASE WHEN s.speaker_a=? THEN r.half_a ELSE r.half_b END AS half
    FROM sessions s JOIN rooms r ON r.session=s.id
    WHERE s.id=? AND ? IN (s.speaker_a, s.speaker_b)
  `,
  )
    .bind(code, code, id, code)
    .first();
  return row && { session: row.session, role: row.role, card: JSON.parse(row.half) };
}

// The zero of the session clock, in server milliseconds: set when a participant first opens the
// room, and the same for both from then on. A recorder can start only after its page is open,
// so the zero always precedes both recordings.
async function clockZero(env, session) {
  const db = env.DATASET;
  await db.prepare("UPDATE rooms SET clock_zero=? WHERE session=? AND clock_zero IS NULL")
    .bind(Date.now(), session)
    .run();
  return (await db.prepare("SELECT clock_zero FROM rooms WHERE session=?").bind(session).first())
    ?.clock_zero;
}

// ROOM_ICE_SERVERS is a JSON list of RTCIceServer values. With a TURN server among them the
// call goes only through the relay, so neither browser learns the other's address.
export function iceConfig(env) {
  let servers;
  try {
    servers = JSON.parse(env.ROOM_ICE_SERVERS ?? "[]");
  } catch {
    return null;
  }
  if (!Array.isArray(servers)) return null;
  const iceServers = [];
  let relay = false;
  for (const server of servers) {
    const urls = typeof server?.urls === "string" ? [server.urls] : server?.urls;
    if (
      !Array.isArray(urls) ||
      !urls.length ||
      !urls.every((url) => typeof url === "string" && /^(?:stun|turn)s?:\S+$/i.test(url))
    ) {
      return null;
    }
    iceServers.push({ ...server, urls });
    if (urls.some((url) => /^turns?:/i.test(url))) relay = true;
  }
  return { iceServers, iceTransportPolicy: relay ? "relay" : "all" };
}

// `code` is the speaker that authorizeRecording admitted. `routes` are the path segments after
// the session ID: "card" is the JSON the browser reads before joining, "signal" upgrades to the
// room's WebSocket, and none is the page.
export async function room(request, env, id, routes, code) {
  const [route] = routes;
  const signal = route === "signal";
  const refuse = (status, title, body) =>
    signal ? new Response(null, { status }) : page(title, body, status);
  if (routes.length > 1) return refuse(404, "Page unavailable", "");
  if (!code) {
    return refuse(
      403,
      "Recording is unavailable",
      '<p>Sign in with the contributor account assigned to this room, with the current terms accepted. <a href="/">Go to your account</a>.</p>',
    );
  }
  if (signal && request.headers.get("Origin") !== env.SITE_ORIGIN) {
    return new Response(null, { status: 403 });
  }
  const assigned = await assignment(env, id, code);
  if (!assigned) {
    return refuse(
      404,
      "Room unavailable",
      "<p>This room does not exist, or it is assigned to other speakers.</p>",
    );
  }
  if (signal) {
    return env.ROOM.get(env.ROOM.idFromName(assigned.session)).fetch(
      "https://room.invalid/signal",
      {
        headers: { Upgrade: "websocket", "X-Parley-Role": assigned.role },
      },
    );
  }
  if (route === "card") {
    const config = iceConfig(env);
    if (!config) return refuse(503, "Room connection unavailable", "");
    return Response.json(
      { ...assigned, ...config },
      { headers: { "Cache-Control": "no-store" } },
    );
  }
  if (route) return refuse(404, "Page unavailable", "");
  return roomPage({
    ...assigned,
    code,
    zero: await clockZero(env, assigned.session),
    report: Boolean(env.REPORT_TO),
  });
}
