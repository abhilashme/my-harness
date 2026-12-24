// Turns each step-*.html here into a PNG in the folder above. Run: node render.js
// Needs Node.js and Playwright, a tool that controls a browser.
const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1600, height: 600 }, deviceScaleFactor: 2 });
  for (const file of fs.readdirSync(__dirname).filter((name) => /^step-.*\.html$/.test(name))) {
    await page.goto("file://" + path.join(__dirname, file));
    await page.screenshot({
      path: path.join(__dirname, "..", file.replace(".html", ".png")),
      fullPage: true,
    });
  }
  await browser.close();
})();
