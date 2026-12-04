"""Noggit Red assistant - local web app.

Chat with the agent in your browser, attach files (up to 1 GB, .zip/.rar
supported) for it to read, unpack, edit, and get the results back in the chat.
Runs at http://127.0.0.1:8000 (localhost only).

Run:  uv run --env-file .env python app.py   (or double-click start_assistant.bat)
"""

import asyncio
import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import shutil
import subprocess
import zipfile
import re
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

import chat_store
import knowledge_refresh
import adt_synth
import crash_tools as crash_tools_mod
import knowledge_tools
import vision_tools
import main
import paths_tools
import quota
import workspace_tools
from workspace_tools import WORKSPACE_DIR, auto_unpack, list_backups, list_files, restore_backup

MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
_page_lock = asyncio.Lock()
_agent_sessions: dict[str, object] = {}
_ACTIVE_RUNS: set[str] = set()
_CHAT_TOOL_LOG: dict[str, list[str]] = {}


PAGE = r"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>Noggit Red Assistant</title>
<link rel="icon" type="image/png" href="/favicon">
<style>
  :root {
    --bg: #1a1a1e;
    --bg-panel: #17171b;
    --bg-panel-2: #27272b;
    --bg-hover: #2c2c31;
    --border: #26262b;
    --border-soft: #222226;
    --text: #f2f1ef;
    --text-dim: #9a99a2;
    --text-faint: #6d6c75;
    --accent: #e0524d;
    --accent-soft: #f2837d;
    --error: #ff8a80;
    --radius: 16px;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body {
    margin: 0;
    font-family: "Segoe UI", system-ui, sans-serif;
    font-size: 16px;
    background: var(--bg);
    color: var(--text);
    display: flex;
    flex-direction: column;
    height: 100vh;
    overflow: hidden;
  }
  ::-webkit-scrollbar { width: 8px; height: 8px; }
  ::-webkit-scrollbar-thumb { background: #2a2a30; border-radius: 8px; }
  ::-webkit-scrollbar-thumb:hover { background: #3a3a41; }
  ::-webkit-scrollbar-track { background: transparent; }

  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 2px 4px 12px;
    border-bottom: 1px solid var(--border-soft);
  }
  .brand-name { font-size: 14px; font-weight: 600; letter-spacing: .01em; }
  .brand-name .red-word {
    color: var(--accent-soft);
    animation: redPulseText 2.8s ease-in-out infinite;
  }
  @keyframes redPulseText {
    0%, 100% { text-shadow: 0 0 4px rgba(224, 82, 77, .25); }
    50% { text-shadow: 0 0 12px rgba(224, 82, 77, .6); }
  }
  .logo {
    width: 30px; height: 30px;
    border-radius: 9px;
    background: linear-gradient(135deg, var(--accent) 0%, var(--accent-soft) 100%);
    display: flex; align-items: center; justify-content: center;
    font-weight: 700; font-size: 14px; color: #fff;
    box-shadow: 0 4px 14px rgba(224, 82, 77, .35);
    flex: none;
  }
  #busywarn { font-size: 12.5px; color: var(--accent-soft); display: block; padding: 8px 6px 0; min-height: 18px; }
  #busywarn[hidden] { display: none; }
  #status { font-size: 12.5px; color: var(--text-dim); display: block; padding: 8px 6px 2px; min-height: 18px; }
  #bk-body { overflow: auto; padding: 18px; }
  #bk-list .empty { display: block; padding: 26px 8px; text-align: center; line-height: 1.65; font-size: 13px; }

  main { flex: 1; display: flex; min-height: 0; }
  #chat { flex: 1; display: flex; flex-direction: column; min-width: 0; position: relative; }
  #messages { flex: 1; overflow-y: auto; padding: 24px; display: flex; flex-direction: column; align-items: center; gap: 14px; scroll-behavior: smooth; }
  .msg {
    max-width: min(760px, 88%);
    padding: 12px 16px;
    border-radius: var(--radius);
    word-break: break-word;
    line-height: 1.6;
    font-size: 16px;
    letter-spacing: .005em;
    animation: fadeUp .3s ease both;
    margin-bottom: 12px;
  }
  .msg p { margin: 0 0 10px; }
  .msg p:last-child { margin-bottom: 0; }
  .msg ul { margin: 4px 0 10px; padding-left: 22px; }
  .msg ul:last-child { margin-bottom: 0; }
  .msg li { margin: 4px 0; }
  .resp-time { display: block; margin-top: 10px; font-size: 12.5px; color: var(--text-faint); letter-spacing: .02em; }
  .think { margin: 2px 0 10px; width: fit-content; max-width: 100%; border: 1px solid var(--border); border-radius: 12px; background: rgba(255,255,255,.025); overflow: hidden; }
  .think-head {
    display: flex; align-items: center; gap: 8px;
    padding: 6px 12px; background: none; border: none; cursor: pointer;
    font-family: inherit; font-size: 13px; color: var(--text-dim); text-align: left;
    transition: color .2s ease, background .2s ease;
  }
  .think-head:hover { color: var(--text); background: rgba(255,255,255,.02); }
  .think-head .chev { display: inline-block; font-size: 11px; color: var(--text-faint); transition: transform .25s ease; }
  .think.open .chev { transform: rotate(90deg); }
  .think-body { display: none; padding: 2px 14px 12px; font-size: 13.5px; line-height: 1.55; color: var(--text-dim); max-width: 460px; }
  .think.open .think-body { display: block; animation: fadeUp .3s ease both; }
  .think-item { display: flex; gap: 10px; padding: 2px 0; }
  .think-item .ts { color: var(--accent-soft); min-width: 56px; font-variant-numeric: tabular-nums; font-size: 12.5px; flex: none; }
  .msg code {
    background: #141417;
    border: 1px solid var(--border-soft);
    padding: 1px 6px;
    border-radius: 6px;
    font-size: 13.5px;
  }
  .msg b { color: #fff; font-weight: 700; }
  .reply-body { animation: fadeIn .35s ease both; }
  .user {
    align-self: flex-end;
    margin-left: calc(max(24px, calc((100% - min(760px, 88%)) / 2)) + 56px);
    margin-right: max(24px, calc((100% - min(760px, 88%)) / 2));
    background: var(--bg-panel-2);
    border: none;
    border-radius: 18px;
  }
  .bot {
    align-self: flex-start;
    margin-left: max(24px, calc((100% - min(760px, 88%)) / 2));
    background: transparent;
    border: none;
    padding: 2px 0;
  }
  .bot.error {
    border: 1px solid rgba(224, 82, 77, .38);
    border-left: 3px solid var(--accent);
    border-radius: 14px;
    background: rgba(224, 82, 77, .07);
    padding: 12px 16px;
  }
  .err-head {
    display: flex; align-items: center; gap: 8px;
    font-size: 11.5px; font-weight: 700; color: var(--error);
    text-transform: uppercase; letter-spacing: .07em;
    margin-bottom: 6px;
  }
  .err-head svg { flex: none; }
  .err-body { color: var(--text); font-size: 14.5px; line-height: 1.55; }
  .atts { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; max-width: 100%; }
  .att {
    font-size: 12.5px;
    display: inline-flex; align-items: center; gap: 6px;
    max-width: 100%;
    background: var(--bg-panel-2);
    border: 2px solid rgba(224, 82, 77, .55);
    animation: redPulse 2.8s ease-in-out infinite;
    color: var(--text);
    padding: 6px 13px;
    border-radius: 20px;
    text-decoration: none;
    cursor: pointer;
    transition: all .18s ease;
  }
  .att::before { content: "↓"; color: var(--accent-soft); font-weight: 700; }
  .att:hover { border-color: var(--accent); background: var(--bg-hover); transform: translateY(-1px); }
  .att .sz { color: var(--accent-soft); font-size: 11.5px; flex: none; }
  .att .name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .att .ico { font-size: 14px; line-height: 1; display: inline-flex; flex: none; }
  .ico-svg { flex: none; display: inline-block; vertical-align: -3.5px; }
  .chip .ico-svg { vertical-align: -3.5px; }
  .chip-x {
    margin-left: 6px; background: transparent; border: none; cursor: pointer;
    color: var(--accent-soft); font-weight: 700; font-size: 12px; line-height: 1;
    padding: 1px 5px; border-radius: 8px; transition: all .15s ease;
    text-shadow: 0 0 6px rgba(224, 82, 77, .45);
  }
  .chip-x:hover { color: var(--accent-soft); background: var(--bg-hover); }
  .att.has-thumb::before { display: none; }
  .att img.thumb {
    width: 22px; height: 22px;
    border-radius: 7px;
    object-fit: cover;
    border: 1px solid var(--border);
    flex: none;
  }
  .inline-svg {
    display: block;
    max-width: 100%;
    max-height: 420px;
    margin-top: 10px;
    border-radius: 12px;
    background: #fff;
    border: 1px solid var(--border-soft);
  }
  .file img.thumb { width: 36px; height: 36px; border-radius: 9px; object-fit: cover; border: 1px solid var(--border); flex: none; background: var(--bg-hover); }
  .exp-row img.thumb { width: 26px; height: 26px; border-radius: 7px; object-fit: cover; border: 1px solid var(--border); flex: none; background: var(--bg-hover); }
  .file .ico { font-size: 15px; flex: none; }

  .typing { display: inline-flex; gap: 4px; align-items: center; padding: 2px 0 4px; }
  .typing span {
    width: 7px; height: 7px; border-radius: 50%;
    background: var(--text-faint);
    animation: blink 1.2s infinite ease-in-out;
  }
  .typing span:nth-child(2) { animation-delay: .2s; }
  .typing span:nth-child(3) { animation-delay: .4s; }
  .working { display: inline-flex; align-items: center; gap: 12px; padding: 2px 0 4px; }
  .working .spin {
    width: 16px;
    height: 16px;
    flex: none;
    border-radius: 5px;
    background: linear-gradient(135deg, var(--accent) 0%, var(--accent-soft) 100%);
    box-shadow: 0 0 12px rgba(224, 82, 77, .45);
    animation: spinbox 1.4s cubic-bezier(.65, .05, .35, .95) infinite;
  }
  .working .txt {
    font-size: 14px;
    font-weight: 600;
    background: linear-gradient(90deg, var(--text-faint) 25%, var(--accent-soft) 50%, var(--text-faint) 75%);
    background-size: 200% 100%;
    -webkit-background-clip: text;
    background-clip: text;
    color: transparent;
    animation: shimmer 1.8s linear infinite;
  }

  #bar {
    padding: 10px 22px 18px;
    background: var(--bg);
    animation: fadeUp .4s ease both;
  }
  #bar-inner { max-width: 820px; margin: 0 auto; position: relative; }

  #chatlist {
    width: 264px;
    flex: none;
    border-right: 1px solid var(--border-soft);
    background: var(--bg-panel);
    display: flex;
    flex-direction: column;
    gap: 10px;
    padding: 14px 12px;
    animation: fadeRight .4s ease both;
  }
  #modelbox { position: relative; width: 100%; margin-bottom: 2px; }
  #model-btn {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    width: 100%;
    background: var(--bg-panel-2); color: var(--text);
    border: 2px solid rgba(224, 82, 77, .55); border-radius: 12px;
    animation: redPulse 2.8s ease-in-out infinite;
    padding: 9px 12px; font: inherit; font-size: 13px;
    cursor: pointer; transition: border-color .2s ease, background .2s ease;
  }
  #model-btn:hover { border-color: rgba(224, 82, 77, .75); }
  #model-btn svg { flex: none; color: var(--text-dim); transition: transform .2s ease; }
  #modelbox.open #model-btn svg { transform: rotate(180deg); }
  #model-cur { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  #model-menu {
    position: absolute; top: calc(100% + 6px); left: 0; right: 0;
    background: var(--bg-panel-2); border: 2px solid rgba(224, 82, 77, .55);
    border-radius: 12px; box-shadow: 0 12px 34px rgba(0, 0, 0, .45);
    padding: 6px; display: flex; flex-direction: column; gap: 3px;
    z-index: 55; max-height: 260px; overflow-y: auto;
    animation: fadeUp .18s ease both;
  }
  #model-menu[hidden] { display: none; }
  #model-menu button {
    display: flex; flex-direction: column; align-items: flex-start; gap: 2px;
    text-align: left; width: 100%;
    background: transparent; color: var(--text);
    border: none; border-radius: 10px; padding: 9px 12px;
    font: inherit; font-size: 12.5px; cursor: pointer;
    transition: background .15s ease;
  }
  #model-menu button:hover { background: var(--bg-hover); }
  #model-menu button.sel { background: rgba(224, 82, 77, .16); color: var(--accent-soft); }
  .m-sub { font-size: 10.5px; font-weight: 400; color: var(--text-faint); }
  #model-menu button.sel .m-sub { color: var(--accent-soft); }
  #backendbox { position: relative; width: 100%; margin-bottom: 2px; }
  #backend-btn {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    width: 100%;
    background: var(--bg-panel-2); color: var(--text);
    border: 2px solid rgba(224, 82, 77, .55); border-radius: 12px;
    animation: redPulse 2.8s ease-in-out infinite;
    padding: 9px 12px; font: inherit; font-size: 13px;
    cursor: pointer; transition: border-color .2s ease, background .2s ease;
  }
  #backend-btn:hover { border-color: rgba(224, 82, 77, .75); }
  #backend-btn svg { flex: none; color: var(--text-dim); transition: transform .2s ease; }
  #backendbox.open #backend-btn svg { transform: rotate(180deg); }
  #backend-cur { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  #backend-menu {
    position: absolute; top: calc(100% + 6px); left: 0; right: 0;
    background: var(--bg-panel-2); border: 2px solid rgba(224, 82, 77, .55);
    border-radius: 12px; box-shadow: 0 12px 34px rgba(0, 0, 0, .45);
    padding: 6px; display: flex; flex-direction: column; gap: 3px;
    z-index: 55;
    animation: fadeUp .18s ease both;
  }
  #backend-menu[hidden] { display: none; }
  #backend-menu button.be-opt {
    display: flex; flex-direction: column; align-items: flex-start; gap: 2px;
    text-align: left; width: 100%;
    background: transparent; color: var(--text);
    border: none; border-radius: 10px; padding: 9px 12px;
    font: inherit; font-size: 12.5px; cursor: pointer;
    transition: background .15s ease;
  }
  #backend-menu button.be-opt:hover { background: var(--bg-hover); }
  #backend-menu button.be-opt.sel { background: rgba(224, 82, 77, .16); color: var(--accent-soft); }
  #backend-menu button.be-opt.sel .m-sub { color: var(--accent-soft); }
  #groq-keyrow, #gemini-keyrow, #cf-keyrow { display: flex; gap: 6px; padding: 8px 6px 4px; border-top: 1px solid var(--border); margin-top: 4px; }
  #groq-key, #gemini-key, #cf-key, #cf-account {
    flex: 1; min-width: 0;
    background: var(--bg); border: 1px solid var(--border); border-radius: 8px;
    color: var(--text); padding: 7px 9px; font: inherit; font-size: 12px;
    outline: none; transition: border-color .2s ease;
  }
  #groq-key:focus, #gemini-key:focus, #cf-key:focus, #cf-account:focus { border-color: rgba(224, 82, 77, .6); }
  #groq-save, #gemini-save, #cf-save {
    flex: none;
    background: rgba(224, 82, 77, .16); color: var(--accent-soft);
    border: 1px solid rgba(224, 82, 77, .45); border-radius: 8px;
    padding: 7px 10px; font: inherit; font-size: 12px; cursor: pointer;
    transition: background .15s ease, border-color .15s ease;
  }
  #groq-save:hover, #gemini-save:hover, #cf-save:hover { background: rgba(224, 82, 77, .26); border-color: rgba(224, 82, 77, .7); }
  #groq-hint, #gemini-hint, #cf-hint { padding: 2px 8px 6px; font-size: 10.5px; color: var(--text-faint); }
  #upring {
    position: fixed; right: 26px; bottom: 140px;
    width: 58px; height: 58px; z-index: 95;
    background: var(--bg-panel-2);
    border-radius: 50%;
    display: flex; align-items: center; justify-content: center;
    box-shadow: 0 8px 24px rgba(0, 0, 0, .4);
    animation: fadeUp .18s ease both;
  }
  #upring[hidden] { display: none; }
  #upring svg { position: absolute; inset: 0; width: 100%; height: 100%; transform: rotate(-90deg); }
  #upring .up-bg { fill: none; stroke: var(--border); stroke-width: 4; }
  #upring .up-fg {
    fill: none; stroke: rgb(224, 82, 77); stroke-width: 4; stroke-linecap: round;
    stroke-dasharray: 119.4; stroke-dashoffset: 119.4;
    transition: stroke-dashoffset .2s ease;
  }
  #upring-txt { font-size: 11.5px; font-weight: 600; color: var(--text); }
  #quotabox { margin: 10px 6px 2px; padding: 8px 10px; border: 2px solid rgba(224, 82, 77, .55); border-radius: 12px; animation: redPulse 2.8s ease-in-out infinite; display: flex; flex-direction: column; gap: 6px; }
  .quota-title { font-size: 11px; text-transform: uppercase; letter-spacing: .06em; color: #fff; }
  .quota-row { display: flex; align-items: center; gap: 7px; font-size: 12px; color: var(--text-dim); }
  .quota-row .q-name { color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex: none; }
  .quota-row .q-text { flex: 1; text-align: right; font-size: 11.5px; min-width: 0; }
  .q-dot { width: 9px; height: 9px; border-radius: 50%; flex: none; background: #7a7a83; }
  @keyframes qpulse {
    0%, 100% { box-shadow: 0 0 3px rgba(255,255,255,.15); }
    50% { box-shadow: 0 0 10px currentColor; }
  }
  .q-dot.green { background: #3ecf6f; color: #3ecf6f; animation: qpulse 2.4s ease-in-out infinite; }
  .q-dot.orange { background: #e0a94d; color: #e0a94d; animation: qpulse 2.4s ease-in-out infinite; }
  .q-dot.red { background: var(--accent); color: var(--accent); animation: qpulse 2.4s ease-in-out infinite; }
  .q-dot.gray { background: #7a7a83; }
  #health { display: flex; align-items: center; gap: 8px; padding: 4px 6px 2px; font-size: 12.5px; color: var(--text-dim); }
  #health .dot { width: 9px; height: 9px; border-radius: 50%; flex: none; background: #7a7a83; transition: all .3s ease; }
  @keyframes pulseGreen {
    0%, 100% { box-shadow: 0 0 4px rgba(62, 207, 111, .4); }
    50% { box-shadow: 0 0 11px rgba(62, 207, 111, .9); }
  }
  #health.ok .dot { background: #3ecf6f; box-shadow: 0 0 8px rgba(62, 207, 111, .7); animation: pulseGreen 2.2s ease-in-out infinite; }
  #health.warn .dot { background: #e0a94d; box-shadow: 0 0 8px rgba(224, 169, 77, .6); }
  #health.down .dot { background: var(--accent); box-shadow: 0 0 8px rgba(224, 82, 77, .7); }
  #send.stop { background: var(--bg-panel-2); color: var(--accent-soft); border: 2px solid rgba(224, 82, 77, .7); animation: redPulse 2.8s ease-in-out infinite; }
  #dropzone {
    position: fixed; inset: 0;
    background: rgba(26, 26, 30, .85);
    border: 2px dashed rgba(224, 82, 77, .7);
    display: flex; align-items: center; justify-content: center;
    font-size: 18px; color: var(--accent-soft); font-weight: 600;
    z-index: 60; pointer-events: none;
  }
  #dropzone[hidden] { display: none; }
  #tobottom {
    position: absolute; left: 50%; bottom: 150px; transform: translateX(-50%);
    width: 38px; height: 38px; border-radius: 50%; padding: 0;
    display: flex; align-items: center; justify-content: center;
    background: var(--bg-panel); color: var(--accent-soft);
    border: 2px solid rgba(224, 82, 77, .55);
    cursor: pointer; z-index: 30;
    box-shadow: 0 4px 14px rgba(0, 0, 0, .3);
    animation: redPulse 2.8s ease-in-out infinite;
    transition: background .2s ease, transform .2s ease, border-color .2s ease;
  }
  #tobottom svg { display: block; margin: 0 auto; }
  #tobottom:hover { background: var(--bg-hover); transform: translateX(-50%) translateY(-2px); }
  #tobottom[hidden] { display: none; }
  #paths-card {
    background: var(--bg-panel);
    border-radius: 18px;
    box-shadow: 0 18px 50px rgba(0, 0, 0, .5);
    display: flex; flex-direction: column;
    animation: fadeUp .25s ease both;
  }
  #paths-head {
    display: flex; align-items: center; justify-content: space-between;
    padding: 14px 18px; font-weight: 600; font-size: 15px;
    border-bottom: 1px solid var(--bg-panel-2);
  }
  #paths-body { padding: 16px 18px; display: flex; flex-direction: column; gap: 12px; overflow-y: auto; }
  .paths-row { display: flex; flex-direction: column; gap: 4px; }
  .welcome { max-width: 560px; }
  .msg.welcome-msg {
    align-self: center; margin-left: 0; margin-right: 0;
    max-width: min(920px, 94%); text-align: center;
  }
  .msg.welcome-msg .welcome { max-width: none; margin: 0 auto; }
  .msg.welcome-msg .welcome-item, .msg.welcome-msg .welcome-hint { text-align: left; }
  .welcome-title { font-size: 19px; font-weight: 700; margin: 0 0 6px; }
  .welcome-title .accent-red { color: #e0524d; }
  .welcome-sub { color: var(--text-dim); font-size: 14px; line-height: 1.5; margin: 0 0 14px; }
  .welcome-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin: 0 0 14px; }
  @media (max-width: 640px) { .welcome-grid { grid-template-columns: 1fr; } }
  .welcome-item {
    background: var(--bg-panel-2); border: 1px solid var(--border); border-radius: 12px;
    padding: 9px 12px; font-size: 13.5px; line-height: 1.4;
  }
  .welcome-item b { display: block; margin-bottom: 2px; }
  .welcome-item span { color: var(--text-dim); }
  .welcome-hint {
    border-left: 3px solid var(--accent); padding: 6px 12px;
    color: var(--text-dim); font-size: 13.5px; line-height: 1.5;
    background: var(--bg-panel-2); border-radius: 0 12px 12px 0;
  }
  .paths-row label { font-size: 12.5px; color: var(--text-dim); }
  .paths-row input {
    background: var(--bg-panel-2); border: 1px solid transparent; border-radius: 10px;
    color: var(--text); padding: 9px 11px; font-size: 13.5px; outline: none; width: 100%;
    box-sizing: border-box;
  }
  .paths-row input:focus { border-color: var(--accent-soft); }
  #paths-foot { display: flex; align-items: center; gap: 10px; padding: 0 18px 16px; }
  #paths-status { color: var(--text-faint); font-size: 12.5px; flex: 1; }
  #kb-head {
    display: flex; align-items: center; justify-content: space-between;
    padding: 14px 18px; font-weight: 600; font-size: 15px;
    border-bottom: 1px solid var(--bg-panel-2);
  }
  #kb-head button { background: none; border: none; color: var(--text-dim); cursor: pointer; font-size: 14px; }
  #kb-head button:hover { color: var(--text); }
  #kb-body { padding: 14px 18px 18px; display: flex; flex-direction: column; gap: 12px; overflow-y: auto; }
  #kb-searchrow { display: flex; gap: 8px; }
  #kb-query {
    flex: 1; background: var(--bg-panel-2); border: 1px solid transparent; border-radius: 10px;
    color: var(--text); padding: 9px 11px; font-size: 13.5px; outline: none;
  }
  #kb-query:focus { border-color: var(--accent-soft); }
  .kb-row {
    background: var(--bg-panel-2); border: 1px solid var(--border); border-radius: 12px;
    padding: 10px 12px; font-size: 13px; line-height: 1.45; cursor: pointer;
  }
  .kb-row:hover { border-color: rgba(224, 82, 77, .55); }
  .kb-row b { display: block; margin-bottom: 2px; }
  .kb-row .kb-meta { color: var(--text-faint); font-size: 11.5px; display: block; margin-bottom: 4px; }
  .kb-row .kb-text { color: var(--text-dim); }
  #kb-view {
    background: var(--bg-panel-2); border: 1px solid var(--border); border-radius: 12px;
    padding: 12px; font-size: 12.5px; line-height: 1.5; white-space: pre-wrap;
    max-height: 42vh; overflow-y: auto; color: var(--text-dim);
    font-family: inherit;
  }
  #newchat,
  #exportchat,
  #testmapbtn,
  #faqbtn,
  #tourbtn,
  #backupsbtn,
  #diagbtn,
  #pathsbtn,
  #kbbtn {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    text-align: left;
    background: transparent;
    color: var(--text-dim);
    border: none;
    border-radius: 10px;
    padding: 9px 11px;
    font-weight: 500;
    font-size: 14px;
    box-shadow: none;
  }
  #newchat:hover, #exportchat:hover, #testmapbtn:hover, #faqbtn:hover, #tourbtn:hover, #backupsbtn:hover, #diagbtn:hover, #pathsbtn:hover, #kbbtn:hover { background: var(--bg-panel-2); color: var(--text); transform: none; box-shadow: none; }
  #chatitems { flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 6px; padding: 3px 8px; }
  .chat-item {
    padding: 9px 11px;
    border-radius: 12px;
    border: 1px solid transparent;
    cursor: pointer;
    font-size: 13px;
    display: flex;
    align-items: center;
    gap: 8px;
    transition: all .18s ease;
    animation: fadeUp .25s ease both;
  }
  .chat-item:hover { background: var(--bg-panel-2); }
  .chat-item.active { background: var(--bg-panel-2); border-color: rgba(224, 82, 77, .5); animation: redPulseRing 2.8s ease-in-out infinite; }
  .chat-item .t { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .chat-item .d {
    color: var(--text-dim); font-size: 11px; flex: none;
    background: var(--bg-panel-2); border: 1px solid var(--border-soft);
    border-radius: 20px; padding: 2px 8px; line-height: 1.5;
  }
  .chat-item.active .d { color: var(--accent-soft); border-color: rgba(224, 82, 77, .4); }
  .chat-item .x {
    color: var(--text-dim);
    flex: none;
    width: 20px; height: 20px;
    line-height: 19px;
    text-align: center;
    border-radius: 6px;
  }
  .chat-item .x:hover { color: var(--accent-soft); background: var(--bg-hover); }
  #chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; min-height: 4px; }
  .chip {
    font-size: 12.5px;
    display: inline-flex; align-items: center; gap: 5px;
    background: var(--bg-panel-2);
    border: 2px solid rgba(224, 82, 77, .55);
    padding: 4px 11px;
    border-radius: 20px;
    color: var(--text-dim);
    animation: fadeUp .25s ease both, redPulse 2.8s ease-in-out infinite;
  }
  #row { display: flex; gap: 10px; align-items: flex-end; }
  #attach, #send {
    flex: none;
    width: 44px;
    height: 44px;
    padding: 0;
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 18px;
    line-height: 1;
  }
  #input {
    flex: 1;
    resize: none;
    background: var(--bg-panel-2);
    color: var(--text);
    border: 1px solid transparent;
    border-radius: 16px;
    padding: 12px 16px;
    font: inherit;
    font-size: 16px;
    max-height: 140px;
    transition: border-color .2s ease, box-shadow .2s ease;
  }
  #input:focus { outline: none; border-color: rgba(224, 82, 77, .55); box-shadow: 0 0 0 3px rgba(224, 82, 77, .14); }
  #input::placeholder { color: var(--text-faint); }
  #input::-webkit-scrollbar { width: 5px; }
  #input::-webkit-scrollbar-thumb { background: #38383f; border-radius: 5px; }
  #input::-webkit-scrollbar-track { background: transparent; }
  button {
    border: none;
    border-radius: 14px;
    padding: 12px 20px;
    font: inherit;
    font-size: 15px;
    cursor: pointer;
    font-weight: 600;
    transition: all .18s ease;
  }
  button:disabled { opacity: .45; cursor: default; transform: none !important; }
  #send {
    background: linear-gradient(135deg, var(--accent) 0%, var(--accent-soft) 100%);
    color: #fff;
    box-shadow: 0 3px 12px rgba(224, 82, 77, .25);
  }
  #send:hover:not(:disabled) { transform: translateY(-1px); box-shadow: 0 5px 16px rgba(224, 82, 77, .4); }
  #send:active:not(:disabled) { transform: translateY(0); }
  #attach { background: var(--bg-panel-2); color: var(--accent-soft); border: 2px solid rgba(224, 82, 77, .7); font-weight: 500; animation: redPulse 2.8s ease-in-out infinite; }
  #attach:hover { background: var(--bg-hover); }

  #sidebar {
    width: 260px;
    border-left: 1px solid var(--border-soft);
    background: var(--bg-panel);
    display: flex; flex-direction: column;
    overflow: hidden;
    padding: 18px 16px;
    animation: fadeRight .4s ease both;
  }
  #sidebar h2,
  #chatlist h2 {
    font-size: 12px;
    margin: 0 0 12px;
    color: var(--text-faint);
    text-transform: uppercase;
    letter-spacing: .08em;
    font-weight: 600;
  }
  #sidebar h2 { color: var(--text); font-size: 13px; }
  .files-title { display: flex; align-items: center; gap: 8px; }
  .files-title .h-ico {
    flex: none; color: var(--accent-soft);
    filter: drop-shadow(0 0 5px rgba(224, 82, 77, .45));
  }
  #files {
    display: flex; flex-wrap: wrap; align-content: flex-start; justify-content: center;
    gap: 6px; padding: 2px 8px;
    flex: 1 1 auto; min-height: 0; overflow-y: auto;
  }
  .file {
    display: inline-flex; align-items: center; gap: 6px;
    max-width: 100%; min-width: 0; overflow: hidden;
    background: var(--bg-panel-2);
    border: 2px solid rgba(224, 82, 77, .55);
    border-radius: 20px;
    padding: 5px 11px;
    font-size: 12.5px; font-weight: 500; letter-spacing: .01em;
    transition: all .18s ease;
    animation: fadeUp .3s ease both;
  }
  .file:hover { background: var(--bg-hover); border-color: rgba(224, 82, 77, .75); }
  .file a {
    color: var(--text);
    text-decoration: none;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    flex: 0 1 auto; min-width: 0; max-width: 170px;
  }
  .file a:hover { color: var(--accent-soft); }
  .file .size { color: var(--accent-soft); font-size: 11px; letter-spacing: .02em; flex: none; }
  .empty { color: var(--text-faint); font-size: 13px; }

  #modal,
  #export,
  #bkmodal,
  #diagmodal,
  #kbmodal,
  #pathsmodal {
    position: fixed; inset: 0;
    background: rgba(10, 10, 12, .65);
    backdrop-filter: blur(3px);
    display: flex; align-items: center; justify-content: center;
    z-index: 50;
    animation: fadeIn .2s ease both;
  }
  #confirmmodal {
    position: fixed; inset: 0;
    background: rgba(10, 10, 12, .65);
    backdrop-filter: blur(3px);
    display: flex; align-items: center; justify-content: center;
    z-index: 60;
    animation: fadeIn .2s ease both;
  }
  #confirmmodal[hidden] { display: none; }
  #confirm-card {
    width: min(360px, 90vw);
    background: var(--bg-panel);
    border: 2px solid rgba(224, 82, 77, .55);
    border-radius: 18px;
    box-shadow: 0 18px 50px rgba(0, 0, 0, .5);
    padding: 20px;
    font-size: 13.5px;
    line-height: 1.55;
    animation: fadeUp .25s ease both;
  }
  #confirm-btns { display: flex; gap: 8px; justify-content: flex-end; margin-top: 16px; }
  #modal-copy[hidden] { display: none; }
  #modal[hidden],
  #export[hidden],
  #bkmodal[hidden],
  #diagmodal[hidden],
  #kbmodal[hidden],
  #pathsmodal[hidden] { display: none; }
  #modal-card,
  #export-card,
  #bk-card,
  #diag-card,
  #kb-card,
  #paths-card {
    width: min(720px, 92vw);
    max-height: 82vh;
    background: var(--bg-panel);
    border: 1px solid var(--border);
    border-radius: 18px;
    box-shadow: 0 18px 50px rgba(0, 0, 0, .5);
    display: flex; flex-direction: column;
    overflow: hidden;
    animation: fadeUp .25s ease both;
  }
  #modal-head,
  #export-head,
  #bk-head,
  #diag-head {
    display: flex; align-items: center; gap: 10px;
    padding: 14px 18px;
    border-bottom: 1px solid var(--border-soft);
  }
  #modal-title,
  #export-title,
  #bk-title,
  #diag-title {
    flex: 1; font-size: 14px; font-weight: 600;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  #modal-close,
  #export-close,
  #bk-close,
  #diag-close {
    background: var(--bg-panel-2); color: var(--text-dim);
    border: 1px solid var(--border);
    padding: 6px 12px; font-size: 15px; line-height: 1;
  }
  #modal-close:hover,
  #export-close:hover,
  #bk-close:hover,
  #diag-close:hover { background: var(--bg-hover); color: var(--text); }
  #modal-body,
  #export-body { overflow: auto; padding: 18px; }
  #diag-pre {
    margin: 0; white-space: pre-wrap; word-break: break-word;
    font-family: ui-monospace, Consolas, "Courier New", monospace;
    font-size: 12.5px; line-height: 1.55; color: var(--text);
    background: #141417; border: 1px solid var(--border-soft);
    border-radius: 12px; padding: 14px; max-height: 56vh; overflow: auto;
  }
  #diag-tools { display: flex; gap: 8px; align-items: center; }
  #diag-copy,
  #diag-clear,
  #diag-close,
  #bk-close {
    border: 2px solid rgba(224, 82, 77, .7);
    animation: redPulse 2.8s ease-in-out infinite;
  }
  #diag-close,
  #bk-close { color: var(--accent-soft); font-weight: 700; }
  .copied-check {
    color: var(--accent-soft); font-weight: 700; margin-left: 2px;
    text-shadow: 0 0 8px rgba(224, 82, 77, .5);
  }
  #diag-close:hover,
  #bk-close:hover { background: var(--bg-hover); color: var(--accent-soft); }
  #export-close {
    border: 2px solid rgba(224, 82, 77, .7);
    color: var(--accent-soft); font-weight: 700;
    animation: redPulse 2.8s ease-in-out infinite;
  }
  #export-close:hover { background: var(--bg-hover); color: var(--accent-soft); }
  #modal.imgmode #modal-card { width: auto; max-width: 92vw; }
  #modal.imgmode #modal-body { padding: 10px; }
  #modal.imgmode #modal-body img {
    max-width: none; max-height: none; width: auto;
    border-radius: 14px; display: block; margin: 0 auto;
  }
  .msg img {
    max-width: min(220px, 100%); max-height: 160px; width: auto;
    object-fit: contain; border-radius: 12px; display: block;
  }
  #modal-body pre,
  #export-body pre {
    margin: 0; white-space: pre-wrap; word-break: break-word;
    font-size: 13px; line-height: 1.6; color: var(--text);
    background: #141417; border: 1px solid var(--border-soft);
    border-radius: 12px; padding: 14px;
  }
  .arch-list { display: flex; flex-direction: column; gap: 6px; }
  .arch-row {
    display: flex; justify-content: space-between; gap: 14px;
    background: var(--bg-panel-2); border: 2px solid rgba(224, 82, 77, .55);
    border-radius: 10px; padding: 8px 12px; font-size: 13.5px;
    animation: redPulse 2.8s ease-in-out infinite;
  }
  .arch-row .n { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .arch-row .s { color: var(--accent-soft); flex: none; }

  #export-list { display: flex; flex-direction: column; gap: 6px; }
  .exp-row {
    display: flex; align-items: center; gap: 10px;
    background: var(--bg-panel-2);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 8px 12px;
    font-size: 13.5px;
    cursor: pointer;
    transition: border-color .18s ease;
  }
  .exp-row:hover { border-color: rgba(224, 82, 77, .55); }
  .exp-row input { accent-color: var(--accent); width: 15px; height: 15px; flex: none; }
  .exp-row .n { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .exp-row .s { color: var(--accent-soft); font-size: 11px; flex: none; }
  .exp-foot { display: flex; gap: 10px; align-items: center; margin-top: 14px; flex-wrap: wrap; }
  #export-path {
    flex: 1; min-width: 220px;
    background: var(--bg-panel-2); color: var(--text);
    border: 1px solid var(--border); border-radius: 10px;
    padding: 9px 12px; font: inherit; font-size: 13px;
    transition: border-color .2s ease;
  }
  #export-path:focus { outline: none; border-color: rgba(224, 82, 77, .55); }
  .exp-btn { padding: 9px 16px; font-size: 14px; }
  .exp-btn.primary { background: linear-gradient(135deg, var(--accent) 0%, var(--accent-soft) 100%); color: #fff; }
  .exp-btn.ghost { background: var(--bg-panel-2); color: var(--text-dim); }
  .exp-btn.ghost:hover { background: var(--bg-hover); color: var(--text); }
  #export .exp-btn.ghost {
    background: linear-gradient(135deg, var(--accent) 0%, var(--accent-soft) 100%);
    color: #fff;
  }
  #export .exp-btn.ghost:hover { background: linear-gradient(135deg, var(--accent-soft) 0%, var(--accent) 100%); color: #fff; }
  #export-path {
    border: 2px solid rgba(224, 82, 77, .55);
    animation: redPulse 2.8s ease-in-out infinite;
  }
  #export-status { display: block; margin-top: 10px; font-size: 12.5px; min-height: 16px; }
  #bk-list { display: flex; flex-direction: column; gap: 6px; }
  .bk-row {
    display: flex; align-items: center; gap: 10px;
    background: var(--bg-panel-2); border: 1px solid var(--border);
    border-radius: 10px; padding: 8px 12px; font-size: 13.5px;
    transition: border-color .18s ease;
  }
  .bk-row:hover { border-color: rgba(224, 82, 77, .55); }
  .bk-row .bk-name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .bk-row .bk-meta { color: var(--accent-soft); font-size: 11.5px; flex: none; }
  #bk-status { display: block; margin-top: 10px; font-size: 12.5px; min-height: 16px; }
  .regen {
    display: inline-block; margin-top: 10px;
    background: var(--bg-panel-2); color: var(--text-dim);
    border: 2px solid rgba(224, 82, 77, .55); border-radius: 9px;
    animation: redPulse 2.8s ease-in-out infinite;
    padding: 5px 12px; font: inherit; font-size: 12.5px; cursor: pointer;
    transition: color .18s ease, border-color .18s ease;
  }
  .regen:hover { color: var(--text); border-color: rgba(224, 82, 77, .55); }
  .fb-bar { display: inline-flex; gap: 6px; margin-top: 10px; margin-left: 8px; vertical-align: middle; }
  .fb-btn {
    background: var(--bg-panel-2); color: var(--text-dim);
    border: 1px solid var(--border); border-radius: 8px;
    padding: 4px 9px; font: inherit; font-size: 12.5px; cursor: pointer;
    transition: color .18s ease, border-color .18s ease;
  }
  .fb-btn:hover { color: var(--text); border-color: rgba(224, 82, 77, .55); }
  .fb-btn.ok { color: var(--text); border-color: rgba(224, 82, 77, .8); }
  #histbtn {
    flex: none; width: 44px; height: 44px; padding: 0; border-radius: 50%;
    display: flex; align-items: center; justify-content: center;
    font-size: 17px; cursor: pointer;
  }
  #histmenu {
    position: absolute; bottom: calc(100% + 10px); left: 0; right: 0;
    max-height: 240px; overflow-y: auto;
    background: var(--bg-panel-2); border: 1px solid var(--border);
    border-radius: 12px; padding: 6px; display: flex; flex-direction: column; gap: 2px;
    z-index: 40; box-shadow: 0 10px 30px rgba(0, 0, 0, .45);
  }
  #histmenu button {
    background: transparent; border: none; color: var(--text);
    text-align: left; font: inherit; font-size: 13px; cursor: pointer;
    padding: 7px 10px; border-radius: 8px; white-space: nowrap;
    overflow: hidden; text-overflow: ellipsis;
  }
  #histmenu button:hover { background: rgba(224, 82, 77, .12); }
  .hist-empty { color: var(--text-dim); font-size: 12.5px; padding: 8px 10px; }
  .msg { position: relative; }
  .msg-meta {
    position: absolute; top: 100%; left: 0;
    display: flex; align-items: center; gap: 6px;
    margin-top: 3px;
    opacity: 0; transition: opacity .18s ease;
    pointer-events: none;
  }
  .msg.user .msg-meta { left: auto; right: 0; }
  .msg:hover .msg-meta { opacity: 1; }
  .msg-time {
    font-size: 11px; letter-spacing: .03em; white-space: nowrap;
    color: var(--text);
  }
  .msg-copy {
    background: transparent; cursor: pointer;
    border: none;
    border-radius: 8px; padding: 1px 5px;
    font-size: 11px; line-height: 1.3;
    color: rgba(172, 56, 52, .9);
    pointer-events: auto; transition: color .15s ease, background .15s ease;
  }
  .msg-copy:hover { background: var(--bg-hover); }
  .msg-copy.ok { color: var(--accent-soft); }
  .msg-edit {
    position: absolute; top: 7px; right: 9px;
    background: none; border: none; color: var(--text-faint);
    font: inherit; font-size: 13px; line-height: 1; cursor: pointer;
    padding: 2px 5px; border-radius: 6px;
    opacity: 0; transition: opacity .15s ease;
  }
  .msg.user:hover .msg-edit { opacity: .9; }
  .msg-edit:hover { color: var(--accent); }
  .side-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  #sidebar .side-head { flex: none; }
  #exportrow { display: flex; justify-content: center; gap: 8px; flex: none; margin: 0 0 10px; }
  #exportbtn {
    background: rgba(224, 82, 77, .10); color: #fff;
    border: 2px solid rgba(224, 82, 77, .55); border-radius: 20px;
    animation: redPulse 2.8s ease-in-out infinite;
    padding: 6px 16px; font-size: 12.5px; font-weight: 600; letter-spacing: .02em;
    box-shadow: none; flex: none; cursor: pointer;
    transition: all .18s ease;
  }
  #exportbtn:hover { background: rgba(224, 82, 77, .18); color: #fff; transform: none; box-shadow: none; }
  #cleanbtn {
    background: rgba(224, 82, 77, .10); color: #fff;
    border: 2px solid rgba(224, 82, 77, .55); border-radius: 20px;
    animation: redPulse 2.8s ease-in-out infinite;
    padding: 6px 16px; font-size: 12.5px; font-weight: 600; letter-spacing: .02em;
    box-shadow: none; flex: none; cursor: pointer;
    transition: all .18s ease;
  }
  #cleanbtn:hover { background: rgba(224, 82, 77, .18); color: #fff; transform: none; box-shadow: none; }

  #quick { display: flex; flex-wrap: wrap; justify-content: center; gap: 6px; margin-bottom: 8px; }
  #quick button {
    background: var(--bg-panel-2);
    color: var(--text-dim);
    border: 2px solid rgba(224, 82, 77, .55);
    animation: redPulse 2.8s ease-in-out infinite;
    border-radius: 20px;
    padding: 6px 13px;
    font-size: 13.5px;
    font-weight: 500;
    box-shadow: none;
  }
  #quick button:hover:not(:disabled) { color: var(--accent-soft); border-color: rgba(224, 82, 77, .55); }
  #quick button:disabled { opacity: .35; }

  #mode {
    position: relative;
    display: flex;
    width: 100%;
    margin-bottom: 9px;
  }
  #mode button {
    background: var(--bg-panel-2);
    color: var(--text);
    border: 2px solid rgba(224, 82, 77, .55);
    animation: redPulse 2.8s ease-in-out infinite;
    border-radius: 12px;
    width: 100%;
    text-align: left;
    padding: 9px 12px;
    font-size: 13px;
    font-weight: 500;
    box-shadow: none;
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
  }
  #mode button:hover { color: var(--text); transform: none; box-shadow: none; }
  #mode-btn svg { flex: none; color: var(--text-dim); transition: transform .2s ease; }
  #mode.open #mode-btn svg { transform: rotate(180deg); }
  #mode-cur { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  #mode button.sel { background: transparent; color: var(--text-dim); }
  #mode-menu {
    position: absolute; top: calc(100% + 6px); left: 0; right: 0;
    background: var(--bg-panel-2); border: 2px solid rgba(224, 82, 77, .55);
    border-radius: 12px; box-shadow: 0 12px 34px rgba(0, 0, 0, .45);
    padding: 6px; display: flex; flex-direction: column; gap: 3px;
    min-width: 260px; z-index: 40;
    animation: fadeUp .18s ease both;
  }
  #mode-menu[hidden] { display: none; }
  #mode-menu button {
    display: flex; flex-direction: column; align-items: flex-start; gap: 3px;
    text-align: left; width: 100%;
    background: transparent; color: var(--text);
    border: none; border-radius: 10px; padding: 9px 12px;
    font: inherit; font-size: 12.5px; cursor: pointer;
    transition: background .15s ease;
  }
  #mode-menu button:hover { background: var(--bg-hover); }
  #mode-menu button.sel { background: rgba(224, 82, 77, .16); color: var(--accent-soft); }
  .mode-desc { font-size: 11.5px; font-weight: 400; color: var(--text-faint); }
  #mode-menu button.sel .mode-desc { color: var(--accent-soft); }
  @keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } }
  @keyframes redPulse {
    0%, 100% { box-shadow: 0 0 5px rgba(224, 82, 77, .25); }
    50% { box-shadow: 0 0 15px rgba(224, 82, 77, .6); }
  }
  @keyframes redPulseRing {
    0%, 100% { box-shadow: inset 0 0 0 1px rgba(224, 82, 77, .55), 0 0 5px rgba(224, 82, 77, .25); }
    50% { box-shadow: inset 0 0 0 1px rgba(224, 82, 77, .55), 0 0 15px rgba(224, 82, 77, .6); }
  }

  @keyframes fadeUp { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: none; } }
  @keyframes fadeDown { from { opacity: 0; transform: translateY(-8px); } to { opacity: 1; transform: none; } }
  @keyframes fadeRight { from { opacity: 0; transform: translateX(8px); } to { opacity: 1; transform: none; } }
  @keyframes blink { 0%, 70%, 100% { opacity: .25; } 35% { opacity: 1; } }
  @keyframes shimmer { from { background-position: 200% 0; } to { background-position: -200% 0; } }
  @keyframes spinbox {
    0% { transform: rotate(0deg) scale(1); border-radius: 5px; }
    50% { transform: rotate(180deg) scale(.72); border-radius: 8px; }
    100% { transform: rotate(360deg) scale(1); border-radius: 5px; }
  }

  #tooltip {
    position: fixed; z-index: 300; max-width: 280px;
    background: var(--bg-panel-2); color: var(--text);
    border: 1px solid rgba(224, 82, 77, .45); border-radius: 10px;
    padding: 7px 11px; font-size: 12px; line-height: 1.45;
    box-shadow: 0 10px 28px rgba(0, 0, 0, .5);
    pointer-events: none; white-space: normal;
    animation: fadeUp .16s ease both;
  }
  #tooltip[hidden] { display: none; }
  @media (max-width: 1080px) { #chatlist { display: none; } }
  @media (max-width: 860px) { #sidebar { display: none; } }
</style>
</head>
<body>
<main>
  <aside id="chatlist">
    <div class="brand">
      <div class="logo">N</div>
      <div class="brand-name">Noggit <span class="red-word">Red</span> Ассистент</div>
    </div>
    <button id="newchat" title="Начать новый чат">+ Новый чат</button>
    <button id="exportchat" title="Скачать текущую переписку в Markdown-файле">⬇ Экспорт чата</button>
    <button id="testmapbtn" title="Создать в workspace маленькую тестовую карту — попробуй правки рельефа без риска для своей карты">🧪 Тестовая карта</button>
    <button id="faqbtn" title="Ответы на частые вопросы: бэкапы, откат правок, почему карта не грузится">❓ Помощь</button>
    <button id="tourbtn" title="Короткий тур по интерфейсу (4 шага)">🧭 Тур</button>
    <button id="backupsbtn" title="Посмотреть и восстановить бэкапы файлов">🗄 Бэкапы</button>
    <button id="diagbtn" title="Журнал работы агента: этапы и ошибки — покажи его мне, если агент завис">🔧 Журнал диагностики</button>
    <button id="pathsbtn" title="Папки: клиент 3.3.5, Noggit Red, MapUpconverter и куда падает результат конвертации">📁 Пути к папкам</button>
    <button id="kbbtn" title="База знаний: поиск по справочникам WoW/Noggit — те же документы, что использует агент">📚 База знаний</button>
    <div id="modelbox">
      <button id="model-btn" title="Модель агента">
        <span id="model-cur">Модель…</span>
        <svg width="10" height="10" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M6 9l6 6 6-6" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
      </button>
      <div id="model-menu" hidden></div>
    </div>
    <div id="backendbox">
      <button id="backend-btn" title="Где работает агент: локально (Ollama) или онлайн (Groq)">
        <span id="backend-cur">🖥 Ollama</span>
        <svg width="10" height="10" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M6 9l6 6 6-6" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
      </button>
      <div id="backend-menu" hidden>
        <button id="be-ollama" class="be-opt" data-be="ollama">🖥 Ollama (локально)<span class="m-sub">бесплатно, работает офлайн</span></button>
        <button id="be-groq" class="be-opt" data-be="groq">🚀 Groq (онлайн)<span class="m-sub">очень быстро, нужен бесплатный ключ</span></button>
        <div id="groq-keyrow">
          <input id="groq-key" type="password" placeholder="Ключ Groq (gsk_...)" autocomplete="off">
          <button id="groq-save">Сохранить</button>
        </div>
        <div id="groq-hint">Бесплатный ключ: console.groq.com</div>
        <button id="be-gemini" class="be-opt" data-be="gemini">✨ Gemini (онлайн)<span class="m-sub">умная модель, нужен бесплатный ключ</span></button>
        <div id="gemini-keyrow">
          <input id="gemini-key" type="password" placeholder="Ключ Gemini (AIza...)" autocomplete="off">
          <button id="gemini-save">Сохранить</button>
        </div>
        <div id="gemini-hint">Бесплатный ключ: aistudio.google.com/apikey</div>
        <button id="be-cf" class="be-opt" data-be="cf">🟠 Cloudflare (онлайн)<span class="m-sub">умные модели, нужны Account ID и ключ</span></button>
        <div id="cf-keyrow">
          <input id="cf-account" type="text" placeholder="Account ID" autocomplete="off">
          <input id="cf-key" type="password" placeholder="API-токен" autocomplete="off">
          <button id="cf-save">Сохранить</button>
        </div>
        <div id="cf-hint">Бесплатно: dash.cloudflare.com → Workers AI → Use REST API</div>
      </div>
    </div>
    <div id="mode">
      <button id="mode-btn" title="Выбрать режим ответов">
        <span id="mode-cur">🧠 Вдумчивый</span>
        <svg width="10" height="10" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M6 9l6 6 6-6" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
      </button>
      <div id="mode-menu" hidden>
        <button id="mode-think" data-mode="think">🧠 Вдумчивый<span class="mode-desc">точнее понимает задачу и проверяет результат, но отвечает дольше</span></button>
        <button id="mode-fast" data-mode="fast">⚡ Быстрый<span class="mode-desc">отвечает быстрее</span></button>
      </div>
    </div>
    <div id="quotabox">
      <div class="quota-title">Лимиты нейросетей</div>
      <div class="quota-row" data-be="ollama"><span class="q-dot"></span><span class="q-name">🖥 Ollama</span><span class="q-text"></span></div>
      <div class="quota-row" data-be="groq"><span class="q-dot"></span><span class="q-name">🚀 Groq</span><span class="q-text"></span></div>
      <div class="quota-row" data-be="gemini"><span class="q-dot"></span><span class="q-name">✨ Gemini</span><span class="q-text"></span></div>
      <div class="quota-row" data-be="cf"><span class="q-dot"></span><span class="q-name">🟠 Cloudflare</span><span class="q-text"></span></div>
    </div>
    <h2>Чаты</h2>
    <div id="chatitems"></div>
    <span id="busywarn" hidden></span>
    <span id="status">🐵 Noggit Ассистент ожидает запроса</span>
    <span id="health" title=""><span class="dot"></span><span id="health-txt">Проверяю...</span></span>
  </aside>
  <section id="chat">
    <div id="messages"></div>
    <button id="tobottom" title="Пролистать в самый низ" hidden>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path d="M12 5v14M6 13l6 6 6-6" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
        </button>
    <div id="bar">
      <div id="bar-inner">
        <div id="quick">
          <button data-qa="check" title="adt_check по каждому .adt в рабочей папке">🔍 Проверить карту</button>
          <button data-qa="audit" title="Полный аудит карты по WDT">🧭 Аудит карты</button>
          <button data-qa="changes" title="Что появилось или изменилось в рабочей папке">📋 Что изменилось?</button>
          <button data-qa="unpack" title="Распаковать приложенный архив">📦 Распаковать архив</button>
        </div>
        <div id="chips"></div>
        <div id="row">
          <button id="histbtn" title="История запросов">🕘</button>
          <button id="attach" title="Прикрепить файлы">+</button>
          <input type="file" id="fileinput" multiple hidden>
          <textarea id="input" rows="1" placeholder="Введите сообщение... (Enter — отправить)"></textarea>
          <button id="send" title="Отправить">↑</button>
        </div>
      </div>
    </div>
  </section>
  <aside id="sidebar">
    <div class="side-head">
      <h2 class="files-title"><svg class="h-ico" width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M3 7.5A2.5 2.5 0 0 1 5.5 5h3.6c.7 0 1.35.3 1.8.84L12.2 7.3H18.5A2.5 2.5 0 0 1 21 9.8v6.7A2.5 2.5 0 0 1 18.5 19h-13A2.5 2.5 0 0 1 3 16.5v-9Z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M3 10.5h18" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" opacity=".55"/></svg>Файлы рабочей папки</h2>
    </div>
    <div id="exportrow">
      <button id="exportbtn" title="Скопировать файлы в папку с картой Noggit">📤 Экспорт</button>
      <button id="cleanbtn" title="Удалить ВСЕ файлы рабочей папки">🧹 Очистить</button>
    </div>
    <div id="files"></div>
  </aside>
</main>

<div id="dropzone" hidden>Отпусти файлы, чтобы прикрепить</div>

<div id="modal" hidden>
  <div id="modal-card">
    <div id="modal-head">
      <span id="modal-title"></span>
      <a id="modal-copy" class="att" hidden>Копировать</a>
      <a id="modal-dl" class="att" download>Скачать</a>
      <button id="modal-close">✕</button>
    </div>
    <div id="modal-body"></div>
  </div>
</div>

<div id="export" hidden>
  <div id="export-card">
    <div id="export-head">
      <span id="export-title">Экспорт файлов в папку карты</span>
      <button id="export-close">✕</button>
    </div>
    <div id="export-body">
      <div id="export-list"></div>
      <div class="exp-foot">
        <button id="export-pick" class="exp-btn ghost">📂 Выбрать папку</button>
        <button id="export-selall" class="exp-btn ghost">Выбрать всё</button>
        <input id="export-path" placeholder="или введите путь вручную, например D:\Games\maps\my_map">
        <button id="export-go" class="exp-btn primary">✅ Экспортировать</button>
      </div>
      <span id="export-status" class="empty"></span>
    </div>
  </div>
</div>

<div id="bkmodal" hidden>
  <div id="bk-card">
    <div id="bk-head">
      <span id="bk-title">Бэкапы файлов</span>
      <button id="bk-close">✕</button>
    </div>
    <div id="bk-body">
      <div id="bk-list"></div>
      <span id="bk-status" class="empty"></span>
    </div>
  </div>
</div>
<div id="diagmodal" hidden>
  <div id="diag-card">
    <div id="diag-head">
      <span id="diag-title">🔧 Журнал диагностики</span>
      <span id="diag-tools">
        <button id="diag-copy" class="exp-btn ghost">📋 Скопировать</button>
        <button id="diag-clear" class="exp-btn ghost" title="Очистить журнал">🧹 Очистить</button>
        <button id="diag-close" title="Закрыть">✕</button>
      </span>
    </div>
    <div id="diag-body"><pre id="diag-pre">Загрузка...</pre></div>
  </div>
</div>

<div id="kbmodal" hidden>
  <div id="kb-card">
    <div id="kb-head">
      <span>📚 База знаний</span>
      <button id="kb-close" title="Закрыть">✕</button>
    </div>
    <div id="kb-body">
      <div id="kb-searchrow">
        <input id="kb-query" placeholder="Например: вода в 9.2.7, швы между тайлами, MCNK, конвертация">
        <button id="kb-go" class="exp-btn primary">Найти</button>
      </div>
      <div id="kb-results"></div>
      <pre id="kb-view" hidden></pre>
    </div>
  </div>
</div>

<div id="pathsmodal" hidden>
  <div id="paths-card">
    <div id="paths-head">
      <span>📁 Пути к папкам</span>
      <button id="paths-close" title="Закрыть">✕</button>
    </div>
    <div id="paths-body">
      <div class="paths-row">
        <label>Папка с картами 3.3.5, с которыми я работаю в Noggit (World/Maps) — агент только читает её</label>
        <input id="path-client" placeholder="Например D:\Games\WoW 3.3.5">
      </div>
      <div class="paths-row">
        <label>Папка с программой Noggit Red</label>
        <input id="path-noggit" placeholder="Например D:\Noggit Red">
      </div>
      <div class="paths-row">
        <label>Папка MapUpconverter (inputDir)</label>
        <input id="path-upc" placeholder="Например D:\MapUpconverter\input">
      </div>
      <div class="paths-row">
        <label>Куда выгружать готовые файлы: результат конвертации 9.2.7 и все правки агента</label>
        <input id="path-upc-out" placeholder="Например D:\Maps\ready">
      </div>
    </div>
    <div id="paths-foot">
      <span id="paths-status"></span>
      <button id="paths-save" class="exp-btn primary">💾 Сохранить</button>
    </div>
  </div>
</div>

<div id="confirmmodal" hidden>
  <div id="confirm-card">
    <div id="confirm-text"></div>
    <div id="confirm-btns">
      <button id="confirm-cancel" class="exp-btn ghost">Отмена</button>
      <button id="confirm-ok" class="exp-btn primary">Удалить</button>
    </div>
  </div>
</div>

<div id="upring" hidden>
  <svg viewBox="0 0 58 58" aria-hidden="true">
    <circle class="up-bg" cx="29" cy="29" r="19"></circle>
    <circle class="up-fg" cx="29" cy="29" r="19"></circle>
  </svg>
  <span id="upring-txt">0%</span>
</div>

<script>
const messagesEl = document.getElementById('messages');
const input = document.getElementById('input');
const send = document.getElementById('send');
const attach = document.getElementById('attach');
const fileinput = document.getElementById('fileinput');
const chips = document.getElementById('chips');
const modeBtn = document.getElementById('mode-btn');
const modeMenu = document.getElementById('mode-menu');
const modeThink = document.getElementById('mode-think');
const modeFast = document.getElementById('mode-fast');
let thoughtfulMode = localStorage.getItem('noggit_mode') !== 'fast';
function setMode(think) {
  thoughtfulMode = think;
  localStorage.setItem('noggit_mode', think ? 'think' : 'fast');
  document.getElementById('mode-cur').textContent = think ? '🧠 Вдумчивый' : '⚡ Быстрый';
  modeThink.classList.toggle('sel', think);
  modeFast.classList.toggle('sel', !think);
}
setMode(thoughtfulMode);
modeBtn.onclick = (e) => {
  e.stopPropagation();
  modeMenu.hidden = !modeMenu.hidden;
  modeBtn.closest('#mode').classList.toggle('open', !modeMenu.hidden);
};
modeThink.onclick = () => { setMode(true); modeMenu.hidden = true; modeBtn.closest('#mode').classList.remove('open'); };
modeFast.onclick = () => { setMode(false); modeMenu.hidden = true; modeBtn.closest('#mode').classList.remove('open'); };
document.addEventListener('click', (e) => {
  if (!modeMenu.hidden && !document.getElementById('mode').contains(e.target)) {
    modeMenu.hidden = true;
    modeBtn.closest('#mode').classList.remove('open');
  }
});
const chatitems = document.getElementById('chatitems');
const newchat = document.getElementById('newchat');
const filesEl = document.getElementById('files');
const status = document.getElementById('status');
const dropzone = document.getElementById('dropzone');
const tobottom = document.getElementById('tobottom');
tobottom.onclick = () => { messagesEl.scrollTop = messagesEl.scrollHeight; updateToBottom(); };
const barEl = document.getElementById('bar');
function positionToBottom() { tobottom.style.bottom = (barEl.offsetHeight + 14) + 'px'; }
messagesEl.addEventListener('scroll', updateToBottom);
window.addEventListener('resize', () => { positionToBottom(); updateToBottom(); });
positionToBottom();
if (window.ResizeObserver) { new ResizeObserver(positionToBottom).observe(barEl); }
let pending = [];
let busy = false;
let chatId = localStorage.getItem('noggit_chat_id') || null;

const IMG_EXTS = ['.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp'];
const ARCH_EXTS = ['.zip', '.rar', '.7z', '.tar', '.gz'];
const ADT_EXTS = ['.adt', '.wdt', '.wdl'];
const SVG_EXTS = ['.svg'];
const TEXT_EXTS = ['.txt', '.md', '.sql', '.json', '.csv', '.lua', '.toc', '.xml', '.html', '.css', '.js', '.py', '.ini', '.cfg', '.conf', '.log', '.yaml', '.yml'];
function extOf(n) { const i = n.lastIndexOf('.'); return i < 0 ? '' : n.slice(i).toLowerCase(); }
function isImg(n) { return IMG_EXTS.includes(extOf(n)); }
function iconFor(n) {
  const e = extOf(n);
  if (ARCH_EXTS.includes(e)) return '\ud83d\udcdc';
  if (IMG_EXTS.includes(e)) return '\ud83d\uddbc\ufe0f';
  if (ADT_EXTS.includes(e)) return '\ud83d\uddfa\ufe0f';
  if (TEXT_EXTS.includes(e)) return '\ud83d\udcc4';
  return '\ud83d\udce6';
}

function archIconSvg() {
  return '<svg class="ico-svg" width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">'
    + '<rect x="5" y="3" width="14" height="4.2" rx="1.1" fill="#e0524d"/>'
    + '<rect x="3.4" y="7.8" width="14" height="4.2" rx="1.1" fill="#4f8cff"/>'
    + '<rect x="6.4" y="12.6" width="14" height="4.2" rx="1.1" fill="#3fbf6f"/>'
    + '<rect x="4.4" y="17.4" width="14" height="4.2" rx="1.1" fill="#f2a33c"/>'
    + '<rect x="10.1" y="1.6" width="3.8" height="20.8" rx="1.3" fill="#c33a36" stroke="rgba(255,255,255,.45)" stroke-width="1"/>'
    + '</svg>';
}
function archIco(n) { return ARCH_EXTS.includes(extOf(n)); }

function updateToBottom() {
  const last = messagesEl.lastElementChild;
  const box = messagesEl.getBoundingClientRect();
  tobottom.hidden = !last ||
    last.getBoundingClientRect().bottom <= box.bottom + 4;
}

function msgTime(ts) {
  return new Date(ts * 1000).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
}

function addMsg(text, cls, ts) {
  const div = document.createElement('div');
  div.className = 'msg ' + cls;
  div.dataset.raw = text || '';
  if (cls === 'bot' && text.includes('class="welcome"')) div.classList.add('welcome-msg');
  if (cls === 'bot' && text.startsWith('<div class="welcome">')) { div.innerHTML = text; }
  else { div.textContent = text; }
  if (cls === 'user' && text) {
    const e = document.createElement('button');
    e.type = 'button';
    e.className = 'msg-edit';
    e.title = 'Изменить сообщение';
    e.textContent = '✎';
    e.onclick = () => editMessage(div, text);
    div.appendChild(e);
  }
  const meta = document.createElement('span');
  meta.className = 'msg-meta';
  const tm = document.createElement('span');
  tm.className = 'msg-time';
  tm.textContent = msgTime(ts || Date.now() / 1000);
  const cp = document.createElement('button');
  cp.type = 'button';
  cp.className = 'msg-copy';
  cp.title = 'Копировать сообщение';
  cp.textContent = '⧉';
  cp.onclick = () => {
    const body = div.querySelector('.reply-body');
    const txt = div.dataset.raw || (body ? body.innerText : div.innerText) || '';
    const done = () => {
      cp.textContent = '\u2713'; cp.classList.add('ok');
      setTimeout(() => { cp.textContent = '\u29c9'; cp.classList.remove('ok'); }, 1200);
    };
    const fallback = () => {
      const ta = document.createElement('textarea');
      ta.value = txt; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select();
      try { document.execCommand('copy'); } catch (err) { }
      ta.remove(); done();
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(done).catch(fallback);
    } else { fallback(); }
  };
  meta.appendChild(tm);
  meta.appendChild(cp);
  div.appendChild(meta);
  messagesEl.appendChild(div);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return div;
}

async function editMessage(node, text) {
  if (busy) return;
  try {
    if (chatId) {
      const r = await fetch('/api/chat/truncate', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chat_id: chatId, text: text })
      });
      const d = await r.json();
      if (!d.ok) return;
    }
    while (node.nextSibling) node.nextSibling.remove();
    node.remove();
    input.value = text;
    fitInput();
    input.focus();
    refreshChatList();
  } catch (err) { }
}

