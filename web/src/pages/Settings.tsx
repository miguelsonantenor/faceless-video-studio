// Settings (REV-4): the ElevenLabs key and budget, voices, connecting Claude, folders,
// export, video defaults and the system check. The key is never shown in full.
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, ApiError, ONCE, useLive, type CreatorFolders, type Overview,
  type SettingsPayload } from "../api";
import { Confirm, day, ErrorNote, Mark, n, OpenFolder, size, Toast } from "../ui";

type Values = Record<string, string>;

interface Profile {
  alias: string; voice_id: string; model_id: string; speed: number; language: string;
  is_default: boolean; stability?: number; similarity?: number; style?: number;
  words_per_minute?: number;
}

export function Settings({ overview }: { overview: Overview | null }) {
  const { data, error, reload } = useLive<SettingsPayload>("/api/settings", ["settings_changed"]);
  const [toast, setToast] = useState<string | null>(null);
  const clearToast = useCallback(() => setToast(null), []);
  const saved = (msg: string) => { setToast(msg); reload(); };

  return (
    <main className="narrow">
      <h1>Settings</h1>
      <ErrorNote error={error} />
      {data && (
        <>
          <ElevenLabs data={data} overview={overview} onSaved={saved} />
          <ConnectClaude data={data} onSaved={saved} />
          <Folders data={data} onSaved={saved} />
          <Storage key={Object.values(data.folders).join("|")} onSaved={saved} />
          <InspirationSets key={data.folders.inspiration} onSaved={saved} />
          <VideoDefaults data={data} onSaved={saved} />
          <Performance data={data} onSaved={saved} />
          <SystemCheck />
        </>
      )}
      <Toast text={toast} onDone={clearToast} />
    </main>
  );
}

/** Run an action, keeping its error and busy state for the form that started it. */
function useAction() {
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setBusy(false);
    }
  };
  return { error, busy, run };
}

function copy(text: string, onSaved: (m: string) => void) {
  navigator.clipboard.writeText(text).then(() => onSaved("Copied."),
    () => onSaved("Could not copy; select the text and copy it by hand."));
}

// ---- Storage ------------------------------------------------------------------------------

interface StorageData {
  folders: { name: "workspace" | "output" | "input" | "inspiration"; path: string;
    bytes: number }[];
  old_renders: { count: number; bytes: number };
  leftovers: { count: number; bytes: number };
  free_bytes: number;
}

const FOLDER_WORDS: Record<string, [string, string]> = {
  workspace: ["FVS working files", "scripts, voiceovers and the current render of each video"],
  output: ["Exported videos", "the finished videos; yours to keep, move or delete"],
  input: ["Your clips", "FVS never changes or deletes these"],
  inspiration: ["Example videos", "the videos Claude studies for your style"],
};

/** Where the disk space goes, and what FVS can free by itself: old renders and what
 * deleted projects left in the cache. */
function Storage({ onSaved }: { onSaved: (m: string) => void }) {
  const { data, error, reload } = useLive<StorageData>("/api/storage", ONCE);
  const [asking, setAsking] = useState(false);
  const action = useAction();
  const old = data?.old_renders;
  const left = data?.leftovers;
  const count = (old?.count ?? 0) + (left?.count ?? 0);
  const bytes = (old?.bytes ?? 0) + (left?.bytes ?? 0);
  const clean = () => action.run(async () => {
    const r = await api<{ summary: string }>("/api/storage/clean", { method: "POST" });
    onSaved(r.summary);
    reload();
  }).finally(() => setAsking(false));

  return (
    <section className="card pad-l" aria-labelledby="st-h">
      <div className="section-head">
        <h2 id="st-h">Storage</h2>
        {data && <span className="muted small">{size(data.free_bytes)} free on this drive</span>}
      </div>
      <ErrorNote error={error} />
      {!data ? <p className="muted small">Measuring…</p> : (
        <>
          <ul className="plain storage">
            {data.folders.map((f) => (
              <li key={f.name}>
                <span>
                  <b>{FOLDER_WORDS[f.name][0]}</b>
                  <span className="muted small">{FOLDER_WORDS[f.name][1]}</span>
                </span>
                <b className="num">{size(f.bytes)}</b>
                <OpenFolder folder={f.name}>Open</OpenFolder>
              </li>
            ))}
          </ul>
          <div className="divide">
            <p className="small" style={{ margin: 0 }}>
              {count > 0
                ? [old && old.count > 0 ? `${old.count} old render${old.count === 1 ? "" : "s"}`
                  + ` (${size(old.bytes)}): earlier versions of videos that were rendered again.`
                  : "",
                left && left.count > 0 ? `${left.count} cached file${left.count === 1 ? "" : "s"}`
                  + ` (${size(left.bytes)}) that only deleted projects used.` : ""]
                  .filter(Boolean).join(" ") + " These can be removed."
                : "Nothing to free: FVS keeps only the current render of each video, and "
                  + "deleting a project removes its cached files with it."}
            </p>
            <div className="buttons">
              <button type="button" className="primary" onClick={() => setAsking(true)}
                disabled={count === 0 || action.busy}>
                {count > 0 ? `Free up ${size(bytes)}` : "Free up space"}</button>
              <button type="button" onClick={reload}>Measure again</button>
            </div>
            <ErrorNote error={action.error} />
            <p className="muted small" style={{ margin: 0 }}>To remove videos' working
              files, tick them on the Dashboard and choose Delete, or open one and choose
              Delete project. Their cached files go with them.</p>
          </div>
          <Confirm open={asking} title="Free up this space?" action="Free up space"
            busy={action.busy} onConfirm={clean} onCancel={() => setAsking(false)}>
            <p>{count} item{count === 1 ? "" : "s"} ({size(bytes)}) will be deleted for good:
              earlier renders and cached files of deleted projects. Exported videos, your
              clips and the current render of every project stay.</p>
            <p>A removed version can be rendered again if you ever need it.</p>
          </Confirm>
        </>
      )}
    </section>
  );
}

