#!/usr/bin/env python3
"""
scale_scanner.py — ตรวจหา baudRate / dataBits / parity / stopBits ของหัวอ่านเครื่องชั่ง
อ่านอย่างเดียว ไม่ส่งข้อมูลใด ๆ ไปที่อุปกรณ์ (logic การวิเคราะห์เดียวกับ scale_scanner.html)

ติดตั้ง:
    pip install pyserial        (ต้องใช้ Python 3.9 ขึ้นไป)

ตัวอย่างการใช้งาน:
    python scale_scanner.py --list                      # แสดงพอร์ตทั้งหมด + VID:PID + serial number
    python scale_scanner.py --port COM3                 # สแกนพอร์ตเดียว
    python scale_scanner.py --port /dev/ttyUSB0 --bauds 9600,2400 --duration 3
    python scale_scanner.py --all --json result.json    # สแกนทุกพอร์ต USB-Serial แล้วบันทึกผลเป็น JSON
    python scale_scanner.py --all --csv result.csv

ข้อควรระวัง:
  * ถ้าพอร์ตถูกโปรแกรมอื่นเปิดอยู่ (เช่นโปรแกรมชั่งที่กำลังใช้งาน) บน Windows จะเปิดไม่ได้และจะถูกข้าม
    บน Linux ใช้ exclusive=True ซึ่งกันได้เฉพาะโปรแกรมที่ล็อกพอร์ตเช่นกัน — ควรหยุดโปรแกรมชั่งก่อนสแกน
  * pyserial จะตั้ง DTR/RTS = ON ตอนเปิดพอร์ตตามค่าปริยาย ถ้าอุปกรณ์ reset ตัวเองเมื่อ DTR เปลี่ยน
    ให้ใช้ --dtr off --rts off
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone

try:
    import serial
    from serial.tools import list_ports
except ImportError:  # pragma: no cover
    sys.exit("ต้องติดตั้ง pyserial ก่อน: pip install pyserial")

DEFAULT_BAUDS = [9600, 2400, 4800, 19200, 1200, 38400, 57600, 115200]
PARITY_MAP = {"none": serial.PARITY_NONE, "even": serial.PARITY_EVEN, "odd": serial.PARITY_ODD}
PARITY_LETTER = {"none": "N", "even": "E", "odd": "O"}
KNOWN_VID = {
    0x0403: "FTDI", 0x1A86: "WCH (CH340/CH341)", 0x067B: "Prolific (PL2303)",
    0x10C4: "Silicon Labs (CP210x)", 0x2341: "Arduino", 0x0483: "STMicroelectronics",
}


# ---------------------------------------------------------------- analysis
def popcount(b: int) -> int:
    return bin(b).count("1")


def is_text_byte(b: int) -> bool:
    return 0x20 <= b <= 0x7E or b in (0x0D, 0x0A, 0x09, 0x02, 0x03)


@dataclass
class Result:
    baudRate: int
    bytes: int = 0
    errors: int = 0
    score: int = 0
    dataBits: int = 8
    parity: str = "none"
    stopBits: int = 1
    textRatio: float = 0.0
    frameConsistency: float = 0.0
    reason: str = ""
    sample: str = ""
    hex: str = ""
    errorNames: list = field(default_factory=list)

    @property
    def cfg(self) -> str:
        return f"{self.baudRate} {self.dataBits}{PARITY_LETTER[self.parity]}{self.stopBits}"


def analyze(raw: bytes, baud: int, error_count: int = 0) -> Result:
    res = Result(baudRate=baud, bytes=len(raw), errors=error_count)
    n = len(raw)
    if n < 8:
        res.reason = "ไม่มีข้อมูล" if n == 0 else "ข้อมูลน้อยเกินไป"
        return res

    high = sum(1 for b in raw if b & 0x80)
    data = list(raw)
    if high == 0:
        pass  # 8N1
    elif high == n:
        # bit7 เป็น 1 ทุกไบต์ = stop bit ตัวแรกของเฟรม 7 บิต
        res.dataBits, res.parity, res.stopBits = 7, "none", 2
        data = [b & 0x7F for b in raw]
    elif all(popcount(b) % 2 == 0 for b in raw):
        res.dataBits, res.parity = 7, "even"
        data = [b & 0x7F for b in raw]
    elif all(popcount(b) % 2 == 1 for b in raw):
        res.dataBits, res.parity = 7, "odd"
        data = [b & 0x7F for b in raw]
    else:
        res.reason = "bit7 ไม่สอดคล้องกับ parity ใด — น่าจะ baud ผิด หรือเป็นข้อมูล binary"

    text_ratio = sum(1 for b in data if is_text_byte(b)) / n
    digit_ratio = sum(1 for b in data if 0x30 <= b <= 0x39) / n
    has_eol = any(b in (0x0D, 0x0A, 0x03) for b in data)

    text = "".join(chr(b) for b in data)
    frame_score = 0.0
    frames = [s for s in re.split(r"\r\n|\r|\n|\x03", text) if s]
    if len(frames) >= 3:
        lens = [len(s) for s in frames[1:-1]]  # ตัดหัว-ท้ายที่อาจขาด
        if lens:
            frame_score = Counter(lens).most_common(1)[0][1] / len(lens)

    err_ratio = min(1.0, error_count / 3)
    textual = 1 if text_ratio >= 0.8 else 0  # กันข้อมูลขยะได้คะแนนโบนัส
    score = (text_ratio * 55
             + textual * ((15 if has_eol else 0) + min(digit_ratio * 3, 1) * 10 + frame_score * 20)
             - err_ratio * 40)
    res.score = max(0, min(100, round(score)))
    res.textRatio = round(text_ratio, 2)
    res.frameConsistency = round(frame_score, 2)
    res.sample = text[:160]
    res.hex = " ".join(f"{b:02X}" for b in raw[:48])
    if not res.reason:
        res.reason = ("อ่านออกเป็นข้อความ" if res.score >= 70
                      else "อ่านออกบางส่วน" if res.score >= 40 else "ข้อมูลไม่เป็นข้อความ")
    return res


# ---------------------------------------------------------------- serial I/O
def open_port(device: str, baud: int, data_bits: int, parity: str, stop_bits: int,
              dtr: str | None, rts: str | None) -> serial.Serial:
    ser = serial.Serial()
    ser.port = device
    ser.baudrate = baud
    ser.bytesize = serial.SEVENBITS if data_bits == 7 else serial.EIGHTBITS
    ser.parity = PARITY_MAP[parity]
    ser.stopbits = serial.STOPBITS_TWO if stop_bits == 2 else serial.STOPBITS_ONE
    ser.timeout = 0.1
    ser.xonxoff = False
    ser.rtscts = False
    ser.dsrdtr = False
    if dtr:
        ser.dtr = dtr == "on"  # ตั้งก่อน open เพื่อให้มีผลตั้งแต่ตอนเปิด
    if rts:
        ser.rts = rts == "on"
    if sys.platform != "win32":
        ser.exclusive = True
    ser.open()
    return ser


def read_for(device: str, duration: float, baud: int, data_bits=8, parity="none", stop_bits=1,
             dtr=None, rts=None) -> tuple[bytes, int, list]:
    errors, names = 0, []
    buf = bytearray()
    ser = open_port(device, baud, data_bits, parity, stop_bits, dtr, rts)
    try:
        ser.reset_input_buffer()  # ทิ้งข้อมูลค้างจาก baud ก่อนหน้า
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            try:
                chunk = ser.read(ser.in_waiting or 1)
                if chunk:
                    buf += chunk
            except serial.SerialException as e:
                errors += 1
                names.append(type(e).__name__)
                if errors > 20:
                    raise
    finally:
        ser.close()
    return bytes(buf), errors, names


def describe(p) -> str:
    if p.vid is None:
        return f"{p.device} — {p.description}"
    vendor = KNOWN_VID.get(p.vid, "")
    sn = f", SN={p.serial_number}" if p.serial_number else ""
    loc = f", USB location={p.location}" if p.location else ""
    return f"{p.device} — VID:PID={p.vid:04X}:{p.pid:04X}{' ' + vendor if vendor else ''}{sn}{loc} — {p.description}"


def visible(s: str) -> str:
    s = s.replace("\r", "␍").replace("\n", "␊").replace("\x02", "␂").replace("\x03", "␃")
    return "".join(c if 0x20 <= ord(c) < 0x7F or c in "␍␊␂␃" else f"<{ord(c):02x}>" for c in s)


# ---------------------------------------------------------------- scan
def scan_port(device: str, bauds: list[int], duration: float, confirm: bool,
              dtr: str | None, rts: str | None, quiet: bool = False) -> dict:
    say = (lambda *a: None) if quiet else (lambda *a: print(*a, flush=True))
    info = next((p for p in list_ports.comports() if p.device == device), None)
    out = {
        "scannedAt": datetime.now(timezone.utc).isoformat(),
        "port": device,
        "portInfo": describe(info) if info else device,
        "usb": ({"vid": f"{info.vid:04X}", "pid": f"{info.pid:04X}", "serialNumber": info.serial_number,
                 "location": info.location} if info and info.vid is not None else None),
        "durationSec": duration,
        "status": "ok",
        "best": None, "confirmed": None, "results": [],
    }
    say(f"\n=== {out['portInfo']}")
    results: list[Result] = []
    try:
        for baud in bauds:
            raw, errs, names = read_for(device, duration, baud, dtr=dtr, rts=rts)
            r = analyze(raw, baud, errs)
            r.errorNames = sorted(set(names))
            results.append(r)
            say(f"  {baud:>6} 8N1: {r.bytes:>5} ไบต์  error {r.errors:<3} คะแนน {r.score:>3}  → เดา {r.cfg}")
    except serial.SerialException as e:
        out["status"] = "error"
        out["error"] = str(e)
        say(f"  เปิด/อ่านพอร์ตไม่ได้: {e}  (ไม่มีพอร์ตนี้ ไม่มีสิทธิ์ หรือมีโปรแกรมอื่นใช้อยู่)")
        out["results"] = [asdict(r) for r in results]
        return out

    results.sort(key=lambda r: r.score, reverse=True)
    best = results[0] if results else None
    out["results"] = [asdict(r) | {"cfg": r.cfg} for r in results]
    if best:
        out["best"] = asdict(best) | {"cfg": best.cfg}

    if best and best.score >= 40 and confirm:
        try:
            raw, errs, names = read_for(device, duration, best.baudRate, best.dataBits, best.parity,
                                        best.stopBits, dtr, rts)
            tr = sum(1 for b in raw if is_text_byte(b)) / max(1, len(raw))
            ok = len(raw) >= 8 and errs == 0 and tr >= 0.9
            out["confirmed"] = {"cfg": best.cfg, "bytes": len(raw), "errors": errs,
                                "textRatio": round(tr, 2), "ok": ok,
                                "sample": raw[:160].decode("ascii", "replace")}
        except serial.SerialException as e:
            out["confirmed"] = {"cfg": best.cfg, "ok": False, "error": str(e)}

    # สรุป
    if not best or best.score < 40:
        out["verdict"] = "not_found"
        say("  ผล: ไม่พบค่าที่อ่านออกได้ชัดเจน — ตรวจสาย TX/RX/GND, ตั้งหัวอ่านเป็นโหมด continuous หรือกด Print ระหว่างสแกน")
    else:
        c = out["confirmed"]
        out["verdict"] = "confirmed" if (c and c.get("ok")) else "probable"
        say(f"  ผล: {best.cfg}   (baudRate={best.baudRate}, dataBits={best.dataBits}, "
            f"parity={best.parity}, stopBits={best.stopBits})  คะแนน {best.score}"
            f"  [{'ยืนยันแล้ว' if out['verdict'] == 'confirmed' else 'ยังไม่ยืนยัน'}]")
        say(f"  ตัวอย่าง: {visible(best.sample)[:100]}")
        if best.stopBits == 1:
            say("  หมายเหตุ: ฝั่งรับแยก stopBits 1/2 ไม่ได้ — มีผลเฉพาะตอนส่งคำสั่งไปหาหัวอ่าน")
    return out


def write_csv(path: str, reports: list[dict]) -> None:
    cols = ["scannedAt", "port", "portInfo", "status", "verdict", "cfg", "baudRate", "dataBits", "parity",
            "stopBits", "score", "sample"]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig ให้ Excel เปิดภาษาไทยได้
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for rep in reports:
            b = rep.get("best") or {}
            w.writerow({
                "scannedAt": rep["scannedAt"], "port": rep["port"], "portInfo": rep["portInfo"],
                "status": rep["status"], "verdict": rep.get("verdict", ""), "cfg": b.get("cfg", ""),
                "baudRate": b.get("baudRate", ""), "dataBits": b.get("dataBits", ""),
                "parity": b.get("parity", ""), "stopBits": b.get("stopBits", ""),
                "score": b.get("score", ""), "sample": visible(b.get("sample", ""))[:100],
            })


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ตรวจค่า Serial ของหัวอ่านเครื่องชั่ง (อ่านอย่างเดียว)")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--list", action="store_true", help="แสดงรายการพอร์ต")
    g.add_argument("--port", action="append", help="พอร์ตที่จะสแกน (ใส่ซ้ำได้หลายครั้ง) เช่น COM3, /dev/ttyUSB0")
    g.add_argument("--all", action="store_true", help="สแกนทุกพอร์ตที่เป็น USB-Serial")
    ap.add_argument("--bauds", default=",".join(map(str, DEFAULT_BAUDS)), help="baud ที่จะลอง คั่นด้วย ,")
    ap.add_argument("--duration", type=float, default=2.0, help="วินาทีที่อ่านต่อ baud (ค่าปริยาย 2)")
    ap.add_argument("--no-confirm", action="store_true", help="ไม่ต้องเปิดซ้ำเพื่อยืนยันผล")
    ap.add_argument("--dtr", choices=["on", "off"], help="ตั้ง DTR ตอนเปิดพอร์ต (ค่าปริยาย pyserial = on)")
    ap.add_argument("--rts", choices=["on", "off"], help="ตั้ง RTS ตอนเปิดพอร์ต (ค่าปริยาย pyserial = on)")
    ap.add_argument("--json", help="บันทึกผลเป็นไฟล์ JSON")
    ap.add_argument("--csv", help="บันทึกสรุปเป็นไฟล์ CSV")
    ap.add_argument("--quiet", action="store_true", help="ไม่พิมพ์ระหว่างสแกน")
    a = ap.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # ภาษาไทยบน Windows console

    ports = sorted(list_ports.comports(), key=lambda p: p.device)
    if a.list:
        if not ports:
            print("ไม่พบพอร์ต Serial")
        for p in ports:
            print(describe(p))
        return 0

    try:
        bauds = [int(x) for x in a.bauds.split(",") if x.strip()]
    except ValueError:
        ap.error("--bauds ต้องเป็นตัวเลขคั่นด้วย ,")
    devices = a.port if a.port else [p.device for p in ports if p.vid is not None]
    if not devices:
        print("ไม่พบพอร์ต USB-Serial ที่จะสแกน (ใช้ --list เพื่อดูพอร์ตทั้งหมด หรือระบุ --port)")
        return 1

    reports = [scan_port(d, bauds, a.duration, not a.no_confirm, a.dtr, a.rts, a.quiet) for d in devices]

    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(reports if len(reports) > 1 else reports[0], f, ensure_ascii=False, indent=2)
        print(f"\nบันทึก JSON: {a.json}")
    if a.csv:
        write_csv(a.csv, reports)
        print(f"บันทึก CSV: {a.csv}")
    return 0 if all(r.get("verdict") in ("confirmed", "probable") for r in reports) else 2


if __name__ == "__main__":
    sys.exit(main())