let fileSizes = {};

function addAttachments(div, names) {
  if (!names || !names.length) return;
  const wrap = document.createElement('div');
  wrap.className = 'atts';
  for (const n of names) {
    const a = document.createElement('a');
    a.className = 'att';
    const ico = document.createElement('span');
    ico.className = 'ico';
    if (archIco(n)) { ico.innerHTML = archIconSvg(); }
    else { ico.textContent = iconFor(n); }
    a.appendChild(ico);
    const label = document.createElement('span');
    label.className = 'name';
    label.textContent = n;
    a.appendChild(label);
    if (fileSizes[n] !== undefined) {
      const sz = document.createElement('span');
      sz.className = 'sz';
      sz.textContent = fmtSize(fileSizes[n]);
      a.appendChild(sz);
    }
    a.onclick = () => openPreview(n);
    wrap.appendChild(a);
  }
  div.appendChild(wrap);
  for (const n of names) {
    if (SVG_EXTS.includes(extOf(n))) {
      const img = document.createElement('img');
      img.className = 'inline-svg';
      img.src = '/api/download/' + encodeURIComponent(n);
      div.appendChild(img);
    }
  }
}

const modal = document.getElementById('modal');
const modalTitle = document.getElementById('modal-title');
const modalBody = document.getElementById('modal-body');
const modalDl = document.getElementById('modal-dl');
const modalCopy = document.getElementById('modal-copy');
modalCopy.onclick = async () => {
  try {
    const src = modalDl.href;
    const blob = await (await fetch(src)).blob();
    await navigator.clipboard.write([new ClipboardItem({ [blob.type]: blob })]);
    modalCopy.textContent = 'Скопировано';
    setTimeout(() => { modalCopy.textContent = 'Копировать'; }, 1500);
  } catch (e) {
    modalCopy.textContent = 'Не удалось скопировать';
    setTimeout(() => { modalCopy.textContent = 'Копировать'; }, 1500);
  }
};
document.getElementById('modal-close').onclick = () => { modal.hidden = true; };
modal.onclick = e => { if (e.target === modal) modal.hidden = true; };
document.addEventListener('keydown', e => { if (e.key === 'Escape') modal.hidden = true; });

