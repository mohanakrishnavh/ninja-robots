// Lets pytest drive headless Chromium over stdin/stdout, serving the fixture page as
// passwords.google.com. No request leaves the machine. One JSON command per line.
const fs = require("fs"), path = require("path"), readline = require("readline");
const { chromium } = require("playwright");

(async () => {
  const html = fs.readFileSync(path.join(__dirname, "google_passwords_page.html"), "utf8");
  const browser = await chromium.launch();
  const context = await browser.newContext();
  let store = {}, mode = {}, signedIn = true, tabs = {}, next = 1;
  await context.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    const embed = (v) => JSON.stringify(v).replace(/</g, "\\u003c");  // safe inside <script>
    const page = (body) => route.fulfill({ contentType: "text/html", body });
    if (url.pathname === "/__store") {
      const c = JSON.parse(route.request().postData());
      if (!mode.ignoreWrites) {
        if (c.remove) store[c.id].accounts.splice(c.i, 1); else store[c.id].accounts[c.i].password = c.password;
        if (!store[c.id].accounts.length) delete store[c.id];
      }
      return route.fulfill({ body: "ok" });
    }
    if (url.hostname === "accounts.google.com") return page("<input type=password aria-label=Password>");
    if (url.hostname !== "passwords.google.com") return route.abort();
    if (!signedIn && url.pathname.startsWith("/password/"))
      return route.fulfill({ status: 302, headers: { location: "https://accounts.google.com/signin" } });
    return page(html.replace("__DATA__", () => embed(store))
      .replace("__CHECKUP__", () => embed(mode.checkup || [])));
  });
  const ops = {
    reset: async (c) => { store = c.store; mode = c.mode || {}; signedIn = !mode.signIn; },
    open: async (c) => { const p = await context.newPage(); await p.goto(c.url); p.wanted = c.url; tabs[next] = p; return String(next++); },
    js: async (c) => tabs[c.tab].evaluate(c.script).catch(() => ""),
    focus: async (c) => { if (!mode.neverSignIn) { signedIn = true; await tabs[c.tab].goto(tabs[c.tab].wanted); } },
    close: async (c) => { await tabs[c.tab].close(); delete tabs[c.tab]; },
    inspect: async () => ({ store, open: Object.keys(tabs).length }),
  };
  console.log(JSON.stringify("ready"));
  for await (const line of readline.createInterface({ input: process.stdin })) {
    const c = JSON.parse(line);
    console.log(JSON.stringify((await ops[c.op](c)) ?? null));
  }
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
