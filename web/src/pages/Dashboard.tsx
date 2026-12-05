// What is happening: counts by state, every project, Claude's activity, running jobs,
// and what needs the creator (REV-1, REV-2, REV-5).
import { useCallback, useState, type MouseEvent } from "react";
import { api, ONCE, useLive, WITH_PROGRESS, type ApiError, type Overview, type ProjectRow,
  type State } from "../api";
import { clock, Confirm, day, ErrorNote, Link, Mark, n, navigate, OpenFolder, StateChip,
  Toast } from "../ui";

interface Doctor {
  checks: { name: string; status: "ok" | "warn" | "fail"; detail: string; fix: string | null }[];
}

const TONE: Partial<Record<State, string>> = {
  rendering: "blue", claude_check: "blue", in_review: "amber", changes_requested: "amber",
  exported: "green",
};

export function Dashboard({ overview }: { overview: Overview | null }) {
  const { data, error, reload } = useLive<{ items: ProjectRow[] }>("/api/projects",
    WITH_PROGRESS);
  const [filter, setFilter] = useState<State | null>(null);
  const [query, setQuery] = useState("");
  const rows = data?.items ?? [];
  const words = query.trim().toLowerCase();
  const shown = rows.filter((r) => (!filter || r.state === filter) && (!words
    || `#${r.number} ${r.title} ${r.clips.join(" ")}`.toLowerCase().includes(words)));
  const narrowed = filter !== null || words !== "";
  const showAll = () => { setFilter(null); setQuery(""); };
  // The whole row opens the project; its link stays the way in for the keyboard.
  const openRow = (e: MouseEvent, number: number) => {
    if ((e.target as HTMLElement).closest("a, button, input, label")
      || window.getSelection()?.toString()) {
      return;
    }
    navigate(`/projects/${number}`);
  };
  // Projects ticked for deleting; only those still on the list count.
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<ApiError | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const clearToast = useCallback(() => setToast(null), []);
  const chosen = rows.filter((r) => picked.has(r.number));
  const allShown = shown.length > 0 && shown.every((r) => picked.has(r.number));
  const pick = (numbers: number[], on: boolean) => setPicked((old) => {
    const next = new Set(old);
    numbers.forEach((k) => (on ? next.add(k) : next.delete(k)));
    return next;
  });
  const deletePicked = async () => {
    setBusy(true);
    setFailed(null);
    try {
      const done = await api<{ summary: string }>("/api/projects/delete",
        { method: "POST", body: { projects: chosen.map((r) => r.number) } });
      setPicked(new Set());
      setToast(done.summary);
      reload();
    } catch (e) {
      setFailed(e as ApiError);
    }
    setBusy(false);
    setAsking(false);
  };
  const byId = new Map(rows.map((r) => [r.id, r]));
  const attention = rows.filter((r) => r.failed || r.state === "changes_requested");
  const total = overview ? Object.values(overview.counts).reduce((a, b) => a + b, 0) : 0;
  // A new installation: show what is still missing before the first video.
  const { data: doctor } = useLive<Doctor>(
    overview && total === 0 ? "/api/doctor?online=false" : null, ONCE);
  const todo = doctor?.checks.filter((c) => c.status !== "ok") ?? [];

  return (
    <main>
      <div className="head">
        <div className="stack-s">
          <span className="muted small">
            {!overview ? "Loading…" : overview.activity[0]
              ? `Last change ${clock(overview.activity[0].at)}, ${day(overview.activity[0].at)}`
              : "Nothing has happened yet"}
          </span>
          <h1>All projects{overview ? ` · ${total}` : ""}</h1>
          <div className="buttons">
            <OpenFolder folder="input">Open input folder</OpenFolder>
            <OpenFolder folder="output">Open output folder</OpenFolder>
          </div>
        </div>
        {overview && <BudgetCard overview={overview} />}
      </div>

      {todo.length > 0 && (
        <section className="card" aria-labelledby="setup-h">
          <h2 id="setup-h">Finish setting up</h2>
          <p>FVS needs these before it can make the first video.</p>
          <ul className="checks">
            {todo.map((c) => (
              <li key={c.name}>
                <Mark status={c.status} />
                <span>{c.name}{c.fix && <span className="fix">{c.fix}</span>}</span>
                <span>{c.detail}</span>
              </li>
            ))}
          </ul>
          <p style={{ margin: "12px 0 0" }}><Link to="/settings">Open Settings</Link></p>
        </section>
      )}

      {overview && (
        <section className="counters" aria-label="Show only the projects in one state">
          {(Object.keys(overview.labels) as State[]).map((s) => (
            <button key={s} type="button" className={`counter ${TONE[s] ?? ""}`}
              aria-pressed={filter === s} disabled={overview.counts[s] === 0 && filter !== s}
              onClick={() => setFilter(filter === s ? null : s)}>
              <b className="num">{overview.counts[s]}</b>
              <span>{overview.labels[s]}</span>
            </button>
          ))}
        </section>
      )}

      <div className="row">
        <section className="card flush" style={{ flex: "1 1 560px", minWidth: 0 }}>
          <div className="card-head">
            <h2>Projects</h2>
            <div className="tools">
              <span className="muted small" role="status">
                {!rows.length ? "" : chosen.length ? `${chosen.length} selected`
                  : narrowed ? `${shown.length} of ${rows.length}`
                    : `${rows.length} · latest activity first`}
              </span>
              {chosen.length > 0 && <>
                <button type="button" className="danger" onClick={() => setAsking(true)}>
                  Delete {chosen.length}</button>
                <button type="button" className="quiet" onClick={() => setPicked(new Set())}>
                  Clear</button>
              </>}
              {narrowed && <button type="button" className="quiet" onClick={showAll}>
                Show all</button>}
              <input type="search" className="search" value={query} placeholder="Search projects"
                aria-label="Search projects by title, clip or number"
                onChange={(e) => setQuery(e.target.value)} />
            </div>
          </div>
          <ErrorNote error={error ?? failed} />
          {!data && !error ? (
            <p className="muted" style={{ padding: "16px 20px" }}>Loading projects…</p>
          ) : data && rows.length === 0 ? (
            <p className="muted" style={{ padding: "16px 20px" }}>
              No projects yet. Put clips in the input folder and ask Claude to make videos
              from them.
            </p>
          ) : shown.length === 0 ? (
            <p className="muted" style={{ padding: "16px 20px" }}>
              No project matches{words ? ` “${query.trim()}”` : ""}
              {filter && overview ? ` in ${overview.labels[filter]}` : ""}.{" "}
              <button type="button" className="quiet" onClick={showAll}>Show all</button>
            </p>
          ) : (
            <div className="scroll-x">
              <table>
                <thead>
                  <tr>
                    <th scope="col" className="tick">
                      <input type="checkbox" checked={allShown}
                        aria-label={narrowed ? "Select the projects shown"
                          : "Select all projects"}
                        onChange={(e) => pick(shown.map((r) => r.number), e.target.checked)} />
                    </th>
                    <th scope="col">#</th><th scope="col">Video</th><th scope="col">State</th>
                    <th scope="col">Where it stands</th><th scope="col">Length</th></tr>
                </thead>
                <tbody>
                  {shown.map((r) => (
                    <tr key={r.id} className="link-row" onClick={(e) => openRow(e, r.number)}>
                      <td className="tick">
                        <input type="checkbox" checked={picked.has(r.number)}
                          aria-label={`Select project ${r.number}, ${r.title}`}
                          onChange={(e) => pick([r.number], e.target.checked)} />
                      </td>
                      <td className="num">#{r.number}</td>
                      <td>
                        <Link to={`/projects/${r.number}`} className="title">{r.title}</Link>
                        <div className="tiny muted">
                          {r.clips[0] ?? ""}{r.clips.length > 1 ? ` + ${r.clips.length - 1} more`
                            : ""}
                        </div>
                      </td>
                      <td>
                        <StateChip state={r.state} failed={r.failed}
                          label={overview?.labels[r.state] ?? r.state} />
                      </td>
                      <td>{r.where}</td>
                      <td className="num">{r.length ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <aside className="stack" style={{ flex: "0 1 320px", minWidth: 280 }}>
          <section className="card">
            <h2>What Claude is doing</h2>
            <p>Every tool call Claude makes, in plain words. Updates live.</p>
            {overview?.activity.length ? (
              <ul className="feed">
                {overview.activity.slice(0, 12).map((a) => (
                  <li key={a.id}><time dateTime={a.at}>{clock(a.at)}</time>
                    <span>{a.summary}</span></li>
                ))}
              </ul>
            ) : <p className="muted small">Nothing yet.</p>}
          </section>

          <section className="card">
            <h2>Running now</h2>
            {overview?.jobs.length ? (
              <ul className="plain">
                {overview.jobs.map((j) => {
                  const p = j.project_id ? byId.get(j.project_id) : undefined;
                  const pct = Math.round(100 * (j.progress ?? 0));
                  return (
                    <li key={j.id} style={{ display: "block" }}>
                      <div className="section-head small">
                        <b>{j.kind[0].toUpperCase() + j.kind.slice(1)}{p ? ` · #${p.number}`
                          : ""}</b>
                        <span className="muted num">
                          {j.state === "queued" ? "Queued" : j.progress_note ?? `${pct}%`}
                        </span>
                      </div>
                      <div className="bar thin" role="progressbar" aria-valuenow={pct}
                        aria-valuemin={0} aria-valuemax={100}
                        aria-label={`${j.kind} progress`}>
                        <div style={{ width: `${pct}%` }} />
                      </div>
                    </li>
                  );
                })}
              </ul>
            ) : <p className="muted small" style={{ marginTop: 8 }}>Nothing running.</p>}
          </section>

          {attention.length > 0 && (
            <section className="card stack" style={{ gap: 12 }}>
              <h2>Needs attention</h2>
              {attention.map((r) => (
                <div key={r.id} className={`alert ${r.failed ? "red" : ""}`}>
                  <b>#{r.number} {r.failed ? "failed" : "changes requested"}</b>
                  <p>{r.failed ? r.where : `Your note: "${r.note ?? ""}". Claude will pick it`
                    + " up on its next pass."}</p>
                  <Link to={`/projects/${r.number}`}>Open project</Link>
                </div>
              ))}
            </section>
          )}
        </aside>
      </div>
      <Confirm open={asking} busy={busy} onCancel={() => setAsking(false)}
        title={`Delete ${chosen.length} project${chosen.length === 1 ? "" : "s"}?`}
        action={`Delete ${chosen.length}`} onConfirm={deletePicked}>
        <p>Their scripts, voiceovers, edits and renders are removed for good. Videos you
          already exported stay in the output folder, and your clips are never touched.</p>
        <p className="muted small">
          {chosen.slice(0, 6).map((r) => `#${r.number} ${r.title}`).join(", ")}
          {chosen.length > 6 ? ` and ${chosen.length - 6} more` : ""}</p>
      </Confirm>
      <Toast text={toast} onDone={clearToast} />
    </main>
  );
}

function BudgetCard({ overview }: { overview: Overview }) {
  const { budget, quota } = overview;
  const pct = budget.limit ? Math.min(100, (100 * budget.spent_today) / budget.limit) : 100;
  return (
    <section className="budget" aria-label="Voice budget">
      <div className="line">
        <span className="muted">Voice budget today</span>
        <b className="num">{n(budget.spent_today)} of {n(budget.limit)} characters</b>
      </div>
      <div className="bar" role="progressbar" aria-valuenow={Math.round(pct)}
        aria-valuemin={0} aria-valuemax={100} aria-label="Voice budget used">
        <div style={{ width: `${pct}%` }} />
      </div>
      <div className="tiny muted" style={{ marginTop: 8 }}>
        {quota.available ? `ElevenLabs: ${n(quota.left ?? 0)} characters left this period`
          + (quota.resets_at ? ` · resets ${day(quota.resets_at)}` : "")
          : `ElevenLabs: ${quota.reason ?? "not connected"}`}
      </div>
    </section>
  );
}
