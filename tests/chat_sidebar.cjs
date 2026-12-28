// Offline UI smoke test. Run with Node, Playwright and Chrome installed.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

async function exercise(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 820 } });
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", err => errors.push(err.message));
  const chats = new Map();
  const makeToken = groups => "mock." + Buffer.from(JSON.stringify({
    exp: Date.now() / 1000 + 3600, "cognito:groups": groups
  })).toString("base64url") + ".mock";
  let token = makeToken(["staff"]), failUpload = true;
  let batchReads = 0, puts = 0;
  let finishReply, failList = true, expire = false, failDelete = true, failRead = true, failSend = true;
  const requests = [];
  await page.route("**/*", async route => {
    const req = route.request();
    const url = new URL(req.url());
    const send = (json, status = 200) => route.fulfill({ json, status });
    if (url.pathname === "/") return route.fulfill({ path: path.join(__dirname, "../rag/frontend/index.html") });
    if (["/upload.html", "/session.js", "/shared.css"].includes(url.pathname)) {
      return route.fulfill({path: path.join(__dirname, "../rag/frontend", url.pathname)});
    }
    if (url.pathname === "/config.json") return send({authDomain: url.origin, clientId: "test"});
    if (url.pathname === "/logout") return route.fulfill({status: 302, headers: {location: "/"}});
    if (url.pathname === "/oauth2/authorize") {
      return route.fulfill({status: 302, headers: {location: "/?code=test&state=" + url.searchParams.get("state")}});
    }
    if (url.pathname === "/oauth2/token") return send({id_token: token, access_token: token});
    if (url.host === "staging.test") {
      assert.equal(req.headers().authorization, undefined);
      assert.equal(req.method(), "PUT");
      assert.equal(req.headers()["if-none-match"], "*");
      assert.equal(req.postData(), "archive");
      puts++;
      return route.fulfill({status: 200, headers: {"Access-Control-Allow-Origin": "https://socrag.test"}});
    }
    assert.equal(req.headers().authorization, "Bearer " + token);
    if (url.pathname === "/api/docs/batches") {
      const checksum = require("node:crypto").createHash("sha256").update("archive").digest("base64");
      assert.deepEqual(req.postDataJSON(), {filename: "slides.zip", size_bytes: 7, checksum_sha256: checksum,
        auto_metadata: true, doc_type: "educational"});
      return send({batch_id: "job", url: "https://staging.test/archive.zip",
        headers: {"If-None-Match": "*", "Content-Type": "application/zip", "x-amz-checksum-sha256": checksum}}, 201);
    }
    if (url.pathname === "/api/docs/batches/job") {
      return send({filename: "slides.zip", total: 2, status: ++batchReads === 1 ? "PROCESSING" : "PARTIAL_SUCCESS",
        files: [{filename: "notes.md", status: "saved"}, {filename: "scan.pdf", status: "rejected", error: "No text"}]});
    }
    if (url.pathname === "/api/docs/uploads") {
      assert.equal(req.method(), "POST");
      assert.deepEqual(req.postDataJSON(), {filename: "rules.md", doc_type: "administrative", content: "<!-- title: Rules -->\nТекст"});
      if (failUpload) { failUpload = false; return send({error: "Upload failed. Try again."}, 503); }
      return send({filename: "rules.md"});
    }
    if (expire) return send({}, 401);
    if (url.pathname === "/api/conversations") {
      if (failList) { failList = false; return send({}, 503); }
      return send({conversations: [...chats.values()].map(c => c.conversation)});
    }
    if (url.pathname === "/api/chat") {
      const body = req.postDataJSON();
      requests.push(body);
      if (failSend) { failSend = false; return send({error: "Try again"}, 503); }
      const id = body.session_id || String(chats.size + 1);
      if (body.message === "Slow") await new Promise(resolve => { finishReply = resolve; });
      const chat = chats.get(id) || {conversation: {conversation_id: id, title: body.message}, messages: []};
      const sources = [{title: "Правилник", source_url: "https://example.org/rules"}];
      const answer = "**Answer** " + body.message;
      chat.messages.push({role: "user", turn_id: body.turn_id, content: body.message, status: "completed"},
                         {role: "assistant", turn_id: body.turn_id, content: answer, sources});
      chats.set(id, chat);
      return send({answer, sources, session_id: id, turn_id: body.turn_id});
    }
    const fbMatch = url.pathname.match(/^\/api\/conversations\/([^/]+)\/turns\/([^/]+)\/feedback$/);
    if (fbMatch && req.method() === "POST") {
      const [, cid, tid] = fbMatch;
      const msg = chats.get(cid)?.messages.find(m => m.role === "assistant" && m.turn_id === tid);
      if (!msg) return send({error: "Missing"}, 404);
      const body = req.postDataJSON();
      msg.feedback = {...(msg.feedback || {})};
      if ("rating" in body) body.rating === null ? delete msg.feedback.rating : (msg.feedback.rating = body.rating);
      if ("sources_correct" in body) body.sources_correct === null ? delete msg.feedback.sources_correct : (msg.feedback.sources_correct = body.sources_correct);
      return send({turn_id: tid, feedback: msg.feedback});
    }
    const id = url.pathname.split("/").pop();
    if (req.method() === "DELETE") {
      if (failDelete) { failDelete = false; return send({}, 503); }
      return send({deleted: chats.delete(id)});
    }
    if (failRead) { failRead = false; return send({}, 503); }
    const {conversation, messages} = chats.get(id);
    const cursor = url.searchParams.get("cursor");
    if (cursor) assert.equal(cursor, "time+00:00#turn#0");
    return send({conversation, messages: cursor ? messages.slice(1) : messages.slice(0, 1),
                 next_cursor: cursor ? null : "time+00:00#turn#0"});
  });
  const click = sel => page.locator(sel).click();
  const visible = sel => page.locator(sel).first().waitFor();
  const menu = async () => {
    if (width <= 760 && !(await page.locator("#sidebar").isVisible())) await click("#menu");
  };
  const ask = async text => {
    await page.fill("#input", text);
    await click("#send");
  };
  const open = async text => {
    await menu();
    await page.locator(".open-chat").filter({hasText: text}).click();
  };
  await page.goto("https://socrag.test/");
  await click("#signin");
  await menu();
  await click("#history-status button");
  await visible('#history-status:has-text("No saved")');
  await click("#new-chat");
  assert.equal(requests.length, 0);
  await ask("Испити");
  await click("#log .error button");
  await visible(".answer");
  assert.deepEqual(requests[0], requests[1]);
  await menu();
  await click("#new-chat");
  await ask("Ocenki");
  await visible(".answer");
  await ask("Slow");
  await visible(".typing");
  await page.fill("#input", "unsent");
  await open("Испити");
  assert.equal(await page.inputValue("#input"), "");
  finishReply();
  await page.waitForFunction(() => !document.querySelector("#chats").textContent.includes("… "));
  assert.equal(await page.locator(".answer").count(), 1);
  assert.equal(await page.evaluate(() => sessionStorage.getItem("socrag-session")), "1");
  await open("Ocenki");
  assert.equal(await page.inputValue("#input"), "unsent");
  await visible('.answer:has-text("Slow")');
  await page.reload();
  await click("#log .error button");
  await visible('.answer:has-text("Slow")');
  assert.deepEqual(await page.locator(".mine").allTextContents(), ["Ocenki", "Slow"]);
  assert.equal(await page.locator("a.chip").first().getAttribute("href"), "https://example.org/rules");
  assert.equal(await page.locator(".answer strong").count(), 2);
  await page.locator('[aria-label="Good answer"]').first().click();
  await page.locator('[aria-label="Good answer"][aria-pressed="true"]').first().waitFor();
  await page.locator('[aria-label="Wrong sources"]').first().click();
  await page.locator('[aria-label="Wrong sources"][aria-pressed="true"]').first().waitFor();
  await visible("#memory-note");
  if (process.env.SIDEBAR_PREVIEW) await page.screenshot({path: path.join(process.env.SIDEBAR_PREVIEW, "chat-" + width + ".png")});
  await menu();
  assert.equal(await page.locator(".open-chat[aria-current]").textContent(), "Ocenki");
  if (process.env.SIDEBAR_PREVIEW && width < 760) await page.screenshot({path: path.join(process.env.SIDEBAR_PREVIEW, "menu.png")});
  await click('[aria-label="Delete Ocenki"]');
  await click("#cancel-delete");
  assert.equal(chats.size, 2);
  await click('[aria-label="Delete Ocenki"]');
  await click("#confirm-delete");
  await click("#chats .notice button");
  await click("#confirm-delete");
  await visible("#empty");
  assert.equal(chats.size, 1);
  await open("Испити");
  await visible(".answer");
  await click("#upload-link");
  await visible("#upload-file");
  assert.equal(new URL(page.url()).pathname, "/upload.html");
  assert.equal(await page.evaluate(() => document.body.scrollWidth), width);
  if (process.env.SIDEBAR_PREVIEW) await page.screenshot({path: path.join(process.env.SIDEBAR_PREVIEW, "upload-" + width + ".png")});
  const selectFile = content => page.setInputFiles("#upload-file", {
    name: "rules.md", mimeType: "text/markdown", buffer: Buffer.from(content)
  });
  await selectFile("a".repeat(1024 * 1024 + 1));
  await click("#submit");
  await visible('#upload-status:has-text("1 MiB")');
  await selectFile(" ");
  await click("#submit");
  await visible('#upload-status:has-text("empty")');
  await selectFile("<!-- title: Rules -->\nТекст");
  await click("#submit");
  await visible('#upload-status:has-text("Try again")');
  await click("#submit");
  await visible('#upload-status:has-text("Awaiting Knowledge Base sync")');
  await page.setInputFiles("#upload-file", {name: "slides.zip", mimeType: "application/zip", buffer: Buffer.from("archive")});
  assert.equal(await page.locator("#doc-url").isVisible(), false);
  await page.selectOption("#doc-type", "educational");
  await page.check("#auto-meta");
  await click("#submit");
  await visible('#batch-state:has-text("Processing documents")');
  await page.reload();
  await visible('#batch-state:has-text("Saved documents")');
  await visible('#batch-files:has-text("No text")');
  assert.equal(puts, 1);
  assert.equal(await page.evaluate(() => document.body.scrollWidth), width);
  await click('a[href="/"]');
  await visible('.answer:has-text("Испити")');
  assert.equal(await page.evaluate(() => sessionStorage.getItem("socrag-session")), "1");
  await click("#signout");
  await visible("#gate");
  assert.equal(await page.evaluate(() => sessionStorage.getItem("socrag-session")), null);
  token = makeToken([]);
  await click("#signin");
  await open("Испити");
  await visible('.answer:has-text("Испити")');
  assert.equal(await page.locator("#upload-link").isVisible(), false);
  await page.goto("https://socrag.test/upload.html");
  await page.waitForURL("https://socrag.test/");
  await visible('.answer:has-text("Испити")');
  assert.equal(await page.evaluate(() => document.body.scrollWidth), width);
  expire = true;
  await ask("Expired");
  await visible("#gate-notice");
  assert.equal(await page.locator("#log").textContent(), "");
  assert.deepEqual(errors, []);
  await page.close();
  console.log("Sidebar checks passed at " + width + "px");
}

(async () => {
  const browser = await chromium.launch({channel: "chrome"});
  try {
    for (const width of [1280, 375]) await exercise(browser, width);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
