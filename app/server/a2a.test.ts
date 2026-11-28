import { test } from "node:test";
import assert from "node:assert/strict";
import { Role, TaskState } from "@a2a-js/sdk";
import type { Message, Part, StreamResponse } from "@a2a-js/sdk";
import { CONFIRM, StreamReader, confirmationMessage, textMessage } from "./a2a.ts";

const data = (value: unknown, type: string): Part => ({
  content: { $case: "data", value },
  metadata: { adk_type: type },
  filename: "",
  mediaType: "",
});
const text = (value: string): Part => ({ content: { $case: "text", value }, metadata: undefined, filename: "", mediaType: "" });

function agentMessage(parts: Part[], role = Role.ROLE_AGENT): Message {
  return { messageId: "m", contextId: "", taskId: "", role, parts, metadata: undefined, extensions: [], referenceTaskIds: [] };
}

function status(state: TaskState, message?: Message, taskId = "t1"): StreamResponse {
  return {
    payload: {
      $case: "statusUpdate",
      value: { taskId, contextId: "c1", status: { state, message, timestamp: undefined }, metadata: undefined },
    },
  };
}

// The shape ADK 2.15 sends when a tool needs a human's yes (seen on the wire).
const confirmCall = data(
  {
    id: "adk-confirm-1",
    name: CONFIRM,
    args: {
      originalFunctionCall: { id: "call-1", name: "helm__rollback_release", args: { name: "web", namespace: "demo", revision: 1, dry_run: false } },
      toolConfirmation: { hint: "Please approve or reject the tool call", confirmed: false },
    },
  },
  "function_call",
);

test("a confirmation request becomes a confirm event and is remembered with its task", () => {
  const r = new StreamReader();
  const events = r.read(status(TaskState.TASK_STATE_INPUT_REQUIRED, agentMessage([confirmCall])));
  assert.deepEqual(events, [
    {
      type: "confirm",
      callId: "adk-confirm-1",
      tool: "helm__rollback_release",
      args: { name: "web", namespace: "demo", revision: 1, dry_run: false },
      hint: "Please approve or reject the tool call",
    },
    { type: "status", state: "input_required" },
  ]);
  assert.equal(r.state, "input_required");
  assert.deepEqual(r.confirms.map((c) => [c.callId, c.taskId]), [["adk-confirm-1", "t1"]]);
});

test("the request ADK repeats with INPUT_REQUIRED is one question, and the paused call's placeholder is no result", () => {
  // The order seen on the wire from ADK 2.15: the request while working, the
  // placeholder answer to the paused call, then the request again as the
  // INPUT_REQUIRED status that ends the run.
  const r = new StreamReader();
  const original = { id: "call-1", name: "helm__rollback_release", args: { dry_run: false } };
  const ask = data({ id: "adk-confirm-1", name: CONFIRM, args: { originalFunctionCall: original, toolConfirmation: { hint: "" } } }, "function_call");
  const placeholder = data(
    { id: "call-1", name: "helm__rollback_release", response: { error: "This tool call requires confirmation, please approve or reject." } },
    "function_response",
  );
  const other = data({ id: "call-0", name: "helm__rollback_release", response: { ok: true, result: "dry run ok" } }, "function_response");
  const events = [
    ...r.read(status(TaskState.TASK_STATE_WORKING, agentMessage([other, ask]))),
    ...r.read(status(TaskState.TASK_STATE_WORKING, agentMessage([placeholder]))),
    ...r.read(status(TaskState.TASK_STATE_INPUT_REQUIRED, agentMessage([ask]))),
  ];
  assert.deepEqual(events.map((e) => e.type), ["tool_result", "confirm", "status", "status"]);
  assert.equal(r.confirms.length, 1);
});

test("a confirmation without an id is not offered: its answer could not name it", () => {
  const r = new StreamReader();
  const noId = data({ name: CONFIRM, args: {} }, "function_call");
  assert.deepEqual(r.read(status(TaskState.TASK_STATE_INPUT_REQUIRED, agentMessage([noId]))), [
    { type: "status", state: "input_required" },
  ]);
  assert.equal(r.confirms.length, 0);
});

