"""FastAPI server: the voice Call Console, the call API and the mock distributor OMS endpoint.

Run:  .venv/bin/uvicorn app.server:app --port 8000      then open http://localhost:8000 in Chrome.

Voice loop (turn-based, hands-free): the browser recognises speech (Web Speech API, or an
audio clip sent to /api/stt for Groq Whisper), posts the text to /api/turn, and speaks the reply with
speechSynthesis. All business rules stay in the same Agent/tools used by the tests and the CLI.
Endpoints are plain `def` so FastAPI runs them in a thread pool (the agent and LLM SDKs are blocking).
"""
from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from functools import lru_cache

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import analytics, config, oms_mock, state
from app.agent import Agent, AgentTurn
from app.data_store import get_store
from app.language import FILLER_LINE, LANGUAGES, LOCALES
from app.llm import LLMError
from app.recommender import compact_brief_for_llm
from app.voice import stt, tts

WEB_DIR = config.BASE_DIR / "web"

app = FastAPI(title="Marico AI Sales Telecaller", version="1.0")
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


class _Call:
    def __init__(self, agent: Agent):
        self.agent = agent
        self.lock = threading.Lock()      # one turn at a time per call (barge-in can double-post)
        self.created = self.touched = time.time()


_calls: OrderedDict[str, _Call] = OrderedDict()
_calls_lock = threading.Lock()


@app.on_event("startup")
def _more_worker_threads() -> None:
    """Each turn blocks a thread while it waits for the LLM, so the default 40 threads would cap parallel turns."""
    import anyio.to_thread
    anyio.to_thread.current_default_thread_limiter().total_tokens = config.WORKER_THREADS


def _make_room() -> bool:
    """Call with _calls_lock held. Clears idle calls, then ended ones (oldest first) if needed.
    A call in progress is never removed. Returns False when every line is busy."""
    now = time.time()
    for cid, c in list(_calls.items()):
        if now - c.touched > config.SESSION_IDLE_S:
            del _calls[cid]
    for cid, c in list(_calls.items()):
        if len(_calls) < config.MAX_LIVE_CALLS:
            break
        if c.agent.session.ended:
            del _calls[cid]
    return len(_calls) < config.MAX_LIVE_CALLS


def _get_call(call_id: str) -> _Call:
    with _calls_lock:
        call = _calls.get(call_id)
        if call:
            call.touched = time.time()
    if not call:
        raise HTTPException(404, f"Unknown call {call_id}. Start a new call.")
    return call


def _turn_json(agent: Agent, turn: AgentTurn) -> dict:
    lang = agent.session.language
    return {"call_id": agent.session.call_id, "text": turn.text, "ended": turn.ended, "error": turn.error,
            "latency_ms": turn.latency_ms, "usage": turn.usage, "tool_trace": turn.tool_trace,
            "state": turn.state or agent.session.snapshot(), "language": lang, "locale": LOCALES.get(lang, "en-IN"),
            "order": agent.session.order.confirmed_order}


@lru_cache(maxsize=1)
def _call_plan() -> dict[str, dict]:
    from app.planner import build_call_plan
    return {row["retailer_id"]: row for row in build_call_plan(get_store())}


# ----------------------------------------------------------------------------- pages & config
@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/dashboard", include_in_schema=False)
def dashboard_page() -> FileResponse:
    return FileResponse(WEB_DIR / "dashboard.html")


@app.get("/api/runs")
def result_runs() -> list[dict]:
    """Result folders the sales dashboard can show (read-only)."""
    return [{"id": r["id"], "label": r["label"]} for r in analytics.runs()]


@app.get("/api/dashboard")
def dashboard(run: str = "live") -> dict:
    """KPIs, distributor dispatch list and field intelligence for one result folder (read-only)."""
    try:
        return analytics.report(run)
    except KeyError as exc:
        raise HTTPException(404, f"Unknown run {run}") from exc


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "sim_date": config.SIM_DATE.isoformat(), "llm_provider": config.LLM_PROVIDER,
            "llm_key_set": bool({"groq": config.GROQ_API_KEY, "gemini": config.GEMINI_API_KEY,
                                 "anthropic": config.ANTHROPIC_API_KEY}.get(config.LLM_PROVIDER)),
            "whisper_stt": stt.available(), "sarvam_tts": tts.available(), "state_backend": config.STATE_BACKEND,
            "active_calls": state.shared().live_calls() if state.shared() else len(_calls)}


