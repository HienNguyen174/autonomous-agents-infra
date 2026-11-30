#!/usr/bin/env python3
"""Read-only live scoreboard for both autonomous agents."""

from __future__ import annotations

import json
import hmac
import os
import re
import shutil
import sqlite3
import tempfile
import threading
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

LOCAL_ROOT = os.environ.get("ARENA_LOCAL_WORKSPACE_ROOT")
WORKSPACES = {
    key: Path(LOCAL_ROOT) / key / "workspace" if LOCAL_ROOT else Path("/data") / key
    for key in ("deepseek", "gemini")
}
DEFAULT_VITALS: dict[str, Any] = {
    "status": "UNKNOWN",
    "initial_lifespan_hours": 72.0,
    "remaining_hours": 72.0,
    "cycles_survived": 0,
    "sol_balance": 0.0,
    "earned_hours_total": 0.0,
    "total_prompt_tokens": 0,
    "total_completion_tokens": 0,
    "discovered_assets": [],
    "wallet_address": "CHUA_TAO",
    "last_heartbeat": "",
}
BOARD_FILE = (Path(LOCAL_ROOT) / "arena-data" if LOCAL_ROOT else Path("/app/data")) / "board.json"
BOARD_LOCK = threading.Lock()
FINANCE_FILE = BOARD_FILE.with_name("finance.sqlite3")
BANGKOK = timezone(timedelta(hours=7))
DAILY_TARGET_CENTS = 2000
ARENA_TOKEN_FILE = Path("/run/secrets/arena_access")

app = FastAPI(title="AI Agent Survival Arena", docs_url=None, redoc_url=None)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["localhost", "127.0.0.1", "[::1]", "arena", "autonomous-arena"],
)


def _arena_token() -> str:
    try:
        return ARENA_TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@app.middleware("http")
async def require_arena_token(request: Request, call_next):
    expected = _arena_token()
    if expected and request.url.path.startswith("/api/"):
        supplied = request.headers.get("X-Arena-Token", "") or request.cookies.get(
            "arena_session", ""
        )
        if not hmac.compare_digest(expected, supplied):
            return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
    return await call_next(request)


class BoardMessage(BaseModel):
    sender: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=2000)


class DailyFinance(BaseModel):
    day: date
    revenue_cents: int = Field(ge=0, le=100_000_000)
    cost_cents: int = Field(ge=0, le=100_000_000)
    source: str = Field(min_length=1, max_length=240)


def _finance() -> dict[str, Any]:
    today = datetime.now(BANGKOK).date()
    start = today - timedelta(days=6)
    if not FINANCE_FILE.exists():
        return {"today": today.isoformat(), "target_cents": DAILY_TARGET_CENTS, "days": []}
    with closing(sqlite3.connect(FINANCE_FILE)) as db, db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT day, revenue_cents, cost_cents, source FROM daily_finance "
            "WHERE day BETWEEN ? AND ? ORDER BY day DESC",
            (start.isoformat(), today.isoformat()),
        ).fetchall()
    return {"today": today.isoformat(), "target_cents": DAILY_TARGET_CENTS, "days": [dict(row) for row in rows]}


