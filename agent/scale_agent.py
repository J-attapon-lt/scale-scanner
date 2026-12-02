#!/usr/bin/env python3
"""
scale_agent.py — อ่านค่าน้ำหนักจากหัวอ่านผ่าน Serial แล้วบันทึกเข้า PostgreSQL เมื่อผู้ใช้กดบันทึก

การทำงาน
  * เธรดอ่าน Serial: อ่านทีละบรรทัด, parse น้ำหนัก, ตรวจค่านิ่ง, ต่อใหม่อัตโนมัติถ้าสายหลุด
  * หน้าเว็บ http://127.0.0.1:8765 : แสดงน้ำหนักสด + ปุ่มบันทึก (กด Enter ได้)
  * กดบันทึก → เขียนลงคิว SQLite ในเครื่องก่อน (ไม่หายแม้ DB ล่ม) → เธรดส่งเข้า PostgreSQL
  * ใช้ reading_uuid + ON CONFLICT DO NOTHING ส่งซ้ำกี่ครั้งก็ไม่เกิดข้อมูลซ้ำ

คำสั่ง
  python scale_agent.py --config config.ini              # รัน agent
  python scale_agent.py --config config.ini --check      # ทดสอบพอร์ต + parse + ต่อ DB แล้วออก (ไม่บันทึกอะไร)
  python scale_agent.py --config config.ini --init-db    # สร้างตาราง (ต้องใช้ผู้ใช้ที่มีสิทธิ์ CREATE)

ต้องใช้ Python 3.9+ และ: pip install -r requirements.txt
"""
from __future__ import annotations

import argparse
import configparser
import json
import logging
import os
import re
import socket
import sqlite3
import sys
import threading
import time
import uuid
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path

try:
    import serial
except ImportError:  # pragma: no cover
    sys.exit("ต้องติดตั้ง pyserial ก่อน: pip install -r requirements.txt")
try:
    import psycopg
    from psycopg import sql
except ImportError:  # pragma: no cover
    sys.exit("ต้องติดตั้ง psycopg ก่อน: pip install -r requirements.txt")

log = logging.getLogger("scale_agent")
HERE = Path(__file__).resolve().parent


# ===================================================================== config
@dataclass
class Config:
    scale_code: str
    port: str
    baudrate: int
    databits: int
    parity: str
    stopbits: int
    dtr: str
    rts: str
    weight_regex: re.Pattern
    default_unit: str
    stable_regex: re.Pattern | None
    stable_count: int
    require_stable: bool
    max_age: float
    pg: dict
    table: str
    http_host: str
    http_port: int
    queue_file: Path
    log_file: Path