function fmtSize(b) {
  if (b > 1073741824) return (b / 1073741824).toFixed(2) + ' ГБ';
  if (b > 1048576) return (b / 1048576).toFixed(1) + ' МБ';
  if (b > 1024) return (b / 1024).toFixed(1) + ' КБ';
  return b + ' Б';
}

async function openPreview(name) {
  modalTitle.textContent = name;
  modalDl.href = '/api/download/' + encodeURIComponent(name);
  modalDl.download = name;
  modalDl.hidden = false;
  modalBody.innerHTML = '<span class="empty">Загрузка...</span>';
  modal.classList.remove('imgmode');
  modalCopy.hidden = true;
  modal.hidden = false;
  try {
    const r = await fetch('/api/preview/' + encodeURIComponent(name));
    const data = await r.json();
    if (data.kind === 'image') {
      modal.classList.add('imgmode');
      modalCopy.hidden = false;
      const img = document.createElement('img');
      img.src = '/api/download/' + encodeURIComponent(name);
      modalBody.innerHTML = '';
      modalBody.appendChild(img);
    } else if (data.kind === 'text') {
      modalBody.innerHTML = '';
      const pre = document.createElement('pre');
      pre.textContent = data.content;
      modalBody.appendChild(pre);
    } else if (data.kind === 'archive') {
      const list = document.createElement('div');
      list.className = 'arch-list';
      for (const it of data.entries) {
        const row = document.createElement('div');
        row.className = 'arch-row';
        const n = document.createElement('span');
        n.className = 'n'; n.textContent = it.name;
        const s = document.createElement('span');
        s.className = 's'; s.textContent = fmtSize(it.size_bytes);
        row.appendChild(n); row.appendChild(s);
        list.appendChild(row);
      }
      modalBody.innerHTML = '';
      modalBody.appendChild(list);
    } else if (data.kind === 'error') {
      modalBody.innerHTML = '';
      modalBody.innerHTML = '<span class="empty">' + esc(data.message) + '</span>';
    } else {
      modalBody.innerHTML = '<span class="empty">Предпросмотр для этого типа файла недоступен — скачайте его.</span>';
    }
  } catch (e) {
    modalBody.innerHTML = '<span class="empty">Ошибка загрузки предпросмотра.</span>';
  }
}

async function refreshFiles() {
  const r = await fetch('/api/files');
  const files = await r.json();
  filesEl.innerHTML = '';
  fileSizes = {};
  for (const f of files) fileSizes[f.name] = f.size_bytes;
  updateQuickButtons();
  if (!files.length) {
    filesEl.innerHTML = '<span class="empty">Файлов пока нет.</span>';
    updateQuickButtons();
    return;
  }
  for (const f of files) {
    const d = document.createElement('div');
    d.className = 'file';
    if (isImg(f.name)) {
      const img = document.createElement('img');
      img.className = 'thumb';
      img.loading = 'lazy';
      img.src = '/api/download/' + encodeURIComponent(f.name);
      img.onerror = () => { const ic = document.createElement('span'); ic.className = 'ico'; ic.textContent = iconFor(f.name); img.replaceWith(ic); };
      d.appendChild(img);
    } else {
      const ico = document.createElement('span');
      ico.className = 'ico';
      if (archIco(f.name)) { ico.innerHTML = archIconSvg(); }
      else { ico.textContent = iconFor(f.name); }
      d.appendChild(ico);
    }
    const a = document.createElement('a');
    a.textContent = f.name;
    a.title = f.name;
    a.onclick = () => openPreview(f.name);
    const s = document.createElement('span');
    s.className = 'size';
    s.textContent = fmtSize(f.size_bytes);
    d.appendChild(a);
    d.appendChild(s);
    filesEl.appendChild(d);
  }
  updateQuickButtons();
}

function renderChips() {
  chips.innerHTML = '';
  pending.forEach((n, i) => {
    const c = document.createElement('span'); c.className = 'chip';
    if (archIco(n)) { c.innerHTML = archIconSvg() + ' ' + esc(n); }
    else { c.textContent = iconFor(n) + ' ' + n; }
    const x = document.createElement('button');
    x.className = 'chip-x'; x.type = 'button';
    x.title = 'Убрать вложение'; x.textContent = '✕';
    x.onclick = () => {
      pending.splice(i, 1); renderChips();
    };
    c.appendChild(x);
    chips.appendChild(c);
  });
}

attach.onclick = () => fileinput.click();
const upring = document.getElementById('upring');
const upringTxt = document.getElementById('upring-txt');
const upFg = upring.querySelector('.up-fg');
const UP_CIRC = 2 * Math.PI * 19;
upFg.style.strokeDasharray = UP_CIRC;
let upTotal = 0, upLoaded = 0, upActive = 0;
function hideUpRing() { upring.hidden = true; upTotal = 0; upLoaded = 0; }
function upRingUpdate() {
  if (upTotal <= 0) return;
  const pct = Math.min(100, Math.round(upLoaded / upTotal * 100));
  upFg.style.strokeDashoffset = UP_CIRC * (1 - pct / 100);
  upringTxt.textContent = pct + '%';
  if (pct >= 100) setTimeout(() => { if (upActive <= 0) hideUpRing(); }, 600);
}
function uploadOne(f) {
  return new Promise((resolve) => {
    pending.push(f.name);
    renderChips();
    upActive++;
    upTotal += (f.size || 0);
    upring.hidden = false;
    upRingUpdate();
    const fd = new FormData();
    fd.append('file', f);
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/upload');
    let last = 0;
    if (xhr.upload) {
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) { upLoaded += e.loaded - last; last = e.loaded; upRingUpdate(); }
      };
    }
    xhr.onload = () => {
      upActive--;
      try {
        const d = JSON.parse(xhr.responseText || '{}');
        if (xhr.status === 200) {
          if (d.duplicate && d.saved) {
            const i = pending.indexOf(f.name);
            if (i >= 0) pending[i] = d.saved;
            renderChips();
          }
          if (d.unpacked) addMsg('📦 ' + f.name + ' распакован в папку ' + d.unpacked + ' (' + d.unpacked_files + ' файлов). Файлы готовы — агент увидит их сам.', 'bot');
          else if (d.unpacked_error) addMsg('⚠️ Не удалось распаковать ' + f.name + ': ' + d.unpacked_error, 'bot');
        }
        else { addMsg('Ошибка загрузки: ' + (d.error || f.name), 'bot error'); }
      } catch (e) { addMsg('Ошибка загрузки: ' + f.name, 'bot error'); }
      if (upActive <= 0) setTimeout(() => { if (upActive <= 0) hideUpRing(); }, 600);
      resolve();
    };
    xhr.onerror = () => {
      upActive--;
      addMsg('⚠️ Не удалось загрузить ' + f.name + ' — сервер не ответил. Попробуй ещё раз.', 'bot error');
      if (upActive <= 0) setTimeout(() => { if (upActive <= 0) hideUpRing(); }, 600);
      resolve();
    };
    xhr.send(fd);
  });
}

async function uploadFiles(fileList) {
  status.textContent = 'Загрузка...';
  await Promise.all([...fileList].map(uploadOne));
  status.textContent = '🐵 Noggit Ассистент ожидает запроса';
  refreshFiles();
}

fileinput.onchange = async () => { await uploadFiles(fileinput.files); fileinput.value = ''; };

async function contentName(f, ext) {
  try {
    const buf = await f.arrayBuffer();
    if (window.crypto && crypto.subtle) {
      const h = await crypto.subtle.digest('SHA-256', buf);
      return 'paste_' + [...new Uint8Array(h)].slice(0, 10).map(b => b.toString(16).padStart(2, '0')).join('') + ext;
    }
    const u8 = new Uint8Array(buf);
    let h1 = 0x811c9dc5, h2 = 0x01000193;
    for (let i = 0; i < u8.length; i++) { h1 = ((h1 ^ u8[i]) * 0x01000193) >>> 0; h2 = ((h2 * 31) + u8[i]) >>> 0; }
    return 'paste_' + h1.toString(16).padStart(8, '0') + h2.toString(16).padStart(8, '0') + '_' + u8.length.toString(36) + ext;
  } catch (err) {
    return 'paste_' + Date.now() + '_' + Math.floor(Math.random() * 1000) + ext;
  }
}

document.addEventListener('paste', async e => {
  if (busy || !e.clipboardData) return;
  const files = [];
  for (const it of e.clipboardData.items) {
    if (it.kind !== 'file') continue;
    const f = it.getAsFile();
    if (!f) continue;
    const origName = (f.name || '').trim();
    let ext = origName.includes('.') ? origName.slice(origName.lastIndexOf('.')).toLowerCase() : '';
    if (!ext) ext = (f.type && f.type.startsWith('image/')) ? '.' + f.type.split('/')[1].replace('jpeg', 'jpg') : '.bin';
    const name = await contentName(f, ext);
    if (files.some(x => x.name === name)) continue;
    files.push(new File([f], name, { type: f.type || 'application/octet-stream' }));
  }
  if (files.length) { e.preventDefault(); uploadFiles(files); }
});

let dragDepth = 0;
window.addEventListener('dragenter', e => { e.preventDefault(); dragDepth++; dropzone.hidden = false; });
window.addEventListener('dragleave', e => {
  e.preventDefault();
  dragDepth--;
  if (dragDepth <= 0) { dragDepth = 0; dropzone.hidden = true; }
});
window.addEventListener('dragover', e => e.preventDefault());
window.addEventListener('drop', e => {
  e.preventDefault();
  dragDepth = 0;
  dropzone.hidden = true;
  if (!busy && e.dataTransfer && e.dataTransfer.files.length) uploadFiles(e.dataTransfer.files);
});

