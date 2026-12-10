"""GitHub Actions: failed workflow jobs become log records (read-only).

One record per failed job: "CI failed: <workflow> > <job> > <step>: <key error line>". The full context
(log excerpt, files changed since the last passing run, the workflow file) travels in record.raw["_ci"]
and the collector stores it in the ci_failures table for the agents and the incident page.

Needs a token with the "Actions: read" repository permission (fine-grained) or the "repo" scope
(classic, private repos). "Contents: read" is optional: without it the changed files and the workflow
file are skipped. Nothing is ever written to GitHub from here.
"""
from __future__ import annotations

import base64
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import httpx

from .base import Connector, ConnectorError, LogRecord, http_error, with_retries

_transport: httpx.BaseTransport | None = None      # tests inject an httpx.MockTransport here
_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
LOOKBACK = timedelta(hours=6)                       # long runs finish well after they were created
MAX_LOG_BYTES = 12 * 1024 * 1024
FAILED = {"failure", "timed_out", "startup_failure"}

# ---------------- log parsing ----------------
_TS = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ?")
_GENERIC = re.compile(r"process completed with exit code \d+|the operation was canceled|^error: process completed|"
                      r"^\s*error\s*$|^##\[error\]\s*$", re.I)
_STRONG = re.compile(
    r"(^E\s{2,}\S|^FAILED\s|^\s*--- FAIL:|^\s*Error:|^\s*error(\[\w+\])?:|error TS\d+|npm ERR!|^\s*fatal:|^Traceback|"
    r"^\s*[\w.]*(Error|Exception):|\[ERROR\]|BUILD FAILURE|AssertionError|assert(ion)? failed|No matching distribution|"
    r"Cannot find module|ModuleNotFoundError|ERESOLVE|undefined reference|cannot find symbol|SyntaxError|"
    r"Resource not accessible by integration|Bad credentials|No space left on device|exceeded the maximum execution time)", re.I)
_WEAK = re.compile(r"\b(error|failed|failure|exception|fatal|denied|not found|timed out|could not|cannot)\b", re.I)


def clean_lines(text: str) -> list[str]:
    out = []
    for line in (text or "").splitlines():
        line = _TS.sub("", line).rstrip()
        if line.startswith("::add-mask::") or line.startswith("##[debug]"):
            continue
        out.append(line)
    return out


def extract_error(text: str) -> tuple[str, str]:
    """(key error line, excerpt). Looks inside the failing step: from the last step header before the
    first ##[error] marker. The first specific error wins (compilers and test runners print the cause
    first); generic 'exit code 1' lines are used only when nothing better exists."""
    lines = clean_lines(text)
    if not lines:
        return "job failed (the log is empty or was not available)", ""
    errs = [i for i, ln in enumerate(lines) if ln.startswith("##[error]")]
    stop = errs[0] if errs else len(lines)
    start = 0
    for i in range(stop - 1, -1, -1):
        if lines[i].startswith("##[group]Run ") or lines[i].startswith("##[group]"):
            start = i
            break
    key, anchor = None, None
    for i in errs:
        t = lines[i][len("##[error]"):].strip()
        if t and not _GENERIC.search(t):
            key, anchor = t, i
            break
    if key is None:
        for i in range(start, stop):
            ln = lines[i].strip()
            if ln and not ln.startswith("##[") and _STRONG.search(ln) and not _GENERIC.search(ln):
                key, anchor = ln, i
                break
    if key is None:
        for i in range(stop - 1, max(start, stop - 400) - 1, -1):
            ln = lines[i].strip()
            if ln and not ln.startswith("##[") and _WEAK.search(ln) and not _GENERIC.search(ln):
                key, anchor = ln, i
                break
    if key is None and errs:
        key, anchor = lines[errs[0]][len("##[error]"):].strip() or "job failed", errs[0]
    if key is None:
        key, anchor = "job failed (no error line found in the log)", len(lines) - 1
    lo, hi = max(start, anchor - 40), min(len(lines), max(anchor, stop) + 8)
    excerpt = "\n".join(lines[lo:hi])
    return re.sub(r"\s+", " ", key)[:300], excerpt[-8000:]


