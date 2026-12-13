"use strict";
// FVS as a Windows app. It starts the local core (`fvs serve`) when it is not running
// yet, shows the core's web app in one window, and stops the core again on exit unless
// renders or voiceovers are still running.

const { app, BrowserWindow, Menu, dialog, ipcMain, session, shell } = require("electron");
const { spawn, execFile } = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");

const HOST = "127.0.0.1";
const DEFAULT_PORT = 8787;
const COOKIE = "fvs_session";
const START_WAIT_MS = 90_000;
const POLL_MS = 400;
const RETRY_URL = "fvs-retry://now";
const BACKGROUND = "#F6F6F3";

const fvsHome = process.env.FVS_HOME || path.join(os.homedir(), ".fvs");
const settingsFile = () => path.join(app.getPath("userData"), "settings.json");
const coreLog = () => path.join(app.getPath("userData"), "core.log");

// One small renderer is all this window needs; the memory and the GPU are for renders.
// Drawing this window without the GPU saves about 60 MB (179 → 116 MB measured at idle)
// and works on computers with weak or no graphics drivers. `"gpu": true` in
// settings.json, or FVS_DESKTOP_GPU=1, turns it back on.
app.commandLine.appendSwitch("js-flags", "--max-old-space-size=256");
app.commandLine.appendSwitch("renderer-process-limit", "1");
if (!(readSettings().gpu || process.env.FVS_DESKTOP_GPU === "1")) app.disableHardwareAcceleration();

let win = null;
let startedCore = false; // only a core this app started is stopped on exit
let quitting = false;

// ---- small files ---------------------------------------------------------------------

function readSettings() {
  try {
    return JSON.parse(fs.readFileSync(settingsFile(), "utf8"));
  } catch {
    return {};
  }
}

function saveSettings(changes) {
  const next = { ...readSettings(), ...changes };
  fs.mkdirSync(path.dirname(settingsFile()), { recursive: true });
  fs.writeFileSync(settingsFile(), JSON.stringify(next, null, 1));
}

function port() {
  try {
    const m = /^port\s*=\s*(\d+)/m.exec(fs.readFileSync(path.join(fvsHome, "config.toml"), "utf8"));
    return m ? Number(m[1]) : DEFAULT_PORT;
  } catch {
    return DEFAULT_PORT; // first start: the core writes the file
  }
}

function token() {
  try {
    return fs.readFileSync(path.join(fvsHome, "token"), "utf8").trim();
  } catch {
    return "";
  }
}

const origin = () => `http://${HOST}:${port()}`;

// ---- the core ------------------------------------------------------------------------

/** Whether nothing is listening on `p` (so the core can). */
function portIsFree(p) {
  return new Promise((resolve) => {
    const probe = net.createServer();
    probe.once("error", () => resolve(false));
    probe.once("listening", () => probe.close(() => resolve(true)));
    probe.listen(p, HOST);
  });
}

/** Move FVS to a port nobody uses, in its own config file, and return the port. */
async function moveToFreePort() {
  const free = await new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once("error", reject);
    probe.listen(0, HOST, () => {
      const { port: found } = probe.address();
      probe.close(() => resolve(found));
    });
  });
  const file = path.join(fvsHome, "config.toml");
  let text = "";
  try {
    text = fs.readFileSync(file, "utf8");
  } catch { /* first start: the core fills in the rest */ }
  text = /^port\s*=/m.test(text) ? text.replace(/^port\s*=.*$/m, `port = ${free}`) : `port = ${free}
${text}`;
  fs.mkdirSync(fvsHome, { recursive: true });
  fs.writeFileSync(file, text);
  return free;
}

/** The `fvs` program: the one built into this app, a saved choice, a `.venv` in a folder
 * above this app, or the PATH. */
function findCore() {
  const exe = process.platform === "win32" ? "fvs.exe" : "fvs";
  const candidates = [process.env.FVS_EXE, path.join(process.resourcesPath, "fvs", exe),
    readSettings().fvsExe];
  let dir = app.isPackaged ? path.dirname(process.execPath) : __dirname;
  for (let i = 0; i < 6; i++) {
    candidates.push(path.join(dir, ".venv", process.platform === "win32" ? "Scripts" : "bin", exe));
    dir = path.dirname(dir);
  }
  for (const p of (process.env.PATH || "").split(path.delimiter)) candidates.push(path.join(p, exe));
  return candidates.find((p) => p && fs.existsSync(p)) || null;
}