function esc(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function renderMd(t) {
  let html = esc(t);
  html = html.replace(/__([^_\n]+)__/g, '<u>$1</u>');
  html = html.replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>');
  html = html.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<i>$2</i>');
  html = html.replace(/`([^`\n]+)`/g, '<code>$1</code>');
  const lines = html.split('\n');
  let out = '', inList = false;
  for (const line of lines) {
    const m = line.match(/^\s*(?:[-•*])\s+(.*)$/);
    if (m) {
      if (!inList) { out += '<ul>'; inList = true; }
      out += '<li>' + m[1] + '</li>';
    } else {
      if (inList) { out += '</ul>'; inList = false; }
      if (line.trim()) out += '<p>' + line + '</p>';
    }
  }
  if (inList) out += '</ul>';
  return out || '<p></p>';
}

function showReply(bot, text, stageLog) {
  const stages = bot.querySelector('.stages');
  const work = bot.querySelector('.working');
  let body = bot.querySelector('.reply-body');
  if (stages) stages.remove();
  if (work) work.remove();
  if (stageLog && stageLog.length) {
    const th = document.createElement('div');
    th.className = 'think';
    const head = document.createElement('button');
    head.type = 'button';
    head.className = 'think-head';
    head.innerHTML = '<span class="chev">\u25B8</span> \u0425\u043E\u0434 \u0440\u0430\u0431\u043E\u0442\u044B (' + stageLog.length + ')';
    const tb = document.createElement('div');
    tb.className = 'think-body';
    for (const it of stageLog) {
      const row = document.createElement('div');
      row.className = 'think-item';
      const ts = document.createElement('span');
      ts.className = 'ts';
      ts.textContent = it.t;
      const nm = document.createElement('span');
      nm.textContent = it.s;
      row.appendChild(ts);
      row.appendChild(nm);
      tb.appendChild(row);
    }
    head.onclick = () => th.classList.toggle('open');
    th.appendChild(head);
    th.appendChild(tb);
    bot.appendChild(th);
  }
  if (!body) {
    body = document.createElement('div');
    body.className = 'reply-body';
    bot.appendChild(body);
  }
  body.innerHTML = renderMd(text);
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function fmtElapsed(ms) {
  const s = ms / 1000;
  if (s < 60) return s.toFixed(1).replace('.', ',') + ' с';
  const m = Math.floor(s / 60);
  const rest = Math.round(s % 60);
  return m + ' мин ' + rest + ' с';
}

let activeAbort = null;

function stopAgentRun() {
  try { fetch('/api/cancel', { method: 'POST' }).catch(() => { }); } catch (err) { }
  if (activeAbort) activeAbort.abort();
}

function addRegen(bot) {
  const r = document.createElement('button');
  r.type = 'button';
  r.className = 'regen';
  r.textContent = '🔄 Ещё вариант';
  r.onclick = () => { if (!busy) doSend({ regenerate: true, bot: bot }); };
  bot.appendChild(r);
}

function addFeedback(bot, reply) {
  const bar = document.createElement('span');
  bar.className = 'fb-bar';
  const mk = (icon, val, title) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'fb-btn';
    b.textContent = icon;
    b.title = title;
    b.onclick = () => {
      bar.querySelectorAll('.fb-btn').forEach(x => x.classList.remove('ok'));
      b.classList.add('ok');
      try {
        fetch('/api/feedback', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ chat_id: chatId, rating: val, message: (reply || '').slice(0, 2000) }) });
      } catch (err) { }
    };
    return b;
  };
  bar.appendChild(mk('\ud83d\udc4d', 'up', '\u0425\u043e\u0440\u043e\u0448\u0438\u0439 \u043e\u0442\u0432\u0435\u0442'));
  bar.appendChild(mk('\ud83d\udc4e', 'down', '\u041f\u043b\u043e\u0445\u043e\u0439 \u043e\u0442\u0432\u0435\u0442'));
  bot.appendChild(bar);
}

let promptHistory = [];
try { promptHistory = JSON.parse(localStorage.getItem('noggit_prompt_history') || '[]') || []; } catch (e) { promptHistory = []; }
function rememberPrompt(text) {
  const t = (text || '').trim();
  if (!t) return;
  promptHistory = [t].concat(promptHistory.filter(x => x !== t)).slice(0, 10);
  try { localStorage.setItem('noggit_prompt_history', JSON.stringify(promptHistory)); } catch (err) { }
}
const histbtn = document.getElementById('histbtn');
const histmenu = document.getElementById('histmenu');
function renderHistMenu() {
  histmenu.innerHTML = '';
  if (!promptHistory.length) {
    const e = document.createElement('div');
    e.className = 'hist-empty';
    e.textContent = '\u041f\u043e\u043a\u0430 \u043f\u0443\u0441\u0442\u043e \u2014 \u0437\u0430\u0434\u0430\u0439 \u043f\u0435\u0440\u0432\u044b\u0439 \u0432\u043e\u043f\u0440\u043e\u0441';
    histmenu.appendChild(e);
    return;
  }
  promptHistory.forEach(t => {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = t;
    b.title = t;
    b.onclick = () => { input.value = t; fitInput(); input.focus(); histmenu.hidden = true; };
    histmenu.appendChild(b);
  });
}
if (histbtn && histmenu) {
  histbtn.onclick = () => { if (histmenu.hidden) renderHistMenu(); histmenu.hidden = !histmenu.hidden; };
  document.addEventListener('click', (e) => {
    if (!histmenu.hidden && !histmenu.contains(e.target) && e.target !== histbtn) histmenu.hidden = true;
  });
}

function notifyDone() {
  if (!document.hidden) return;
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (Ctx) {
      const ctx = window._dingCtx || (window._dingCtx = new Ctx());
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.connect(g); g.connect(ctx.destination);
      o.frequency.value = 880;
      g.gain.setValueAtTime(0.08, ctx.currentTime);
      g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.35);
      o.start(); o.stop(ctx.currentTime + 0.4);
    }
  } catch (e) {}
  if (window.Notification && Notification.permission === 'granted') {
    try { new Notification('Noggit Ассистент', { body: 'Агент закончил ответ' }); } catch (e) {}
  }
}

async function doSend(opts) {
  opts = opts || {};
  if (busy) return;
  if (window.Notification && Notification.permission === 'default') {
    try { Notification.requestPermission(); } catch (e) {}
  }
  const t0 = performance.now();
  let text;
  let bot;
  let sendAtts = [];
  if (opts.regenerate) {
    text = '';
    if (opts.bot) opts.bot.remove();
    bot = addMsg('', 'bot');
  } else {
    text = input.value.trim();
    if (!text && !pending.length) return;
    sendAtts = pending.slice();
    const u = addMsg(text, 'user');
    addAttachments(u, sendAtts);
    rememberPrompt(text);
    input.value = '';
    fitInput();
    chips.innerHTML = '';
    pending = [];
    bot = addMsg('', 'bot');
  }
  activeAbort = new AbortController();
  send.classList.add('stop');
  send.textContent = '\u2715';
  send.title = 'Остановить';
  busy = true;
  status.textContent = '🐵 Агент работает... (Enter — дополнить запрос, Esc — остановить)';
  const tickTimer = setInterval(() => {
    if (busy) status.textContent = '🐵 Агент работает... ' + Math.round((performance.now() - t0) / 1000) + ' с (Enter — дополнить)';
  }, 1000);
  const phrases = ['Анализирую запрос…', 'Изучаю файлы и историю чата…', 'Ищу решение…', 'Готовлю ответ…'];
  let phraseIx = 0;
  const work = document.createElement('span');
  work.className = 'working';
  work.innerHTML = '<span class="spin"></span><span class="txt">' + phrases[0] + '</span>';
  bot.appendChild(work);
  let phraseTimer = setInterval(() => {
    phraseIx = (phraseIx + 1) % phrases.length;
    const t = work.querySelector('.txt');
    if (t) t.textContent = phrases[phraseIx];
  }, 2400);
  let gotText = false, errorText = '', reply = '', atts = [];
  const stageLog = [];
  try {
    try {
    const r = await fetch('/api/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: text, regenerate: !!opts.regenerate, thoughtful: thoughtfulMode, chat_id: chatId, attachments: sendAtts }),
      signal: activeAbort.signal
    });
    if (!r.ok || !r.body) {
      const e = await r.json().catch(() => ({}));
      errorText = e.error || 'Ошибка запроса';
    } else {
      const reader = r.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      while (true) {
        const res = await Promise.race([
          reader.read().catch(err => ({ read_error: err })),
          new Promise(res => setTimeout(() => res({ stalled: true }), 300000))
        ]);
        if (res && res.stalled) {
          errorText = '⚠️ Нейросеть молчит слишком долго — соединение потеряно. Отправь запрос ещё раз.';
          try { stopAgentRun(); } catch (err) { }
          break;
        }
        if (res && res.read_error) { throw res.read_error; }
        const {done, value} = res;
        if (done) break;
        buf += dec.decode(value, {stream: true});
        let idx;
        while ((idx = buf.indexOf('\n')) >= 0) {
          const line = buf.slice(0, idx).trim();
          buf = buf.slice(idx + 1);
          if (!line) continue;
          let data;
          try { data = JSON.parse(line); } catch (err) { continue; }
          if (data.reset_text) { reply = ''; }
          if (data.stage) {
            const stageLabel = data.detail ? data.stage + ' — ' + data.detail : data.stage;
            stageLog.push({ t: ((performance.now() - t0) / 1000).toFixed(1) + ' \u0441', s: stageLabel });
            if (phraseTimer) { clearInterval(phraseTimer); phraseTimer = null; }
            const wt = work.querySelector('.txt');
            if (wt) wt.textContent = data.stage;
          }
          else if (data.delta) { gotText = true; reply += data.delta; }
          else if (data.done) {
            if (data.reply) { gotText = true; reply = data.reply; }
            atts = data.attachments || [];
            if (data.chat_id) { chatId = data.chat_id; localStorage.setItem('noggit_chat_id', chatId); refreshChatList(); }
          }
          else if (data.error) { errorText = data.error; checkQuota(); }
        }
      }
      if (errorText) { renderError(bot, errorText); }
      else if (gotText) { showReply(bot, reply, stageLog); }
      else { bot.textContent = '(пустой ответ)'; }
      if (gotText && !errorText) {
        const t = document.createElement('span');
        t.className = 'resp-time';
        t.textContent = '⏱ Ответ подготовлен за ' + fmtElapsed(performance.now() - t0);
        bot.appendChild(t);
        addRegen(bot);
        addFeedback(bot, reply);
      }
      addAttachments(bot, atts);
    }
    } catch (e) {
      if (e && e.name === 'AbortError') {
        bot.className = 'msg bot';
        bot.textContent = '\u270b \u041e\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d\u043e.';
      } else {
        bot.className = 'msg bot error';
        bot.textContent = 'Ошибка соединения: ' + e;
      }
    }
  } finally {
    clearInterval(phraseTimer);
    clearInterval(tickTimer);
    const w = bot.querySelector('.working');
    if (w) w.remove();
    send.classList.remove('stop');
    send.textContent = '\u2191';
    send.title = 'Отправить';
    activeAbort = null;
    busy = false;
    status.textContent = '🐵 Noggit Ассистент ожидает запроса';
    refreshFiles();
    notifyDone();
  }
}

const WELCOME = `<div class="welcome"><span class="welcome-title">🗺️ Привет! Я твой Noggit <span class="accent-red">Red</span> Ассистент</span>
<p class="welcome-sub">Я не консультирую и не рассказываю, «как сделать самому», — я сам правлю файлы карт. Скажи словами, что нужно, и получишь готовые файлы кнопками прямо в ответе.</p>
<div class="welcome-grid">
<div class="welcome-item"><b>🏔️ Рельеф</b><span>сгенерирую гору, холм, плато или ущелье под стилистику зоны, добавлю эрозию и выветривание, подниму/опущу любой участок — на одной плитке или сразу на всей карте</span></div>
<div class="welcome-item"><b>🌲 Объекты</b><span>перенесу, поверну или увеличу деревья и постройки (M2 и WMO) в выбранном месте</span></div>
<div class="welcome-item"><b>💧 Вода</b><span>найду, где на карте есть вода и почему её не видно; чиню испорченные флаги воды. Уровень и форму воды меняет только сам Noggit Red — я честно скажу, где именно</span></div>
<div class="welcome-item"><b>🧵 Швы и горизонт</b><span>уберу разрывы рельефа на стыках плиток и починю дальний горизонт (файлы WDL)</span></div>
<div class="welcome-item"><b>🗺️ Превью и поиск места</b><span>нарисую карту картинкой, найду плитку по координатам из игры или по твоему скриншоту</span></div>
<div class="welcome-item"><b>📦 Архивы и файлы</b><span>сам распакую rar/zip до 1 ГБ, сам найду нужные файлы во всех вложенных папках, сам проверю карту после правок</span></div>
</div>
<p class="welcome-sub" style="margin-bottom:8px"><b>Как со мной работать:</b></p>
<div class="welcome-hint" style="margin-bottom:8px">1. Прикрепи архив с картой кнопкой <b>+ Файлы</b> (или кинь файл прямо в чат) — либо я сам возьму карту из папок, которые ты указал в «📁 Пути к папкам».<br>2. Скажи, что сделать — своими словами, можно с кусочка скриншота.<br>3. Забери изменённые файлы кнопками в моём ответе. Я ничего не пишу в Noggit Red и в игровой клиент — установку и конвертацию ты делаешь сам, когда захочешь.</div>
<div class="welcome-hint"><b>Примеры запросов:</b> «почини воду на Нордсколе, плитка 17_24» · «подними рельеф на 20 в радиусе 100 от центра тайла» · «вот скриншот с Нордскола — найди это место и выровняй» · «проверь всю карту и почини швы»</div></div>`;

function chatDate(ts) {
  const d = new Date(ts * 1000);
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  const yesterday = new Date(now); yesterday.setDate(now.getDate() - 1);
  const time = d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  if (sameDay) return time;
  if (d.toDateString() === yesterday.toDateString()) return 'вчера, ' + time;
  const sameYear = d.getFullYear() === now.getFullYear();
  const date = d.toLocaleDateString('ru-RU', sameYear ? { day: '2-digit', month: 'short' } : { day: '2-digit', month: 'short', year: '2-digit' });
  return date + ', ' + time;
}

async function refreshChatList() {
  try {
    const r = await fetch('/api/chats');
    const chats = await r.json();
    chatitems.innerHTML = '';
    if (!chats.length) { chatitems.innerHTML = '<span class="empty">Чатов пока нет.</span>'; return; }
    for (const c of chats) {
      const it = document.createElement('div');
      it.className = 'chat-item' + (c.id === chatId ? ' active' : '');
      const t = document.createElement('span'); t.className = 't'; t.textContent = c.title;
      const d = document.createElement('span'); d.className = 'd'; d.textContent = chatDate(c.updated);
      const x = document.createElement('span'); x.className = 'x'; x.textContent = '✕'; x.title = 'Удалить чат';
      it.appendChild(t); it.appendChild(d); it.appendChild(x);
      it.onclick = () => openChat(c.id);
      x.onclick = e => { e.stopPropagation(); deleteChat(c.id); };
      chatitems.appendChild(it);
    }
  } catch (e) { }
}

async function openChat(id) {
  if (busy) return;
  try {
    const r = await fetch('/api/chats/' + encodeURIComponent(id));
    if (!r.ok) { startEmptyChat(); return; }
    const chat = await r.json();
    chatId = chat.id;
    localStorage.setItem('noggit_chat_id', chatId);
    messagesEl.innerHTML = '';
    if (!chat.messages.length) { addMsg(WELCOME, 'bot'); }
    for (const m of chat.messages) {
      if (m.role === 'user') { const u = addMsg(m.text, 'user', m.ts); addAttachments(u, m.attachments); }
      else { const b = addMsg('', 'bot', m.ts); showReply(b, m.text || ''); addAttachments(b, m.attachments); }
    }
    refreshChatList();
  } catch (e) { }
}

function startEmptyChat() {
  chatId = null;
  localStorage.removeItem('noggit_chat_id');
  messagesEl.innerHTML = '';
  addMsg(WELCOME, 'bot');
  refreshChatList();
}

newchat.onclick = () => { if (!busy) startEmptyChat(); };

const QA_PROMPTS = {
  check: 'Проверь все файлы .adt в рабочей папке инструментом adt_check по очереди и кратко сообщи: в каких файлах есть проблемы и как их исправить. Алгоритм: 1) список файлов .adt; 2) adt_check для каждого; 3) сводка проблем + что делать. Если файлов нет — скажи об этом.',
  audit: 'Сделай полный аудит карты: найди .wdt в рабочей папке, запусти adt_audit_map и расскажи, какие тайлы есть на диске, чего не хватает по WDT, какие проблемы нашлись в тайлах и что исправить в первую очередь.',
  changes: 'Посмотри файлы в рабочей папке (search_workspace_files и list_backups), найди недавно изменённые файлы карт, для них запусти adt_info и сравни с бэкапами. Расскажи по-простому, что именно менялось.',
  unpack: 'Посмотри содержимое приложенного архива (list_archive_contents) и распакуй его в рабочую папку (extract_archive), затем покажи список распакованных файлов.'
};
document.querySelectorAll('#quick button').forEach(b => {
  b.onclick = () => {
    if (busy) return;
    input.value = QA_PROMPTS[b.dataset.qa];
    fitInput();
    doSend();
  };
});
function updateQuickButtons() {
  document.querySelectorAll('#quick button').forEach(b => { b.disabled = false; });
}

let confirmCb = null;
function askConfirm(text, cb) {
  document.getElementById('confirm-text').textContent = text;
  confirmCb = cb;
  document.getElementById('confirmmodal').hidden = false;
}
document.getElementById('confirm-ok').onclick = () => {
  document.getElementById('confirmmodal').hidden = true;
  const cb = confirmCb; confirmCb = null;
  if (cb) cb();
};
document.getElementById('confirm-cancel').onclick = () => {
  document.getElementById('confirmmodal').hidden = true;
  confirmCb = null;
};

async function deleteChat(id) {
  if (busy) return;
  askConfirm('Удалить этот чат? Восстановить его будет нельзя.', async () => {
    try { await fetch('/api/chats/' + encodeURIComponent(id), { method: 'DELETE' }); } catch (e) { }
    if (id === chatId) { startEmptyChat(); } else { refreshChatList(); }
  });
}

send.onclick = () => {
  if (busy) { stopAgentRun(); return; }
  doSend();
};

async function doSteer() {
  const text = input.value.trim();
  if (!text) return;
  input.value = '';
  input.style.height = 'auto';
  input.style.height = Math.min(140, input.scrollHeight) + 'px';
  try {
    const r = await fetch('/api/chat/steer', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_id: chatId, message: text })
    });
    const d = await r.json().catch(() => ({}));
    if (r.status === 409 && d.error && /не работает|уже завершил/.test(d.error)) {
      if (activeAbort) activeAbort.abort();
      resendAsNormal(text, 0);
    } else if (!r.ok || d.error) {
      addMsg(text, 'user');
      addMsg('⚠️ ' + (d.error || 'Не удалось передать сообщение агенту.'), 'bot');
    } else {
      addMsg(text, 'user');
      addMsg('✅ Сообщение передано агенту — он учтёт его в работе. Остановка — Esc.', 'bot');
    }
  } catch (err) {
    addMsg(text, 'user');
    addMsg('⚠️ Ошибка передачи сообщения агенту — повтори его после ответа.', 'bot');
  }
}

function resendAsNormal(text, tries) {
  if (busy) {
    if (tries < 12) { setTimeout(() => resendAsNormal(text, tries + 1), 250); }
    else { addMsg(text, 'user'); addMsg('⚠️ Не удалось отправить автоматически — отправь это сообщение ещё раз.', 'bot'); }
    return;
  }
  input.value = text;
  doSend();
}

const tipEl = document.createElement('div');
tipEl.id = 'tooltip';
tipEl.hidden = true;
document.body.appendChild(tipEl);
document.querySelectorAll('[title]').forEach((el) => {
  el.dataset.tip = el.getAttribute('title');
  el.removeAttribute('title');
});
let tipTimer = null;
function showTip(el) {
  clearTimeout(tipTimer);
  tipTimer = setTimeout(() => {
    tipEl.textContent = el.dataset.tip || '';
    if (!tipEl.textContent) return;
    tipEl.hidden = false;
    const r = el.getBoundingClientRect();
    const tw = tipEl.offsetWidth, th = tipEl.offsetHeight;
    let x = r.left + r.width / 2 - tw / 2;
    x = Math.max(8, Math.min(x, window.innerWidth - tw - 8));
    let y = r.top - th - 8;
    if (y < 8) y = r.bottom + 8;
    tipEl.style.left = x + 'px';
    tipEl.style.top = y + 'px';
  }, 300);
}
document.addEventListener('mouseover', (e) => {
  const el = e.target.closest && e.target.closest('[data-tip], [title]');
  if (!el) return;
  if (el.hasAttribute('title')) {
    el.dataset.tip = el.getAttribute('title');
    el.removeAttribute('title');
  }
  showTip(el);
});
document.addEventListener('mouseout', (e) => {
  const el = e.target.closest && e.target.closest('[data-tip]');
  if (el) { clearTimeout(tipTimer); tipEl.hidden = true; }
});

const busyWarn = document.getElementById('busywarn');
let busyWarnTimer = null;
function showBusyWarn(text) {
  busyWarn.textContent = text;
  busyWarn.hidden = false;
  if (busyWarnTimer) clearTimeout(busyWarnTimer);
  busyWarnTimer = setTimeout(() => { busyWarn.hidden = true; }, 15000);
}

let ollamaNoteShown = false;
async function maybeOllamaLoadNote(loaded) {
  if (ollamaNoteShown || busy) { return; }
  if (loaded === undefined) {
    try {
      const r = await fetch('/api/backend');
      const d = await r.json();
      loaded = d.ollama_model_loaded;
    } catch (e) { return; }
  }
  if (loaded === false && !busy) {
    ollamaNoteShown = true;
    showBusyWarn('ℹ️ Модель Ollama ещё не в памяти — первый запрос загрузит её (до минуты).');
  }
}

const modelBtn = document.getElementById('model-btn');
const modelMenu = document.getElementById('model-menu');
const modelCur = document.getElementById('model-cur');
const modelBox = document.getElementById('modelbox');
let currentModel = '';
function modelLabel(m) {
  if (/^gemini-3\.8-flash$/i.test(m)) return '\u2728 \u0423\u043c\u043d\u0430\u044f \u0438 \u0431\u044b\u0441\u0442\u0440\u0430\u044f (Gemini)';
  if (/^gemini-3\.6-flash$/i.test(m)) return '\u2728 \u0423\u043c\u043d\u0430\u044f (Gemini)';
  if (/^gemini-3\.[15]-flash-lite$/i.test(m)) return '\u2728 \u041b\u0451\u0433\u043a\u0430\u044f (Gemini)';
  if (/^@cf\/openai\/gpt-oss-120b$/i.test(m)) return '\ud83d\ude80 \u0423\u043c\u043d\u0430\u044f \u0438 \u0431\u044b\u0441\u0442\u0440\u0430\u044f (Cloudflare)';
  if (/^@cf\/openai\/gpt-oss-20b$/i.test(m)) return '\u26a1 \u0411\u044b\u0441\u0442\u0440\u0430\u044f (Cloudflare)';
  if (/^@cf\/meta\/llama-3\.3-70b/i.test(m)) return '\ud83e\udde0 \u0423\u043c\u043d\u0430\u044f (Cloudflare)';
  if (/^openai\/gpt-oss-120b$/i.test(m)) return '\ud83d\ude80 \u0423\u043c\u043d\u0430\u044f \u0438 \u0431\u044b\u0441\u0442\u0440\u0430\u044f (Groq)';
  if (/^openai\/gpt-oss-20b$/i.test(m)) return '\ud83d\ude80 \u041b\u0451\u0433\u043a\u0430\u044f (Groq)';
  if (/^qwen\/qwen3-32b$/i.test(m)) return '\ud83d\ude80 Qwen3 32b (Groq)';
  if (/^qwen3-coder/i.test(m)) return '🧑‍💻 Кодер (30b) — лучшая для правки файлов';
  if (/^qwen3:30b-a3b/i.test(m)) return '🧠 Умная (30b MoE) — умная и шустрая';
  if (/^qwen3:30b/i.test(m)) return '🧠 Умная (30b) — самая умная, тяжёлая';
  if (/^qwen3:14b/i.test(m)) return 'Продвинутая (14b) — умная';
  if (/^qwen3:8b/i.test(m)) return 'Лёгкая (8b) — быстрая';
  if (/^qwen2\.5:7b/i.test(m)) return 'Лёгкая (7b) — быстрая';
  if (/^qwen2\.5:14b/i.test(m)) return 'Средняя (14b) — умнее';
  if (/^qwen2\.5:32b/i.test(m)) return 'Сложная (32b) — медленная';
  return m;
}
function setModelCurrent(m) {
  currentModel = m || '';
  modelCur.textContent = currentModel ? modelLabel(currentModel) : 'Модель не найдена';
}
function fillModelSelect(models, current) {
  modelMenu.innerHTML = '';
  for (const m of models) {
    const b = document.createElement('button');
    b.type = 'button';
    const lab = document.createElement('span');
    lab.textContent = modelLabel(m);
    const sub = document.createElement('span');
    sub.className = 'm-sub';
    sub.textContent = m;
    b.appendChild(lab);
    b.appendChild(sub);
    b.title = m;
    if (m === current) b.classList.add('sel');
    b.onclick = () => { modelMenu.hidden = true; modelBox.classList.remove('open'); selectModel(m); };
    modelMenu.appendChild(b);
  }
  setModelCurrent(current && models.includes(current) ? current : (models[0] || ''));
}
modelBtn.onclick = (e) => {
  e.stopPropagation();
  modelMenu.hidden = !modelMenu.hidden;
  modelBox.classList.toggle('open', !modelMenu.hidden);
};
document.addEventListener('click', (e) => {
  if (!modelMenu.hidden && !modelBox.contains(e.target)) { modelMenu.hidden = true; modelBox.classList.remove('open'); }
});

const backendBtn = document.getElementById('backend-btn');
const backendMenu = document.getElementById('backend-menu');
const backendBox = document.getElementById('backendbox');
const backendCur = document.getElementById('backend-cur');
const groqKeyInput = document.getElementById('groq-key');
const geminiKeyInput = document.getElementById('gemini-key');
const cfAccountInput = document.getElementById('cf-account');
const cfKeyInput = document.getElementById('cf-key');
let currentBackend = localStorage.getItem('noggit_backend') || 'ollama';
function backendLabel(b) { return b === 'groq' ? '\ud83d\ude80 Groq' : (b === 'gemini' ? '\u2728 Gemini' : (b === 'cf' ? '\ud83d\udfe0 Cloudflare' : '\ud83d\udda5 Ollama')); }
function setBackendLabel(b) {
  currentBackend = b;
  localStorage.setItem('noggit_backend', b);
  backendCur.textContent = backendLabel(b);
  document.getElementById('be-ollama').classList.toggle('sel', b === 'ollama');
  document.getElementById('be-groq').classList.toggle('sel', b === 'groq');
  document.getElementById('be-gemini').classList.toggle('sel', b === 'gemini');
  document.getElementById('be-cf').classList.toggle('sel', b === 'cf');
}
backendBtn.onclick = (e) => {
  e.stopPropagation();
  backendMenu.hidden = !backendMenu.hidden;
  backendBox.classList.toggle('open', !backendMenu.hidden);
};
document.addEventListener('click', (e) => {
  if (!backendMenu.hidden && !backendBox.contains(e.target)) {
    backendMenu.hidden = true;
    backendBox.classList.remove('open');
  }
});
groqKeyInput.addEventListener('click', e => e.stopPropagation());
groqKeyInput.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); switchBackend('groq'); } });
geminiKeyInput.addEventListener('click', e => e.stopPropagation());
geminiKeyInput.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); switchBackend('gemini'); } });
cfAccountInput.addEventListener('click', e => e.stopPropagation());
cfKeyInput.addEventListener('click', e => e.stopPropagation());
cfKeyInput.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); switchBackend('cf'); } });
async function switchBackend(b) {
  if (busy) { showBusyWarn('\u26a0\ufe0f \u0414\u043e\u0436\u0434\u0438\u0441\u044c \u043e\u0442\u0432\u0435\u0442\u0430 \u0430\u0433\u0435\u043d\u0442\u0430 \u2014 \u043f\u043e\u0442\u043e\u043c \u043f\u0435\u0440\u0435\u043a\u043b\u044e\u0447\u0438.'); setBackendLabel(currentBackend); return; }
  const key = b === 'groq' ? groqKeyInput.value.trim() : (b === 'gemini' ? geminiKeyInput.value.trim() : (b === 'cf' ? cfKeyInput.value.trim() : ''));
  const account = b === 'cf' ? cfAccountInput.value.trim() : '';
  backendCur.textContent = '\u041f\u0435\u0440\u0435\u043a\u043b\u044e\u0447\u0430\u044e...';
  try {
    const r = await fetch('/api/backend', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ backend: b, key, account })
    });
    const d = await r.json();
    if (d.backend) {
      setBackendLabel(d.backend);
      backendMenu.hidden = true;
      backendBox.classList.remove('open');
      if (key) { if (b === 'groq') groqKeyInput.value = ''; else if (b === 'gemini') geminiKeyInput.value = ''; else if (b === 'cf') cfKeyInput.value = ''; }
      if (d.backend === 'ollama') { maybeOllamaLoadNote(); }
      await checkHealth();
    } else {
      setBackendLabel(currentBackend);
      showBusyWarn('\u26a0\ufe0f ' + (d.error || '\u041d\u0435 \u0443\u0434\u0430\u043b\u043e\u0441\u044c \u043f\u0435\u0440\u0435\u043a\u043b\u044e\u0447\u0438\u0442\u044c.'));
    }
  } catch (e) {
    setBackendLabel(currentBackend);
    showBusyWarn('\u26a0\ufe0f \u041e\u0448\u0438\u0431\u043a\u0430 \u043f\u0435\u0440\u0435\u043a\u043b\u044e\u0447\u0435\u043d\u0438\u044f \u0431\u044d\u043a\u0435\u043d\u0434\u0430.');
  }
}
document.getElementById('be-ollama').onclick = () => switchBackend('ollama');
document.getElementById('be-groq').onclick = () => switchBackend('groq');
document.getElementById('groq-save').onclick = (e) => { e.stopPropagation(); switchBackend('groq'); };
document.getElementById('be-gemini').onclick = () => switchBackend('gemini');
document.getElementById('gemini-save').onclick = (e) => { e.stopPropagation(); switchBackend('gemini'); };
document.getElementById('be-cf').onclick = () => switchBackend('cf');
document.getElementById('cf-save').onclick = (e) => { e.stopPropagation(); switchBackend('cf'); };
(async () => {
  try {
    const r = await fetch('/api/backend');
    const d = await r.json();
    setBackendLabel(d.backend || 'ollama');
    if ((d.backend || 'ollama') === 'ollama') { maybeOllamaLoadNote(d.ollama_model_loaded); }
  } catch (e) { setBackendLabel('ollama'); }
})();
async function selectModel(m) {
  if (!m || busy) { setModelCurrent(currentModel); return; }
  modelCur.textContent = 'Переключаю...';
  try {
    const r = await fetch('/api/model', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: m })
    });
    const d = await r.json();
    if (d.model) { setModelCurrent(d.model); }
    else { modelCur.textContent = d.error || 'Не удалось переключить модель'; }
  } catch (e) { modelCur.textContent = 'Ошибка переключения модели'; }
  setTimeout(checkHealth, 400);
}

function renderError(bot, text) {
  bot.className = 'msg bot error';
  bot.innerHTML = '';
  const head = document.createElement('div');
  head.className = 'err-head';
  head.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 9v4m0 4h.01M10.3 3.9L1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg><span>Ошибка</span>';
  const body = document.createElement('div');
  body.className = 'err-body';
  body.textContent = text;
  bot.appendChild(head);
  bot.appendChild(body);
}

async function checkQuota() {
  try {
    const r = await fetch('/api/quota');
    const rows = await r.json();
    for (const row of rows) {
      const el = document.querySelector('.quota-row[data-be="' + row.backend + '"]');
      if (!el) continue;
      el.querySelector('.q-dot').className = 'q-dot ' + (row.state || 'gray');
      el.querySelector('.q-text').textContent = row.text || '';
      if (row.detail) { el.dataset.tip = row.detail; } else { el.removeAttribute('data-tip'); }
    }
  } catch (e) { }
}
setInterval(checkQuota, 30000);

async function checkHealth() {
  try {
    const r = await fetch('/api/health');
    const d = await r.json();
    const el = document.getElementById('health');
    const tx = document.getElementById('health-txt');
    el.classList.remove('ok', 'warn', 'down');
    if (d.status === 'ok') {
      el.classList.add('ok');
      tx.textContent = 'Модель готова: ' + modelLabel(d.model);
      el.title = d.vision_ok ? '' : 'Для зрения по скриншотам скачай: ollama pull qwen2.5vl:7b';
    } else if (d.status === 'no_key') {
      el.classList.add('warn');
      tx.textContent = d.hint;
    } else if (d.status === 'no_model') {
      el.classList.add('warn');
      tx.textContent = d.hint;
    } else {
      el.classList.add('down');
      tx.textContent = d.hint;
    }
    if (d.models && d.models.length) fillModelSelect(d.models, d.model);
    else if (d.model) setModelCurrent(d.model);
  } catch (e) { }
}
input.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); if (busy) { doSteer(); } else { doSend(); } }
});
document.addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && (e.key === 'n' || e.key === 'т')) {
    e.preventDefault();
    if (!busy) startEmptyChat();
  } else if ((e.ctrlKey || e.metaKey) && e.code === 'KeyC' && !window.getSelection().isCollapsed) {
    const sel = String(window.getSelection());
    if (sel && navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(sel).catch(() => { });
    }
  } else if (e.key === 'Escape' && busy && activeAbort) {
    stopAgentRun();
  }
});
function fitInput() {
  input.style.height = 'auto';
  input.style.height = Math.min(140, input.scrollHeight) + 'px';
  input.style.overflowY = input.scrollHeight > 140 ? 'auto' : 'hidden';
}
input.addEventListener('input', fitInput);

const exportModal = document.getElementById('export');
document.getElementById('export-close').onclick = () => { exportModal.hidden = true; };
exportModal.onclick = e => { if (e.target === exportModal) exportModal.hidden = true; };
let exportDir = null;
document.getElementById('exportbtn').onclick = () => { if (busy) { showBusyWarn('⚠️ Дождись ответа агента — потом открой экспорт.'); return; } openExport(); };
document.getElementById('cleanbtn').onclick = () => {
  if (busy) { showBusyWarn('⚠️ Дождись ответа агента — потом очищай рабочую папку.'); return; }
  askConfirm('Удалить ВСЕ файлы рабочей папки? Архивы, распакованные карты и результаты правок будут стёрты. Восстановить их будет нельзя (бэкапы правок в папке backups останутся).', async () => {
    try {
      const r = await fetch('/api/workspace/clear', { method: 'POST' });
      const d = await r.json();
      addMsg(d.deleted !== undefined ? '🧹 Рабочая папка очищена: удалено записей — ' + d.deleted + '.' : (d.error || 'Ошибка очистки.'), 'bot');
    } catch (e) { addMsg('Ошибка очистки: ' + e, 'bot'); }
    refreshFiles();
  });
};

async function openExport() {
  const list = document.getElementById('export-list');
  list.innerHTML = '';
  const names = Object.keys(fileSizes);
  if (!names.length) list.innerHTML = '<span class="empty">В рабочей папке пока нет файлов.</span>';
  for (const n of names) {
    const row = document.createElement('label');
    row.className = 'exp-row';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.value = n;
    cb.checked = /_edited/i.test(n) || ADT_EXTS.includes(extOf(n));
    const nm = document.createElement('span');
    nm.className = 'n';
    if (archIco(n)) { nm.innerHTML = archIconSvg() + ' ' + esc(n); }
    else { nm.textContent = iconFor(n) + ' ' + n; }
    const sz = document.createElement('span');
    sz.className = 's';
    sz.textContent = fmtSize(fileSizes[n]);
    row.appendChild(cb); row.appendChild(nm); row.appendChild(sz);
    list.appendChild(row);
  }
  document.getElementById('export-selall').textContent = 'Выбрать всё';
  document.getElementById('export-status').textContent = '';
  exportModal.hidden = false;
}

document.getElementById('export-selall').onclick = () => {
  const boxes = [...document.querySelectorAll('#export-list input')];
  const allChecked = boxes.length > 0 && boxes.every(cb => cb.checked);
  boxes.forEach(cb => { cb.checked = !allChecked; });
  document.getElementById('export-selall').textContent = allChecked ? 'Выбрать всё' : 'Снять всё';
};

document.getElementById('export-pick').onclick = async () => {
  const statusEl = document.getElementById('export-status');
  if (!window.showDirectoryPicker) {
    statusEl.textContent = 'Выбор папки кнопкой работает в Chrome — вы сейчас в Chrome, обновите страницу (Ctrl+F5) или введите путь вручную.';
    return;
  }
  try {
    exportDir = await window.showDirectoryPicker({ mode: 'readwrite' });
    document.getElementById('export-path').value = '';
    statusEl.textContent = 'Папка выбрана: ' + exportDir.name;
  } catch (e) { /* пользователь отменил выбор */ }
};

document.getElementById('export-go').onclick = async () => {
  const statusEl = document.getElementById('export-status');
  const files = [...document.querySelectorAll('#export-list input:checked')].map(cb => cb.value);
  if (!files.length) { statusEl.textContent = 'Отметьте хотя бы один файл.'; return; }
  const manualPath = document.getElementById('export-path').value.trim();
  if (manualPath) {
    statusEl.textContent = 'Копирую...';
    try {
      const r = await fetch('/api/export', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dest: manualPath, files })
      });
      const data = await r.json();
      if (data.copied !== undefined) {
        statusEl.textContent = 'Готово: скопировано ' + data.copied + ' файл(ов) в выбранную папку.';
      } else { statusEl.textContent = data.error || 'Ошибка экспорта.'; }
    } catch (e) { statusEl.textContent = 'Ошибка экспорта: ' + e; }
    return;
  }
  if (!exportDir) { statusEl.textContent = 'Сначала выберите папку или введите путь вручную.'; return; }
  statusEl.textContent = 'Копирую...';
  let ok = 0, fail = 0;
  for (const n of files) {
    try {
      const r = await fetch('/api/download/' + encodeURIComponent(n));
      if (!r.ok) throw new Error('файл недоступен');
      const parts = n.split('/');
      const fileName = parts.pop();
      let dir = exportDir;
      for (const p of parts) dir = await dir.getDirectoryHandle(p, { create: true });
      const fh = await dir.getFileHandle(fileName, { create: true });
      const w = await fh.createWritable();
      await w.write(await r.blob());
      await w.close();
      ok++;
    } catch (e) { fail++; }
  }
  statusEl.textContent = 'Готово: скопировано ' + ok + ' файл(ов).' + (fail ? ' Ошибок: ' + fail + '.' : '');
};

const bkModal = document.getElementById('bkmodal');
document.getElementById('bk-close').onclick = () => { bkModal.hidden = true; };
bkModal.onclick = e => { if (e.target === bkModal) bkModal.hidden = true; };

const pathsModal = document.getElementById('pathsmodal');
document.getElementById('paths-close').onclick = () => { pathsModal.hidden = true; };
pathsModal.onclick = e => { if (e.target === pathsModal) pathsModal.hidden = true; };
document.getElementById('pathsbtn').onclick = openPaths;

const kbModal = document.getElementById('kbmodal');
document.getElementById('kb-close').onclick = () => { kbModal.hidden = true; };
kbModal.onclick = e => { if (e.target === kbModal) kbModal.hidden = true; };
document.getElementById('kbbtn').onclick = () => {
  if (busy) { showBusyWarn('⚠️ Дождись ответа агента — потом открой базу знаний.'); return; }
  kbModal.hidden = false;
  document.getElementById('kb-view').hidden = true;
  document.getElementById('kb-results').innerHTML = '<span class="empty">Введи запрос — поиск по базе такой же, как у агента. Клик по результату откроет документ целиком.</span>';
  document.getElementById('kb-query').focus();
};

document.getElementById('kb-go').onclick = kbSearch;
document.getElementById('kb-query').addEventListener('keydown', e => { if (e.key === 'Enter') kbSearch(); });

async function kbSearch() {
  const q = document.getElementById('kb-query').value.trim();
  if (!q) return;
  const list = document.getElementById('kb-results');
  const view = document.getElementById('kb-view');
  list.innerHTML = '<span class="empty">Ищу...</span>';
  view.hidden = true;
  try {
    const r = await fetch('/api/kb/search?q=' + encodeURIComponent(q));
    const d = await r.json();
    list.innerHTML = '';
    if (d.error) { list.innerHTML = '<span class="empty">' + d.error + '</span>'; return; }
    if (!d.results.length) {
      list.innerHTML = '<span class="empty">Ничего не нашлось. Попробуй другими словами: вода, тайл, швы, MH2O, конвертация, горячие клавиши.</span>';
      return;
    }
    for (const item of d.results) {
      const row = document.createElement('div');
      row.className = 'kb-row';
      const title = document.createElement('b');
      title.textContent = item.title || item.doc;
      const meta = document.createElement('span');
      meta.className = 'kb-meta';
      meta.textContent = [item.doc, item.category, item.wow_version, item.credibility].filter(Boolean).join(' · ');
      const text = document.createElement('div');
      text.className = 'kb-text';
      text.textContent = String(item.text || '').slice(0, 400);
      row.append(title, meta, text);
      row.onclick = async () => {
        view.hidden = false;
        view.textContent = 'Загружаю...';
        try {
          const dr = await fetch('/api/kb/doc?name=' + encodeURIComponent(item.doc));
          const dd = await dr.json();
          view.textContent = dd.text || dd.error || 'Документ пуст.';
        } catch (e) { view.textContent = 'Ошибка загрузки документа.'; }
      };
      list.appendChild(row);
    }
  } catch (e) {
    list.innerHTML = '<span class="empty">Ошибка поиска.</span>';
  }
}

async function openPaths() {
  const st = document.getElementById('paths-status');
  st.textContent = '';
  pathsModal.hidden = false;
  try {
    const r = await fetch('/api/paths');
    const d = await r.json();
    document.getElementById('path-client').value = d.client_wotlk || '';
    document.getElementById('path-noggit').value = d.noggit_red || '';
    document.getElementById('path-upc').value = d.upconverter || '';
    document.getElementById('path-upc-out').value = d.upconverter_output || '';
  } catch (e) { st.textContent = 'Не удалось загрузить пути.'; }
}

document.getElementById('paths-save').onclick = async () => {
  const st = document.getElementById('paths-status');
  const btn = document.getElementById('paths-save');
  st.textContent = 'Сохраняю...';
  btn.disabled = true;
  try {
    const r = await fetch('/api/paths', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        client_wotlk: document.getElementById('path-client').value,
        noggit_red: document.getElementById('path-noggit').value,
        upconverter: document.getElementById('path-upc').value,
        upconverter_output: document.getElementById('path-upc-out').value,
      }),
    });
    const d = await r.json();
    if (d.error) { st.textContent = d.error; }
    else { st.textContent = 'Сохранено. Агент будет использовать эти папки автоматически.'; }
  } catch (e) { st.textContent = 'Ошибка сохранения.'; }
  btn.disabled = false;
};
document.getElementById('backupsbtn').onclick = () => { if (busy) { showBusyWarn('⚠️ Дождись ответа агента — потом открой бэкапы.'); return; } openBackups(); };
document.getElementById('exportchat').onclick = () => {
  if (!chatId) { status.textContent = '\u042d\u043a\u0441\u043f\u043e\u0440\u0442\u0438\u0440\u043e\u0432\u0430\u0442\u044c \u043f\u043e\u043a\u0430 \u043d\u0435\u0447\u0435\u0433\u043e \u2014 \u043d\u0430\u0447\u043d\u0438 \u0447\u0430\u0442.'; return; }
  location.href = '/api/chats/' + chatId + '/export';
};
document.getElementById('testmapbtn').onclick = async () => {
  if (busy) { showBusyWarn('⚠️ Дождись ответа агента — потом создам тестовую карту.'); return; }
  try {
    const r = await fetch('/api/testmap', { method: 'POST' });
    const d = await r.json();
    if (d.file) { refreshFiles(); showBusyWarn('✅ ' + d.file + ' создана в workspace — попробуй на ней правки рельефа.'); }
    else { showBusyWarn('⚠️ ' + (d.error || 'Не удалось создать тестовую карту.')); }
  } catch (e) { showBusyWarn('⚠️ Не удалось создать тестовую карту.'); }
};

const FAQ_ITEMS = [
  ['Где мои файлы и распакованные карты?',
   'Всё лежит в папке workspace рядом с программой (список — кнопка «📁 Файлы» слева). Архивы распаковываются в workspace/unpacked/. Файлы вне этой папки агент не трогает.'],
  ['Как откатить правку?',
   'Перед каждой правкой агент сохраняет копию файла в папку backups/. Кнопка «🗄 Бэкапы» слева показывает все копии — выбери файл и восстанови его одной кнопкой. Также можно просто попросить агента: «откати plain.adt к состоянию до правки».'],
  ['Почему карта не грузится в Noggit или в игру?',
   'Попроси агента: «проверь файл <имя>.adt» — он прогонит проверку повреждений (chunk count, MCVT, позиции чанков, слои текстур, вода). Частые причины: split-ADT от новых версий клиента, отсутствие соседних тайлов, битые позиции чанков в заголовке.'],
  ['Где взять файлы карты для работы?',
   'Прикрепи архив карты (zip/rar/7z) через «+» — агент сам распакует и найдёт ADT. Или укажи папку клиента 3.3.5 в «📁 Пути к папкам» и попроси: «найди карту northrend в клиенте» — агент скопирует нужные тайлы в workspace.'],
  ['Как установить готовую карту в клиент?',
   'Когда правки готовы, попроси: «установи карту в клиент» — агент соберёт patch-N.MPQ и положит его в Data/ клиента (нужен путь к клиенту, указывается в «📁 Пути к папкам»). Клиент никогда не изменяется без явной просьбы.'],
  ['Обрывы рельефа / швы на границе тайлов',
   'Попроси агента: «проверь карту и почини стыки высот» — он прогонит проверку рельефа по тайлам и выровняет высоты на границах соседних тайлов.'],
  ['Что агент НЕ умеет?',
   'Агент не редактирует текстуры (только читает), не редактирует воду MH2O, не двигает объекты в Noggit и не нажимает кнопки в программах. Такие правки делаются вручную в Noggit Red — попроси агента подсказать точные шаги.'],
  ['Как забрать готовый результат?',
   'Кнопка «⬇ Экспорт чата» сохраняет переписку в Markdown. Отредактированные файлы скачиваются через «📁 Файлы» (клик по файлу → Скачать). Если указана папка upconverter_output, кнопка «📤 Экспорт» скопирует готовые файлы прямо туда.'],
  ['Лимиты Groq / Gemini / Cloudflare исчерпаны',
   'Индикаторы квот — вверху экрана. Когда лимит кончился, переключись на Ollama («🖥 Ollama» слева) — она бесплатная и локальная, модель загрузится при первом запросе (до минуты).'],
  ['Агент завис или делает не то',
   'Нажми Stop (или Esc) — агент прервётся, уже сделанные правки сохранятся с бэкапами. Подробности этапов и ошибок — в «🔧 Журнале диагностики» слева.'],
];
document.getElementById('faqbtn').onclick = () => {
  modalTitle.textContent = '❓ Частые вопросы';
  modal.classList.remove('imgmode');
  modalCopy.hidden = true;
  modalDl.hidden = true;
  modalBody.innerHTML = FAQ_ITEMS.map(function (item) {
    return '<div style="margin: 0 0 14px;"><b>' + esc(item[0]) + '</b>' +
      '<p style="margin: 4px 0 0; white-space: pre-wrap;">' + esc(item[1]) + '</p></div>';
  }).join('');
  modal.hidden = false;
};

tourbtnEl = document.getElementById('tourbtn');
tourbtnEl.onclick = startTour;

function startTour() {
  if (document.getElementById('tour-overlay')) { return; }
  const steps = [
    { sel: '#attach', text: 'Шаг 1 из 4 — нажми «+», чтобы прикрепить архив или ADT-файлы карты. Можно просто перетащить файлы в окно.' },
    { sel: '#input', text: 'Шаг 2 из 4 — напиши, что сделать: «подними рельеф на 15 ярдов в центре», «проверь карту», «сделай плоскую площадку». Enter — отправить.' },
    { sel: '#exportchat', text: 'Шаг 3 из 4 — переписку можно скачать как Markdown, а правки откатить через «🗄 Бэкапы».' },
    { sel: '#pathsbtn', text: 'Шаг 4 из 4 — укажи здесь папки клиента 3.3.5 и Noggit Red: агент сам найдёт карты и установит результат в игру.' },
  ];
  let stepIx = 0;
  const overlay = document.createElement('div');
  overlay.id = 'tour-overlay';
  overlay.style.cssText = 'position: fixed; inset: 0; z-index: 70;';
  const spot = document.createElement('div');
  spot.style.cssText = 'position: fixed; border: 2px solid #e05545; border-radius: 10px; ' +
    'box-shadow: 0 0 0 9999px rgba(0, 0, 0, .55); pointer-events: none; transition: all .15s ease;';
  const card = document.createElement('div');
  card.style.cssText = 'position: fixed; max-width: 340px; background: #23262d; color: #e8e8e8; ' +
    'border: 1px solid #3a3f49; border-radius: 10px; padding: 12px 14px; font-size: 13px; ' +
    'line-height: 1.45; box-shadow: 0 10px 30px rgba(0, 0, 0, .5);';
  const btnRow = document.createElement('div');
  btnRow.id = 'tour-btnrow';
  btnRow.style.cssText = 'margin-top: 10px; display: flex; gap: 8px; justify-content: flex-end;';
  const skipBtn = document.createElement('button');
  skipBtn.textContent = 'Пропустить';
  skipBtn.style.cssText = 'background: none; border: none; color: #9aa0aa; cursor: pointer; font-size: 12px;';
  const nextBtn = document.createElement('button');
  nextBtn.textContent = 'Далее →';
  nextBtn.style.cssText = 'background: #e05545; border: none; color: #fff; cursor: pointer; ' +
    'border-radius: 6px; padding: 4px 12px; font-size: 12px;';
  btnRow.appendChild(skipBtn);
  btnRow.appendChild(nextBtn);
  card.appendChild(btnRow);
  overlay.appendChild(spot);
  overlay.appendChild(card);
  document.body.appendChild(overlay);
  function endTour() {
    try { localStorage.setItem('noggit_tour_done', '1'); } catch (e) { }
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', onResize);
    overlay.remove();
  }
  function onKey(e) { if (e.key === 'Escape') { e.stopPropagation(); endTour(); } }
  document.addEventListener('keydown', onKey, true);
  function onResize() { showStep(); }
  function showStep() {
    if (stepIx >= steps.length) { endTour(); return; }
    const el = document.querySelector(steps[stepIx].sel);
    if (!el) { stepIx += 1; showStep(); return; }
    el.scrollIntoView({ block: 'center' });
    const r = el.getBoundingClientRect();
    spot.style.left = (r.left - 6) + 'px';
    spot.style.top = (r.top - 6) + 'px';
    spot.style.width = (r.width + 12) + 'px';
    spot.style.height = (r.height + 12) + 'px';
    const txt = document.createElement('div');
    txt.textContent = steps[stepIx].text;
    const old = card.querySelector('div:not(#tour-btnrow)');
    if (old) { old.remove(); }
    card.insertBefore(txt, btnRow);
    const below = r.bottom + 14 + 180 < window.innerHeight;
    card.style.left = Math.max(10, Math.min(r.left, window.innerWidth - 360)) + 'px';
    card.style.top = below ? (r.bottom + 14) + 'px' : Math.max(10, r.top - 194) + 'px';
    nextBtn.textContent = stepIx === steps.length - 1 ? 'Готово ✓' : 'Далее →';
  }
  nextBtn.onclick = () => { stepIx += 1; showStep(); };
  skipBtn.onclick = endTour;
  window.addEventListener('resize', onResize);
  showStep();
}
(async function maybeAutoTour() {
  let seen = false;
  try { seen = !!localStorage.getItem('noggit_tour_done'); } catch (e) { }
  if (!seen) {
    // localStorage is per-origin: localhost vs 127.0.0.1 (or a fresh webview
    // profile) loses it - ask the server-side flag before showing the tour.
    try { seen = (await (await fetch('/api/tour_seen')).json()).seen; } catch (e) { }
  }
  if (!seen) {
    try { localStorage.setItem('noggit_tour_done', '1'); } catch (e) { }
    try { fetch('/api/tour_seen', { method: 'POST' }); } catch (e) { }
    setTimeout(startTour, 800);
  }
})();

function bkDate(ts) {
  return new Date(ts * 1000).toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

async function openBackups() {
  const list = document.getElementById('bk-list');
  const st = document.getElementById('bk-status');
  bkModal.hidden = false;
  list.innerHTML = '<span class="empty">Загружаю...</span>';
  st.textContent = '';
  try {
    const r = await fetch('/api/backups');
    const items = await r.json();
    list.innerHTML = '';
    if (!items.length) { list.innerHTML = '<span class="empty">Пока пусто. Бэкапы появляются здесь автоматически: каждая правка файла сохраняет его предыдущую версию.</span>'; return; }
    for (const b of items) {
      const row = document.createElement('div');
      row.className = 'bk-row';
      const nm = document.createElement('span');
      nm.className = 'bk-name';
      nm.textContent = b.name;
      const meta = document.createElement('span');
      meta.className = 'bk-meta';
      meta.textContent = fmtSize(b.size_bytes || 0) + ' · ' + bkDate(b.time || 0);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'exp-btn ghost';
      btn.textContent = 'Восстановить';
      btn.onclick = async () => {
        btn.disabled = true;
        st.textContent = 'Восстанавливаю...';
        try {
          const r2 = await fetch('/api/backups/restore', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name: b.name })
          });
          const d2 = await r2.json();
          if (d2.ok) {
            st.textContent = '✅ ' + (d2.message || 'Восстановлено.');
            row.remove();
            refreshFiles();
          } else { st.textContent = d2.error || 'Ошибка восстановления.'; }
        } catch (e2) { st.textContent = 'Ошибка сети.'; }
        btn.disabled = false;
      };
      row.appendChild(nm);
      row.appendChild(meta);
      row.appendChild(btn);
      list.appendChild(row);
    }
  } catch (e) { list.innerHTML = '<span class="empty">Не удалось загрузить список бэкапов.</span>'; }
}

const diagModal = document.getElementById('diagmodal');
const diagPre = document.getElementById('diag-pre');
document.getElementById('diag-close').onclick = () => { diagModal.hidden = true; };
document.getElementById('diag-clear').onclick = () => {
  askConfirm('Точно очистить журнал диагностики? Восстановить его будет нельзя.', async () => {
    try { await fetch('/api/diagnostics/clear', { method: 'POST' }); } catch (e) {}
    document.getElementById('diag-pre').textContent = 'Журнал очищен.';
  });
};
diagModal.onclick = e => { if (e.target === diagModal) diagModal.hidden = true; };
async function loadDiag() {
  try {
    const r = await fetch('/api/diagnostics');
    const d = await r.json();
    const lines = d.lines || [];
    const body = document.getElementById('diag-body');
    const nearBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 40;
    const text = lines.length ? lines.join('\n') : 'Журнал пуст. Запусти запрос к агенту — этапы и ошибки появятся здесь.';
    if (diagPre.textContent !== text) {
      diagPre.textContent = text;
      if (nearBottom) { body.scrollTop = body.scrollHeight; }
    }
  } catch (e) { }
}
document.getElementById('diagbtn').onclick = () => {
  diagModal.hidden = false;
  diagPre.textContent = 'Загружаю...';
  loadDiag();
};
setInterval(() => { if (!diagModal.hidden) loadDiag(); }, 2000);
document.getElementById('diag-copy').onclick = async () => {
  const btn = document.getElementById('diag-copy');
  try {
    await navigator.clipboard.writeText(diagPre.textContent);
    btn.innerHTML = 'Скопировано <span class="copied-check">✓</span>';
    setTimeout(() => { btn.textContent = 'Скопировать'; }, 1500);
  } catch (e) { }
};

refreshFiles();
checkQuota();
checkHealth();
if (chatId) { openChat(chatId); } else { startEmptyChat(); }
</script>
</body>
</html>"""


async def index(request: Request) -> HTMLResponse:
    return HTMLResponse(PAGE, headers={"Cache-Control": "no-store"})


# The tour's "already shown" marker lives on the server: localStorage is lost
# when the app is opened under a different host name (localhost vs 127.0.0.1)
# or from a fresh webview profile, and then the tour nags on every launch.
TOUR_FLAG = Path(__file__).resolve().parent / ".tour_seen"


async def tour_seen(request: Request) -> JSONResponse:
    return JSONResponse({"seen": TOUR_FLAG.is_file()})


async def tour_mark_seen(request: Request) -> JSONResponse:
    try:
        TOUR_FLAG.touch(exist_ok=True)
    except OSError:
        pass
    return JSONResponse({"seen": True})


async def favicon(request: Request) -> Response:
    icon = Path(__file__).resolve().parent / "assets" / "icon.png"
    return Response(icon.read_bytes(), media_type="image/png", headers={"Cache-Control": "max-age=3600"})


def _sniff_image_ext(head: bytes) -> str:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"GIF8"):
        return ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head.startswith(b"BM"):
        return ".bmp"
    return ""


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _find_image_duplicate(target: Path, size: int) -> str | None:
    if size <= 0:
        return None
    digest = _file_sha256(target)
    for cand in WORKSPACE_DIR.iterdir():
        if not cand.is_file() or cand == target or cand.suffix.lower() != target.suffix.lower():
            continue
        try:
            if cand.stat().st_size != size or _file_sha256(cand) != digest:
                continue
        except OSError:
            continue
        return cand.name
    return None


async def upload(request: Request) -> JSONResponse:
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > MAX_UPLOAD_BYTES + 64 * 1024:
        return JSONResponse({"error": "file larger than 1 GB"}, status_code=413)
    form = await request.form()
    upload_obj = form.get("file")
    if upload_obj is None or not hasattr(upload_obj, "filename"):
        return JSONResponse({"error": "no file in request"}, status_code=400)
    filename = upload_obj.filename.replace("\\", "/").split("/")[-1] or "file.bin"
    filename = filename.strip().strip(".")
    invalid_chars = set(':*?"<>|')
    if (
        not filename
        or ".." in filename
        or any(ch in invalid_chars for ch in filename)
        or filename.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL"}
        or re.match(r"^(?:COM|LPT)\d+$", filename.split(".")[0], re.IGNORECASE)
    ):
        return JSONResponse({"error": "invalid file name"}, status_code=400)
    target = WORKSPACE_DIR / filename
    if target.is_symlink() or target.is_dir():
        return JSONResponse({"error": "invalid file name"}, status_code=400)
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
    if target.suffix.lower() in {"", ".bin"}:
        try:
            with open(target, "rb") as fh:
                head = fh.read(16)
            sniffed = _sniff_image_ext(head)
            if sniffed:
                renamed = target.with_name(target.stem + sniffed)
                counter = 1
                while renamed.exists():
                    renamed = target.with_name(f"{target.stem}_{counter}{sniffed}")
                    counter += 1
                target.rename(renamed)
                target = renamed
                filename = target.name
        except OSError:
            pass
    if target.suffix.lower() in IMAGE_EXTS:
        dup = _find_image_duplicate(target, written)
        if dup is not None:
            target.unlink(missing_ok=True)
            return JSONResponse({
                "saved": dup,
                "size": written,
                "unpacked": None,
                "unpacked_files": 0,
                "unpacked_error": None,
                "duplicate": True,
            })
    unpacked = None
    unpacked_files = 0
    unpack_error = None
    if target.suffix.lower() in {".zip", ".rar", ".7z"}:
        try:
            unpacked, unpacked_files = await asyncio.to_thread(auto_unpack, target)
        except Exception as exc:
            unpack_error = str(exc)
    return JSONResponse({
        "saved": filename,
        "size": written,
        "unpacked": unpacked,
        "unpacked_files": unpacked_files,
        "unpacked_error": unpack_error,
    })


def _workspace_listing(files_now: list[str], cap: int = 120) -> str:
    if len(files_now) <= cap:
        return ", ".join(files_now)
    shown = ", ".join(files_now[:cap])
    extra = len(files_now) - cap
    return (f"{shown} … (+{extra} more files - call list_workspace_files "
            "with folder=\"<subfolder>\" to see a subtree)")


def _unpacked_summary() -> str:
    base = WORKSPACE_DIR / "unpacked"
    if not base.is_dir():
        return ""
    parts = []
    for d in sorted(p for p in base.iterdir() if p.is_dir()):
        n = sum(1 for x in d.rglob("*") if x.is_file())
        parts.append(f"unpacked/{d.name} ({n} files)")
    return "; ".join(parts)


def _snapshot() -> dict[str, tuple[int, int]]:
    """Full workspace snapshot INCLUDING unpacked/ map files: ADT edits happen
    in place at a constant byte size (heights are overwritten), so size alone
    never detects them - (size, mtime_ns) does."""
    out: dict[str, tuple[int, int]] = {}
    for path in WORKSPACE_DIR.rglob("*"):
        if path.is_file():
            rel = path.relative_to(WORKSPACE_DIR).as_posix()
            try:
                st = path.stat()
            except OSError:
                continue
            out[rel] = (st.st_size, st.st_mtime_ns)
    return out


MAP_EXTS = {".adt", ".wdl", ".wdt"}
CHANGES_PREFIX = "edited_"


def _find_rar() -> str | None:
    exe = shutil.which("rar") or shutil.which("Rar")
    if exe:
        return exe
    for path in (
        r"C:\Program Files\WinRAR\Rar.exe",
        r"C:\Program Files (x86)\WinRAR\Rar.exe",
    ):
        if os.path.isfile(path):
            return path
    return None


def _pack_changed(changed: list[str]) -> str | None:
    """Pack changed map files into edited_<timestamp>.rar (falls back to .zip
    when WinRAR/Rar.exe is not installed). Returns the archive name or None."""
    names = [n for n in changed if Path(n).suffix.lower() in MAP_EXTS]
    if not names or len(changed) > 50:
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    rar = _find_rar()
    if rar is not None:
        dest = WORKSPACE_DIR / f"{CHANGES_PREFIX}{stamp}.rar"
        try:
            result = subprocess.run(
                [rar, "a", "-r0", str(dest), "--"] + names,
                cwd=WORKSPACE_DIR, capture_output=True, timeout=120,
            )
            if result.returncode == 0 and dest.is_file():
                return dest.name
        except Exception:
            pass
        dest.unlink(missing_ok=True)
    dest = WORKSPACE_DIR / f"{CHANGES_PREFIX}{stamp}.zip"
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for name in names:
            z.write(WORKSPACE_DIR / name, name)
    return dest.name


MAX_AGENT_TURNS = 30
# Online providers answer in seconds; a local Ollama model can need 1.5-2 min
# per thinking turn, so a fixed 900 s cap was killing legitimate screenshot
# tasks mid-work. Budgets are computed at call time (BACKEND is runtime-
# switchable) and can be forced via env: MAX_AGENT_SECONDS / FOLLOWUP_SECONDS.
_MAX_AGENT_SECONDS_FAST = 900
_MAX_AGENT_SECONDS_LOCAL = 2700
_FOLLOWUP_FAST = 150
_FOLLOWUP_LOCAL = 600


def _agent_time_budget() -> int:
    forced = int(os.getenv("MAX_AGENT_SECONDS", "0") or 0)
    if forced > 0:
        return forced
    local = getattr(main, "BACKEND", "") == "ollama"
    return _MAX_AGENT_SECONDS_LOCAL if local else _MAX_AGENT_SECONDS_FAST


def _followup_budget() -> int:
    forced = int(os.getenv("FOLLOWUP_SECONDS", "0") or 0)
    if forced > 0:
        return forced
    local = getattr(main, "BACKEND", "") == "ollama"
    return _FOLLOWUP_LOCAL if local else _FOLLOWUP_FAST


MAX_AGENT_SECONDS = _agent_time_budget()
HARD_AGENT_SECONDS = MAX_AGENT_SECONDS + 60
FOLLOWUP_SECONDS = _followup_budget()
DIAG_PATH = Path(__file__).resolve().parent / "diagnostics.log"
FEEDBACK_PATH = Path(__file__).resolve().parent / "feedback.jsonl"


_DIAG_MAX_BYTES = 1_500_000

_SECRET_RE = re.compile(
    r"(gsk_[A-Za-z0-9]{8,}|AIza[A-Za-z0-9_\-]{8,}|cf_[A-Za-z0-9]{8,}"
    r"|sk-[A-Za-z0-9]{8,}|Bearer\s+[-A-Za-z0-9._/=+]{8,})"
)


def _mask_secrets(text: str) -> str:
    return _SECRET_RE.sub("***", text)


def _diag(event: str, detail: str = "") -> None:
    detail = _mask_secrets(detail)
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | {event}" + (f" | {detail}" if detail else "")
    try:
        if DIAG_PATH.exists() and DIAG_PATH.stat().st_size > _DIAG_MAX_BYTES:
            old = DIAG_PATH.read_text(encoding="utf-8", errors="replace")
            DIAG_PATH.write_text(old[-_DIAG_MAX_BYTES // 2:], encoding="utf-8")
        with DIAG_PATH.open("a", encoding="utf-8", errors="replace") as f:
            f.write(line + "\n")
    except Exception:
        pass

STAGE_NAMES = {
    "list_workspace_files": "Смотрю файлы рабочей папки",
    "read_workspace_file": "Читаю файл",
    "write_workspace_file": "Сохраняю изменения в файл",
    "list_archive_contents": "Смотрю содержимое архива",
    "extract_archive": "Распаковываю архив",
    "search_knowledge": "Ищу в базе знаний",
    "get_document": "Читаю документ из базы знаний",
    "web_search": "Ищу в интернете",
    "search_youtube": "Ищу видео на YouTube",
    "fetch_web_page": "Читаю страницу из интернета",
    "search_chat_history": "Ищу в истории чатов",
    "annotate_screenshot": "Отмечаю на скриншоте",
    "draw_diagram": "Рисую схему",
    "adt_info": "Изучаю файл карты",
    "adt_check": "Проверяю карту на ошибки",
    "adt_adjust_terrain": "Меняю рельеф",
    "adt_edit_doodads": "Редактирую объекты (M2)",
    "adt_edit_wmos": "Редактирую объекты (WMO)",
    "get_hotkey": "Проверяю горячие клавиши",
    "tile_from_world_coords": "Вычисляю координаты тайла",
    "tiles_in_bbox": "Определяю затронутые тайлы",
    "adt_batch_terrain": "Меняю рельеф на всех тайлах",
    "adt_batch_objects": "Двигаю объекты на всех тайлах",
    "adt_audit_map": "Аудит всей карты",
    "list_backups": "Смотрю резервные копии",
    "restore_backup": "Восстанавливаю файл",
    "describe_screenshot": "Смотрю на скриншот",
    "adt_check_seams": "Ищу швы между тайлами",
    "adt_fix_seams": "Сшиваю стыки тайлов",
    "map_preview": "Рисую превью карты",
    "analyze_crash_log": "Разбираю крашлог",
}


def _stage_for_tool(name: str) -> str:
    return STAGE_NAMES.get(name.split(".")[-1], "Выполняю действие")


def _args_brief(arguments: object) -> str:
    if not isinstance(arguments, dict) or not arguments:
        return ""
    preferred = ("path", "query", "url", "topic", "name", "text", "new_content")
    parts = []
    for key in preferred:
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            text = " ".join(value.split())
            parts.append(text[:60] + ("…" if len(text) > 60 else ""))
        if len(parts) == 2:
            break
    if not parts:
        try:
            text = json.dumps(arguments, ensure_ascii=False)
        except Exception:
            text = str(arguments)
        parts = [text[:60] + ("…" if len(text) > 60 else "")]
    return ", ".join(parts)


_TOOL_OBJECTS: dict = {}


def _tool_registry() -> dict:
    if not _TOOL_OBJECTS:
        try:
            objs = main.agent._tool_objects
            if callable(objs):
                objs = objs()
            for t in objs:
                _TOOL_OBJECTS[t.name] = t
        except Exception:
            pass
    return _TOOL_OBJECTS


def _parse_leaked_tool_call(text: str):
    """Detect a tool call leaked as plain text (qwen/Ollama bug): {"name": ..., "arguments": {...}}."""
    if not text:
        return None
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[A-Za-z]*\s*", "", s)
        s = re.sub(r"\s*```\s*$", "", s).strip()
    brace = s.find("{")
    if brace < 0 or brace > 80:
        return None
    try:
        obj, _end = json.JSONDecoder().raw_decode(s[brace:])
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    name = obj.get("name")
    args = obj.get("arguments", obj.get("parameters", obj.get("args")))
    if not isinstance(name, str) or not isinstance(args, dict):
        return None
    name = name.strip().split(".")[-1]
    if name not in _tool_registry():
        return None
    return name, args


_XML_FUNCTION_RE = re.compile(r"<function=([A-Za-z0-9_.\-]+)>(.*?)(?:</function>|$)", re.S)
_XML_PARAMETER_RE = re.compile(r"<parameter=([A-Za-z0-9_\-]+)>(.*?)(?:</parameter>|$)", re.S)
_ACTION_REQUEST_RE = re.compile(
    r"\b(исправ|почин|редактир|сдела|добав|убер|удали|подним|пониз|распак|проверь"
    r"|установи|конвертир|измени|синхрон|собер"
    # English action verbs: users write tasks in English too.
    r"|\braise\b|\blower\b|\bfix\b|\bedit\b|\badd\b|\bremove\b|\bdelete\b|\bchange\b"
    r"|\bmake\b|\bcreate\b|\bpaint\b|\binstall\b|\bconvert\b|\bsync\b|\bflatten\b)",
    re.I,
)
# Explicit "do not touch files" wording cancels the action request: a report
# ("проверь воду, файлы не меняй") must not get the "edit went missing" note.
_READONLY_HINT_RE = re.compile(
    r"не\s+меняй|не\s+правь|не\s+редактируй|не\s+трогай|только\s+отч[её]т"
    r"|только\s+диагност|только\s+посмотри|read-?only|файлы\s+не\s+меня",
    re.I,
)
_INTENT_REPLY_RE = re.compile(
    r"\b(проверю|посмотрю|исправлю|сделаю|распакую|запущу|подготовлю|найду|начинаю"
    r"|сейчас (?:я |прове|посмот|исправ|сдел|распа|запус|загру))",
    re.I,
)
# A weak model sometimes answers the TOOL SYSTEM (a loop-guard error, a blocked
# call) instead of the user: "Понял. Я не буду снова вызывать `analyze_crash_log`
# ...дайте знать". The tool results it already holds are ignored.
_SELF_TALK_RE = re.compile(
    r"(LOOP GUARD|IDEMPOTENCY GUARD|TERMINAL:"
    r"|(?:я )?не буду (?:снова )?вызывать"
    r"|уже была (?:один раз )?вызвана"
    r"|уже (?:был|была) вызван\w* с (?:одинаковыми|теми же|идентичными)"
    r"|уже вызвал\w* с этими точными аргументами"
    r"|Система (?:строго )?(?:запрещает|не позволяет) повтор"
    r"|повторное выполнение (?:этой |данной )?функции"
    r"|already been called with (?:the same|identical|these exact)"
    r"|strictly (?:prohibits|forbids) (?:re-?)?(?:calling|running|execution)"
    r"|дайте (?:мне )?знать|let me know"
    r"|Понял[.,] (?:я |я не ))",
    re.I,
)
# The other robotic failure mode: instead of doing the task the model writes an
# office memo about which of its "functions" can/cannot be used and what is
# "missing". The user asked for a human teammate, not a capability report.
_LECTURE_RE = re.compile(
    r"(не может быть использован|Доступные функции|Что отсутствует"
    r"|ни одна из (?:предоставленных |доступных )?функций"
    r"|Функция для (?:генерации|восстановления|проверки|обработки|создания)"
    r"|предоставьте|руководство по созданию"
    r"|thrashing|Финальный ответ(?: пользователю)?"
    r"|останов\w* или оцен\w*"
    r"|вызовов функций на основе)",
    re.I,
)
# The third failure mode: the model ends the run with its internal planning
# voice leaked as the answer ("Нам нужно получить окончательный ответ... мы
# определили плитку... Используйте adt_shape_terrain... Давайте посчитаем").
# Only fired when the task asked for an action and no workspace file changed.
_PLANNING_LEAK_RE = re.compile(
    r"(нам нужно (?:получить|определить|вызвать|отредактировать|рассчитать|использовать|вычислить)"
    r"|нам нужны координаты|нужны (?:мировые )?координаты"
    r"|давайте посчитаем|давайте вычислим|давайте рассчитаем"
    r"|мы можем вычислить|мы определили плитку"
    r"|используйте [a-z_]{4,} (?:с |для )"
    r"|we need to (?:get|identify|compute|call|edit|use|calculate)"
    r"|let'?s (?:compute|calculate)|we can compute)",
    re.I,
)
# Fourth failure mode: the reply CLAIMS the job is done ("Сделал пик...
# Проверил... Изменённые файлы: ...") while every mutating tool call actually
# errored and no file changed. Fires only for action tasks with tools called
# and zero actually-changed files.
_FALSE_SUCCESS_RE = re.compile(
    r"(\bсделал\b|\bвыполнил\b|\bизменил\b|\bподнял\b|\bисправил\b|\bготово\b"
    r"|выполнено|изменённые файлы|измененные файлы|changed files"
    r"|файл\w*\s+(?:готов|приложен|изменён|изменен|сохранён|сохранен))",
    re.I,
)
_FALSE_SUCCESS_NEG_RE = re.compile(
    r"не\s+(?:сделал|выполнил|изменил|поднял|добавил|исправил|получилось|смог"
    r"|удалось|готов)",
    re.I,
)


_PAST_REF_RE = re.compile(
    r"(?:как в прошлый|в прошлый раз|как мы делали|как я просил|что я просил"
    r"|прошл[аоы][хйм]? чат|в том чате|в другом чате|что мы делали|как делали"
    r"|like last time|as before|previous chat|earlier chat)",
    re.I,
)

# Greetings and questions about the assistant itself: answered with zero tools.
# Greeting/thanks words count only when they ARE the whole message - "привет,
# подними рельеф" is a task, not small talk.
# Requests that are about map editing at all - only these get the workspace
# MAP CHANGE LOG injected (crash/vision/general questions do not).
_MAP_TASK_RE = re.compile(
    r"(карт|тайл|рельеф|adt|плитк|текстур|вод|шв|ландшафт|гор[ыое]|noggit"
    r"|mountain|terrain|tile|texture|water|seam|map)",
    re.I,
)

# Crash markers must be crash-specific: bare "ошибка"/"error" appear in legit
# map tasks ("исправь ошибки флагов воды") and wrongly flip the run kind to
# non-map, so the TASK GATE blocks every mutating tool (found in the water
# fix test B1).
_CRASH_TASK_RE = re.compile(
    r"(\bкраш|\bвылет|\bдамп|\bминидамп|\bпадает|\bпадени|\bcrash|\.dmp"
    r"|\berror\s*#|access_violation|stack_overflow|\b0x[0-9a-f]{8})",
    re.I,
)

# Hotkey questions: without server-side facts the model answers from memory
# with the CLASSIC Noggit layout (R / T / E) and even claims the KB confirms
# it (run batt_hot1 - all bindings wrong). Match questions about keys/bindings.
_HOTKEY_TASK_RE = re.compile(
    r"хоткей|клавиш|сочетани|keybind|\bhotkey", re.I,
)


def _run_task_kind_for(message: str) -> str:
    """Map tasks allow mutating map tools via the TASK GATE; everything else
    (crash analysis, questions, small talk) is read-only."""
    return "map" if (_MAP_TASK_RE.search(message) and not _CRASH_TASK_RE.search(message)) else "other"


# Reader tools also touch the workspace (map_preview writes a *.png,
# .map_state.json is the change log), so "workspace changed" must mean
# map artifacts when deciding whether the model's edit claim is real.
_MAP_ARTIFACT_EXTS = (".adt", ".wdt", ".wdl", ".obj", ".m2", ".tex", ".blp", ".zip", ".rar")


def _map_changed(names: list[str]) -> list[str]:
    return [n for n in names if n.lower().endswith(_MAP_ARTIFACT_EXTS)]


_SMALLTALK_RE = re.compile(    r"(?:что ты\b[^?!.]{0,20}(?:умеешь|можешь)|что умеешь|какие у тебя (?:возможност|функци)"
    r"|кто ты|ты кто|как тебя зовут|расскажи о себе|список возможностей|что это за программ"
    r"|^\s*(?:привет|здравствуй|хай|ку)[\s!,.?]*$"
    r"|^\s*(?:большое |огромное )?(?:спасибо|благодарю)(?: тебе| вам| большое| огромное| дружище| друг)*[^\w]*$)",
    re.I,
)


def _parse_xml_tool_call(text: str):
    """Detect a tool call leaked as XML text (qwen format):
    <function=name><parameter=key>value</parameter></function>."""
    if not text or "<function=" not in text:
        return None
    match = _XML_FUNCTION_RE.search(text)
    if not match:
        return None
    name = match.group(1).strip().split(".")[-1]
    if name not in _tool_registry():
        return None
    args: dict = {}
    for param in _XML_PARAMETER_RE.finditer(match.group(2)):
        key = param.group(1).strip()
        raw = param.group(2).strip()
        try:
            args[key] = json.loads(raw)
        except Exception:
            args[key] = raw
    return name, args


def _strip_leaked_markup(text: str) -> str:
    """Remove leaked <function=...>...</function> blocks from a displayed reply."""
    if not text or "<function=" not in text:
        return text
    cleaned = _XML_FUNCTION_RE.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


async def _run_leaked_tool(name: str, args: dict) -> str:
    tool = _tool_registry().get(name)
    if tool is None:
        return f"error: tool '{name}' does not exist"
    try:
        result = await tool.invoke(**args)
        return str(result)[:4000]
    except Exception as exc:
        note = f"error: {exc}"
        try:
            schema = str(tool.input_schema)[:1200]
            if schema:
                note += f"\nCorrect arguments schema: {schema}"
        except Exception:
            pass
        return note


def _strip_thinking(text: str) -> str:
    """Remove <think>...</think> blocks (qwen3 reasoning) from a final reply."""
    if not text:
        return text
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    open_ix = cleaned.find("<think>")
    if open_ix >= 0:
        cleaned = cleaned[:open_ix]
    return cleaned.strip()


def _main_text(text: str) -> str:
    """Reply body without service tails appended by the app or client."""
    for marker in ("\n\n⏱", "\n\n✋"):
        ix = text.find(marker)
        if ix >= 0:
            text = text[:ix]
    return text


def _mostly_latin(text: str) -> bool:
    """True when a long reply drifted to English/Latin script with almost no Russian."""
    if not text:
        return False
    cyr = len(re.findall(r"[а-яёА-ЯЁ]", text))
    lat = len(re.findall(r"[a-zA-Z]", text))
    return lat >= 40 and cyr < 25 and cyr < 0.25 * lat


def _ollama_translate_sync(text: str, model: str, host: str) -> str:
    sys_prompt = (
        "/no_think Ты переводчик. Переведи текст пользователя на русский. "
        "Сохрани разметку Markdown (**жирный**, списки) и эмодзи. "
        "Выведи ТОЛЬКО перевод, без пояснений и без кавычек."
    )
    payload = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": text},
        ],
        "stream": False,
        "options": {"temperature": 0.2, "num_ctx": 8192},
    }).encode("utf-8")
    req = urllib.request.Request(
        host + "/api/chat", data=payload, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=150) as r:
        data = json.load(r)
    out = (data.get("message") or {}).get("content", "") or ""
    return out.replace("/no_think", "").strip()