// ---- ElevenLabs ---------------------------------------------------------------------------

function ElevenLabs({ data, overview, onSaved }: { data: SettingsPayload;
  overview: Overview | null; onSaved: (m: string) => void }) {
  const [key, setKey] = useState("");
  const [budget, setBudget] = useState(String(data.settings["voice.daily_budget_chars"]));
  const [reset, setReset] = useState(String(data.settings["voice.budget_reset_time"]));
  const keyAction = useAction();
  const budgetAction = useAction();
  const quota = overview?.quota;

  const saveKey = (e: FormEvent) => {
    e.preventDefault();
    keyAction.run(async () => {
      const r = await api<{ key_last4: string }>("/api/key", { method: "PUT", body: { key } });
      setKey("");
      onSaved(`Key saved and tested (ends in ${r.key_last4}).`);
    });
  };
  const saveBudget = (e: FormEvent) => {
    e.preventDefault();
    budgetAction.run(async () => {
      await api("/api/settings", { method: "PATCH", body: {
        "voice.daily_budget_chars": Number(budget), "voice.budget_reset_time": reset } });
      onSaved("Voice budget saved.");
    });
  };

  return (
    <section className="card pad-l" aria-labelledby="el-h">
      <h2 id="el-h">ElevenLabs</h2>
      <div className="stack-s">
        <b>API key</b>
        <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <span className="well">{data.elevenlabs.configured
            ? `••••••••••••${data.elevenlabs.key_last4}` : "No key saved"}</span>
          {data.elevenlabs.configured && quota?.available && (
            <span className="ok"><Mark status="ok" /> Key works</span>)}
          {data.elevenlabs.configured && quota && !quota.available && (
            <span className="error">{quota.reason}</span>)}
        </div>
      </div>
      <form className="stack-s" onSubmit={saveKey}>
        <label htmlFor="key" className="small muted">Replace key: paste a new one from your
          ElevenLabs account page</label>
        <div style={{ display: "flex", gap: 10 }}>
          <input id="key" className="mono" type="password" autoComplete="off" value={key}
            onChange={(e) => setKey(e.target.value)} placeholder="Paste a new key"
            style={{ flex: 1, minWidth: 0 }} />
          <button className="primary" disabled={keyAction.busy || !key.trim()}>
            {keyAction.busy ? "Testing…" : "Save and test"}</button>
        </div>
        <span className="tiny muted">Saved only on this computer, in ~/.fvs/config.toml. FVS
          never shows the full key again and never gives it to Claude.</span>
        <ErrorNote error={keyAction.error} />
      </form>
      <form className="grid-fields" onSubmit={saveBudget}>
        <label className="field">Daily budget (characters)
          <input type="number" min={0} value={budget} onChange={(e) => setBudget(e.target.value)} />
        </label>
        <label className="field">Budget resets at
          <input type="time" value={reset} onChange={(e) => setReset(e.target.value)} />
        </label>
        <div className="stack-s">
          <b>ElevenLabs plan</b>
          <span className="muted" style={{ paddingTop: 10 }}>
            {quota?.available ? `${n(quota.left ?? 0)} characters left`
              + (quota.resets_at ? ` · resets ${day(quota.resets_at)}` : "")
              : "Not available until a key works"}</span>
        </div>
        <div><button className="primary" disabled={budgetAction.busy}>Save budget</button>
          <ErrorNote error={budgetAction.error} /></div>
      </form>
      <Voices onSaved={onSaved} />
    </section>
  );
}

