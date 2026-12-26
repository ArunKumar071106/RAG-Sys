import { expect, test } from "@playwright/test";
import { mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { signedIn } from "./helpers.js";

// Runs against the real FastAPI backend indexed with the FICTIONAL demo site
// (scripts/e2e_backend.sh), in extractive mode (no LLM key needed).
const SHOTS = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "docs", "screenshots");
mkdirSync(SHOTS, { recursive: true });

async function expectNoHorizontalScroll(page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(1);
}

/** Arivazhai's moment (robot over a blurred screen) has floated away. */
async function momentGone(page) {
  await expect(page.locator(".moment")).not.toHaveClass(/is-shown/, { timeout: 8000 });
}

async function ask(page, question) {
  const box = page.getByLabel("Ask a question about AAACET");
  await box.fill(question);
  await box.press("Enter");
}

test.beforeEach(async ({ page, request }) => {
  await signedIn(page, request);
});

test("welcome screen", async ({ page }, info) => {
  await page.goto("/");
  // phones: the chat is the whole screen; the page title stays for screen readers
  if (info.project.name === "mobile") await expect(page.getByRole("heading", { level: 1, name: "Arivazhai" })).toBeAttached();
  else await expect(page.getByRole("heading", { level: 1, name: "Arivazhai" })).toBeVisible();
  await expect(page.getByRole("heading", { level: 2, name: "Arivazhai", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Vanakkam, Meena Kumari" })).toBeVisible();
  await expect(page.getByText(/^I'm Arivazhai, the AAACET admission assistant/)).toBeVisible();
  await expect(page.getByRole("button", { name: "How do I apply for admission online?" })).toBeVisible();
  await expectNoHorizontalScroll(page);
  await momentGone(page);
  await page.screenshot({ path: join(SHOTS, `${info.project.name}-welcome.png`), fullPage: true });
});

test("answer with official sources and a real retrieved image", async ({ page }, info) => {
  await page.goto("/");
  // hold the real request briefly so the loading state is observable deterministically
  await page.route("**/api/chat", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 600));
    await route.continue();
  });
  await ask(page, "Show me the admission notice poster");
  await expect(page.getByRole("status")).toBeVisible();
  const sources = page.getByRole("region", { name: "Sources from the official website" });
  await expect(sources).toBeVisible({ timeout: 30_000 });
  await expect(sources.getByRole("link").first()).toHaveAttribute("href", /\/admissions\.html$/);
  await expect(sources.getByRole("link").first()).toHaveAttribute("target", "_blank");

  const poster = page.getByRole("figure").filter({ hasText: "Text in image (OCR)" }).first();
  await expect(poster).toBeVisible();
  const img = poster.locator("img");
  await expect(img).toHaveJSProperty("complete", true);
  expect(await img.evaluate((el) => el.naturalWidth)).toBeGreaterThan(0);
  await poster.getByText("Text in image (OCR)").click();
  await expect(poster.getByText(/ADMISSIONS/i)).toBeVisible();

  await expectNoHorizontalScroll(page);
  await momentGone(page);
  await page.screenshot({ path: join(SHOTS, `${info.project.name}-answer.png`), fullPage: true });
});

test("suggests questions while typing; the picked one is written in the box and Enter asks it", async ({ page }) => {
  await page.goto("/");
  const box = page.getByLabel("Ask a question about AAACET");
  await box.pressSequentially("hos", { delay: 20 });
  const list = page.getByRole("listbox", { name: "Suggested questions" });
  await expect(list).toBeVisible();
  await expect(list.getByRole("option").first()).toContainText(/hostel/i);
  await expectNoHorizontalScroll(page);
  await box.press("ArrowDown");
  const picked = (await list.getByRole("option").first().textContent()) ?? "";
  await box.press("Enter");
  await expect(box).toHaveValue(picked.trim());
  await expect(page.locator(".message--user")).toHaveCount(0); // not asked yet
  await box.press("Enter");
  await expect(page.locator(".message--user").last()).toHaveText(new RegExp(picked.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
  await expect(list).toBeHidden();
});

test("a suggestion shown while typing can be clicked, or tapped on a phone", async ({ page }, info) => {
  await page.goto("/");
  const box = page.getByLabel("Ask a question about AAACET");
  await box.pressSequentially("hos", { delay: 20 });
  const option = page.getByRole("listbox", { name: "Suggested questions" }).getByRole("option").nth(1);
  const picked = ((await option.textContent()) ?? "").trim();
  const b = await option.boundingBox();
  if (info.project.name === "mobile") {
    await option.tap();
  } else {
    // a real hand: the pointer moves onto the item (it lights up) and a little while pressed
    await page.mouse.move(b.x + 20, b.y + b.height / 2, { steps: 5 });
    await page.mouse.down();
    await page.mouse.move(b.x + 26, b.y + b.height / 2 + 1);
    await page.mouse.up();
  }
  await expect(box).toHaveValue(picked);
  await expect(box).toBeFocused();
  await expect(page.locator(".message--user")).toHaveCount(0);
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(page.locator(".message--user").last()).toContainText(picked);
  await expect(box).toHaveValue("");
});

test("the microphone: a pop-up in English and Tamil the first time, then it listens at once", async ({ page }) => {
  await page.addInitScript(() => {
    window.heard = [];
    window.SpeechRecognition = window.webkitSpeechRecognition = class {
      start() {
        window.heard.push(this.lang);
        setTimeout(() => {
          this.onresult({ results: [[{ transcript: this.lang === "ta-IN" ? "நூலகம் நேரம் என்ன?" : "library timings" }]] });
          this.onend();
        }, 50);
      }
      stop() {}
      abort() {}
    };
  });
  await page.goto("/");
  await momentGone(page);
  await page.getByRole("button", { name: "Ask by voice" }).click();
  const guide = page.getByRole("dialog", { name: /I Understand/ });
  await expect(guide).toContainText("I understand English. Change to Tamil if you prefer to speak in Tamil.");
  await expect(guide).toContainText("எனக்கு தமிழ் புரியும். தமிழில் பேச விரும்பினால் தமிழுக்கு மாற்றிக்கொள்ளலாம்.");
  await expect(guide.getByRole("button", { name: "Speak in English" })).toBeFocused();
  await expectNoHorizontalScroll(page);
  await guide.getByRole("button", { name: "Not now" }).click();
  await expect(guide).toBeHidden();
  expect(await page.evaluate(() => window.heard)).toEqual([]);

  // no pop-up the second time, nor on the next visit
  await page.getByRole("button", { name: "Ask by voice" }).click();
  await expect(page.locator("#chat-message")).toHaveValue("library timings");
  await page.reload();
  await momentGone(page);
  await page.getByRole("button", { name: "Ask by voice" }).click();
  await expect(page.locator("#chat-message")).toHaveValue("library timings");
  await expect(guide).toBeHidden();
  expect(await page.evaluate(() => window.heard)).toEqual(["en-IN"]);

  // a new browser: the language picked in the pop-up is the one listened for
  await page.evaluate(() => window.localStorage.removeItem("arivazhai-voice-guide"));
  await page.reload();
  await momentGone(page);
  await page.getByRole("button", { name: "Ask by voice" }).click();
  await guide.getByRole("button", { name: "தமிழில் பேசுங்கள்" }).click();
  await expect(page.locator("#chat-message")).toHaveValue("நூலகம் நேரம் என்ன?");
  expect(await page.evaluate(() => window.heard)).toEqual(["ta-IN"]);
  const [sent] = await Promise.all([page.waitForRequest("**/api/chat"), page.locator(".chat-input__send").click()]);
  expect(sent.postDataJSON().language).toMatchObject({ setting: "ta", via: "voice" });
});

test("table facts are answered with a clickable citation", async ({ page }) => {
  await page.goto("/");
  await ask(page, "What is the tuition fee for B.Tech Data Science?");
  await expect(page.getByText(/60,000/).first()).toBeVisible({ timeout: 30_000 });
  const citation = page.locator("a.citation").first();
  await expect(citation).toHaveAttribute("href", /\/admissions\.html$/);
});

test("no-answer state", async ({ page }) => {
  await page.goto("/");
  await ask(page, "zzqx wvvy plorp");
  await expect(page.getByText(/couldn't find this in the official AAACET website/)).toBeVisible({ timeout: 30_000 });
});

test("network error and retry", async ({ page }, info) => {
  await page.goto("/");
  await page.route("**/api/chat", (route) => route.abort("internetdisconnected"));
  await ask(page, "What are the library timings?");
  const alert = page.getByRole("alert");
  await expect(alert).toContainText("Can't reach the assistant");
  await momentGone(page);
  await page.screenshot({ path: join(SHOTS, `${info.project.name}-error.png`), fullPage: false });
  await page.unroute("**/api/chat");
  await alert.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText(/8:00 AM to 8:00 PM/).first()).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("keyboard only: suggestion chip and new chat", async ({ page }) => {
  await page.goto("/");
  const chip = page.getByRole("button", { name: "Are hostels available for boys and girls?" });
  await chip.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByLabel("Ask a question about AAACET")).toHaveValue("Are hostels available for boys and girls?");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("region", { name: "Sources from the official website" })).toBeVisible({ timeout: 30_000 });
  await page.getByRole("button", { name: "New chat" }).focus();
  await page.keyboard.press("Enter");
  // it asks first, with the safe choice focused; Tab to "Delete and start new"
  await expect(page.getByRole("button", { name: "Keep this chat" })).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Delete and start new" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("region", { name: "Sources from the official website" })).toHaveCount(0);
  await expect(page.getByLabel("Ask a question about AAACET")).toBeFocused();
});

test("phones: the chat fills the screen and the menu button opens admission help, the map and the college pages", async ({ page }, info) => {
  test.skip(info.project.name !== "mobile", "the chat-app layout is for phones");
  await page.goto("/");
  await momentGone(page);
  await expect(page.locator(".site-header")).toBeHidden();
  const chat = await page.locator("#assistant").boundingBox();
  expect(chat.height).toBeGreaterThanOrEqual(page.viewportSize().height - 1);
  const panel = page.getByRole("complementary", { name: "Admission help" });
  await expect(panel).toBeHidden();
  await page.getByRole("button", { name: "Menu" }).click();
  await expect(panel).toBeVisible();
  await expect(panel.getByText("Chatting as Meena Kumari")).toBeVisible();
  await expect(panel.getByRole("link", { name: "Apply for admission" })).toBeVisible();
  await expect(panel.getByRole("navigation", { name: "College website" }).getByRole("link", { name: "Admissions" })).toBeAttached();
  await page.waitForTimeout(300); // the slide-in
  await page.screenshot({ path: join(SHOTS, "mobile-menu.png") });
  // a menu taller than the screen scrolls: the map and the college's pages keep their full size, on short phones too
  const full = page.viewportSize();
  for (const height of [full.height, 640]) {
    await page.setViewportSize({ width: full.width, height });
    for (const box of [panel.getByRole("region", { name: "How to reach us" }), panel.getByRole("navigation", { name: "College website" })]) {
      expect(await box.evaluate((node) => node.scrollHeight - node.clientHeight)).toBeLessThanOrEqual(1); // nothing is cut off
      expect((await box.boundingBox()).height).toBeGreaterThan(150);
    }
    const last = panel.getByRole("navigation", { name: "College website" }).getByRole("link").last();
    await last.scrollIntoViewIfNeeded();
    await expect(last).toBeInViewport({ ratio: 0.9 });
  }
  await page.setViewportSize(full);
  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();
  await expect(page.getByRole("button", { name: "Menu" })).toBeFocused();
});

test("embed mode renders only the chat panel", async ({ page }) => {
  await page.goto("/?embed=1");
  await expect(page.getByLabel("Ask a question about AAACET")).toBeVisible();
  await expect(page.getByRole("banner")).toHaveCount(0);
  await expectNoHorizontalScroll(page);
});

test("the page does not grow with the conversation", async ({ page }, info) => {
  await page.goto("/");
  await momentGone(page);
  const questions = ["What is the tuition fee for B.Tech Data Science?", "What are the library timings?", "Is there a hostel?"];
  for (const [i, q] of questions.entries()) {
    await ask(page, q);
    await expect(page.locator(".message--user")).toHaveCount(i + 1);
    await expect(page.getByRole("status")).toHaveCount(0, { timeout: 30_000 });
    if (info.project.name === "mobile") {
      // phones: the conversation scrolls inside the screen; the page itself never grows
      expect(await page.evaluate(() => document.documentElement.scrollHeight - window.innerHeight)).toBeLessThanOrEqual(1);
      continue;
    }
    // the page ends with the footer: no empty space below it that grows with the conversation
    const emptyBelow = await page.evaluate(
      () => document.documentElement.scrollHeight - (document.querySelector(".site-footer").getBoundingClientRect().bottom + window.scrollY),
    );
    expect(emptyBelow).toBeLessThanOrEqual(1);
  }
  await expect(page.getByRole("heading", { name: "You can also ask" })).toHaveCount(1); // under the latest answer only
});

test("the question box is in sight as the page opens", async ({ page }) => {
  // it sticks to the bottom of the screen on every size, so the down arrow is not needed
  await page.goto("/");
  await momentGone(page);
  await expect(page.getByLabel("Ask a question about AAACET")).toBeInViewport();
  await expect(page.getByRole("button", { name: "Go to the chat below" })).toBeHidden();
});

test("short screens: the question box is in sight at once, so no \"Chat below\" arrow", async ({ page }, info) => {
  test.skip(info.project.name === "mobile", "on phones the chat is the whole screen");
  // a small laptop, or a tablet turned sideways: the slim header keeps the chat high on the page
  await page.setViewportSize({ width: page.viewportSize().width, height: 420 });
  await page.goto("/");
  await momentGone(page);
  await expect(page.getByLabel("Ask a question about AAACET")).toBeInViewport();
  await expect(page.getByRole("button", { name: "Go to the chat below" })).toBeHidden();
  await page.screenshot({ path: join(SHOTS, `${info.project.name}-chat-below.png`) });
});

test("admission help and the college map: beside the chat on laptops, behind the menu button on smaller screens", async ({ page }, info) => {
  await page.goto("/");
  await momentGone(page);
  const panel = page.getByRole("complementary", { name: "Admission help" });
  if (info.project.name === "desktop") {
    await expect(page.getByRole("button", { name: "Menu", exact: true })).toBeHidden();
    await expect(panel).toBeVisible();
    const chat = await page.locator("#assistant").boundingBox();
    expect((await panel.boundingBox()).x).toBeGreaterThan(chat.x + chat.width - 1);
  } else {
    await expect(panel).toBeHidden(); // closed until the menu button opens it (also hidden from screen readers)
    await page.getByRole("button", { name: "Menu", exact: true }).click();
    await expect(panel).toBeVisible();
  }
  const map = panel.locator("iframe");
  await expect(map).toHaveAttribute("title", /AAA College of Engineering and Technology/);
  const apply = await panel.getByRole("link", { name: "Apply for admission" }).boundingBox();
  expect((await map.boundingBox()).y).toBeGreaterThan(apply.y); // the map is under the Apply button
  await expect(panel.getByRole("link", { name: "Open in Google Maps" })).toHaveAttribute("href", /google\.com\/maps/);
  await panel.scrollIntoViewIfNeeded();
  await expect(panel.getByText("4680")).toBeVisible();
  await expect(panel.getByRole("link", { name: /Call the admission office/ })).toHaveAttribute("href", "tel:04562251111");
  await expect(panel.getByRole("link", { name: "Apply for admission" })).toHaveAttribute("href", "https://aaaenggcoll.ac.in/admission/");
});

test("a new answer is shown from its first line, the question box still in sight", async ({ page }) => {
  await page.goto("/");
  await momentGone(page);
  await ask(page, "What is the TNEA counselling code?");
  await expect(page.locator(".message--user")).toHaveCount(1);
  await expect(page.getByRole("status")).toHaveCount(0, { timeout: 30_000 });
  const answer = page.locator(".chat__log > .message--assistant").last();
  await expect(answer).not.toHaveText(/Vanakkam/);
  // the smooth scroll settles with the answer's top just under the Arivazhai bar, which stays on screen
  const bar = await page.locator(".chat__header").boundingBox();
  await expect
    .poll(async () => answer.evaluate((node) => Math.round(node.getBoundingClientRect().top)), { timeout: 5000 })
    .toBeLessThanOrEqual(bar.height + 40);
  expect(await answer.evaluate((node) => node.getBoundingClientRect().top)).toBeGreaterThanOrEqual(bar.height - 1);
  await expect(answer).toBeInViewport({ ratio: 0.1 });
  await expect(page.getByLabel("Ask a question about AAACET")).toBeInViewport();
});