def _groq_translate_sync(text: str, model: str, key: str, base_url: str = "") -> str:
    sys_prompt = (
        "Ты переводчик. Переведи текст пользователя на русский. "
        "Сохрани разметку Markdown (**жирный**, списки) и эмодзи. "
        "Выведи ТОЛЬКО перевод, без пояснений и без кавычек."
    )
    payload = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": text},
        ],
        "stream": False,
        "temperature": 0.2,
    }).encode("utf-8")
    req = urllib.request.Request(
        (base_url or main.GROQ_BASE_URL) + "/chat/completions",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
            "User-Agent": GROQ_USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.load(r)
    choices = data.get("choices") or [{}]
    out = ((choices[0].get("message") or {}).get("content")) or ""
    return out.strip()


_MONTHS_RU = ("января", "февраля", "марта", "апреля", "мая", "июня",
              "июля", "августа", "сентября", "октября", "ноября", "декабря")
_MSK_TZ = timezone(timedelta(hours=3))


def _reset_at_msk(reset_utc: datetime) -> str:
    msk = reset_utc.astimezone(_MSK_TZ)
    return f"{msk.day} {_MONTHS_RU[msk.month - 1]} в {msk.strftime('%H:%M')} по МСК"


def _next_utc_midnight() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)


def _next_pacific_midnight() -> datetime:
    now = datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        local = now.astimezone(ZoneInfo("America/Los_Angeles"))
    except Exception:
        local = now - timedelta(hours=8)
    return (local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).astimezone(timezone.utc)


def _friendly_limit_message(err_msg: str, err_code) -> str | None:
    """Короткий понятный текст для лимитов провайдера (дневная квота, размер запроса), иначе None."""
    low = err_msg.lower()
    if "413" in err_msg or "request too large" in low or "payload too large" in low:
        return ("⚠️ Запрос не влез в бесплатный лимит Groq (8000 токенов в минуту) — чат стал слишком длинным или файлов слишком много. "
                "Начни новый чат или переключись на 🖥 Ollama / ✨ Gemini в меню слева.")
    daily = "per day" in low or "perday" in low or "tpd" in low or "rpd" in low
    if "neurons" in low or "daily free allocation" in low:
        provider = "Cloudflare, 10 000 Neurons"
        reset = _next_utc_midnight()
    elif daily and ("resource_exhausted" in low or "gemini" in low or "generativelanguage" in low or "exceeded your current quota" in low):
        provider = "Gemini"
        reset = _next_pacific_midnight()
    elif daily:
        provider = "Groq"
        reset = _next_utc_midnight()
    else:
        return None
    return f"⏳ Лимит на сегодняшний день исчерпан ({provider}). Новый запрос будет доступен {_reset_at_msk(reset)}."


async def _groq_daily_limit_fallback(err_msg: str) -> str | None:
    """\u0414\u043d\u0435\u0432\u043d\u043e\u0439 \u043b\u0438\u043c\u0438\u0442 Groq \u0438\u0441\u0447\u0435\u0440\u043f\u0430\u043d \u2192 \u0430\u0432\u0442\u043e\u043c\u0430\u0442\u043e\u043c \u043f\u0435\u0440\u0435\u043a\u043b\u044e\u0447\u0430\u0435\u043c\u0441\u044f \u043d\u0430 \u043b\u043e\u043a\u0430\u043b\u044c\u043d\u0443\u044e Ollama,
\u0435\u0441\u043b\u0438 \u043e\u043d\u0430 \u0437\u0430\u043f\u0443\u0449\u0435\u043d\u0430. \u0412\u043e\u0437\u0432\u0440\u0430\u0449\u0430\u0435\u0442 \u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435 \u0434\u043b\u044f \u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u044f \u0438\u043b\u0438 None."""
    if main.BACKEND != "groq":
        return None
    low = err_msg.lower()
    if not ("per day" in low or "perday" in low or "tpd" in low or "rpd" in low):
        return None
    tags = await _ollama_tags()
    if not tags:
        return None
    main.apply_backend("ollama")
    main.agent = main.agents.Agent(**main._agent_kwargs)
    _diag("FALLBACK", f"\u0434\u043d\u0435\u0432\u043d\u043e\u0439 \u043b\u0438\u043c\u0438\u0442 Groq \u0438\u0441\u0447\u0435\u0440\u043f\u0430\u043d \u2014 \u043f\u0435\u0440\u0435\u043a\u043b\u044e\u0447\u0438\u043b\u0441\u044f \u043d\u0430 Ollama ({main.MODEL})")
    return (
        "\u26d4 \u041b\u0438\u043c\u0438\u0442 Groq \u043d\u0430 \u0441\u0435\u0433\u043e\u0434\u043d\u044f \u0438\u0441\u0447\u0435\u0440\u043f\u0430\u043d \u2014 \u044f \u0430\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0447\u0435\u0441\u043a\u0438 \u043f\u0435\u0440\u0435\u043a\u043b\u044e\u0447\u0438\u043b\u0441\u044f \u043d\u0430 \u043b\u043e\u043a\u0430\u043b\u044c\u043d\u0443\u044e \u043c\u043e\u0434\u0435\u043b\u044c Ollama "
        f"({main.MODEL}). \u041e\u0442\u043f\u0440\u0430\u0432\u044c \u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435 \u0435\u0449\u0451 \u0440\u0430\u0437 \u2014 \u0442\u0435\u043f\u0435\u0440\u044c \u043e\u0442\u0432\u0435\u0442\u0438\u0442 \u043b\u043e\u043a\u0430\u043b\u044c\u043d\u0430\u044f \u043d\u0435\u0439\u0440\u043e\u0441\u0435\u0442\u044c "
        "(\u043c\u0435\u0434\u043b\u0435\u043d\u043d\u0435\u0435, \u043d\u043e \u0431\u0435\u0437 \u043b\u0438\u043c\u0438\u0442\u043e\u0432. \u0412\u0435\u0440\u043d\u0443\u0442\u044c Groq \u043c\u043e\u0436\u043d\u043e \u0432 \u043c\u0435\u043d\u044e \u0441\u043b\u0435\u0432\u0430 \u0437\u0430\u0432\u0442\u0440\u0430.)"
    )


# Translation is a tiny job: doing it with the main model (locally a 30b coder)
# costs 30-60 s. Small fast models do it in 1-3 s, so try them first.
_TRANSLATE_CLOUD_TIMEOUT = 12
_TRANSLATE_LOCAL_TIMEOUT = 45


async def _translate_attempt(fn, *args, timeout: float) -> str | None:
    try:
        return await asyncio.wait_for(asyncio.to_thread(fn, *args), timeout=timeout)
    except Exception:
        return None


async def _cloud_translate(text: str) -> tuple[str | None, str]:
    """Fastest cloud model available; skips providers with a spent daily limit."""
    key = main.groq_api_key()
    if key and not quota.is_exhausted("groq"):
        out = await _translate_attempt(
            _groq_translate_sync, text, "llama-3.1-8b-instant", key,
            timeout=_TRANSLATE_CLOUD_TIMEOUT,
        )
        if out:
            return out, "groq/llama-3.1-8b-instant"
    gkey = main.gemini_api_key()
    if gkey and not quota.is_exhausted("gemini"):
        out = await _translate_attempt(
            _groq_translate_sync, text, main._GEMINI_MODELS[-1], gkey, main.GEMINI_BASE_URL,
            timeout=_TRANSLATE_CLOUD_TIMEOUT,
        )
        if out:
            return out, f"gemini/{main._GEMINI_MODELS[-1]}"
    ckey = main.cf_api_key()
    if ckey and main.cf_base_url() and not quota.is_exhausted("cf"):
        out = await _translate_attempt(
            _groq_translate_sync, text, "@cf/meta/llama-3.1-8b-instruct-fast", ckey, main.cf_base_url(),
            timeout=_TRANSLATE_CLOUD_TIMEOUT,
        )
        if out:
            return out, "cloudflare/llama-3.1-8b-fast"
    return None, ""


_LOCAL_PARAM_RE = re.compile(r"(\d+(?:\.\d+)?)b\b", re.I)


def _pick_local_translate_model(models: list[str]) -> str:
    """Smallest installed Ollama model by parameter count; falls back to the main one."""
    best, best_size = "", None
    for name in models:
        m = _LOCAL_PARAM_RE.search(name)
        if not m:
            continue
        size = float(m.group(1))
        if best_size is None or size < best_size:
            best, best_size = name, size
    return best or main.MODEL


async def _ollama_translate(text: str) -> tuple[str | None, str]:
    out, via = await _cloud_translate(text)
    if out:
        return out, via
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    tags = await _ollama_tags()
    local_model = _pick_local_translate_model(tags) if tags else main.MODEL
    candidates = [local_model] if local_model != main.MODEL else []
    candidates.append(main.MODEL)
    for model in candidates:
        out = await _translate_attempt(
            _ollama_translate_sync, text, model, host,
            timeout=_TRANSLATE_LOCAL_TIMEOUT,
        )
        if out:
            return out, f"ollama/{model}"
    return None, ""


