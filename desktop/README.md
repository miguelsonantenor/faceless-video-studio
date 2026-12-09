# FVS as a Windows app

An Electron window around the FVS core. It starts the core when it is not running, shows
its web app signed in, and stops the core on exit unless renders or voiceovers are still
running (it asks first).

## Two builds

| Build | Command | Needs on the computer | Where it lands |
|---|---|---|---|
| For this project folder | `npm run package` | this repo's `.venv` and FFmpeg on the PATH | `dist/FVS-win32-x64` |
| Stand-alone | freeze the core, then `npm run standalone` | nothing | `dist/standalone/FVS-win32-x64` |

Run `npm install` once first. During development: `npm start`.

## Freezing the core (for the stand-alone build)

PyInstaller turns the Python core into `build/dist/fvs/fvs.exe`. From the repo root, with
PyInstaller available to the project's Python:

```
python -m PyInstaller --noconfirm --clean --onedir --console --name fvs ^
  --distpath desktop/build/dist --workpath desktop/build/work --specpath desktop/build ^
  --icon "%CD%\desktop\icon.ico" --collect-data fvs --collect-submodules fvs ^
  --collect-submodules uvicorn --collect-data faster_whisper ^
  --exclude-module nvidia --exclude-module tkinter --exclude-module pytest ^
  --exclude-module mcp --exclude-module IPython --exclude-module matplotlib ^
  desktop/core_entry.py
```

The icon path is absolute because PyInstaller reads it relative to `--specpath`.
Build the web app first (`npm run build` in `web/`), since the freeze copies it.

`npm run standalone` then copies `ffmpeg.exe` and `ffprobe.exe` beside the core (from
`FVS_FFMPEG_DIR`, else the FFmpeg on the PATH) and packages everything.

## What the stand-alone build leaves out

- **The NVIDIA speech libraries** (2 GB). Speech recognition runs on the CPU. Copying the
  cuBLAS and cuDNN DLLs into a `cuda` folder beside `fvs.exe` turns the GPU on. Renders
  still use the graphics card's encoder when there is one.
- **The speech model** (500 MB). Settings → System check has a Download button.
- **The ElevenLabs key.** Pasted once in Settings.

FFmpeg is the gyan.dev build, licensed under the GPL v3; anyone given the app can get its
source from https://www.gyan.dev/ffmpeg/builds/.

## Settings of the window itself

`%APPDATA%\FVS\settings.json`: `"gpu": true` draws the window with the graphics card
(about 60 MB more memory); `"fvsExe"` points at another core. The core's own log of the
last start is `core.log` in the same folder.
