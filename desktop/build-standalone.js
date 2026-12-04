"use strict";
// Builds the stand-alone Windows app in dist/standalone: Electron, the frozen core
// (build/dist/fvs, made by PyInstaller; see README.md) and FFmpeg, so the result runs on
// a computer with no Python and no FFmpeg installed.

const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const core = path.join(__dirname, "build", "dist", "fvs");
const out = path.join(__dirname, "dist", "standalone");

function ffmpegDir() {
  if (process.env.FVS_FFMPEG_DIR) return process.env.FVS_FFMPEG_DIR;
  const found = execFileSync("where", ["ffmpeg"], { encoding: "utf8" }).split(/\r?\n/)[0];
  return path.dirname(found);
}

async function main() {
  if (!fs.existsSync(path.join(core, "fvs.exe"))) {
    throw new Error(`The frozen core is missing (${core}). Freeze it first: see README.md.`);
  }
  // FFmpeg beside the core, where fvs.exe looks first.
  const tools = path.join(core, "ffmpeg");
  fs.mkdirSync(tools, { recursive: true });
  for (const name of ["ffmpeg.exe", "ffprobe.exe"]) {
    fs.copyFileSync(path.join(ffmpegDir(), name), path.join(tools, name));
  }

  const { packager } = await import("@electron/packager");
  const [app] = await packager({
    dir: __dirname,
    name: "FVS",
    platform: "win32",
    arch: "x64",
    out,
    overwrite: true,
    asar: true,
    icon: path.join(__dirname, "icon.ico"),
    ignore: [/^\/dist/, /^\/build/, /^\/[^/]+\.py$/, /^\/trim\.js$/, /^\/build-standalone\.js$/,
      /^\/README\.md$/],
    extraResource: [core],
  });

  // Only the English interface strings: the other languages are 48 MB never shown.
  const locales = path.join(app, "locales");
  for (const name of fs.readdirSync(locales)) {
    if (name !== "en-US.pak") fs.rmSync(path.join(locales, name));
  }
  console.log(`Built ${app}`);
}

main().catch((err) => {
  console.error(err.message);
  process.exit(1);
});
