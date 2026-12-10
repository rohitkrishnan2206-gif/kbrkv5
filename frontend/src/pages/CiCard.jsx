import { useState } from "react";
import { api } from "../api.js";
import { Markdown } from "../md.jsx";
import { Card, Diff, fmtTime, relTime, useLoad } from "../ui.jsx";

const CAT = {
  ci_test_failure: "Test failure", ci_build_error: "Build / compile error", ci_dependency: "Dependency install",
  ci_secret_permission: "Secret / permission", ci_timeout_flaky: "Timeout or flaky", ci_runner: "Runner / infrastructure",
  ci_workflow_config: "Workflow file error", ci_failure: "Other failure",
};

const safeUrl = (u) => (typeof u === "string" && /^https:\/\//.test(u) ? u : null);

// GitHub Actions context for an incident that came from a failed CI job. Renders nothing for cloud-log incidents.
export default function CiCard({ id, analyst }) {
  const { data } = useLoad(() => api(`/api/ci/incidents/${id}`), [id]);
  const [fix, setFix] = useState(null);
  const [busy, setBusy] = useState(false);
  if (!data || !data.ci) return null;
  const f = data.failures[0], d = f.details || {};
  const link = data.repo_link;
  const jobUrl = safeUrl(f.html_url);

  async function draft() {
    setBusy(true); setFix(null);
    try { setFix(await api(`/api/ci/incidents/${id}/fix`, { method: "POST" })); } catch (e) { setFix({ error: e.message }); } finally { setBusy(false); }
  }

  return (
    <>
      <div style={{ height: 14 }} />
      <Card title="GitHub Actions failure" actions={jobUrl && <a className="btn sm" href={jobUrl} target="_blank" rel="noopener noreferrer">Open job in GitHub &#8599;</a>}>
        <div className="row" style={{ marginBottom: 8 }}>
          <span className="badge cloud-github">{f.repo}</span>
          <span className="badge">{CAT[f.category] || f.category}</span>
          <span className="chip">branch {f.branch || "?"}</span>
          <span className="chip" title={d.commit_message || ""}>commit {(f.sha || "").slice(0, 8)}</span>
          {d.actor && <span className="muted">by {d.actor}</span>}
          <span className="muted">{data.total > 1 ? `failed ${data.total} times, first ${relTime(data.failures[data.failures.length - 1].completed_at)}` : `failed ${relTime(f.completed_at)}`}</span>
        </div>
        <dl className="kv">
          <dt>Workflow</dt><dd>{f.workflow} <span className="muted">{d.workflow_path}</span></dd>
          <dt>Job and step</dt><dd>{f.job_name} &rsaquo; <b>{f.step || "job"}</b> <span className="muted">({f.conclusion})</span></dd>
          {d.commit_message && <><dt>Commit message</dt><dd>{d.commit_message}</dd></>}
          <dt>Error</dt><dd className="ci-err">{f.error}</dd>
        </dl>
        {d.excerpt && (
          <details className="ci-sec" open>
            <summary>Log around the error</summary>
            <pre className="ci-log" tabIndex={0}>{d.excerpt}</pre>
          </details>
        )}
        <details className="ci-sec" open={(d.changed_files || []).length > 0}>
          <summary>Changed since the last passing run {d.last_success_sha ? `(${d.last_success_sha.slice(0, 8)} → ${(f.sha || "").slice(0, 8)})` : ""}</summary>
          {(d.changed_files || []).length === 0
            ? <div className="muted small" style={{ padding: "6px 0" }}>Not available. Either there is no earlier passing run, or the token lacks the “Contents: read” permission.</div>
            : (
              <ul className="ci-files">
                {d.changed_files.map((x) => <li key={x.file}><code>{x.file}</code> <span className="muted">{x.status}</span> <span className="plus">+{x.additions}</span> <span className="minus">-{x.deletions}</span></li>)}
              </ul>
            )}
          {(d.commits || []).length > 0 && (
            <ul className="ci-files">{d.commits.map((c) => <li key={c.sha}><code>{c.sha}</code> {c.message} <span className="muted">{c.author}</span></li>)}</ul>
          )}
        </details>
        {d.workflow_file && (
          <details className="ci-sec">
            <summary>Workflow file at this commit</summary>
            <pre className="ci-log" tabIndex={0}>{d.workflow_file}</pre>
          </details>
        )}
        {data.failures.length > 1 && (
          <details className="ci-sec">
            <summary>Earlier failures of this job ({data.failures.length - 1} shown)</summary>
            <ul className="ci-files">{data.failures.slice(1).map((x) => (
              <li key={x.id}>{fmtTime(x.completed_at)} · {x.branch} · <code>{(x.sha || "").slice(0, 8)}</code> {safeUrl(x.html_url) && <a href={safeUrl(x.html_url)} target="_blank" rel="noopener noreferrer">job &#8599;</a>}</li>
            ))}</ul>
          </details>
        )}
        <div className="row" style={{ marginTop: 12 }}>
          {link ? (
            <button className="btn primary" disabled={!analyst || busy || link.sync_status !== "ready"} onClick={draft}
              title={!analyst ? "Requires analyst role" : link.sync_status !== "ready" ? `Repository is ${link.sync_status}. Sync it in Code assistant.` : "The code assistant reads the code and proposes an edit for review"}>
              {busy ? "Reading the code..." : "Draft a fix with the code assistant"}
            </button>
          ) : (
            <span className="muted">To get a proposed code fix, link <b>{f.repo}</b> in <a href="#/code">Code assistant</a>.</span>
          )}
          <span className="muted small">LogFix never re-runs jobs or pushes code. Fixes are proposals a person reviews.</span>
        </div>
        {fix && (fix.error ? <div className="alert alert-err" style={{ marginTop: 10 }}>{fix.error}</div> : (
          <div className="ci-fix">
            <Markdown text={fix.answer || ""} />
            {(fix.proposals || []).map((p) => (
              <div key={p.id} style={{ marginTop: 10 }}>
                <div className="row"><b>Proposed change to {p.path}</b><span className="badge">{p.status}</span></div>
                {p.rationale && <div className="muted small">{p.rationale}</div>}
                <Diff diff={p.diff} />
              </div>
            ))}
            {(fix.proposals || []).length > 0
              ? <div className="hint">Review, apply or open a pull request for these in <a href="#/code">Code assistant</a>.</div>
              : <div className="hint">No code change was proposed. Use the explanation above, or ask a follow-up in Code assistant.</div>}
          </div>
        ))}
      </Card>
    </>
  );
}