_LANG_NOTE = (
    "(System note: your previous reply was written in English, but this app is "
    "Russian-only - the user does not read English well. Rewrite the SAME answer "
    "entirely in Russian: keep the meaning and structure, use **bold**, bullet "
    "lists and a few emoji, address the user as ты in first person. "
    "NEVER answer in English again, even if tool outputs or error messages are in "
    "English - describe them in Russian. Output ONLY the rewritten Russian reply.)"
)


FAST_SUFFIX = (
    "\n\n(FAST MODE: answer right away - no long deliberation. "
    "Act directly, do the task with tools at once, verify only what is cheap. "
    "/no_think)"
)


THOUGHTFUL_SUFFIX = (
    "\n\n(THOUGHTFUL MODE: before acting, analyze what the user actually wants, step by step. "
    "Restate your understanding of the goal in one short line first, then write a short numbered "
    "plan (one line per step, name the tool for each step) and follow it. If the request is "
    "ambiguous, ask one clarifying question instead of guessing. Work carefully and verify "
    "your work (re-read edited files, run adt_check on edited maps) before answering. "
    "Before the final answer, check every planned step against the tool results you received: "
    "if a step failed or was skipped, say so explicitly and what remains. "
    "Be precise and grammatically correct.)"
)


def _tool_timing_start(pending: list[tuple[str, float]], name: str, now: float) -> None:
    pending.append((name, now))


def _tool_timing_finish(
    pending: list[tuple[str, float]],
    by_name: dict[str, float],
    name: str,
    now: float,
) -> float | None:
    match_idx = next((i for i, (n, _) in enumerate(pending) if n == name), None)
    if match_idx is None:
        if not pending:
            return None
        match_idx = 0
    _, started = pending.pop(match_idx)
    spent = now - started
    by_name[name] = by_name.get(name, 0.0) + spent
    return spent


def _self_check_note(
    changed: list[str],
    tool_error_count: int,
    tool_error_names: list[str],
    action_request: bool,
) -> str:
    lines: list[str] = []
    if tool_error_count:
        lines.append(
            f"⚠️ Не всё прошло гладко: {tool_error_count} попыток сорвались. "
            "Если в ответе чего-то не хватает — скажи, что именно, и я доделаю."
        )
    if action_request and not changed:
        # Not elif: "4 attempts failed" and "files did not change" are two
        # different warnings, and both matter when an edit was requested.
        lines.append(
            "⚠️ Файлы в рабочей папке не изменились — похоже, правка ушла мимо workspace. "
            "Если карта должна была измениться, скажи — проверю пути и повторю."
        )
    if lines:
        return "\n\n" + "\n".join(lines)
    return ""


def _water_truth_reply(fix_tool_text: str | None, water_report_text: str | None, reply_text: str) -> str | None:
    """Deterministic honest reply when the model claims it fixed water flags
    while adt_fix_water_flags said "nothing to fix" (the testmap has no water
    at all; the model kept inventing "3 chunks without River flag")."""
    if not (fix_tool_text and "nothing to fix" in fix_tool_text):
        return None
    plain = _main_text(reply_text)
    if not (
        _FALSE_SUCCESS_RE.search(plain)
        and not _FALSE_SUCCESS_NEG_RE.search(plain)
        and re.search(r"вод|флаг|water", plain, re.I)
    ):
        return None
    chunks = "?"
    mh2o = "?"
    try:
        data = json.loads(water_report_text) if water_report_text else {}
        if isinstance(data, dict):
            chunks = data.get("water_chunks", "?")
            mh2o = "есть" if data.get("mh2o_present") else "нет"
    except Exception:
        pass
    return (
        f"Разобрал водные данные: в этом тайле воды нет (водных чанков: {chunks}, "
        f"M/H2O-данные: {mh2o}) — исправлять нечего, файлы я не менял. "
        "Если хочешь добавить воду — скажи уровень (высоту зеркала), сделаю."
    )


_CRASH_CLASS_TOKENS: dict[str, tuple[str, ...]] = {
    # A reply that names none of a class's tokens never conveyed the verdict.
    "dep_execute": ("dep", "данных", "исполн", "инжект", "подменён", "подменен"),
    "stack_overflow": ("стек", "stack", "рекурс", "переполн"),
    "db_cache_duplicate": ("кэш", "cache", "дублик", "duplicate"),
    "graphics_driver": ("драйвер", "gpu", "видео", "directx"),
    # Run Screenshot_11: for an ACCESS_VIOLATION log the model replied
    # "DEP-ошибка из-за инжектов" - a wrong class claim must fail the check.
    "access_violation": (
        "access", "обращен", "доступ", "нарушен", "чтени", "записи",
        "0xc0000005", "#132", "недопустимой памяти",
    ),
}


def _crash_reply_conflicts(result_text: str | None, reply_text: str) -> bool:
    """True when the model's final reply contradicts the analyze_crash_log
    verdict: cites a fail address other than the parsed one, or blames the
    map/ADT for a client-side crash whose verdict says map files are at fault
    never (the model kept inventing "повреждённая карта" for DEP crashes)."""
    if not result_text:
        return False
    try:
        data = json.loads(result_text)
    except Exception:
        return False
    if not isinstance(data, dict) or not data.get("crash_class"):
        return False
    low = reply_text.lower()
    cls = str(data.get("crash_class") or "").lower()
    fa = str(data.get("fail_address") or "").strip().lower()
    if fa:
        if fa in low:
            return False  # reply follows the parsed verdict
        if re.search(r"0x[0-9a-f]{6,}", low, re.I):
            return True  # cites some other address
        if re.search(r"в\s+[\w\-]+\.(?:pdb|dll|exe)\b", low):
            return True  # blames a module that is not the parsed fail address
    tokens = _CRASH_CLASS_TOKENS.get(cls)
    if tokens and not any(t in low for t in tokens):
        return True  # reply never conveys the crash class (no stack/кэш/DEP...)
    verdict = str(data.get("verdict") or "").lower()
    if ("ни при чём" in verdict or "не повреждены" in verdict or "чинить карту бессмысленно" in verdict):
        if re.search(
            r"карт\w*\s+(?:поврежд|бит|сломан|испорчен)|adt\w*\s+(?:поврежд|бит)|"
            r"повреждённ\w*\s+adt|поврежденн\w*\s+adt|тайл\w*\s+(?:поврежд|бит)|"
            r"вы\s+недавно\s+(?:правил|редактирова)",
            low,
            re.I,
        ):
            return True
    return False


def _crash_fallback_reply(result_text: str | None) -> str:
    """Deterministic final reply for a crash-analysis turn, built straight from
    the analyze_crash_log tool result. Used when the model's answer (even after
    the corrective re-ask) is still self-talk or a function-lecture: a weak
    model sometimes can't retell its own tool results, and the user must get
    the analysis anyway."""
    if not result_text:
        return ""
    try:
        data = json.loads(result_text)
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    lines: list[str] = [f"Разобрал крашлог `{data.get('file', '')}`."]
    if data.get("exception"):
        addr = f" по адресу {data['fail_address']}" if data.get("fail_address") else ""
        lines.append(f"**Причина краша:** {data['exception']}{addr}.")
    if data.get("crash_class"):
        verdict = data.get("verdict") or ""
        lines.append(f"**Вердикт:** {data['crash_class']} — {verdict}".rstrip() + ".")
    compared = data.get("compared") or []
    if compared:
        lines.append(f"**Сравнил {len(compared)} логов:**")
        lines.extend(f"- {c}" for c in compared)
    modules = data.get("modules") or []
    if modules:
        lines.append(f"**Затронутые модули:** {', '.join(str(m) for m in modules[:4])}.")
    addons = data.get("addons_loaded") or []
    if addons:
        lines.append(f"**Аддоны в момент краша:** {', '.join(str(a) for a in addons[:6])}.")
    versions = data.get("versions") or []
    if versions:
        lines.append(f"**Версия клиента:** {versions[0]}.")
    steps = data.get("steps") or []
    if steps:
        lines.append("**Что делать:**")
        lines.extend(f"- {s}" for s in steps[:4])
    else:
        hints = data.get("hints") or []
        if hints:
            lines.append("**Что делать:**")
            lines.extend(f"- {h}" for h in hints[:3])
    if data.get("map_edit_context"):
        lines.append(
            "Краши начались после правок карты — проверь отредактированные тайлы "
            "(adt_check, adt_texture_report, adt_check_seams): пустые слои текстур, "
            "дыры и битые чанки дают вылеты при входе в зону. Убери пустые/лишние "
            "слои в Ноггите и проверь тайл adt_validate_after_edit."
        )
    elif data.get("crash_class") in ("dep_execute", "db_cache_duplicate", "stack_overflow", "graphics_driver"):
        lines.append("Файлы карт тут ни при чём — править их не нужно и ничего я в них не менял.")
    if not compared:
        lines.append("Пришли ещё крашлоги, если краш повторяется — сравню и скажу точнее.")
    return "\n".join(lines)


async def _auto_check_changed(changed: list[str]) -> str:
    """After every edit round, sanity-check EVERY changed ADT file and append a report."""
    from adt_tools import adt_check as _adt_check

    adts = [n for n in changed if n.lower().endswith(".adt")]
    if not adts:
        return ""
    lines = []
    ok_names = []
    for name in adts:
        try:
            report = await _adt_check.invoke(path=name)
            warnings = report.get("warnings") or []
            if warnings == ["no problems detected"]:
                ok_names.append(name)
            else:
                joined = "; ".join(str(w) for w in warnings[:4])
                more = f" (и ещё {len(warnings) - 4})" if len(warnings) > 4 else ""
                lines.append(f"- `{name}` — найдено проблем: {len(warnings)}: {joined}{more}")
        except Exception as exc:
            text = str(exc)
            if "LOOP GUARD" in text or "TERMINAL" in text or "IDEMPOTENCY GUARD" in text:
                # Guard messages are internal service text; never show them to the user.
                lines.append(f"- `{name}` — автопроверка уже выполнялась, результат без изменений ✅")
            else:
                lines.append(f"- `{name}` — не удалось проверить: {text}")
    if ok_names:
        if len(ok_names) <= 30:
            lines.extend(f"- `{n}` — всё в порядке ✅" for n in ok_names)
        else:
            listed = ", ".join(f"`{n}`" for n in ok_names[:20])
            lines.append(
                f"- {len(ok_names)} файлов — всё в порядке ✅: {listed}"
                + (f" и ещё {len(ok_names) - 20}" if len(ok_names) > 20 else "")
            )
    return "\n\n🔍 **Автопроверка изменённых карт:**\n" + "\n".join(lines)


_TELEPORT_COORDS_RE = re.compile(r"\b[XY]\s*[:=]\s*-?\d", re.I)


async def _teleport_note(changed: list[str], reply_text: str) -> str:
    """Deterministic teleport block: EVERY map-edit answer must end with
    teleport coordinates verified by the teleport_coords tool. When the model
    wrote none, compute them here from the first changed ADT and append - the
    numbers come from the real terrain (MCVT), never from the model's brush
    target (run batt_tp1: the model answered Z=220 from its edit parameter)."""
    if _TELEPORT_COORDS_RE.search(reply_text or ""):
        return ""
    from map_tools import teleport_coords as _teleport_coords

    adts = [n for n in changed if n.lower().endswith(".adt")]
    if not adts:
        return ""
    try:
        report = await _teleport_coords.invoke(path=adts[0])
    except Exception:
        # Guards ("already called") and resolution errors: the block is a
        # bonus on top of the answer, never a new error in it.
        return ""
    try:
        custom = "кастомн" in str(report.get("note", ""))
        lines = [
            "\n\n🗺️ **Координаты телепорта** (проверено инструментом, Z — высота рельефа под точкой):",
            f"- Карта: `{report['map']}`, тайл `{report['tile']}`",
            f"- X: {report['x']:.1f}, Y: {report['y']:.1f}, Z: {report['z']:.1f}",
        ]
        if custom:
            lines.append(
                "- Карта кастомная: в клиенте её ещё нет — ID появится после установки в Map.db2, телепорт по X/Y/Z делается уже после установки."
            )
        return "\n".join(lines)
    except Exception:
        return ""


def _harness_reject_details(exc: BaseException) -> tuple[str, str]:
    rej = getattr(exc, "rejection", None)
    code = getattr(rej, "code", None)
    msg = ""
    if rej is not None:
        err = getattr(rej, "error", None)
        msg = (getattr(err, "message", "") or "") if err is not None else ""
    if code is None:
        text = str(exc)
        if "Harness command rejected" in text:
            code = text.split("Harness command rejected:")[-1].strip()[:60] or "invalid_command"
    if code is None:
        return "", ""
    return str(code), str(msg)[:400]


