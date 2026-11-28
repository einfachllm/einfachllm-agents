// End-to-end check in a real browser: sign in at Keycloak, talk to the agent,
// answer its confirmation. Needs the stack from e2e/README.md running.
//
//   node e2e/browser.mjs [screenshot-dir]
//
// FAKE_HELM_LOG: the file fake_helm.sh appends real rollbacks to.

import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";

// Resolved like require(), so a globally installed playwright (NODE_PATH) works too.
const { chromium } = createRequire(import.meta.url)("playwright");

const APP = process.env.APP_URL ?? "http://localhost:3000";
const HELM_LOG = process.env.FAKE_HELM_LOG;
const shots = process.argv[2];

const writes = () => (HELM_LOG && existsSync(HELM_LOG) ? readFileSync(HELM_LOG, "utf8").trim().split("\n").filter(Boolean) : []);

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

const browser = await chromium.launch();
try {
  const before = writes().length;

  // Alice is in the agent's delegation team.
  const { page, context } = await signIn(browser, "alice");
  await page.getByText("Alice Ops").waitFor();
  await page.getByText("helm_agent").first().waitFor();

  await say(page, "What is the status of release web in namespace demo?");
  await page.locator(".bubble.agent", { hasText: "Release web in namespace demo is failed" }).waitFor({ timeout: 60_000 });
  console.log("ok: a read ran without a question");

  await say(page, "Please roll back web in demo.");
  const card = page.locator(".confirm").last();
  await card.waitFor({ timeout: 60_000 });
  assert.match(await card.innerText(), /helm__rollback_release/);
  assert.match(await card.innerText(), /dry_run\s+false/);
  assert.equal(writes().length, before, "nothing ran before the yes");
  await page.locator(".working").waitFor({ state: "detached" });
  assert.equal(await page.locator(".confirm").count(), 1, "one question, asked once");
  assert.equal(await page.locator(".activity.bad").count(), 0, "the paused call's placeholder is not shown as a failure");
  assert.ok(await page.getByPlaceholder(/What should the agent do/).isDisabled(), "no new turn while a question is open");
  if (shots) await page.screenshot({ path: `${shots}/confirm.png`, fullPage: true });
  console.log("ok: the real rollback waits for a yes; the dry run did not");

  await card.getByRole("button", { name: "Run it" }).click();
  await page.locator(".bubble.agent", { hasText: "Rolled back release web" }).waitFor({ timeout: 60_000 });
  assert.equal(writes().length, before + 1, "exactly one real rollback");
  assert.match(writes().at(-1), /^rollback -n demo -- web 1$/);
  if (shots) await page.screenshot({ path: `${shots}/done.png`, fullPage: true });
  console.log("ok: confirmed over A2A, the rollback ran once");

  await say(page, "Please roll back web in demo.");
  const second = page.locator(".confirm").last();
  await second.getByRole("button", { name: "Decline" }).waitFor({ timeout: 60_000 });
  await page.locator(".working").waitFor({ state: "detached" });
  assert.equal(await page.locator(".confirm").count(), 2, "the second question, once");
  await second.getByRole("button", { name: "Decline" }).click();
  await page.locator(".bubble.agent", { hasText: "I did not roll back" }).waitFor({ timeout: 60_000 });
  assert.equal(writes().length, before + 1, "a declined call does not run");
  console.log("ok: declined, nothing ran");

  // The app's API refuses a request without a session.
  const anon = await fetch(`${APP}/api/conversations`, {
    method: "POST",
    headers: { origin: APP, "content-type": "application/json" },
    body: "{}",
  });
  assert.equal(anon.status, 401);
  console.log("ok: no session, 401");

  await context.close();

  // Bob signs in at Keycloak, but is not in the agent's delegation team.
  const bob = await signIn(browser, "bob");
  await say(bob.page, "What is the status of release web in namespace demo?");
  await bob.page.getByRole("alert").filter({ hasText: "You may not use this agent" }).waitFor({ timeout: 30_000 });
  if (shots) await bob.page.screenshot({ path: `${shots}/bob.png`, fullPage: true });
  assert.equal(writes().length, before + 1);
  console.log("ok: bob is refused by the gateway, nothing ran");
  await bob.context.close();
} finally {
  await browser.close();
}