interface Model { model_id: string; name: string; description: string; languages: number }

/** The speech models the ElevenLabs account offers (v2, v3 and any newer one). */
function ModelSelect({ value, onChange, models, id }: { value: string;
  onChange: (v: string) => void; models: Model[] | null; id?: string }) {
  const known = models?.some((m) => m.model_id === value);
  return (
    <select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
      {!known && <option value={value}>{value}</option>}
      {models?.map((m) => (
        <option key={m.model_id} value={m.model_id}>{m.name}</option>
      ))}
    </select>
  );
}

function Voices({ onSaved }: { onSaved: (m: string) => void }) {
  const { data, reload } = useLive<{ items: Profile[] }>("/api/voices");
  const { data: models, error: modelsError } = useLive<{ items: Model[] }>("/api/voice-models", ONCE);
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ alias: "", voice_id: "", model_id: "eleven_multilingual_v2",
    speed: "1.0", language: "en" });
  const action = useAction();
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) =>
    setForm({ ...form, [k]: e.target.value });

  // The whole profile goes back, so nothing (speed, words a minute) falls back to a default.
  const save = (p: Profile, changes: Partial<Profile>, makeDefault: boolean, msg: string) =>
    action.run(async () => {
      const { alias, is_default: _d, ...rest } = { ...p, ...changes };
      await api(`/api/voices/${encodeURIComponent(alias)}?make_default=${makeDefault}`,
        { method: "PUT", body: rest });
      reload();
      onSaved(msg);
    });

  const add = (e: FormEvent) => {
    e.preventDefault();
    action.run(async () => {
      await api(`/api/voices/${encodeURIComponent(form.alias)}?make_default=false`,
        { method: "PUT", body: { voice_id: form.voice_id, model_id: form.model_id,
          speed: Number(form.speed), language: form.language } });
      reload();
      onSaved(`Voice profile ${form.alias} saved.`);
      setAdding(false);
    });
  };

  return (
    <div className="divide">
      <div className="section-head">
        <b>Voice profiles</b>
        <button onClick={() => setAdding(!adding)}>{adding ? "Cancel" : "Add voice profile"}</button>
      </div>
      {modelsError && <p className="small muted">The model list needs a working key; you can
        still type a model ID by adding a profile.</p>}
      {adding && (
        <form className="grid-fields" onSubmit={add}>
          <label className="field">Name (lowercase, no spaces)
            <input required pattern="[a-z0-9_\-]{1,40}" value={form.alias} onChange={set("alias")} />
          </label>
          <label className="field">ElevenLabs voice ID
            <input required className="mono" value={form.voice_id} onChange={set("voice_id")} />
          </label>
          <label className="field">Model
            <ModelSelect value={form.model_id} models={models?.items ?? null}
              onChange={(v) => setForm({ ...form, model_id: v })} />
          </label>
          <label className="field">Speed (0.7 to 1.2)
            <input type="number" min={0.7} max={1.2} step={0.05} value={form.speed}
              onChange={set("speed")} />
          </label>
          <label className="field">Language
            <input required value={form.language} onChange={set("language")} />
          </label>
          <div><button className="primary" disabled={action.busy}>Save profile</button></div>
        </form>
      )}
      <ErrorNote error={action.error} />
      <ul className="plain">
        {data?.items.map((p) => (
          <li key={p.alias} style={{ alignItems: "center", flexWrap: "wrap", gap: 10 }}>
            <b style={{ minWidth: 120 }}>{p.alias}</b>
            <label className="small muted" style={{ display: "flex", alignItems: "center",
              gap: 8 }}>Model
              <ModelSelect value={p.model_id} models={models?.items ?? null}
                onChange={(v) => save(p, { model_id: v }, false,
                  `${p.alias} now uses ${models?.items.find((m) => m.model_id === v)?.name ?? v}.`)} />
            </label>
            <span className="muted" style={{ flex: 1 }}>{p.language} · speed {p.speed.toFixed(2)}</span>
            {p.is_default ? <span className="muted">Default</span> : (
              <button onClick={() => save(p, {}, true, `${p.alias} is now the default.`)}>
                Make default</button>
            )}
          </li>
        ))}
      </ul>
      <span className="tiny muted">Every voiceover is made in one take. Eleven v4 and v3
        are the most expressive and follow voice directions such as [laughs].</span>
    </div>
  );
}

// ---- Connect Claude ---------------------------------------------------------------------

interface Desktop {
  path: string; installed: boolean; config: unknown; mcp_address: string; claude_code: string;
}

