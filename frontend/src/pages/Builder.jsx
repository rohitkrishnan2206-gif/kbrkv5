import { useEffect, useRef, useState } from "react";
import { api } from "../api.js";
import { Markdown } from "../md.jsx";
import { can, Card, CloudBadge, Empty, ErrorBox, Field, fmtTime, handoff, nav, Spinner, Trace, useLoad } from "../ui.jsx";

const STATUS = {
  active: ["ok", "Personal, ready"], draft: ["", "Draft (not submitted)"], pending: ["warn", "Waiting for approval"],
  approved: ["ok", "Approved"], rejected: ["bad", "Rejected"],
};
const EFFORT_HINT = {
  minimal: "Up to 2 tool calls. Fastest and cheapest; fine for simple look-ups.",
  low: "Up to 4 tool calls. Good default for most agents.",
  medium: "Up to 6 tool calls. For questions that need a few checks.",
  high: "Up to 8 tool calls. Slowest and most expensive; for real investigations.",
};
const blank = (scope) => ({
  id: null, scope, name: "", description: "", instructions: "", conversation_starter: "", starter_prompts: [],
  model: "", effort: "low", tools: null, sources: [], access_role: "viewer", daily_token_cap: 200000,
});

export function chatWith(agent) {
  handoff.chatAgent = agent;
  nav("chat");
}

