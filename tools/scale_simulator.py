#!/usr/bin/env python3
"""
scale_simulator.py — จำลองหัวอ่านเครื่องชั่ง ส่งข้อความน้ำหนักออกทาง Serial
ใช้ทดสอบ Scale Agent / Scale Port Scanner / ระบบชั่ง โดยไม่ต้องมีหัวอ่านจริง

รูปแบบค่าปริยาย = หัวอ่านใหม่ที่สแกนได้ (9600 8N1):
    =0000004(kg)\\r\\n        ('=' + ตัวเลข 7 หลัก + '(kg)' + CR LF) ประมาณ 10 ครั้ง/วินาที

ติดตั้ง:
    pip install pyserial

ใช้บน Windows (เครื่องเดียว) — ต้องมีพอร์ตเสมือนเป็นคู่ เช่น com0com (COM10 <-> COM11):
    python scale_simulator.py --port COM10            # จำลองหัวอ่านที่ COM10
    แล้วให้ Scale Agent / Scanner เปิด COM11 ที่ 9600 8N1

ใช้บน Linux แบบไม่ต้องมีพอร์ตจริง (สร้าง pseudo-terminal ให้):
    python3 scale_simulator.py --pty                  # พิมพ์ path เช่น /dev/pts/5 ให้โปรแกรมอื่นเปิด

ต่อสาย USB-Serial 2 เส้นไขว้ (null-modem) ระหว่าง 2 เครื่องก็ได้:
    python scale_simulator.py --port COM3

คำสั่งระหว่างทำงาน (พิมพ์แล้วกด Enter):
    35.2      ตั้งน้ำหนักเป้าหมาย (ค่าจะไต่ขึ้นและแกว่งก่อนนิ่ง เหมือนวางก้อนยาง)
    b         วางก้อนยางสุ่ม (ช่วง --bale-min ถึง --bale-max)
    z         ยกออก (กลับเป็น 0)
    n 0.3     ตั้งการแกว่งของค่า (kg) ตอนยังไม่นิ่ง
    p         หยุด/ส่งต่อ (จำลองหัวอ่านหลุด)
    j         ส่งข้อความเสีย 1 ครั้ง (จำลองสัญญาณรบกวน)
    s         แสดงสถานะ
    q         ออก

หมายเหตุ: ทศนิยม — หัวอ่านจริงไม่ส่งจุดทศนิยม ใช้ --decimals ให้ตรงกับหน้าจอหัวอ่าน
    --decimals 0 : 35 kg   -> =0000035(kg)
    --decimals 1 : 35.2 kg -> =0000352(kg)
    --decimals 2 : 35.2 kg -> =0003520(kg)
ยังไม่ยืนยันว่าหัวอ่านจริงส่งน้ำหนักติดลบแบบไหน — ค่าติดลบจะถูกส่งเป็น 0 เว้นแต่ใช้ --negative
"""
from __future__ import annotations

import argparse
import os
import queue
import random
import sys
import threading
import time

FORMATS = {
    # ชื่อ: (คำอธิบาย, ฟังก์ชันสร้างข้อความจากค่าจำนวนเต็ม)
    "eq7kg": ("=0000004(kg)  หัวอ่านใหม่ 9600 8N1", lambda n: f"={n:07d}(kg)" if n >= 0 else f"=-{-n:06d}(kg)"),
    "plain": ("  35.20       ตัวเลขล้วน", None),
}


