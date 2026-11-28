// The server's API (server/app.ts). The session is an httpOnly cookie, so
// nothing here holds a token.

export type UiEvent =
  | { type: "status"; state: string }
  | { type: "text"; text: string }
  | { type: "tool_call"; tool: string; args: Record<string, unknown> }
  | { type: "tool_result"; tool: string; ok: boolean; summary: string }
  | { type: "confirm"; callId: string; tool: string; args: Record<string, unknown>; hint: string }
  | { type: "done"; state: string }
  | { type: "error"; status: number; message: string };

export class HttpError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function check(res: Response): Promise<Response> {
  if (res.ok) return res;
  let message = res.statusText;
  try {
    const body = (await res.json()) as { error?: string };
    if (body.error) message = body.error;
  } catch {
    // keep the status text
  }
  throw new HttpError(res.status, message);
}

function post(path: string, body: unknown): Promise<Response> {
  return fetch(path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  }).then(check);
}

export async function me(): Promise<{ name: string } | null> {
  const res = await fetch("/api/me", { credentials: "same-origin" });
  if (res.status === 401) return null;
  return (await check(res)).json();
}

export async function agentInfo(): Promise<{ name: string; description: string }> {
  return (await check(await fetch("/api/agent", { credentials: "same-origin" }))).json();
}

export async function newConversation(): Promise<string> {
  return ((await (await post("/api/conversations", {})).json()) as { id: string }).id;
}

export async function logout(): Promise<string> {
  return ((await (await post("/auth/logout", {})).json()) as { logoutUrl: string }).logoutUrl;
}

/** Calls `onEvent` for every line of the run's stream. */
async function stream(path: string, body: unknown, onEvent: (e: UiEvent) => void): Promise<void> {
  const res = await post(path, body);
  if (!res.body) return;
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let nl: number;
    while ((nl = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, nl).trim();
      buffer = buffer.slice(nl + 1);
      if (line) onEvent(JSON.parse(line) as UiEvent);
    }
  }
}

export function sendMessage(conversation: string, text: string, onEvent: (e: UiEvent) => void) {
  return stream(`/api/conversations/${encodeURIComponent(conversation)}/messages`, { text }, onEvent);
}

export function answer(conversation: string, callId: string, confirmed: boolean, onEvent: (e: UiEvent) => void) {
  return stream(`/api/conversations/${encodeURIComponent(conversation)}/confirmations`, { callId, confirmed }, onEvent);
}