export default function Builder({ user }) {
  const admin = can(user, "admin");
  const [view, setView] = useState("available");
  const [edit, setEdit] = useState(null);          // agent being created / edited
  const [creating, setCreating] = useState(false);
  const [msg, setMsg] = useState(null);
  const list = useLoad(() => api(`/api/builder/agents?view=${view}`), [view]);
  const review = useLoad(() => (admin ? api("/api/builder/agents?view=review") : Promise.resolve([])));
  const opts = useLoad(() => api("/api/builder/options"));

  const refresh = () => { list.reload(true); review.reload(true); };
  async function act(fn, ok) {
    setMsg(null);
    try { await fn(); setMsg({ ok }); refresh(); } catch (e) { setMsg({ error: e.message }); }
  }
  const approve = (a) => act(() => api(`/api/builder/agents/${a.id}/approve`, { method: "POST", body: {} }), `Approved "${a.name}". Everyone with access can use it now.`);
  const reject = (a) => { const note = window.prompt(`Why is "${a.name}" rejected? The owner sees this.`); if (note && note.trim()) act(() => api(`/api/builder/agents/${a.id}/reject`, { method: "POST", body: { note } }), `Rejected "${a.name}".`); };
  const submit = (a) => act(() => api(`/api/builder/agents/${a.id}/submit`, { method: "POST" }), `Sent "${a.name}" for approval.`);
  const del = (a) => { if (window.confirm(`Delete the agent "${a.name}"? Chats that use it stop working.`)) act(() => api(`/api/builder/agents/${a.id}`, { method: "DELETE" }), `Deleted "${a.name}".`); };

  if (edit) return <Editor init={edit} user={user} opts={opts.data} onClose={(m) => { setEdit(null); if (m) setMsg({ ok: m }); refresh(); }} />;

  const tabs = [["available", "Available to me"], ["mine", "Built by me"], ...(admin ? [["review", `Waiting for approval${review.data?.length ? ` (${review.data.length})` : ""}`], ["all", "All agents"]] : [])];
  return (
    <>
      <div className="page-h">
        <h1>Agent builder</h1><span className="sub">build assistants for your own work or for the whole team</span>
        <button className="btn primary right" onClick={() => setCreating(true)}>+ Create agent</button>
      </div>
      {msg && <div className={`alert ${msg.error ? "alert-err" : "alert-ok"}`} role="status">{msg.error || msg.ok}</div>}
      <div className="tabs" role="tablist">{tabs.map(([k, l]) => <button key={k} role="tab" className="tab" aria-selected={view === k} onClick={() => setView(k)}>{l}</button>)}</div>
      <ErrorBox error={list.error} onRetry={list.reload} />
      {list.loading && !list.data ? <Spinner /> : (list.data || []).length === 0 ? (
        <Empty>{view === "review" ? "Nothing is waiting for approval." : view === "mine" ? "You have not built an agent yet. Click “Create agent”." : "No agents yet. Build one with “Create agent”, or ask an analyst to share a team agent."}</Empty>
      ) : (
        <div className="stack">{list.data.map((a) => {
          const [cls, label] = STATUS[a.status] || ["", a.status];
          return (
            <Card key={a.id} className="ab-card">
              <div className="ab-row">
                <div className="ab-main">
                  <div className="row">
                    {a.status === "pending" && <span className="ab-dot" aria-hidden="true" />}
                    <h3 style={{ margin: 0 }}>{a.name}</h3>
                    <span className="badge">{a.scope === "team" ? "Team" : "Personal"}</span>
                  </div>
                  <div className="ab-desc">{a.description || <span className="muted">No description</span>}</div>
                  <div className="ab-meta">
                    <span className={`badge ${cls}`}>{label}</span>
                    <span>{fmtTime(a.updated_at)}</span>
                    <span>{a.owner_name}</span>
                    <span>{a.tools.length} skill{a.tools.length === 1 ? "" : "s"}{a.sources.length ? `, ${a.sources.length} source(s)` : ", all sources"}</span>
                    <span>{a.chats} chat{a.chats === 1 ? "" : "s"}</span>
                    {a.reviewed_by && <span>reviewed by {a.reviewed_by}</span>}
                  </div>
                  {a.status === "rejected" && a.review_note && <div className="alert alert-err ab-note">Reviewer: {a.review_note}</div>}
                </div>
                <div className="ab-acts">
                  {a.can_use && <button className="btn sm primary" onClick={() => chatWith(a)}>Chat</button>}
                  <button className="btn sm" onClick={() => setEdit(a)}>{a.can_edit ? "Edit" : "View"}</button>
                  {a.can_edit && a.scope === "team" && ["draft", "rejected"].includes(a.status) && <button className="btn sm" onClick={() => submit(a)}>Submit</button>}
                  {a.can_review && <><button className="btn sm ok" onClick={() => approve(a)}>&#10003; Approve</button><button className="btn sm danger" onClick={() => reject(a)}>Reject</button></>}
                  {a.can_edit && <button className="btn sm danger" onClick={() => del(a)}>Delete</button>}
                </div>
              </div>
            </Card>
          );
        })}</div>
      )}
      {creating && <CreateDialog canTeam={opts.data?.can_team} onCancel={() => setCreating(false)} onNext={(scope) => { setCreating(false); setEdit(blank(scope)); }} />}
    </>
  );
}

function CreateDialog({ canTeam, onCancel, onNext }) {
  const [scope, setScope] = useState("personal");
  const first = useRef(null);
  useEffect(() => { first.current?.focus(); }, []);
  return (
    <div className="modal-back" role="dialog" aria-modal="true" aria-label="Create an agent" onKeyDown={(e) => e.key === "Escape" && onCancel()}>
      <form className="modal" onSubmit={(e) => { e.preventDefault(); onNext(scope); }}>
        <h2>Agent builder</h2>
        <label className={`ab-choice ${scope === "personal" ? "on" : ""}`}>
          <input ref={first} type="radio" name="scope" checked={scope === "personal"} onChange={() => setScope("personal")} />
          <span><b>Create my own agent</b><span className="muted small">Only you can use it. It works as soon as you save it.</span></span>
        </label>
        <label className={`ab-choice ${scope === "team" ? "on" : ""} ${canTeam ? "" : "disabled"}`}>
          <input type="radio" name="scope" checked={scope === "team"} disabled={!canTeam} onChange={() => setScope("team")} />
          <span><b>Create a team agent</b><span className="muted small">{canTeam ? "Everyone with access can use it. An admin must approve it first." : "Needs the analyst role."}</span></span>
        </label>
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={onCancel}>Cancel</button>
          <button className="btn primary">Next</button>
        </div>
      </form>
    </div>
  );
}

function Editor({ init, user, opts, onClose }) {
  const editing = !!init.id;
  const readOnly = editing && !init.can_edit;
  const [f, setF] = useState(() => ({ ...init, tools: init.tools || (opts?.tools || []).map((t) => t.name), starter_prompts: [...(init.starter_prompts || [])] }));
  const [tab, setTab] = useState("details");
  const [skills, setSkills] = useState(false);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [helping, setHelping] = useState(false);
  const set = (k, v) => setF((x) => ({ ...x, [k]: v }));
  useEffect(() => { if (!f.tools.length && opts?.tools && !editing) set("tools", opts.tools.map((t) => t.name)); }, [opts]); // eslint-disable-line react-hooks/exhaustive-deps

  const body = () => ({
    name: f.name, description: f.description, instructions: f.instructions, conversation_starter: f.conversation_starter,
    starter_prompts: f.starter_prompts.filter((p) => p.trim()), model: f.model, effort: f.effort, tools: f.tools, sources: f.sources,
    scope: f.scope, access_role: f.access_role, daily_token_cap: Number(f.daily_token_cap) || 200000,
  });
  async function save(andSubmit) {
    setErr("");
    if (!f.name.trim()) { setErr("Give the agent a name."); setTab("details"); return; }
    if (!f.tools.length) { setErr("Choose at least one skill."); setSkills(true); return; }
    setBusy(true);
    try {
      const a = editing ? await api(`/api/builder/agents/${f.id}`, { method: "PUT", body: body() }) : await api("/api/builder/agents", { method: "POST", body: body() });
      if (andSubmit && a.status !== "pending") await api(`/api/builder/agents/${a.id}/submit`, { method: "POST" });
      onClose(f.scope === "personal" ? `Saved "${a.name}". You can chat with it now.`
        : andSubmit || a.status === "pending" ? `Saved "${a.name}" and sent it for approval. An admin will review it.` : `Saved "${a.name}" as a draft. Submit it when it is ready.`);
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  }
  async function helpWrite() {
    if (f.instructions.trim() && !window.confirm("Replace the current instructions with a new draft?")) return;
    setHelping(true); setErr("");
    try { const r = await api("/api/builder/help-write", { method: "POST", body: { name: f.name, description: f.description, goal: f.description, tools: f.tools } }); set("instructions", r.instructions); }
    catch (e) { setErr(e.message); } finally { setHelping(false); }
  }

  const toolLabel = Object.fromEntries((opts?.tools || []).map((t) => [t.name, t.label]));
  const srcName = Object.fromEntries((opts?.sources || []).map((s) => [s.id, s.name]));
  const team = f.scope === "team";
  const approvedTeam = editing && team && init.status === "approved";

  return (
    <>
      <div className="page-h">
        <a href="#/builder" onClick={(e) => { e.preventDefault(); onClose(); }}>Agent builder</a><span className="muted">/</span>
        <h1 style={{ margin: 0 }}>{readOnly ? f.name : editing ? `Edit ${init.name}` : team ? "Create team agent" : "Create agent"}</h1>
        <span className="right row">
          <button className="btn" onClick={() => onClose()}>{readOnly ? "Back" : "Cancel"}</button>
          {!readOnly && <button className="btn" disabled={busy} onClick={() => save(false)}>{busy ? "Saving..." : "Save"}</button>}
          {!readOnly && team && <button className="btn primary" disabled={busy} onClick={() => save(true)}>Submit for approval</button>}
          {!readOnly && !team && <button className="btn primary" disabled={busy} onClick={() => save(false)}>Save and use</button>}
        </span>
      </div>
      {approvedTeam && !readOnly && <div className="alert alert-warn">This team agent is approved. Saving changes sends it back for approval, and others cannot use it until an admin approves again.</div>}
      {err && <div className="alert alert-err" role="alert">{err}</div>}
      <div className="tabs" role="tablist">
        <button role="tab" className="tab" aria-selected={tab === "details"} onClick={() => setTab("details")}>Agent details</button>
        <button role="tab" className="tab" aria-selected={tab === "access"} onClick={() => setTab("access")}>Agent access</button>
      </div>
      <div className="ab-edit">
        <fieldset className="ab-form" disabled={readOnly}>
          {tab === "details" ? (
            <>
              <Card title="Agent information">
                <div className="stack">
                  <Field label="Name *"><input value={f.name} maxLength={80} onChange={(e) => set("name", e.target.value)} placeholder="Payments on-call helper" /></Field>
                  <Field label="Description" hint="Shown to people choosing an agent."><input value={f.description} maxLength={300} onChange={(e) => set("description", e.target.value)} placeholder="Explains payment incidents and what to check first" /></Field>
                  <div className="field">
                    <span className="field-l row">Instructions * <button type="button" className="btn sm ab-help" disabled={helping} onClick={helpWrite}>{helping ? "Writing..." : "✨ Help me write"}</button></span>
                    <textarea rows={9} maxLength={8000} value={f.instructions} onChange={(e) => set("instructions", e.target.value)} aria-label="Instructions"
                      placeholder="What does this agent do? Who is it for? How should it work and answer? What should it avoid?" />
                    <span className="hint">LogFix's safety rules always come first: the agent stays read-only and treats logs as data, whatever these instructions say.</span>
                  </div>
                  <Field label="Conversation starter" hint="The first message people see when they open a chat with this agent."><textarea rows={2} maxLength={500} value={f.conversation_starter} onChange={(e) => set("conversation_starter", e.target.value)} placeholder="Hi! Tell me the service or incident and I will look at the logs." /></Field>
                  <div className="field">
                    <span className="field-l">Starter prompts <span className="muted small">(up to 4, shown as buttons)</span></span>
                    {f.starter_prompts.map((p, i) => (
                      <div className="row" key={i}>
                        <input style={{ flex: 1 }} value={p} maxLength={200} aria-label={`Starter prompt ${i + 1}`} onChange={(e) => set("starter_prompts", f.starter_prompts.map((x, j) => (j === i ? e.target.value : x)))} />
                        <button type="button" className="btn sm" aria-label="Remove starter prompt" onClick={() => set("starter_prompts", f.starter_prompts.filter((_, j) => j !== i))}>&times;</button>
                      </div>
                    ))}
                    {f.starter_prompts.length < 4 && <button type="button" className="btn sm" style={{ alignSelf: "flex-start" }} onClick={() => set("starter_prompts", [...f.starter_prompts, ""])}>+ Add prompt</button>}
                  </div>
                </div>
              </Card>
              <Card title="Model" className="mt">
                <div className="stack">
                  <Field label="Model" hint={opts?.provider === "mock" ? "No AI model is set up yet (heuristic mode). An admin can set one in Administration." : "Models from the provider your admin set up. Bigger models cost more."}>
                    <select value={f.model} onChange={(e) => set("model", e.target.value)}>{(opts?.models || [{ value: "", label: "Default" }]).map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}</select>
                  </Field>
                  <div className="field" role="radiogroup" aria-label="Reasoning effort">
                    <span className="field-l">Reasoning effort *</span>
                    <div className="row">{(opts?.efforts || []).map((e) => (
                      <label key={e.value} className="check"><input type="radio" name="effort" checked={f.effort === e.value} onChange={() => set("effort", e.value)} /> {e.label}</label>
                    ))}</div>
                    <span className="hint">{EFFORT_HINT[f.effort]}</span>
                  </div>
                  <Field label="Daily token limit" hint="The agent stops for the day when it reaches this. Protects against surprise costs.">
                    <select value={f.daily_token_cap} onChange={(e) => set("daily_token_cap", Number(e.target.value))}>
                      {[50000, 100000, 200000, 500000, 1000000, 2000000].map((n) => <option key={n} value={n}>{n.toLocaleString()} tokens</option>)}
                    </select>
                  </Field>
                </div>
              </Card>
              <Card title="Skills" className="mt" actions={<button type="button" className="btn sm" onClick={() => setSkills(true)}>+ Add skills</button>}>
                <div className="muted small" style={{ marginBottom: 8 }}>The tools and data sources this agent may use. All of them only read.</div>
                <div className="ab-chips">
                  {f.tools.map((t) => <span key={t} className="chip">{toolLabel[t] || t}</span>)}
                  <span className="chip">{f.sources.length ? `Sources: ${f.sources.map((s) => srcName[s] || `#${s}`).join(", ")}` : "Sources: all"}</span>
                </div>
              </Card>
            </>
          ) : (
            <Card title="Who can use this agent">
              {team ? (
                <div className="stack">
                  <label className="check"><input type="radio" name="access" checked={f.access_role === "viewer"} onChange={() => set("access_role", "viewer")} /> Everyone signed in to LogFix (viewers, analysts and admins)</label>
                  <label className="check"><input type="radio" name="access" checked={f.access_role === "analyst"} onChange={() => set("access_role", "analyst")} /> Analysts and admins only</label>
                  <div className="hint">An admin must approve a team agent before anyone else can use it. Any later change needs approval again.</div>
                </div>
              ) : (
                <div className="stack">
                  <div>Only you ({init.owner_name || user.username}) can use this agent.</div>
                  {can(user, "analyst") && <button type="button" className="btn sm" style={{ alignSelf: "flex-start" }} onClick={() => set("scope", "team")}>Make it a team agent</button>}
                </div>
              )}
              {editing && <dl className="kv" style={{ marginTop: 14 }}>
                <dt>Owner</dt><dd>{init.owner_name}</dd><dt>Status</dt><dd>{(STATUS[init.status] || [])[1]}</dd>
                {init.reviewed_by && <><dt>Reviewed</dt><dd>{init.reviewed_by}, {fmtTime(init.reviewed_at)}</dd></>}
                <dt>Used today</dt><dd>{(init.tokens_today || 0).toLocaleString()} of {Number(init.daily_token_cap).toLocaleString()} tokens</dd>
              </dl>}
            </Card>
          )}
        </fieldset>
        <Preview agent={body()} conversationStarter={f.conversation_starter} starters={f.starter_prompts.filter((p) => p.trim())} />
      </div>
      {skills && <SkillsDialog opts={opts} tools={f.tools} sources={f.sources} readOnly={readOnly}
        onCancel={() => setSkills(false)} onApply={(t, s) => { set("tools", t); set("sources", s); setSkills(false); }} />}
    </>
  );
}

function SkillsDialog({ opts, tools, sources, readOnly, onCancel, onApply }) {
  const [tab, setTab] = useState("tools");
  const [t, setT] = useState(tools);
  const [s, setS] = useState(sources);
  const [q, setQ] = useState("");
  const match = (x) => !q || x.toLowerCase().includes(q.toLowerCase());
  const toggle = (list, setList, v) => setList(list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);
  return (
    <div className="modal-back" role="dialog" aria-modal="true" aria-label="Skills" onKeyDown={(e) => e.key === "Escape" && onCancel()}>
      <div className="modal ab-skills">
        <div className="row"><h2>Skills</h2><button className="btn sm right" aria-label="Close" onClick={onCancel}>&times;</button></div>
        <div className="muted small">Add tools and data sources to this agent. Every tool only reads.</div>
        <div className="tabs" role="tablist">
          <button role="tab" className="tab" aria-selected={tab === "tools"} onClick={() => setTab("tools")}>Tools</button>
          <button role="tab" className="tab" aria-selected={tab === "data"} onClick={() => setTab("data")}>Data sources</button>
        </div>
        <input type="search" placeholder="Search" aria-label="Search skills" value={q} onChange={(e) => setQ(e.target.value)} />
        <div className="ab-skill-list">
          {tab === "tools" ? (opts?.tools || []).filter((x) => match(x.label + x.desc)).map((x) => (
            <label key={x.name} className="ab-skill">
              <span><b>{x.label}</b> <span className="badge">{x.group}</span><span className="muted small">{x.desc}</span></span>
              <input type="checkbox" role="switch" className="switch" disabled={readOnly} checked={t.includes(x.name)} onChange={() => toggle(t, setT, x.name)} />
            </label>
          )) : (
            <>
              <label className="ab-skill">
                <span><b>All sources</b><span className="muted small">The agent can read every connected source, including ones added later.</span></span>
                <input type="checkbox" role="switch" className="switch" disabled={readOnly} checked={s.length === 0} onChange={() => setS([])} />
              </label>
              {(opts?.sources || []).filter((x) => x.cloud !== "grafana" && match(x.name)).map((x) => (
                <label key={x.id} className="ab-skill">
                  <span><b>{x.name}</b> <CloudBadge cloud={x.cloud} />{!x.enabled && <span className="badge warn">disabled</span>}<span className="muted small">Only this source's logs, incidents and CI failures.</span></span>
                  <input type="checkbox" role="switch" className="switch" disabled={readOnly} checked={s.includes(x.id)} onChange={() => toggle(s, setS, x.id)} />
                </label>
              ))}
              <div className="hint">The knowledge base (runbooks) is a tool: switch on “Knowledge base” under Tools.</div>
            </>
          )}
        </div>
        <div className="row">
          <span className="muted small">{t.length} tool{t.length === 1 ? "" : "s"}, {s.length ? `${s.length} source(s)` : "all sources"}</span>
          <span className="right row"><button className="btn" onClick={onCancel}>Cancel</button>
            {!readOnly && <button className="btn primary" disabled={!t.length} onClick={() => onApply(t, s)}>Apply selection</button>}</span>
        </div>
      </div>
    </div>
  );
}

function Preview({ agent, conversationStarter, starters }) {
  const [msgs, setMsgs] = useState([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  async function send(q) {
    const t = (q ?? text).trim();
    if (!t || busy) return;
    const next = [...msgs, { role: "user", content: t }];
    setMsgs(next); setText(""); setBusy(true); setErr("");
    try {
      const r = await api("/api/builder/preview", { method: "POST", body: { agent: { ...agent, name: agent.name || "Preview" }, messages: next.slice(-12).map(({ role, content }) => ({ role, content })) } });
      setMsgs([...next, { role: "assistant", content: r.answer, trace: r.trace }]);
    } catch (e) { setErr(e.message); setMsgs(msgs); setText(t); } finally { setBusy(false); }
  }
  return (
    <aside className="ab-preview card" aria-label="Preview agent">
      <div className="row"><h2 style={{ margin: 0 }}>Preview agent</h2>{msgs.length > 0 && <button className="btn sm right" onClick={() => setMsgs([])}>Reset</button>}</div>
      <div className="muted small">Try it before saving. It runs with the same rules, skills and limits as the saved agent (and uses tokens).</div>
      <div className="ab-pv-scroll">
        {conversationStarter && <div className="ab-bubble ai">{conversationStarter}</div>}
        {msgs.length === 0 && starters.length > 0 && <div className="kc-chips" style={{ justifyContent: "flex-start" }}>{starters.map((p) => <button key={p} className="kc-chip" onClick={() => send(p)}>{p}</button>)}</div>}
        {msgs.length === 0 && !conversationStarter && starters.length === 0 && <div className="muted small" style={{ padding: 12 }}>Ask something your users would ask.</div>}
        {msgs.map((m, i) => (
          <div key={i} className={`ab-bubble ${m.role === "user" ? "me" : "ai"}`}>
            {m.role === "user" ? m.content : <><Markdown text={m.content} /><Trace trace={m.trace} label="How it got this" /></>}
          </div>
        ))}
        {busy && <div className="ab-bubble ai muted">Thinking...</div>}
      </div>
      {err && <div className="alert alert-err">{err}</div>}
      <form className="row" onSubmit={(e) => { e.preventDefault(); send(); }}>
        <input style={{ flex: 1 }} value={text} onChange={(e) => setText(e.target.value)} placeholder="Message the agent" aria-label="Preview message" maxLength={4000} />
        <button className="btn primary" disabled={busy || !text.trim()}>Send</button>
      </form>
    </aside>
  );
}