def load_config(path: str) -> Config:
    cp = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=None)
    if not cp.read(path, encoding="utf-8"):
        raise SystemExit(f"ไม่พบไฟล์ตั้งค่า: {path}  (คัดลอกจาก config.example.ini)")
    base = Path(path).resolve().parent

    def g(sec, key, default=""):
        return cp.get(sec, key, fallback=default).strip()

    parity = g("serial", "parity", "none").lower()
    if parity not in ("none", "even", "odd"):
        raise SystemExit("serial.parity ต้องเป็น none / even / odd")
    try:
        weight_re = re.compile(g("parse", "weight_regex"), re.I)
    except re.error as e:
        raise SystemExit(f"parse.weight_regex ไม่ถูกต้อง: {e}")
    if "weight" not in weight_re.groupindex:
        raise SystemExit("parse.weight_regex ต้องมี group ชื่อ weight เช่น (?P<weight>...)")
    stable_src = g("parse", "stable_regex")
    try:
        stable_re = re.compile(stable_src, re.I) if stable_src else None
    except re.error as e:
        raise SystemExit(f"parse.stable_regex ไม่ถูกต้อง: {e}")

    table = g("postgres", "table", "scale_readings")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?", table):
        raise SystemExit("postgres.table ต้องเป็นชื่อตาราง เช่น scale_readings หรือ myschema.scale_readings")

    pg = {
        "host": g("postgres", "host", "127.0.0.1"),
        "port": int(g("postgres", "port", "5432")),
        "dbname": g("postgres", "dbname"),
        "user": g("postgres", "user"),
        "sslmode": g("postgres", "sslmode", "prefer"),
        "connect_timeout": int(g("postgres", "connect_timeout", "5")),
        "application_name": "scale_agent",
    }
    pw = g("postgres", "password")
    if pw:
        pg["password"] = pw  # ถ้าไม่ใส่ psycopg จะใช้ PGPASSWORD / pgpass เอง

    def p(name):  # path relative กับไฟล์ config
        v = Path(name)
        return v if v.is_absolute() else base / v

    return Config(
        scale_code=g("scale", "code", "SCALE-01"),
        port=g("serial", "port"),
        baudrate=int(g("serial", "baudrate", "9600")),
        databits=int(g("serial", "databits", "8")),
        parity=parity,
        stopbits=int(g("serial", "stopbits", "1")),
        dtr=g("serial", "dtr").lower(),
        rts=g("serial", "rts").lower(),
        weight_regex=weight_re,
        default_unit=g("parse", "default_unit"),
        stable_regex=stable_re,
        stable_count=max(1, int(g("parse", "stable_count", "5"))),
        require_stable=g("save", "require_stable", "true").lower() in ("1", "true", "yes", "on"),
        max_age=float(g("save", "max_age_seconds", "3")),
        pg=pg,
        table=table,
        http_host=g("agent", "http_host", "127.0.0.1"),
        http_port=int(g("agent", "http_port", "8765")),
        queue_file=p(g("agent", "queue_file", "scale_queue.sqlite3")),
        log_file=p(g("agent", "log_file", "scale_agent.log")),
    )


# ===================================================================== parsing
@dataclass
class Reading:
    weight: Decimal | None
    unit: str | None
    raw: str
    stable_flag: bool | None  # จาก stable_regex (None = ไม่ได้ตั้ง)


def parse_line(line: str, cfg: Config) -> Reading:
    m = cfg.weight_regex.search(line)
    weight = unit = None
    if m:
        txt = re.sub(r"\s+", "", m.group("weight")).replace(",", ".")
        try:
            weight = Decimal(txt)
        except InvalidOperation:
            weight = None
        if "unit" in cfg.weight_regex.groupindex and m.group("unit"):
            unit = m.group("unit").lower()
    if weight is not None and not unit:
        unit = cfg.default_unit or None
    flag = bool(cfg.stable_regex.search(line)) if cfg.stable_regex else None
    return Reading(weight, unit, line, flag)


def split_lines(buf: bytearray) -> tuple[list[str], bytearray]:
    """ตัดบรรทัดที่ CR / LF / ETX; คืน (บรรทัดที่ครบ, เศษที่เหลือ)"""
    lines = []
    start = 0
    for i, b in enumerate(buf):
        if b in (0x0D, 0x0A, 0x03):
            chunk = bytes(buf[start:i]).replace(b"\x02", b"")
            text = chunk.decode("ascii", errors="replace").strip()
            if text:
                lines.append(text)
            start = i + 1
    rest = buf[start:]
    if len(rest) > 4096:  # ไม่มีตัวจบบรรทัดเลย — กันหน่วยความจำโต
        rest = rest[-256:]
    return lines, bytearray(rest)


# ===================================================================== state
class ScaleState:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.connected = False
        self.port_error = ""
        self.last: Reading | None = None
        self.last_at = 0.0
        self.same_count = 0

    def update(self, r: Reading):
        with self.lock:
            prev = self.last
            if prev and r.weight is not None and prev.weight == r.weight and prev.unit == r.unit:
                self.same_count += 1
            else:
                self.same_count = 1 if r.weight is not None else 0
            self.last = r
            self.last_at = time.time()

    def is_stable(self) -> bool:
        if not self.last or self.last.weight is None:
            return False
        if self.last.stable_flag is not None:
            return self.last.stable_flag
        return self.same_count >= self.cfg.stable_count

    def snapshot(self) -> dict:
        with self.lock:
            age = time.time() - self.last_at if self.last_at else None
            r = self.last
            return {
                "scale_code": self.cfg.scale_code,
                "connected": self.connected,
                "port": self.cfg.port,
                "port_error": self.port_error,
                "weight": str(r.weight) if r and r.weight is not None else None,
                "unit": r.unit if r else None,
                "raw": r.raw if r else None,
                "stable": self.is_stable(),
                "age": round(age, 1) if age is not None else None,
                "fresh": age is not None and age <= self.cfg.max_age,
            }