# ---------------- categories ----------------
CI_LABELS = {
    "ci_test_failure": "CI: Test failure", "ci_build_error": "CI: Build / compile error",
    "ci_dependency": "CI: Dependency install", "ci_secret_permission": "CI: Secret / permission",
    "ci_timeout_flaky": "CI: Timeout or flaky", "ci_runner": "CI: Runner / infrastructure",
    "ci_workflow_config": "CI: Workflow file error", "ci_failure": "CI: Other failure",
}
CI_RULES: list[tuple[str, re.Pattern]] = [
    ("ci_workflow_config", re.compile(r"invalid workflow file|the workflow is not valid|unexpected value|unrecognized named-value|"
                                      r"required property is missing|yaml syntax|unable to resolve action|can't find 'action\.ya?ml'", re.I)),
    ("ci_secret_permission", re.compile(r"resource not accessible by integration|bad credentials|permission denied|\b40[13]\b|"
                                        r"requires authentication|access denied|unauthori[sz]ed|secret .{0,30}(not set|empty|missing)|"
                                        r"credentials? (could not|were not) (be )?(found|loaded)|token .{0,20}(expired|invalid)", re.I)),
    ("ci_runner", re.compile(r"lost communication with the server|runner .{0,40}(shutdown|offline)|received a shutdown signal|"
                             r"no space left on device|the hosted runner|out of memory|exit code 137|killed", re.I)),
    ("ci_timeout_flaky", re.compile(r"timed out|timeout|exceeded the maximum execution time|econnreset|connection reset|"
                                    r"rate limit|503 service unavailable|temporarily unavailable|flaky", re.I)),
    ("ci_dependency", re.compile(r"npm err!|eresolve|could not resolve dependenc|no matching distribution|modulenotfounderror|"
                                 r"cannot find module|failed to download|unable to resolve|could not find a version|"
                                 r"pip.{0,20}error|lockfile|dependency|package .{0,40} not found", re.I)),
    ("ci_build_error", re.compile(r"error ts\d+|compilation failed|build failed|build failure|syntaxerror|cannot find symbol|"
                                  r"undefined reference|error\[e\d+\]|make: \*\*\*|failed to compile|type error", re.I)),
    ("ci_test_failure", re.compile(r"^FAILED\s|assertionerror|assert(ion)? failed|--- fail:|tests? failed|\d+ failed|"
                                   r"expected .{0,60} (to|but)|failing tests?|test suite failed", re.I | re.M)),
]


def detect_ci_category(text: str) -> str:
    best, best_n = "ci_failure", 0
    for cat, rx in CI_RULES:
        n = len(rx.findall(text or ""))
        if n > best_n:        # strict >: earlier (more specific) rules win ties
            best, best_n = cat, n
    return best


# ---------------- connector ----------------
def parse_repo(url: str, allowed_hosts: set[str]) -> tuple[str, str, str]:
    u = urlparse((url or "").strip())
    if u.scheme != "https" or not u.hostname:
        raise ConnectorError("config", "Repository URL must look like https://github.com/owner/repo")
    if u.username or u.password:
        raise ConnectorError("config", "Do not put credentials in the URL; use the token field")
    host = u.hostname.lower()
    if host not in allowed_hosts:
        raise ConnectorError("config", f"Host '{host}' is not allowed. Allowed: {', '.join(sorted(allowed_hosts))} (extend with LOGFIX_GIT_HOSTS)")
    parts = [p for p in u.path.split("/") if p]
    if len(parts) != 2:
        raise ConnectorError("config", "Repository URL must look like https://github.com/owner/repo")
    owner, name = parts[0], re.sub(r"\.git$", "", parts[1])
    if not _NAME.match(owner) or not _NAME.match(name) or owner in (".", "..") or name in (".", ".."):
        raise ConnectorError("config", "Invalid owner or repository name")
    return host, owner, name


def _split(v: Any) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v or "").replace("\n", ",").split(",") if x.strip()]


def _ts(v: str | None) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None


