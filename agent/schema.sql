-- =====================================================================
-- Scale Agent — ตารางเก็บค่าน้ำหนัก (PostgreSQL 12+)
-- รันครั้งเดียวด้วยผู้ใช้ที่มีสิทธิ์สร้างตาราง เช่น:
--   psql -h <host> -U <admin_user> -d <database> -f schema.sql
-- ไฟล์นี้ใช้ IF NOT EXISTS ทั้งหมด รันซ้ำได้ ไม่ลบ/แก้ข้อมูลเดิม
-- =====================================================================

CREATE TABLE IF NOT EXISTS scale_readings (
    id            bigserial     PRIMARY KEY,
    reading_uuid  uuid          NOT NULL UNIQUE,      -- สร้างจาก agent กันบันทึกซ้ำตอนส่งใหม่ (retry)
    scale_code    text          NOT NULL,             -- รหัสเครื่องชั่ง เช่น SCALE-01
    weight        numeric(14,3),                      -- ค่าน้ำหนักที่ parse ได้ (NULL ถ้า parse ไม่ได้)
    unit          text,                               -- หน่วยที่อ่านได้จากหัวอ่าน เช่น kg, g, t
    is_stable     boolean       NOT NULL DEFAULT false,
    raw_line      text          NOT NULL,             -- ข้อความดิบจากหัวอ่าน (เก็บทุกครั้งไว้ตรวจสอบย้อนหลัง)
    note          text,                               -- หมายเหตุที่ผู้ใช้กรอกตอนบันทึก
    read_at       timestamptz   NOT NULL,             -- เวลาที่ผู้ใช้กดบันทึก (เวลาเครื่อง agent)
    source_host   text,                               -- ชื่อเครื่องที่รัน agent
    inserted_at   timestamptz   NOT NULL DEFAULT now()-- เวลาที่เข้าฐานข้อมูลจริง (อาจช้ากว่า read_at ถ้าเคยออฟไลน์)
);

CREATE INDEX IF NOT EXISTS idx_scale_readings_scale_time
    ON scale_readings (scale_code, read_at DESC);

COMMENT ON TABLE  scale_readings IS 'ค่าน้ำหนักจาก Scale Agent (บันทึกเมื่อผู้ใช้กดบันทึก)';
COMMENT ON COLUMN scale_readings.reading_uuid IS 'UUID จาก agent — ใช้ ON CONFLICT DO NOTHING กันข้อมูลซ้ำ';
COMMENT ON COLUMN scale_readings.raw_line IS 'ข้อความดิบจากหัวอ่าน ณ เวลาที่บันทึก';

-- ---------------------------------------------------------------------
-- (แนะนำ) ผู้ใช้สำหรับ agent ที่มีสิทธิ์แค่ INSERT — ไม่สามารถลบ/แก้ข้อมูลได้
-- เปลี่ยนรหัสผ่านก่อนรัน แล้วเอาเครื่องหมาย -- ออก
-- ---------------------------------------------------------------------
-- CREATE ROLE scale_agent LOGIN PASSWORD 'change-me';
-- GRANT CONNECT ON DATABASE <database> TO scale_agent;
-- GRANT USAGE ON SCHEMA public TO scale_agent;
-- GRANT INSERT ON scale_readings TO scale_agent;
-- GRANT SELECT (reading_uuid) ON scale_readings TO scale_agent;  -- จำเป็นสำหรับ ON CONFLICT (reading_uuid); อ่านได้แค่คอลัมน์ UUID
-- GRANT USAGE ON SEQUENCE scale_readings_id_seq TO scale_agent;