# ===================================================================== serial thread
def serial_worker(cfg: Config, state: ScaleState, stop: threading.Event):
    backoff = 1.0
    while not stop.is_set():
        ser = None
        try:
            ser = serial.Serial()
            ser.port = cfg.port
            ser.baudrate = cfg.baudrate
            ser.bytesize = serial.SEVENBITS if cfg.databits == 7 else serial.EIGHTBITS
            ser.parity = {"none": serial.PARITY_NONE, "even": serial.PARITY_EVEN, "odd": serial.PARITY_ODD}[cfg.parity]
            ser.stopbits = serial.STOPBITS_TWO if cfg.stopbits == 2 else serial.STOPBITS_ONE
            ser.timeout = 0.2
            if cfg.dtr in ("on", "off"):
                ser.dtr = cfg.dtr == "on"
            if cfg.rts in ("on", "off"):
                ser.rts = cfg.rts == "on"
            if sys.platform != "win32":
                ser.exclusive = True
            ser.open()
            with state.lock:
                state.connected, state.port_error = True, ""
            log.info("เปิดพอร์ต %s %d %d%s%d แล้ว", cfg.port, cfg.baudrate, cfg.databits,
                     cfg.parity[0].upper(), cfg.stopbits)
            backoff = 1.0
            buf = bytearray()
            while not stop.is_set():
                chunk = ser.read(ser.in_waiting or 1)
                if not chunk:
                    continue
                buf += chunk
                lines, buf = split_lines(buf)
                for line in lines:
                    state.update(parse_line(line, cfg))
        except (serial.SerialException, OSError) as e:
            with state.lock:
                state.connected, state.port_error = False, str(e)
            log.warning("พอร์ต %s: %s — จะลองใหม่ใน %.0f วินาที", cfg.port, e, backoff)
            stop.wait(backoff)
            backoff = min(backoff * 2, 30)
        finally:
            if ser is not None and ser.is_open:
                ser.close()
            with state.lock:
                state.connected = False


