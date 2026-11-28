// End-to-end check of the agent chain in a real browser: a person asks the
// ops assistant, the assistant asks the deployment watcher through the
// gateway, and the watcher's findings come back. Needs the stack from
// e2e/README (section "The agent chain") running.
//
//   GATEWAY_URL=http://127.0.0.1:8000 ADMIN_KEY=... WATCHER_KEY=... node e2e/chain.mjs [screenshot-dir]
//
// WATCHER_KEY is the watcher's credential (its key, or a ServiceAccount token
// for the gateway's audience), to check it is refused outside a chain.

import assert from "node:assert/strict";
import { createRequire } from "node:module";

// Resolved like require(), so a globally installed playwright (NODE_PATH) works too.
const { chromium } = createRequire(import.meta.url)("playwright");

const APP = process.env.APP_URL ?? "http://localhost:3000";
const GW = process.env.GATEWAY_URL ?? "http://127.0.0.1:8000";
const ADMIN = process.env.ADMIN_KEY;
const WATCHER_KEY = process.env.WATCHER_KEY;
const shots = process.argv[2];

async function signIn(browser, user) {
  const context = await browser.newContext({ locale: "en-US" });
  const page = await context.newPage();
  await page.goto(APP);
  await page.getByRole("link", { name: "Sign in" }).click();
  await page.locator("#username").fill(user);
  await page.locator("#password").fill(user);
  await page.locator("#kc-login").click();
  await page.waitForURL(`${APP}/`);
  await page.getByPlaceholder(/What should the agent do/).waitFor();
  return { context, page };
}

async function say(page, text) {
  const box = page.getByPlaceholder(/What should the agent do/);
  await box.fill(text);
  await box.press("Enter");
}

async function usageRows() {
  const res = await fetch(`${GW}/admin/api/usage/logs?limit=200`, { headers: { authorization: `Bearer ${ADMIN}` } });
  assert.equal(res.status, 200, await res.clone().text());
  const body = await res.json();
  return body.items;
}

const browser = await chromium.launch();
try {
  // The watcher acts only within a chain: its own key alone is refused.
  if (WATCHER_KEY) {
    const direct = await fetch(`${GW}/v1/models`, { headers: { authorization: `Bearer ${WATCHER_KEY}` } });
    assert.equal(direct.status, 403);
    assert.match(await direct.text(), /acts only within a chain/);
    console.log("ok: the watcher's key alone is refused (chain-only)");
  }

  const before = ADMIN ? (await usageRows()).length : 0;

  const { page, context } = await signIn(browser, "alice");
  await page.getByText("ops_assistant").first().waitFor();
  await say(page, "Is everything fine in namespace shop?");
  const answer = page.locator(".bubble.agent", { hasText: "FINDINGS: 1 in shop" });
  await answer.waitFor({ timeout: 90_000 });
  const text = await answer.innerText();
  assert.match(text, /CrashLoopBackOff/, "the pod state came from the watcher's tools");
  // Container logs need a kubelet; EXPECT_LOG_LINE= skips this against a bare API server.
  const logLine = process.env.EXPECT_LOG_LINE ?? "DATABASE_URL is not set";
  if (logLine) assert.ok(text.includes(logLine), "the log line came from the watcher's tools");
  await page.locator(".activity", { hasText: "deploy_watcher" }).first().waitFor();
  assert.equal(await page.locator(".confirm").count(), 0, "reads need no confirmation");
  if (shots) await page.screenshot({ path: `${shots}/chain.png`, fullPage: true });
  console.log("ok: alice asked the assistant, the assistant asked the watcher, the findings came back");
  await context.close();

  if (ADMIN) {
    // The gateway writes usage rows in batches: wait until this run's are there.
    let rows = [];
    for (let i = 0; i < 30; i++) {
      const all = await usageRows();
      rows = all.slice(0, all.length - before); // newest first
      if (rows.some((r) => r.user_id === "deploy-watcher") && rows.some((r) => r.user_id === "ops-assistant")) break;
      await new Promise((r) => setTimeout(r, 1000));
    }
    const watcher = rows.filter((r) => r.user_id === "deploy-watcher");
    const assistant = rows.filter((r) => r.user_id === "ops-assistant");
    assert.ok(watcher.length >= 4, `the watcher's model and tool calls were logged (${watcher.length})`);
    for (const r of watcher) {
      assert.ok(r.chain_id, "every watcher call is in a chain");
      assert.equal(r.chain_depth, 1);
      assert.equal(r.delegator, "alice");
    }
    assert.equal(new Set(watcher.map((r) => r.chain_id)).size, 1, "one chain for the one question");
    assert.ok(assistant.length >= 2);
    for (const r of assistant) {
      assert.equal(r.delegator, "alice");
      assert.equal(r.chain_id, null, "the assistant is the chain's root, not in it");
    }
    console.log(`ok: ${watcher.length} watcher calls in one chain at depth 1 for alice, ${assistant.length} assistant calls for alice`);
  }

  // Bob is valid at Keycloak but not in the assistant's delegation team.
  const bob = await signIn(browser, "bob");
  await say(bob.page, "Is everything fine in namespace shop?");
  await bob.page.getByRole("alert").filter({ hasText: "You may not use this agent" }).waitFor({ timeout: 30_000 });
  console.log("ok: bob is refused, nothing ran");
  await bob.context.close();
} finally {
  await browser.close();
}
