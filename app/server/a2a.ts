// What the app sends to the agent and what it shows of the agent's answer.
//
// The agent is an ADK agent served over A2A 1.0 (einfachllm_agent.serve). ADK
// carries function calls and responses as data parts tagged in their metadata
// (`adk_type`), and a call that needs a human's yes pauses the task in
// INPUT_REQUIRED with an `adk_request_confirmation` function call. This module
// turns that stream into a few UI events and builds the confirmation answer.
// It is pure: no I/O, no sessions; app.ts owns those.

import { randomUUID } from "node:crypto";
import { Role, TaskState } from "@a2a-js/sdk";
import type { Message, Part, StreamResponse } from "@a2a-js/sdk";

export const CONFIRM = "adk_request_confirmation";
const TYPE_KEY = "adk_type";

/** One pending "may I run this?" question of the agent. */
export interface Confirmation {
  /** id of the adk_request_confirmation call: the answer must name it */
  callId: string;
  /** the A2A task waiting for the answer */
  taskId: string;
  /** the tool the agent wants to run and its arguments, for the person to judge */
  tool: string;
  args: Record<string, unknown>;
  hint: string;
}

/** What the browser gets, one JSON object per line. */
export type UiEvent =
  | { type: "status"; state: string }
  | { type: "text"; text: string }
  | { type: "tool_call"; tool: string; args: Record<string, unknown> }
  | { type: "tool_result"; tool: string; ok: boolean; summary: string }
  | { type: "confirm"; callId: string; tool: string; args: Record<string, unknown>; hint: string }
  | { type: "done"; state: string }
  | { type: "error"; status: number; message: string };

const STATE_NAMES: Record<number, string> = {
  [TaskState.TASK_STATE_SUBMITTED]: "submitted",
  [TaskState.TASK_STATE_WORKING]: "working",
  [TaskState.TASK_STATE_COMPLETED]: "completed",
  [TaskState.TASK_STATE_FAILED]: "failed",
  [TaskState.TASK_STATE_CANCELED]: "canceled",
  [TaskState.TASK_STATE_INPUT_REQUIRED]: "input_required",
  [TaskState.TASK_STATE_REJECTED]: "rejected",
  [TaskState.TASK_STATE_AUTH_REQUIRED]: "auth_required",
};

export function stateName(state: number | undefined): string {
  return (state !== undefined && STATE_NAMES[state]) || "unknown";
}

/** A run ends in one of these; the stream is over and the UI may send again. */
export function isFinal(state: string): boolean {
  return ["completed", "failed", "canceled", "rejected", "input_required", "auth_required"].includes(state);
}

function emptyMessage(): Message {
  return {
    messageId: randomUUID(),
    contextId: "",
    taskId: "",
    role: Role.ROLE_USER,
    parts: [],
    metadata: undefined,
    extensions: [],
    referenceTaskIds: [],
  };
}

function part(content: Part["content"], metadata?: Record<string, unknown>): Part {
  return { content, metadata, filename: "", mediaType: "" };
}

/** A person's text turn in the conversation `contextId`. */
export function textMessage(contextId: string, text: string): Message {
  return { ...emptyMessage(), contextId, parts: [part({ $case: "text", value: text })] };
}

/** The person's answer to one confirmation: exactly the response ADK asked for. */
export function confirmationMessage(contextId: string, c: Confirmation, confirmed: boolean): Message {
  return {
    ...emptyMessage(),
    contextId,
    taskId: c.taskId,
    parts: [
      part(
        { $case: "data", value: { id: c.callId, name: CONFIRM, response: { confirmed } } },
        { [TYPE_KEY]: "function_response" },
      ),
    ],
  };
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

const MAX_SUMMARY = 400;

function summarize(response: unknown): { ok: boolean; summary: string } {
  // The template's tool servers answer {ok, result | error}; the gateway's MCP
  // layer wraps that in a call result. Show a short line, never a whole manifest.
  const r = asRecord(response);
  const inner = asRecord(r.result ?? r);
  const ok = !(r.isError === true || inner.ok === false || r.error !== undefined);
  let text = JSON.stringify(response);
  if (text === undefined) text = "";
  return { ok, summary: text.length > MAX_SUMMARY ? text.slice(0, MAX_SUMMARY) + "…" : text };
}

/** Folds the agent's stream into UI events, keeping what the app must remember. */
export class StreamReader {
  taskId = "";
  state = "unknown";
  readonly confirms: Confirmation[] = [];
  /** Ids of the tool calls paused for a confirmation. ADK answers each with a
   * placeholder result ("requires confirmation") that is no tool outcome. */
  private paused = new Set<string>();

  read(ev: StreamResponse): UiEvent[] {
    const p = ev.payload;
    if (!p) return [];
    switch (p.$case) {
      case "task": {
        this.taskId = p.value.id;
        return this.status(p.value.status?.state);
      }
      case "statusUpdate": {
        this.taskId = p.value.taskId || this.taskId;
        return [...this.message(p.value.status?.message), ...this.status(p.value.status?.state)];
      }
      case "artifactUpdate": {
        // ADK's A2A executor repeats the last status message as the task's
        // artifact when the run completes; showing it again would double it.
        return [];
      }
      case "message": {
        return this.message(p.value);
      }
    }
    return [];
  }

  /** UI events for the parts of one agent message; remembers its confirmations. */
  private message(message: Message | undefined): UiEvent[] {
    const events: UiEvent[] = [];
    if (!message || message.role !== Role.ROLE_AGENT) return events;
    for (const p of message.parts) {
      const c = p.content;
      if (!c) continue;
      if (c.$case === "text") {
        if (c.value.trim()) events.push({ type: "text", text: c.value });
        continue;
      }
      if (c.$case !== "data") continue;
      const kind = asRecord(p.metadata)[TYPE_KEY];
      const data = asRecord(c.value);
      if (kind === "function_call" && data.name === CONFIRM) {
        const args = asRecord(data.args);
        const original = asRecord(args.originalFunctionCall);
        const confirmation = asRecord(args.toolConfirmation);
        if (typeof original.id === "string") this.paused.add(original.id);
        if (typeof data.id !== "string" || !data.id) continue; // an answer could not name it
        // ADK sends the request while the run works and again with the
        // INPUT_REQUIRED status that ends it: one question, asked once.
        if (this.confirms.some((x) => x.callId === data.id)) continue;
        const conf: Confirmation = {
          callId: data.id,
          taskId: this.taskId,
          tool: typeof original.name === "string" ? original.name : "unknown",
          args: asRecord(original.args),
          hint: typeof confirmation.hint === "string" ? confirmation.hint : "",
        };
        this.confirms.push(conf);
        events.push({ type: "confirm", callId: conf.callId, tool: conf.tool, args: conf.args, hint: conf.hint });
      } else if (kind === "function_call" && typeof data.name === "string") {
        events.push({ type: "tool_call", tool: data.name, args: asRecord(data.args) });
      } else if (kind === "function_response" && typeof data.name === "string" && data.name !== CONFIRM) {
        if (typeof data.id === "string" && this.paused.has(data.id)) continue;
        events.push({ type: "tool_result", tool: data.name, ...summarize(data.response) });
      }
    }
    return events;
  }

  private status(state: number | undefined): UiEvent[] {
    const name = stateName(state);
    if (name === this.state || name === "unknown") return [];
    this.state = name;
    return [{ type: "status", state: name }];
  }
}