class GithubActionsConnector(Connector):
    cloud = "github"

    def __init__(self, cfg: dict, secrets: dict):
        from ..services.github import allowed_hosts
        self.host, self.owner, self.repo = parse_repo(cfg.get("repo_url", ""), allowed_hosts())
        self.api = "https://api.github.com" if self.host == "github.com" else f"https://{self.host}/api/v3"
        self.branches = _split(cfg.get("branches"))
        self.workflows = [w.lower() for w in _split(cfg.get("workflows"))]
        self.max_jobs = max(1, min(int(cfg.get("max_jobs", 20) or 20), 50))
        self.token = (secrets or {}).get("token") or None
        self.known_uids: set[str] = set()   # the collector fills this so stored jobs are not downloaded again
        self.service = f"{self.owner}/{self.repo}"

    # ---- http ----
    def _client(self) -> httpx.Client:
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "logfix-ai"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return httpx.Client(headers=h, timeout=30, transport=_transport, follow_redirects=False)

    def _get(self, c: httpx.Client, path: str, params: dict | None = None, ok404: bool = False) -> dict | None:
        def once():
            try:
                r = c.get(f"{self.api}/repos/{self.owner}/{self.repo}{path}", params=params)
            except httpx.TimeoutException as e:
                raise ConnectorError("transient", f"GitHub timed out: {e}") from e
            except httpx.HTTPError as e:
                raise ConnectorError("transient", f"GitHub unreachable: {e}") from e
            if r.status_code == 404 and ok404:
                return None
            if r.status_code == 403 and "rate limit" in r.text.lower():
                raise ConnectorError("throttle", "GitHub API rate limit reached")
            if r.status_code >= 400:
                raise http_error(r.status_code, r.text)
            return r.json()
        return with_retries(once, attempts=3)

    def _optional(self, c: httpx.Client, path: str, params: dict | None = None) -> dict | None:
        """For extras that need Contents: read. A missing permission must not fail the whole collection."""
        try:
            return self._get(c, path, params, ok404=True)
        except ConnectorError as e:
            if e.kind in ("auth", "notfound"):
                return None
            raise

    def download_log(self, c: httpx.Client, job_id: int) -> str:
        """The API answers with a short-lived redirect to a plain-text file. The token is NOT sent to that host."""
        try:
            r = c.get(f"{self.api}/repos/{self.owner}/{self.repo}/actions/jobs/{job_id}/logs")
            if r.status_code in (301, 302, 303, 307, 308):
                loc = r.headers.get("location", "")
                if not loc.startswith("https://"):
                    return ""
                with httpx.Client(timeout=60, transport=_transport, follow_redirects=True,
                                  headers={"User-Agent": "logfix-ai"}) as plain:
                    with plain.stream("GET", loc) as s:
                        if s.status_code >= 400:
                            return ""
                        buf = bytearray()
                        for chunk in s.iter_bytes():
                            buf.extend(chunk)
                            if len(buf) > MAX_LOG_BYTES:
                                del buf[: len(buf) - MAX_LOG_BYTES]
                        return buf.decode("utf-8", "replace")
            if r.status_code == 200:
                return r.text[-MAX_LOG_BYTES:]
        except httpx.HTTPError:
            return ""
        return ""

    # ---- connector contract ----
    def test(self) -> dict[str, Any]:
        with self._client() as c:
            repo = self._get(c, "")
            runs = self._get(c, "/actions/runs", {"per_page": 5})
        latest = (runs or {}).get("workflow_runs") or []
        failed = [r for r in latest if r.get("conclusion") in FAILED]
        return {"repo": repo.get("full_name"), "private": repo.get("private"), "default_branch": repo.get("default_branch"),
                "recent_runs": len(latest), "recent_failed": len(failed),
                "note": None if self.token or not repo.get("private") else "No token set: only public repositories can be read."}

    def _wanted(self, run: dict) -> bool:
        if self.branches and run.get("head_branch") not in self.branches:
            return False
        if self.workflows:
            names = {str(run.get("name") or "").lower(), str(run.get("path") or "").lower(),
                     str(run.get("path") or "").lower().rsplit("/", 1)[-1]}
            if not any(w in names for w in self.workflows):
                return False
        return True

    def fetch(self, since: datetime, until: datetime, limit: int = 2000) -> list[LogRecord]:
        start = since - LOOKBACK
        params = {"status": "failure", "per_page": 50, "created": f">={start.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ}"}
        if len(self.branches) == 1:
            params["branch"] = self.branches[0]
        records: list[LogRecord] = []
        cache_success: dict[tuple, str | None] = {}
        cache_wf: dict[tuple, str | None] = {}
        with self._client() as c:
            runs = (self._get(c, "/actions/runs", params) or {}).get("workflow_runs") or []
            extra = self._get(c, "/actions/runs", {**params, "status": "timed_out"}) or {}
            runs += extra.get("workflow_runs") or []
            runs.sort(key=lambda r: r.get("created_at") or "")
            seen_runs: set[int] = set()
            for run in runs:
                if run.get("id") in seen_runs or not self._wanted(run):
                    continue
                seen_runs.add(run["id"])
                jobs = (self._get(c, f"/actions/runs/{run['id']}/jobs", {"filter": "latest", "per_page": 100}) or {}).get("jobs") or []
                for job in jobs:
                    if job.get("conclusion") not in FAILED:
                        continue
                    uid = f"job:{job['id']}"
                    done = _ts(job.get("completed_at")) or _ts(run.get("updated_at")) or until
                    if uid in self.known_uids or done >= until:
                        continue
                    if len(records) >= self.max_jobs:
                        return records
                    records.append(self._record(c, run, job, done, uid, cache_success, cache_wf))
        return records

    def _record(self, c, run, job, done, uid, cache_success, cache_wf) -> LogRecord:
        step = next((s.get("name") for s in job.get("steps") or [] if s.get("conclusion") in FAILED), None)
        if job.get("conclusion") == "timed_out":
            started = _ts(job.get("started_at"))
            mins = int((done - started).total_seconds() // 60) if started else None
            error, excerpt = f"job timed out{f' after {mins} minutes' if mins is not None else ''}", ""
            log = self.download_log(c, job["id"])
            if log:
                excerpt = "\n".join(clean_lines(log)[-60:])
        else:
            log = self.download_log(c, job["id"])
            error, excerpt = extract_error(log) if log else ("job failed (the log could not be downloaded)", "")
        branch, sha = run.get("head_branch") or "", run.get("head_sha") or ""
        # what changed since the last passing run of this workflow on this branch
        key = (run.get("workflow_id"), branch)
        if key not in cache_success:
            ok = self._optional(c, f"/actions/workflows/{run.get('workflow_id')}/runs",
                                {"branch": branch, "status": "success", "per_page": 1}) if run.get("workflow_id") else None
            prev = ((ok or {}).get("workflow_runs") or [None])[0]
            cache_success[key] = prev.get("head_sha") if prev else None
        last_ok = cache_success[key]
        changed, commits = [], []
        if last_ok and sha and last_ok != sha:
            cmp_ = self._optional(c, f"/compare/{last_ok}...{sha}")
            if cmp_:
                changed = [{"file": f.get("filename"), "status": f.get("status"), "additions": f.get("additions"), "deletions": f.get("deletions")}
                           for f in (cmp_.get("files") or [])[:40]]
                commits = [{"sha": (x.get("sha") or "")[:10], "message": ((x.get("commit") or {}).get("message") or "").split("\n")[0][:140],
                            "author": ((x.get("commit") or {}).get("author") or {}).get("name")} for x in (cmp_.get("commits") or [])[-10:]]
        wkey = (run.get("path"), sha)
        if wkey not in cache_wf:
            wf = self._optional(c, f"/contents/{run.get('path')}", {"ref": sha}) if run.get("path") and sha else None
            text = None
            if wf and wf.get("encoding") == "base64":
                try:
                    text = base64.b64decode(wf.get("content") or "").decode("utf-8", "replace")[:8000]
                except ValueError:
                    text = None
            cache_wf[wkey] = text
        head = run.get("head_commit") or {}
        workflow = run.get("name") or run.get("path") or "workflow"
        msg = f"CI failed: {workflow} > {job.get('name')} > {step or 'job'}: {error}"
        details = {
            "job_id": job["id"], "run_id": run.get("id"), "run_attempt": run.get("run_attempt"), "run_number": run.get("run_number"),
            "repo": self.service, "workflow": workflow, "workflow_path": run.get("path"), "job_name": job.get("name"),
            "step": step, "conclusion": job.get("conclusion"), "branch": branch, "sha": sha, "event": run.get("event"),
            "actor": (run.get("actor") or {}).get("login"), "commit_message": (head.get("message") or "").split("\n")[0][:200],
            "html_url": job.get("html_url") or run.get("html_url"), "run_url": run.get("html_url"),
            "error": error, "excerpt": excerpt, "last_success_sha": last_ok, "changed_files": changed, "commits": commits,
            "workflow_file": cache_wf[wkey], "category": detect_ci_category(f"{error}\n{excerpt}"),
            "completed_at": done.isoformat(), "started_at": job.get("started_at"),
        }
        return LogRecord(uid=uid, ts=done, message=msg, level="ERROR", service=self.service, host=branch or None,
                         raw={"job_id": job["id"], "run_id": run.get("id"), "branch": branch, "sha": sha[:12],
                              "html_url": details["html_url"], "_ci": details})
