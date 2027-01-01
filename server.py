#!/usr/bin/env python3
"""İki Ajan — Yerel yan yana çift kodlama ajanı arenası (0 TL, resmi CLI'ler)."""
import base64
import json
import mimetypes
import os
import queue
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

APP_DIR = os.path.dirname(os.path.abspath(__file__))
SESSIONS_DIR = os.path.join(APP_DIR, "sessions")
UPLOADS_DIR = os.path.join(APP_DIR, "uploads")
LOG_PATH = os.path.join(APP_DIR, "server.log")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
os.makedirs(SESSIONS_DIR, exist_ok=True)
os.makedirs(UPLOADS_DIR, exist_ok=True)


def log_line(msg):
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
    if sys.stdout is not None:
        try:
            sys.stdout.write(line)
            sys.stdout.flush()
        except Exception:
            pass

ALLOWED_IMAGE_EXTS = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
}
MAX_SYS_PROMPT = 4000
MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB

PYTHON_EXE = sys.executable
T3_OKU = os.path.join(APP_DIR, "t3_oku.py")
T3_DB_PATH = Path(os.environ.get("T3_DB_PATH") or (Path.home() / ".t3" / "userdata" / "statev2.sqlite"))

DEFAULT_MODELS = [
    {"id": "claude:claude-opus-5-6",   "label": "Claude Opus 5.6",    "provider": "claude", "model": "claude-opus-5-6"},
    {"id": "agy:gemini-4-neon",        "label": "Gemini 4 Neon",      "provider": "agy",    "model": "gemini-4-neon"},
    {"id": "codex:gpt-6.3-astra",      "label": "GPT-6.3 Astra",      "provider": "codex",  "model": "gpt-6.3-astra"},
    {"id": "claude:claude-sonnet-5-6", "label": "Claude Sonnet 5.6",  "provider": "claude", "model": "claude-sonnet-5-6"},
    {"id": "claude:claude-haiku-5-5",  "label": "Claude Haiku 5.5",   "provider": "claude", "model": "claude-haiku-5-5"},
]

LEGACY_MODEL_MAP = {
    "claude:claude-opus-5-5":   "claude:claude-opus-5-6",
    "claude:claude-sonnet-5-5": "claude:claude-sonnet-5-6",
    "codex:gpt-6-luna":         "codex:gpt-6.3-astra",
    "agy:gemini-4-carbon":      "agy:gemini-4-neon",
}

EFFORTS = [
    {"id": "low",    "label": "düşük"},
    {"id": "medium", "label": "orta"},
    {"id": "high",   "label": "yüksek"},
    {"id": "xhigh",  "label": "çok yüksek"},
    {"id": "max",    "label": "maks"},
]
VALID_EFFORTS = {e["id"] for e in EFFORTS}
ALL_SIDES = ("left", "right", "third")


def active_sides(sess):
    return ["left", "right", "third"] if sess.get("third_enabled") else ["left", "right"]


def default_model(side):
    """Sütun varsayılanı: listedeki ilk üç model (sol, orta, sağ)."""
    return MODELS[min(ALL_SIDES.index(side), len(MODELS) - 1)]["id"]


def load_local_config():
    cfg_path = os.path.join(APP_DIR, "config.local.json")
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


LOCAL_CFG = load_local_config()
MODELS = LOCAL_CFG.get("models") or DEFAULT_MODELS
MODEL_BY_ID = {m["id"]: m for m in MODELS}


def resolve_model_id(mid, fallback=None):
    if mid in MODEL_BY_ID:
        return mid
    mapped = LEGACY_MODEL_MAP.get(mid)
    if mapped and mapped in MODEL_BY_ID:
        return mapped
    return fallback if (fallback in MODEL_BY_ID) else MODELS[0]["id"]

DEFAULT_CWDS = [
    {"label": "iki-ajan (bu klasör)", "path": APP_DIR},
    {"label": "Ana klasör (~)",       "path": str(Path.home())},
    {"label": "Masaüstü",             "path": str(Path.home() / "Desktop")},
]
PRESET_CWDS = LOCAL_CFG.get("cwds") or DEFAULT_CWDS
CONTEXT_FILE_LABEL = LOCAL_CFG.get("context_file_label", "")
CONTEXT_FILE_PATH = LOCAL_CFG.get("context_file_path", "")
CUSTOM_STYLE_RULE = LOCAL_CFG.get(
    "style_rule",
    "türkçe, kısa, doğal ve net konuş. gereksiz dolgu ve yapay övgü yok."
)
QUICK_CHIPS = LOCAL_CFG.get("quick_chips") or [
    {"label": "iki mimari yaklaşımı kıyaslayın", "prompt": "bu projede monolith mi mikroservis mi daha mantıklı? somut artı/eksiyle tartışın."},
    {"label": "son T3 sohbetlerimi özetleyin",   "prompt": "t3_oku.py ile son 5 T3 sohbetimi okuyup 3 maddede özetleyin."},
]

ACTIVE_PROCS = {}  # run_id -> list[Popen]
ACTIVE_LOCK = threading.Lock()


def clean_cwd_path(raw):
    """Kullanıcıdan gelen klasör yolunu temizler: boşluk/tırnak at, ~ aç, mutlak yap.
    Geçerli bir klasör değilse None döner."""
    if not isinstance(raw, str):
        return None
    p = raw.strip()
    if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'":
        p = p[1:-1].strip()
    if not p or "\x00" in p:
        return None
    try:
        p = os.path.abspath(os.path.expanduser(p))
    except (ValueError, OSError):
        return None
    return p if os.path.isdir(p) else None


def find_bin(name, fallbacks=()):
    for cand in (name, name + ".exe", name + ".cmd"):
        p = shutil.which(cand)
        if p:
            return p
    for fb in fallbacks:
        if fb and os.path.exists(fb):
            return fb
    return ""