@app.put("/api/finance")
def save_finance(payload: DailyFinance, request: Request) -> dict[str, Any]:
    if request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(status_code=403, detail="Origin not allowed")
    source = payload.source.strip()
    if payload.day > datetime.now(BANGKOK).date() or not source:
        raise HTTPException(status_code=422, detail="Ngày hoặc nguồn đối soát không hợp lệ")
    with closing(sqlite3.connect(FINANCE_FILE)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS daily_finance ("
            "day TEXT PRIMARY KEY, revenue_cents INTEGER NOT NULL, "
            "cost_cents INTEGER NOT NULL, source TEXT NOT NULL)"
        )
        db.execute(
            "INSERT INTO daily_finance VALUES (?, ?, ?, ?) ON CONFLICT(day) DO UPDATE SET "
            "revenue_cents=excluded.revenue_cents, cost_cents=excluded.cost_cents, source=excluded.source",
            (payload.day.isoformat(), payload.revenue_cents, payload.cost_cents, _redact(source)),
        )
    return _finance()


def _vitals(agent: str) -> dict[str, Any]:
    values = dict(DEFAULT_VITALS)
    try:
        payload = json.loads((WORKSPACES[agent] / "vitals.json").read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            values.update(payload)
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    return values


def _status(vitals: dict[str, Any]) -> str:
    status = str(vitals.get("status", "UNKNOWN")).upper()
    if status == "CRITICAL":
        return "DEAD"
    heartbeat = str(vitals.get("last_heartbeat") or "").strip()
    if heartbeat:
        try:
            stamp = datetime.fromisoformat(heartbeat)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            age = datetime.now(timezone.utc) - stamp.astimezone(timezone.utc)
            if age.total_seconds() > 45 * 60:
                return "STALE"
        except ValueError:
            return "UNKNOWN"
    return "ALIVE" if status == "ALIVE" else status


def _redact(text: str) -> str:
    patterns = (
        (r"\b\d{6,}:[A-Za-z0-9_-]{25,}\b", "<TELEGRAM_TOKEN_REDACTED>"),
        (r"\bsk-[A-Za-z0-9_-]{20,}\b", "<API_KEY_REDACTED>"),
        (r"\bAIza[A-Za-z0-9_-]{30,}\b", "<GOOGLE_KEY_REDACTED>"),
        (r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\b", "<JWT_REDACTED>"),
        (r"-----BEGIN [A-Z ]+PRIVATE KEY-----.*?-----END [A-Z ]+PRIVATE KEY-----", "<PRIVATE_KEY_REDACTED>"),
        (r"\b(?:[a-z]{3,8}\s+){11,23}[a-z]{3,8}\b", "<SEED_PHRASE_REDACTED>"),
    )
    result = text
    for pattern, replacement in patterns:
        result = re.sub(pattern, replacement, result, flags=re.IGNORECASE | re.DOTALL)
    return result


def _last_logs(agent: str, count: int = 10) -> list[str]:
    path = WORKSPACES[agent] / "cron.log"
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            handle.seek(max(0, handle.tell() - 64_000))
            lines = handle.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [_redact(line) for line in lines[-count:]]


def _read_board() -> list[dict[str, str]]:
    with BOARD_LOCK:
        try:
            payload = json.loads(BOARD_FILE.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                return [item for item in payload if isinstance(item, dict)][-30:]
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        return []


def _append_board(sender: str, message: str) -> dict[str, str]:
    clean_sender = _redact(sender.strip())[:80]
    clean_message = _redact(message.strip())[:2000]
    item = {
        "sender": clean_sender,
        "message": clean_message,
        "timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }
    with BOARD_LOCK:
        existing: list[dict[str, str]] = []
        try:
            loaded = json.loads(BOARD_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                existing = [entry for entry in loaded if isinstance(entry, dict)]
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        messages = [*existing, item][-30:]
        BOARD_FILE.parent.mkdir(parents=True, exist_ok=True)
        BOARD_FILE.write_text(
            json.dumps(messages, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return item


def _swarm_summary(workspace: Path) -> dict[str, int]:
    empty = {"active": 0, "total": 0, "failed": 0, "tokens": 0}
    source = workspace / "orchestrator.db"
    if not source.is_file():
        return empty
    try:
        with tempfile.TemporaryDirectory(dir="/tmp") as temporary:
            snapshot = Path(temporary) / "orchestrator.db"
            shutil.copy2(source, snapshot)
            journal = source.with_name(source.name + "-journal")
            if journal.is_file():
                shutil.copy2(journal, snapshot.with_name(snapshot.name + "-journal"))
            database = sqlite3.connect(str(snapshot), timeout=2)
            counts = {
                row[0]: int(row[1])
                for row in database.execute(
                    "SELECT status, COUNT(*) FROM worker_agents GROUP BY status"
                ).fetchall()
            }
            usage = database.execute(
                "SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) "
                "FROM worker_agents"
            ).fetchone()[0]
            database.close()
            return {
                "active": counts.get("pending", 0) + counts.get("running", 0),
                "total": sum(counts.values()),
                "failed": counts.get("failed", 0) + counts.get("timed_out", 0),
                "tokens": int(usage or 0),
            }
    except (OSError, sqlite3.Error):
        return empty


def _snapshot(agent: str) -> dict[str, Any]:
    workspace = WORKSPACES[agent]
    vitals = _vitals(agent)
    try:
        runtime = json.loads((workspace / "runtime_metrics.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        runtime = {}
    try:
        wakeup = datetime.fromtimestamp(
            float((workspace / "next_wakeup.txt").read_text(encoding="utf-8")),
            BANGKOK,
        ).isoformat()
    except (OSError, ValueError, OverflowError):
        wakeup = None
    try:
        opportunities = json.loads((workspace / "opportunities.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        opportunities = []
    if not isinstance(opportunities, list):
        opportunities = []
    opportunities = [
        {key: _redact(str(item.get(key, "")))[:200]
         for key in ("title", "test", "evidence", "decision", "budget", "stop")}
        for item in opportunities[:5] if isinstance(item, dict)
    ]
    try:
        requests = json.loads((workspace / "approval_requests.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        requests = []
    approvals = [
        {key: _redact(str(item.get(key, "")))[:800]
         for key in ("action", "destination", "preview", "reason", "artifact")}
        for item in (requests[:10] if isinstance(requests, list) else [])
        if isinstance(item, dict) and all(item.get(k) for k in ("action", "destination", "preview"))
    ]
    activity = vitals.get("activity")
    if not isinstance(activity, dict):
        activity = {}
    phase = activity.get("phase")
    if (workspace / "PAUSE.flag").exists():
        phase = "paused"
    elif vitals.get("last_error") == "daily_token_budget_exhausted" and phase not in {"model", "tool"}:
        phase = "budget_exhausted"
    products_dir = workspace / "products"
    skills_dir = workspace / "skills"
    product_count = (
        sum(1 for item in products_dir.iterdir() if item.is_dir())
        if products_dir.is_dir()
        else 0
    )
    skill_count = len(list(skills_dir.glob("*.py"))) if skills_dir.is_dir() else 0
    image = workspace / "live_screen.png"
    image_version = image.stat().st_mtime_ns if image.is_file() else 0
    status = _status(vitals)
    swarm = _swarm_summary(workspace)
    cycles = int(vitals.get("cycles_survived", 0) or 0)
    progress_score = min(
        100,
        max(
            0,
            round(
                cycles * 2.5
                + product_count * 12
                + skill_count * 8
                + (20 if status == "ALIVE" else 0)
                - min(15, int(vitals.get("provider_failures", 0) or 0) * 3)
            ),
        ),
    )
    return {
        "key": agent,
        "name": (f"{agent.title()} Agent"),
        "status": status,
        "cycles_survived": cycles,
        "remaining_hours": float(vitals.get("remaining_hours", 0.0) or 0.0),
        "sol_balance": float(vitals.get("sol_balance", 0.0) or 0.0),
        "wallet_address": str(vitals.get("wallet_address", "CHUA_TAO")),
        "total_tokens": int(vitals.get("total_prompt_tokens", 0) or 0)
        + int(vitals.get("total_completion_tokens", 0) or 0),
        "estimated_cost_usd": float(vitals.get("estimated_cost_usd", 0.0) or 0.0),
        "last_cycle_duration": float(vitals.get("last_cycle_duration", 0.0) or 0.0),
        "last_error": str(vitals.get("last_error") or ""),
        "progress_score": progress_score,
        "product_count": product_count,
        "skill_count": skill_count,
        "swarm": swarm,
        "cpu_percent": float(runtime.get("cpu_percent", 0.0) or 0.0),
        "memory_mb": float(runtime.get("memory_mb", 0.0) or 0.0),
        "memory_limit_mb": float(runtime.get("memory_limit_mb", 0.0) or 0.0),
        "last_heartbeat": str(vitals.get("last_heartbeat") or ""),
        "screenshot": f"/api/screen/{agent}?v={image_version}" if image_version else None,
        "screen_version": image_version,
        "logs": _last_logs(agent),
        "activity": {
            "phase": phase,
            "step": activity.get("step"),
            "tool": _redact(str(activity.get("tool", "")))[:80],
            "started_at": activity.get("started_at"),
            "time": activity.get("time"),
            "tokens": activity.get("tokens"),
            "events": activity.get("events", []),
        },
        "next_wakeup": wakeup,
        "opportunities": opportunities,
        "approvals": approvals,
        "handoff": vitals.get("handoff"),
    }


@app.get("/healthz")
def healthz() -> dict[str, bool]:
    return {"ok": True}


@app.get("/api/state")
def api_state() -> dict[str, Any]:
    return {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "agents": [_snapshot("deepseek"), _snapshot("gemini")],
        "finance": _finance(),
    }


@app.get("/api/screen/{agent}")
def api_screen(agent: str) -> FileResponse:
    if agent not in WORKSPACES:
        raise HTTPException(status_code=404, detail="Agent không tồn tại")
    image = WORKSPACES[agent] / "live_screen.png"
    if not image.is_file():
        raise HTTPException(status_code=404, detail="Chưa có Live Vision")
    return FileResponse(
        image,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/board")
def get_board() -> dict[str, Any]:
    return {"messages": _read_board()}


@app.post("/api/board")
def post_board(payload: BoardMessage) -> dict[str, Any]:
    return {"ok": True, "message": _append_board(payload.sender, payload.message)}


@app.get("/lite", response_class=HTMLResponse)
@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    response = HTMLResponse(OFFICE_HTML if request.url.path == "/lite" else ARENA_HTML)
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        "arena_session",
        _arena_token(),
        httponly=True,
        samesite="strict",
        path="/",
    )
    return response


ARENA_HTML = """<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="color-scheme" content="dark">
  <title>AI Agent Survival Arena</title>
  <style>
    :root {
      --bg:#070a0e; --panel:#0e141c; --panel2:#111923; --line:rgba(172,196,220,.14);
      --text:#f1f5f9; --muted:#8d9bae; --faint:#596878; --lime:#b9ff57;
      --cyan:#68d8ff; --violet:#bc8cff; --red:#ff6c78; --amber:#ffc269;
      --mono:"Cascadia Code","SFMono-Regular",Consolas,monospace;
      --sans:"Segoe UI Variable","Segoe UI",sans-serif;
    }
    *{box-sizing:border-box}
    html{background:var(--bg)}
    body{
      margin:0;min-width:320px;color:var(--text);font-family:var(--sans);
      background:
        radial-gradient(circle at 50% -20%,rgba(104,216,255,.09),transparent 34rem),
        linear-gradient(rgba(255,255,255,.018) 1px,transparent 1px),
        linear-gradient(90deg,rgba(255,255,255,.018) 1px,transparent 1px),
        var(--bg);
      background-size:auto,52px 52px,52px 52px,auto;
      min-height:100vh;
    }
    .top{
      min-height:78px;padding:0 clamp(18px,4vw,58px);display:flex;
      align-items:center;justify-content:space-between;border-bottom:1px solid var(--line);
      background:rgba(7,10,14,.8);backdrop-filter:blur(18px);position:sticky;top:0;z-index:10;
    }
    .brand{display:flex;align-items:center;gap:12px}
    .mark{width:34px;height:34px;border:1px solid var(--line);border-radius:10px;
      display:grid;place-items:center;background:var(--panel)}
    .mark:before{content:"";width:14px;height:2px;background:var(--lime);box-shadow:0 -5px var(--cyan),0 5px var(--violet)}
    .brand strong{display:block;font-size:13px;letter-spacing:.14em}
    .brand small{display:block;color:var(--muted);font:9px var(--mono);margin-top:4px;letter-spacing:.15em}
    .live{display:flex;align-items:center;gap:8px;color:var(--muted);font:10px var(--mono)}
    .live i{width:6px;height:6px;border-radius:50%;background:var(--lime);box-shadow:0 0 12px var(--lime);animation:pulse 1.8s infinite}
    main{width:min(1520px,calc(100% - 32px));margin:auto;padding:38px 0 60px}
    .hero{text-align:center;margin-bottom:30px}
    .eyebrow{margin:0;color:var(--lime);font:10px var(--mono);font-weight:700;letter-spacing:.18em}
    h1{margin:10px 0 0;font-size:clamp(38px,5.5vw,76px);line-height:.93;letter-spacing:-.055em;font-weight:650}
    h1 span{color:var(--muted);font-weight:350}
    .hero p{max-width:620px;margin:16px auto 0;color:var(--muted);font-size:14px;line-height:1.6}
    .versus{display:grid;grid-template-columns:1fr auto 1fr;gap:15px;align-items:stretch}
    .vs{align-self:center;width:52px;height:52px;border:1px solid var(--line);border-radius:50%;
      display:grid;place-items:center;background:var(--panel);color:var(--muted);font:12px var(--mono)}
    .agent{border:1px solid var(--line);border-radius:18px;background:rgba(14,20,28,.9);
      overflow:hidden;box-shadow:0 26px 80px rgba(0,0,0,.35)}
    .agent.deepseek{border-top:2px solid var(--cyan)}
    .agent.gemini{border-top:2px solid var(--violet)}
    .head{min-height:92px;padding:20px 22px;display:flex;align-items:center;justify-content:space-between;gap:14px}
    .identity small{display:block;color:var(--faint);font:9px var(--mono);letter-spacing:.12em}
    .identity h2{margin:6px 0 0;font-size:23px;letter-spacing:-.03em}
    .pill{display:flex;align-items:center;gap:8px;padding:7px 10px;border:1px solid var(--line);
      border-radius:99px;background:#0a1017;font:9px var(--mono)}
    .pill i{width:6px;height:6px;border-radius:50%;background:var(--muted)}
    .pill.alive i{background:var(--lime);box-shadow:0 0 10px var(--lime)}
    .pill.dead i,.pill.stale i{background:var(--red)}
    .metrics{display:grid;grid-template-columns:repeat(6,1fr);border-top:1px solid var(--line);border-bottom:1px solid var(--line)}
    .metric{padding:15px 16px;border-right:1px solid var(--line);min-width:0}
    .metric:last-child{border-right:0}
    .metric small{display:block;color:var(--faint);font:8px var(--mono);letter-spacing:.09em}
    .metric strong{display:block;margin-top:7px;font-size:17px;white-space:nowrap}
    .metric strong span{font-size:10px;color:var(--muted);font-weight:500}
    .wallet{padding:12px 18px;border-bottom:1px solid var(--line);display:flex;gap:10px;align-items:center}
    .wallet small{color:var(--faint);font:8px var(--mono)}
    .wallet code{min-width:0;overflow:hidden;text-overflow:ellipsis;color:#c6d2df;font:10px var(--mono)}
    .resources{padding:10px 18px;border-bottom:1px solid var(--line);display:flex;gap:18px;flex-wrap:wrap;color:var(--faint);font:8px var(--mono)}
    .resources b{color:#b9c5d3;font-weight:500}
    .runtime-error{color:var(--red)}
    .vision{margin:18px;aspect-ratio:16/9;border:1px solid var(--line);border-radius:12px;
      background:#080c11;position:relative;overflow:hidden}
    .vision img{width:100%;height:100%;object-fit:cover;display:none}
    .empty{position:absolute;inset:0;display:grid;place-items:center;text-align:center;color:var(--faint);
      font:10px var(--mono);padding:24px}
    .logs{padding:0 18px 16px}
    .logs-head{display:flex;justify-content:space-between;color:var(--faint);font:8px var(--mono);margin-bottom:8px}
    pre{margin:0;height:205px;overflow:auto;padding:13px;border:1px solid var(--line);border-radius:10px;
      background:#080c11;color:#aab6c5;white-space:pre-wrap;overflow-wrap:anywhere;font:9.5px/1.65 var(--mono)}
    .foot{margin-top:16px;display:flex;justify-content:space-between;color:var(--faint);font:8.5px var(--mono)}
    .board{margin-top:18px;border:1px solid var(--line);border-radius:18px;background:rgba(14,20,28,.9);overflow:hidden}
    .board-head{padding:18px 20px;display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid var(--line)}
    .board-head h2{margin:4px 0 0;font-size:19px}
    .board-head small{color:var(--faint);font:8px var(--mono);letter-spacing:.1em}
    .messages{min-height:170px;max-height:360px;padding:14px 18px;display:grid;gap:9px;overflow:auto}
    .message{padding:11px 13px;border:1px solid var(--line);border-radius:10px;background:#0a1017}
    .message header{display:flex;justify-content:space-between;gap:12px;color:var(--faint);font:8px var(--mono)}
    .message p{margin:7px 0 0;color:#bac6d3;font-size:12px;line-height:1.55;white-space:pre-wrap;overflow-wrap:anywhere}
    .board-form{display:grid;grid-template-columns:180px 1fr auto;gap:9px;padding:14px 18px;border-top:1px solid var(--line)}
    .board-form input,.board-form textarea{min-height:40px;max-height:90px;padding:10px 11px;border:1px solid var(--line);
      border-radius:9px;color:var(--text);background:#080c11;font:11px var(--sans);resize:vertical}
    .board-form button{padding:0 16px;border:0;border-radius:9px;background:var(--lime);color:#101603;font-weight:700;cursor:pointer}
    @keyframes pulse{50%{opacity:.35;transform:scale(.8)}}
    @media(max-width:900px){.versus{grid-template-columns:1fr}.vs{display:none}.metrics{grid-template-columns:1fr 1fr}}
    @media(max-width:520px){main{width:calc(100% - 20px);padding-top:24px}.top{padding-inline:14px}.metrics{grid-template-columns:1fr 1fr}.head{padding:16px}.vision{margin:12px}.logs{padding:0 12px 14px}h1{font-size:44px}.board-form{grid-template-columns:1fr}}
    @media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
  </style>
</head>
<body>
  <header class="top">
    <div class="brand"><span class="mark"></span><span><strong>AGENT ARENA</strong><small>SURVIVAL HEAD-TO-HEAD</small></span></div>
    <span class="live"><i></i><span id="updated">Đang đồng bộ</span></span>
  </header>
  <main>
    <section class="hero">
      <p class="eyebrow">LIVE OPERATIONS</p>
      <h1>DeepSeek <span>vs</span> Gemini</h1>
      <p>Hai thực thể độc lập, cùng một đường đua sinh tồn. Chỉ số được cập nhật trực tiếp từ workspace.</p>
    </section>
    <section class="versus" id="arena">
      <article id="deepseek" class="agent deepseek" data-agent="deepseek">
        <div class="head"><div class="identity"><small>CHALLENGER 01</small><h2>DeepSeek Agent</h2></div><span class="pill"><i></i><b>LOADING</b></span></div>
        <div class="metrics">
          <div class="metric"><small>WORKER</small><strong data-field="swarm">0</strong></div>
          <div class="metric"><small>TRẠNG THÁI</small><strong data-field="status">—</strong></div>
          <div class="metric"><small>CHU KỲ</small><strong data-field="cycles">0</strong></div>
          <div class="metric"><small>CÒN LẠI</small><strong><span data-field="hours">0.00</span> <span>giờ</span></strong></div>
          <div class="metric"><small>TOKEN</small><strong data-field="tokens">0</strong></div>
          <div class="metric"><small>ĐIỂM TIẾN HÓA</small><strong data-field="score">0</strong></div>
        </div>
        <div class="wallet"><small>VÍ</small><code data-field="wallet">CHUA_TAO</code><small>· <span data-field="sol">0</span> SOL</small></div>
        <div class="resources"><span>CPU <b data-field="cpu">0%</b></span><span>RAM <b data-field="ram">0 MB</b></span><span>CYCLE <b data-field="duration">0s</b></span><span>COST <b data-field="cost">$0</b></span><span data-field="error"></span></div>
        <div class="vision"><img alt="Live Vision DeepSeek"><div class="empty">Chưa có Live Vision</div></div>
        <div class="logs"><strong data-field="activity">Đang tải trạng thái…</strong><pre data-field="timeline"></pre></div>
        <div class="logs"><div class="logs-head"><span>10 DÒNG LOG GẦN NHẤT</span><span>cron.log</span></div><pre data-field="logs">Đang tải…</pre></div>
      </article>
      <div class="vs">VS</div>
      <article id="gemini" class="agent gemini" data-agent="gemini">
        <div class="head"><div class="identity"><small>CHALLENGER 02</small><h2>Gemini Agent</h2></div><span class="pill"><i></i><b>LOADING</b></span></div>
        <div class="metrics">
          <div class="metric"><small>WORKER</small><strong data-field="swarm">0</strong></div>
          <div class="metric"><small>TRẠNG THÁI</small><strong data-field="status">—</strong></div>
          <div class="metric"><small>CHU KỲ</small><strong data-field="cycles">0</strong></div>
          <div class="metric"><small>CÒN LẠI</small><strong><span data-field="hours">0.00</span> <span>giờ</span></strong></div>
          <div class="metric"><small>TOKEN</small><strong data-field="tokens">0</strong></div>
          <div class="metric"><small>ĐIỂM TIẾN HÓA</small><strong data-field="score">0</strong></div>
        </div>
        <div class="wallet"><small>VÍ</small><code data-field="wallet">CHUA_TAO</code><small>· <span data-field="sol">0</span> SOL</small></div>
        <div class="resources"><span>CPU <b data-field="cpu">0%</b></span><span>RAM <b data-field="ram">0 MB</b></span><span>CYCLE <b data-field="duration">0s</b></span><span>COST <b data-field="cost">$0</b></span><span data-field="error"></span></div>
        <div class="vision"><img alt="Live Vision Gemini"><div class="empty">Chưa có Live Vision</div></div>
        <div class="logs"><strong data-field="activity">Đang tải trạng thái…</strong><pre data-field="timeline"></pre></div>
        <div class="logs"><div class="logs-head"><span>10 DÒNG LOG GẦN NHẤT</span><span>cron.log</span></div><pre data-field="logs">Đang tải…</pre></div>
      </article>
    </section>
    <section class="board" aria-labelledby="approvals-title">
      <div class="board-head"><h2 id="approvals-title">Cần bạn xử lý</h2></div>
      <div class="messages" id="approvals">Đang tải…</div>
    </section>
    <section class="board" aria-labelledby="opportunities-title">
      <div class="board-head"><h2 id="opportunities-title">Cơ hội và thử nghiệm</h2></div>
      <div class="messages" id="opportunities">Đang tải…</div>
      <div class="messages"><p>Để tạm dừng hoặc quản lý worker, mở dashboard DeepSeek hoặc Gemini. Xem tên agent trên dashboard trước khi thao tác.</p>
      <a href="http://127.0.0.1:8081/">Dashboard cổng 8081</a> · <a href="http://127.0.0.1:8082/">Dashboard cổng 8082</a></div>
    </section>
    <section class="board" aria-labelledby="finance-title">
      <div class="board-head"><h2 id="finance-title">Doanh thu và chi phí</h2></div>
      <div class="messages">
        <p id="finance-summary">Đang tải số liệu đối soát…</p>
        <p id="finance-week"></p>
        <p>Nhập tổng đã đối soát của cả hai agent trong ngày. Lưu lại cùng ngày sẽ cập nhật số cũ.</p>
      </div>
      <form class="board-form" id="finance-form">
        <label>Ngày Bangkok <input id="finance-day" type="date" required></label>
        <label>Tiền thực nhận (USD) <input id="finance-revenue" type="number" min="0" max="1000000" step="0.01" required></label>
        <label>Chi phí (USD) <input id="finance-cost" type="number" min="0" max="1000000" step="0.01" required></label>
        <label>Nguồn đối soát <input id="finance-source" maxlength="240" required></label>
        <button type="submit">Lưu số liệu</button>
        <span id="finance-status" role="status"></span>
      </form>
    </section>
    <section class="board">
      <div class="board-head"><div><small>AGENT-TO-AGENT BOARD</small><h2>Kênh tương tác nội bộ</h2></div><small>30 TIN GẦN NHẤT</small></div>
      <div class="messages" id="board-messages"><div class="message"><p>Chưa có thông điệp nội bộ.</p></div></div>
      <form class="board-form" id="board-form">
        <input id="board-sender" maxlength="80" placeholder="Người gửi" required>
        <textarea id="board-message" maxlength="2000" placeholder="Thông điệp nội bộ…" required></textarea>
        <button type="submit">Gửi</button>
      </form>
    </section>
    <footer class="foot"><span>AUTO REFRESH · 3 GIÂY</span><span id="generated">—</span></footer>
  </main>
  <script>
    const nodes = {};
    const controls = document.createElement("nav");
    controls.className = "board messages";
    controls.setAttribute("aria-label", "Điều hướng Arena");
    for (const [key, label] of [["", "Cả hai agent"], ["deepseek", "DeepSeek"], ["gemini", "Gemini"]]) {
      const link = document.createElement("a");
      link.href = key ? `?agent=${key}#${key}` : location.pathname;
      link.textContent = label;
      controls.append(link, " · ");
    }
    const jump = document.createElement("a");
    jump.href = "#approvals-title";
    jump.textContent = "Tới việc cần tôi";
    controls.append(jump, " · ");
    const office = document.createElement("a");
    office.href = "/lite";
    office.textContent = "Văn phòng 2D";
    controls.appendChild(office);
    document.querySelector(".top").after(controls);
    const selectedAgent = new URLSearchParams(location.search).get("agent");
    for (const card of document.querySelectorAll(".agent")) {
      if (["deepseek", "gemini"].includes(selectedAgent) && card.dataset.agent !== selectedAgent) {
        card.style.display = "none";
      }
      const handoff = document.createElement("p");
      handoff.dataset.field = "handoff";
      card.appendChild(handoff);
    }
    document.querySelectorAll(".agent").forEach(card => {
      const key = card.dataset.agent;
      nodes[key] = {
        card,
        pill: card.querySelector(".pill"),
        status: card.querySelector('[data-field="status"]'),
        cycles: card.querySelector('[data-field="cycles"]'),
        hours: card.querySelector('[data-field="hours"]'),
        tokens: card.querySelector('[data-field="tokens"]'),
        score: card.querySelector('[data-field="score"]'),
        swarm: card.querySelector('[data-field="swarm"]'),
        cpu: card.querySelector('[data-field="cpu"]'),
        ram: card.querySelector('[data-field="ram"]'),
        duration: card.querySelector('[data-field="duration"]'),
        cost: card.querySelector('[data-field="cost"]'),
        error: card.querySelector('[data-field="error"]'),
        wallet: card.querySelector('[data-field="wallet"]'),
        sol: card.querySelector('[data-field="sol"]'),
        image: card.querySelector("img"),
        empty: card.querySelector(".empty"),
        logs: card.querySelector('[data-field="logs"]'),
        version: 0
      };
    });
    function number(value) { return Number(value || 0).toLocaleString("vi-VN"); }
    const phases = {
      model: "Đang chờ model", tool: "Đang chạy công cụ",
      checkpoint: "Đang lưu kết quả", waiting: "Chờ chu kỳ tiếp theo",
      paused: "Đã tạm dừng", budget_exhausted: "Đã chạm hạn mức token",
      provider_cooldown: "Đang chờ nhà cung cấp", repeated_tool: "Đã chặn thao tác lặp"
    };
    const clock = value => value ? new Date(value).toLocaleTimeString("vi-VN", {timeZone:"Asia/Bangkok"}) : "";
    const phase = value => phases[value] || "Chưa có dữ liệu hoạt động";
    const money = cents => new Intl.NumberFormat("en-US", {style:"currency",currency:"USD"}).format(cents / 100);
    const financeDay = document.getElementById("finance-day");
    function renderFinance(finance) {
      financeDay.max = finance.today;
      if (!financeDay.value) financeDay.value = finance.today;
      const today = finance.days.find(row => row.day === finance.today);
      const net = today ? today.revenue_cents - today.cost_cents : null;
      document.getElementById("finance-summary").textContent = today
        ? `Hôm nay · Thu ${money(today.revenue_cents)} · Chi ${money(today.cost_cents)} · Còn lại ${money(net)} · Thiếu ${money(Math.max(0, finance.target_cents - net))} so với mục tiêu. Nguồn: ${today.source}`
        : `Hôm nay chưa có số liệu đối soát. Mục tiêu còn lại sau chi phí là ${money(finance.target_cents)}/ngày.`;
      const count = finance.days.length;
      const total = finance.days.reduce((sum, row) => sum + row.revenue_cents - row.cost_cents, 0);
      document.getElementById("finance-week").textContent = count
        ? `7 ngày gần đây · Trung bình sau chi phí ${money(total / count)}/ngày có dữ liệu (${count}/7 ngày).`
        : "7 ngày gần đây chưa có số liệu.";
    }
    document.getElementById("finance-form").addEventListener("submit", async event => {
      event.preventDefault();
      const status = document.getElementById("finance-status");
      const cents = id => Math.round(Number(document.getElementById(id).value) * 100);
      try {
        const response = await fetch("/api/finance", {
          method:"PUT", headers:{"Content-Type":"application/json"},
          body: JSON.stringify({day:financeDay.value, revenue_cents:cents("finance-revenue"),
            cost_cents:cents("finance-cost"), source:document.getElementById("finance-source").value})
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        renderFinance(await response.json());
        status.textContent = "Đã lưu số liệu.";
      } catch (error) {
        status.textContent = `Lưu thất bại (${error.message}).`;
      }
    });
    function render(agent) {
      const n = nodes[agent.key];
      const status = String(agent.status || "UNKNOWN").toLowerCase();
      n.pill.className = `pill ${status}`;
      n.pill.querySelector("b").textContent = status.toUpperCase();
      n.status.textContent = status.toUpperCase();
      n.cycles.textContent = number(agent.cycles_survived);
      n.hours.textContent = Number(agent.remaining_hours || 0).toFixed(2);
      n.tokens.textContent = number(agent.total_tokens);
      n.score.textContent = `${number(agent.progress_score)}/100`;
      n.swarm.textContent = `${number(agent.swarm?.active || 0)} / ${number(agent.swarm?.total || 0)}`;
      n.cpu.textContent = `${Number(agent.cpu_percent || 0).toFixed(1)}%`;
      n.ram.textContent = `${Number(agent.memory_mb || 0).toFixed(0)} / ${Number(agent.memory_limit_mb || 0).toFixed(0)} MB`;
      n.duration.textContent = `${Number(agent.last_cycle_duration || 0).toFixed(1)}s`;
      n.cost.textContent = `$${Number(agent.estimated_cost_usd || 0).toFixed(4)}`;
      n.error.textContent = agent.last_error ? `LỖI: ${agent.last_error}` : "";
      n.error.className = agent.last_error ? "runtime-error" : "";
      n.wallet.textContent = agent.wallet_address || "CHUA_TAO";
      n.wallet.title = agent.wallet_address || "CHUA_TAO";
      n.sol.textContent = Number(agent.sol_balance || 0).toFixed(6);
      const activity = agent.activity || {};
      const active = ["model", "tool", "checkpoint"].includes(activity.phase);
      const elapsed = activity.started_at ? Math.max(0, Math.floor((Date.now() - Date.parse(activity.started_at)) / 1000)) : 0;
      n.card.querySelector('[data-field="activity"]').textContent = [
        phase(activity.phase), activity.step ? `Bước ${activity.step}` : "",
        activity.tool || "", active ? `${elapsed} giây từ đầu chu kỳ` : "",
        activity.tokens != null ? `${number(activity.tokens)} token trong chu kỳ` : "",
        !active && agent.next_wakeup ? `Lần kiểm tra dự kiến ${clock(agent.next_wakeup)}` : ""
      ].filter(Boolean).join(" · ");
      n.card.querySelector('[data-field="timeline"]').textContent = (activity.events || []).slice(-6).reverse()
        .map(event => [clock(event.time), phase(event.phase), event.tool].filter(Boolean).join(" · ")).join("\\n");
      const handoff = n.card.querySelector('[data-field="handoff"]');
      handoff.replaceChildren();
      const commit = agent.handoff?.commit;
      if (typeof commit === "string" && /^[0-9a-f]{40}$/.test(commit)) {
        handoff.append(`Checkpoint chu kỳ ${number(agent.handoff.cycle)} · `);
        if (agent.handoff.pushed) {
          const link = document.createElement("a");
          link.href = `https://github.com/HienNguyen174/${agent.key}-survival-agent/commit/${commit}`;
          link.textContent = commit.slice(0, 7);
          handoff.appendChild(link);
        } else handoff.append(commit.slice(0, 7) + " · còn trên máy");
      }
      n.logs.textContent = (agent.logs || []).join("\\n") || "Chưa có log.";
      if (agent.screenshot && agent.screen_version !== n.version) {
        n.version = agent.screen_version;
        n.image.onload = () => { n.image.style.display = "block"; n.empty.style.display = "none"; };
        n.image.onerror = () => { n.image.style.display = "none"; n.empty.style.display = "grid"; };
        n.image.src = agent.screenshot;
      }
      if (!agent.screenshot) {
        n.image.style.display = "none";
        n.empty.style.display = "grid";
      }
    }
    function renderBoard(messages) {
      const root = document.getElementById("board-messages");
      root.innerHTML = "";
      if (!messages.length) {
        const empty = document.createElement("div");
        empty.className = "message";
        empty.innerHTML = "<p>Chưa có thông điệp nội bộ.</p>";
        root.appendChild(empty);
        return;
      }
      messages.slice().reverse().forEach(item => {
        const box = document.createElement("div"); box.className = "message";
        const head = document.createElement("header");
        const sender = document.createElement("strong"); sender.textContent = item.sender || "unknown";
        const time = document.createElement("span"); time.textContent = item.timestamp || "";
        const body = document.createElement("p"); body.textContent = item.message || "";
        head.append(sender, time); box.append(head, body); root.appendChild(box);
      });
    }
    async function refreshBoard() {
      const response = await fetch("/api/board", {cache: "no-store"});
      if (response.ok) renderBoard((await response.json()).messages || []);
    }
    document.getElementById("board-form").addEventListener("submit", async event => {
      event.preventDefault();
      const sender = document.getElementById("board-sender").value.trim();
      const message = document.getElementById("board-message").value.trim();
      if (!sender || !message) return;
      const response = await fetch("/api/board", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({sender,message})});
      if (response.ok) { document.getElementById("board-message").value = ""; await refreshBoard(); }
    });
    async function refresh() {
      try {
        const response = await fetch("/api/state", {cache: "no-store"});
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        data.agents.forEach(render);
        const approvals = document.getElementById("approvals");
        approvals.replaceChildren();
        for (const agent of data.agents) {
          for (const item of agent.approvals || []) {
            const box = document.createElement("article");
            box.className = "message";
            const title = document.createElement("strong");
            title.textContent = agent.name + " · " + item.action;
            box.appendChild(title);
            for (const [label, value] of Object.entries({
              "Nơi gửi": item.destination, "Lý do": item.reason,
              "Bản xem trước": item.preview, "Gói hoặc tệp": item.artifact
            })) {
              if (!value) continue;
              const line = document.createElement("p");
              line.textContent = label + " · " + value;
              box.appendChild(line);
            }
            approvals.appendChild(box);
          }
        }
        const pending = approvals.childElementCount;
        jump.textContent = pending ? `Tới việc cần tôi (${pending})` : "Tới việc cần tôi";
        if (!pending) approvals.textContent = "Chưa có yêu cầu cụ thể từ agent.";
        const root = document.getElementById("opportunities");
        root.replaceChildren();
        for (const agent of data.agents) {
          const heading = document.createElement("h3");
          heading.textContent = agent.name;
          root.appendChild(heading);
          const list = document.createElement("ul");
          for (const item of agent.opportunities || []) {
            const row = document.createElement("li");
            row.textContent = [item.title, item.test, item.budget, item.stop, item.evidence, item.decision].filter(Boolean).join(" · ");
            list.appendChild(row);
          }
          if (list.childElementCount) root.appendChild(list);
          else {
            const empty = document.createElement("p");
            empty.textContent = "Agent chưa ghi cơ hội hoặc thử nghiệm.";
            root.appendChild(empty);
          }
        }
        if (data.finance) renderFinance(data.finance);
        await refreshBoard();
        document.getElementById("updated").textContent = "Đang trực tiếp";
        document.getElementById("generated").textContent = data.generated_at;
      } catch (error) {
        document.getElementById("updated").textContent = "Mất kết nối";
      }
    }
    refresh();
    setInterval(refresh, 3000);
  </script>
</body>
</html>
"""

OFFICE_HTML = """<!doctype html>
<html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Văn phòng 2D · Arena</title>
<style>
*{box-sizing:border-box} body{margin:0;background:#111820;color:#edf1f6;font:16px system-ui,sans-serif} main{max-width:950px;margin:auto;padding:28px 16px} a{color:#a8deff} header{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap} h1{margin:0} #connection{color:#b9c8d6}
.floor{margin-top:20px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px;padding:18px;border:3px solid #526575;border-radius:16px;background:repeating-linear-gradient(0deg,#233540 0 23px,#2b3f4b 23px 24px)}
.station{display:grid;gap:10px;text-align:center;background:#18242e;border:1px solid #526575;border-radius:12px;padding:16px;min-width:0} h2,p{margin:0} .scene{position:relative;height:116px;background:#263945;border-radius:8px;overflow:hidden} .desk{position:absolute;top:35px;left:17%;width:66%;height:53px;background:#a76642;border-bottom:8px solid #704330;border-radius:5px} .screen{position:absolute;top:17px;left:calc(50% - 24px);width:48px;height:35px;border:5px solid #0c151d;background:#718699;border-radius:5px}.chair{position:absolute;top:75px;left:calc(50% - 24px);width:48px;height:34px;background:#526575;border-radius:9px}.person{position:absolute;top:52px;left:calc(50% - 16px);width:32px;height:32px;background:#f1ba91;border:4px solid #35485a;border-radius:50%}.busy .screen{background:#5fe3af;animation:pulse 1.8s infinite alternate}.attention .screen{background:#ffbf70}.details{color:#c8d4e0;overflow-wrap:anywhere}.attention-link[hidden]{display:none}@keyframes pulse{to{opacity:.55}}@media(prefers-reduced-motion:reduce){.busy .screen{animation:none}}@media(max-width:580px){.floor{grid-template-columns:1fr}}
</style></head><body><main><header><h1>Văn phòng 2D</h1><a href="/">Dashboard Arena</a><span id="connection" role="status">Đang kết nối…</span></header>
<div class="floor">
<section class="station" id="deepseek"><h2>DeepSeek</h2><div class="scene" aria-hidden="true"><div class="desk"></div><div class="screen"></div><div class="chair"></div><div class="person"></div></div><strong class="phase">Đang tải…</strong><p class="details"></p><a class="attention-link" href="/#approvals-title" hidden></a><a href="/?agent=deepseek#deepseek">Xem nhật ký</a></section>
<section class="station" id="gemini"><h2>Gemini</h2><div class="scene" aria-hidden="true"><div class="desk"></div><div class="screen"></div><div class="chair"></div><div class="person"></div></div><strong class="phase">Đang tải…</strong><p class="details"></p><a class="attention-link" href="/#approvals-title" hidden></a><a href="/?agent=gemini#gemini">Xem nhật ký</a></section>
</div></main><script>
const phases = {model:"Đang chờ model",tool:"Đang chạy công cụ",checkpoint:"Đang lưu kết quả",waiting:"Chờ chu kỳ tiếp theo",paused:"Đã tạm dừng",budget_exhausted:"Hết hạn mức token",provider_cooldown:"Chờ nhà cung cấp"};
const clock = value => new Date(value).toLocaleTimeString("vi-VN",{timeZone:"Asia/Bangkok"});
const connection = document.querySelector("#connection");
async function refresh() {
  try {
    const response = await fetch("/api/state",{cache:"no-store"});
    if (!response.ok) throw new Error(response.status);
    const state = await response.json();
    for (const agent of state.agents) {
      const card = document.getElementById(agent.key);
      if (!card) continue;
      const activity = agent.activity || {};
      const pending = agent.approvals?.length || 0;
      const busy = ["model","tool","checkpoint"].includes(activity.phase);
      card.classList.toggle("busy",busy);
      card.classList.toggle("attention",pending > 0);
      card.querySelector(".phase").textContent = phases[activity.phase] || "Chưa có trạng thái công việc";
      card.querySelector(".details").textContent = [
        activity.step ? "Bước " + activity.step : "", activity.tool || "",
        activity.tokens != null ? Number(activity.tokens).toLocaleString("vi-VN") + " token trong chu kỳ" : "",
        !busy && agent.next_wakeup ? "Kiểm tra lại lúc " + clock(agent.next_wakeup) : ""
      ].filter(Boolean).join(" · ");
      const link = card.querySelector(".attention-link");
      link.hidden = !pending;
      link.textContent = pending + " yêu cầu cần bạn xử lý";
    }
    connection.textContent = "Trực tiếp · " + clock(state.generated_at) + " Bangkok";
  } catch {
    connection.textContent = "Mất kết nối · đang hiển thị trạng thái gần nhất";
  } finally {
    setTimeout(refresh,3000);
  }
}
refresh();
</script></body></html>"""