class Simulator:
    def __init__(self, a: argparse.Namespace):
        self.a = a
        self.target = a.start
        self.value = a.start
        self.noise = a.noise
        self.paused = False
        self.junk_once = False
        self.settle_until = 0.0
        self.lock = threading.Lock()
        self.sent = 0

    # ---------------------------------------------------------------- weight model
    def set_target(self, kg: float) -> None:
        with self.lock:
            self.target = max(-99999.0, min(kg, 99999.0))
            self.settle_until = time.monotonic() + self.a.settle

    def step(self) -> float:
        with self.lock:
            now = time.monotonic()
            # ไต่เข้าหาเป้าหมาย แล้วแกว่งจนครบเวลา settle จากนั้นนิ่ง
            self.value += (self.target - self.value) * 0.35
            if abs(self.target - self.value) < 0.005:
                self.value = self.target
            moving = now < self.settle_until
            shown = self.value + (random.uniform(-self.noise, self.noise) if moving and self.target != 0 else 0.0)
            return shown

    # ---------------------------------------------------------------- framing
    def frame(self, kg: float) -> bytes:
        scale = 10 ** self.a.decimals
        n = int(round(kg * scale))
        if n < 0 and not self.a.negative:
            n = 0
        if self.a.format == "plain":
            text = f"{n / scale:{8 + self.a.decimals}.{self.a.decimals}f}"
        else:
            n = max(-999999, min(n, 9999999))
            text = FORMATS[self.a.format][1](n)
        return (text + self.a.eol).encode("ascii")


def open_output(a: argparse.Namespace):
    """คืน (write, close, description)"""
    if a.pty:
        if os.name == "nt":
            sys.exit("--pty ใช้ได้บน Linux/macOS เท่านั้น — บน Windows ใช้ com0com แล้วระบุ --port")
        import pty
        import tty
        master, slave = pty.openpty()
        tty.setraw(slave)
        path = os.ttyname(slave)
        return (lambda b: os.write(master, b)), (lambda: (os.close(master), os.close(slave))), path
    try:
        import serial
    except ImportError:
        sys.exit("ต้องติดตั้ง pyserial ก่อน: pip install pyserial")
    parity = {"none": serial.PARITY_NONE, "even": serial.PARITY_EVEN, "odd": serial.PARITY_ODD}[a.parity]
    try:
        ser = serial.Serial(a.port, a.baud, bytesize=a.data_bits, parity=parity, stopbits=a.stop_bits, write_timeout=2)
    except serial.SerialException as e:
        sys.exit(f"เปิด {a.port} ไม่ได้: {e}")
    return ser.write, ser.close, f"{a.port} {a.baud} {a.data_bits}{a.parity[0].upper()}{a.stop_bits}"


def console(cmds: "queue.Queue[str]", quit_on_eof: bool) -> None:
    for line in sys.stdin:
        cmds.put(line.strip())
    if quit_on_eof:
        cmds.put("q")


