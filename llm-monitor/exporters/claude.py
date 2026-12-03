"""Expose Claude Code session metadata from transcripts as Prometheus metrics.

Reads ~/.claude/projects/<project>/<session>.jsonl (and the session's
<session>/subagents/*.jsonl), tailing each file incrementally, and serves:

  claude_code_session_info{session_id,title,project,models} 1
  claude_code_session_start_timestamp_seconds{session_id}
  claude_code_session_last_activity_timestamp_seconds{session_id}

The title is the one Claude Code gives the session (its ai-title, or a
custom-title if the session was renamed). Grafana joins these onto the OTel
token/cost metrics by session_id.
"""

import json
import os
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(os.environ.get("CLAUDE_PROJECTS_DIR", "/data/projects"))
PORT = int(os.environ.get("PORT", "9465"))
FALLBACK_TITLE_LEN = 60


class FileState:
    """What one transcript file contributes to its session."""

    def __init__(self):
        self.offset = 0
        self.partial = b""
        self.title = None
        self.custom_title = None
        self.first_prompt = None
        self.cwd = None
        self.start = None
        self.last = None
        self.models = set()

    def feed(self, record):
        kind = record.get("type")
        if kind == "ai-title" and record.get("aiTitle"):
            self.title = record["aiTitle"]
        elif kind == "custom-title" and record.get("customTitle"):
            self.custom_title = record["customTitle"]
        if self.cwd is None and record.get("cwd"):
            self.cwd = record["cwd"]
        ts = record.get("timestamp")
        if ts:
            try:
                t = datetime.fromisoformat(ts).timestamp()
            except ValueError:
                t = None
            if t is not None:
                self.start = t if self.start is None else min(self.start, t)
                self.last = t if self.last is None else max(self.last, t)
        msg = record.get("message") or {}
        if kind == "assistant":
            model = msg.get("model")
            if model and not model.startswith("<"):
                self.models.add(model)
        elif kind == "user" and self.first_prompt is None and not record.get("isMeta"):
            text = msg.get("content")
            if isinstance(text, list):
                text = next((b.get("text") for b in text
                             if isinstance(b, dict) and b.get("type") == "text"), None)
            if isinstance(text, str) and text.strip() and not text.lstrip().startswith("<"):
                text = " ".join(text.split())
                self.first_prompt = (text[:FALLBACK_TITLE_LEN] + "…"
                                     if len(text) > FALLBACK_TITLE_LEN else text)


files = {}  # path -> (session_id, is_subagent, FileState)
lock = threading.Lock()


def scan():
    seen = set()
    for project_dir in ROOT.iterdir() if ROOT.is_dir() else []:
        if not project_dir.is_dir():
            continue
        for path in project_dir.glob("*.jsonl"):
            seen.add(path)
            tail(path, path.stem, False)
        for path in project_dir.glob("*/subagents/*.jsonl"):
            seen.add(path)
            tail(path, path.parent.parent.name, True)
    for path in list(files):
        if path not in seen:
            del files[path]


def tail(path, session_id, is_subagent):
    try:
        size = path.stat().st_size
    except OSError:
        return
    entry = files.get(path)
    if entry is None or size < entry[2].offset:  # new or rewritten
        entry = (session_id, is_subagent, FileState())
        files[path] = entry
    state = entry[2]
    if size == state.offset:
        return
    with path.open("rb") as f:
        f.seek(state.offset)
        data = state.partial + f.read(size - state.offset)
    state.offset = size
    lines = data.split(b"\n")
    state.partial = lines.pop()  # incomplete last line, finished on a later read
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            state.feed(record)


def sessions():
    out = {}
    for path, (sid, is_subagent, st) in files.items():
        s = out.setdefault(sid, {"title": None, "custom": None, "prompt": None, "cwd": None,
                                 "project_dir": (path.parents[2] if is_subagent else path.parent).name,
                                 "start": None, "last": None, "models": set()})
        if not is_subagent:
            s["title"] = st.title or s["title"]
            s["custom"] = st.custom_title or s["custom"]
            s["prompt"] = st.first_prompt or s["prompt"]
            s["cwd"] = st.cwd or s["cwd"]
        elif s["cwd"] is None:
            s["cwd"] = st.cwd
        for key, pick in (("start", min), ("last", max)):
            v = getattr(st, key)
            if v is not None:
                s[key] = v if s[key] is None else pick(s[key], v)
        s["models"] |= st.models
    return out


def esc(value):
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def render():
    with lock:
        scan()
        data = sessions()
    info = ["# HELP claude_code_session_info Claude Code session metadata from transcripts.",
            "# TYPE claude_code_session_info gauge"]
    start = ["# HELP claude_code_session_start_timestamp_seconds First transcript record time.",
             "# TYPE claude_code_session_start_timestamp_seconds gauge"]
    last = ["# HELP claude_code_session_last_activity_timestamp_seconds Last transcript record time.",
            "# TYPE claude_code_session_last_activity_timestamp_seconds gauge"]
    for sid, s in sorted(data.items()):
        if s["start"] is None:
            continue
        title = s["custom"] or s["title"] or s["prompt"] or "(untitled)"
        project = Path(s["cwd"]).name if s["cwd"] else s["project_dir"]
        models = ", ".join(sorted(m.removeprefix("claude-") for m in s["models"]))
        info.append(f'claude_code_session_info{{session_id="{esc(sid)}",title="{esc(title)}",'
                    f'project="{esc(project)}",models="{esc(models)}"}} 1')
        start.append(f'claude_code_session_start_timestamp_seconds{{session_id="{esc(sid)}"}} {s["start"]:.3f}')
        last.append(f'claude_code_session_last_activity_timestamp_seconds{{session_id="{esc(sid)}"}} {s["last"]:.3f}')
    return ("\n".join(info + start + last) + "\n").encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?")[0] != "/metrics":
            self.send_error(404)
            return
        body = render()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass  # no per-request logging


if __name__ == "__main__":
    render()  # initial full read, so the first scrape is quick
    print(f"serving {len(files)} transcript files from {ROOT} on :{PORT}", file=sys.stderr, flush=True)
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
