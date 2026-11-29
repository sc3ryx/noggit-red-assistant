"""Noggit Red assistant - local web app.

Chat with the agent in your browser, attach files (up to 1 GB, .zip/.rar
supported) for it to read, unpack, edit, and get the results back in the chat.
Runs at http://127.0.0.1:8000 (localhost only).

Run:  uv run --env-file .env python app.py   (or double-click start_assistant.bat)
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

MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
_page_lock = asyncio.Lock()
_agent_session = None


PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>Noggit Red Assistant</title>
<style>
  :root {
    --bg: #1b1b1f;
    --bg-panel: #202024;
    --bg-panel-2: #26262b;
    --bg-hover: #2c2c32;
    --border: #303036;
    --border-soft: #2a2a30;
    --text: #f2f1ef;
    --text-dim: #9a99a2;
    --text-faint: #6d6c75;
    --accent: #fa5b0f;
    --accent-soft: #ff8205;
    --error: #ff8a80;
    --radius: 16px;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body {
    margin: 0;
    font-family: "Segoe UI", system-ui, sans-serif;
    background: var(--bg);
    color: var(--text);
    display: flex;
    flex-direction: column;
    height: 100vh;
    overflow: hidden;
  }
  ::-webkit-scrollbar { width: 8px; height: 8px; }
  ::-webkit-scrollbar-thumb { background: #38383f; border-radius: 8px; }
  ::-webkit-scrollbar-thumb:hover { background: #45454d; }
  ::-webkit-scrollbar-track { background: transparent; }

  header {
    padding: 14px 22px;
    background: var(--bg-panel);
    border-bottom: 1px solid var(--border-soft);
    display: flex;
    align-items: center;
    gap: 12px;
    animation: fadeDown .4s ease both;
  }
  .logo {
    width: 34px; height: 34px;
    border-radius: 11px;
    background: linear-gradient(135deg, var(--accent) 0%, var(--accent-soft) 100%);
    display: flex; align-items: center; justify-content: center;
    font-weight: 700; font-size: 15px; color: #fff;
    box-shadow: 0 4px 14px rgba(250, 91, 15, .35);
  }
  header h1 { font-size: 15px; margin: 0; font-weight: 600; letter-spacing: .01em; }
  header .status { font-size: 12.5px; color: var(--text-dim); margin-left: auto; transition: opacity .3s; }

  main { flex: 1; display: flex; min-height: 0; }
  #chat { flex: 1; display: flex; flex-direction: column; min-width: 0; }
  #messages { flex: 1; overflow-y: auto; padding: 24px; display: flex; flex-direction: column; gap: 14px; }
  .msg {
    max-width: 76%;
    padding: 12px 16px;
    border-radius: var(--radius);
    white-space: pre-wrap;
    word-break: break-word;
    line-height: 1.5;
    font-size: 14px;
    animation: fadeUp .3s ease both;
  }
  .user {
    align-self: flex-end;
    background: linear-gradient(135deg, #fa5b0f 0%, #ff8205 100%);
    color: #fff;
    border-bottom-right-radius: 6px;
    box-shadow: 0 3px 12px rgba(250, 91, 15, .25);
  }
  .bot {
    align-self: flex-start;
    background: var(--bg-panel);
    border: 1px solid var(--border-soft);
    border-bottom-left-radius: 6px;
  }
  .bot.error { border-color: #5a2620; color: var(--error); }
  .atts { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
  .att {
    font-size: 12.5px;
    display: inline-flex; align-items: center; gap: 6px;
    background: var(--bg-panel-2);
    border: 1px solid var(--border);
    color: var(--text);
    padding: 6px 13px;
    border-radius: 20px;
    text-decoration: none;
    transition: all .18s ease;
  }
  .att::before { content: "\u2193"; color: var(--accent-soft); font-weight: 700; }
  .att:hover { border-color: var(--accent); background: var(--bg-hover); transform: translateY(-1px); }

  .typing { display: inline-flex; gap: 4px; align-items: center; padding: 4px 0; }
  .typing span {
    width: 7px; height: 7px; border-radius: 50%;
    background: var(--text-faint);
    animation: blink 1.2s infinite ease-in-out;
  }
  .typing span:nth-child(2) { animation-delay: .2s; }
  .typing span:nth-child(3) { animation-delay: .4s; }

  #bar {
    border-top: 1px solid var(--border-soft);
    padding: 14px 22px 18px;
    background: var(--bg-panel);
    animation: fadeUp .4s ease both;
  }
  #chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; min-height: 4px; }
  .chip {
    font-size: 12px;
    background: var(--bg-panel-2);
    border: 1px solid var(--border);
    padding: 4px 11px;
    border-radius: 20px;
    color: var(--text-dim);
    animation: fadeUp .25s ease both;
  }
  #row { display: flex; gap: 10px; align-items: flex-end; }
  #input {
    flex: 1;
    resize: none;
    background: var(--bg-panel-2);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 12px 16px;
    font: inherit;
    font-size: 14px;
    max-height: 140px;
    transition: border-color .2s ease, box-shadow .2s ease;
  }
  #input:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px rgba(250, 91, 15, .15); }
  #input::placeholder { color: var(--text-faint); }
  button {
    border: none;
    border-radius: 14px;
    padding: 12px 20px;
    font: inherit;
    font-size: 14px;
    cursor: pointer;
    font-weight: 600;
    transition: all .18s ease;
  }
  button:disabled { opacity: .45; cursor: default; transform: none !important; }
  #send {
    background: linear-gradient(135deg, var(--accent) 0%, var(--accent-soft) 100%);
    color: #fff;
    box-shadow: 0 3px 12px rgba(250, 91, 15, .25);
  }
  #send:hover:not(:disabled) { transform: translateY(-1px); box-shadow: 0 5px 16px rgba(250, 91, 15, .4); }
  #send:active:not(:disabled) { transform: translateY(0); }
  #attach { background: var(--bg-panel-2); color: var(--text); border: 1px solid var(--border); font-weight: 500; }
  #attach:hover { background: var(--bg-hover); border-color: #3d3d44; }

  #sidebar {
    width: 260px;
    border-left: 1px solid var(--border-soft);
    background: var(--bg-panel);
    overflow-y: auto;
    padding: 18px 16px;
    animation: fadeRight .4s ease both;
  }
  #sidebar h2 {
    font-size: 12px;
    margin: 0 0 12px;
    color: var(--text-faint);
    text-transform: uppercase;
    letter-spacing: .08em;
    font-weight: 600;
  }
  #files { display: flex; flex-direction: column; gap: 8px; }
  .file {
    display: flex; align-items: center; gap: 8px;
    background: var(--bg-panel-2);
    border: 1px solid var(--border-soft);
    border-radius: 12px;
    padding: 9px 12px;
    font-size: 13px;
    transition: all .18s ease;
    animation: fadeUp .3s ease both;
  }
  .file:hover { background: var(--bg-hover); border-color: var(--border); }
  .file a {
    color: var(--text);
    text-decoration: none;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    flex: 1;
  }
  .file a:hover { color: var(--accent-soft); }
  .file .size { color: var(--text-faint); font-size: 11px; }
  .empty { color: var(--text-faint); font-size: 12.5px; }

  @keyframes fadeUp { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: none; } }
  @keyframes fadeDown { from { opacity: 0; transform: translateY(-8px); } to { opacity: 1; transform: none; } }
  @keyframes fadeRight { from { opacity: 0; transform: translateX(8px); } to { opacity: 1; transform: none; } }
  @keyframes blink { 0%, 70%, 100% { opacity: .25; } 35% { opacity: 1; } }

  @media (max-width: 860px) { #sidebar { display: none; } }
</style>
</head>
<body>
<header>
  <div class="logo">N</div>
  <h1>Noggit Red Ассистент</h1>
  <span class="status" id="status"></span>
</header>
<main>
  <section id="chat">
    <div id="messages"></div>
    <div id="bar">
      <div id="chips"></div>
      <div id="row">
        <button id="attach" title="Прикрепить файлы">+ Файлы</button>
        <input type="file" id="fileinput" multiple hidden>
        <textarea id="input" rows="1" placeholder="Спросите о Noggit Red... (Enter — отправить, Shift+Enter — новая строка)"></textarea>
        <button id="send">Отправить</button>
      </div>
    </div>
  </section>
  <aside id="sidebar">
    <h2>Файлы рабочей папки</h2>
    <div id="files"></div>
  </aside>
</main>

<script>
const messagesEl = document.getElementById('messages');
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
  if (cls === 'bot' && text.includes('<span')) { div.innerHTML = text; }
  else { div.textContent = text; }
  messagesEl.appendChild(div);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return div;
}

function addAttachments(div, names) {
  if (!names || !names.length) return;
  const wrap = document.createElement('div');
  wrap.className = 'atts';
  for (const n of names) {
    const a = document.createElement('a');
    a.className = 'att';
    a.href = '/api/download/' + encodeURIComponent(n);
    a.download = n;
    a.textContent = n;
    wrap.appendChild(a);
  }
  div.appendChild(wrap);
}

async function refreshFiles() {
  const r = await fetch('/api/files');
  const files = await r.json();
  filesEl.innerHTML = '';
  if (!files.length) {
    filesEl.innerHTML = '<span class="empty">Файлов пока нет.</span>';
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
    s.textContent = f.size_bytes + ' Б';
    d.appendChild(a);
    d.appendChild(s);
    filesEl.appendChild(d);
  }
}

attach.onclick = () => fileinput.click();
fileinput.onchange = async () => {
  status.textContent = 'Загрузка...';
  for (const f of fileinput.files) {
    const fd = new FormData();
    fd.append('file', f);
    const r = await fetch('/api/upload', { method: 'POST', body: fd });
    if (r.ok) { pending.push(f.name); }
    else { const e = await r.json().catch(() => ({})); addMsg('Ошибка загрузки: ' + (e.error || f.name), 'bot error'); }
  }
  fileinput.value = '';
  chips.innerHTML = '';
  pending.forEach(n => { const c = document.createElement('span'); c.className = 'chip'; c.textContent = n; chips.appendChild(c); });
  status.textContent = '';
  refreshFiles();
};

async function doSend() {
  const text = input.value.trim();
  if (!text && !pending.length) return;
  const shown = pending.length ? text + '\n[прикреплено: ' + pending.join(', ') + ']' : text;
  addMsg(shown, 'user');
  input.value = '';
  input.style.height = 'auto';
  chips.innerHTML = '';
  pending = [];
  send.disabled = true;
  status.textContent = 'Агент думает... (локальная модель может думать долго)';
  const bot = addMsg('<span class="typing"><span></span><span></span><span></span></span>', 'bot');
  try {
    const r = await fetch('/api/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: text })
    });
    const data = await r.json();
    if (!r.ok) { bot.className = 'msg bot error'; bot.textContent = data.error || 'Ошибка запроса'; }
    else {
      bot.textContent = data.reply || '(пустой ответ)';
      addAttachments(bot, data.attachments);
    }
  } catch (e) {
    bot.className = 'msg bot error';
    bot.textContent = 'Ошибка соединения: ' + e;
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
  input.style.height = Math.min(140, input.scrollHeight) + 'px';
});

refreshFiles();
addMsg("Привет! Я ассистент по редактору карт Noggit Red. Прикрепите файлы кнопкой \"+ Файлы\" (zip/rar до 1 ГБ), а затем попросите их распаковать, прочитать или изменить — я могу менять рельеф и объекты в файлах карт (ADT). Изменённые файлы вернутся кнопками прямо в чате.", 'bot');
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
    target = WORKSPACE_DIR / filename
    written = 0
    try:
        with open(target, "wb") as out:
            while chunk := await upload_obj.read(1024 * 1024):
                written += len(chunk)
                out.write(chunk)
                if written > MAX_UPLOAD_BYTES:
                    out.close()
                    target.unlink(missing_ok=True)
                    return JSONResponse({"error": "file larger than 1 GB"}, status_code=413)
    except Exception:
        target.unlink(missing_ok=True)
        return JSONResponse({"error": "upload failed"}, status_code=500)
    return JSONResponse({"saved": filename, "size": written})


def _snapshot() -> dict[str, float]:
    return {f["name"]: f["size_bytes"] for f in list_files()}


async def chat(request: Request) -> JSONResponse:
    global _agent_session
    body = await request.json()
    message = (body.get("message") or "").strip()
    async with _page_lock:
        try:
            if _agent_session is None:
                _agent_session = await main.agent.start_session()
            before = _snapshot()
            attachments_now = [f["name"] for f in list_files()]
            full_message = message
            if attachments_now:
                full_message = (
                    message
                    + f"\n\n(Workspace files currently present: {', '.join(attachments_now)})"
                )
            state = await _agent_session.run(full_message)
            if state.__class__.__name__ == "Completed":
                after = _snapshot()
                changed = [n for n in after if before.get(n) != after[n]]
                return JSONResponse({"reply": state.text, "attachments": changed})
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
