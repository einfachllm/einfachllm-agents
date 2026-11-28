import { useCallback, useEffect, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import * as api from "./api.ts";
import type { UiEvent } from "./api.ts";
import { t } from "./i18n.ts";

type Item =
  | { kind: "user"; text: string }
  | { kind: "agent"; text: string }
  | { kind: "tool_call"; tool: string; args: Record<string, unknown> }
  | { kind: "tool_result"; tool: string; ok: boolean; summary: string }
  | { kind: "confirm"; callId: string; tool: string; args: Record<string, unknown>; hint: string; answer?: boolean }
  | { kind: "error"; text: string };

function errorText(status: number, message: string): string {
  if (status === 401) return t("expired");
  if (status === 403) return t("forbidden");
  if (status === 502) return t("agentUnreachable");
  return `${t("error")} ${message}`;
}

function value(v: unknown): string {
  return typeof v === "string" ? v : JSON.stringify(v);
}

function ConfirmCard(props: { item: Extract<Item, { kind: "confirm" }>; disabled: boolean; onAnswer: (yes: boolean) => void }) {
  const { item } = props;
  return (
    <div className="confirm" role="group" aria-label={t("confirmTitle")}>
      <div className="confirm-title">{t("confirmTitle")}</div>
      <p className="confirm-lead">{t("confirmLead")}</p>
      <table>
        <tbody>
          <tr>
            <th>{t("tool")}</th>
            <td><code>{item.tool}</code></td>
          </tr>
          {Object.entries(item.args).map(([k, v]) => (
            <tr key={k}>
              <th>{k}</th>
              <td><code>{value(v)}</code></td>
            </tr>
          ))}
        </tbody>
      </table>
      {item.answer === undefined ? (
        <div className="confirm-actions">
          <button className="primary" disabled={props.disabled} onClick={() => props.onAnswer(true)}>{t("run")}</button>
          <button disabled={props.disabled} onClick={() => props.onAnswer(false)}>{t("decline")}</button>
        </div>
      ) : (
        <div className={item.answer ? "answer yes" : "answer no"}>{item.answer ? t("confirmed") : t("declined")}</div>
      )}
    </div>
  );
}

function Chat(props: { agent: { name: string; description: string } | null; user: string; onSignedOut: () => void }) {
  const [conversation, setConversation] = useState<string | null>(null);
  const [items, setItems] = useState<Item[]>([]);
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState("");
  const bottom = useRef<HTMLDivElement>(null);

  const start = useCallback(async () => {
    setItems([]);
    setConversation(await api.newConversation());
  }, []);

  useEffect(() => {
    start().catch(() => props.onSignedOut());
  }, [start]);

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [items, busy]);

  const pending = items.some((i) => i.kind === "confirm" && i.answer === undefined);

  function onEvent(e: UiEvent) {
    setItems((prev) => {
      switch (e.type) {
        case "text":
          return [...prev, { kind: "agent", text: e.text }];
        case "tool_call":
          return [...prev, { kind: "tool_call", tool: e.tool, args: e.args }];
        case "tool_result":
          return [...prev, { kind: "tool_result", tool: e.tool, ok: e.ok, summary: e.summary }];
        case "confirm":
          return [...prev, { kind: "confirm", callId: e.callId, tool: e.tool, args: e.args, hint: e.hint }];
        case "error":
          return [...prev, { kind: "error", text: errorText(e.status, e.message) }];
        case "done":
          return e.state === "failed" && !prev.some((i, n) => n === prev.length - 1 && i.kind === "agent")
            ? [...prev, { kind: "error", text: t("stateFailed") }]
            : prev;
        default:
          return prev;
      }
    });
  }

  async function runStream(fn: () => Promise<void>) {
    setBusy(true);
    try {
      await fn();
    } catch (e) {
      if (e instanceof api.HttpError && e.status === 401) return props.onSignedOut();
      const status = e instanceof api.HttpError ? e.status : 502;
      setItems((prev) => [...prev, { kind: "error", text: errorText(status, (e as Error).message) }]);
    } finally {
      setBusy(false);
    }
  }

  function send() {
    const text = draft.trim();
    if (!text || !conversation || busy || pending) return;
    setDraft("");
    setItems((prev) => [...prev, { kind: "user", text }]);
    runStream(() => api.sendMessage(conversation, text, onEvent));
  }

  function answerConfirm(callId: string, yes: boolean) {
    if (!conversation) return;
    setItems((prev) => prev.map((i) => (i.kind === "confirm" && i.callId === callId ? { ...i, answer: yes } : i)));
    runStream(() => api.answer(conversation, callId, yes, onEvent));
  }

  function onKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  }

  async function signOut() {
    const url = await api.logout().catch(() => "/");
    window.location.assign(url);
  }

  return (
    <div className="shell">
      <header>
        <div>
          <div className="agent-name">{props.agent?.name ?? "…"}</div>
          <div className="agent-desc">{props.agent?.description}</div>
        </div>
        <div className="header-actions">
          <span className="user">{props.user}</span>
          <button onClick={() => start()} disabled={busy}>{t("newChat")}</button>
          <button onClick={signOut}>{t("signOut")}</button>
        </div>
      </header>
      <main className="log" aria-live="polite">
        {items.length === 0 && <p className="empty">{t("empty")}</p>}
        {items.map((item, n) => {
          switch (item.kind) {
            case "user":
              return <div key={n} className="bubble user"><span className="who">{t("you")}</span>{item.text}</div>;
            case "agent":
              return <div key={n} className="bubble agent"><span className="who">{props.agent?.name}</span>{item.text}</div>;
            case "tool_call":
              return <div key={n} className="activity">{t("calls")} <code>{item.tool}</code> <code className="args">{JSON.stringify(item.args)}</code></div>;
            case "tool_result":
              return (
                <details key={n} className={item.ok ? "activity" : "activity bad"}>
                  <summary><code>{item.tool}</code> {item.ok ? t("result") : t("failed")}</summary>
                  <code className="args">{item.summary}</code>
                </details>
              );
            case "confirm":
              return <ConfirmCard key={n} item={item} disabled={busy} onAnswer={(yes) => answerConfirm(item.callId, yes)} />;
            case "error":
              return <div key={n} className="error" role="alert">{item.text}</div>;
          }
        })}
        {busy && <div className="working">{t("working")}</div>}
        <div ref={bottom} />
      </main>
      <footer>
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKey}
          placeholder={t("placeholder")}
          disabled={!conversation || busy || pending}
          rows={3}
          maxLength={8000}
        />
        <button className="primary" onClick={send} disabled={!draft.trim() || !conversation || busy || pending}>{t("send")}</button>
      </footer>
    </div>
  );
}

function SignIn() {
  const error = new URLSearchParams(window.location.search).get("login_error");
  return (
    <div className="signin">
      <h1>Agent</h1>
      <p>{t("signInLead")}</p>
      {error && <p className="error" role="alert">{error === "expired" ? t("loginExpired") : t("loginFailed")}</p>}
      <a className="button primary" href="/auth/login">{t("signIn")}</a>
    </div>
  );
}

export function App() {
  const [user, setUser] = useState<{ name: string } | null | undefined>(undefined);
  const [agent, setAgent] = useState<{ name: string; description: string } | null>(null);

  useEffect(() => {
    api.me().then(setUser, () => setUser(null));
  }, []);

  useEffect(() => {
    if (!user) return;
    api.agentInfo().then(setAgent, () => setAgent({ name: "agent", description: t("agentUnreachable") }));
    if (window.location.search) window.history.replaceState(null, "", "/");
  }, [user]);

  if (user === undefined) return null;
  if (user === null) return <SignIn />;
  return <Chat agent={agent} user={user.name} onSignedOut={() => setUser(null)} />;
}