async function chooseCore() {
  const { response } = await dialog.showMessageBox(win, {
    type: "warning",
    title: "FVS",
    message: "The FVS core was not found.",
    detail: "Choose fvs.exe: it is in the .venv\\Scripts folder of the FVS project.",
    buttons: ["Choose fvs.exe", "Close"],
    cancelId: 1,
  });
  if (response !== 0) return null;
  const pick = await dialog.showOpenDialog(win, {
    title: "Choose fvs.exe",
    filters: [{ name: "FVS", extensions: ["exe"] }],
    properties: ["openFile"],
  });
  if (pick.canceled || !pick.filePaths[0]) return null;
  saveSettings({ fvsExe: pick.filePaths[0] });
  return pick.filePaths[0];
}

/** The core's status, `null` when nothing answers, `{other: true}` when it is not FVS. */
async function status() {
  try {
    const r = await fetch(`${origin()}/api/status`, {
      headers: { Authorization: `Bearer ${token()}` },
      signal: AbortSignal.timeout(1500),
    });
    if (!r.ok) return { other: true };
    const body = await r.json();
    return body.core === "running" ? body : { other: true };
  } catch {
    return null;
  }
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Make sure the core answers; resolves to an error message, or `null` when it is up. */
async function ensureCore() {
  let s = await status();
  if (s && !s.other) return null;
  // Another program has FVS's port (on a new computer the default may be taken): FVS
  // moves to a free one. Claude finds it again through the same config file.
  if ((s && s.other) || !(await portIsFree(port()))) {
    try {
      await moveToFreePort();
    } catch (err) {
      return `Port ${port()} is in use and no free port was found (${err.message}).`;
    }
  }
  const exe = findCore() || (await chooseCore());
  if (!exe) return "The FVS core (fvs.exe) was not found.";

  const log = fs.openSync(coreLog(), "w");
  let exited = null;
  // Detached, so renders it is busy with outlive this window when the creator says so.
  const child = spawn(exe, ["serve"], { detached: true, windowsHide: true, stdio: ["ignore", log, log] });
  child.on("exit", (code) => { exited = code; });
  child.on("error", (err) => { exited = String(err); });
  child.unref();
  fs.closeSync(log);
  startedCore = true;

  const deadline = Date.now() + START_WAIT_MS;
  while (Date.now() < deadline) {
    await sleep(POLL_MS);
    s = await status();
    if (s && !s.other) return null;
    if (exited !== null) break;
  }
  startedCore = false;
  let tail = "";
  try {
    tail = fs.readFileSync(coreLog(), "utf8").trim().split(/\r?\n/).slice(-3).join("\n");
  } catch { /* no log yet */ }
  return (exited !== null ? "The FVS core stopped while starting." : "The FVS core did not answer in time.") +
    (tail ? `\n\n${tail}` : "") + `\n\nLog: ${coreLog()}`;
}

function stopCore(force) {
  const exe = findCore();
  if (!exe) return Promise.resolve();
  return new Promise((resolve) => {
    execFile(exe, force ? ["stop", "--force"] : ["stop"], { windowsHide: true, timeout: 30_000 }, () => resolve());
  });
}

// ---- the window ----------------------------------------------------------------------

function showLoading(error) {
  return win.loadFile(path.join(__dirname, "loading.html"), error ? { query: { error } } : undefined);
}

async function boot() {
  await showLoading();
  const error = await ensureCore();
  if (!win || win.isDestroyed()) return;
  if (error) {
    await showLoading(error);
    return;
  }
  // The session cookie the core's /auth page would set, without the token in a URL.
  await session.defaultSession.cookies.set({
    url: origin(), name: COOKIE, value: token(), httpOnly: true, sameSite: "strict", path: "/",
  });
  await win.loadURL(origin());
}

function createWindow() {
  const bounds = readSettings().bounds || { width: 1280, height: 860 };
  win = new BrowserWindow({
    ...bounds,
    minWidth: 900,
    minHeight: 600,
    show: false,
    title: "FVS",
    backgroundColor: BACKGROUND,
    icon: path.join(__dirname, "icon.png"),
    webPreferences: {
      contextIsolation: true, nodeIntegration: false, sandbox: true, spellcheck: false,
      preload: path.join(__dirname, "preload.js"),
    },
  });
  win.once("ready-to-show", () => win.show());

  const contents = win.webContents;
  contents.on("will-navigate", (event, url) => {
    if (url === RETRY_URL) {
      event.preventDefault();
      boot();
    } else if (!url.startsWith(`${origin()}/`) && !url.startsWith("file:")) {
      event.preventDefault(); // the web never loads inside this window
      if (/^https?:\/\//.test(url)) shell.openExternal(url);
    }
  });
  contents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith(`${origin()}/`)) {
      // The app's own pages (a job log, an Edit Spec) open in a small second window.
      return {
        action: "allow",
        overrideBrowserWindowOptions: { width: 900, height: 700, autoHideMenuBar: true, backgroundColor: BACKGROUND },
      };
    }
    if (/^https?:\/\//.test(url)) shell.openExternal(url);
    return { action: "deny" };
  });
  // No menu bar, so the keys people know from a browser are handled here.
  contents.on("before-input-event", (event, input) => {
    if (input.type !== "keyDown") return;
    const key = input.key.toLowerCase();
    const history = contents.navigationHistory;
    let done = true;
    if (key === "f5" || (input.control && key === "r")) boot();
    else if (input.alt && key === "arrowleft" && history.canGoBack()) history.goBack();
    else if (input.alt && key === "arrowright" && history.canGoForward()) history.goForward();
    else if (input.control && (key === "=" || key === "+")) contents.setZoomLevel(Math.min(contents.getZoomLevel() + 0.5, 3));
    else if (input.control && key === "-") contents.setZoomLevel(Math.max(contents.getZoomLevel() - 0.5, -2));
    else if (input.control && key === "0") contents.setZoomLevel(0);
    else if (key === "f11") win.setFullScreen(!win.isFullScreen());
    else done = false;
    if (done) event.preventDefault();
  });
  // The mouse's back and forward buttons.
  win.on("app-command", (_event, command) => {
    const history = contents.navigationHistory;
    if (command === "browser-backward" && history.canGoBack()) history.goBack();
    if (command === "browser-forward" && history.canGoForward()) history.goForward();
  });
  // The core restarted or stopped under the window: start over instead of a blank page.
  contents.on("did-fail-load", (_event, code, _text, url, isMainFrame) => {
    if (isMainFrame && url.startsWith(origin()) && code !== -3 && !quitting) boot();
  });

  win.on("close", (event) => {
    if (quitting) return;
    event.preventDefault();
    if (!win.isMaximized() && !win.isMinimized()) saveSettings({ bounds: win.getBounds() });
    leave();
  });
  win.on("closed", () => { win = null; });
  boot();
}