@app.get("/api/config")
def ui_config() -> dict:
    return {"languages": LANGUAGES, "locales": LOCALES, "whisper_stt": stt.available(),
            "agent_name": config.AGENT_NAME, "agent_names": {"male": config.AGENT_NAME, "female": config.AGENT_NAME_FEMALE},
            "agent_gender": config.AGENT_GENDER, "sim_date": config.SIM_DATE.isoformat(),
            "default_hindi_script": "devanagari", "fillers": FILLER_LINE,
            "sarvam_tts": tts.available(), "sarvam_languages": list(tts.LANGUAGE_CODES)}


@app.get("/api/retailers")
def retailers() -> list[dict]:
    store, plan = get_store(), _call_plan()
    out = []
    for rid, r in store.retailers.items():
        p = plan.get(rid, {})
        out.append({"retailer_id": rid, "name": r["name"], "city": r["city"], "language": r["language"],
                    "distributor_id": r["distributor_id"], "calling_window": r["calling_window"],
                    "dnc": store.is_dnc(rid), "plan_status": p.get("status"), "priority": p.get("priority"),
                    "call_sequence": p.get("call_sequence"), "reasons": p.get("reasons", "")})
    out.sort(key=lambda x: (x["call_sequence"] is None, x["call_sequence"] or 0, x["retailer_id"]))
    return out


# ----------------------------------------------------------------------------- calls
class StartRequest(BaseModel):
    retailer_id: str = ""
    contact_id: str = ""            # or the number to dial (Synthetic_Contact_ID); identifies the shop uniquely
    hindi_script: str = Field("devanagari", pattern="^(roman|devanagari)$")
    agent_gender: str | None = Field(None, pattern="^(male|female)$")   # gender of the voice the console speaks with


class TurnRequest(BaseModel):
    call_id: str
    text: str = ""
    confidence: float | None = Field(None, ge=0, le=1)
    stt_ms: int | None = Field(None, ge=0)        # time to recognise the retailer's speech (browser-measured)
    turn_id: str | None = Field(None, max_length=64)  # the console numbers its turns; a retried turn is answered
                                                      # from the saved reply and never runs twice


@app.post("/api/call/start")
def start_call(req: StartRequest) -> dict:
    store = get_store()
    if req.contact_id and not req.retailer_id:
        shop = store.retailer_by_contact(req.contact_id.strip())
        if not shop:
            raise HTTPException(404, f"Unknown contact {req.contact_id}")
        req.retailer_id = shop["retailer_id"]
    rid = req.retailer_id.strip().upper()
    if rid not in store.retailers:
        raise HTTPException(404, f"Unknown retailer {rid}")
    shared = state.shared()
    if not shared:
        with _calls_lock:
            if not _make_room():
                raise HTTPException(503, f"All {config.MAX_LIVE_CALLS} lines are busy. Try again in a minute.")
    try:
        agent = Agent(rid, hindi_script=req.hindi_script, agent_gender=req.agent_gender)
    except LLMError as exc:
        raise HTTPException(503, f"LLM not configured: {exc}") from exc
    turn = agent.start()
    if shared:
        shared.save_call(agent.session.call_id, agent)
    else:
        with _calls_lock:
            _calls[agent.session.call_id] = _Call(agent)
    out = _turn_json(agent, turn)
    out["retailer"] = {k: agent.session.retailer[k] for k in ("retailer_id", "name", "city", "language",
                                                             "distributor_id", "calling_window", "segment")}
    out["agent"] = {"name": agent.agent_name, "gender": agent.gender}
    out["brief"] = compact_brief_for_llm(agent.session.brief)
    out["plan"] = _call_plan().get(rid)
    return out


