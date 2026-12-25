import { getPlatformProxy } from "wrangler";
import contributor, { authorizeRecording } from "../contributor.js";
import { migrate } from "./migrations.js";

export const origin = "https://parley.example";
export const profile = { first_language: "pt-BR", region: "Example region", age_band: "25-34" };
const terms = { TERMS_VERSION: "test-v1", TERMS_TEXT: "Synthetic test fixture" };
const json = { "Content-Type": "application/json" };
const octetStream = { "Content-Type": "application/octet-stream" };

export async function openEnv() {
  const platform = await getPlatformProxy({
    configPath: "wrangler.contributors.jsonc",
    persist: false,
  });
  const mailbox = [];
  const env = {
    ...platform.env,
    EMAIL: {
      async send(message) {
        mailbox.push(message);
      },
    },
    LINK_LIMITER: {
      async limit() {
        return { success: true };
      },
    },
    REPORT_LIMITER: {
      async limit() {
        return { success: true };
      },
    },
    EMAIL_FROM: "signin@example.invalid",
    SITE_ORIGIN: origin,
    CONTRIBUTOR_SIGNUP: "true",
    TEST_SHARE: "0",
    DEV_SHARE: "0",
    REPORT_TO: "operator@example.invalid",
    ...terms,
  };
  await migrate(env);
  return { platform, env, mailbox };
}

export function request(path, cookie = "", init = {}) {
  return new Request(origin + path, { ...init, headers: { origin, cookie, ...init.headers } });
}

export const submit = (env, path, fields, cookie = "") =>
  contributor.fetch(
    request(path, cookie, { method: "POST", body: new URLSearchParams(fields) }),
    env,
  );

// Sign in through the emailed link, create the profile and accept the terms.
export async function enroll(env, mailbox, address) {
  const link = await submit(env, "/link", { email: address });
  const intent = link.headers.get("set-cookie").split(";")[0];
  const token = new URL(mailbox.at(-1).text.match(/https:\/\/\S+/)[0]).hash.slice(1);
  const verified = await submit(env, "/verify", { token }, intent);
  const cookie = verified.headers
    .getSetCookie()
    .find((c) => c.startsWith("__Host-parley="))
    .split(";")[0];
  await submit(env, "/signup", profile, cookie);
  await submit(env, "/consent", { version: terms.TERMS_VERSION }, cookie);
  return { cookie, code: await authorizeRecording(request("/", cookie), env) };
}

export async function registerSession(env, id, speakerA, speakerB) {
  await env.DATASET.prepare("INSERT INTO sessions (id, speaker_a, speaker_b) VALUES (?, ?, ?)")
    .bind(id, speakerA, speakerB)
    .run();
}

// The browser's upload step: same-origin requests that carry only the session cookie.
export function recorder(env, cookie) {
  const call = async (method, path, body, headers) => {
    const response = await contributor.fetch(request(path, cookie, { method, body, headers }), env);
    const isJson = response.headers.get("content-type")?.startsWith("application/json");
    const parsed = isJson ? await response.json() : await response.text();
    return { status: response.status, body: parsed };
  };
  return {
    start: (session, fields) =>
      call("POST", `/track/${session}/start`, JSON.stringify(fields), json),
    part: (session, attempt, position, bytes) =>
      call(
        "PUT",
        `/track/${session}/part?attempt=${attempt}&position=${position}`,
        bytes,
        octetStream,
      ),
    complete: (session, fields) =>
      call("POST", `/track/${session}/complete`, JSON.stringify(fields), json),
  };
}

// Store one finished recording the way the recorder does: ask for the track's state, send
// what storage lacks, then complete. ``resend`` loses the acknowledgement of the first part.
export async function storeTrack(client, recording) {
  const { session, attempt, language, container, bytes, duration, offset, resend } = recording;
  const said = {
    device_class: recording.device_class ?? "laptop",
    room_noise: recording.room_noise ?? "quiet",
  };
  const state = await client.start(session, { language, container, attempt, ...said });
  if (state.status !== 200) return state;
  let { received, part_bytes: partBytes } = state.body;
  while (received < bytes.length) {
    const end = Math.min(received + partBytes, bytes.length);
    const chunk = bytes.subarray(received, end);
    let part = await client.part(session, attempt, received, chunk);
    if (resend && received === 0) part = await client.part(session, attempt, received, chunk);
    if (part.status !== 200) return part;
    received = part.body.received;
  }
  const completion = await client.complete(session, { attempt, duration, offset, ...said });
  return completion;
}

// The private bucket with its multipart calls recorded, so a test can count or intercept them.
export function spyBucket(real) {
  const calls = { complete: [], abort: [] };
  const bucket = {
    get: (...args) => real.get(...args),
    head: (...args) => real.head(...args),
    delete: (...args) => real.delete(...args),
    list: (...args) => real.list(...args),
    put: (...args) => real.put(...args),
    createMultipartUpload: (...args) => real.createMultipartUpload(...args),
    resumeMultipartUpload(key, uploadId) {
      const upload = real.resumeMultipartUpload(key, uploadId);
      return {
        key: upload.key,
        uploadId: upload.uploadId,
        uploadPart: (...args) => upload.uploadPart(...args),
        abort: (...args) => {
          calls.abort.push(key);
          return upload.abort(...args);
        },
        complete: (...args) => {
          calls.complete.push(key);
          return upload.complete(...args);
        },
      };
    },
  };
  return { bucket, calls };
}