async def chat(request: Request) -> StreamingResponse | JSONResponse:
    body = await request.json()
    message = (body.get("message") or "").strip()
    if len(message) > 100_000:
        return JSONResponse({"error": "сообщение слишком длинное"}, status_code=400)
    thoughtful = bool(body.get("thoughtful"))
    requested_cid = (body.get("chat_id") or "").strip()
    regenerate = bool(body.get("regenerate"))

    async def stream():
        nonlocal message
        import map_batch_tools

        map_batch_tools.BATCH_CANCEL = False
        queue: asyncio.Queue = asyncio.Queue()
        atts_in: list[str] = []
        _diag("REQUEST", f"режим={'вдумчивый' if thoughtful else 'быстрый'}" + (" | повтор" if regenerate else ""))
        try:
            async with _page_lock:
                chat = chat_store.ensure_chat(requested_cid)
                cid = chat["id"]
                if regenerate:
                    chat_store.pop_last_assistant(chat)
                    message = next(
                        (
                            item["text"]
                            for item in reversed(chat["messages"])
                            if item["role"] == "user"
                        ),
                        "",
                    )
                elif message:
                    atts_in = [str(a) for a in (body.get("attachments") or []) if isinstance(a, str)][:20]
                    chat_store.append_and_save(chat, "user", message, atts_in)
                if main.BACKEND in ("groq", "gemini", "cf"):
                    _agent_sessions.pop(cid, None)
                session = _agent_sessions.get(cid)
                fresh = session is None
                if fresh:
                    stage = "Загружаю историю чата" if chat["messages"] else "Запускаю модель"
                    yield json.dumps({"stage": stage}, ensure_ascii=False) + "\n"
                    if len(_agent_sessions) > 100:
                        for old_cid in list(_agent_sessions)[: len(_agent_sessions) - 50]:
                            _agent_sessions.pop(old_cid, None)
                            _CHAT_TOOL_LOG.pop(old_cid, None)
                    _agent_sessions[cid] = await main.agent.start_session()
                    session = _agent_sessions[cid]
                    _diag("SESSION", "новая сессия агента")
                before = _snapshot()
                files_now = [f["name"] for f in list_files()]
                full_message = message
                # A greeting or a question about the assistant itself must not
                # be primed by task context: the workspace listing, the done-log
                # and the restored history drag a weak local model back into the
                # previous map task instead of answering the question.
                smalltalk = bool(message and _SMALLTALK_RE.search(message))
                prev = chat["messages"][:-1] if message else chat["messages"]
                if fresh and prev and not smalltalk:
                    if not message:
                        for _m in reversed(prev):
                            if _m.get("role") == "user" and (_m.get("text") or "").strip():
                                full_message = _m["text"]
                                break
                    if main.BACKEND in ("groq", "gemini", "cf"):
                        block = chat_store.history_block(prev, msgs=4, chars=600)
                    else:
                        block = chat_store.history_block(prev)
                    if block:
                        full_message = (
                            "(Earlier in this same chat, restored from saved history:\n"
                            + block
                            + "\n— end of restored history. Address the user directly as \u0442\u044b and in first person; never describe them in third person; do not repeat the history.)\n\n"
                            + full_message
                        )
                done_log = _CHAT_TOOL_LOG.get(cid) or [] if fresh else []
                if fresh and done_log and not smalltalk:
                    full_message += (
                        "\n\n(DONE SO FAR in this chat, earlier requests - most recent last:\n"
                        + "\n".join(done_log[-12:])
                        + "\n— these tool actions were ALREADY performed. Do NOT repeat them; "
                        "verify results with read-only tools if unsure.)"
                    )
                if (
                    fresh
                    and not smalltalk
                    # Map-edit context only for map-ish tasks: on crash/vision/
                    # question requests it misdirected the model into "fixing"
                    # the recently edited tile instead of analyzing the crash.
                    and _MAP_TASK_RE.search(message)
                ):
                    map_state = workspace_tools.read_map_state(limit=8)
                    if map_state:
                        state_lines = "\n".join(
                            f"- {e.get('ts', '')} {e.get('tool', '')}: {e.get('file', '')}"
                            for e in map_state
                        )
                        full_message += (
                            "\n\n(MAP CHANGE LOG from workspace/.map_state.json - recent edits to "
                            "the map files in the workspace, most recent last:\n"
                            + state_lines
                            + "\n— take this history into account: build on past edits instead of "
                            "redoing or undoing them.)"
                        )
                if message and _PAST_REF_RE.search(message):
                    try:
                        past_hits = chat_store.search_history(message, limit=8)[:3]
                    except Exception:
                        past_hits = []
                    if past_hits:
                        past_lines = "\n".join(
                            f"- [{h.get('chat', '?')}] {h.get('role', '?')}: {h.get('excerpt', '')}"
                            for h in past_hits
                        )
                        full_message += (
                            "\n\n(The user seems to reference an earlier conversation. Relevant "
                            "excerpts from past chats:\n" + past_lines +
                            "\n\u2014 use them as context; if they do not answer the request, ask ONE "
                            "clarifying question.)"
                        )
                if message and atts_in and not smalltalk:
                    full_message += (
                        "\n\n(The user ATTACHED these files with this very message: "
                        + ", ".join(atts_in)
                        + ". Use EXACTLY these file names in tool calls - do not guess or "
                        "shorten them. If a tool says a file is not found, call "
                        "list_workspace_files and take the exact name from its output.)"
                    )
                if (
                    files_now
                    and not smalltalk
                    # File listing primes a weak model into "fixing" whatever
                    # it sees: crash/vision/general requests get only their own
                    # attachments, not the workspace inventory.
                    and _MAP_TASK_RE.search(message)
                ):
                    full_message += (
                        f"\n\n(Workspace files currently present: {_workspace_listing(files_now)})"
                    )
                unpacked_now = (
                    _unpacked_summary()
                    if not smalltalk and _MAP_TASK_RE.search(message)
                    else ""
                )
                if unpacked_now:
                    full_message += (
                        "\n\n(The archives the user attached are ALREADY unpacked and ready: "
                        + unpacked_now
                        + ". These files are visible to your workspace tools - work with them "
                        "directly according to the request. NEVER ask what to do with them and "
                        "NEVER ask the user to unpack anything.)"
                    )
                if smalltalk:
                    full_message = (
                        message
                        + "\n\n(CHAT MODE: the user greets you or asks what you can do. "
                        "Answer in plain Russian right away - ZERO tool calls. Do NOT touch "
                        "workspace or map files, do NOT continue any earlier task, do NOT "
                        "analyse crash logs: just describe your capabilities.)"
                    )
                if thoughtful:
                    full_message += THOUGHTFUL_SUFFIX
                else:
                    full_message += FAST_SUFFIX

                turn_counter = [0]
                tool_call_count = [0]
                crash_fb_used = False
                last_crash_result: list[str | None] = [None]
                _CRASH_FB_DIAG = [False]
                last_water_report: list[str | None] = [None]
                last_water_fix_text: list[str | None] = [None]
                tool_error_count = [0]
                tool_error_names: list[str] = []
                tool_pending: list[tuple[str, float]] = []
                tool_seconds_total = [0.0]
                tool_seconds_by_name: dict[str, float] = {}
                partial_text = [""]
                stalled = [None]
                stage_names: list[str] = []
                started_at = time.monotonic()

                async def on_event(event) -> None:
                    kind = event.__class__.__name__
                    if kind == "TurnStarted":
                        turn_counter[0] += 1
                        if turn_counter[0] > MAX_AGENT_TURNS or time.monotonic() - started_at > _agent_time_budget():
                            raise asyncio.CancelledError
                        partial_text[0] = ""
                        queue.put_nowait({"reset_text": True})
                        queue.put_nowait({
                            "stage": f"Шаг {turn_counter[0]}: анализирую запрос и составляю план",
                            "detail": "",
                        })
                    elif kind == "EntryAdded":
                        entry = event.entry
                        if entry.__class__.__name__ == "UnknownEntry":
                            queue.put_nowait({"stage": "Думаю над ответом…"})
                        elif entry.__class__.__name__ == "ToolCallEntry":
                            tool_call_count[0] += 1
                            _tool_timing_start(tool_pending, entry.name.split(".")[-1], time.monotonic())
                            try:
                                workspace_tools._active_tool_name.set(entry.name.split(".")[-1])
                            except Exception:
                                pass
                            try:
                                log = _CHAT_TOOL_LOG.setdefault(cid, [])
                                log.append(
                                    f"{entry.name.split('.')[-1]}({_args_brief(entry.arguments)})"
                                )
                                del log[:-30]
                            except Exception:
                                pass
                            stage = _stage_for_tool(entry.name)
                            stage_names.append(stage)
                            try:
                                _diag(
                                    "TOOL_CALL",
                                    f"{entry.name} args={json.dumps(entry.arguments, ensure_ascii=False)[:600]}",
                                )
                            except Exception:
                                pass
                            queue.put_nowait({
                                "stage": stage,
                                "detail": _args_brief(entry.arguments),
                            })
                    elif kind == "EntryCompleted":
                        entry = event.entry
                        if entry.__class__.__name__ == "ToolResultEntry":
                            tool_name = (entry.name or "инструмент").split(".")[-1]
                            spent = _tool_timing_finish(
                                tool_pending, tool_seconds_by_name, tool_name, time.monotonic()
                            )
                            if spent is not None:
                                tool_seconds_total[0] += spent
                                if spent > 60:
                                    _diag("SLOW_TOOL", f"{tool_name}: {spent:.1f} с")
                            spent_txt = f" за {spent:.1f} с" if spent is not None else ""
                            outcome = (
                                "ошибка, пробую по-другому"
                                if entry.is_error
                                else "готово, разбираю результат"
                            )
                            err_text = ""
                            if entry.is_error:
                                try:
                                    parts = []
                                    for block in entry.content or ():
                                        t = getattr(block, "text", None)
                                        if t:
                                            parts.append(str(t))
                                    err_text = " ".join(parts).strip()
                                except Exception:
                                    err_text = ""
                                if err_text:
                                    tool_error_count[0] += 1
                                    if len(tool_error_names) < 8:
                                        tool_error_names.append(tool_name)
                                    if tool_name == "adt_fix_water_flags":
                                        last_water_fix_text[0] = err_text
                                    _diag("TOOL_ERROR", f"{tool_name}: {err_text[:4000]}{spent_txt}")
                                    try:
                                        log = _CHAT_TOOL_LOG.setdefault(cid, [])
                                        log.append(f"{tool_name} → ошибка: {err_text[:120]}")
                                        del log[:-30]
                                    except Exception:
                                        pass
                            else:
                                try:
                                    parts = [
                                        str(getattr(block, "text", "") or "")
                                        for block in entry.content or ()
                                    ]
                                    total = sum(len(p) for p in parts)
                                    _diag("TOOL_RESULT", f"{tool_name}: {total} символов{spent_txt}")
                                    if tool_name == "analyze_crash_log" and total:
                                        # The model's own tool call must not
                                        # overwrite a better pre-analysis with
                                        # a weaker one ("unclear" for a .txt
                                        # without hex codes) - keep whichever
                                        # has a concrete crash_class.
                                        _tool_txt = "\n".join(parts).strip()
                                        try:
                                            _tool_parsed = json.loads(_tool_txt)
                                            _tool_cls = str(
                                                (_tool_parsed or {}).get("crash_class") or ""
                                            )
                                        except Exception:
                                            _tool_cls = ""
                                        if _tool_cls and _tool_cls != "unclear":
                                            last_crash_result[0] = _tool_txt
                                    elif tool_name == "adt_water_report" and total:
                                        last_water_report[0] = "\n".join(parts).strip()
                                except Exception:
                                    pass
                            queue.put_nowait({
                                "stage": f"{_stage_for_tool(tool_name)} — {outcome}",
                                "detail": err_text[:300],
                            })
                    elif kind == "TextDelta":
                        if event.text:
                            partial_text[0] += event.text
                            queue.put_nowait({"delta": event.text})

                workspace_tools._stage_sink.set(
                    lambda text: queue.put_nowait({"stage": text})
                )
                main.reset_tool_loop_guard()
                main.set_run_screenshot(
                    any(
                        str(a).lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"))
                        for a in atts_in
                    )
                )
                # Crash markers must be crash-specific: bare "ошибка"/"error"
                # appear in legit map tasks ("исправь ошибки флагов воды") and
                # wrongly flipped the run kind to non-map, so the TASK GATE
                # blocked every mutating tool (found in the water-fix test).
                main.set_run_task_kind(_run_task_kind_for(message))
                _ACTIVE_RUNS.add(cid)

                # Pre-vision: a weak model keeps skipping describe_screenshot and
                # guessing tiles. When the run carries an image, analyze it HERE,
                # server-side, and put the description plus the KB-verified tile
                # (when the knowledge base has one) straight into the prompt.
                vision_prefix = ""
                # Pre-coords: the weak model reinvents tile<->world math and
                # answers with wrong teleports (X=7733 for tile 28_21 instead
                # of X~1867). When the message asks for coordinates of a named
                # tile, compute them HERE from coords.py and inject the numbers.
                coord_m = re.search(
                    r"([a-z][\w\-]{2,30})[_ ](\d{1,2})[_ ](\d{1,2})(?:\.adt)?", message, re.I
                )
                asks_coords = bool(
                    re.search(r"координат|телепорт|coordinate|teleport|/tele\b", message, re.I)
                )
                if asks_coords and coord_m:
                    from coords import tile_bounds

                    cmap, crow, ccol = (
                        coord_m.group(1).lower(),
                        int(coord_m.group(2)),
                        int(coord_m.group(3)),
                    )
                    if 0 <= crow < 64 and 0 <= ccol < 64 and (crow or ccol):
                        min_x, max_x, min_y, max_y = tile_bounds(crow, ccol)
                        cx, cy = (min_x + max_x) / 2, (min_y + max_y) / 2
                        vision_prefix += (
                            f"\n\n(VERIFIED COORDINATES from the server's coordinate module - do not "
                            f"recompute and do not invent other numbers: tile {cmap}_{crow}_{ccol} "
                            f"(row {crow}, column {ccol}) covers X {min_x:.0f}..{max_x:.0f}, "
                            f"Y {min_y:.0f}..{max_y:.0f}; its CENTER is X = {cx:.1f}, Y = {cy:.1f}. "
                            f"A teleport command uses these world coordinates, e.g. "
                            f".tele x y or a GM command with map {cmap}.)"
                        )
                        # Zone name: the model invents one when unsure (run
                        # batt_coord3 called the Coldarra tile "Dragonblight").
                        # Take it from the KB zone-tile table instead.
                        try:
                            coord_zones = knowledge_tools.zone_for_tile(cmap, crow, ccol)
                        except Exception:
                            coord_zones = []
                        if coord_zones:
                            zone_note = (
                                f"the tile is in {coord_zones[0]}"
                                if len(coord_zones) == 1
                                else
                                f"the tile is in {coord_zones[0]} (this zone is listed first in "
                                f"the KB for a reason - trust it over the others), the tile sits "
                                f"on the border of: " + ", ".join(coord_zones)
                            )
                            vision_prefix += (
                                f"\n(VERIFIED ZONE from the KB zone-tile table, accuracy +/-1-2 "
                                f"tiles: {zone_note} - do not invent another zone.)"
                            )
                        else:
                            vision_prefix += (
                                f"\n(The KB zone-tile table has NO entry for tile "
                                f"{cmap}_{crow}_{ccol} - do NOT guess the zone name; verify it "
                                "via map_preview / adt_info textures or say it is uncertain.)"
                            )
                # Pre-hotkeys: the model sometimes answers "which hotkey…"
                # questions from memory with the CLASSIC Noggit layout
                # (R / T / E) and even claims the knowledge base confirms it
                # (run batt_hot1 - every binding was wrong). Inject the real
                # get_hotkey table right into the prompt.
                if _HOTKEY_TASK_RE.search(message):
                    hk_topics = getattr(main, "HOTKEYS", None)
                    if isinstance(hk_topics, dict) and hk_topics:
                        hk_lines = [
                            f"{tname}: "
                            + "; ".join(f"{k} = {v}" for k, v in tdata.items())
                            for tname, tdata in hk_topics.items()
                            if isinstance(tdata, dict)
                        ]
                        vision_prefix += (
                            "\n\n(VERIFIED NOGGIT RED HOTKEYS from the server's get_hotkey "
                            "table - these are the REAL bindings, quote them exactly and do "
                            "NOT invent others (Noggit Red has no single-key R/T/E sculpt "
                            "bindings):\n" + "\n".join(hk_lines) + ")"
                        )
                        queue.put_nowait({
                            "stage": "Проверяю горячие клавиши — готово, беру точную таблицу",
                        })
                # Pre-crash: a weak model may answer a crash question WITHOUT
                # calling analyze_crash_log at all, inventing exception types and
                # modules (run crash15: "WDB2.dll" out of thin air). When the
                # message looks like a crash report and names/implies a crash
                # file, analyze the newest matching file HERE and inject the
                # verdict into the prompt - the model then relays real facts.
                crash_files = [
                    f["name"] for f in list_files()
                    if f["name"].lower().endswith((".dmp", ".txt"))
                    and re.search(r"(crash|error|дамп)", f["name"], re.I)
                ]
                crash_files.sort(
                    key=lambda n: (WORKSPACE_DIR / n).stat().st_mtime,
                    reverse=True,
                )
                # Follow-up turns ("А здесь в чем проблема?" + files) carry no
                # crash keyword but do attach crash files - the pre-analysis
                # must run there too, or the model repeats its unverified
                # first-turn story (run: Screenshot_11, wrong "DEP" twice).
                crash_atts = [
                    a for a in atts_in
                    if str(a).lower().endswith((".dmp", ".txt"))
                    and re.search(r"(crash|error|дамп)", str(a), re.I)
                ]
                if _CRASH_TASK_RE.search(message) or crash_atts:
                    named = re.findall(r"[\w\-]+\.(?:txt|dmp)", message, re.I)
                    named += [n.strip() for n in re.findall(r"[\w\-. ]{4,80}\.(?:txt|dmp)", message, re.I)]
                    named = [n for n in dict.fromkeys(named)]
                    matched = [
                        n for n in named
                        if n in crash_files or any(n in f or f in n for f in crash_files)
                    ]
                    # Attached crash files count as named even when the
                    # message itself names nothing ("А здесь что крашит?").
                    matched += [a for a in crash_atts if a in crash_files]
                    matched = list(dict.fromkeys(matched))
                    # Analyze EVERY attached/named crash log (up to 3): with
                    # several files attached, a single-file verdict and "send
                    # more logs" was a dismissal (run Screenshot_12: three
                    # logs attached, one analyzed, two clusters missed).
                    targets = (
                        [f for f in crash_files if f in matched or any(m in f or f in m for m in matched)]
                        or crash_files[:1]
                    )[:3]
                    pre_results: list[dict] = []
                    for t in targets:
                        try:
                            pre = await asyncio.to_thread(
                                lambda tt=t: asyncio.run(
                                    crash_tools_mod.analyze_crash_log(str(tt))
                                )
                            )
                        except Exception as exc:
                            _diag("CRASH_PRE_ERROR", f"{t}: {exc}")
                            pre = {}
                        if pre:
                            pre_results.append(pre)
                    if pre_results:
                        primary = pre_results[0]
                        # Feed the pre-analysis into the crash-consistency
                        # check too: a model that skips analyze_crash_log
                        # and invents a verdict must still be caught by
                        # _crash_reply_conflicts / CRASH-FALLBACK.
                        compared = None
                        if len(pre_results) > 1:
                            compared = [
                                f"{r.get('file', '?')}: {r.get('crash_class', '?')}"
                                f"/{r.get('fail_kind', '?') or '?'}"
                                f" @ ...{(r.get('fail_address') or '')[-4:] or '????'}"
                                for r in pre_results
                            ]
                            primary = {**primary, "compared": compared}
                            primary = {**primary, "compared": compared}
                        # User says the crashes started after map edits ->
                        # the edited ADTs are a legitimate suspect: empty/
                        # broken texture layers or holes crash the client on
                        # entering the zone (user's own fix: remove empty
                        # layers in Noggit). Never answer "don't touch maps"
                        # when the user just edited them.
                        if re.search(
                            r"(правил|правил[аи]|редактировал|редактир|вносил|изменял)"
                            r"[^.]{0,60}(карт|adt|тайл)|телепорт",
                            message, re.I,
                        ):
                            primary = {**primary, "map_edit_context": True}
                        last_crash_result[0] = json.dumps(primary, ensure_ascii=False)
                        fact_lines = [
                            f"exception: {primary.get('exception', '')}",
                            f"crash_class: {primary.get('crash_class', '')}",
                            f"verdict: {primary.get('verdict', '')}",
                        ]
                        if compared:
                            kinds = {r.get("crash_class") for r in pre_results}
                            fact_lines.append(
                                f"compared {len(pre_results)} logs: " + " | ".join(compared)
                                + (" - ONE recurring cause" if len(kinds) == 1
                                   else " - MULTIPLE distinct crash types, name each")
                            )
                        # notable_modules deliberately NOT listed here: a
                        # weak model fixated on nvspcap/ShadowPlay as THE
                        # cause even when the verdict said content data
                        # (run Screenshot_11 / batt_crashfix1). The parsed
                        # exception and verdict are the story.
                        fact_lines += [
                            "steps: " + " | ".join(primary.get("steps", [])[:4]),
                        ]
                        if primary.get("map_edit_context"):
                            fact_lines.append(
                                "map_edit_context: the user edited a map right before these "
                                "crashes - the edited ADTs are the PRIME suspect (empty texture "
                                "layers, holes or broken chunks crash the client on entering the "
                                "zone). Suggest checking them: adt_check, adt_texture_report, "
                                "adt_check_seams on the edited tiles, and removing empty/unused "
                                "texture layers in Noggit. Do NOT say 'карты ни при чём'."
                            )
                        vision_prefix += (
                            f"\n\n(VERIFIED CRASH ANALYSIS done by the server before this run - "
                            f"these are REAL facts from {len(pre_results)} log file(s), do not "
                            "invent other exceptions or modules, base your answer on them. If the "
                            "user describes a recurring pattern (crash at high RAM usage, near a "
                            "specific NPC/model, in one zone), correlate it with these facts as "
                            "a hypothesis - do not dismiss it without analysis:\n"
                            + "\n".join(fact_lines) + ")"
                        )
                        queue.put_nowait({
                            "stage": "Разбираю крашлог — готово, разбираю результат",
                            "detail": ", ".join(r.get("file", "?") for r in pre_results),
                        })
                    elif _CRASH_TASK_RE.search(message):
                        # Crash question with NO crash file anywhere: the model
                        # must not assert what "the logs clearly show" (run
                        # Screenshot_11 turn 1: invented a DEP verdict out of
                        # thin air) - tell it to ask for the files instead.
                        vision_prefix += (
                            "\n\n(NO CRASH LOG ANALYZED - there is no .dmp/.txt crash file in the "
                            "workspace. Do NOT state what 'the logs clearly show' and do NOT name "
                            "an exception type or cause: ask the user to attach the crash files "
                            "(.dmp + .txt from the game's Errors folder) or to describe the "
                            "recurring pattern - when it crashes and what the player was doing.)"
                        )
                if main._run_vision["screenshot"]:
                    queue.put_nowait({"stage": "Смотрю на скриншот"})
                    images = [
                        a for a in atts_in
                        if str(a).lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"))
                    ]
                    for image_name in images[:2]:
                        try:
                            described = await vision_tools.describe_screenshot(
                                image=str(image_name),
                                question="What location, landmarks and terrain are visible?",
                            )
                            description = str(described.get("description", "")).strip()
                            hint = await asyncio.to_thread(
                                knowledge_tools.screenshot_hint, str(image_name)
                            )
                        except Exception as exc:
                            _diag("VISION_PRE_ERROR", f"{image_name}: {exc}")
                            continue
                        if description or hint:
                            main._run_vision["last_image"] = str(image_name)
                            if hint:
                                # The verified tile is already in context - the
                                # knowledge gate's purpose is fulfilled.
                                main._run_vision["knowledge_done"] = True
                            vision_prefix = (
                                f"[SYSTEM PRE-ANALYSIS of attached screenshot {image_name}]\n"
                                f"Description: {description}\n"
                                + (f"KB VERIFIED LOCALIZATION: {hint}\n" if hint else "")
                                + "Use the verified tile above when present; verify it via "
                                "adt_info (texture palette) + map_preview, then edit. Do NOT "
                                "call describe_screenshot again - it is already analyzed."
                            )
                            queue.put_nowait({"stage": "Смотрю на скриншот — готово, разбираю результат"})
                            break
                    if not vision_prefix:
                        queue.put_nowait({"stage": "Смотрю на скриншот — готово, разбираю результат"})

                task = asyncio.create_task(
                    session.run(
                        vision_prefix + "\n\n" + full_message if vision_prefix else full_message,
                        on_event=on_event,
                    )
                )

                async def watcher():
                    try:
                        await asyncio.wait_for(asyncio.shield(task), timeout=_agent_time_budget() + 60)
                    except (asyncio.TimeoutError, asyncio.CancelledError):
                        if not task.done():
                            task.cancel()
                        _diag("WATCHDOG", f"запрос={message[:150]!r} — нет итога за {_agent_time_budget() + 60} с, модель зависла; принудительная остановка")
                    finally:
                        queue.put_nowait(None)

                watch = asyncio.create_task(watcher())
                try:
                    first_token = True
                    last_stage = ""
                    last_event_at = time.monotonic()
                    silent_secs = 0
                    think_secs = 0
                    while True:
                        try:
                            item = await asyncio.wait_for(queue.get(), timeout=30)
                        except asyncio.TimeoutError:
                            silent_secs += 30
                            # Local Ollama models (big MoE on a small VRAM) can sit in prompt
                            # prefill far longer than cloud backends; killing them at cloud
                            # timeouts turned every slow generation into a false "stalled".
                            if main.BACKEND == "ollama":
                                stall_limit = 900 if thoughtful else 600
                                think_limit = 900
                                silent_kill = 1200
                            else:
                                stall_limit = 240 if thoughtful else 120
                                think_limit = 240
                                silent_kill = 360
                            stream_idle = main.stream_idle_seconds()
                            think_idle = main.reasoning_idle_seconds()
                            think_secs = think_secs + 30 if think_idle < 35 else 0
                            _diag(
                                "WAIT",
                                f"нет событий уже {silent_secs} с — "
                                + (
                                    "модель думает, поток провайдера активен"
                                    if stream_idle < 10 or think_idle < 10
                                    else f"поток молчит уже {stream_idle:.0f} с"
                                )
                                + f"; последний этап: {last_stage or '(старт запроса)'}",
                            )
                            if silent_secs >= silent_kill and stream_idle >= 120:
                                stalled[0] = "thinking"
                                _diag(
                                    "STALL-THINKING",
                                    f"модель думает уже {silent_secs} с без видимого результата — обрываю запрос",
                                )
                                task.cancel()
                            elif silent_secs >= think_limit and think_secs >= think_limit:
                                stalled[0] = "thinking"
                                _diag(
                                    "STALL-THINKING",
                                    f"модель размышляет без результата уже {think_secs} с — обрываю запрос",
                                )
                                task.cancel()
                            elif silent_secs >= stall_limit and stream_idle >= stall_limit:
                                stalled[0] = "silent"
                                _diag(
                                    "STALL",
                                    f"поток модели молчит уже {stream_idle:.0f} с — обрываю зависший запрос",
                                )
                                task.cancel()
                            continue
                        silent_secs = 0
                        stage_elapsed = time.monotonic() - last_event_at
                        if stage_elapsed >= 15:
                            _diag(
                                "SLOW",
                                f"этап «{last_stage or 'старт запроса'}» занял {stage_elapsed:.0f} с",
                            )
                        last_event_at = time.monotonic()
                        if item is None:
                            break
                        if "stage" in item:
                            last_stage = item["stage"]
                            _diag("STAGE", (item["stage"] + " | " + item["detail"]) if item.get("detail") else item["stage"])
                        elif "delta" in item and first_token:
                            first_token = False
                            _diag("FIRST_TOKEN", f"первый токен через {time.monotonic() - started_at:.0f} с")
                        yield json.dumps(item, ensure_ascii=False) + "\n"
                    state = None
                    try:
                        state = await task
                    except asyncio.CancelledError:
                        pass
                    except Exception as exc:
                        h_code, h_msg = _harness_reject_details(exc)
                        if h_code is None:
                            raise
                        _agent_sessions.pop(cid, None)
                        _diag("HARNESS", f"внутренний сбой сессии агента: код={h_code}; сообщение={h_msg}; сессия пересоздана")
                        yield json.dumps({
                            "error": (
                                "Внутренний сбой сессии агента (" + h_code + "). Я уже пересоздал сессию — "
                                "отправь тот же запрос ещё раз, и я продолжу с того места, где остановился."
                            )
                        }, ensure_ascii=False) + "\n"
                        return
                    timed_out = state is None
                    if stalled[0]:
                        _agent_sessions.pop(cid, None)
                        if stalled[0] == "thinking":
                            _diag("STALL-THINKING", f"запрос={message[:150]!r} — модель думала слишком долго; сессия пересоздана")
                            yield json.dumps({
                                "error": (
                                    "Модель думала слишком долго, и запрос был остановлен автоматически "
                                    "(обычно это перегрузка бесплатного лимита или слишком большой контекст). "
                                    "Сессия пересоздана — отправь запрос ещё раз; если повторится, "
                                    "переключи нейросеть или начни новый чат."
                                )
                            }, ensure_ascii=False) + "\n"
                        else:
                            _diag("STALL-TIMEOUT", f"запрос={message[:150]!r} — модель перестала отвечать; сессия пересоздана")
                            yield json.dumps({
                                "error": (
                                    "Нейросеть перестала отвечать, и запрос был остановлен автоматически. "
                                    "Сессия пересоздана — отправь тот же запрос ещё раз; "
                                    "если это повторится, переключи нейросеть или модель."
                                )
                            }, ensure_ascii=False) + "\n"
                        return
                    if timed_out:
                        _agent_sessions.pop(cid, None)
                        _diag("TIMEOUT", f"запрос={message[:150]!r} — модель не успела за {_agent_time_budget()} с; сессия пересоздаётся")
                    elif state.__class__.__name__ == "Busy":
                        _agent_sessions.pop(cid, None)
                        _diag("BUSY", "сессия была занята, пересоздана")
                    if timed_out or state.__class__.__name__ == "Completed":
                        reply_text = (state.text if state is not None else partial_text[0]) or ""
                        if timed_out:
                            queue.put_nowait({
                                "stage": "\u23f0 \u041f\u043e\u0434\u0432\u043e\u0436\u0443 \u0438\u0442\u043e\u0433",
                                "detail": "",
                            })
                            recent = "; ".join(stage_names[-5:])
                            after_now = _snapshot()
                            touched = [
                                n for n in after_now
                                if before.get(n) != after_now[n]
                                and not n.startswith(CHANGES_PREFIX)
                            ]
                            touched_note = ""
                            if touched:
                                shown = ", ".join(touched[:8]) + ("\u2026" if len(touched) > 8 else "")
                                touched_note = (
                                    f" \u0417\u0430 \u044d\u0442\u043e\u0442 \u0437\u0430\u043f\u0440\u043e\u0441 \u0443\u0436\u0435 \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u044b \u0444\u0430\u0439\u043b\u044b: {shown} \u2014 "
                                    "\u043e\u043d\u0438 \u0441\u043e\u0445\u0440\u0430\u043d\u0435\u043d\u044b \u0441 \u0430\u0432\u0442\u043e\u0431\u044d\u043a\u0430\u043f\u043e\u043c (\u043e\u0442\u043a\u0430\u0442 \u0447\u0435\u0440\u0435\u0437 restore_backup)."
                                )
                            note = (
                                "\u23f0 \u042f \u0441\u0434\u0435\u043b\u0430\u043b \u0441\u043b\u0438\u0448\u043a\u043e\u043c \u043c\u043d\u043e\u0433\u043e \u0448\u0430\u0433\u043e\u0432 \u0438 \u043e\u0441\u0442\u0430\u043d\u043e\u0432\u0438\u043b\u0441\u044f \u043d\u0430 \u043b\u0438\u043c\u0438\u0442\u0435, \u0447\u0442\u043e\u0431\u044b \u043d\u0435 \u0437\u0430\u0432\u0438\u0441\u043d\u0443\u0442\u044c \u043d\u0430\u0432\u0441\u0435\u0433\u0434\u0430."
                                + (f" \u041f\u043e\u0441\u043b\u0435\u0434\u043d\u0438\u0435 \u0448\u0430\u0433\u0438: {recent}." if recent else "")
                                + touched_note
                                + " \u041d\u0430\u043f\u0438\u0448\u0438 \u00ab\u043f\u0440\u043e\u0434\u043e\u043b\u0436\u0430\u0439\u00bb \u2014 \u044f \u043f\u0440\u043e\u0434\u043e\u043b\u0436\u0443 \u0441 \u044d\u0442\u043e\u0433\u043e \u043c\u0435\u0441\u0442\u0430."
                            )
                            reply_text = (reply_text.strip() + "\n\n" + note).strip()
                        for _attempt in range(2):
                            leak = _parse_leaked_tool_call(reply_text) or _parse_xml_tool_call(reply_text)
                            if not leak or timed_out:
                                break
                            leak_name, leak_args = leak
                            queue.put_nowait({
                                "stage": _stage_for_tool(leak_name),
                                "detail": _args_brief(leak_args),
                            })
                            result_note = await _run_leaked_tool(leak_name, leak_args)
                            leak_task = asyncio.create_task(session.run(
                                "(System note: your previous reply contained a tool call as plain "
                                f"text (<function={leak_name}> markup or JSON) instead of a real tool "
                                "call, so the tool never executed. "
                                "The app executed the tool for you. Tool result:\n"
                                + result_note
                                + "\n\nContinue the task from this result. Reply in Russian, in first "
                                "person, address the user as ты. NEVER output tool calls as text "
                                "(<function=...> or JSON) - call tools normally or write the final answer.)",
                                on_event=on_event,
                            ))
                            try:
                                follow = await asyncio.wait_for(asyncio.shield(leak_task), timeout=_followup_budget())
                            except asyncio.TimeoutError:
                                leak_task.cancel()
                                follow = None
                                _diag("LEAK-TIMEOUT", f"продолжение после tool-call не уложилось в {_followup_budget()} с — остановлено")
                            if follow is not None and follow.__class__.__name__ == "Completed":
                                reply_text = follow.text or ""
                                continue
                            break
                        if not reply_text.strip() and not timed_out:
                            # Local models occasionally end a run with an EMPTY final
                            # message (all text went into thinking). One retry with an
                            # explicit "answer now" nudge instead of showing "(пустой ответ)".
                            _diag("EMPTY-REPLY", "модель вернула пустой финальный ответ — повтор с подсказкой")
                            queue.put_nowait({"stage": "Ответ потерялся — прошу повторить итог", "detail": ""})
                            retry_task = asyncio.create_task(session.run(
                                "(System note: your previous reply arrived EMPTY. Do not call any "
                                "tools - write the final answer NOW, in Russian, in first person, "
                                "addressing the user as ты: what you just did, the results/numbers "
                                "you got, and what to check next.)",
                                on_event=on_event,
                            ))
                            try:
                                retry = await asyncio.wait_for(asyncio.shield(retry_task), timeout=_followup_budget())
                            except asyncio.TimeoutError:
                                retry_task.cancel()
                                retry = None
                                _diag("EMPTY-REPLY-TIMEOUT", f"повтор не уложился в {_followup_budget()} с — остановлен")
                            if retry is not None and retry.__class__.__name__ == "Completed" and (retry.text or "").strip():
                                reply_text = retry.text
                        _reply_plain = _strip_leaked_markup(reply_text)
                        _ws_after = _snapshot()
                        _ws_touched = [
                            n for n in _ws_after
                            if before.get(n) != _ws_after[n] and not n.startswith(CHANGES_PREFIX)
                        ]
                        _ws_map_touched = _map_changed(_ws_touched)
                        _false_success = (
                            _FALSE_SUCCESS_RE.search(_reply_plain)
                            and not _FALSE_SUCCESS_NEG_RE.search(_reply_plain)
                        )
                        if (
                            not timed_out
                            and _ACTION_REQUEST_RE.search(message)
                            and (not _ws_touched or (_false_success and not _ws_map_touched))
                            and (
                                (not stage_names and _INTENT_REPLY_RE.search(_reply_plain))
                                or (tool_call_count[0] > 0 and _PLANNING_LEAK_RE.search(_reply_plain))
                                or (tool_call_count[0] > 0 and _false_success)
                            )
                        ):
                            queue.put_nowait({"stage": "Делаю по-настоящему", "detail": ""})
                            _diag(
                                "INTENT-REPLY",
                                f"запрос={message[:150]!r} — модель закончила "
                                + (
                                    "намерением без вызова инструментов"
                                    if not stage_names
                                    else (
                                        "ЛОЖНЫМ отчётом об успехе (мутаций не было, файлы не изменены)"
                                        if _false_success
                                        else "планом/расчётами вместо результата (файлы не изменены)"
                                    )
                                )
                                + "; принуждаю продолжить",
                            )
                            _cont_note = (
                                "(System note: your previous reply CLAIMED success, but nothing "
                                "was actually done - every mutating tool call you made returned "
                                "an error and no file in the workspace changed. Do NOT claim "
                                "success again. Your ONLY next steps: 1) call the exact "
                                "map_preview named in the last tool error (e.g. "
                                "map_preview(pattern=\"unpacked/northrend/northrend_17_24.adt\")); "
                                "2) IMMEDIATELY repeat your blocked edit call with the SAME "
                                "arguments - it will pass now; 3) verify with adt_check and "
                                "write the final answer with the real list of changed files. "
                                "Never call install_map_to_client for edit tasks - changed "
                                "files attach to the reply automatically. Reply in Russian, "
                                "address the user as ты.)"
                                if _false_success
                                else "(System note: your previous reply was a plan or reasoning "
                                "notes, not a result - no file in the workspace changed and "
                                "the task is NOT done. The user is still waiting for the "
                                "RESULT. Call the required tools NOW, finish the task, then "
                                "write the final answer with the list of changed files. "
                                "Reply in Russian, address the user as ты.)"
                            )
                            cont_task = asyncio.create_task(
                                session.run(
                                    _cont_note,
                                    on_event=on_event,
                                )
                            )
                            try:
                                cont = await asyncio.wait_for(asyncio.shield(cont_task), timeout=_followup_budget())
                            except asyncio.TimeoutError:
                                cont_task.cancel()
                                cont = None
                                _diag("CONT-TIMEOUT", f"продолжение после ответа-намерения не уложилось в {_followup_budget()} с — остановлено")
                            if cont is not None and cont.__class__.__name__ == "Completed" and (cont.text or "").strip():
                                reply_text = cont.text or ""
                        if (
                            not timed_out
                            and tool_call_count[0] > 0
                            and (_SELF_TALK_RE.search(reply_text) or _LECTURE_RE.search(reply_text))
                        ):
                            queue.put_nowait({"stage": "Собираю итог для тебя", "detail": ""})
                            _diag(
                                "SELF-TALK",
                                f"запрос={message[:120]!r} — модель ответила системе инструментов или написала отчёт о функциях вместо решения; переспрашиваю итог",
                            )
                            fix_task = asyncio.create_task(
                                session.run(
                                    "(System note: your previous reply was NOT an answer to the user - "
                                    "you either addressed the tool system (guards, tool names) or wrote "
                                    "a bureaucratic report about which of your functions can or cannot "
                                    "be used and what is missing. The user asked for a JOB, not a report. "
                                    "Write the final reply TO THE USER now, in Russian, addressed as ты, "
                                    "like an experienced friend-mapper: result first, short, no tool "
                                    "names, no function lists, no self-checks. Use the tool results you "
                                    "already have to actually DO the task if possible; if information is "
                                    "genuinely missing, ask ONE concrete human question.)",
                                    on_event=on_event,
                                )
                            )
                            try:
                                fix = await asyncio.wait_for(asyncio.shield(fix_task), timeout=_followup_budget())
                            except asyncio.TimeoutError:
                                fix_task.cancel()
                                fix = None
                                _diag("SELF-TALK-TIMEOUT", "переспрос итога не уложился в срок — оставлен прежний ответ")
                            if fix is not None and fix.__class__.__name__ == "Completed" and (fix.text or "").strip():
                                reply_text = fix.text or ""
                        # Crash-analysis turns get a deterministic floor: if a
                        # dump/log was parsed but the final reply (before or after
                        # the re-ask) never mentions the crash, the model drifted;
                        # answer from the tool result instead.
                        # Water-flag turns get the same deterministic floor as
                        # crash turns: when the fix tool said "nothing to fix"
                        # and the reply still claims a water fix, answer from
                        # the water report instead of the model's fantasy.
                        _water_truth = _water_truth_reply(
                            last_water_fix_text[0], last_water_report[0], _main_text(reply_text)
                        )
                        _crash_conflicts_now = _crash_reply_conflicts(
                            last_crash_result[0], _main_text(reply_text)
                        )
                        _diag(
                            "CRASH-CHECK",
                            f"last_crash={'set' if last_crash_result[0] else 'None'} "
                            f"conflicts={_crash_conflicts_now} "
                            f"self_talk={bool(_SELF_TALK_RE.search(reply_text))} "
                            f"lecture={bool(_LECTURE_RE.search(reply_text))}",
                        )
                        if _water_truth:
                            reply_text = _water_truth
                            _diag(
                                "WATER-TRUTH",
                                "модель заявила правку воды при 'nothing to fix' — подставляю честный ответ из adt_water_report",
                            )
                        elif last_crash_result[0] and (
                            _SELF_TALK_RE.search(reply_text)
                            or _LECTURE_RE.search(reply_text)
                            or not re.search(r"краш|аварий|crash|access|#?132|0x[0-9a-f]", reply_text, re.I)
                            or (
                                _FALSE_SUCCESS_RE.search(_main_text(reply_text))
                                and not _FALSE_SUCCESS_NEG_RE.search(_main_text(reply_text))
                            )
                            or _crash_reply_conflicts(last_crash_result[0], _main_text(reply_text))
                        ):
                            fb = _crash_fallback_reply(last_crash_result[0])
                            if fb:
                                if not _CRASH_FB_DIAG[0]:
                                    _diag("CRASH-FALLBACK", "ответ модели не про краш — подставляю итог из analyze_crash_log")
                                    _CRASH_FB_DIAG[0] = True
                                reply_text = fb
                                crash_fb_used = True
                        reply_text = _strip_leaked_markup(_strip_thinking(reply_text))
                        if not timed_out and _mostly_latin(_main_text(reply_text)):
                            _diag("RU-GUARD", "ответ написан не по-русски — перевожу на русский")
                            yield json.dumps({"stage": "Перевожу ответ на русский", "detail": ""}, ensure_ascii=True) + "\n"
                            lang_task = asyncio.create_task(_ollama_translate(reply_text))
                            lang_fallback = None
                            translated, translated_via = None, ""
                            try:
                                translated, translated_via = await asyncio.wait_for(lang_task, timeout=_followup_budget())
                            except asyncio.TimeoutError:
                                lang_task.cancel()
                                _diag("RU-GUARD-TIMEOUT", f"перевод не уложился в {_followup_budget()} с — показываю ответ без перевода")
                            if not translated:
                                lang_fallback = asyncio.create_task(session.run(_LANG_NOTE, on_event=on_event))
                                lang_deadline = time.monotonic() + _followup_budget()
                                while not lang_fallback.done():
                                    try:
                                        item = await asyncio.wait_for(queue.get(), timeout=5)
                                    except asyncio.TimeoutError:
                                        if time.monotonic() > lang_deadline:
                                            lang_fallback.cancel()
                                            _diag("RU-GUARD-TIMEOUT", f"резервный перевод не уложился в {_followup_budget()} с — показываю ответ без перевода")
                                            break
                                        continue
                                    yield json.dumps(item, ensure_ascii=True) + "\n"
                                while not queue.empty():
                                    try:
                                        item = queue.get_nowait()
                                    except asyncio.QueueEmpty:
                                        break
                                    yield json.dumps(item, ensure_ascii=True) + "\n"
                                if lang_fallback.done():
                                    try:
                                        lang_state = lang_fallback.result()
                                        if lang_state.__class__.__name__ == "Completed" and (lang_state.text or "").strip():
                                            translated = lang_state.text
                                    except (asyncio.CancelledError, Exception):
                                        pass
                            if translated and translated.strip():
                                reply_text = translated
                                if translated_via:
                                    _diag("RU-GUARD", f"ответ переведён через {translated_via}")
                            else:
                                reply_text = reply_text + "\n\n_(Перевод на русский не успел выполниться — модель была слишком медленной. Напиши «переведи», и я переведу этот ответ.)_"
                        after = _snapshot()
                        changed = [
                            n for n in after
                            if before.get(n) != after[n]
                            and not n.startswith(CHANGES_PREFIX)
                        ]
                        # The "no edits happened" note and the changed-files
                        # report must look at map artifacts: a *.png preview
                        # from map_preview is not the edit the model claims.
                        map_changed = _map_changed(changed)
                        reply_text = reply_text + await _auto_check_changed(map_changed)
                        reply_text = reply_text + await _teleport_note(map_changed, reply_text)
                        # The "attempts failed" warning is noise on a
                        # deterministic crash reply: the fallback already told
                        # the user the verified facts.
                        if not crash_fb_used:
                            reply_text = reply_text + _self_check_note(
                                map_changed,
                                tool_error_count[0],
                                tool_error_names,
                                bool(_ACTION_REQUEST_RE.search(message))
                                and not _READONLY_HINT_RE.search(message),
                            )
                        attachments = list(changed)
                        if attachments:
                            try:
                                archive_name = _pack_changed(attachments)
                                if archive_name:
                                    attachments.append(archive_name)
                                    queue.put_nowait({
                                        "stage": "\ud83d\udce6 \u0421\u043e\u0431\u0438\u0440\u0430\u044e \u0430\u0440\u0445\u0438\u0432 \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u0439",
                                        "detail": archive_name,
                                    })
                            except Exception:
                                pass
                        while not queue.empty():
                            try:
                                _extra = queue.get_nowait()
                            except asyncio.QueueEmpty:
                                break
                            yield json.dumps(_extra, ensure_ascii=True) + "\n"
                        chat_store.append_and_save(chat, "assistant", reply_text, changed)
                        _diag(
                            "DONE",
                            f"ответ {len(reply_text)} символов за {time.monotonic() - started_at:.0f} с, "
                            f"шагов={turn_counter[0]}, вызовов_инструментов={tool_call_count[0]}, "
                            f"ошибок_инструментов={tool_error_count[0]}"
                            + (f" ({', '.join(tool_error_names)})" if tool_error_names else "")
                            + f", время_инструментов={tool_seconds_total[0]:.1f} с"
                            + (
                                f" (дольше всех {max(tool_seconds_by_name, key=tool_seconds_by_name.get)} "
                                f"{max(tool_seconds_by_name.values()):.1f} с)"
                                if tool_seconds_by_name
                                else ""
                            ),
                        )
                        yield json.dumps(
                            {
                                "done": True,
                                "reply": reply_text,
                                "attachments": attachments,
                                "chat_id": cid,
                            },
                            ensure_ascii=False,
                        ) + "\n"
                    else:
                        if state.__class__.__name__ == "Busy":
                            yield json.dumps(
                                {"error": "Прошлый запрос ещё не завершился, и сессия зависла. Я пересоздал сессию — отправь запрос ещё раз, теперь ответ придёт."},
                                ensure_ascii=False,
                            ) + "\n"
                        else:
                            err = getattr(state, "error", None)
                            err_msg = (getattr(err, "message", "") or "").strip() if err is not None else ""
                            err_code = getattr(err, "code", None) if err is not None else None
                            if err_msg:
                                _diag("FAILED", f"код={err_code}: {err_msg[:500]}")
                                quota.note_error(err_msg)
                                fallback_msg = await _groq_daily_limit_fallback(err_msg)
                                if fallback_msg:
                                    _agent_sessions.pop(cid, None)
                                    yield json.dumps({"stage": "\u041f\u0435\u0440\u0435\u043a\u043b\u044e\u0447\u0430\u044e\u0441\u044c \u043d\u0430 Ollama", "detail": main.MODEL}, ensure_ascii=False) + "\n"
                                    yield json.dumps({"error": fallback_msg}, ensure_ascii=False) + "\n"
                                    return
                                limit_msg = _friendly_limit_message(err_msg, err_code)
                                if limit_msg is not None:
                                    yield json.dumps({"error": limit_msg}, ensure_ascii=False) + "\n"
                                else:
                                    hint = ""
                                    low = err_msg.lower()
                                    if err_code == "invalid_command" or "invalid_command" in low:
                                        _agent_sessions.pop(cid, None)
                                        hint = " — внутренний сбой сессии агента, я её пересоздал. Отправь тот же запрос ещё раз, я продолжу."
                                    elif err_code == "completion_rate_limited" or "429" in err_msg or "rate limit" in low:
                                        hint = " — лимит запросов, подожди минуту и повтори."
                                    yield json.dumps(
                                        {"error": f"Агент не завершил обработку ({err_code}): {err_msg[:280]}{hint}"},
                                        ensure_ascii=False,
                                    ) + "\n"
                            else:
                                yield json.dumps(
                                    {"error": f"Агент не завершил обработку: {state.__class__.__name__}"},
                                    ensure_ascii=False,
                                ) + "\n"
                finally:
                    _ACTIVE_RUNS.discard(cid)
                    watch.cancel()
                    if not task.done():
                        task.cancel()
                        _agent_sessions.pop(cid, None)
                        _diag("ABORT", "запрос прерван, сессия пересоздаётся")
        except Exception as exc:
            if "Harness command rejected" in str(exc) or "invalid_command" in str(exc):
                _agent_sessions.pop(cid, None)
            _diag(
                "ERROR",
                f"запрос={message[:200]!r} режим={'вдумчивый' if thoughtful else 'быстрый'} "
                f"ошибка={exc.__class__.__name__}: {str(exc)[:400]}",
            )
            for tb_line in traceback.format_exc().strip().splitlines()[-15:]:
                _diag("ERROR-TRACE", tb_line)
            quota.note_error(str(exc))
            fallback_msg = await _groq_daily_limit_fallback(str(exc))
            if fallback_msg:
                yield json.dumps({"error": fallback_msg}, ensure_ascii=False) + "\n"
                return
            limit_msg = _friendly_limit_message(str(exc), None)
            yield json.dumps({"error": limit_msg if limit_msg else str(exc)}, ensure_ascii=False) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson")


async def cancel_run(request: Request) -> JSONResponse:
    """Ask a running batch tool (adt_batch_terrain) to stop between tiles."""
    import map_batch_tools

    map_batch_tools.BATCH_CANCEL = True
    _diag("CANCEL", "\u0437\u0430\u043f\u0440\u043e\u0441 \u043d\u0430 \u043e\u0441\u0442\u0430\u043d\u043e\u0432\u043a\u0443 \u043f\u0430\u043a\u0435\u0442\u043d\u043e\u0439 \u043e\u043f\u0435\u0440\u0430\u0446\u0438\u0438")
    return JSONResponse({"cancelled": True})


async def export_files(request: Request) -> JSONResponse:
    """Copy workspace files to a folder chosen by the user (export helper)."""
    import shutil

    from workspace_tools import resolve_in_workspace

    body = await request.json()
    dest = str(body.get("dest") or "").strip()
    names = body.get("files") or []
    import paths_tools

    delivery = (paths_tools.load_paths().get("upconverter_output") or "").strip()
    if not delivery or not os.path.isdir(delivery):
        return JSONResponse(
            {"error": "папка выгрузки не задана - назначь её через Пути к папкам (upconverter_output)"},
            status_code=400,
        )
    dest_path = Path(dest).resolve()
    delivery_path = Path(delivery).resolve()
    if delivery_path != dest_path and delivery_path not in dest_path.parents:
        return JSONResponse(
            {"error": "экспорт разрешён только в папку выгрузки (upconverter_output) и её подпапки"},
            status_code=400,
        )
    if not dest_path.is_dir():
        return JSONResponse({"error": "указанной папки не существует"}, status_code=400)
    if not isinstance(names, list) or not names:
        return JSONResponse({"error": "no files selected"}, status_code=400)
    copied = 0
    errors: list[str] = []
    for name in names[:200]:
        try:
            src_file = resolve_in_workspace(str(name))
            if not src_file.is_file():
                continue
            shutil.copy2(src_file, dest_path / src_file.name)
            copied += 1
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    return JSONResponse({"copied": copied, "errors": errors})


async def workspace_clear(request: Request) -> JSONResponse:
    """Delete ALL files and folders inside the workspace (irreversible)."""
    deleted = 0
    if WORKSPACE_DIR.exists():
        for entry in list(WORKSPACE_DIR.iterdir()):
            try:
                if entry.is_dir() and not entry.is_symlink():
                    import shutil

                    shutil.rmtree(entry, ignore_errors=True)
                    deleted += 1
                else:
                    entry.unlink(missing_ok=True)
                    deleted += 1
            except OSError:
                continue
    return JSONResponse({"deleted": deleted})


async def files(request: Request) -> JSONResponse:
    return JSONResponse(list_files())


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}
TEXT_EXTS = {
    ".txt", ".md", ".sql", ".json", ".csv", ".lua", ".toc", ".xml", ".html",
    ".css", ".js", ".py", ".ini", ".cfg", ".conf", ".log", ".yaml", ".yml",
}
ARCHIVE_EXTS = {".zip", ".rar", ".7z"}
MAX_PREVIEW_BYTES = 200_000


async def preview(request: Request) -> JSONResponse:
    from workspace_tools import _open_archive, resolve_in_workspace

    name = request.path_params["name"]
    try:
        target = resolve_in_workspace(name)
    except Exception:
        return JSONResponse({"error": "invalid path"}, status_code=400)
    if not target.is_file():
        return JSONResponse({"error": "file not found"}, status_code=404)
    ext = target.suffix.lower()
    if ext in IMAGE_EXTS:
        return JSONResponse({"kind": "image"})
    if ext in ARCHIVE_EXTS:
        try:
            with _open_archive(target) as archive:
                entries = [
                    {"name": info.filename, "size_bytes": info.file_size}
                    for info in list(archive.infolist())[:500]
                ]
        except Exception as exc:
            return JSONResponse({"kind": "error", "message": str(exc)})
        return JSONResponse({"kind": "archive", "entries": entries})
    if ext in TEXT_EXTS and target.stat().st_size <= MAX_PREVIEW_BYTES:
        return JSONResponse(
            {"kind": "text", "content": target.read_text(encoding="utf-8", errors="replace")}
        )
    return JSONResponse({"kind": "binary"})


