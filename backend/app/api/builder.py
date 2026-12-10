"""Agent builder and saved prompts.

Personal agents: anyone signed in can build one for their own use; it works straight away.
Team agents: analysts and admins can build one; an admin must approve it before others can use it.
Changing an approved team agent sends it back for approval. Admins cannot approve their own agent
when another admin exists (four-eyes)."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..agents import custom
from ..agents.framework import AgentContext, run_agent
from ..context import AppContext
from ..db import now_iso
from ..security import role_allows
from .deps import get_ctx, require

router = APIRouter(prefix="/api/builder")
PREVIEW_DAILY_TOKENS = 500_000   # all previews and "Help me write" drafts together, per day (UTC)


def _preview_budget(ctx: AppContext) -> None:
    from datetime import datetime, timezone
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    used = ctx.db.one("SELECT COALESCE(SUM(input_tokens+output_tokens),0) AS n FROM llm_usage WHERE tag='agent_preview' AND ts>=?", (day,))["n"]
    if used >= PREVIEW_DAILY_TOKENS:
        raise HTTPException(429, f"Agent previews have used today's limit of {PREVIEW_DAILY_TOKENS:,} tokens. Save the agent and chat with it, or try again tomorrow.")


class AgentIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    instructions: str = Field(default="", max_length=8000)
    conversation_starter: str = Field(default="", max_length=500)
    starter_prompts: list[str] = Field(default_factory=list, max_length=4)
    model: str = Field(default="", max_length=200)
    effort: str = Field(default="low", pattern="^(minimal|low|medium|high)$")
    tools: list[str] = Field(default_factory=lambda: list(custom.TOOL_NAMES), max_length=20)
    sources: list[int] = Field(default_factory=list, max_length=100)
    scope: str = Field(default="personal", pattern="^(personal|team)$")
    access_role: str = Field(default="viewer", pattern="^(viewer|analyst)$")
    daily_token_cap: int = Field(default=200_000, ge=10_000, le=5_000_000)


def _clean(ctx: AppContext, body: AgentIn) -> dict:
    d = body.model_dump()
    d["name"] = d["name"].strip()
    d["starter_prompts"] = [p.strip()[:200] for p in d["starter_prompts"] if p and p.strip()]
    d["tools"] = [t for t in dict.fromkeys(d["tools"]) if t in custom.TOOL_NAMES]
    if not d["tools"]:
        raise HTTPException(400, "Choose at least one skill (tool) for the agent")
    have = {r["id"] for r in ctx.db.query("SELECT id FROM sources")}
    bad = [s for s in d["sources"] if s not in have]
    if bad:
        raise HTTPException(400, f"Unknown source id(s): {bad}")
    d["sources"] = sorted(set(d["sources"]))
    if d["model"] and d["model"] not in custom.valid_models(ctx):
        raise HTTPException(400, "Choose a model from the list. An admin can change the provider in Administration.")
    return d


def _row_out(ctx: AppContext, a: dict, user: dict) -> dict:
    a = dict(a)
    a["can_edit"] = custom.can_edit(a, user)
    a["can_use"] = custom.can_use(a, user)
    a["can_review"] = user["role"] == "admin" and a["scope"] == "team" and a["status"] == "pending"
    a["tokens_today"] = custom.tokens_today(ctx, a["id"])
    a["chats"] = ctx.db.one("SELECT COUNT(*) AS n FROM chat_sessions WHERE agent_id=?", (a["id"],))["n"]
    return a


def _get(ctx: AppContext, aid: int, user: dict) -> dict:
    a = custom.get_agent(ctx, aid)
    visible = a and (a["owner_id"] == user["id"] or user["role"] == "admin"
                     or (a["scope"] == "team" and a["status"] == "approved" and role_allows(user["role"], a["access_role"])))
    if not visible:
        raise HTTPException(404, "Agent not found")
    return a


@router.get("/options")
def options(user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return {
        "tools": custom.TOOL_CATALOG,
        "sources": ctx.db.query("SELECT id,name,cloud,enabled FROM sources ORDER BY id"),
        "models": custom.model_options(ctx),
        "efforts": [{"value": k, "steps": v[0], "label": {"minimal": "Minimal", "low": "Low", "medium": "Medium", "high": "High"}[k]}
                    for k, v in custom.EFFORT.items()],
        "can_team": role_allows(user["role"], "analyst"),
        "provider": ctx.llm.config().get("provider"),
    }


@router.get("/agents")
def list_agents(view: str = "available", user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    """available: what you can chat with; mine: what you built; review: team agents waiting for approval (admins); all: admins."""
    rows = [custom.as_dict(r) for r in ctx.db.query("SELECT * FROM custom_agents ORDER BY updated_at DESC, id DESC")]
    if view == "mine":
        rows = [a for a in rows if a["owner_id"] == user["id"]]
    elif view == "review":
        if user["role"] != "admin":
            raise HTTPException(403, "Requires admin role")
        rows = [a for a in rows if a["scope"] == "team" and a["status"] == "pending"]
    elif view == "all":
        if user["role"] != "admin":
            raise HTTPException(403, "Requires admin role")
    else:
        rows = [a for a in rows if custom.can_use(a, user)]
    return [_row_out(ctx, a, user) for a in rows]


@router.get("/agents/{aid}")
def get_agent(aid: int, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return _row_out(ctx, _get(ctx, aid, user), user)


@router.post("/agents", status_code=201)
def create_agent(body: AgentIn, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    if body.scope == "team" and not role_allows(user["role"], "analyst"):
        raise HTTPException(403, "Team agents need the analyst role. You can build a personal agent.")
    d = _clean(ctx, body)
    now = now_iso()
    status = "active" if d["scope"] == "personal" else "draft"
    aid = ctx.db.execute(
        "INSERT INTO custom_agents(name,description,instructions,conversation_starter,starter_prompts,model,effort,tools,sources,scope,"
        "status,access_role,daily_token_cap,owner_id,owner_name,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (d["name"], d["description"], d["instructions"], d["conversation_starter"], json.dumps(d["starter_prompts"]), d["model"],
         d["effort"], json.dumps(d["tools"]), json.dumps(d["sources"]), d["scope"], status, d["access_role"], d["daily_token_cap"],
         user["id"], user["username"], now, now))
    ctx.db.audit(user["username"], "agent.create", d["name"], {"id": aid, "scope": d["scope"]})
    return _row_out(ctx, custom.get_agent(ctx, aid), user)


@router.put("/agents/{aid}")
def update_agent(aid: int, body: AgentIn, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    a = _get(ctx, aid, user)
    if not custom.can_edit(a, user):
        raise HTTPException(403, "Only the owner or an admin can change this agent")
    if body.scope == "team" and not role_allows(user["role"], "analyst"):
        raise HTTPException(403, "Team agents need the analyst role")
    d = _clean(ctx, body)
    # A personal agent stays usable. Any change to a team agent needs a fresh approval before others can use it.
    if d["scope"] == "personal":
        status = "active"
    else:
        status = "pending" if a["scope"] == "team" and a["status"] in ("approved", "pending") else "draft"
    ctx.db.execute(
        "UPDATE custom_agents SET name=?,description=?,instructions=?,conversation_starter=?,starter_prompts=?,model=?,effort=?,tools=?,"
        "sources=?,scope=?,status=?,access_role=?,daily_token_cap=?,updated_at=?,submitted_at=CASE WHEN ?='pending' THEN ? ELSE submitted_at END "
        "WHERE id=?",
        (d["name"], d["description"], d["instructions"], d["conversation_starter"], json.dumps(d["starter_prompts"]), d["model"],
         d["effort"], json.dumps(d["tools"]), json.dumps(d["sources"]), d["scope"], status, d["access_role"], d["daily_token_cap"],
         now_iso(), status, now_iso(), aid))
    ctx.db.audit(user["username"], "agent.update", d["name"], {"id": aid, "status": status})
    return _row_out(ctx, custom.get_agent(ctx, aid), user)


@router.post("/agents/{aid}/submit")
def submit(aid: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    a = _get(ctx, aid, user)
    if not custom.can_edit(a, user) or a["scope"] != "team":
        raise HTTPException(400, "Only team agents are submitted for approval")
    if a["status"] not in ("draft", "rejected"):
        raise HTTPException(400, f"The agent is already {a['status']}")
    ctx.db.execute("UPDATE custom_agents SET status='pending', submitted_at=?, review_note=NULL WHERE id=?", (now_iso(), aid))
    ctx.db.audit(user["username"], "agent.submit", a["name"], {"id": aid})
    return _row_out(ctx, custom.get_agent(ctx, aid), user)


class ReviewIn(BaseModel):
    note: str = Field(default="", max_length=500)


def _review(ctx: AppContext, aid: int, admin: dict, approve: bool, note: str) -> dict:
    a = custom.get_agent(ctx, aid)
    if not a:
        raise HTTPException(404, "Agent not found")
    if a["scope"] != "team" or a["status"] != "pending":
        raise HTTPException(400, "Only team agents waiting for approval can be reviewed")
    if approve and a["owner_id"] == admin["id"]:
        others = ctx.db.one("SELECT COUNT(*) AS n FROM users WHERE role='admin' AND disabled=0 AND id!=?", (admin["id"],))["n"]
        if others:
            raise HTTPException(403, "Another admin must approve an agent you built")
    if not approve and not note.strip():
        raise HTTPException(400, "Say why it is rejected, so the owner can fix it")
    status = "approved" if approve else "rejected"
    ctx.db.execute("UPDATE custom_agents SET status=?, review_note=?, reviewed_by=?, reviewed_at=? WHERE id=?",
                   (status, note.strip() or None, admin["username"], now_iso(), aid))
    ctx.db.audit(admin["username"], f"agent.{status}", a["name"], {"id": aid, "note": note[:200]})
    return _row_out(ctx, custom.get_agent(ctx, aid), admin)


@router.post("/agents/{aid}/approve")
def approve(aid: int, body: ReviewIn | None = None, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    return _review(ctx, aid, admin, True, body.note if body else "")


@router.post("/agents/{aid}/reject")
def reject(aid: int, body: ReviewIn, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    return _review(ctx, aid, admin, False, body.note)


@router.delete("/agents/{aid}")
def delete_agent(aid: int, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    a = _get(ctx, aid, user)
    if not custom.can_edit(a, user):
        raise HTTPException(403, "Only the owner or an admin can delete this agent")
    ctx.db.execute("DELETE FROM custom_agents WHERE id=?", (aid,))
    ctx.db.audit(user["username"], "agent.delete", a["name"], {"id": aid})
    return {"ok": True}


class HelpIn(BaseModel):
    name: str = Field(default="", max_length=80)
    description: str = Field(default="", max_length=300)
    goal: str = Field(default="", max_length=1000)
    tools: list[str] = Field(default_factory=list, max_length=20)


@router.post("/help-write")
def help_write(body: HelpIn, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    """Draft instructions. With no AI model configured, a plain template is returned."""
    tools = [t for t in body.tools if t in custom.TOOL_NAMES] or list(custom.TOOL_NAMES)
    llm = ctx.llm.for_feature("agent_preview")
    if llm.is_real:
        _preview_budget(ctx)
        labels = ", ".join(t["label"] for t in custom.TOOL_CATALOG if t["name"] in tools)
        prompt = (f"Agent name: {body.name or 'unnamed'}\nWhat it is for: {body.description or '-'}\n"
                  f"What the person wants it to do: {body.goal or '-'}\nTools it may use: {labels}")
        try:
            with ctx.investigation_slots:
                r = llm.complete(custom.HELP_SYSTEM, [{"role": "user", "content": prompt}], None, max_tokens=700)
            text = (r.text or "").strip()
            if text:
                return {"instructions": text[:8000], "source": "ai"}
        except Exception:  # noqa: BLE001  fall back to the template
            pass
    return {"instructions": custom.template_instructions(body.name, body.description, body.goal, tools), "source": "template"}


class PreviewMsg(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(min_length=1, max_length=4000)


class PreviewIn(BaseModel):
    agent: AgentIn
    messages: list[PreviewMsg] = Field(min_length=1, max_length=12)


@router.post("/preview")
def preview(body: PreviewIn, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    """Try an agent before saving it. Runs exactly like the saved agent would (same rules, tools and limits)."""
    d = _clean(ctx, body.agent)
    if body.messages[-1].role != "user":
        raise HTTPException(400, "The last message must be from the user")
    _preview_budget(ctx)
    agent = {**d, "id": None}
    llm = custom.provider_for(ctx, agent, "agent_preview")
    steps, tokens = custom.limits(agent, None)
    with ctx.investigation_slots:
        res = run_agent(llm, custom.build_system(agent), [m.model_dump() for m in body.messages], custom.agent_tools(agent),
                        AgentContext(app=ctx, user=user["username"], extra={"allowed_sources": custom.allowed_sources(agent)}),
                        max_steps=steps, max_tokens=tokens)
    answer = res.text if not res.error else f"I could not get an answer from the model: {res.error}"
    return {"answer": answer, "trace": res.trace, "error": res.error, "usage": res.usage, "provider": llm.describe()}


# ---------------- saved prompts ----------------
class PromptIn(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=4000)
    shared: bool = False


@router.get("/prompts")
def prompts(user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    rows = ctx.db.query("SELECT * FROM saved_prompts WHERE owner_id=? OR shared=1 ORDER BY uses DESC, id DESC LIMIT 200", (user["id"],))
    for r in rows:
        r["mine"] = r["owner_id"] == user["id"]
        r["shared"] = bool(r["shared"])
    return rows


@router.post("/prompts", status_code=201)
def add_prompt(body: PromptIn, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    if body.shared and not role_allows(user["role"], "analyst"):
        raise HTTPException(403, "Sharing prompts with everyone needs the analyst role")
    pid = ctx.db.execute("INSERT INTO saved_prompts(title,text,owner_id,owner_name,shared,created_at) VALUES(?,?,?,?,?,?)",
                         (body.title.strip(), body.text.strip(), user["id"], user["username"], int(body.shared), now_iso()))
    return {"id": pid}


def _own_prompt(ctx: AppContext, pid: int, user: dict) -> dict:
    p = ctx.db.one("SELECT * FROM saved_prompts WHERE id=?", (pid,))
    if not p or (p["owner_id"] != user["id"] and user["role"] != "admin"):
        raise HTTPException(404, "Prompt not found")
    return p


@router.put("/prompts/{pid}")
def edit_prompt(pid: int, body: PromptIn, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    _own_prompt(ctx, pid, user)
    if body.shared and not role_allows(user["role"], "analyst"):
        raise HTTPException(403, "Sharing prompts with everyone needs the analyst role")
    ctx.db.execute("UPDATE saved_prompts SET title=?, text=?, shared=? WHERE id=?", (body.title.strip(), body.text.strip(), int(body.shared), pid))
    return {"ok": True}


@router.post("/prompts/{pid}/used")
def used_prompt(pid: int, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    ctx.db.execute("UPDATE saved_prompts SET uses=uses+1 WHERE id=? AND (owner_id=? OR shared=1)", (pid, user["id"]))
    return {"ok": True}


@router.delete("/prompts/{pid}")
def del_prompt(pid: int, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    _own_prompt(ctx, pid, user)
    ctx.db.execute("DELETE FROM saved_prompts WHERE id=?", (pid,))
    return {"ok": True}
