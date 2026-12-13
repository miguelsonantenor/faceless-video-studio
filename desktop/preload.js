"use strict";
// The one thing the web app can ask of this window: Windows' own "choose a folder" dialog.

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("fvsDesktop", {
  /** The chosen folder's path, or null when the creator cancels. */
  pickFolder: (title, start) => ipcRenderer.invoke("pick-folder", title, start),
});
