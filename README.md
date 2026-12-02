# ⚖ Scale Port Scanner

เครื่องมือตรวจหาค่า Serial (`baudRate` / `dataBits` / `parity` / `stopBits`) ของหัวอ่านเครื่องชั่ง
**อ่านอย่างเดียว — ไม่ส่งข้อมูลใด ๆ ไปที่อุปกรณ์**

มี 2 แบบ ใช้ logic การวิเคราะห์เดียวกัน

| แบบ | ไฟล์ | เหมาะกับ |
|---|---|---|
| A. หน้าเว็บ (Web Serial API) | `index.html` | ตรวจหน้างานทีละหัว ไม่ต้องติดตั้งอะไร |
| B. Python (pyserial) | `tools/scale_scanner.py` | สแกนหลายพอร์ต, ได้ชื่อ COM + Serial Number ของชิป, บันทึก JSON/CSV |

และ **[Scale Agent](agent/README.md)** (`agent/`) — อ่านค่าน้ำหนักแล้วบันทึกเข้า PostgreSQL เมื่อกดบันทึก

## A. หน้าเว็บ

เปิดจาก GitHub Pages ของ repo นี้ด้วย **Chrome / Edge บนเดสก์ท็อป**
(Firefox / Safari ไม่รองรับ Web Serial)

1. กด **เลือกพอร์ต…**
2. เลือก baud ที่จะลอง → **เริ่มสแกน**
3. ดูผลสรุป เช่น `9600 7E1` และสถานะ "ยืนยันแล้ว"

ข้อมูลจากพอร์ตประมวลผลในเบราว์เซอร์ของผู้ใช้เท่านั้น ไม่ถูกส่งไปที่ใด

## B. Python

```bash
# Windows
tools\setup_env.bat
tools\.venv\Scripts\python tools\scale_scanner.py --list
tools\.venv\Scripts\python tools\scale_scanner.py --port COM3 --dtr off --rts off

# Ubuntu
./tools/setup_env.sh          # ถ้า error: sudo apt install python3-venv
tools/.venv/bin/python tools/scale_scanner.py --all --json result.json --csv result.csv
```

Exit code: `0` = พบค่าครบทุกพอร์ต, `2` = มีพอร์ตที่หาไม่เจอ/เปิดไม่ได้

## หลักการ

เปิดแต่ละ baud แบบ 8N1 แล้วดู bit 7 ของแต่ละไบต์

- bit7 = 0 ทุกไบต์ → 8N1
- bit7 = 1 ทุกไบต์ → 7N2
- จำนวนบิต 1 เป็นคู่ทุกไบต์ → 7E1 / เป็นคี่ทุกไบต์ → 7O1

ให้คะแนนจากสัดส่วนข้อความ, ตัวจบบรรทัด, ตัวเลข, ความยาวเฟรมที่สม่ำเสมอ และหักคะแนนเมื่อเกิด Parity/Framing error
จากนั้นเปิดซ้ำด้วยค่าที่เดาได้เพื่อยืนยัน

## ข้อควรระวัง

- สแกนตอนเครื่องชั่ง **ไม่ได้ใช้งาน** — อย่าแย่งพอร์ตของโปรแกรมชั่งที่กำลังทำงาน
- หัวอ่านต้องอยู่ในโหมดส่งต่อเนื่อง (continuous) หรือกด Print ระหว่างสแกน
- ฝั่งรับแยก stopBits 1 กับ 2 ไม่ได้ — ตรวจกับคู่มือถ้าต้องส่งคำสั่งไปหาหัวอ่าน
- pyserial ตั้ง DTR/RTS = ON ตอนเปิดพอร์ต ใช้ `--dtr off --rts off` ถ้าอุปกรณ์ reset ตัวเอง
