# ⚖ Scale Agent — ส่งค่าน้ำหนักเข้า PostgreSQL

อ่านค่าน้ำหนักจากหัวอ่านผ่าน Serial แสดงบนหน้าเว็บในเครื่อง แล้ว **บันทึกเข้า PostgreSQL เมื่อผู้ใช้กดบันทึก**

```
[หัวอ่าน] --RS232/USB--> [scale_agent.py] --(คิว SQLite ในเครื่อง)--> [PostgreSQL]
                               │
                               └── http://127.0.0.1:8765  (น้ำหนักสด + ปุ่มบันทึก / Enter)
```

- **ข้อมูลไม่หาย** — กดบันทึกแล้วเขียนลงคิว SQLite ในเครื่องก่อน ถ้า DB/เน็ตล่ม จะส่งให้เองเมื่อกลับมา
- **ไม่ซ้ำ** — ทุกรายการมี `reading_uuid` ส่งซ้ำกี่ครั้งก็มีแถวเดียว (`ON CONFLICT DO NOTHING`)
- **ไม่บันทึกค่าผิด** — ปฏิเสธถ้าหัวอ่านไม่เชื่อมต่อ, ไม่มีข้อมูลใหม่เกิน `max_age_seconds`, parse ไม่ได้ หรือค่ายังไม่นิ่ง (`require_stable`)
- **เก็บ raw line ทุกครั้ง** — ถ้า regex parse ผิด ยังย้อนดูข้อความจริงจากหัวอ่านได้
- **สายหลุด** — ต่อพอร์ตใหม่อัตโนมัติ

## ติดตั้ง

### 1. สร้างตาราง (ครั้งเดียว — ผู้ดูแลฐานข้อมูล)

```bash
psql -h <host> -U <admin_user> -d <database> -f schema.sql
```

`schema.sql` ใช้ `IF NOT EXISTS` ทั้งหมด รันซ้ำได้ ไม่แตะข้อมูลเดิม
ท้ายไฟล์มีคำสั่ง (comment ไว้) สร้างผู้ใช้ `scale_agent` ที่มีสิทธิ์น้อยที่สุด:

| สิทธิ์ | เหตุผล |
|---|---|
| `INSERT` บน `scale_readings` | บันทึกค่า |
| `SELECT (reading_uuid)` | จำเป็นสำหรับ `ON CONFLICT (reading_uuid)` — อ่านได้แค่คอลัมน์ UUID |
| `USAGE` บน `scale_readings_id_seq` | ให้ `id` รันเลขได้ |

ผู้ใช้นี้ **ลบ/แก้/อ่านค่าน้ำหนักไม่ได้**

### 2. ติดตั้งบนเครื่องที่ต่อหัวอ่าน

```bat
:: Windows
setup_env.bat
copy config.example.ini config.ini
notepad config.ini
```

```bash
# Ubuntu
./setup_env.sh
cp config.example.ini config.ini
nano config.ini
sudo usermod -aG dialout $USER     # ถ้าเปิดพอร์ตแล้ว Permission denied (logout/login ใหม่)
```

แก้ใน `config.ini`:

- `[serial]` — ใส่ค่าที่ได้จาก **Scale Port Scanner**
- `[parse] weight_regex` — ปรับให้ตรงกับรูปแบบข้อมูลจริงของหัวอ่าน (ดูข้อความดิบได้จาก Scanner หรือ `--check`)
- `[postgres]` — host / dbname / user; **รหัสผ่านให้ใช้ตัวแปร `PGPASSWORD` หรือไฟล์ pgpass** แทนการใส่ในไฟล์

### 3. ตรวจก่อนใช้งานจริง

```bash
python scale_agent.py --check
```

อ่านพอร์ต 5 วินาที แสดงผลการ parse 5 บรรทัดล่าสุด แล้วต่อ PostgreSQL และ **ทดลอง INSERT จริงแล้ว ROLLBACK** (ไม่มีข้อมูลค้างในตาราง)
ต้องขึ้น `ผล: พร้อมใช้งาน` ก่อนใช้งานจริง

### 4. รัน

```bash
python scale_agent.py            # ใช้ config.ini ในโฟลเดอร์เดียวกัน
```

เปิด **http://127.0.0.1:8765** → ใส่หมายเหตุ (ถ้ามี) → กด **บันทึก** หรือ **Enter**

## รันเป็น service

**Ubuntu (systemd)** — แก้ path/user ใน `scale-agent.service` แล้ว:

```bash
sudo cp scale-agent.service /etc/systemd/system/
echo 'PGPASSWORD=xxxx' | sudo tee /etc/scale-agent.env >/dev/null && sudo chmod 600 /etc/scale-agent.env
sudo systemctl daemon-reload && sudo systemctl enable --now scale-agent
journalctl -u scale-agent -f
```

**Windows** — ใช้ Task Scheduler: Trigger = At log on, Action =
`<โฟลเดอร์>\.venv\Scripts\pythonw.exe scale_agent.py`, Start in = โฟลเดอร์ agent

## ตาราง `scale_readings`

| คอลัมน์ | ความหมาย |
|---|---|
| `reading_uuid` | UUID จาก agent (กันซ้ำ) |
| `scale_code` | รหัสเครื่องชั่งจาก `[scale] code` |
| `weight`, `unit` | ค่าที่ parse ได้ |
| `is_stable` | ค่านิ่งตอนกดบันทึกหรือไม่ |
| `raw_line` | ข้อความดิบจากหัวอ่าน |
| `note` | หมายเหตุที่ผู้ใช้กรอก |
| `read_at` | เวลาที่กดบันทึก |
| `inserted_at` | เวลาที่เข้า DB จริง (ต่างจาก `read_at` ถ้าเคยออฟไลน์) |
| `source_host` | ชื่อเครื่องที่รัน agent |

## ความปลอดภัย

- หน้าเว็บเปิดที่ `127.0.0.1` เท่านั้นโดยปริยาย และ **ไม่มีระบบล็อกอิน** — ถ้าเปลี่ยน `http_host` เป็น `0.0.0.0` ใครเข้าถึงพอร์ตได้ก็กดบันทึกได้
- API ตรวจ `Host` header (กัน DNS rebinding) และต้องมี header `X-Scale-Agent` (กันเว็บอื่นยิงข้ามโดเมน)
- agent **ไม่ส่งข้อมูลใด ๆ ไปที่หัวอ่าน** อ่านอย่างเดียว
- อย่าเปิด agent พร้อมโปรแกรมชั่งตัวอื่นบนพอร์ตเดียวกัน

## ไฟล์ที่ agent สร้าง

| ไฟล์ | เนื้อหา |
|---|---|
| `scale_queue.sqlite3` | คิวในเครื่อง — **อย่าลบขณะยังมีรายการค้างส่ง** (รายการที่ส่งแล้วลบเองหลัง 30 วัน) |
| `scale_agent.log` | log (หมุนไฟล์ทุก 2 MB เก็บ 5 ไฟล์) |