CLAUDE_BIN = find_bin("claude", [
    str(Path.home() / ".local" / "bin" / "claude.exe"),
    str(Path.home() / ".local" / "bin" / "claude"),
    os.path.expandvars(r"%APPDATA%\npm\claude.cmd"),
])
CODEX_BIN = find_bin("codex.cmd" if os.name == "nt" else "codex", [
    os.path.expandvars(r"%APPDATA%\npm\codex.cmd"),
    str(Path.home() / ".local" / "bin" / "codex.exe"),
    str(Path.home() / ".local" / "bin" / "codex"),
])
AGY_BIN = find_bin("agy", [
    os.path.expandvars(r"%LOCALAPPDATA%\agy\bin\agy.exe"),
    str(Path.home() / ".local" / "bin" / "agy"),
])

# needs_login yalnız agy açıkça "sign in" derse True olur; yavaş ya da başarısız kontrol giriş sorunu sayılmaz.
AGY_STATE = {"ts": 0.0, "checking": False, "needs_login": False}
AGY_LOCK = threading.Lock()


def clean_user_env():
    env = os.environ.copy()
    for k in list(env.keys()):
        if k.startswith(("ANTIGRAVITY_", "AGY_", "T3_", "T3CODE_", "SSH_")) or k == "GEMINI_HOME":
            env.pop(k, None)
    env["PYTHONIOENCODING"] = "utf-8"
    extra_paths = [
        str(Path.home() / ".local" / "bin"),
        os.path.expandvars(r"%LOCALAPPDATA%\agy\bin"),
        os.path.expandvars(r"%APPDATA%\npm"),
    ]
    env["PATH"] = os.pathsep.join([p for p in extra_paths if p]) + os.pathsep + env.get("PATH", "")
    return env