async def chat_steer(request: Request) -> JSONResponse:
    """Add a message to the agent's RUNNING turn (mid-run steering)."""
    body = await request.json()
    text = str(body.get("message") or "").strip()
    cid = str(body.get("chat_id") or "").strip()
    if not text:
        return JSONResponse({"error": "пустое сообщение"}, status_code=400)
    session = _agent_sessions.get(cid)
    if session is None or cid not in _ACTIVE_RUNS:
        return JSONResponse(
            {"error": "агент сейчас не работает — отправь это как обычный запрос"},
            status_code=409,
        )
    try:
        turn = await session.send_message(text[:8000])
    except Exception as exc:
        _diag("STEER-ERROR", f"{exc.__class__.__name__}: {str(exc)[:200]}")
        return JSONResponse(
            {"error": "агент не принял сообщение — отправь его после ответа ещё раз"},
            status_code=409,
        )
    if getattr(turn, "started", False):
        try:
            await session.cancel()
        except Exception:
            pass
        _agent_sessions.pop(cid, None)
        _ACTIVE_RUNS.discard(cid)
        return JSONResponse(
            {"error": "агент уже завершил работу — отправь сообщение ещё раз обычным способом"},
            status_code=409,
        )
    chat = chat_store.load_chat(cid)
    if chat is not None:
        chat_store.append_and_save(chat, "user", text, [])
    _diag("STEER", f"chat={cid} текст={text[:200]!r}")
    return JSONResponse({"ok": True})


async def chat_truncate(request: Request) -> JSONResponse:
    """Drop saved history from an edited user message onward (message editing)."""
    body = await request.json()
    cid = (body.get("chat_id") or "").strip()
    text = body.get("text") or ""
    chat = chat_store.load_chat(cid) if cid else None
    if chat is None:
        return JSONResponse({"ok": False, "error": "Чат не найден"}, status_code=404)
    index = None
    for i in range(len(chat["messages"]) - 1, -1, -1):
        item = chat["messages"][i]
        if item["role"] == "user" and item["text"] == text:
            index = i
            break
    if index is None:
        return JSONResponse({"ok": False, "error": "Сообщение не найдено"}, status_code=404)
    removed = chat_store.truncate_from(chat, index)
    return JSONResponse({"ok": True, "removed": removed})


async def backups_list(request: Request) -> JSONResponse:
    try:
        items = await list_backups.invoke()
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    return JSONResponse(items)


async def kb_search(request: Request) -> JSONResponse:
    query = (request.query_params.get("q") or "").strip()
    if not query:
        return JSONResponse({"results": []})
    try:
        results = knowledge_tools._search(query)[:12]
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    for item in results:
        item["text"] = str(item.get("text", ""))[:400]
    return JSONResponse({"results": results})


async def kb_doc(request: Request) -> JSONResponse:
    name = (request.query_params.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "не указан документ"}, status_code=400)
    try:
        doc = await knowledge_tools.get_document.invoke(name=name)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    return JSONResponse(doc)


async def backups_restore(request: Request) -> JSONResponse:
    body = await request.json()
    name = (body.get("name") or "").strip()
    if not name:
        return JSONResponse({"ok": False, "error": "Не указано имя бэкапа."}, status_code=400)
    try:
        result = await restore_backup.invoke(name=name)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "message": result})


async def chats_list(request: Request) -> JSONResponse:
    return JSONResponse(chat_store.list_chats())


def _chat_to_markdown(chat: dict) -> str:
    title = str(chat.get("title") or "Чат")
    created = float(chat.get("created") or 0.0)
    stamp = (
        datetime.fromtimestamp(created, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        if created > 0
        else ""
    )
    lines = [f"# {title}", ""]
    if stamp:
        lines += [f"*Начат: {stamp}*", ""]
    for m in chat.get("messages", []):
        who = "🧑 Вы" if m.get("role") == "user" else "🐵 Ассистент"
        ts = float(m.get("ts") or 0.0)
        when = (
            datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            if ts > 0
            else ""
        )
        text = str(m.get("text") or "")
        if text.startswith("<"):
            text = re.sub(r"<[^>]+>", " ", text)
            text = re.sub(r"\s+", " ", text).strip()
        lines += [f"## {who} — {when}".rstrip(" —"), ""]
        if text:
            lines += [text, ""]
        atts = [str(a) for a in (m.get("attachments") or [])]
        if atts:
            lines += ["Вложения: " + ", ".join(f"`{a}`" for a in atts), ""]
    return "\n".join(lines).rstrip() + "\n"


async def chat_export(request: Request) -> Response | JSONResponse:
    cid = str(request.path_params.get("cid") or "")
    chat = chat_store.load_chat(cid)
    if chat is None:
        return JSONResponse({"error": "chat not found"}, status_code=404)
    name = f"chat-{cid[:8]}.md"
    return Response(
        content=_chat_to_markdown(chat),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


async def feedback(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid body"}, status_code=400)
    rating = body.get("rating")
    if rating not in ("up", "down"):
        return JSONResponse({"ok": False, "error": "rating must be 'up' or 'down'"}, status_code=400)
    record = {
        "ts": time.time(),
        "chat_id": str(body.get("chat_id") or "")[:64],
        "rating": rating,
        "message": str(body.get("message") or "")[:2000],
    }
    try:
        with FEEDBACK_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    _diag("FEEDBACK", rating)
    return JSONResponse({"ok": True})


async def diagnostics(request: Request) -> JSONResponse:
    try:
        size = DIAG_PATH.stat().st_size
        with DIAG_PATH.open("rb") as f:
            if size > 400_000:
                f.seek(-400_000, os.SEEK_END)
            data = f.read().decode("utf-8", errors="replace")
        lines = data.splitlines()
        if size > 400_000:
            lines = lines[1:]
    except OSError:
        lines = []
    return JSONResponse({"lines": lines[-300:]})


async def diagnostics_clear(request: Request) -> JSONResponse:
    try:
        DIAG_PATH.write_text("", encoding="utf-8")
    except OSError:
        pass
    _diag("CLEAR", "журнал очищен кнопкой")
    return JSONResponse({"cleared": True})


async def chat_by_id(request: Request) -> JSONResponse:
    cid = request.path_params["cid"]
    if request.method == "DELETE":
        deleted = chat_store.delete_chat(cid)
        if deleted:
            _agent_sessions.pop(cid, None)
        return JSONResponse({"deleted": deleted})
    chat = chat_store.load_chat(cid)
    if chat is None:
        return JSONResponse({"error": "chat not found"}, status_code=404)
    return JSONResponse(chat)


async def download(request: Request) -> FileResponse | JSONResponse:
    from workspace_tools import resolve_in_workspace

    name = request.path_params["name"]
    try:
        target = resolve_in_workspace(name)
    except Exception:
        return JSONResponse({"error": "invalid path"}, status_code=400)
    if target.is_symlink() or not target.resolve().is_relative_to(WORKSPACE_DIR.resolve()):
        return JSONResponse({"error": "invalid path"}, status_code=400)
    if not target.is_file():
        return JSONResponse({"error": "file not found"}, status_code=404)
    headers = {}
    if target.suffix.lower() == ".svg":
        headers["X-Content-Type-Options"] = "nosniff"
        headers["Content-Security-Policy"] = "sandbox"
    return FileResponse(target, filename=target.name, headers=headers)


async def testmap(request: Request) -> JSONResponse:
    name = "testmap_32_32.adt"
    data = await asyncio.to_thread(adt_synth.build_testmap)
    target = WORKSPACE_DIR / name
    if target.is_symlink() or (
        target.exists() and not target.resolve().is_relative_to(WORKSPACE_DIR.resolve())
    ):
        return JSONResponse({"error": "invalid target"}, status_code=400)
    target.write_bytes(data)
    _diag("TESTMAP", f"{name} ({len(data)} байт)")
    return JSONResponse({
        "file": name,
        "bytes": len(data),
        "note": "Тестовая карта создана в workspace: плоский тайл 32_32, высота 50. "
                "Прикрепи её через «+» или просто попроси агента править testmap_32_32.adt.",
    })


async def _ollama_tags() -> list[str] | None:
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")

    def fetch():
        with urllib.request.urlopen(host + "/api/tags", timeout=3) as r:
            return json.load(r)

    try:
        data = await asyncio.to_thread(fetch)
        return [m.get("name", "") for m in data.get("models", [])]
    except Exception:
        return None


def _model_present(models: list[str], name: str) -> bool:
    return any(m == name or m.startswith(name) for m in models)


GROQ_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


async def _groq_models() -> tuple[list[str], str | None]:
    """Live Groq model list (curated first) + an error marker for health."""
    key = main.groq_api_key()
    if not key:
        return list(main._GROQ_MODELS), "no_key"

    def fetch():
        req = urllib.request.Request(
            main.GROQ_BASE_URL + "/models",
            headers={"Authorization": "Bearer " + key, "User-Agent": GROQ_USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.load(r)

    try:
        data = await asyncio.to_thread(fetch)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:200]
        _diag("GROQ", f"список моделей: ошибка HTTP {exc.code}: {body}")
        if exc.code in (401, 403):
            return list(main._GROQ_MODELS), "bad_key"
        return list(main._GROQ_MODELS), f"net_{exc.code}"
    except Exception as exc:
        _diag("GROQ", f"список моделей: нет связи ({exc})")
        return list(main._GROQ_MODELS), None
    ids = [m.get("id") for m in data.get("data", []) if isinstance(m.get("id"), str)]
    if not ids:
        return list(main._GROQ_MODELS), None
    extra = [
        i for i in ids
        if i not in main._GROQ_MODELS
        and any(t in i.lower() for t in ("gpt-oss", "qwen3", "llama-3.3"))
    ]
    return [m for m in main._GROQ_MODELS if m in ids] + extra, None


async def _groq_health() -> JSONResponse:
    models, error = await _groq_models()
    body = {
        "backend": "groq",
        "model": main.MODEL,
        "models": models,
        "vision_ok": False,
    }
    if error == "no_key":
        body.update({
            "status": "no_key",
            "hint": "Groq выбран, но нет ключа. Получи бесплатный ключ на console.groq.com и вставь его в меню Ollama/Groq слева.",
        })
        return JSONResponse(body)
    if error == "bad_key":
        body.update({
            "status": "no_key",
            "hint": "Groq не принял ключ (401). Проверь или замени его в меню Ollama/Groq слева.",
        })
        return JSONResponse(body)
    if error is not None:
        body.update({
            "status": "down",
            "hint": f"Не могу связаться с Groq (ошибка {error}). Проверь интернет или лимиты (~1000 запросов в день).",
        })
        return JSONResponse(body)
    body.update({"status": "ok", "hint": ""})
    return JSONResponse(body)


async def _gemini_models() -> tuple[list[str], str | None]:
    """Live Gemini model list (curated first) + an error marker for health."""
    key = main.gemini_api_key()
    if not key:
        return list(main._GEMINI_MODELS), "no_key"

    def fetch():
        req = urllib.request.Request(
            main.GEMINI_BASE_URL + "/models",
            headers={"Authorization": "Bearer " + key, "User-Agent": GROQ_USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.load(r)

    try:
        data = await asyncio.to_thread(fetch)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:200]
        _diag("GEMINI", f"\u0441\u043f\u0438\u0441\u043e\u043a \u043c\u043e\u0434\u0435\u043b\u0435\u0439: \u043e\u0448\u0438\u0431\u043a\u0430 HTTP {exc.code}: {body}")
        if exc.code in (400, 401, 403):
            return list(main._GEMINI_MODELS), "bad_key"
        return list(main._GEMINI_MODELS), f"net_{exc.code}"
    except Exception as exc:
        _diag("GEMINI", f"\u0441\u043f\u0438\u0441\u043e\u043a \u043c\u043e\u0434\u0435\u043b\u0435\u0439: \u043d\u0435\u0442 \u0441\u0432\u044f\u0437\u0438 ({exc})")
        return list(main._GEMINI_MODELS), None
    ids = []
    for m in data.get("data", []):
        mid = m.get("id") if isinstance(m.get("id"), str) else ""
        if mid.startswith("models/"):
            mid = mid[len("models/"):]
        if mid and mid not in ids:
            ids.append(mid)
    if not ids:
        return list(main._GEMINI_MODELS), None
    banned = ("embedding", "tts", "image", "veo", "imagen", "aqa", "live", "audio", "omni", "genie", "learnlm", "gemma")
    extra = [
        i for i in ids
        if i not in main._GEMINI_MODELS
        and "gemini" in i.lower()
        and not any(t in i.lower() for t in banned)
    ]
    return [m for m in main._GEMINI_MODELS if m in ids] + extra, None


async def _cf_models() -> tuple[list[str], str | None]:
    """Live Cloudflare Workers AI model list (curated first) + an error marker for health."""
    key = main.cf_api_key()
    account = main.cf_account_id()
    if not key or not account:
        return list(main._CF_MODELS), "no_key"

    def fetch():
        url = f"{main.CLOUDFLARE_API_BASE}/{account}/ai/models/search?per_page=100"
        req = urllib.request.Request(
            url,
            headers={"Authorization": "Bearer " + key, "User-Agent": GROQ_USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    try:
        data = await asyncio.to_thread(fetch)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:200]
        _diag("CLOUDFLARE", f"список моделей: ошибка HTTP {exc.code}: {body}")
        if exc.code in (400, 401, 403, 404):
            return list(main._CF_MODELS), "bad_key"
        return list(main._CF_MODELS), f"net_{exc.code}"
    except Exception as exc:
        _diag("CLOUDFLARE", f"список моделей: нет связи ({exc})")
        return list(main._CF_MODELS), None
    if data.get("success") is False:
        errs = "; ".join(str(e.get("message", "")) for e in (data.get("errors") or [])[:3] if isinstance(e, dict))
        _diag("CLOUDFLARE", f"список моделей: API вернул ошибку: {errs[:200]}")
        return list(main._CF_MODELS), "bad_key"
    rows = data.get("result") or []
    ids = [m.get("name") for m in rows if isinstance(m, dict) and isinstance(m.get("name"), str)]
    if not ids:
        return list(main._CF_MODELS), None
    banned = ("embed", "image", "tts", "whisper", "speech", "stable", "flux", "vision", "audio", "rerank", "summarize", "translation")
    extra = [
        i for i in ids
        if i not in main._CF_MODELS
        and any(t in i.lower() for t in ("gpt-oss", "llama", "gemma", "qwen", "mistral", "deepseek"))
        and not any(t in i.lower() for t in banned)
    ]
    return [m for m in main._CF_MODELS if m in ids] + extra, None


async def _cf_health() -> JSONResponse:
    models, error = await _cf_models()
    body = {
        "backend": "cf",
        "model": main.MODEL,
        "models": models,
        "vision_ok": False,
    }
    if error == "no_key":
        body.update({
            "status": "no_key",
            "hint": "Cloudflare выбран, но нет ключа. Получи бесплатно: dash.cloudflare.com → Workers AI → Use REST API (нужны Account ID и API-токен) — вставь оба в меню слева.",
        })
        return JSONResponse(body)
    if error == "bad_key":
        body.update({
            "status": "no_key",
            "hint": "Cloudflare не принял ключ или Account ID неверный. Проверь оба значения в меню слева.",
        })
        return JSONResponse(body)
    if error is not None:
        body.update({
            "status": "down",
            "hint": f"Не могу связаться с Cloudflare (ошибка {error}). Проверь интернет; на бесплатном тарифе лимит 10 000 Neurons в день.",
        })
        return JSONResponse(body)
    body.update({"status": "ok", "hint": ""})
    return JSONResponse(body)


async def _gemini_health() -> JSONResponse:
    models, error = await _gemini_models()
    body = {
        "backend": "gemini",
        "model": main.MODEL,
        "models": models,
        "vision_ok": False,
    }
    if error == "no_key":
        body.update({
            "status": "no_key",
            "hint": "Gemini \u0432\u044b\u0431\u0440\u0430\u043d, \u043d\u043e \u043d\u0435\u0442 \u043a\u043b\u044e\u0447\u0430. \u041f\u043e\u043b\u0443\u0447\u0438 \u0431\u0435\u0441\u043f\u043b\u0430\u0442\u043d\u044b\u0439 \u043a\u043b\u044e\u0447 \u043d\u0430 aistudio.google.com/apikey \u0438 \u0432\u0441\u0442\u0430\u0432\u044c \u0435\u0433\u043e \u0432 \u043c\u0435\u043d\u044e \u0441\u043b\u0435\u0432\u0430.",
        })
        return JSONResponse(body)
    if error == "bad_key":
        body.update({
            "status": "no_key",
            "hint": "Gemini \u043d\u0435 \u043f\u0440\u0438\u043d\u044f\u043b \u043a\u043b\u044e\u0447 (401). \u041f\u0440\u043e\u0432\u0435\u0440\u044c \u0438\u043b\u0438 \u0437\u0430\u043c\u0435\u043d\u0438 \u0435\u0433\u043e \u0432 \u043c\u0435\u043d\u044e \u0441\u043b\u0435\u0432\u0430.",
        })
        return JSONResponse(body)
    if error is not None:
        body.update({
            "status": "down",
            "hint": f"\u041d\u0435 \u043c\u043e\u0433\u0443 \u0441\u0432\u044f\u0437\u0430\u0442\u044c\u0441\u044f \u0441 Gemini (\u043e\u0448\u0438\u0431\u043a\u0430 {error}). \u041f\u0440\u043e\u0432\u0435\u0440\u044c \u0438\u043d\u0442\u0435\u0440\u043d\u0435\u0442; \u0432 \u043d\u0435\u043a\u043e\u0442\u043e\u0440\u044b\u0445 \u0440\u0435\u0433\u0438\u043e\u043d\u0430\u0445 \u0441\u0435\u0440\u0432\u0438\u0441 Google \u043d\u0435\u0434\u043e\u0441\u0442\u0443\u043f\u0435\u043d.",
        })
        return JSONResponse(body)
    body.update({"status": "ok", "hint": ""})
    return JSONResponse(body)


async def backend_info(request: Request) -> JSONResponse:
    ollama_loaded: bool | None = None
    if main.BACKEND == "ollama":
        models = await _ollama_tags()
        if models is not None:
            ollama_loaded = _model_present(models, main.MODEL)
    return JSONResponse({
        "backend": main.BACKEND,
        "has_key": bool(main.groq_api_key()),
        "groq_models": list(main._GROQ_MODELS),
        "gemini_models": list(main._GEMINI_MODELS),
        "has_gemini_key": bool(main.gemini_api_key()),
        "cf_models": list(main._CF_MODELS),
        "has_cf_key": bool(main.cf_api_key()),
        "has_cf_account": bool(main.cf_account_id()),
        "model": main.MODEL,
        "ollama_model_loaded": ollama_loaded,
    })


async def set_backend(request: Request) -> JSONResponse:
    body = await request.json()
    backend = (body.get("backend") or "").strip().lower()
    if backend not in ("ollama", "groq", "gemini", "cf"):
        return JSONResponse({"error": "Неизвестный бэкенд."}, status_code=400)
    if backend == "groq":
        key = (body.get("key") or "").strip()
        if key:
            main.save_groq_key(key)
        if not main.groq_api_key():
            return JSONResponse({
                "error": "Нет ключа Groq. Получи бесплатный ключ на console.groq.com и вставь его в поле ниже."
            }, status_code=400)
    if backend == "gemini":
        key = (body.get("key") or "").strip()
        if key:
            main.save_gemini_key(key)
        if not main.gemini_api_key():
            return JSONResponse({
                "error": "\u041d\u0435\u0442 \u043a\u043b\u044e\u0447\u0430 Gemini. \u041f\u043e\u043b\u0443\u0447\u0438 \u0431\u0435\u0441\u043f\u043b\u0430\u0442\u043d\u044b\u0439 \u043a\u043b\u044e\u0447 \u043d\u0430 aistudio.google.com/apikey \u0438 \u0432\u0441\u0442\u0430\u0432\u044c \u0435\u0433\u043e \u0432 \u043f\u043e\u043b\u0435 \u043d\u0438\u0436\u0435."
            }, status_code=400)
    if backend == "cf":
        key = (body.get("key") or "").strip()
        if key:
            main.save_cf_key(key)
        account = (body.get("account") or "").strip()
        if account:
            main.save_cf_account(account)
        if not main.cf_api_key() or not main.cf_account_id():
            return JSONResponse({
                "error": "Нужны Account ID и API-токен Cloudflare (бесплатно: dash.cloudflare.com → Workers AI → Use REST API). Вставь оба в поля ниже."
            }, status_code=400)
    if main.BACKEND == backend:
        return JSONResponse({"backend": backend, "model": main.MODEL, "sessions_reset": False})
    main.apply_backend(backend)
    main.agent = main.agents.Agent(**main._agent_kwargs)
    _agent_sessions.clear()
    _diag("BACKEND", f"переключено на {backend}, модель {main.MODEL}")
    if backend == "ollama":
        task = asyncio.create_task(_note_ollama_model())
        _BG_TASKS.add(task)
        task.add_done_callback(_BG_TASKS.discard)
    return JSONResponse({"backend": backend, "model": main.MODEL, "sessions_reset": True})


_BG_TASKS: set[asyncio.Task] = set()


async def _note_ollama_model() -> None:
    models = await _ollama_tags()
    if models is None:
        _diag("BACKEND", "ollama недоступен после переключения")
    elif not _model_present(models, main.MODEL):
        _diag("BACKEND", f"модель {main.MODEL} ещё не загружена в ollama — первый запрос загрузит её (до минуты)")


async def health(request: Request) -> JSONResponse:
    if main.BACKEND == "groq":
        body = await _groq_health()
    elif main.BACKEND == "gemini":
        body = await _gemini_health()
    elif main.BACKEND == "cf":
        body = await _cf_health()
    else:
        body = None
    if body is not None:
        # Online backends hardcode vision_ok=False; vision actually runs on
        # local Ollama, so check the vision model there for the real indicator.
        try:
            payload = json.loads(body.body)
        except Exception:
            return body
        if payload.get("status") == "ok":
            tags = await _ollama_tags()
            vision = os.environ.get("NOGGIT_VISION_MODEL", "qwen2.5vl:7b")
            payload["vision_ok"] = bool(tags) and _model_present(tags, vision)
            return JSONResponse(payload)
        return body
    if main.BACKEND != "ollama":
        return JSONResponse(
            {"status": "ok", "hint": "", "backend": main.BACKEND, "model": main.MODEL, "models": [main.MODEL], "vision_ok": True}
        )
    models = await _ollama_tags()
    if models is None:
        return JSONResponse(
            {
                "status": "down",
                "hint": "Ollama не запущена - открой Ollama и подожди пару секунд.",
                "model": main.MODEL,
                "models": [],
                "backend": main.BACKEND,
                "vision_ok": False,
            }
        )
    vision = os.environ.get("NOGGIT_VISION_MODEL", "qwen2.5vl:7b")
    vision_ok = _model_present(models, vision)
    if not _model_present(models, main.MODEL):
        return JSONResponse(
            {
                "status": "no_model",
                "hint": f"Модель {main.MODEL} не скачана: ollama pull {main.MODEL}",
                "model": main.MODEL,
                "models": models,
                "backend": main.BACKEND,
                "vision_ok": vision_ok,
            }
        )
    return JSONResponse(
        {"status": "ok", "hint": "", "backend": main.BACKEND, "model": main.MODEL, "models": models, "vision_ok": vision_ok}
    )


async def set_model(request: Request) -> JSONResponse:
    body = await request.json()
    model = (body.get("model") or "").strip()
    if not model:
        return JSONResponse({"error": "Не указана модель."}, status_code=400)
    if main.BACKEND == "groq":
        if not main.groq_api_key():
            return JSONResponse({"error": "Нет ключа Groq — вставь его в меню Ollama/Groq слева (ключ бесплатный, console.groq.com)."}, status_code=400)
        main.MODEL = model
        main._agent_kwargs["model"] = model
        if main.COMPLETION is not None:
            main.COMPLETION = main.COMPLETION.model_copy(update={"model": model})
            main._agent_kwargs["completion"] = main.COMPLETION
        main.agent = main.agents.Agent(**main._agent_kwargs)
        _agent_sessions.clear()
        main.save_model(model)
        _diag("MODEL", f"выбрана Groq-модель {model}")
        return JSONResponse({"model": model, "sessions_reset": True})
    if main.BACKEND == "gemini":
        if not main.gemini_api_key():
            return JSONResponse({"error": "\u041d\u0435\u0442 \u043a\u043b\u044e\u0447\u0430 Gemini \u2014 \u0432\u0441\u0442\u0430\u0432\u044c \u0435\u0433\u043e \u0432 \u043c\u0435\u043d\u044e \u0441\u043b\u0435\u0432\u0430 (\u043a\u043b\u044e\u0447 \u0431\u0435\u0441\u043f\u043b\u0430\u0442\u043d\u044b\u0439, aistudio.google.com/apikey)."}, status_code=400)
        main.MODEL = model
        main._agent_kwargs["model"] = model
        if main.COMPLETION is not None:
            main.COMPLETION = main.COMPLETION.model_copy(update={"model": model})
            main._agent_kwargs["completion"] = main.COMPLETION
        main.agent = main.agents.Agent(**main._agent_kwargs)
        _agent_sessions.clear()
        main.save_model(model)
        _diag("MODEL", f"\u0432\u044b\u0431\u0440\u0430\u043d\u0430 Gemini-\u043c\u043e\u0434\u0435\u043b\u044c {model}")
        return JSONResponse({"model": model, "sessions_reset": True})
    if main.BACKEND == "cf":
        if not main.cf_api_key() or not main.cf_account_id():
            return JSONResponse({"error": "Нет ключа Cloudflare — вставь Account ID и API-токен в меню слева (бесплатно: dash.cloudflare.com → Workers AI)."}, status_code=400)
        main.MODEL = model
        main._agent_kwargs["model"] = model
        if main.COMPLETION is not None:
            main.COMPLETION = main.COMPLETION.model_copy(update={"model": model})
            main._agent_kwargs["completion"] = main.COMPLETION
        main.agent = main.agents.Agent(**main._agent_kwargs)
        _agent_sessions.clear()
        main.save_model(model)
        _diag("MODEL", f"выбрана Cloudflare-модель {model}")
        return JSONResponse({"model": model, "sessions_reset": True})
    if main.BACKEND != "ollama":
        main.MODEL = model
        main.save_model(model)
        return JSONResponse({"model": model, "sessions_reset": False})
    models = await _ollama_tags()
    if models is None:
        return JSONResponse({"error": "Ollama не запущена - не могу переключить модель."}, status_code=503)
    if not _model_present(models, model):
        return JSONResponse({"error": f"Модель {model} не скачана: ollama pull {model}"}, status_code=400)
    main.MODEL = model
    main._agent_kwargs["model"] = model
    if main.COMPLETION is not None:
        main.COMPLETION = main.COMPLETION.model_copy(update={"model": model})
        main._agent_kwargs["completion"] = main.COMPLETION
    main.agent = main.agents.Agent(**main._agent_kwargs)
    _agent_sessions.clear()
    main.save_model(model)
    asyncio.ensure_future(_warmup_async())
    return JSONResponse({"model": model, "sessions_reset": True})


def open_browser() -> None:
    url = "http://127.0.0.1:8000"
    import os
    import subprocess

    chrome_candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for chrome in chrome_candidates:
        if os.path.isfile(chrome):
            try:
                subprocess.Popen([chrome, "--new-window", "--start-maximized", url])
                return
            except OSError:
                break
    webbrowser.open(url)


def _warmup_model() -> None:
    """Load the selected model into memory before the first question arrives."""
    if main.BACKEND != "ollama":
        return
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    payload = json.dumps({"model": main.MODEL, "prompt": "", "keep_alive": "2h"}).encode("utf-8")
    request = urllib.request.Request(
        f"{host}/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            response.read()
        _diag("WARMUP", f"модель {main.MODEL} загружена в память за {time.monotonic() - t0:.0f} с — ответы пойдут быстрее")
    except Exception as exc:
        _diag("WARMUP", f"прогрев модели не удался ({exc}) — не критично")


async def _warmup_async() -> None:
    await asyncio.to_thread(_warmup_model)


async def quota_info(request: Request) -> JSONResponse:
    return JSONResponse(quota.status())


async def get_paths(request: Request) -> JSONResponse:
    return JSONResponse(paths_tools.load_paths())


async def set_paths_api(request: Request) -> JSONResponse:
    body = await request.json()
    current = paths_tools.load_paths()
    for key in paths_tools.PATH_KEYS:
        value = (body.get(key) or "").strip().strip('"')
        if not value:
            continue
        if not Path(value).is_dir():
            return JSONResponse({"error": f"Папка не найдена: {value}"}, status_code=400)
        current[key] = value
    paths_tools.save_paths(current)
    _diag("PATHS", "обновлены пути к папкам: " + ", ".join(f"{k}={v}" for k, v in current.items() if v))
    return JSONResponse({"status": "ok", **current})


def _start_background() -> None:
    asyncio.ensure_future(_warmup_async())
    asyncio.ensure_future(quota.refresh_loop())
    asyncio.ensure_future(knowledge_refresh.kb_scheduler())
    if time.time() - knowledge_refresh.last_refresh_time() > knowledge_refresh.DAY_SECONDS:
        asyncio.ensure_future(knowledge_refresh.refresh_once())


ALLOWED_HOSTS = {"127.0.0.1:8000", "localhost:8000"}
ALLOWED_ORIGINS = {"http://127.0.0.1:8000", "http://localhost:8000"}


class LocalGuardMiddleware(BaseHTTPMiddleware):
    """Block DNS-rebinding (foreign Host) and cross-site POSTs from web pages."""

    async def dispatch(self, request, call_next):
        host = (request.headers.get("host") or "").lower()
        if host not in ALLOWED_HOSTS:
            return JSONResponse({"error": "доступ только с localhost"}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = (request.headers.get("origin") or "").lower().rstrip("/")
            site = (request.headers.get("sec-fetch-site") or "").lower()
            if origin and origin not in ALLOWED_ORIGINS:
                return JSONResponse({"error": "кросс-доменный запрос заблокирован"}, status_code=403)
            if site == "cross-site":
                return JSONResponse({"error": "кросс-доменный запрос заблокирован"}, status_code=403)
        response = await call_next(request)
        # API answers are per-second state (chat list, quota, diagnostics):
        # a cached response makes the webview show stale data forever, e.g. an
        # empty chat list. Only the page itself sets its own no-store.
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; font-src 'self' data:",
        )
        return response


@contextlib.asynccontextmanager
async def lifespan(_app):
    _start_background()
    yield


async def _invalid_json(request: Request, _exc: Exception) -> JSONResponse:
    return JSONResponse({"error": "invalid JSON body"}, status_code=400)


app = Starlette(
    exception_handlers={json.JSONDecodeError: _invalid_json},
    middleware=[Middleware(LocalGuardMiddleware)],
    routes=[
        Route("/", index),
        Route("/favicon", favicon),
        Route("/api/upload", upload, methods=["POST"]),
        Route("/api/chat", chat, methods=["POST"]),
        Route("/api/chat/truncate", chat_truncate, methods=["POST"]),
        Route("/api/chat/steer", chat_steer, methods=["POST"]),
        Route("/api/cancel", cancel_run, methods=["POST"]),
        Route("/api/export", export_files, methods=["POST"]),
        Route("/api/workspace/clear", workspace_clear, methods=["POST"]),
        Route("/api/testmap", testmap, methods=["POST"]),
        Route("/api/health", health),
        Route("/api/tour_seen", tour_seen),
        Route("/api/tour_seen", tour_mark_seen, methods=["POST"]),
        Route("/api/quota", quota_info),
        Route("/api/backend", backend_info),
        Route("/api/backend", set_backend, methods=["POST"]),
        Route("/api/model", set_model, methods=["POST"]),
        Route("/api/paths", get_paths),
        Route("/api/paths", set_paths_api, methods=["POST"]),
        Route("/api/files", files),
        Route("/api/chats", chats_list),
        Route("/api/chats/{cid}", chat_by_id, methods=["GET", "DELETE"]),
        Route("/api/chats/{cid}/export", chat_export, methods=["GET"]),
        Route("/api/feedback", feedback, methods=["POST"]),
        Route("/api/diagnostics/clear", diagnostics_clear, methods=["POST"]),
        Route("/api/diagnostics", diagnostics),
        Route("/api/kb/search", kb_search),
        Route("/api/kb/doc", kb_doc),
        Route("/api/backups", backups_list),
        Route("/api/backups/restore", backups_restore, methods=["POST"]),
        Route("/api/preview/{name:path}", preview),
        Route("/api/download/{name:path}", download),
    ],
    lifespan=lifespan,
)


if __name__ == "__main__":
    import uvicorn

    threading.Timer(1.2, open_browser).start()
    print("Noggit Red Assistant: http://127.0.0.1:8000  (Ctrl+C to stop)")
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