test("tool calls, tool results and text are shown; the confirmation's own response is not", () => {
  const r = new StreamReader();
  const events = r.read(
    status(
      TaskState.TASK_STATE_WORKING,
      agentMessage([
        data({ id: "a", name: "helm__list_releases", args: { namespace: "demo" } }, "function_call"),
        data({ id: "a", name: "helm__list_releases", response: { ok: true, result: [] } }, "function_response"),
        data({ id: "x", name: CONFIRM, response: { confirmed: true } }, "function_response"),
        text("Found one release."),
        text("   "),
      ]),
    ),
  );
  assert.deepEqual(events, [
    { type: "tool_call", tool: "helm__list_releases", args: { namespace: "demo" } },
    { type: "tool_result", tool: "helm__list_releases", ok: true, summary: '{"ok":true,"result":[]}' },
    { type: "text", text: "Found one release." },
    { type: "status", state: "working" },
  ]);
});

test("a failed tool result is marked, and a long one is cut", () => {
  const r = new StreamReader();
  const [failed] = r.read(status(TaskState.TASK_STATE_WORKING, agentMessage([
    data({ name: "helm__x", response: { ok: false, error: "boom" } }, "function_response"),
  ])));
  assert.equal(failed.type === "tool_result" && failed.ok, false);
  const [long] = r.read(status(TaskState.TASK_STATE_WORKING, agentMessage([
    data({ name: "helm__x", response: { ok: true, result: "y".repeat(2000) } }, "function_response"),
  ])));
  assert.ok(long.type === "tool_result" && long.summary.length <= 401);
});

test("the person's own messages and repeated states are not echoed", () => {
  const r = new StreamReader();
  assert.deepEqual(r.read(status(TaskState.TASK_STATE_WORKING, agentMessage([text("mine")], Role.ROLE_USER))), [
    { type: "status", state: "working" },
  ]);
  assert.deepEqual(r.read(status(TaskState.TASK_STATE_WORKING)), []);
});

test("artifacts are not shown again", () => {
  const r = new StreamReader();
  const ev: StreamResponse = {
    payload: {
      $case: "artifactUpdate",
      value: {
        taskId: "t1",
        contextId: "c1",
        artifact: { artifactId: "a", name: "", description: "", parts: [text("dup")], metadata: undefined, extensions: [] },
        append: false,
        lastChunk: true,
        metadata: undefined,
      },
    },
  };
  assert.deepEqual(r.read(ev), []);
});

test("the task id comes from the first task event", () => {
  const r = new StreamReader();
  r.read({
    payload: {
      $case: "task",
      value: { id: "t9", contextId: "c1", status: { state: TaskState.TASK_STATE_SUBMITTED, message: undefined, timestamp: undefined }, artifacts: [], history: [], metadata: undefined },
    },
  });
  assert.equal(r.taskId, "t9");
  assert.equal(r.state, "submitted");
});

test("the confirmation answer is the function response ADK asked for, on the waiting task", () => {
  const m = confirmationMessage("ctx", { callId: "adk-confirm-1", taskId: "t1", tool: "helm__rollback_release", args: {}, hint: "" }, true);
  assert.equal(m.contextId, "ctx");
  assert.equal(m.taskId, "t1");
  assert.equal(m.role, Role.ROLE_USER);
  assert.deepEqual(m.parts.map((p) => [p.content, p.metadata]), [
    [{ $case: "data", value: { id: "adk-confirm-1", name: CONFIRM, response: { confirmed: true } } }, { adk_type: "function_response" }],
  ]);
});

test("a text turn carries only the text, in the conversation's context, without a task", () => {
  const m = textMessage("ctx", "hello");
  assert.equal(m.contextId, "ctx");
  assert.equal(m.taskId, "");
  assert.deepEqual(m.parts.map((p) => p.content), [{ $case: "text", value: "hello" }]);
});