def _check_agy_login():
    needs_login = AGY_STATE["needs_login"]
    try:
        # "agy usage" normalde 4-8 sn sürüyor
        r = subprocess.run([AGY_BIN, "usage"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=40, env=clean_user_env(), creationflags=NO_WINDOW)
        if "sign in" in (r.stdout + r.stderr).lower():
            needs_login = True
        elif r.returncode == 0:
            needs_login = False
        else:
            log_line(f"agy kontrolü çıkış kodu {r.returncode}: {r.stderr.strip()[:200]}")
    except Exception as e:
        log_line(f"agy kontrolü yapılamadı: {type(e).__name__}")
    with AGY_LOCK:
        AGY_STATE.update(ts=time.time(), checking=False, needs_login=needs_login)


def refresh_agy_login(max_age=45):
    """Giriş kontrolünü arka planda yapar; sayfa açılışını bekletmez."""
    if not AGY_BIN:
        return
    with AGY_LOCK:
        if AGY_STATE["checking"] or time.time() - AGY_STATE["ts"] < max_age:
            return
        AGY_STATE["checking"] = True
    threading.Thread(target=_check_agy_login, daemon=True).start()


def check_providers_status():
    refresh_agy_login()

    def info(bin_path, needs_login=False):
        if not bin_path:
            return {"installed": False, "ready": False, "needs_login": False, "note": "kurulu değil"}
        return {"installed": True, "ready": not needs_login, "needs_login": needs_login,
                "note": "giriş gerekli" if needs_login else "hazır"}

    return {
        "claude": info(CLAUDE_BIN),
        "codex": info(CODEX_BIN),
        "agy": info(AGY_BIN, AGY_STATE["needs_login"]),
    }


def session_path(sid):
    safe = "".join(c for c in sid if c.isalnum() or c in "-_")
    return os.path.join(SESSIONS_DIR, f"{safe}.json")


def load_session(sid):
    p = session_path(sid)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def save_session(sess):
    sess["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(session_path(sess["id"]), "w", encoding="utf-8") as f:
        json.dump(sess, f, ensure_ascii=False, indent=2)


def list_sessions():
    rows = []
    for fn in os.listdir(SESSIONS_DIR):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(SESSIONS_DIR, fn), encoding="utf-8") as f:
                s = json.load(f)
            rows.append({
                "id": s["id"],
                "title": s.get("title") or "Yeni Sohbet",
                "left_model": s.get("left_model"),
                "right_model": s.get("right_model"),
                "third_enabled": bool(s.get("third_enabled", False)),
                "third_model": s.get("third_model"),
                "updated_at": s.get("updated_at", ""),
                "turn_count": len(s.get("turns", [])),
            })
        except Exception:
            pass
    rows.sort(key=lambda x: x["updated_at"], reverse=True)
    return rows


def list_t3_threads(limit=25):
    if not T3_DB_PATH.exists():
        return []
    try:
        con = sqlite3.connect(f"file:{T3_DB_PATH.as_posix()}?mode=ro", uri=True)
        rows = con.execute(
            """
            SELECT thread_id, title, default_provider, updated_at
            FROM orchestration_v2_projection_threads
            WHERE deleted_at IS NULL
              AND thread_id NOT LIKE 'thread:subagent:%'
              AND thread_id NOT LIKE 'thread:delegated-task:%'
            ORDER BY updated_at DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        con.close()
        return [
            {"id": r[0], "title": r[1] or "(başlıksız)", "provider": r[2] or "", "updated_at": str(r[3])[:16]}
            for r in rows
        ]
    except Exception:
        return []


def read_t3_thread_summary(tid):
    try:
        r = subprocess.run(
            [PYTHON_EXE, "-X", "utf8", T3_OKU, "--oku", tid, "--limit", "16"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, creationflags=NO_WINDOW
        )
        txt = r.stdout.strip()
        if len(txt) > 10000:
            txt = txt[-10000:]
        return txt
    except Exception:
        return ""


def build_preamble(sess, side):
    other_sides = [sd for sd in active_sides(sess) if sd != side]
    my_m = MODEL_BY_ID.get(sess.get(f"{side}_model"), {})
    other_labels = [MODEL_BY_ID.get(sess.get(f"{sd}_model"), {}).get("label", sd) for sd in other_sides]
    if len(other_labels) > 1:
        arena_line = f"şu an yerel ajan arenasında ({my_m.get('label', side)}) olarak çalışıyorsun; diğer sütunlarda {' ve '.join(other_labels)} var."
    else:
        arena_line = f"şu an yerel 'iki ajan' arenasında ({my_m.get('label', side)}) olarak çalışıyorsun; yan sütunda {other_labels[0] if other_labels else 'diğer model'} var."
    parts = [
        CUSTOM_STYLE_RULE,
        arena_line,
    ]
    if T3_DB_PATH.exists():
        parts.append(
            f"T3 Code sohbet geçmişini okuman gerekirse şu salt-okunur aracı kullanabilirsin: "
            f"`{PYTHON_EXE} -X utf8 \"{T3_OKU}\" --son 15` | `--ara \"sorgu\"` | `--oku <thread_id>`."
        )
    if sess.get("inject_context") and CONTEXT_FILE_PATH and os.path.exists(CONTEXT_FILE_PATH):
        try:
            ctx = open(CONTEXT_FILE_PATH, encoding="utf-8").read()
            if len(ctx) > 4500:
                ctx = ctx[:4500] + "\n...[devamı dosyada]"
            parts.append(f"ek bağlam dosyası ({CONTEXT_FILE_LABEL or os.path.basename(CONTEXT_FILE_PATH)}):\n" + ctx)
        except Exception:
            pass
    return "\n\n".join(parts)


def save_uploaded_image(name, data_url):
    if not isinstance(data_url, str) or "," not in data_url:
        raise ValueError("geçersiz görsel verisi")
    header, b64 = data_url.split(",", 1)
    header_l = header.lower()
    ext = ""
    if "image/png" in header_l:
        ext = "png"
    elif "image/jpeg" in header_l or "image/jpg" in header_l:
        ext = "jpg"
    elif "image/webp" in header_l:
        ext = "webp"
    elif "image/gif" in header_l:
        ext = "gif"
    else:
        cand = os.path.splitext(str(name or ""))[1].lstrip(".").lower()
        if cand in ALLOWED_IMAGE_EXTS:
            ext = "jpg" if cand == "jpeg" else cand
    if ext not in ALLOWED_IMAGE_EXTS:
        raise ValueError("desteklenen formatlar: PNG, JPG, WEBP, GIF")

    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        raise ValueError("base64 çözümlenemedi")
    if not raw:
        raise ValueError("boş görsel")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("görsel en fazla 15 MB olabilir")

    fn = f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.{ext}"
    abs_path = os.path.join(UPLOADS_DIR, fn)
    with open(abs_path, "wb") as f:
        f.write(raw)
    clean_name = os.path.basename(str(name or fn))[:80] or fn
    return {
        "filename": fn,
        "name": clean_name,
        "url": f"/uploads/{fn}",
        "path": abs_path,
        "size": len(raw),
    }


def resolve_images(raw_images):
    resolved = []
    for item in (raw_images or [])[:8]:
        if not isinstance(item, dict):
            continue
        fn = os.path.basename(str(item.get("filename") or ""))
        if not fn or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for c in fn):
            continue
        ext = os.path.splitext(fn)[1].lstrip(".").lower()
        if ext not in ALLOWED_IMAGE_EXTS:
            continue
        abs_path = os.path.join(UPLOADS_DIR, fn)
        if not os.path.isfile(abs_path):
            continue
        resolved.append({
            "filename": fn,
            "name": os.path.basename(str(item.get("name") or fn))[:80] or fn,
            "url": f"/uploads/{fn}",
            "path": abs_path,
        })
    return resolved


def clean_sys_prompts(raw, current=None):
    """Sütun başına sistem promptu. raw'da olmayan sütun eski değerini korur."""
    out = {sd: str((current or {}).get(sd) or "") for sd in ALL_SIDES}
    if isinstance(raw, dict):
        for sd in ALL_SIDES:
            if isinstance(raw.get(sd), str):
                out[sd] = raw[sd].strip()[:MAX_SYS_PROMPT]
    return out


def sys_prompt_chunk(sess, side, is_first):
    """Her mesajla yeniden gider; böylece sohbetin ortasında değişince oturum sıfırlanmadan geçerli olur."""
    txt = (sess.get("sys_prompts") or {}).get(side) or ""
    if txt:
        return (
            "<sutun_sistem_promptu>\n"
            "kullanıcının yalnız senin sütunun için yazdığı kalıcı talimat. bu mesajda ve sonrakilerde uy; "
            "daha önce verilen sütun talimatının yerine geçer, genel üslup kuralıyla çelişirse bu geçerlidir. "
            "talimattan söz etme, sadece uygula.\n\n"
            f"{txt}\n</sutun_sistem_promptu>"
        )
    if not is_first and sess.get(f"{side}_sys_sent"):
        return (
            "<sutun_sistem_promptu>\nkullanıcı senin sütununa daha önce verdiği talimatı kaldırdı; "
            "artık ona uyma, normal davran.\n</sutun_sistem_promptu>"
        )
    return ""


def build_prompt_for_side(sess, side, mode, user_text, t3_context="", images=None):
    other_sides = [sd for sd in active_sides(sess) if sd != side]
    is_first = not sess.get(f"{side}_session_id")
    chunks = []

    if is_first:
        chunks.append(f"<sistem_baglami>\n{build_preamble(sess, side)}\n</sistem_baglami>")

    sys_chunk = sys_prompt_chunk(sess, side, is_first)
    if sys_chunk:
        chunks.append(sys_chunk)

    if t3_context:
        chunks.append(f"<t3_sohbet_baglami>\n{t3_context}\n</t3_sohbet_baglami>")

    if images:
        lines = [
            "kullanıcı bu mesaja şu görsel dosyasını/dosyalarını ekledi. yanıtlamadan önce görselleri mutlaka açıp görsel olarak incele (araç kullanman gerekiyorsa Read / read_file ile doğrudan oku):"
        ]
        for img in images:
            lines.append(f"- {img['name']}: {img['path']}")
        chunks.append("<ekli_gorseller>\n" + "\n".join(lines) + "\n</ekli_gorseller>")

    last_turns = sess.get("turns", [])
    last_other_replies = []
    if last_turns:
        lt = last_turns[-1]
        for osd in other_sides:
            txt = ((lt.get(osd) or {}).get("text") or "").strip()
            if txt:
                omid = lt.get(f"{osd}_model") or sess.get(f"{osd}_model")
                olbl = MODEL_BY_ID.get(omid, {}).get("label", omid or osd)
                last_other_replies.append((osd, olbl, txt))

    if mode == "synthesis":
        picked = []
        for t in reversed(sess.get("turns", [])):
            picked.append(t)
            if t.get("mode") == "message" or len(picked) >= 4:
                break
        picked.reverse()
        type_names = {"message": "ilk yanıtlar", "cross_read": "çapraz okuma", "synthesis": "karar"}
        parts = []
        if picked and picked[0].get("mode") == "message" and (picked[0].get("user_text") or "").strip():
            parts.append(f"kullanıcının asıl sorusu:\n{picked[0]['user_text'].strip()}")
        for t in picked:
            sub = [f"[{type_names.get(t.get('mode'), t.get('mode', ''))}]"]
            for sd in ALL_SIDES:
                r = t.get(sd) or {}
                txt = (r.get("text") or "").strip()
                if r.get("skipped") or not txt:
                    continue
                if len(txt) > 12000:
                    txt = txt[:12000] + "…[kesildi]"
                lbl = MODEL_BY_ID.get(t.get(f"{sd}_model"), {}).get("label", t.get(f"{sd}_model") or sd)
                sub.append(f"{lbl}: {txt}")
            if len(sub) > 1:
                parts.append("\n\n".join(sub))
        chunks.append("<tartisma>\n" + "\n\n---\n\n".join(parts) + "\n</tartisma>")
        extra = f"\n\nkullanıcının ek yönlendirmesi: {user_text}" if user_text.strip() else ""
        chunks.append(
            "sen bu tartışmanın hakemisin; yukarıdaki yanıtları ve birbirine itirazları oku. kendi önceki yanıtını kayırma. "
            "kullanıcıya tek bir nihai karar yaz: 1) hüküm (1-2 cümle), 2) uygulanacak adımlar, "
            "3) hangi itirazı neden kabul ya da reddettin, 4) varsa kullanıcının vermesi gereken açık karar."
            f"{extra}"
        )
        return "\n\n".join(chunks)

    if mode == "cross_read":
        extra = f"\n\nkullanıcının ek yönlendirmesi: {user_text}" if user_text.strip() else ""
        if len(last_other_replies) == 1:
            _, olbl, otxt = last_other_replies[0]
            chunks.append(
                f"yan sütundaki {olbl} az önce şu yanıtı verdi:\n\n---\n{otxt}\n---\n\n"
                f"bu yanıtı oku. katıldığın noktaları, eksik ya da hatalı bulduğun yerleri ve varsa kendi itirazını doğrudan yaz (yağ çekme, gerçekten karşılaştır).{extra}"
            )
        elif len(last_other_replies) > 1:
            blocks = [f"### {olbl}\n{otxt}" for _, olbl, otxt in last_other_replies]
            chunks.append(
                "diğer sütunlardaki ajanlar az önce şu yanıtları verdi:\n\n---\n"
                + "\n\n---\n\n".join(blocks)
                + "\n---\n\n"
                f"bu yanıtları oku. katıldığın noktaları, eksik ya da hatalı bulduğun yerleri ve varsa kendi itirazını doğrudan yaz (yağ çekme, gerçekten karşılaştır).{extra}"
            )
        else:
            chunks.append(
                f"önceki yanıtları değerlendir; katıldığın noktaları, eksik ya da hatalı bulduğun yerleri doğrudan yaz.{extra}"
            )
    else:
        if last_other_replies and not is_first:
            for _, olbl, otxt in last_other_replies:
                chunks.append(
                    f"<yan_sutun_son_yanit model=\"{olbl}\">\n{otxt}\n</yan_sutun_son_yanit>"
                )
        chunks.append(user_text or "ekli görsel(ler)i incele ve yorumla.")

    return "\n\n".join(chunks)


def run_single_agent(run_id, side, model_spec, effort, prompt, cwd, full_access, resume_id, ev_q, images=None):
    provider = model_spec["provider"]
    model = model_spec["model"]
    effort = effort if effort in VALID_EFFORTS else "high"
    if not os.path.isdir(cwd):
        cwd = APP_DIR
    image_paths = [img["path"] for img in (images or []) if os.path.isfile(img.get("path", ""))]

    ev_q.put({"side": side, "type": "status", "text": f"{model_spec['label']} ({effort}) başlatılıyor..."})

    cmd = []
    use_stdin_prompt = False
    if provider == "claude":
        if not CLAUDE_BIN:
            msg = "Claude Code CLI (claude) bulunamadı."
            ev_q.put({"side": side, "type": "error", "text": msg})
            return {"text": "", "session_id": resume_id, "tools": [], "error": msg}
        cmd = [
            CLAUDE_BIN, "-p",
            "--output-format", "stream-json",
            "--verbose",
            "--model", model,
            "--effort", effort,
        ]
        if image_paths:
            cmd.extend(["--add-dir", UPLOADS_DIR])
        if full_access:
            cmd.append("--dangerously-skip-permissions")
        else:
            cmd.extend(["--permission-mode", "plan"])
        if resume_id:
            cmd.extend(["--resume", resume_id])
        use_stdin_prompt = True

    elif provider == "codex":
        if not CODEX_BIN:
            msg = "Codex CLI (codex) bulunamadı."
            ev_q.put({"side": side, "type": "error", "text": msg})
            return {"text": "", "session_id": resume_id, "tools": [], "error": msg}
        if resume_id:
            cmd = [CODEX_BIN, "exec", "resume", resume_id, "--json", "--skip-git-repo-check", "-m", model, "-c", f'model_reasoning_effort="{effort}"']
            if full_access:
                cmd.append("--dangerously-bypass-approvals-and-sandbox")
            for ip in image_paths:
                cmd.extend(["-i", ip])
            cmd.append("-")
        else:
            cmd = [CODEX_BIN, "exec", "--json", "--skip-git-repo-check", "-C", cwd, "-m", model, "-c", f'model_reasoning_effort="{effort}"']
            if full_access:
                cmd.append("--dangerously-bypass-approvals-and-sandbox")
            else:
                cmd.extend(["-s", "read-only"])
            for ip in image_paths:
                cmd.extend(["-i", ip])
            cmd.append("-")
        use_stdin_prompt = True

    elif provider == "agy":
        if not AGY_BIN:
            msg = "Antigravity CLI (agy) bulunamadı."
            ev_q.put({"side": side, "type": "error", "text": msg})
            return {"text": "", "session_id": resume_id, "tools": [], "error": msg}
        cmd = [
            AGY_BIN,
            "--model", model,
            "--effort", effort,
            "--output-format", "stream-json",
            f"-p={prompt}",
        ]
        if image_paths:
            cmd.extend(["--add-dir", UPLOADS_DIR])
        if full_access:
            cmd.append("--dangerously-skip-permissions")
        else:
            cmd.extend(["--mode", "plan"])
        if resume_id:
            cmd.extend(["--resume", resume_id])

    else:
        ev_q.put({"side": side, "type": "error", "text": f"Bilinmeyen provider: {provider}"})
        return {"text": "", "session_id": resume_id, "tools": [], "error": "unknown provider"}

    result_text = ""
    new_session_id = resume_id
    tools_log = []
    err_lines = []

    try:
        env = clean_user_env()
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.PIPE if use_stdin_prompt else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=NO_WINDOW,
        )
        if use_stdin_prompt:
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
            except Exception:
                pass
        with ACTIVE_LOCK:
            ACTIVE_PROCS.setdefault(run_id, []).append(proc)

        def drain_stderr():
            for line in proc.stderr:
                s = line.strip()
                if s:
                    err_lines.append(s)
        t_err = threading.Thread(target=drain_stderr, daemon=True)
        t_err.start()

        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                if "sign in" in line.lower():
                    err_lines.append(line)
                continue

            if provider == "claude":
                if obj.get("session_id"):
                    new_session_id = obj["session_id"]
                t = obj.get("type")
                if t == "system" and obj.get("subtype") == "thinking_tokens":
                    ev_q.put({"side": side, "type": "status", "text": f"düşünüyor ({obj.get('estimated_tokens', 0)} tok)..."})
                elif t == "assistant":
                    msg = obj.get("message") or {}
                    for blk in msg.get("content") or []:
                        bt = blk.get("type")
                        if bt == "tool_use":
                            tname = blk.get("name", "tool")
                            tinp = blk.get("input") or {}
                            summary = ""
                            for k in ("command", "file_path", "path", "pattern", "query"):
                                if k in tinp:
                                    summary = str(tinp[k])[:90]
                                    break
                            item = f"{tname}: {summary}" if summary else tname
                            tools_log.append(item)
                            ev_q.put({"side": side, "type": "tool", "text": item})
                        elif bt == "text":
                            txt = blk.get("text", "")
                            if txt:
                                result_text = txt if not result_text else (result_text + "\n\n" + txt)
                                ev_q.put({"side": side, "type": "replace", "text": result_text})
                elif t == "result":
                    if obj.get("session_id"):
                        new_session_id = obj["session_id"]
                    if obj.get("is_error"):
                        err_lines.append(str(obj.get("result", "Claude hatası")))
                    elif obj.get("result") and not result_text:
                        result_text = str(obj["result"])
                        ev_q.put({"side": side, "type": "replace", "text": result_text})

            elif provider == "codex":
                t = obj.get("type")
                if t == "thread.started" and obj.get("thread_id"):
                    new_session_id = obj["thread_id"]
                elif t == "turn.started":
                    ev_q.put({"side": side, "type": "status", "text": "düşünüyor..."})
                elif t in ("item.started", "item.completed"):
                    it = obj.get("item") or {}
                    itype = it.get("type")
                    if itype == "command_execution":
                        cmd_str = str(it.get("command", ""))[:90]
                        if t == "item.started":
                            tools_log.append(f"Bash: {cmd_str}")
                            ev_q.put({"side": side, "type": "tool", "text": f"Bash: {cmd_str}"})
                    elif itype == "file_change":
                        tools_log.append("FileChange")
                        ev_q.put({"side": side, "type": "tool", "text": "dosya düzenledi"})
                    elif itype == "reasoning" and it.get("text"):
                        ev_q.put({"side": side, "type": "status", "text": "akıl yürütüyor..."})
                    elif itype == "agent_message" and it.get("text"):
                        txt = it["text"]
                        result_text = txt if not result_text else (result_text + "\n\n" + txt)
                        ev_q.put({"side": side, "type": "replace", "text": result_text})
                elif t == "error":
                    err_lines.append(str(obj.get("message", obj)))

            elif provider == "agy":
                if obj.get("conversation_id"):
                    new_session_id = obj["conversation_id"]
                ev_name = obj.get("event")
                if ev_name == "step_update":
                    su = obj.get("step_update") or {}
                    if su.get("conversation_id"):
                        new_session_id = su["conversation_id"]
                    stype = su.get("step_type", "")
                    if stype == "agent_response":
                        td = su.get("text_delta")
                        if isinstance(td, str) and td:
                            result_text += td
                            ev_q.put({"side": side, "type": "replace", "text": result_text})
                    elif stype in ("thought", "thinking", "planner_response"):
                        ev_q.put({"side": side, "type": "status", "text": "düşünüyor..."})
                    elif stype and stype not in ("user_input", "system_message"):
                        if su.get("state") in ("ACTIVE", "RUNNING", "PENDING"):
                            tname = su.get("tool_name") or stype
                            if not tools_log or tools_log[-1] != tname:
                                tools_log.append(tname)
                                ev_q.put({"side": side, "type": "tool", "text": tname})
                elif ev_name == "result":
                    res_obj = obj.get("result") or {}
                    if res_obj.get("conversation_id"):
                        new_session_id = res_obj["conversation_id"]
                    resp_txt = res_obj.get("response")
                    if isinstance(resp_txt, str) and resp_txt.strip():
                        result_text = resp_txt.strip()
                        ev_q.put({"side": side, "type": "replace", "text": result_text})
                    if res_obj.get("status") not in (None, "SUCCESS"):
                        err_lines.append(str(res_obj.get("error") or res_obj.get("status")))

        proc.wait()
        t_err.join(timeout=2)

        if proc.returncode != 0 and not result_text:
            err_msg = "\n".join(err_lines[-6:]) or f"çıkış kodu {proc.returncode}"
            if provider == "agy" and "sign in" in err_msg.lower():
                err_msg = "Antigravity CLI (agy) giriş yapılı değil. Sol alttaki 'giriş yap' butonuna basıp bir kerelik giriş yap."
            ev_q.put({"side": side, "type": "error", "text": err_msg})
            return {"text": "", "session_id": new_session_id, "tools": tools_log, "error": err_msg}

        ev_q.put({"side": side, "type": "done", "text": result_text, "session_id": new_session_id, "tools": tools_log})
        return {"text": result_text, "session_id": new_session_id, "tools": tools_log, "error": None}

    except Exception as e:
        ev_q.put({"side": side, "type": "error", "text": str(e)})
        return {"text": result_text, "session_id": new_session_id, "tools": tools_log, "error": str(e)}


class RobustHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64

    def handle_error(self, request, client_address):
        exc_type, exc_val, _ = sys.exc_info()
        if exc_type in (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            return
        log_line(f"HTTP error from {client_address}: {exc_type.__name__ if exc_type else ''}: {exc_val}\n{traceback.format_exc()}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def _guard(self, method):
        """Host/Origin/Content-Type denetimi. False ise yanıt zaten gönderildi."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")

        def deny(code, reason, msg):
            log_line(f"reddedildi: {method} {self.path} sebep={reason} Host={host!r} Origin={origin!r}")
            self.send_json({"error": msg}, code)
            return False

        if host is None or host.strip().lower() not in hosts:
            return deny(403, "host", "izin verilmeyen host")
        if method in ("POST", "DELETE"):
            if origin is not None:
                if origin.strip().lower() not in origins:
                    return deny(403, "origin", "izin verilmeyen kaynak")
            else:
                sfs = self.headers.get("Sec-Fetch-Site")
                if sfs is not None and sfs.strip().lower() not in ("same-origin", "none"):
                    return deny(403, f"sec-fetch-site={sfs}", "izin verilmeyen kaynak")
        if method == "POST":
            ct = (self.headers.get("Content-Type") or "").strip().lower()
            if not ct.startswith("application/json"):
                return deny(415, "content-type", "yalnız application/json")
        return True

    def read_json(self):
        """JSON nesnesi döndürür; geçersizse None (çağıran 400 dönmeli)."""
        try:
            ln = int(self.headers.get("Content-Length", "0") or "0")
            if ln < 0:
                return None
            raw = self.rfile.read(ln) if ln > 0 else b"{}"
            obj = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, OSError):
            return None
        return obj if isinstance(obj, dict) else None

    def json_body(self):
        body = self.read_json()
        if body is None:
            self.send_json({"error": "geçersiz JSON"}, 400)
        return body

    def do_OPTIONS(self):
        if not self._guard("OPTIONS"):
            return
        self.send_json({"error": "method not allowed"}, 405)

    def do_PUT(self):
        if self._guard("PUT"):
            self.send_json({"error": "method not allowed"}, 405)

    do_PATCH = do_PUT

    def do_GET(self):
        if not self._guard("GET"):
            return
        path = urlparse(self.path).path

        if path == "/api/health":
            self.send_json({"ok": True, "pid": os.getpid()})
            return

        if path == "/" or path == "/index.html":
            fp = os.path.join(APP_DIR, "index.html")
            data = open(fp, "rb").read()
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            return

        if path.startswith("/uploads/"):
            fn = os.path.basename(path.split("/uploads/", 1)[1])
            if not fn or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for c in fn):
                self.send_json({"error": "invalid filename"}, 400)
                return
            fp = os.path.join(UPLOADS_DIR, fn)
            if not os.path.isfile(fp):
                self.send_json({"error": "not found"}, 404)
                return
            ext = os.path.splitext(fn)[1].lstrip(".").lower()
            ctype = ALLOWED_IMAGE_EXTS.get(ext) or mimetypes.guess_type(fp)[0] or "application/octet-stream"
            data = open(fp, "rb").read()
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/meta":
            self.send_json({
                "models": MODELS,
                "legacy_models": LEGACY_MODEL_MAP,
                "efforts": EFFORTS,
                "cwds": PRESET_CWDS,
                "context_label": CONTEXT_FILE_LABEL if (CONTEXT_FILE_PATH and os.path.exists(CONTEXT_FILE_PATH)) else "",
                "quick_chips": QUICK_CHIPS,
                "providers": check_providers_status(),
                "t3_threads": list_t3_threads(25),
                "sessions": list_sessions(),
            })
            return

        if path == "/api/upload":
            try:
                body = self.json_body()
                if body is None:
                    return
                info = save_uploaded_image(body.get("name", ""), body.get("data_url", ""))
                self.send_json({
                    "filename": info["filename"],
                    "name": info["name"],
                    "url": info["url"],
                    "size": info["size"],
                })
            except ValueError as ve:
                self.send_json({"error": str(ve)}, 400)
            except Exception as ex:
                self.send_json({"error": str(ex)}, 500)
            return

        if path == "/api/sessions":
            self.send_json({"sessions": list_sessions()})
            return

        if path.startswith("/api/sessions/"):
            sid = path.split("/api/sessions/", 1)[1]
            s = load_session(sid)
            if not s:
                self.send_json({"error": "not found"}, 404)
            else:
                self.send_json(s)
            return

        self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._guard("POST"):
            return
        path = urlparse(self.path).path

        if path == "/api/upload":
            try:
                body = self.json_body()
                if body is None:
                    return
                info = save_uploaded_image(body.get("name", ""), body.get("data_url", ""))
                self.send_json({
                    "filename": info["filename"],
                    "name": info["name"],
                    "url": info["url"],
                    "size": info["size"],
                })
            except ValueError as ve:
                self.send_json({"error": str(ve)}, 400)
            except Exception as ex:
                self.send_json({"error": str(ex)}, 500)
            return

        if path == "/api/sessions":
            body = self.json_body()
            if body is None:
                return
            sid = uuid.uuid4().hex[:12]
            sess = {
                "id": sid,
                "title": "Yeni Sohbet",
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "left_model": resolve_model_id(body.get("left_model"), MODELS[0]["id"]),
                "right_model": resolve_model_id(body.get("right_model"), default_model("right")),
                "third_enabled": bool(body.get("third_enabled", True)),
                "third_model": resolve_model_id(body.get("third_model"), default_model("third")),
                "left_effort": body.get("left_effort", "high"),
                "right_effort": body.get("right_effort", "high"),
                "third_effort": body.get("third_effort", "high"),
                "cwd": body.get("cwd", PRESET_CWDS[0]["path"]),
                "full_access": bool(body.get("full_access", True)),
                "inject_context": bool(body.get("inject_context", True)),
                "left_session_id": None,
                "right_session_id": None,
                "third_session_id": None,
                "turns": [],
            }
            save_session(sess)
            self.send_json(sess)
            return

        if path == "/api/cwd/check":
            body = self.json_body()
            if body is None:
                return
            raw = body.get("path", "")
            resolved = clean_cwd_path(raw)
            if not resolved:
                self.send_json({"ok": False, "error": "klasör bulunamadı"})
                return
            label = os.path.basename(resolved.rstrip("\\/")) or resolved
            self.send_json({"ok": True, "path": resolved, "label": label})
            return

        if path == "/api/sys-prompts":
            body = self.json_body()
            if body is None:
                return
            sess = load_session(str(body.get("session_id") or ""))
            if not sess:
                self.send_json({"error": "sohbet bulunamadı"}, 404)
                return
            sess["sys_prompts"] = clean_sys_prompts(body.get("sys_prompts"), sess.get("sys_prompts"))
            save_session(sess)
            self.send_json({"ok": True, "sys_prompts": sess["sys_prompts"]})
            return

        if path == "/api/agy-login":
            if os.name == "nt":
                subprocess.Popen(["cmd", "/c", "start", "powershell", "-NoExit", "-Command", "agy"])
            self.send_json({"ok": True})
            return

        if path == "/api/stop":
            body = self.json_body()
            if body is None:
                return
            run_id = body.get("run_id")
            killed = 0
            with ACTIVE_LOCK:
                procs = ACTIVE_PROCS.pop(run_id, []) if run_id else [p for ps in ACTIVE_PROCS.values() for p in ps]
                if not run_id:
                    ACTIVE_PROCS.clear()
            for p in procs:
                try:
                    if p.poll() is None:
                        p.terminate()
                        killed += 1
                except Exception:
                    pass
            self.send_json({"ok": True, "killed": killed})
            return

        if path == "/api/run":
            body = self.json_body()
            if body is None:
                return
            sid = body.get("session_id")
            sess = load_session(sid) if sid else None
            if not sess:
                sid = uuid.uuid4().hex[:12]
                sess = {
                    "id": sid,
                    "title": "Yeni Sohbet",
                    "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "left_model": body.get("left_model", MODELS[0]["id"]),
                    "right_model": body.get("right_model", default_model("right")),
                    "third_enabled": bool(body.get("third_enabled", False)),
                    "third_model": resolve_model_id(body.get("third_model"), default_model("third")),
                    "left_effort": body.get("left_effort", "high"),
                    "right_effort": body.get("right_effort", "high"),
                    "third_effort": body.get("third_effort", "high"),
                    "cwd": body.get("cwd", PRESET_CWDS[0]["path"]),
                    "full_access": bool(body.get("full_access", True)),
                    "inject_context": bool(body.get("inject_context", True)),
                    "left_session_id": None,
                    "right_session_id": None,
                    "third_session_id": None,
                    "turns": [],
                }

            raw_cwd = body.get("cwd")
            if raw_cwd is None or (isinstance(raw_cwd, str) and not raw_cwd.strip()):
                raw_cwd = sess["cwd"]
            resolved_cwd = clean_cwd_path(raw_cwd)
            if not resolved_cwd:
                self.send_json({"error": f"klasör bulunamadı: {raw_cwd}"}, 400)
                return

            new_left = resolve_model_id(body.get("left_model", sess["left_model"]), MODELS[0]["id"])
            new_right = resolve_model_id(body.get("right_model", sess["right_model"]), default_model("right"))
            new_third = resolve_model_id(body.get("third_model", sess.get("third_model")), default_model("third"))
            if new_left != sess["left_model"]:
                sess["left_model"] = new_left
                sess["left_session_id"] = None
            if new_right != sess["right_model"]:
                sess["right_model"] = new_right
                sess["right_session_id"] = None
            if new_third != sess.get("third_model"):
                sess["third_model"] = new_third
                sess["third_session_id"] = None

            sess["third_enabled"] = bool(body.get("third_enabled", sess.get("third_enabled", False)))
            sess["left_effort"] = body.get("left_effort", sess.get("left_effort", "high"))
            sess["right_effort"] = body.get("right_effort", sess.get("right_effort", "high"))
            sess["third_effort"] = body.get("third_effort", sess.get("third_effort", "high"))
            sess["cwd"] = resolved_cwd
            sess["full_access"] = bool(body.get("full_access", sess["full_access"]))
            sess["inject_context"] = bool(body.get("inject_context", sess.get("inject_context", True)))

            sess["sys_prompts"] = clean_sys_prompts(body.get("sys_prompts"), sess.get("sys_prompts"))

            mode = body.get("mode", "message")
            if mode not in ("message", "cross_read", "synthesis"):
                self.send_json({"error": "geçersiz mode"}, 400)
                return
            valid_judges = active_sides(sess)
            judge_side = body.get("judge_side")
            if judge_side not in valid_judges:
                judge_side = "left"
            user_text = (body.get("text") or "").strip()
            images = [] if mode == "synthesis" else resolve_images(body.get("images"))
            t3_tid = (body.get("t3_thread_id") or "").strip()
            t3_ctx = read_t3_thread_summary(t3_tid) if t3_tid else ""

            if mode == "message" and not user_text and not images:
                self.send_json({"error": "boş mesaj"}, 400)
                return

            if not sess["turns"]:
                if user_text:
                    sess["title"] = user_text[:52] + ("…" if len(user_text) > 52 else "")
                elif images:
                    sess["title"] = f"📷 {images[0]['name']}"[:52]

            sides = [judge_side] if mode == "synthesis" else active_sides(sess)
            prompts = {sd: build_prompt_for_side(sess, sd, mode, user_text, t3_ctx, images) for sd in sides}
            run_id = uuid.uuid4().hex[:10]

            try:
                self.request.settimeout(None)
            except Exception:
                pass
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()

            def emit(payload):
                msg = f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
                self.wfile.write(msg)
                self.wfile.flush()

            def emit_ping():
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()

            emit({"type": "run_started", "run_id": run_id, "session_id": sess["id"], "title": sess["title"]})

            ev_q = queue.Queue()
            results = {}

            def worker(side, prompt):
                spec = MODEL_BY_ID[resolve_model_id(sess[f"{side}_model"])]
                eff = sess.get(f"{side}_effort", "high")
                t0 = time.monotonic()
                res = run_single_agent(
                    run_id, side, spec, eff, prompt, sess["cwd"],
                    sess["full_access"], sess.get(f"{side}_session_id"), ev_q, images
                )
                res["elapsed"] = round(time.monotonic() - t0, 1)
                results[side] = res

            threads = [threading.Thread(target=worker, args=(sd, prompts[sd]), daemon=True) for sd in sides]
            for th in threads:
                th.start()

            last_ping = time.monotonic()
            try:
                while any(th.is_alive() for th in threads) or not ev_q.empty():
                    try:
                        ev = ev_q.get(timeout=0.25)
                        emit(ev)
                        last_ping = time.monotonic()
                    except queue.Empty:
                        if time.monotonic() - last_ping >= 10.0:
                            emit_ping()
                            last_ping = time.monotonic()
                        continue
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                with ACTIVE_LOCK:
                    ACTIVE_PROCS.pop(run_id, None)

            for th in threads:
                th.join(timeout=1)

            def side_result(sd):
                if mode == "synthesis" and sd != judge_side:
                    return {"text": "", "tools": [], "error": None, "skipped": True}
                r = results.get(sd, {"text": "", "session_id": sess.get(f"{sd}_session_id"), "tools": [], "error": "kesildi"})
                if r.get("session_id"):
                    sess[f"{sd}_session_id"] = r["session_id"]
                if sess["sys_prompts"].get(sd):
                    sess[f"{sd}_sys_sent"] = True
                elif not r.get("error"):
                    sess[f"{sd}_sys_sent"] = False
                out = {"text": r.get("text", ""), "tools": r.get("tools", []), "error": r.get("error")}
                if "elapsed" in r:
                    out["elapsed"] = r["elapsed"]
                return out

            left_out = side_result("left")
            right_out = side_result("right")

            turn = {
                "id": run_id,
                "ts": time.strftime("%H:%M:%S"),
                "mode": mode,
                "user_text": user_text,
                "images": [{"filename": im["filename"], "name": im["name"], "url": im["url"]} for im in images],
                "t3_thread_id": t3_tid,
                "left_model": sess["left_model"],
                "right_model": sess["right_model"],
                "left_effort": sess.get("left_effort", "high"),
                "right_effort": sess.get("right_effort", "high"),
                "third_enabled": bool(sess.get("third_enabled")),
                "left": left_out,
                "right": right_out,
            }
            if sess.get("third_enabled"):
                turn["third_model"] = sess["third_model"]
                turn["third_effort"] = sess.get("third_effort", "high")
                turn["third"] = side_result("third")
            if mode == "synthesis":
                turn["judge_side"] = judge_side
            sess["turns"].append(turn)
            save_session(sess)

            try:
                emit({"type": "turn_saved", "session": sess})
            except Exception:
                pass
            return

        self.send_json({"error": "not found"}, 404)

    def do_DELETE(self):
        if not self._guard("DELETE"):
            return
        path = urlparse(self.path).path
        if path.startswith("/api/sessions/"):
            sid = path.split("/api/sessions/", 1)[1]
            p = session_path(sid)
            if os.path.exists(p):
                os.remove(p)
            self.send_json({"ok": True})
            return
        self.send_json({"error": "not found"}, 404)


if __name__ == "__main__":
    port = int(os.environ.get("IKI_AJAN_PORT", "4747"))
    try:
        srv = RobustHTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        log_line(f"port {port} zaten kullanımda veya açılamadı: {e}")
        sys.exit(0)
    log_line(f"iki-ajan hazır -> http://127.0.0.1:{port} (pid={os.getpid()})")
    refresh_agy_login()
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        log_line("sunucu durduruldu (KeyboardInterrupt)")
    except Exception as e:
        log_line(f"sunucu kritik hata: {e}\n{traceback.format_exc()}")
        raise