def handle(sim: Simulator, cmd: str) -> bool:
    a = sim.a
    if not cmd:
        return True
    if cmd == "q":
        return False
    if cmd == "z":
        sim.set_target(0.0); print("  ยกออก → 0 kg")
    elif cmd == "b":
        kg = round(random.uniform(a.bale_min, a.bale_max), a.decimals)
        sim.set_target(kg); print(f"  วางก้อนยาง → {kg} kg")
    elif cmd == "p":
        sim.paused = not sim.paused; print("  หยุดส่ง (จำลองหัวอ่านหลุด)" if sim.paused else "  ส่งต่อ")
    elif cmd == "j":
        sim.junk_once = True; print("  จะส่งข้อความเสีย 1 ครั้ง")
    elif cmd.startswith("n"):
        try:
            sim.noise = abs(float(cmd[1:])); print(f"  แกว่ง ±{sim.noise} kg")
        except ValueError:
            print("  ใช้: n 0.3")
    elif cmd == "s":
        print(f"  เป้าหมาย {sim.target} kg · ค่าปัจจุบัน {sim.value:.3f} · ส่งแล้ว {sim.sent} ข้อความ · {'หยุด' if sim.paused else 'กำลังส่ง'}")
    else:
        try:
            sim.set_target(float(cmd)); print(f"  วางน้ำหนัก → {float(cmd)} kg")
        except ValueError:
            print("  ไม่รู้จักคำสั่ง — ใช้ ตัวเลข, b, z, n <kg>, p, j, s, q")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="จำลองหัวอ่านเครื่องชั่ง (ส่งข้อความน้ำหนักทาง Serial)")
    out = ap.add_mutually_exclusive_group(required=True)
    out.add_argument("--port", help="พอร์ตที่ใช้ส่ง เช่น COM10, /dev/ttyUSB0")
    out.add_argument("--pty", action="store_true", help="สร้าง pseudo-terminal (Linux/macOS)")
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--data-bits", type=int, choices=[7, 8], default=8)
    ap.add_argument("--parity", choices=["none", "even", "odd"], default="none")
    ap.add_argument("--stop-bits", type=int, choices=[1, 2], default=1)
    ap.add_argument("--format", choices=list(FORMATS), default="eq7kg", help="รูปแบบข้อความ (ค่าปริยาย eq7kg)")
    ap.add_argument("--decimals", type=int, choices=[0, 1, 2, 3], default=0, help="ทศนิยมที่หัวอ่านแสดง (ไม่ส่งจุด)")
    ap.add_argument("--negative", action="store_true", help="ส่งค่าติดลบ (รูปแบบ =-000004 ยังไม่ยืนยันกับหัวจริง)")
    ap.add_argument("--rate", type=float, default=10.0, help="ข้อความต่อวินาที (ค่าปริยาย 10)")
    ap.add_argument("--eol", default="\r\n", help=r"ท้ายข้อความ (ค่าปริยาย \r\n)")
    ap.add_argument("--start", type=float, default=0.0, help="น้ำหนักเริ่มต้น kg")
    ap.add_argument("--settle", type=float, default=1.5, help="วินาทีที่ค่าแกว่งก่อนนิ่ง")
    ap.add_argument("--noise", type=float, default=0.3, help="ค่าแกว่ง ± kg ตอนยังไม่นิ่ง")
    ap.add_argument("--bale-min", type=float, default=33.0)
    ap.add_argument("--bale-max", type=float, default=36.0)
    ap.add_argument("--auto", type=float, default=0.0, metavar="SEC",
                    help="วนอัตโนมัติ: วางก้อน → รอ SEC วินาที → ยกออก → รอ (ใช้ทดสอบยาว ๆ)")
    ap.add_argument("--seconds", type=float, default=0.0, help="ส่งกี่วินาทีแล้วจบ (0 = ไม่จำกัด)")
    a = ap.parse_args()
    a.eol = a.eol.encode().decode("unicode_escape")

    sim = Simulator(a)
    write, close, desc = open_output(a)
    print(f"จำลองหัวอ่าน → {desc} · รูปแบบ {FORMATS[a.format][0]} · ทศนิยม {a.decimals} · {a.rate:g} ข้อความ/วินาที")
    if a.pty:
        print(f"ให้โปรแกรมอื่นเปิด: {desc}")
    print("พิมพ์ตัวเลข = วางน้ำหนัก · b = ก้อนสุ่ม · z = ยกออก · p = หลุด · j = ข้อความเสีย · s = สถานะ · q = ออก")
    sys.stdout.flush()

    cmds: "queue.Queue[str]" = queue.Queue()
    if sys.stdin:
        # ถ้ารันแบบอัตโนมัติ (--auto / --seconds) ไม่ต้องออกเมื่อ stdin หมด
        threading.Thread(target=console, args=(cmds, not (a.auto or a.seconds)), daemon=True).start()

    interval = 1.0 / max(a.rate, 0.1)
    t_end = time.monotonic() + a.seconds if a.seconds else None
    next_auto = time.monotonic() + 1.0 if a.auto else None
    on_scale = False
    try:
        while True:
            while not cmds.empty():
                if not handle(sim, cmds.get()):
                    return 0
            now = time.monotonic()
            if next_auto and now >= next_auto:
                handle(sim, "z" if on_scale else "b")
                on_scale = not on_scale
                next_auto = now + a.auto
            kg = sim.step()
            if not sim.paused:
                data = b"=00\xff\x13" + a.eol.encode() if sim.junk_once else sim.frame(kg)
                sim.junk_once = False
                try:
                    write(data)
                except OSError as e:
                    print(f"ส่งไม่ได้: {e}"); return 1
                sim.sent += 1
            if t_end and now >= t_end:
                return 0
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0
    finally:
        print(f"\nจบ · ส่งไป {sim.sent} ข้อความ")
        close()


if __name__ == "__main__":
    sys.exit(main())