/** Settings → Browse: Windows' folder dialog, only for the core's own pages. */
async function pickFolder(event, title, start) {
  if (!event.senderFrame?.url.startsWith(`${origin()}/`)) return null;
  const pick = await dialog.showOpenDialog(win, {
    title: String(title),
    defaultPath: String(start),
    properties: ["openDirectory", "createDirectory"],
  });
  return pick.canceled ? null : pick.filePaths[0];
}

/** Closing the window: stop the core this app started, unless work is still running. */
async function leave() {
  const s = startedCore ? await status() : null;
  if (s && !s.other && s.active_jobs) {
    const { response } = await dialog.showMessageBox(win, {
      type: "question",
      title: "FVS is still working",
      message: `${s.active_jobs} job${s.active_jobs === 1 ? " is" : "s are"} still running.`,
      detail: "Keep working: FVS finishes renders and voiceovers with this window closed.\n" +
        "Stop now: unfinished jobs start again the next time you open FVS.",
      buttons: ["Keep working in the background", "Stop now", "Cancel"],
      defaultId: 0,
      cancelId: 2,
    });
    if (response === 2) return;
    if (response === 1) await stopCore(true);
  } else if (s && !s.other) {
    win.hide();
    await stopCore(false);
  }
  quitting = true;
  app.quit();
}

// ---- the app -------------------------------------------------------------------------

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (!win) return;
    if (win.isMinimized()) win.restore();
    win.show();
    win.focus();
  });
  app.whenReady().then(() => {
    Menu.setApplicationMenu(null);
    ipcMain.handle("pick-folder", pickFolder);
    createWindow();
  });
  app.on("window-all-closed", () => app.quit());
  // Any other way out (the window closed by its page, a sign-out): still stop the core
  // this app started, unless it is busy.
  app.on("will-quit", (event) => {
    if (quitting || !startedCore) return;
    event.preventDefault();
    quitting = true;
    status()
      .then((s) => (s && !s.other && !s.active_jobs ? stopCore(false) : null))
      .finally(() => app.quit());
  });
}