function ConnectClaude({ data, onSaved }: { data: SettingsPayload;
  onSaved: (m: string) => void }) {
  const { data: desktop, reload } = useLive<Desktop>("/api/claude-desktop", ONCE);
  const action = useAction();
  const config = desktop ? JSON.stringify(desktop.config, null, 2) : "";

  const install = () => action.run(async () => {
    await api("/api/claude-desktop", { method: "POST" });
    reload();
    onSaved("Added to Claude Desktop. Restart Claude Desktop to use FVS.");
  });
  const copyToken = () => action.run(async () => {
    copy((await api<{ token: string }>("/api/token")).token, onSaved);
  });

  return (
    <section className="card pad-l" aria-labelledby="cc-h">
      <div className="section-head">
        <h2 id="cc-h">Connect Claude</h2>
        {desktop?.installed && <span className="chip green">In Claude Desktop's config</span>}
      </div>
      <div className="stack-s">
        <b>Claude Desktop</b>
        <span className="small muted">One click adds FVS to Claude Desktop's config file
          ({desktop?.path ?? "…"}). Restart Claude Desktop afterwards. Or copy the config and
          paste it in yourself.</span>
        <pre className="well">{config}</pre>
        <div className="buttons" style={{ marginTop: 6 }}>
          <button className="primary" disabled={action.busy} onClick={install}>
            {desktop?.installed ? "Add again" : "Add to Claude Desktop"}</button>
          <button onClick={() => copy(config, onSaved)}>Copy config</button>
        </div>
      </div>
      <div className="divide">
        <b>Local MCP address, for Claude Code and other MCP apps on this computer</b>
        <div style={{ display: "grid", gridTemplateColumns: "80px 1fr auto", gap: 10,
          alignItems: "center" }}>
          <span className="small muted">Address</span>
          <span className="well">{data.mcp.address}</span>
          <button onClick={() => copy(data.mcp.address, onSaved)}>Copy</button>
          <span className="small muted">Token</span>
          <span className="well">••••••••••••••••{data.mcp.token_last4}</span>
          <button onClick={copyToken}>Copy</button>
        </div>
        {desktop && <pre className="well">{desktop.claude_code}</pre>}
        <span className="tiny muted">Only programs on this computer that have the token can
          connect. Web pages are blocked.</span>
        <ErrorNote error={action.error} />
      </div>
    </section>
  );
}

// ---- folders and export -----------------------------------------------------------------

declare global {
  interface Window {
    /** Only in the Windows app (desktop/preload.js); a browser has no folder dialog. */
    fvsDesktop?: { pickFolder: (title: string, start: string) => Promise<string | null> };
  }
}

const FOLDER_FIELDS: [keyof CreatorFolders, string, string][] = [
  ["input", "Input folder", "your clips; FVS only reads them"],
  ["output", "Output folder", "where finished videos go"],
  ["inspiration", "Inspiration folder", "example videos for Claude to study; FVS only reads them"],
];

function FolderField({ name, label, hint, value, onChange }: { name: keyof CreatorFolders;
  label: string; hint: string; value: string; onChange: (path: string) => void }) {
  const desktop = window.fvsDesktop;
  const browse = async () => {
    const picked = await desktop?.pickFolder(`Choose the ${label.toLowerCase()}`, value);
    if (picked) onChange(picked);
  };
  return (
    <div className="folder-row">
      <label className="field">
        <span>{label} <span className="muted" style={{ fontWeight: 400 }}>({hint})</span></span>
        <input className="mono" value={value} spellCheck={false}
          onChange={(e) => onChange(e.target.value)} />
      </label>
      <div className="buttons">
        {desktop && <button type="button" onClick={browse}
          aria-label={`Browse for the ${label.toLowerCase()}`}>Browse…</button>}
        <OpenFolder folder={name}>Open</OpenFolder>
      </div>
    </div>
  );
}

function Folders({ data, onSaved }: { data: SettingsPayload; onSaved: (m: string) => void }) {
  const [folders, setFolders] = useState<CreatorFolders>(data.folders);
  const [dest, setDest] = useState(String(data.settings["export.destination"]));
  const [autoExport, setAutoExport] = useState(Boolean(data.settings["export.auto_export_passed"]));
  const action = useAction();

  const changed = FOLDER_FIELDS.map(([name]) => name)
    .filter((name) => folders[name] !== data.folders[name]);

  const save = (e: FormEvent) => {
    e.preventDefault();
    action.run(async () => {
      if (changed.length) {
        setFolders(await api<CreatorFolders>("/api/folders", { method: "PUT",
          body: Object.fromEntries(changed.map((name) => [name, folders[name]])) }));
      }
      await api("/api/settings", { method: "PATCH", body: {
        "export.destination": dest, "export.auto_export_passed": autoExport } });
      onSaved(changed.length ? "Saved. FVS uses the new folders from now on." : "Saved.");
    });
  };

  return (
    <form className="card pad-l" aria-labelledby="f-h" onSubmit={save}>
      <h2 id="f-h">Folders and export</h2>
      {FOLDER_FIELDS.map(([name, label, hint]) => (
        <FolderField key={name} name={name} label={label} hint={hint} value={folders[name]}
          onChange={(path) => setFolders((now) => ({ ...now, [name]: path }))} />
      ))}
      {changed.length > 0 && (
        <p className="small muted" role="status" style={{ margin: 0 }}>
          Not saved yet. Files are not moved: what is in the old folder stays there.
          {changed.includes("input") && " Projects keep using their clips from the old folder."}
          {changed.includes("inspiration") && " Copy your example videos to the new folder"
            + " before you save, or the notes on them are lost. Guidelines are kept."}
        </p>
      )}
      <fieldset>
        <legend>When a video is approved</legend>
        <label style={{ display: "flex", gap: 8, alignItems: "center", minHeight: 32 }}>
          <input type="radio" name="dest" style={{ minHeight: 0 }} checked={dest === "folder"}
            onChange={() => setDest("folder")} />
          Write the package to the output folder
        </label>
        <label className="muted" style={{ display: "flex", gap: 8, alignItems: "center",
          minHeight: 32 }}>
          <input type="radio" name="dest" style={{ minHeight: 0 }} disabled />
          Also upload a TikTok draft (coming later)
        </label>
      </fieldset>
      <label style={{ display: "flex", gap: 8, alignItems: "center", minHeight: 32 }}>
        <input type="checkbox" style={{ minHeight: 0 }} checked={autoExport}
          onChange={(e) => setAutoExport(e.target.checked)} />
        Export a video as soon as it passes every check (one with a warning or a failed
        check still waits for your review)
      </label>
      <div><button className="primary" disabled={action.busy}>Save</button></div>
      <ErrorNote error={action.error} />
    </form>
  );
}

// ---- inspiration sets ---------------------------------------------------------------------

interface InspirationVideo { number: number; file_name: string; content_hash: string;
  note: string }
interface Guideline { number: number; version: number; text: string; author: string;
  saved_at: string; words: number; before_redo: boolean }
interface InspirationSet { name: string; folder: string; videos: InspirationVideo[];
  guideline: Guideline | null }

/** The written guideline of one set: Claude writes it after studying the examples, and
 * the creator can read and correct it here. */
function GuidelineEditor({ set, onSaved }: { set: InspirationSet;
  onSaved: (m: string) => void }) {
  const g = set.guideline;
  const saved = g?.text ?? "";
  const [text, setText] = useState(saved);
  const action = useAction();
  useEffect(() => setText(saved), [saved]);
  const changed = text.trim() !== saved;
  const save = () => action.run(async () => {
    await api(`/api/inspiration/${encodeURIComponent(set.name)}/guideline`,
      { method: "PUT", body: { text } });
    onSaved(`Guideline of ${set.name} saved.`);
  });
  const id = `guideline-${set.name}`;
  return (
    <details className="guideline">
      <summary>
        {g ? <><b>Guideline {g.number}</b> · version {g.version} · {n(g.words)} words ·
          saved {day(g.saved_at)} by {g.author === "claude" ? "Claude" : "you"}
          {g.before_redo && <> · <Mark status="warn" /> made from the old study</>}</>
          : <>No written guideline yet</>}
      </summary>
      <div className="stack-s" style={{ marginTop: 8 }}>
        <label className="small muted" htmlFor={id}>How videos in this style are made.
          Claude reads it before writing; tell Claude “follow guideline
          {g ? ` ${g.number}` : " …"}”, or correct it here.</label>
        <textarea id={id} className="mono" rows={16} value={text} spellCheck={false}
          placeholder="Claude writes this after studying the examples. You can also write it yourself."
          onChange={(e) => setText(e.target.value)} />
        <ErrorNote error={action.error} />
        <div className="buttons">
          <button type="button" className="primary" onClick={save}
            disabled={action.busy || !changed || !text.trim()}>Save guideline</button>
          {changed && <button type="button" className="quiet"
            onClick={() => setText(saved)}>Undo changes</button>}
        </div>
      </div>
    </details>
  );
}

function InspirationSets({ onSaved }: { onSaved: (m: string) => void }) {
  const { data, error, reload } = useLive<{ folder: string; default: string;
    sets: InspirationSet[] }>("/api/inspiration", ONCE);
  const action = useAction();
  const sets = data?.sets.filter((s) => s.videos.length || s.guideline) ?? [];
  const [redoing, setRedoing] = useState<string | null>(null);

  const redo = (name: string) => action.run(async () => {
    await api(`/api/inspiration/${encodeURIComponent(name)}/redo`, { method: "POST" });
    setRedoing(null);
    reload();
    onSaved(`Studying ${name} again from scratch. Ask Claude for a new guideline once it's done.`);
  });

  const choose = (name: string) => action.run(async () => {
    await api("/api/settings", { method: "PATCH", body: { "defaults.inspiration_set": name } });
    reload();
    onSaved(name ? `Claude now follows the ${name} examples.` : "No inspiration set chosen.");
  });
  const note = (set: string, v: InspirationVideo, text: string) => {
    if (text === v.note) return;
    action.run(async () => {
      await api(`/api/inspiration/${encodeURIComponent(set)}/videos/${v.number}/note`,
        { method: "PUT", body: { note: text } });
      reload();
      onSaved("Note saved.");
    });
  };

  return (
    <section className="card pad-l" aria-labelledby="in-h">
      <div className="section-head">
        <h2 id="in-h">Inspiration</h2>
        <div className="buttons">
          <button onClick={reload}>Look again</button>
          <OpenFolder folder="inspiration">Open inspiration folder</OpenFolder>
        </div>
      </div>
      <p className="small muted">Put videos whose style you want in the inspiration folder,
        one subfolder per style (for example <span className="mono">perfume</span>). Claude
        measures their length, pace, hooks and sound, looks at their frames, and makes your
        videos the same way. Their footage is never used. What Claude learns from a set is
        kept with it as a numbered guideline, so every new conversation starts from it.</p>
      <ErrorNote error={error ?? action.error} />
      {data && (
        <label className="field" style={{ maxWidth: 360 }}>Claude follows
          <select value={data.default} onChange={(e) => choose(e.target.value)}>
            <option value="">No set</option>
            {sets.map((s) => <option key={s.name} value={s.name}>
              {s.name} ({s.videos.length} video{s.videos.length === 1 ? "" : "s"})</option>)}
          </select>
        </label>
      )}
      {data && !sets.length && <p className="muted small">No example videos yet in
        {" "}<span className="mono">{data.folder}</span>.</p>}
      {sets.map((s) => (
        <div key={s.name} className="divide stack-s">
          <div className="section-head">
            <b>{s.name}</b>
            {s.videos.length > 0 && <button type="button" className="quiet"
              onClick={() => setRedoing(s.name)}>Redo the study</button>}
          </div>
          <GuidelineEditor set={s} onSaved={(m) => { reload(); onSaved(m); }} />
          <div className="insp-videos">
            {s.videos.map((v) => (
              <div key={v.content_hash} className="insp-video">
                <img alt="" loading="lazy" src={`/api/inspiration/${encodeURIComponent(s.name)}`
                  + `/thumbs/${v.content_hash}.jpg`} />
                <label className="field small">{v.number}. {v.file_name}
                  <input defaultValue={v.note} placeholder="What to take from it, e.g. the hook"
                    onBlur={(e) => note(s.name, v, e.target.value.trim())} />
                </label>
              </div>
            ))}
          </div>
        </div>
      ))}
      <Confirm open={redoing !== null} title={`Redo the study of ${redoing ?? ""}?`}
        action="Redo the study" busy={action.busy} onCancel={() => setRedoing(null)}
        onConfirm={() => redoing && redo(redoing)}>
        <p>FVS analyses every example video again from scratch: shots, sound and words.
          What it measured before is thrown away.</p>
        <p>The written guideline is kept, but it was made from the old study, so Claude
          won't read it any more. Ask Claude to study the set and write a new one.</p>
      </Confirm>
    </section>
  );
}

// ---- performance --------------------------------------------------------------------------

interface Hardware { gpu_encoder: string | null; whisper: string; device: "gpu" | "cpu" }

function Performance({ data, onSaved }: { data: SettingsPayload;
  onSaved: (m: string) => void }) {
  const { data: hw, reload } = useLive<Hardware>("/api/hardware", ["settings_changed"]);
  const action = useAction();
  const device = String(data.settings["performance.device"]);
  const pick = (value: string) => action.run(async () => {
    await api("/api/settings", { method: "PATCH", body: { "performance.device": value } });
    reload();
    onSaved(value === "gpu" ? "Renders and speech recognition use the GPU."
      : "Renders and speech recognition use the CPU only.");
  });
  const option = (value: string, label: string, detail: string) => (
    <label style={{ display: "flex", gap: 8, alignItems: "flex-start", minHeight: 32 }}>
      <input type="radio" name="device" style={{ minHeight: 0, marginTop: 4 }}
        checked={device === value} disabled={action.busy} onChange={() => pick(value)} />
      <span>{label}<br /><span className="small muted">{detail}</span></span>
    </label>
  );
  const gpuDetail = !hw ? "Checking the GPU…"
    : (hw.gpu_encoder ? `Renders encode on the GPU (${hw.gpu_encoder})`
      : "No working GPU encoder was found, so renders still encode on the CPU")
      + (hw.device === "gpu" ? `; speech recognition runs on the ${hw.whisper}.` : ".");
  return (
    <section className="card pad-l" aria-labelledby="pf-h">
      <h2 id="pf-h">Performance</h2>
      <fieldset>
        <legend>Where heavy work runs</legend>
        {option("gpu", "GPU (recommended)", gpuDetail)}
        {option("cpu", "CPU only", "Slower. Use it if the GPU is busy with something else "
          + "or renders fail on it.")}
      </fieldset>
      <ErrorNote error={action.error} />
      <Limits data={data} onSaved={onSaved} />
    </section>
  );
}

const LIMIT_KEYS = ["performance.cpu_limit_percent", "performance.memory_limit_gb",
  "performance.rest_percent"];

function Limits({ data, onSaved }: { data: SettingsPayload; onSaved: (m: string) => void }) {
  const initial = () => Object.fromEntries(LIMIT_KEYS.map((k) => [k, String(data.settings[k])]));
  const [v, setV] = useState<Values>(initial);
  const stored = LIMIT_KEYS.map((k) => data.settings[k]).join("|");
  useEffect(() => setV(initial()), [stored]);
  const action = useAction();
  const save = (e: FormEvent) => {
    e.preventDefault();
    action.run(async () => {
      const body = Object.fromEntries(LIMIT_KEYS.map((k) => [k, Number(v[k])]));
      await api("/api/settings", { method: "PATCH", body });
      onSaved("Saved. The new limits apply at once.");
    });
  };
  const num = (k: string, label: string, min: number, max: number) => (
    <label className="field">{label}
      <input type="number" min={min} max={max} value={v[k]}
        onChange={(e) => setV({ ...v, [k]: e.target.value })} />
    </label>
  );
  return (
    <form onSubmit={save}>
      <fieldset>
        <legend>How hard FVS may push the computer</legend>
        <p className="small muted">Lower values keep the computer cooler and quieter during
          long analyses and renders; work takes longer.</p>
        <div className="grid-fields">
          {num("performance.cpu_limit_percent", "Most CPU FVS may use (%)", 10, 100)}
          {num("performance.memory_limit_gb", "Most memory FVS may use (GB)", 2, 256)}
          {num("performance.rest_percent", "Pause after heavy work (% of its time)", 0, 200)}
        </div>
        <button type="submit" className="primary" disabled={action.busy}>Save limits</button>
      </fieldset>
      <ErrorNote error={action.error} />
    </form>
  );
}

// ---- video defaults -----------------------------------------------------------------------

const DEFAULT_KEYS = ["defaults.template", "video.frame_rate", "video.quality",
  "video.color", "video.size", "video.target_min_seconds",
  "video.target_max_seconds", "video.max_seconds", "render.renders_at_once",
  "safe_zone.top", "safe_zone.bottom", "safe_zone.left", "safe_zone.right"];

function VideoDefaults({ data, onSaved }: { data: SettingsPayload;
  onSaved: (m: string) => void }) {
  const initial = () => Object.fromEntries(DEFAULT_KEYS.map((k) => [k,
    String(data.settings[k])]));
  const [v, setV] = useState<Values>(initial);
  const { data: templates } = useLive<{ items: { name: string; description: string }[] }>(
    "/api/templates", ONCE);
  const action = useAction();
  // Live events reload the settings often; only a real change to these values (say, Claude
  // changed one) replaces what the creator is typing.
  const stored = DEFAULT_KEYS.map((k) => data.settings[k]).join("|");
  useEffect(() => setV(initial()), [stored]);

  const min = Number(v["video.target_min_seconds"]);
  const max = Number(v["video.target_max_seconds"]);
  const hard = Number(v["video.max_seconds"]);
  const problem = min > max ? "The shortest target must not be longer than the longest."
    : max > hard ? "The target must fit inside the maximum length." : null;
  const set = (k: string) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });

  const save = (e: FormEvent) => {
    e.preventDefault();
    action.run(async () => {
      const body = Object.fromEntries(DEFAULT_KEYS.map((k) => [k,
        typeof data.settings[k] === "number" ? Number(v[k]) : v[k]]));
      await api("/api/settings", { method: "PATCH", body });
      onSaved("Saved. Lengths and the template apply to new scripts and plans; the frame "
        + "rate, quality, colour and size apply to the next render of each video.");
    });
  };

  const num = (k: string, label: string, extra: Record<string, number> = {}) => (
    <label className="field">{label}
      <input type="number" value={v[k]} onChange={set(k)} {...extra}
        aria-invalid={problem && k.startsWith("video.") ? true : undefined} />
    </label>
  );

  return (
    <form className="card pad-l" aria-labelledby="vd-h" onSubmit={save}>
      <h2 id="vd-h">Video defaults</h2>
      <div className="grid-fields">
        <label className="field">Template
          <select value={v["defaults.template"]} onChange={set("defaults.template")}>
            {(templates?.items ?? [{ name: v["defaults.template"], description: "" }]).map((t) => (
              <option key={t.name} value={t.name}>{t.name.replace(/_/g, " ")}</option>
            ))}
          </select>
        </label>
        <label className="field">Frame rate
          <select value={v["video.frame_rate"]} onChange={set("video.frame_rate")}>
            <option value="0">Same as my clips (up to 60 fps)</option>
            {[24, 25, 30, 50, 60].map((k) => <option key={k} value={k}>{k} fps</option>)}
          </select>
        </label>
        <label className="field">Quality
          <select value={v["video.quality"]} onChange={set("video.quality")}>
            <option value="visually_lossless">Visually lossless (recommended)</option>
            <option value="maximum">Maximum (closer to the clips, larger files)</option>
            <option value="tiktok">TikTok upload, 10–15 Mb/s</option>
          </select>
        </label>
        <label className="field">Colour
          <select value={v["video.color"]} onChange={set("video.color")}>
            <option value="clips">Same as my clips</option>
            <option value="sdr">Standard (SDR), for TikTok</option>
          </select>
        </label>
        <label className="field">Size
          <select value={v["video.size"]} onChange={set("video.size")}>
            <option value="clips">Same as my clips</option>
            <option value="1080p">1080p, for TikTok</option>
            <option value="1440p">1440p</option>
            <option value="2160p">4K</option>
          </select>
        </label>
        <label className="field">Renders at the same time
          <select value={v["render.renders_at_once"]} onChange={set("render.renders_at_once")}>
            <option value="0">Automatic</option>
            {[1, 2, 3, 4].map((k) => <option key={k} value={k}>{k}</option>)}
          </select>
        </label>
      </div>
      <p className="small muted">"Same as my clips" keeps their size (4K stays 4K), colour (HDR
        stays HDR) and full quality. The TikTok choices follow TikTok's upload advice: 1080p,
        standard colour, 10–15 Mb/s. A size larger than the clips enlarges them without adding
        detail.</p>
      <div className="grid-fields">
        {num("video.target_min_seconds", "Target length from (s)", { min: 5, max: 180 })}
        {num("video.target_max_seconds", "Target length to (s)", { min: 5, max: 180 })}
        {num("video.max_seconds", "Maximum length (s)", { min: 5, max: 600 })}
      </div>
      {problem && <p className="error" role="alert">{problem}</p>}
      <fieldset>
        <legend>TikTok safe zone (pixels kept clear in a 1080×1920 frame)</legend>
        <div className="grid-fields" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(120px, 1fr))" }}>
          {num("safe_zone.top", "Top", { min: 0, max: 900 })}
          {num("safe_zone.bottom", "Bottom", { min: 0, max: 900 })}
          {num("safe_zone.left", "Left", { min: 0, max: 500 })}
          {num("safe_zone.right", "Right", { min: 0, max: 500 })}
        </div>
      </fieldset>
      <div><button className="primary" disabled={action.busy || !!problem}>Save defaults</button></div>
      <ErrorNote error={action.error} />
    </form>
  );
}