def _with_call(call_id: str, work, turn_id: str | None = None, save: bool = True):
    """Run work(agent) on a call with one turn at a time. Memory mode: the call in this process. Redis mode: the
    call is loaded from Redis under a lock shared by all server processes and saved back with the reply, so the
    next turn (or a retry after a crash) can go to any server."""
    shared = state.shared()
    if not shared:
        call = _get_call(call_id)
        with call.lock:
            return work(call.agent)
    try:
        with shared.call_lock(call_id):
            saved = shared.saved_reply(call_id, turn_id)
            if saved is not None:                     # a retried turn: answer it again, do not run it again
                return saved
            agent = shared.load_call(call_id)
            if agent is None:
                raise HTTPException(404, f"Unknown call {call_id}. Start a new call.")
            out = work(agent)
            if save:
                shared.save_call(call_id, agent, turn_id, out)
            return out
    except state.CallBusy as exc:
        raise HTTPException(409, "The previous turn of this call is still running. Retry shortly.") from exc


@app.post("/api/turn")
def turn(req: TurnRequest) -> dict:
    def work(agent: Agent) -> dict:
        if req.stt_ms is not None:
            agent._log({"event": "stt", "ms": req.stt_ms})
        try:
            result = agent.respond(req.text, stt_confidence=req.confidence)
        except LLMError as exc:                       # configuration errors are reported to the operator
            raise HTTPException(503, str(exc)) from exc
        return _turn_json(agent, result)
    return _with_call(req.call_id, work, req.turn_id)


@app.post("/api/call/{call_id}/hangup")
def hangup(call_id: str) -> dict:
    return _with_call(call_id, lambda agent: {"state": agent.hangup(), "order": agent.session.order.confirmed_order})


@app.get("/api/call/{call_id}/state")
def call_state(call_id: str) -> dict:
    return _with_call(call_id, lambda agent: {
        "state": agent.session.snapshot(), "order": agent.session.order.confirmed_order,
        "totals": agent.totals, "language": agent.session.language}, save=False)


@app.post("/api/stt")
def speech_to_text(audio: UploadFile = File(...), language_hint: str = Form("")) -> dict:
    """Transcribe a clip with Groq Whisper. Without a hint, Whisper detects the language."""
    try:
        return stt.transcribe(audio.file.read(), audio.filename or "turn.webm", language_hint or None)
    except stt.STTError as exc:
        raise HTTPException(503, str(exc)) from exc


class TTSRequest(BaseModel):
    text: str = Field(..., max_length=tts.MAX_CHARS)
    language: str = "Hindi"
    gender: str = Field("female", pattern="^(male|female)$")


@app.post("/api/tts")
def text_to_speech(req: TTSRequest) -> Response:
    """Speak a reply with Sarvam (MP3). The console calls this only where the browser has no voice, or when
    the Sarvam voice is chosen; on an error it falls back to the browser voice or to text."""
    try:
        audio, info = tts.synthesize(req.text, req.language, req.gender)
    except tts.TTSError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return Response(audio, media_type=tts.MIME, headers={
        "X-TTS-Speaker": info["speaker"], "X-TTS-Ms": str(info["ms"]), "X-TTS-Cached": str(info["cached"]).lower(),
        "Cache-Control": "no-store"})


# ----------------------------------------------------------------------------- mock distributor OMS
@app.post("/oms/orders")
def oms_submit(order: dict) -> JSONResponse:
    """Integration contract for a distributor OMS: idempotent on idempotency_key (201 new, 200 duplicate)."""
    res = oms_mock.submit_order(order)
    return JSONResponse(res, status_code=res.get("http_status", 200))


@app.get("/api/orders/{order_id}")
def get_order(order_id: str) -> dict:
    path = config.ORDERS_DIR / f"{order_id}.json"
    if "/" in order_id or ".." in order_id or not path.exists():
        raise HTTPException(404, "Order not found")
    return json.loads(path.read_text(encoding="utf-8"))
