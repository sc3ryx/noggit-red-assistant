"""Noggit Red assistant - local web app.

Chat with the agent in your browser, attach files for it to read and edit,
then download the results. Runs at http://127.0.0.1:8000 (localhost only).

Run:  uv run --env-file .env python app.py
"""

import asyncio
import threading
import webbrowser

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.routing import Route

import main
from workspace_tools import WORKSPACE_DIR, list_files

_page_lock = asyncio.Lock()
_agent_session = None


PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>Noggit Red Assistant</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: "Segoe UI", system-ui, sans-serif; background: #14171c; color: #e8e8e8; height: 100vh; display: flex; flex-direction: column; }
  header { padding: 10px 18px; background: #1b2027; border-bottom: 1px solid #2a313b; display: flex; align-items: center; gap: 10px; }
  header h1 { font-size: 15px; margin: 0; font-weight: 600; }
  header .status { font-size: 12px; color: #8b96a5; margin-left: auto; }
  main { flex: 1; display: flex; min-height: 0; }
  #chat { flex: 1; display: flex; flex-direction: column; min-width: 0; }
  #messages { flex: 1; overflow-y: auto; padding: 18px; display: flex; flex-direction: column; gap: 12px; }
  .msg { max-width: 78%; padding: 10px 14px; border-radius: 12px; white-space: pre-wrap; word-break: break-word; line-height: 1.45; font-size: 14px; }
  .user { align-self: flex-end; background: #2b5278; }
  .bot { align-self: flex-start; background: #232a33; }
  .bot.error { background: #4b2626; }
  #bar { border-top: 1px solid #2a313b; padding: 12px 18px; background: #1b2027; }
  #chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; min-height: 4px; }
  .chip { font-size: 12px; background: #2a313b; padding: 3px 9px; border-radius: 20px; color: #aeb9c6; }
  #row { display: flex; gap: 10px; align-items: flex-end; }
  #input { flex: 1; resize: none; background: #12151a; color: #e8e8e8; border: 1px solid #2a313b; border-radius: 10px; padding: 10px 12px; font: inherit; font-size: 14px; max-height: 130px; }
  #input:focus { outline: none; border-color: #3d6a9e; }
  button { background: #2b5278; color: #fff; border: none; border-radius: 10px; padding: 10px 18px; font: inherit; font-size: 14px; cursor: pointer; }
  button:disabled { opacity: .5; cursor: default; }
  #attach { background: #232a33; }
  #sidebar { width: 250px; border-left: 1px solid #2a313b; background: #1b2027; overflow-y: auto; padding: 14px; }
  #sidebar h2 { font-size: 13px; margin: 0 0 10px; color: #8b96a5; text-transform: uppercase; letter-spacing: .06em; }
  #files { display: flex; flex-direction: column; gap: 6px; }
  .file { display: flex; align-items: center; gap: 8px; background: #232a33; border-radius: 8px; padding: 8px 10px; font-size: 13px; }
  .file a { color: #7db3e8; text-decoration: none; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; }
  .file a:hover { text-decoration: underline; }
  .file .size { color: #66707d; font-size: 11px; }
  .empty { color: #66707d; font-size: 12px; }
</style>
</head>
<body>
<header><h1>Noggit Red Assistant</h1><span class="status" id="status"></span></header>
<main>
  <section id="chat">
    <div id="messages"></div>
    <div id="bar">
      <div id="chips"></div>
      <div id="row">
        <button id="attach" title="Attach files">+ Files</button>
        <input type="file" id="fileinput" multiple hidden>
        <textarea id="input" rows="1" placeholder="Ask about Noggit Red... (Enter - send, Shift+Enter - new line)"></textarea>
        <button id="send">Send</button>
      </div>
    </div>
  </section>
  <aside id="sidebar">
    <h2>Files</h2>
    <div id="files"><span class="empty">No files yet.</span></div>
  </aside>
</main>
<script>
const messages = document.getElementById('messages');
const input = document.getElementById('input');
const send = document.getElementById('send');
const attach = document.getElementById('attach');
const fileinput = document.getElementById('fileinput');
const chips = document.getElementById('chips');
const filesEl = document.getElementById('files');
const status = document.getElementById('status');
let pending = [];

function addMsg(text, cls) {
  const div = document.createElement('div');
  div.className = 'msg ' + cls;
  div.textContent = text;
  messages.appendChild(div);
  messages.scrollTop = messages.scrollHeight;
  return div;
}

async function refreshFiles() {
  const r = await fetch('/api/files');
  const files = await r.json();
  filesEl.innerHTML = '';
  if (!files.length) {
    filesEl.innerHTML = '<span class="empty">No files yet.</span>';
    return;
  }
  for (const f of files) {
    const d = document.createElement('div');
    d.className = 'file';
    const a = document.createElement('a');
    a.href = '/api/download/' + encodeURIComponent(f.name);
    a.textContent = f.name;
    a.download = f.name;
    const s = document.createElement('span');
    s.className = 'size';
    s.textContent = f.size_bytes + ' B';
    d.appendChild(a);
    d.appendChild(s);
    filesEl.appendChild(d);
  }
}

attach.onclick = () => fileinput.click();
fileinput.onchange = async () => {
  for (const f of fileinput.files) {
    const fd = new FormData();
    fd.append('file', f);
    const r = await fetch('/api/upload', { method: 'POST', body: fd });
    if (r.ok) { pending.push(f.name); }
    else { const e = await r.json().catch(() => ({})); addMsg('Upload failed: ' + (e.error || f.name), 'bot error'); }
  }
  fileinput.value = '';
  chips.innerHTML = '';
  pending.forEach(n => { const c = document.createElement('span'); c.className = 'chip'; c.textContent = n; chips.appendChild(c); });
  refreshFiles();
};

async function doSend() {
  const text = input.value.trim();
  if (!text && !pending.length) return;
  const shown = pending.length ? text + '\\n[attached: ' + pending.join(', ') + ']' : text;
  addMsg(shown, 'user');
  input.value = '';
  chips.innerHTML = '';
  pending = [];
  send.disabled = true;
  status.textContent = 'agent is thinking... (local model may take a while)';
  const bot = addMsg('', 'bot');
  try {
    const r = await fetch('/api/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: text })
    });
    const data = await r.json();
    if (!r.ok) { bot.className = 'msg bot error'; bot.textContent = data.error || 'Request failed'; }
    else { bot.textContent = data.reply || '(empty reply)'; }
  } catch (e) {
    bot.className = 'msg bot error';
    bot.textContent = 'Connection error: ' + e;
  }
  send.disabled = false;
  status.textContent = '';
  refreshFiles();
}

send.onclick = doSend;
input.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); doSend(); }
});
input.addEventListener('input', () => {
  input.style.height = 'auto';
  input.style.height = Math.min(130, input.scrollHeight) + 'px';
});

refreshFiles();
addMsg("Hi! I am your Noggit Red map-editing assistant. Attach files with '+ Files', then ask me to read or edit them.", 'bot');
</script>
</body>
</html>"""


async def index(request: Request) -> HTMLResponse:
    return HTMLResponse(PAGE)


async def upload(request: Request) -> JSONResponse:
    form = await request.form()
    upload_obj = form.get("file")
    if upload_obj is None or not hasattr(upload_obj, "filename"):
        return JSONResponse({"error": "no file in request"}, status_code=400)
    filename = upload_obj.filename.replace("\\", "/").split("/")[-1] or "file.bin"
    content = await upload_obj.read()
    if len(content) > 10 * 1024 * 1024:
        return JSONResponse({"error": "file too large (max 10 MB)"}, status_code=400)
    (WORKSPACE_DIR / filename).write_bytes(content)
    return JSONResponse({"saved": [filename]})


async def chat(request: Request) -> JSONResponse:
    global _agent_session
    body = await request.json()
    message = (body.get("message") or "").strip()
    async with _page_lock:
        try:
            if _agent_session is None:
                _agent_session = await main.agent.start_session()
            attachments = [f["name"] for f in list_files()]
            full_message = message
            if attachments:
                full_message = (
                    message
                    + f"\n\n(Workspace files currently present: {', '.join(attachments)})"
                )
            state = await _agent_session.run(full_message)
            if state.__class__.__name__ == "Completed":
                return JSONResponse({"reply": state.text})
            return JSONResponse(
                {"error": f"Agent turn did not complete: {state.__class__.__name__}"},
                status_code=502,
            )
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)


async def files(request: Request) -> JSONResponse:
    return JSONResponse(list_files())


async def download(request: Request) -> FileResponse | JSONResponse:
    from workspace_tools import resolve_in_workspace

    name = request.path_params["name"]
    try:
        target = resolve_in_workspace(name)
    except Exception:
        return JSONResponse({"error": "invalid path"}, status_code=400)
    if not target.is_file():
        return JSONResponse({"error": "file not found"}, status_code=404)
    return FileResponse(target, filename=target.name)


def open_browser() -> None:
    webbrowser.open("http://127.0.0.1:8000")


app = Starlette(
    routes=[
        Route("/", index),
        Route("/api/upload", upload, methods=["POST"]),
        Route("/api/chat", chat, methods=["POST"]),
        Route("/api/files", files),
        Route("/api/download/{name:path}", download),
    ],
)


if __name__ == "__main__":
    import uvicorn

    threading.Timer(1.2, open_browser).start()
    print("Noggit Red Assistant: http://127.0.0.1:8000  (Ctrl+C to stop)")
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