# ===================================================================== local queue
class Outbox:
    """คิว SQLite ในเครื่อง — ทุกการบันทึกลงที่นี่ก่อน แล้วค่อยส่งเข้า PostgreSQL"""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        with self._conn() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS outbox (
                reading_uuid TEXT PRIMARY KEY, payload TEXT NOT NULL, created_at TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, sent_at TEXT)""")

    def _conn(self):
        c = sqlite3.connect(self.path, timeout=10)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=FULL")
        return c

    def add(self, rec: dict):
        with self.lock, self._conn() as c:
            c.execute("INSERT INTO outbox(reading_uuid, payload, created_at) VALUES (?,?,?)",
                      (rec["reading_uuid"], json.dumps(rec, ensure_ascii=False), rec["read_at"]))

    def pending(self, limit=50) -> list[dict]:
        with self.lock, self._conn() as c:
            rows = c.execute("SELECT payload FROM outbox WHERE sent_at IS NULL ORDER BY created_at LIMIT ?",
                             (limit,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def mark_sent(self, uid: str):
        with self.lock, self._conn() as c:
            c.execute("UPDATE outbox SET sent_at=? WHERE reading_uuid=?", (now_iso(), uid))

    def mark_failed(self, uids: list[str], err: str):
        with self.lock, self._conn() as c:
            c.executemany("UPDATE outbox SET attempts=attempts+1, last_error=? WHERE reading_uuid=?",
                          [(err[:500], u) for u in uids])

    def status(self, uid: str) -> str | None:
        with self.lock, self._conn() as c:
            row = c.execute("SELECT sent_at, last_error FROM outbox WHERE reading_uuid=?", (uid,)).fetchone()
        if not row:
            return None
        return "sent" if row[0] else ("error" if row[1] else "pending")

    def counts(self) -> dict:
        with self.lock, self._conn() as c:
            p = c.execute("SELECT COUNT(*) FROM outbox WHERE sent_at IS NULL").fetchone()[0]
            e = c.execute("SELECT last_error FROM outbox WHERE sent_at IS NULL AND last_error IS NOT NULL "
                          "ORDER BY created_at DESC LIMIT 1").fetchone()
            recent = c.execute("SELECT payload, sent_at, last_error FROM outbox ORDER BY created_at DESC LIMIT 10"
                               ).fetchall()
        return {
            "pending": p,
            "last_error": e[0] if e else None,
            "recent": [dict(json.loads(r[0]), status="sent" if r[1] else ("error" if r[2] else "pending"))
                       for r in recent],
        }

    def purge_sent(self, keep_days=30):
        with self.lock, self._conn() as c:
            c.execute("DELETE FROM outbox WHERE sent_at IS NOT NULL AND sent_at < datetime('now', ?)",
                      (f"-{keep_days} days",))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ===================================================================== postgres
def insert_sql(table: str):
    parts = table.split(".")
    ident = sql.Identifier(*parts)
    return sql.SQL(
        "INSERT INTO {} (reading_uuid, scale_code, weight, unit, is_stable, raw_line, note, read_at, source_host) "
        "VALUES (%(reading_uuid)s, %(scale_code)s, %(weight)s, %(unit)s, %(is_stable)s, %(raw_line)s, %(note)s, "
        "%(read_at)s, %(source_host)s) ON CONFLICT (reading_uuid) DO NOTHING"
    ).format(ident)


def sync_worker(cfg: Config, outbox: Outbox, stop: threading.Event, wake: threading.Event,
                status: dict):
    stmt = insert_sql(cfg.table)
    conn = None
    backoff = 2.0
    last_purge = 0.0
    while not stop.is_set():
        batch = outbox.pending()
        if not batch:
            wake.wait(5)
            wake.clear()
            if time.time() - last_purge > 3600:
                outbox.purge_sent()
                last_purge = time.time()
            continue
        try:
            if conn is None or conn.closed:
                conn = psycopg.connect(**cfg.pg)
                log.info("เชื่อมต่อ PostgreSQL %s:%s/%s แล้ว", cfg.pg["host"], cfg.pg["port"], cfg.pg["dbname"])
            for rec in batch:
                with conn.transaction():
                    conn.execute(stmt, rec)
                outbox.mark_sent(rec["reading_uuid"])
                log.info("บันทึกเข้า DB: %s %s %s (%s)", rec["scale_code"], rec["weight"], rec["unit"] or "",
                         rec["reading_uuid"])
            status.update(db_ok=True, db_error="")
            backoff = 2.0
        except psycopg.Error as e:
            msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
            status.update(db_ok=False, db_error=msg)
            outbox.mark_failed([r["reading_uuid"] for r in batch], msg)
            log.warning("ส่งเข้า PostgreSQL ไม่ได้: %s — ลองใหม่ใน %.0f วินาที", msg, backoff)
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass
            conn = None
            stop.wait(backoff)
            backoff = min(backoff * 2, 60)
    if conn is not None:
        conn.close()


# ===================================================================== save logic
class SaveError(Exception):
    pass


def make_record(cfg: Config, state: ScaleState, note: str) -> dict:
    snap = state.snapshot()
    if not snap["connected"]:
        raise SaveError("ยังไม่ได้เชื่อมต่อหัวอ่าน" + (f": {snap['port_error']}" if snap["port_error"] else ""))
    if not snap["fresh"]:
        raise SaveError(f"ไม่ได้รับข้อมูลจากหัวอ่านเกิน {cfg.max_age:g} วินาที")
    if snap["weight"] is None:
        raise SaveError("อ่านค่าน้ำหนักจากบรรทัดล่าสุดไม่ได้ — ตรวจ parse.weight_regex")
    if cfg.require_stable and not snap["stable"]:
        raise SaveError("ค่ายังไม่นิ่ง")
    return {
        "reading_uuid": str(uuid.uuid4()),
        "scale_code": cfg.scale_code,
        "weight": snap["weight"],
        "unit": snap["unit"],
        "is_stable": snap["stable"],
        "raw_line": snap["raw"],
        "note": (note or "").strip()[:500] or None,
        "read_at": now_iso(),
        "source_host": socket.gethostname(),
    }


# ===================================================================== web UI
PAGE = """<!DOCTYPE html><html lang="th"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Scale Agent</title>
<style>
body{margin:0;background:#1f2327;color:#e6e6e6;font-family:"IBM Plex Sans Thai","Sarabun","Segoe UI",Tahoma,sans-serif}
.wrap{max-width:760px;margin:0 auto;padding:18px}
h1{font-size:18px;margin:0 0 12px;color:#9aa4ae;font-weight:600}
.card{background:#2a2f35;border:1px solid #3a4048;border-radius:10px;padding:16px;margin-bottom:12px}
#weight{font-family:Consolas,monospace;font-size:72px;font-weight:700;text-align:right;color:#3cff01;line-height:1.1}
#weight.unstable{color:#ffb300} #weight.stale{color:#666}
#unit{font-size:28px;color:#9aa4ae;margin-left:8px}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.badge{padding:2px 10px;border-radius:10px;font-size:13px;font-weight:600}
.ok{background:#4caf50;color:#000}.warn{background:#ffb300;color:#000}.bad{background:#ef5350;color:#fff}.mute{background:#3a4048}
#raw{font-family:Consolas,monospace;font-size:12px;color:#9aa4ae;margin-top:6px;white-space:pre;overflow:auto}
input{flex:1;min-width:200px;background:#15181b;color:#e6e6e6;border:1px solid #3a4048;border-radius:6px;padding:10px;font-size:16px;font-family:inherit}
button{background:#2e7d32;border:1px solid #43a047;color:#fff;border-radius:8px;padding:10px 26px;font-size:18px;cursor:pointer;font-family:inherit}
button:disabled{opacity:.4;cursor:not-allowed}
#msg{margin-top:10px;min-height:22px}
table{width:100%;border-collapse:collapse;font-size:14px}td,th{padding:5px 6px;border-bottom:1px solid #3a4048;text-align:left}
th{color:#9aa4ae;font-weight:600}td.num{text-align:right;font-family:Consolas,monospace}
</style></head><body><div class="wrap">
<h1>⚖ Scale Agent — <span id="code"></span></h1>
<div class="card">
  <div class="row"><span id="bConn" class="badge mute">…</span><span id="bStable" class="badge mute">…</span>
  <span id="bDb" class="badge mute">…</span><span id="bQueue" class="badge mute"></span></div>
  <div><span id="weight">—</span><span id="unit"></span></div>
  <div id="raw"></div>
</div>
<div class="card">
  <div class="row"><input id="note" placeholder="หมายเหตุ (ถ้ามี)" maxlength="500" autocomplete="off">
  <button id="save">บันทึก (Enter)</button></div>
  <div id="msg"></div>
</div>
<div class="card"><table><thead><tr><th>เวลา</th><th style="text-align:right">น้ำหนัก</th><th>หมายเหตุ</th><th>สถานะ</th></tr></thead>
<tbody id="recent"></tbody></table></div>
</div>
<script>
const $=id=>document.getElementById(id); let busy=false, canSave=false;
function badge(el,cls,txt){el.className="badge "+cls;el.textContent=txt;}
async function poll(){
  try{
    const s=await (await fetch("/api/state",{headers:{"X-Scale-Agent":"1"}})).json();
    $("code").textContent=s.scale_code;
    badge($("bConn"), s.connected?"ok":"bad", s.connected?("หัวอ่าน: "+s.port):("หัวอ่านไม่เชื่อมต่อ "+(s.port_error||"")));
    const stale=!s.fresh;
    badge($("bStable"), stale?"mute":(s.stable?"ok":"warn"), stale?"ไม่มีข้อมูล":(s.stable?"นิ่ง":"ยังไม่นิ่ง"));
    badge($("bDb"), s.db_ok===null?"mute":(s.db_ok?"ok":"bad"), s.db_ok===null?"DB: ยังไม่ได้ส่ง":(s.db_ok?"DB: ปกติ":"DB: "+s.db_error));
    badge($("bQueue"), s.queue.pending?"warn":"mute", "ค้างส่ง "+s.queue.pending);
    $("weight").textContent = s.weight ?? "—"; $("unit").textContent = s.unit||"";
    $("weight").className = stale?"stale":(s.stable?"":"unstable");
    $("raw").textContent = s.raw ? "raw: "+s.raw : "";
    canSave = s.can_save; $("save").disabled = busy || !s.can_save;
    $("recent").innerHTML="";
    for(const r of s.queue.recent){
      const tr=document.createElement("tr");
      const cls={sent:"ok",pending:"warn",error:"bad"}[r.status];
      const txt={sent:"เข้า DB แล้ว",pending:"รอส่ง",error:"ส่งไม่สำเร็จ (จะลองใหม่)"}[r.status];
      [new Date(r.read_at).toLocaleString("th-TH"), (r.weight??"")+" "+(r.unit||""), r.note||""].forEach((v,i)=>{
        const td=document.createElement("td"); td.textContent=v; if(i===1) td.className="num"; tr.appendChild(td);});
      const td=document.createElement("td"); td.innerHTML='<span class="badge '+cls+'"></span>'; td.firstChild.textContent=txt; tr.appendChild(td);
      $("recent").appendChild(tr);
    }
  }catch(e){ badge($("bConn"),"bad","ติดต่อ agent ไม่ได้"); $("save").disabled=true; }
}
async function save(){
  if(busy||!canSave) return; busy=true; $("save").disabled=true;
  try{
    const r=await fetch("/api/save",{method:"POST",headers:{"Content-Type":"application/json","X-Scale-Agent":"1"},
      body:JSON.stringify({note:$("note").value})});
    const j=await r.json();
    if(r.ok){ $("msg").innerHTML='<span class="badge ok"></span>'; $("msg").firstChild.textContent="บันทึกแล้ว "+j.weight+" "+(j.unit||""); $("note").value=""; }
    else { $("msg").innerHTML='<span class="badge bad"></span>'; $("msg").firstChild.textContent=j.error; }
  }catch(e){ $("msg").textContent="ผิดพลาด: "+e; }
  busy=false; poll();
}
$("save").onclick=save;
document.addEventListener("keydown",e=>{ if(e.key==="Enter"){ e.preventDefault(); save(); }});
setInterval(poll,500); poll();
</script></body></html>"""


def make_handler(cfg: Config, state: ScaleState, outbox: Outbox, wake: threading.Event, status: dict):
    allowed_hosts = {f"127.0.0.1:{cfg.http_port}", f"localhost:{cfg.http_port}",
                     f"{cfg.http_host}:{cfg.http_port}"}
    save_lock = threading.Lock()

    class H(BaseHTTPRequestHandler):
        server_version = "ScaleAgent"

        def log_message(self, fmt, *args):
            log.debug("http %s - %s", self.address_string(), fmt % args)

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(data)

        def _guard(self, api: bool) -> bool:
            # กัน DNS rebinding: Host ต้องเป็นของเราเท่านั้น
            if self.headers.get("Host", "") not in allowed_hosts:
                self._send(403, {"error": "host not allowed"})
                return False
            # กันเว็บอื่นยิง API (CSRF): ต้องมี header นี้ ซึ่งเบราว์เซอร์จะไม่ส่งข้ามโดเมนโดยไม่ผ่าน CORS
            if api and self.headers.get("X-Scale-Agent") != "1":
                self._send(403, {"error": "missing header"})
                return False
            return True

        def do_GET(self):
            if self.path == "/":
                if self._guard(False):
                    self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                if self._guard(True):
                    snap = state.snapshot()
                    q = outbox.counts()
                    can = (snap["connected"] and snap["fresh"] and snap["weight"] is not None
                           and (snap["stable"] or not cfg.require_stable))
                    self._send(200, {**snap, "can_save": can, "db_ok": status.get("db_ok"),
                                     "db_error": status.get("db_error", ""), "queue": q})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/api/save":
                self._send(404, {"error": "not found"})
                return
            if not self._guard(True):
                return
            if "application/json" not in self.headers.get("Content-Type", ""):
                self._send(415, {"error": "ต้องเป็น JSON"})
                return
            try:
                n = min(int(self.headers.get("Content-Length", "0")), 10_000)
                body = json.loads(self.rfile.read(n) or b"{}")
            except (ValueError, json.JSONDecodeError):
                self._send(400, {"error": "ข้อมูลไม่ถูกต้อง"})
                return
            with save_lock:  # กันกดซ้ำเร็ว ๆ จนได้ 2 รายการพร้อมกัน
                try:
                    rec = make_record(cfg, state, str(body.get("note", "")))
                except SaveError as e:
                    self._send(409, {"error": str(e)})
                    return
                outbox.add(rec)
            log.info("กดบันทึก: %s %s %s note=%r", rec["scale_code"], rec["weight"], rec["unit"] or "", rec["note"])
            wake.set()
            self._send(201, rec)

    return H


# ===================================================================== commands
def setup_logging(cfg: Config, verbose: bool):
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(sh)
    fh = RotatingFileHandler(cfg.log_file, maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    log.addHandler(fh)


def cmd_init_db(cfg: Config) -> int:
    schema = (HERE / "schema.sql").read_text(encoding="utf-8")
    if cfg.table != "scale_readings":
        print(f"หมายเหตุ: schema.sql สร้างตารางชื่อ scale_readings แต่ config ใช้ {cfg.table} — แก้ schema.sql ก่อน")
        return 1
    with psycopg.connect(**cfg.pg) as conn:
        conn.execute(schema)
    print("สร้างตาราง scale_readings แล้ว (หรือมีอยู่แล้ว)")
    return 0


def cmd_check(cfg: Config, seconds: float) -> int:
    ok = True
    print(f"[1] เปิดพอร์ต {cfg.port} {cfg.baudrate} {cfg.databits}{cfg.parity[0].upper()}{cfg.stopbits} อ่าน {seconds:g} วินาที")
    state = ScaleState(cfg)
    stop = threading.Event()
    t = threading.Thread(target=serial_worker, args=(cfg, state, stop), daemon=True)
    t.start()
    lines_seen = []
    orig = state.update

    def spy(r):
        lines_seen.append(r)
        orig(r)
    state.update = spy
    time.sleep(seconds)
    stop.set()
    t.join(3)
    if not lines_seen:
        ok = False
        print("    ✗ ไม่ได้รับข้อมูล", state.port_error or "(พอร์ตเปิดได้แต่ไม่มีบรรทัดเข้ามา)")
    else:
        parsed = [r for r in lines_seen if r.weight is not None]
        print(f"    ✓ ได้ {len(lines_seen)} บรรทัด, parse ได้ {len(parsed)}")
        for r in lines_seen[-5:]:
            print(f"      raw={r.raw!r:40} → weight={r.weight} unit={r.unit} stable_flag={r.stable_flag}")
        print(f"      สถานะนิ่งตอนจบ: {state.is_stable()}")
        if not parsed:
            ok = False
            print("    ✗ parse น้ำหนักไม่ได้เลย — ปรับ parse.weight_regex")
    print(f"[2] ต่อ PostgreSQL {cfg.pg['host']}:{cfg.pg['port']}/{cfg.pg['dbname']} user={cfg.pg['user']}")
    try:
        with psycopg.connect(**cfg.pg) as conn:
            parts = cfg.table.split(".")
            reg = conn.execute("SELECT to_regclass(%s)", (cfg.table,)).fetchone()[0]
            if reg is None:
                ok = False
                print(f"    ✗ ไม่พบตาราง {cfg.table} — รัน --init-db หรือ schema.sql ก่อน")
            else:
                print(f"    ✓ เชื่อมต่อได้, พบตาราง {'.'.join(parts)}")
                # ทดลอง INSERT จริงด้วยคำสั่งเดียวกับที่ agent ใช้ แล้ว ROLLBACK — ไม่มีข้อมูลค้างในตาราง
                test = {"reading_uuid": str(uuid.uuid4()), "scale_code": cfg.scale_code, "weight": "0",
                        "unit": cfg.default_unit or None, "is_stable": False, "raw_line": "--check",
                        "note": "--check (rollback)", "read_at": now_iso(), "source_host": socket.gethostname()}
                try:
                    conn.execute(insert_sql(cfg.table), test)
                    print("    ✓ ทดลอง INSERT ได้ (ROLLBACK แล้ว ไม่มีข้อมูลค้าง)")
                except psycopg.Error as e:
                    ok = False
                    print("    ✗ ทดลอง INSERT ไม่ได้:", str(e).strip().splitlines()[0])
                    print("      ต้องมีสิทธิ์: INSERT บนตาราง, SELECT (reading_uuid), USAGE บน sequence — ดู schema.sql")
                finally:
                    conn.rollback()
    except psycopg.Error as e:
        ok = False
        print("    ✗", str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__)
    print("ผล:", "พร้อมใช้งาน" if ok else "ยังมีปัญหา (ดูด้านบน)")
    return 0 if ok else 1


def cmd_run(cfg: Config) -> int:
    outbox = Outbox(cfg.queue_file)
    state = ScaleState(cfg)
    stop, wake = threading.Event(), threading.Event()
    status: dict = {"db_ok": None, "db_error": ""}
    threading.Thread(target=serial_worker, args=(cfg, state, stop), daemon=True, name="serial").start()
    threading.Thread(target=sync_worker, args=(cfg, outbox, stop, wake, status), daemon=True, name="sync").start()
    if outbox.counts()["pending"]:
        wake.set()
    httpd = ThreadingHTTPServer((cfg.http_host, cfg.http_port), make_handler(cfg, state, outbox, wake, status))
    log.info("Scale Agent พร้อม — เปิด http://%s:%d", "127.0.0.1" if cfg.http_host in ("0.0.0.0", "") else cfg.http_host,
             cfg.http_port)
    if cfg.http_host not in ("127.0.0.1", "localhost"):
        log.warning("http_host=%s — หน้าเว็บนี้ไม่มีระบบล็อกอิน ใครเข้าถึงพอร์ตนี้ได้ก็กดบันทึกได้", cfg.http_host)
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        log.info("กำลังหยุด…")
    finally:
        stop.set()
        wake.set()
        httpd.server_close()
        time.sleep(0.5)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Scale Agent — อ่านค่าน้ำหนักจาก Serial แล้วบันทึกเข้า PostgreSQL")
    ap.add_argument("--config", default=str(HERE / "config.ini"), help="ไฟล์ตั้งค่า (ค่าปริยาย config.ini)")
    ap.add_argument("--check", action="store_true", help="ทดสอบพอร์ต/parse/DB แล้วออก ไม่บันทึกข้อมูล")
    ap.add_argument("--check-seconds", type=float, default=5, help="เวลาอ่านพอร์ตตอน --check")
    ap.add_argument("--init-db", action="store_true", help="สร้างตารางจาก schema.sql")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cfg = load_config(a.config)
    if a.init_db:
        return cmd_init_db(cfg)
    if a.check:
        return cmd_check(cfg, a.check_seconds)
    setup_logging(cfg, a.verbose)
    return cmd_run(cfg)


if __name__ == "__main__":
    sys.exit(main())