// ---- system check -------------------------------------------------------------------------

interface Doctor { status: string; checks: { name: string; status: "ok" | "warn" | "fail";
  detail: string; fix: string }[] }

function SystemCheck() {
  const [online, setOnline] = useState(false);
  const { data, error, reload } = useLive<Doctor>(`/api/doctor?online=${online}`, ONCE);
  const model = useAction();
  const download = () => model.run(async () => {
    await api("/api/whisper/download", { method: "POST" });
    reload();
  });
  return (
    <section className="card pad-l" aria-labelledby="sc-h">
      <div className="section-head">
        <h2 id="sc-h">System check</h2>
        <button onClick={() => (online ? reload() : setOnline(true))}>
          Run again, with the ElevenLabs test</button>
      </div>
      <ErrorNote error={error} />
      <ErrorNote error={model.error} />
      {!data ? <p className="muted small">Checking…</p> : (
        <ul className="checks">
          {data.checks.map((c) => (
            <li key={c.name}>
              <Mark status={c.status} />
              <span>{c.name}{c.status !== "ok" && c.fix && <span className="fix">{c.fix}</span>}</span>
              <span>{c.detail}</span>
              {c.name === "Whisper model" && c.status === "warn" && (
                <button type="button" className="primary" disabled={model.busy}
                  onClick={download}>
                  {model.busy ? "Downloading… this takes a few minutes" : "Download (500 MB)"}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
