#!/usr/bin/env python3
"""Read-only T3 Code thread inspector (cross-platform)."""
import argparse
import json
import os
import sqlite3
from pathlib import Path

DEFAULT_DB = Path.home() / ".t3" / "userdata" / "statev2.sqlite"


def get_db_uri():
    custom = os.environ.get("T3_DB_PATH")
    p = Path(custom) if custom else DEFAULT_DB
    if not p.exists():
        return None
    return f"file:{p.as_posix()}?mode=ro"


def connect():
    uri = get_db_uri()
    if not uri:
        raise FileNotFoundError(f"T3 veritabanı bulunamadı: {DEFAULT_DB}")
    return sqlite3.connect(uri, uri=True)


def extract_text(payload_json, search_text):
    if search_text and search_text.strip():
        return search_text.strip()
    if payload_json:
        try:
            obj = json.loads(payload_json)
            if isinstance(obj, dict):
                for k in ("text", "content", "message"):
                    v = obj.get(k)
                    if isinstance(v, str) and v.strip():
                        return v.strip()
        except Exception:
            pass
    return ""


def list_threads(limit=15, query=None):
    con = connect()
    sql = """
        SELECT thread_id, title, default_provider, updated_at
        FROM orchestration_v2_projection_threads
        WHERE deleted_at IS NULL
          AND thread_id NOT LIKE 'thread:subagent:%'
          AND thread_id NOT LIKE 'thread:delegated-task:%'
    """
    params = []
    if query:
        sql += " AND (LOWER(title) LIKE ? OR thread_id IN (SELECT DISTINCT thread_id FROM orchestration_v2_projection_messages WHERE LOWER(search_text) LIKE ?))"
        q = f"%{query.lower()}%"
        params.extend([q, q])
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)
    rows = con.execute(sql, params).fetchall()
    con.close()
    for tid, title, prov, upd in rows:
        print(f"{tid} | {str(upd)[:16]} | {prov or '-':12s} | {title or '(başlıksız)'}")


def read_thread(tid, limit=30):
    con = connect()
    row = con.execute(
        "SELECT thread_id, title, default_provider, updated_at FROM orchestration_v2_projection_threads WHERE thread_id LIKE ? ORDER BY updated_at DESC LIMIT 1",
        (f"{tid}%",),
    ).fetchone()
    if not row:
        print(f"Thread bulunamadı: {tid}")
        con.close()
        return
    full_tid, title, prov, upd = row
    print(f"=== {title} ({full_tid}) · {prov} · {upd} ===\n")
    msgs = con.execute(
        """
        SELECT role, created_at, payload_json, search_text
        FROM orchestration_v2_projection_messages
        WHERE thread_id = ?
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (full_tid, limit),
    ).fetchall()
    con.close()
    for role, ts, pj, st in reversed(msgs):
        txt = extract_text(pj, st)
        if not txt:
            continue
        if len(txt) > 3000:
            txt = txt[:3000] + "\n...[kısaltıldı]"
        print(f"[{str(ts)[11:19]} {role.upper()}]\n{txt}\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Salt-okunur T3 Code sohbet okuyucu")
    ap.add_argument("--son", type=int, default=0, help="Son N T3 sohbetini listele")
    ap.add_argument("--ara", type=str, default="", help="Başlık veya mesaj içinde ara")
    ap.add_argument("--oku", type=str, default="", help="Thread ID (veya ilk 8 karakter) ile mesajları oku")
    ap.add_argument("--limit", type=int, default=25)
    args = ap.parse_args()
    if args.oku:
        read_thread(args.oku, args.limit)
    elif args.ara:
        list_threads(args.limit, args.ara)
    else:
        list_threads(args.son or 15)
