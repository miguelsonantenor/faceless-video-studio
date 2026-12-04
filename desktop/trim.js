"use strict";
// After packaging: keep only the English interface strings (the other 54 languages are
// 48 MB the app never shows).
const fs = require("node:fs");
const path = require("node:path");

const locales = path.join(__dirname, "dist", "FVS-win32-x64", "locales");
for (const name of fs.readdirSync(locales)) {
  if (name !== "en-US.pak") fs.rmSync(path.join(locales, name));
}
