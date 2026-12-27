from __future__ import annotations

import base64
import contextlib
import hashlib
import html
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import qrcode
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, Table, TableStyle

# .env faylini avtomatik o'qish (python-dotenv o'rnatilgan bo'lsa)
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

# -------------------- LOGGING & CONFIG --------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("sayabon_ai")

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
UPLOAD_DIR = DATA_DIR / "uploads"
PDF_DIR = DATA_DIR / "policies_pdf"
STATIC_DIR = BASE_DIR / "static"
DB_PATH = DATA_DIR / "sayabon_demo.db"

for directory in (DATA_DIR, UPLOAD_DIR, PDF_DIR, STATIC_DIR):
    directory.mkdir(parents=True, exist_ok=True)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
GEMINI_FALLBACK_MODELS = os.getenv("GEMINI_FALLBACK_MODELS", "").strip()
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")

ALLOWED_ORIGINS_RAW = os.getenv("ALLOWED_ORIGINS", "*").strip()
ALLOWED_ORIGINS = (
    ["*"]
    if ALLOWED_ORIGINS_RAW == "*"
    else [x.strip() for x in ALLOWED_ORIGINS_RAW.split(",") if x.strip()]
)

MAX_UPLOAD_BYTES = 8 * 1024 * 1024  # 8 MB
ALLOWED_UPLOAD_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
ALLOWED_MIME_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "application/pdf",
}
EXT_TO_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
}

AUTO_PAYOUT_GLOBAL_LIMIT = int(os.getenv("AUTO_PAYOUT_GLOBAL_LIMIT", "15000000"))  # UZS
MAX_AUTO_CLAIMS_PER_30D = int(os.getenv("MAX_AUTO_CLAIMS_PER_30D", "3"))

UZ_TZ = timezone(timedelta(hours=5))

# -------------------- DEMO KATALOG (BARCHA OMMALASHGAN SUG'URTALAR) --------------------
DEMO_INSURERS: List[Dict[str, Any]] = [
    {
        "id": "uzbekinvest_demo",
        "name": "Uzbekinvest (Demo)",
        "rating": 4.8,
        "payout_speed_min": 3,
        "price_factor": 1.00,
        "badge": "Tezkor to'lov",
    },
    {
        "id": "gross_demo",
        "name": "Gross Insurance (Demo)",
        "rating": 4.7,
        "payout_speed_min": 4,
        "price_factor": 0.96,
        "badge": "Ommabop",
    },
    {
        "id": "apex_demo",
        "name": "Apex Insurance (Demo)",
        "rating": 4.8,
        "payout_speed_min": 3,
        "price_factor": 1.04,
        "badge": "Keng qoplama",
    },
    {
        "id": "kafolat_demo",
        "name": "Kafolat (Demo)",
        "rating": 4.6,
        "payout_speed_min": 5,
        "price_factor": 0.93,
        "badge": "Eng arzon",
    },
    {
        "id": "alfa_demo",
        "name": "Alfa Invest (Demo)",
        "rating": 4.6,
        "payout_speed_min": 4,
        "price_factor": 1.02,
        "badge": "24/7 ko'mak",
    },
    {
        "id": "euroasia_demo",
        "name": "Euroasia Insurance (Demo)",
        "rating": 4.7,
        "payout_speed_min": 4,
        "price_factor": 1.06,
        "badge": "Premium servis",
    },
]

INSURANCE_CATALOG: List[Dict[str, Any]] = [
    {
        "code": "osago",
        "name": "OSAGO (Majburiy avtosug'urta)",
        "short_name": "OSAGO",
        "category": "Avto",
        "description": "YTH natijasida uchinchi shaxslarga yetkazilgan mol-mulk va sog'liq zararini qoplaydi.",
        "required_docs": ["Tex-pasport rasmi", "Haydovchi pasporti / ID"],
        "base_price_uzs": 56000,
        "default_coverage_uzs": 40000000,
        "auto_payout_limit_uzs": 8000000,
        "validity_days": 365,
        "covered_risks": [
            "Uchinchi shaxs avtomobiliga zarar",
            "Yo'l-transport hodisasida jabrlanuvchi sog'lig'iga zarar",
            "Yevroprotokol bo'yicha tezkor hal qilish",
        ],
        "match_keywords": ["osago", "yth", "avto", "mashina", "bamper", "avariya", "uril", "urish", "to'qnash", "fara"],
        "param_hints": ["region (toshkent|viloyat)", "engine_hp", "unlimited_drivers (bool)"],
        "is_demo_tariff": True,
    },
    {
        "code": "kasko",
        "name": "KASKO (Ixtiyoriy avtosug'urta)",
        "short_name": "KASKO",
        "category": "Avto",
        "description": "O'z avtomobilingizni YTH, o'g'irlik, yong'in, do'l va vandallikdan to'liq himoya qiladi.",
        "required_docs": ["Tex-pasport rasmi", "Avtomobilning 4 tomonlama rasmi"],
        "base_price_uzs": 1800000,
        "default_coverage_uzs": 150000000,
        "auto_payout_limit_uzs": 15000000,
        "validity_days": 365,
        "covered_risks": [
            "Kuzov, oyna, fara va bamper shikastlanishi",
            "Avtomobil o'g'irlanishi va yong'in",
            "Tabiiy ofatlar (do'l, daraxt qulashi, sel)",
        ],
        "match_keywords": ["kasko", "mashina", "avto", "kuzov", "oyna", "eshik", "krilo", "tirnal", "do'l", "yong'in", "o'g'ir"],
        "param_hints": ["vehicle_value_uzs", "tariff_level (lite|standart|full)"],
        "is_demo_tariff": True,
    },
    {
        "code": "travel",
        "name": "Sayohat sug'urtasi (Turizm / Shengen)",
        "short_name": "Sayohat",
        "category": "Sayohat",
        "description": "Xorijga yoki ichki safarlarda kutilmagan davolanish, reys kechikishi va bagaj yo'qolishini qoplaydi.",
        "required_docs": ["Xorijga chiqish pasporti", "Safar sanasi va davlati"],
        "base_price_uzs": 65000,
        "default_coverage_uzs": 390000000,
        "auto_payout_limit_uzs": 10000000,
        "validity_days": 14,
        "covered_risks": [
            "Shoshilinch tibbiy yordam va dori-darmon",
            "Bagaj yo'qolishi yoki kechikishi",
            "Reys bekor bo'lishi / kechikishi",
        ],
        "match_keywords": ["sayohat", "turizm", "shengen", "bagaj", "reys", "samolyot", "xorij", "kasal", "viza"],
        "param_hints": ["days", "zone (cis|world|schengen)", "travelers"],
        "is_demo_tariff": True,
    },
    {
        "code": "accident",
        "name": "Baxtsiz hodisalardan sug'urta (NS)",
        "short_name": "Baxtsiz hodisa",
        "category": "Shaxsiy",
        "description": "Jarohat, sinish, kuyish yoki favqulodda holatlarda tezkor pul kompensatsiyasi beradi.",
        "required_docs": ["Pasport / ID karta"],
        "base_price_uzs": 95000,
        "default_coverage_uzs": 30000000,
        "auto_payout_limit_uzs": 7000000,
        "validity_days": 365,
        "covered_risks": [
            "Suyak sinishi, lat yeyish va kuyishlar",
            "Sport yoki ish paytidagi jarohatlar",
            "Shoshilinch tibbiy yordam kompensatsiyasi",
        ],
        "match_keywords": ["jarohat", "sinish", "sindi", "yiqil", "kuyish", "baxtsiz", "shifoxona", "sport", "travma"],
        "param_hints": ["coverage_uzs", "include_sport (bool)", "persons"],
        "is_demo_tariff": True,
    },
    {
        "code": "property",
        "name": "Uy-joy va mol-mulk sug'urtasi",
        "short_name": "Uy-joy",
        "category": "Mulk",
        "description": "Kvartira yoki hovlingizni suv toshishi, yong'in, o'g'irlik va qo'shniga zarardan himoyalaydi.",
        "required_docs": ["Pasport / ID karta", "Uy manzili yoki kadastr raqami"],
        "base_price_uzs": 240000,
        "default_coverage_uzs": 100000000,
        "auto_payout_limit_uzs": 12000000,
        "validity_days": 365,
        "covered_risks": [
            "Quvur yorilishi va suv toshishi",
            "Yong'in va gaz portlashi",
            "O'g'irlik va qulf buzilishi",
            "Qo'shnilarga yetkazilgan zarar",
        ],
        "match_keywords": ["uy", "kvartira", "hovli", "suv", "toshdi", "quvur", "yong'in", "devor", "shift", "qo'shni", "mulk"],
        "param_hints": ["property_value_uzs", "area_sqm"],
        "is_demo_tariff": True,
    },
    {
        "code": "medical",
        "name": "Ixtiyoriy tibbiy sug'urta (DMS)",
        "short_name": "Tibbiy (DMS)",
        "category": "Sog'liq",
        "description": "Xususiy klinikalar, shifokor ko'rigi, tahlillar va stomatologiya xarajatlarini qoplaydi.",
        "required_docs": ["Pasport / ID karta"],
        "base_price_uzs": 950000,
        "default_coverage_uzs": 50000000,
        "auto_payout_limit_uzs": 5000000,
        "validity_days": 365,
        "covered_risks": [
            "Mutaxassis shifokor qabuli va tahlillar",
            "Shoshilinch statsionar yordam",
            "Dori-darmon kompensatsiyasi",
        ],
        "match_keywords": ["klinika", "shifokor", "dori", "tahlil", "kasal", "stomatolog", "tibbiy", "dms", "chek"],
        "param_hints": ["plan (basic|standard|family)", "members"],
        "is_demo_tariff": True,
    },
    {
        "code": "electronics",
        "name": "Telefon va elektronika sug'urtasi",
        "short_name": "Elektronika",
        "category": "Texnika",
        "description": "Smartfon, noutbuk va planshetlarning ekran sinishi, suv kirishi va o'g'irligini qoplaydi.",
        "required_docs": ["Qurilma IMEI/seriya raqami", "Chek yoki qurilma rasmi"],
        "base_price_uzs": 180000,
        "default_coverage_uzs": 12000000,
        "auto_payout_limit_uzs": 6000000,
        "validity_days": 365,
        "covered_risks": [
            "Ekran va korpus sinishi",
            "Suv yoki suyuqlik kirishi",
            "Kuchlanish o'zgarishi va o'g'irlik",
        ],
        "match_keywords": ["telefon", "smartfon", "ekran", "iphone", "samsung", "noutbuk", "planshet", "suv kirdi", "sin"],
        "param_hints": ["device_price_uzs", "device_type (phone|laptop|tablet)"],
        "is_demo_tariff": True,
    },
    {
        "code": "cargo",
        "name": "Yuk va logistika sug'urtasi (Cargo)",
        "short_name": "Yuk (Cargo)",
        "category": "Biznes",
        "description": "Mahalliy va xalqaro yuk tashishda shikastlanish, namlanish yoki yo'qolishni qoplaydi.",
        "required_docs": ["Yuk xati (nakladnoy / CMR)", "Tashuvchi ma'lumotlari"],
        "base_price_uzs": 420000,
        "default_coverage_uzs": 200000000,
        "auto_payout_limit_uzs": 15000000,
        "validity_days": 30,
        "covered_risks": [
            "Tashish paytida yuk shikastlanishi",
            "Yukning yo'qolishi yoki o'g'irlanishi",
            "YTH va ob-havo oqibatlari",
        ],
        "match_keywords": ["yuk", "cargo", "quti", "tovar", "konteyner", "logistika", "fura", "nakladnoy"],
        "param_hints": ["cargo_value_uzs", "route (local|international)"],
        "is_demo_tariff": True,
    },
    {
        "code": "life_credit",
        "name": "Hayot va kredit sug'urtasi",
        "short_name": "Hayot / Kredit",
        "category": "Shaxsiy",
        "description": "Bank krediti majburiyati va oilaning moliyaviy barqarorligini kutilmagan holatlardan himoyalaydi.",
        "required_docs": ["Pasport / ID karta", "Kredit shartnomasi (ixtiyoriy)"],
        "base_price_uzs": 310000,
        "default_coverage_uzs": 100000000,
        "auto_payout_limit_uzs": 10000000,
        "validity_days": 365,
        "covered_risks": [
            "Kredit qoldig'ini qoplash himoyasi",
            "Mehnat qobiliyatini yo'qotishda to'lov",
            "Oilaviy moliyaviy kompensatsiya",
        ],
        "match_keywords": ["kredit", "hayot", "qarz", "bank", "nogiron", "ishdan"],
        "param_hints": ["loan_amount_uzs", "term_months"],
        "is_demo_tariff": True,
    },
    {
        "code": "agro",
        "name": "Chorva va qishloq xo'jaligi (Agro)",
        "short_name": "Agro / Chorva",
        "category": "Biznes",
        "description": "Fermer va dehqonlar uchun chorva mollari hamda hosilni kasallik va ob-havo xavflaridan himoyalaydi.",
        "required_docs": ["Pasport / fermer hujjati", "Chorva yoki yer maydoni haqida ma'lumot"],
        "base_price_uzs": 350000,
        "default_coverage_uzs": 80000000,
        "auto_payout_limit_uzs": 10000000,
        "validity_days": 365,
        "covered_risks": [
            "Hosilning do'l, qurg'oqchilik yoki seldan zarar ko'rishi",
            "Chorva kasalligi va nobud bo'lishi",
            "Yong'in va favqulodda holatlar",
        ],
        "match_keywords": ["hosil", "chorva", "sigir", "qo'y", "fermer", "agro", "do'l", "sel", "dala", "paxta", "bug'doy"],
        "param_hints": ["asset_value_uzs", "asset_type (crop|livestock)"],
        "is_demo_tariff": True,
    },
]

CATALOG_BY_CODE: Dict[str, Dict[str, Any]] = {
    item["code"]: item for item in INSURANCE_CATALOG
}
INSURER_BY_ID: Dict[str, Dict[str, Any]] = {
    item["id"]: item for item in DEMO_INSURERS
}


# -------------------- YORDAMCHI FUNKSIYALAR --------------------
def now_uz() -> datetime:
    return datetime.now(UZ_TZ)


def now_iso() -> str:
    return now_uz().isoformat(timespec="seconds")


def today_uz() -> date:
    return now_uz().date()


def format_uzs(amount: int) -> str:
    return f"{int(amount):,}".replace(",", " ") + " so'm"


def mask_target(raw: str) -> str:
    cleaned = re.sub(r"\s+", "", raw or "")
    if len(cleaned) >= 8:
        return f"{cleaned[:4]} **** **** {cleaned[-4:]}"
    if len(cleaned) >= 4:
        return f"**** {cleaned[-4:]}"
    return "DEMO-WALLET"


def pdf_safe(text: Any) -> str:
    """ReportLab Helvetica shriftida o'zbekcha belgilar kvadrat bo'lib chiqmasligi uchun."""
    s = str(text or "")
    replacements = {
        "\u02bb": "'",  # ʻ
        "\u02bc": "'",  # ʼ
        "\u2018": "'",  # ‘
        "\u2019": "'",  # ’
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2026": "...",
        "№": "No.",
        "\u00a0": " ",
    }
    for src, dst in replacements.items():
        s = s.replace(src, dst)
    return s.encode("latin-1", "replace").decode("latin-1")


def extract_json_block(text: str) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group(0))
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
    return None


def safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(round(float(str(value).replace(" ", "").replace(",", ""))))
    except (ValueError, TypeError):
        return default


def resolve_base_url(request: Request) -> str:
    if PUBLIC_BASE_URL:
        return PUBLIC_BASE_URL
    if RENDER_EXTERNAL_URL:
        return RENDER_EXTERNAL_URL
    return str(request.base_url).rstrip("/")


def detect_insurance_code(text: str) -> Optional[str]:
    lower = (text or "").lower()
    best_code: Optional[str] = None
    best_score = 0
    for item in INSURANCE_CATALOG:
        score = 0
        if item["code"] in lower or item["short_name"].lower() in lower:
            score += 3
        for kw in item["match_keywords"]:
            if kw in lower:
                score += 1
        if score > best_score:
            best_score = score
            best_code = item["code"]
    return best_code if best_score > 0 else None


# -------------------- SQLITE BAZA --------------------
@contextlib.contextmanager
def get_db():
    conn = sqlite3.connect(str(DB_PATH), timeout=20.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                full_name TEXT NOT NULL,
                phone TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS quotes (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                insurance_code TEXT NOT NULL,
                insurer_id TEXT NOT NULL,
                insurer_name TEXT NOT NULL,
                price_uzs INTEGER NOT NULL,
                coverage_limit_uzs INTEGER NOT NULL,
                auto_payout_limit_uzs INTEGER NOT NULL,
                validity_days INTEGER NOT NULL,
                params_json TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS policies (
                id TEXT PRIMARY KEY,
                policy_number TEXT UNIQUE NOT NULL,
                user_id TEXT NOT NULL,
                quote_id TEXT NOT NULL,
                insurance_code TEXT NOT NULL,
                insurance_name TEXT NOT NULL,
                insurer_id TEXT NOT NULL,
                insurer_name TEXT NOT NULL,
                holder_name TEXT NOT NULL,
                holder_phone TEXT NOT NULL,
                document_number TEXT NOT NULL,
                object_summary TEXT NOT NULL,
                price_uzs INTEGER NOT NULL,
                coverage_limit_uzs INTEGER NOT NULL,
                remaining_coverage_uzs INTEGER NOT NULL,
                auto_payout_limit_uzs INTEGER NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                status TEXT NOT NULL,
                payment_method TEXT NOT NULL,
                payment_txn_id TEXT NOT NULL,
                pdf_path TEXT NOT NULL,
                verify_url TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS claims (
                id TEXT PRIMARY KEY,
                claim_number TEXT UNIQUE NOT NULL,
                user_id TEXT NOT NULL,
                policy_id TEXT NOT NULL,
                policy_number TEXT NOT NULL,
                insurance_code TEXT NOT NULL,
                incident_date TEXT NOT NULL,
                description TEXT NOT NULL,
                payout_target TEXT NOT NULL,
                payout_channel TEXT NOT NULL,
                damage_type TEXT NOT NULL,
                severity TEXT NOT NULL,
                confidence REAL NOT NULL,
                estimated_amount_uzs INTEGER NOT NULL,
                approved_amount_uzs INTEGER NOT NULL,
                status TEXT NOT NULL,
                decision_reason TEXT NOT NULL,
                fraud_flags_json TEXT NOT NULL,
                payout_txn_id TEXT,
                image_paths_json TEXT NOT NULL,
                ai_summary TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS claim_hashes (
                sha256 TEXT PRIMARY KEY,
                claim_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                agent_role TEXT NOT NULL CHECK(agent_role IN ('malika', 'bobur')),
                sender TEXT NOT NULL CHECK(sender IN ('user', 'assistant')),
                message TEXT NOT NULL,
                attachment_name TEXT,
                meta_json TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_chat_scope
                ON chat_messages(user_id, session_id, agent_role, id);
            CREATE INDEX IF NOT EXISTS idx_policies_user
                ON policies(user_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_claims_user
                ON claims(user_id, created_at);
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO users (id, full_name, phone, created_at)
            VALUES (?, ?, ?, ?)
            """,
            ("demo_user", "Demo Foydalanuvchi", "+998901234567", now_iso()),
        )
    logger.info("Sayabon AI DB tayyor: %s", DB_PATH)


def ensure_user(user_id: str, full_name: str = "Demo Foydalanuvchi", phone: str = "") -> None:
    clean_id = (user_id or "demo_user").strip()[:64] or "demo_user"
    with get_db() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO users (id, full_name, phone, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (clean_id, (full_name or "Demo Foydalanuvchi").strip()[:120], (phone or "").strip()[:32], now_iso()),
        )


# -------------------- FAYL SAQLASH --------------------
async def save_upload(file: UploadFile) -> Dict[str, Any]:
    raw_name = file.filename or "upload.jpg"
    ext = Path(raw_name).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Qo'llab-quvvatlanmaydigan fayl formati: {ext or 'noma`lum'}. Ruxsat: jpg, jpeg, png, webp, pdf.",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Yuklangan fayl bo'sh.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="Fayl hajmi 8 MB dan oshmasligi kerak.")

    mime_type = file.content_type or EXT_TO_MIME[ext]
    if mime_type not in ALLOWED_MIME_TYPES:
        mime_type = EXT_TO_MIME[ext]

    stored_name = f"{uuid.uuid4().hex}{ext}"
    dest = UPLOAD_DIR / stored_name
    dest.write_bytes(data)

    return {
        "stored_name": stored_name,
        "original_name": raw_name[:120],
        "path": str(dest),
        "mime_type": mime_type,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": data,
    }


# -------------------- NARX HISOBLASH (FAQAT PYTHON, AI EMAS!) --------------------
def compute_base_price_and_coverage(code: str, params: Dict[str, Any]) -> Dict[str, int]:
    item = CATALOG_BY_CODE.get(code)
    if not item:
        raise HTTPException(status_code=404, detail=f"Bunday sug'urta turi topilmadi: {code}")

    base = item["base_price_uzs"]
    coverage = item["default_coverage_uzs"]
    auto_limit = item["auto_payout_limit_uzs"]
    validity_days = item["validity_days"]

    if code == "osago":
        region = str(params.get("region", "viloyat")).lower()
        unlimited = bool(params.get("unlimited_drivers", False))
        engine_hp = max(50, safe_int(params.get("engine_hp", 100), 100))
        region_mult = 1.4 if "toshkent" in region else 1.0
        driver_mult = 3.0 if unlimited else 1.0
        hp_mult = 1.25 if engine_hp > 150 else 1.0
        base = int(round(56000 * region_mult * driver_mult * hp_mult))
        coverage = 40000000

    elif code == "kasko":
        vehicle_val = max(30000000, min(2000000000, safe_int(params.get("vehicle_value_uzs", 150000000), 150000000)))
        level = str(params.get("tariff_level", "standart")).lower()
        rate = {"lite": 0.009, "standart": 0.015, "full": 0.022}.get(level, 0.015)
        base = int(round(vehicle_val * rate))
        coverage = vehicle_val

    elif code == "travel":
        days = max(1, min(180, safe_int(params.get("days", 14), 14)))
        travelers = max(1, min(10, safe_int(params.get("travelers", 1), 1)))
        zone = str(params.get("zone", "world")).lower()
        per_day = {"cis": 5500, "schengen": 11000, "world": 14000}.get(zone, 11000)
        base = per_day * days * travelers
        validity_days = days
        coverage = 390000000 if zone in ("schengen", "world") else 130000000

    elif code == "accident":
        coverage = max(5000000, min(300000000, safe_int(params.get("coverage_uzs", 30000000), 30000000)))
        persons = max(1, min(10, safe_int(params.get("persons", 1), 1)))
        sport_mult = 1.35 if bool(params.get("include_sport", False)) else 1.0
        base = int(round(coverage * 0.0032 * persons * sport_mult))

    elif code == "property":
        prop_val = max(20000000, min(5000000000, safe_int(params.get("property_value_uzs", 100000000), 100000000)))
        area = max(20, min(2000, safe_int(params.get("area_sqm", 65), 65)))
        base = int(round(prop_val * 0.0022 + area * 1200))
        coverage = prop_val

    elif code == "medical":
        plan = str(params.get("plan", "standard")).lower()
        members = max(1, min(10, safe_int(params.get("members", 1), 1)))
        plan_price = {"basic": 650000, "standard": 950000, "family": 1450000}.get(plan, 950000)
        coverage = {"basic": 25000000, "standard": 50000000, "family": 90000000}.get(plan, 50000000)
        base = plan_price * members

    elif code == "electronics":
        dev_val = max(1000000, min(60000000, safe_int(params.get("device_price_uzs", 8000000), 8000000)))
        dev_type = str(params.get("device_type", "phone")).lower()
        rate = {"phone": 0.035, "laptop": 0.025, "tablet": 0.03}.get(dev_type, 0.035)
        base = int(round(dev_val * rate))
        coverage = dev_val
        auto_limit = min(dev_val, 6000000)

    elif code == "cargo":
        cargo_val = max(10000000, min(5000000000, safe_int(params.get("cargo_value_uzs", 200000000), 200000000)))
        route = str(params.get("route", "local")).lower()
        rate = 0.0038 if "inter" in route else 0.0022
        base = int(round(cargo_val * rate))
        coverage = cargo_val

    elif code == "life_credit":
        loan_val = max(10000000, min(2000000000, safe_int(params.get("loan_amount_uzs", 100000000), 100000000)))
        term_months = max(3, min(120, safe_int(params.get("term_months", 12), 12)))
        base = int(round(loan_val * 0.0031 * (term_months / 12.0)))
        coverage = loan_val
        validity_days = term_months * 30

    elif code == "agro":
        asset_val = max(10000000, min(2000000000, safe_int(params.get("asset_value_uzs", 80000000), 80000000)))
        asset_type = str(params.get("asset_type", "livestock")).lower()
        rate = 0.0055 if asset_type == "crop" else 0.0044
        base = int(round(asset_val * rate))
        coverage = asset_val

    auto_limit = min(auto_limit, coverage, AUTO_PAYOUT_GLOBAL_LIMIT)
    return {
        "base_price_uzs": max(25000, base),
        "coverage_limit_uzs": coverage,
        "auto_payout_limit_uzs": auto_limit,
        "validity_days": validity_days,
    }


def create_quotes_for_user(user_id: str, insurance_code: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
    ensure_user(user_id)
    calc = compute_base_price_and_coverage(insurance_code, params)
    item = CATALOG_BY_CODE[insurance_code]
    expires_at = (now_uz() + timedelta(hours=2)).isoformat(timespec="seconds")
    created_at = now_iso()

    # Demo uchun 5 ta kompaniyadan takliflar
    selected_insurers = DEMO_INSURERS[:5]
    offers: List[Dict[str, Any]] = []

    with get_db() as conn:
        for ins in selected_insurers:
            quote_id = f"qt_{uuid.uuid4().hex[:12]}"
            price = int(round((calc["base_price_uzs"] * ins["price_factor"]) / 1000.0)) * 1000
            price = max(25000, price)
            conn.execute(
                """
                INSERT INTO quotes (
                    id, user_id, insurance_code, insurer_id, insurer_name,
                    price_uzs, coverage_limit_uzs, auto_payout_limit_uzs,
                    validity_days, params_json, expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    quote_id,
                    user_id,
                    insurance_code,
                    ins["id"],
                    ins["name"],
                    price,
                    calc["coverage_limit_uzs"],
                    calc["auto_payout_limit_uzs"],
                    calc["validity_days"],
                    json.dumps(params, ensure_ascii=False),
                    expires_at,
                    created_at,
                ),
            )
            offers.append(
                {
                    "quote_id": quote_id,
                    "insurance_code": insurance_code,
                    "insurance_name": item["name"],
                    "insurer_id": ins["id"],
                    "insurer_name": ins["name"],
                    "rating": ins["rating"],
                    "payout_speed_min": ins["payout_speed_min"],
                    "badge": ins["badge"],
                    "price_uzs": price,
                    "price_formatted": format_uzs(price),
                    "coverage_limit_uzs": calc["coverage_limit_uzs"],
                    "coverage_formatted": format_uzs(calc["coverage_limit_uzs"]),
                    "auto_payout_limit_uzs": calc["auto_payout_limit_uzs"],
                    "validity_days": calc["validity_days"],
                    "covered_risks": item["covered_risks"],
                    "is_demo_tariff": True,
                    "expires_at": expires_at,
                }
            )

    offers.sort(key=lambda x: x["price_uzs"])
    return offers


# -------------------- QR-KODLI PDF E-POLIS GENERATORI --------------------
def generate_policy_pdf(policy: Dict[str, Any]) -> Path:
    pdf_path = PDF_DIR / f"{policy['policy_number']}.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=A4)
    width, height = A4

    # Header
    c.setFillColor(colors.HexColor("#0F4C81"))
    c.rect(0, height - 36 * mm, width, 36 * mm, fill=1, stroke=0)

    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 22)
    c.drawString(18 * mm, height - 18 * mm, "SAYABON AI")
    c.setFont("Helvetica", 10)
    c.drawString(18 * mm, height - 25 * mm, pdf_safe("ELEKTRON SUG'URTA POLISI (DEMO REJIM)"))

    # Demo banner badge
    c.setFillColor(colors.HexColor("#F59E0B"))
    c.roundRect(width - 68 * mm, height - 26 * mm, 50 * mm, 13 * mm, 3 * mm, fill=1, stroke=0)
    c.setFillColor(colors.HexColor("#111827"))
    c.setFont("Helvetica-Bold", 9)
    c.drawCentredString(width - 43 * mm, height - 20.5 * mm, "SINOV / DEMO POLIS")

    # Policy meta title
    y = height - 48 * mm
    c.setFillColor(colors.HexColor("#111827"))
    c.setFont("Helvetica-Bold", 14)
    c.drawString(18 * mm, y, pdf_safe(f"Polis raqami: {policy['policy_number']}"))
    c.setFont("Helvetica", 9)
    c.setFillColor(colors.HexColor("#4B5563"))
    c.drawString(18 * mm, y - 6 * mm, pdf_safe(f"Berilgan vaqt: {policy['created_at']} | Holat: FAOL"))

    # Details table
    table_data = [
        ["Maydon", "Ma'lumot"],
        ["Sug'urta turi", pdf_safe(policy["insurance_name"])],
        ["Sug'urta kompaniyasi", pdf_safe(policy["insurer_name"])],
        ["Sug'urtalanuvchi", pdf_safe(policy["holder_name"])],
        ["Telefon", pdf_safe(policy["holder_phone"])],
        ["Hujjat raqami", pdf_safe(policy["document_number"])],
        ["Sug'urta obyekti", pdf_safe(policy["object_summary"])],
        ["Amal qilish muddati", pdf_safe(f"{policy['start_date']}  dan  {policy['end_date']}  gacha")],
        ["To'langan summa", pdf_safe(format_uzs(policy["price_uzs"]))],
        ["Qoplama limiti", pdf_safe(format_uzs(policy["coverage_limit_uzs"]))],
        ["Tezkor AI to'lov limiti", pdf_safe(format_uzs(policy["auto_payout_limit_uzs"]))],
        ["To'lov cheki (Sandbox)", pdf_safe(f"{policy['payment_txn_id']} ({policy['payment_method']})")],
    ]

    table = Table(table_data, colWidths=[58 * mm, 116 * mm])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E5E7EB")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#111827")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                ("FONTNAME", (0, 1), (0, -1), "Helvetica-Bold"),
                ("TEXTCOLOR", (0, 1), (0, -1), colors.HexColor("#374151")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#D1D5DB")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F9FAFB")]),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 5.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5.5),
            ]
        )
    )
    table_w, table_h = table.wrapOn(c, width - 36 * mm, 150 * mm)
    table_y = y - 14 * mm - table_h
    table.drawOn(c, 18 * mm, table_y)

    # Covered risks block
    risks_y = table_y - 12 * mm
    c.setFillColor(colors.HexColor("#0F4C81"))
    c.setFont("Helvetica-Bold", 11)
    c.drawString(18 * mm, risks_y, "Qoplab beriladigan asosiy xavflar:")

    item = CATALOG_BY_CODE.get(policy["insurance_code"], {})
    styles = getSampleStyleSheet()
    risk_style = ParagraphStyle(
        "Risk",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor("#1F2937"),
    )
    curr_y = risks_y - 6 * mm
    for risk in item.get("covered_risks", []):
        p = Paragraph(pdf_safe(f"- {risk}"), risk_style)
        _, ph = p.wrap(112 * mm, 20 * mm)
        p.drawOn(c, 20 * mm, curr_y - ph)
        curr_y -= ph + 2 * mm

    # QR code (verification link)
    qr = qrcode.QRCode(version=2, box_size=8, border=2)
    qr.add_data(policy["verify_url"])
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="#0F4C81", back_color="white")
    qr_buf = io.BytesIO()
    qr_img.save(qr_buf, format="PNG")
    qr_buf.seek(0)

    qr_size = 40 * mm
    qr_x = width - 18 * mm - qr_size
    qr_y = max(32 * mm, table_y - 54 * mm)
    c.drawImage(ImageReader(qr_buf), qr_x, qr_y, width=qr_size, height=qr_size)
    c.setFillColor(colors.HexColor("#374151"))
    c.setFont("Helvetica-Bold", 8.5)
    c.drawCentredString(qr_x + qr_size / 2, qr_y - 5 * mm, "QR orqali tekshirish")

    # Footer disclaimer
    c.setStrokeColor(colors.HexColor("#D1D5DB"))
    c.line(18 * mm, 22 * mm, width - 18 * mm, 22 * mm)
    c.setFillColor(colors.HexColor("#6B7280"))
    c.setFont("Helvetica", 8)
    c.drawString(
        18 * mm,
        16 * mm,
        pdf_safe(
            "DIQQAT: Ushbu hujjat Sayabon AI MVP/Demo tizimida sinov tariqasida yaratilgan va yuridik kuchga ega emas."
        ),
    )
    c.drawString(
        18 * mm,
        11.5 * mm,
        pdf_safe(f"Tekshiruv havolasi: {policy['verify_url']}"),
    )

    c.showPage()
    c.save()
    return pdf_path


# -------------------- GEMINI REST API HELPER (404/503 CHIDAMLI) --------------------
def get_model_candidates() -> List[str]:
    candidates = [GEMINI_MODEL]
    if GEMINI_FALLBACK_MODELS:
        candidates.extend([m.strip() for m in GEMINI_FALLBACK_MODELS.split(",") if m.strip()])
    deduped: List[str] = []
    for m in candidates:
        if m and m not in deduped:
            deduped.append(m)
    return deduped


async def call_gemini(
    system_prompt: str,
    contents: List[Dict[str, Any]],
    json_mode: bool = False,
    temperature: float = 0.25,
) -> Optional[str]:
    if not GEMINI_API_KEY:
        return None

    payload: Dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": 1200,
        },
    }
    if json_mode:
        payload["generationConfig"]["responseMimeType"] = "application/json"

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY,
    }

    async with httpx.AsyncClient(timeout=35.0) as client:
        for model_name in get_model_candidates():
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            try:
                resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    cands = data.get("candidates") or []
                    if cands:
                        parts = (cands[0].get("content") or {}).get("parts") or []
                        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
                        if text:
                            return text
                    return None
                if resp.status_code in (404, 503, 429):
                    logger.warning("Gemini model %s javobi %s — fallback qilinadi.", model_name, resp.status_code)
                    continue
                logger.warning("Gemini API xato %s: %s", resp.status_code, resp.text[:250])
                return None
            except Exception as exc:
                logger.warning("Gemini ulanish xatosi (%s): %s", model_name, exc)
                continue
    return None


# -------------------- CHAT TARIXI (AGENTLAR QAT'IY AJRATILGAN) --------------------
def validate_agent_role(agent_role: str) -> str:
    role = (agent_role or "").strip().lower()
    if role not in ("malika", "bobur"):
        raise HTTPException(status_code=400, detail="agent_role faqat 'malika' yoki 'bobur' bo'lishi kerak.")
    return role


def save_chat_message(
    user_id: str,
    session_id: str,
    agent_role: str,
    sender: str,
    message: str,
    attachment_name: Optional[str] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> None:
    role = validate_agent_role(agent_role)
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO chat_messages (
                user_id, session_id, agent_role, sender, message,
                attachment_name, meta_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                session_id,
                role,
                sender,
                message,
                attachment_name,
                json.dumps(meta, ensure_ascii=False) if meta else None,
                now_iso(),
            ),
        )


def get_chat_history(
    user_id: str,
    session_id: str,
    agent_role: str,
    limit: int = 30,
) -> List[Dict[str, Any]]:
    role = validate_agent_role(agent_role)
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, user_id, session_id, agent_role, sender, message,
                   attachment_name, meta_json, created_at
            FROM chat_messages
            WHERE user_id = ? AND session_id = ? AND agent_role = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (user_id, session_id, role, max(1, min(limit, 100))),
        ).fetchall()

    results = []
    for r in reversed(rows):
        meta = None
        if r["meta_json"]:
            try:
                meta = json.loads(r["meta_json"])
            except json.JSONDecodeError:
                meta = None
        results.append(
            {
                "id": r["id"],
                "agent_role": r["agent_role"],
                "sender": r["sender"],
                "message": r["message"],
                "attachment_name": r["attachment_name"],
                "meta": meta,
                "created_at": r["created_at"],
            }
        )
    return results


# -------------------- OCR VA ZARARNI BAHOLASH MODULLARI --------------------
MALIKA_SYSTEM_PROMPT = """
Sen — Sayabon AI platformasidagi MALIKA AI agentsan.
Sening YAGONA roling: foydalanuvchiga O'zbekistondagi sug'urta turlarini (OSAGO, KASKO, Sayohat, Baxtsiz hodisalar, Uy-joy, Tibbiy DMS, Elektronika, Cargo, Hayot/kredit, Agro) tanlash, yuklangan hujjatdan ma'lumotlarni ajratish, kompaniya narxlarini ko'rsatish va 3-5 daqiqada E-polis rasmiylashtirishda yordam berish.

Qat'iy qoidalar:
1. Faqat o'zbek tilida (lotin yozuvida), samimiy, qisqa va amaliy javob ber.
2. Agar foydalanuvchi baxtsiz hodisa, zarar baholash yoki sug'urta to'lovi so'rasa — o'zing hal qilma, uni qisqacha BOBUR AI bo'limiga yo'naltir.
3. Hech qachon aniq narxni o'zingdan o'ylab topma — narxlarni tizim backend qismi hisoblaydi.
4. Hujjat yoki rasm bo'lsa, undan topilgan ma'lumotlarni tasdiqlashni so'ra.
""".strip()

BOBUR_SYSTEM_PROMPT = """
Sen — Sayabon AI platformasidagi BOBUR AI agentsan.
Sening YAGONA roling: baxtsiz hodisa va zararlarni baholash, faol sug'urta polisiga mosligini tekshirish va arizani tezkor ko'rib chiqish jarayonini boshqarish.

Qat'iy qoidalar:
1. Faqat o'zbek tilida (lotin yozuvida), xotirjam, ishonchli va tushunarli javob ber.
2. Agar foydalanuvchi yangi sug'urta sotib olish yoki narx so'rasa — uni qisqacha MALIKA AI bo'limiga yo'naltir.
3. HECH QACHON "pulingizni o'tkazib berdim" deb yolg'on va'da berma. Pul o'tkazish qarorini faqat backend xavfsizlik tekshiruvlari qabul qiladi.
4. Zararni to'g'ri baholash uchun: hodisa sanasi, qisqa tavsif va zarar rasmini yuklashni so'ra.
""".strip()


async def extract_document_data(
    uploaded: Dict[str, Any],
    hint_insurance_code: Optional[str] = None,
) -> Dict[str, Any]:
    prompt = (
        "Ushbu yuklangan hujjat yoki rasmni tahlil qilib FAQAT JSON formatida javob ber:\n"
        "{\n"
        '  "doc_type": "passport | id_card | tech_passport | travel_passport | receipt | unknown",\n'
        '  "full_name": "string yoki null",\n'
        '  "document_number": "string yoki null",\n'
        '  "plate_number": "string yoki null",\n'
        '  "vehicle_model": "string yoki null",\n'
        '  "birth_date": "YYYY-MM-DD yoki null",\n'
        '  "suggested_insurance_code": "osago|kasko|travel|accident|property|medical|electronics|cargo|life_credit|agro",\n'
        '  "confidence": 0.0,\n'
        '  "summary_uz": "qisqa o\'zbekcha izoh"\n'
        "}\n"
        f"Qo'shimcha ishora: {hint_insurance_code or 'berilmagan'}."
    )
    b64_data = base64.b64encode(uploaded["bytes"]).decode("ascii")
    contents = [
        {
            "role": "user",
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": uploaded["mime_type"], "data": b64_data}},
            ],
        }
    ]

    raw_text = await call_gemini(
        system_prompt="Sen aniq hujjat OCR tahlilchisisisan. Faqat valid JSON qaytar.",
        contents=contents,
        json_mode=True,
        temperature=0.1,
    )
    parsed = extract_json_block(raw_text or "")
    if parsed:
        parsed["mode"] = "gemini_vision"
        if not parsed.get("suggested_insurance_code") or parsed["suggested_insurance_code"] not in CATALOG_BY_CODE:
            parsed["suggested_insurance_code"] = hint_insurance_code or "osago"
        return parsed

    # Demo fallback (API kalit yo'q bo'lsa yoki xato bo'lsa)
    fallback_code = hint_insurance_code or "osago"
    demo_doc = {
        "osago": ("tech_passport", "01 A 777 AA", "Chevrolet Cobalt", "AAB 4589123"),
        "kasko": ("tech_passport", "01 B 550 BB", "Chevrolet Tracker", "AAC 1122334"),
        "travel": ("travel_passport", None, None, "FA 3456789"),
        "electronics": ("receipt", None, None, "IMEI-359120448811"),
    }.get(fallback_code, ("id_card", None, None, "AD 1234567"))

    return {
        "mode": "demo_fallback",
        "doc_type": demo_doc[0],
        "full_name": "Demo Mijoz (tasdiqlang yoki tahrirlang)",
        "document_number": demo_doc[3],
        "plate_number": demo_doc[1],
        "vehicle_model": demo_doc[2],
        "birth_date": "1999-05-15",
        "suggested_insurance_code": fallback_code,
        "confidence": 0.72,
        "summary_uz": (
            f"Demo OCR rejimi: '{uploaded['original_name']}' fayli qabul qilindi. "
            "Ma'lumotlarni tekshirib tasdiqlang (real OCR uchun GEMINI_API_KEY kiriting)."
        ),
    }


async def assess_damage_with_ai(
    policy: Dict[str, Any],
    description: str,
    incident_date: str,
    uploaded_files: List[Dict[str, Any]],
) -> Dict[str, Any]:
    prompt = (
        "Sen sug'urta zararlarini baholovchi tahlilchisan. FAQAT JSON formatida javob ber:\n"
        "{\n"
        '  "damage_type": "qisqa nom",\n'
        '  "severity": "low | medium | high",\n'
        '  "confidence": 0.0,\n'
        '  "estimated_amount_uzs": 0,\n'
        '  "is_plausible_match": true,\n'
        '  "visual_fraud_signals": [],\n'
        '  "summary_uz": "qisqa va xolis xulosa"\n'
        "}\n"
        f"Polis turi: {policy['insurance_name']} ({policy['insurance_code']})\n"
        f"Qolgan qoplama limiti: {policy['remaining_coverage_uzs']} UZS\n"
        f"Hodisa sanasi: {incident_date}\n"
        f"Mijoz tavsifi: {description}"
    )

    parts: List[Dict[str, Any]] = [{"text": prompt}]
    for up in uploaded_files[:4]:
        b64_data = base64.b64encode(up["bytes"]).decode("ascii")
        parts.append({"inline_data": {"mime_type": up["mime_type"], "data": b64_data}})

    raw_text = await call_gemini(
        system_prompt="Sen xolis sug'urta ekspertisan. Faqat valid JSON qaytar. Yolg'on zarar yoki noaniqlik bo'lsa confidence ni pasaytir.",
        contents=[{"role": "user", "parts": parts}],
        json_mode=True,
        temperature=0.1,
    )
    parsed = extract_json_block(raw_text or "")
    if parsed:
        est = max(0, min(safe_int(parsed.get("estimated_amount_uzs", 0), 0), policy["remaining_coverage_uzs"]))
        conf = max(0.0, min(1.0, float(parsed.get("confidence", 0.5) or 0.5)))
        flags = parsed.get("visual_fraud_signals")
        return {
            "mode": "gemini_vision",
            "damage_type": str(parsed.get("damage_type") or "Aniqlangan zarar")[:100],
            "severity": str(parsed.get("severity") or "medium").lower(),
            "confidence": round(conf, 2),
            "estimated_amount_uzs": est,
            "is_plausible_match": bool(parsed.get("is_plausible_match", True)),
            "visual_fraud_signals": flags if isinstance(flags, list) else [],
            "summary_uz": str(parsed.get("summary_uz") or "Rasm va tavsif asosida tahlil qilindi.")[:500],
        }

    # Demo fallback — sinov paytida ham tezkor to'lov, ham mutaxassisga o'tkazish ssenariylarini sinash uchun
    lower = (description or "").lower()
    high_risk_words = ["katta", "og'ir", "yong'in", "yonib", "o'g'ir", "to'liq", "yo'qol", "portla", "halokat"]
    small_words = ["kichik", "tirnal", "oyna", "fara", "bamper", "ekran", "suv", "dori", "sin"]

    if any(w in lower for w in high_risk_words):
        est = int(min(policy["remaining_coverage_uzs"], max(policy["auto_payout_limit_uzs"] + 2500000, 18000000)))
        severity = "high"
        conf = 0.68
        damage_type = "Yirik zarar / murakkab hodisa"
    elif any(w in lower for w in small_words):
        est = int(min(policy["auto_payout_limit_uzs"] * 0.45, policy["remaining_coverage_uzs"], 2800000))
        severity = "low"
        conf = 0.91
        damage_type = "Kichik yoki o'rtacha zarar"
    else:
        est = int(min(policy["auto_payout_limit_uzs"] * 0.55, policy["remaining_coverage_uzs"], 3500000))
        severity = "medium"
        conf = 0.84
        damage_type = f"{policy['insurance_code'].upper()} bo'yicha standart zarar"

    est = max(150000, int(round(est / 10000.0)) * 10000)
    return {
        "mode": "demo_fallback",
        "damage_type": damage_type,
        "severity": severity,
        "confidence": conf,
        "estimated_amount_uzs": est,
        "is_plausible_match": True,
        "visual_fraud_signals": [],
        "summary_uz": (
            f"Demo baholash: {len(uploaded_files)} ta fayl va hodisa tavsifi tekshirildi. "
            f"Taxminiy zarar: {format_uzs(est)} (real Vision baholash uchun GEMINI_API_KEY kiriting)."
        ),
    }


def auto_match_policy(user_id: str, incident_date: str, description: str) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM policies
            WHERE user_id = ? AND status = 'active'
              AND start_date <= ? AND end_date >= ?
              AND remaining_coverage_uzs > 0
            ORDER BY created_at DESC
            """,
            (user_id, incident_date, incident_date),
        ).fetchall()

    if not rows:
        return None

    lower = (description or "").lower()
    best_row = None
    best_score = -1

    for row in rows:
        item = CATALOG_BY_CODE.get(row["insurance_code"], {})
        score = 0
        if row["insurance_code"] in lower:
            score += 3
        for kw in item.get("match_keywords", []):
            if kw in lower:
                score += 1
        if score > best_score:
            best_score = score
            best_row = row

    return dict(best_row) if best_row else dict(rows[0])


# -------------------- PYDANTIC MODELLAR --------------------
class DemoAuthRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=120)
    phone: str = Field(default="+998901234567", max_length=32)


class QuoteRequest(BaseModel):
    user_id: str = Field(default="demo_user")
    insurance_code: str = Field(..., min_length=2, max_length=32)
    params: Dict[str, Any] = Field(default_factory=dict)


class CheckoutRequest(BaseModel):
    user_id: str = Field(default="demo_user")
    quote_id: str = Field(..., min_length=5, max_length=64)
    holder_name: str = Field(..., min_length=2, max_length=120)
    holder_phone: str = Field(..., min_length=7, max_length=32)
    document_number: str = Field(..., min_length=4, max_length=64)
    object_summary: str = Field(default="Sug'urta obyekti", max_length=200)
    payment_method: str = Field(default="click_demo", max_length=40)


# -------------------- FASTAPI ILOVASI --------------------
@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Sayabon AI — Sug'urta Demo API",
    description="Malika AI (sotuv/polis) va Bobur AI (zarar/to'lov) bilan ishlaydigan barcha sug'urtalar demo platformasi.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=(ALLOWED_ORIGINS != ["*"]),
    allow_methods=["*"],
    allow_headers=["*"],
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# -------------------- ASOSIY VA KATALOG ENDPOINTLARI --------------------
@app.get("/", include_in_schema=False)
async def root():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return JSONResponse(
        {
            "app": "Sayabon AI",
            "status": "running",
            "mode": "demo",
            "gemini_enabled": bool(GEMINI_API_KEY),
            "insurances_count": len(INSURANCE_CATALOG),
            "docs": "/docs",
            "catalog": "/api/catalog",
            "agents": {
                "malika": "/api/chat/malika",
                "bobur": "/api/chat/bobur",
            },
        }
    )


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "sayabon-ai-demo",
        "time": now_iso(),
        "gemini_configured": bool(GEMINI_API_KEY),
        "db_exists": DB_PATH.exists(),
    }


@app.get("/api/catalog")
async def get_catalog():
    return {
        "mode": "demo",
        "note": "Barcha narx va kompaniya takliflari demo/sinov rejimi uchun simulyatsiya qilingan.",
        "insurances": INSURANCE_CATALOG,
        "insurers": DEMO_INSURERS,
    }


@app.post("/api/auth/demo")
async def demo_auth(body: DemoAuthRequest):
    user_id = f"usr_{hashlib.sha256((body.phone + body.full_name).encode('utf-8')).hexdigest()[:10]}"
    ensure_user(user_id, body.full_name, body.phone)
    return {
        "user_id": user_id,
        "full_name": body.full_name,
        "phone": body.phone,
        "token": f"demo_{secrets.token_urlsafe(12)}",
        "mode": "demo",
    }


# -------------------- NARX HISOBLASH VA OCR --------------------
@app.post("/api/quotes")
async def generate_quotes(body: QuoteRequest):
    offers = create_quotes_for_user(body.user_id, body.insurance_code.lower().strip(), body.params)
    return {
        "insurance_code": body.insurance_code.lower().strip(),
        "offers_count": len(offers),
        "offers": offers,
        "mode": "demo",
    }


@app.post("/api/upload/extract")
async def upload_and_extract(
    file: UploadFile = File(...),
    insurance_code: Optional[str] = Form(default=None),
):
    uploaded = await save_upload(file)
    hint = insurance_code.lower().strip() if insurance_code else None
    extracted = await extract_document_data(uploaded, hint_insurance_code=hint)
    return {
        "filename": uploaded["original_name"],
        "extracted": extracted,
    }


# -------------------- MALIKA AI (SOTUV VA POLIS) --------------------
@app.post("/api/chat/malika")
async def chat_malika(
    user_id: str = Form(default="demo_user"),
    session_id: str = Form(default="default"),
    message: str = Form(default=""),
    insurance_code: Optional[str] = Form(default=None),
    file: Optional[UploadFile] = File(default=None),
):
    ensure_user(user_id)
    user_text = (message or "").strip()
    if not user_text and file is None:
        raise HTTPException(status_code=400, detail="Xabar yoki hujjat faylini yuboring.")

    extracted: Optional[Dict[str, Any]] = None
    attachment_name: Optional[str] = None
    if file is not None:
        uploaded = await save_upload(file)
        attachment_name = uploaded["original_name"]
        extracted = await extract_document_data(
            uploaded,
            hint_insurance_code=insurance_code.lower().strip() if insurance_code else None,
        )

    detected_code = (
        (insurance_code or "").lower().strip()
        or (extracted.get("suggested_insurance_code") if extracted else None)
        or detect_insurance_code(user_text)
    )
    if detected_code and detected_code not in CATALOG_BY_CODE:
        detected_code = None

    # Faqat 'malika' tarixini o'qish
    history = get_chat_history(user_id, session_id, "malika", limit=12)

    save_chat_message(
        user_id=user_id,
        session_id=session_id,
        agent_role="malika",
        sender="user",
        message=user_text or f"Hujjat yuklandi: {attachment_name}",
        attachment_name=attachment_name,
    )

    quotes: List[Dict[str, Any]] = []
    if detected_code:
        quotes = create_quotes_for_user(user_id, detected_code, {})

    lower_msg = user_text.lower()
    is_claim_intent = any(
        w in lower_msg for w in ["zarar", "baxtsiz hodisa", "pul tashlab", "kompensatsiya", "avariya bo'ldi", "to'lov ol"]
    )

    # Gemini javobi (kalit bo'lsa)
    gemini_contents: List[Dict[str, Any]] = []
    for h in history:
        gemini_contents.append(
            {
                "role": "user" if h["sender"] == "user" else "model",
                "parts": [{"text": h["message"]}],
            }
        )
    context_note = user_text or "Foydalanuvchi hujjat yukladi."
    if extracted:
        context_note += f"\n[OCR natijasi]: {json.dumps(extracted, ensure_ascii=False)}"
    if quotes:
        best = quotes[0]
        context_note += (
            f"\n[Backend hisoblagan eng arzon demo taklif]: "
            f"{best['insurance_name']} - {best['insurer_name']} ({best['price_formatted']})"
        )
    gemini_contents.append({"role": "user", "parts": [{"text": context_note}]})

    reply_text = await call_gemini(
        system_prompt=MALIKA_SYSTEM_PROMPT,
        contents=gemini_contents,
        json_mode=False,
        temperature=0.35,
    )

    if not reply_text:
        if is_claim_intent:
            reply_text = (
                "Baxtsiz hodisa yoki zararni baholatish uchun iltimos Bobur AI bo'limiga o'ting — "
                "u hodisangizni faol polisingizga moslab tekshirib beradi. "
                "Men esa sizga yangi sug'urta polisi rasmiylashtirishda yordam beraman."
            )
        elif extracted and detected_code:
            item = CATALOG_BY_CODE[detected_code]
            reply_text = (
                f"Salom! Men Malika AI. '{attachment_name}' hujjatingizni o'qib chiqdim va "
                f"{item['name']} uchun {len(quotes)} ta demo kompaniya taklifini tayyorladim. "
                f"Ma'lumotlarni tekshirib, o'zingizga ma'qul kompaniyani tanlang — QR-kodli E-polis darhol tayyor bo'ladi."
            )
        elif detected_code:
            item = CATALOG_BY_CODE[detected_code]
            reply_text = (
                f"Ajoyib! {item['name']} bo'yicha {len(quotes)} ta demo kompaniya narxlari chiqarildi "
                f"(eng arzoni: {quotes[0]['insurer_name']} — {quotes[0]['price_formatted']}). "
                f"Tezroq rasmiylashtirish uchun hujjat rasmini yuklang ({', '.join(item['required_docs'])}) yoki "
                "ma'qul taklifni tanlab to'lovga o'ting."
            )
        else:
            reply_text = (
                "Salom! Men Malika AI — Sayabon AI sug'urta yordamchingiz. "
                "OSAGO, KASKO, Sayohat, Baxtsiz hodisalar, Uy-joy, Tibbiy (DMS), Elektronika, "
                "Yuk (Cargo), Hayot/kredit yoki Agro sug'urtalaridan qaysi biri kerak? "
                "Nomini yozing yoki hujjat rasmini yuklang — 3-5 daqiqada tayyorlab beraman!"
            )

    meta = {
        "suggested_insurance_code": detected_code,
        "extracted": extracted,
        "quotes_count": len(quotes),
    }
    save_chat_message(
        user_id=user_id,
        session_id=session_id,
        agent_role="malika",
        sender="assistant",
        message=reply_text,
        meta=meta,
    )

    return {
        "agent_role": "malika",
        "agent_name": "Malika AI",
        "reply": reply_text,
        "redirect_to": "bobur" if is_claim_intent else None,
        "suggested_insurance_code": detected_code,
        "extracted": extracted,
        "quotes": quotes,
    }


@app.get("/api/chat/malika/history")
async def malika_history(
    user_id: str = Query(default="demo_user"),
    session_id: str = Query(default="default"),
    limit: int = Query(default=30, ge=1, le=100),
):
    return {
        "agent_role": "malika",
        "messages": get_chat_history(user_id, session_id, "malika", limit=limit),
    }


# -------------------- CHECKOUT (SANDBOX TO'LOV + QR PDF POLIS) --------------------
@app.post("/api/policies/checkout")
async def checkout_policy(body: CheckoutRequest, request: Request):
    ensure_user(body.user_id, body.holder_name, body.holder_phone)
    with get_db() as conn:
        quote = conn.execute(
            "SELECT * FROM quotes WHERE id = ? AND user_id = ?",
            (body.quote_id, body.user_id),
        ).fetchone()

    if not quote:
        raise HTTPException(status_code=404, detail="Taklif (quote_id) topilmadi yoki boshqa foydalanuvchiga tegishli.")

    if quote["expires_at"] < now_iso():
        raise HTTPException(status_code=400, detail="Bu narx taklifining muddati tugagan. Qayta hisoblang.")

    item = CATALOG_BY_CODE[quote["insurance_code"]]
    policy_id = f"pol_{uuid.uuid4().hex[:12]}"
    policy_number = f"SYB-{today_uz().year}-{quote['insurance_code'].upper()}-{secrets.randbelow(899999) + 100000}"
    payment_txn_id = f"TXN-DEMO-{uuid.uuid4().hex[:8].upper()}"

    start_d = today_uz()
    end_d = start_d + timedelta(days=int(quote["validity_days"]))
    verify_url = f"{resolve_base_url(request)}/verify/{policy_id}"
    created_at = now_iso()

    policy_record = {
        "id": policy_id,
        "policy_number": policy_number,
        "user_id": body.user_id,
        "quote_id": quote["id"],
        "insurance_code": quote["insurance_code"],
        "insurance_name": item["name"],
        "insurer_id": quote["insurer_id"],
        "insurer_name": quote["insurer_name"],
        "holder_name": body.holder_name.strip(),
        "holder_phone": body.holder_phone.strip(),
        "document_number": body.document_number.strip(),
        "object_summary": body.object_summary.strip() or item["short_name"],
        "price_uzs": int(quote["price_uzs"]),
        "coverage_limit_uzs": int(quote["coverage_limit_uzs"]),
        "remaining_coverage_uzs": int(quote["coverage_limit_uzs"]),
        "auto_payout_limit_uzs": int(quote["auto_payout_limit_uzs"]),
        "start_date": start_d.isoformat(),
        "end_date": end_d.isoformat(),
        "status": "active",
        "payment_method": body.payment_method.strip() or "click_demo",
        "payment_txn_id": payment_txn_id,
        "verify_url": verify_url,
        "created_at": created_at,
    }

    pdf_path = generate_policy_pdf(policy_record)
    policy_record["pdf_path"] = str(pdf_path)

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO policies (
                id, policy_number, user_id, quote_id, insurance_code, insurance_name,
                insurer_id, insurer_name, holder_name, holder_phone, document_number,
                object_summary, price_uzs, coverage_limit_uzs, remaining_coverage_uzs,
                auto_payout_limit_uzs, start_date, end_date, status, payment_method,
                payment_txn_id, pdf_path, verify_url, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                policy_record["id"],
                policy_record["policy_number"],
                policy_record["user_id"],
                policy_record["quote_id"],
                policy_record["insurance_code"],
                policy_record["insurance_name"],
                policy_record["insurer_id"],
                policy_record["insurer_name"],
                policy_record["holder_name"],
                policy_record["holder_phone"],
                policy_record["document_number"],
                policy_record["object_summary"],
                policy_record["price_uzs"],
                policy_record["coverage_limit_uzs"],
                policy_record["remaining_coverage_uzs"],
                policy_record["auto_payout_limit_uzs"],
                policy_record["start_date"],
                policy_record["end_date"],
                policy_record["status"],
                policy_record["payment_method"],
                policy_record["payment_txn_id"],
                policy_record["pdf_path"],
                policy_record["verify_url"],
                policy_record["created_at"],
            ),
        )

    return {
        "status": "active",
        "mode": "sandbox_payment",
        "policy": {
            **{k: v for k, v in policy_record.items() if k != "pdf_path"},
            "pdf_download_url": f"/api/policies/{policy_id}/pdf",
            "price_formatted": format_uzs(policy_record["price_uzs"]),
            "coverage_formatted": format_uzs(policy_record["coverage_limit_uzs"]),
        },
        "message": "To'lov (sinov rejimi) muvaffaqiyatli! QR-kodli E-polis yuklab olishga tayyor.",
    }


@app.get("/api/policies")
async def list_policies(user_id: str = Query(default="demo_user")):
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM policies WHERE user_id = ? ORDER BY created_at DESC
            """,
            (user_id,),
        ).fetchall()

    policies = []
    for r in rows:
        d = dict(r)
        d.pop("pdf_path", None)
        d["pdf_download_url"] = f"/api/policies/{d['id']}/pdf"
        d["price_formatted"] = format_uzs(d["price_uzs"])
        d["coverage_formatted"] = format_uzs(d["coverage_limit_uzs"])
        d["remaining_coverage_formatted"] = format_uzs(d["remaining_coverage_uzs"])
        policies.append(d)
    return {"user_id": user_id, "count": len(policies), "policies": policies}


@app.get("/api/policies/{policy_id}/pdf")
async def download_policy_pdf(policy_id: str):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM policies WHERE id = ?", (policy_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Polis topilmadi.")
    pdf_path = Path(row["pdf_path"])
    if not pdf_path.exists():
        # Server qayta ishga tushib disk tozalangan bo'lsa qayta generatsiya qilish
        pdf_path = generate_policy_pdf(dict(row))
    return FileResponse(
        str(pdf_path),
        media_type="application/pdf",
        filename=f"{row['policy_number']}.pdf",
    )


@app.get("/verify/{policy_id}", response_class=HTMLResponse)
async def verify_policy_page(policy_id: str):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM policies WHERE id = ?", (policy_id,)).fetchone()

    if not row:
        return HTMLResponse(
            content=(
                "<!DOCTYPE html><html lang='uz'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>Sayabon AI — Tekshiruv</title></head>"
                "<body style='font-family:sans-serif;padding:40px;text-align:center;'>"
                "<h2>Polis topilmadi</h2><p>Bunday raqamli polis bazada mavjud emas.</p>"
                "</body></html>"
            ),
            status_code=404,
        )

    is_valid = row["status"] == "active" and row["end_date"] >= today_uz().isoformat()
    badge_bg = "#10B981" if is_valid else "#EF4444"
    badge_text = "FAOL (DEMO)" if is_valid else "MUDDATI TUGAGAN"
    holder_parts = (row["holder_name"] or "").split()
    masked_holder = " ".join(
        p if idx == 0 else f"{p[:1]}***" for idx, p in enumerate(holder_parts)
    )

    page = f"""<!DOCTYPE html>
<html lang="uz">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Polis tekshiruvi — {html.escape(row['policy_number'])}</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background:#F3F4F6; margin:0; padding:24px; color:#111827; }}
    .card {{ max-width:520px; margin:0 auto; background:#fff; border-radius:16px; padding:24px; box-shadow:0 8px 24px rgba(0,0,0,0.08); }}
    .badge {{ display:inline-block; background:{badge_bg}; color:#fff; padding:6px 12px; border-radius:999px; font-weight:700; font-size:13px; }}
    .row {{ display:flex; justify-content:space-between; border-bottom:1px solid #E5E7EB; padding:10px 0; gap:12px; font-size:14px; }}
    .label {{ color:#6B7280; }}
    .note {{ margin-top:18px; font-size:12px; color:#6B7280; background:#FEF3C7; padding:10px; border-radius:8px; }}
  </style>
</head>
<body>
  <div class="card">
    <h2 style="margin:0 0 8px;color:#0F4C81;">Sayabon AI — Polis tekshiruvi</h2>
    <span class="badge">{badge_text}</span>
    <div style="margin-top:18px;">
      <div class="row"><span class="label">Polis raqami</span><strong>{html.escape(row['policy_number'])}</strong></div>
      <div class="row"><span class="label">Sug'urta turi</span><strong>{html.escape(row['insurance_name'])}</strong></div>
      <div class="row"><span class="label">Kompaniya</span><strong>{html.escape(row['insurer_name'])}</strong></div>
      <div class="row"><span class="label">Mijoz</span><strong>{html.escape(masked_holder)}</strong></div>
      <div class="row"><span class="label">Amal qilish</span><strong>{html.escape(row['start_date'])} — {html.escape(row['end_date'])}</strong></div>
      <div class="row"><span class="label">Qoplama limiti</span><strong>{html.escape(format_uzs(row['coverage_limit_uzs']))}</strong></div>
      <div class="row"><span class="label">Qolgan limit</span><strong>{html.escape(format_uzs(row['remaining_coverage_uzs']))}</strong></div>
    </div>
    <div class="note">
      Eslatma: Ushbu polis Sayabon AI demo tizimida sinov tariqasida chiqarilgan va yuridik kuchga ega emas.
    </div>
  </div>
</body>
</html>"""
    return HTMLResponse(content=page)


# -------------------- BOBUR AI (ZARAR BAHOLASH VA TEZKOR TO'LOV) --------------------
@app.post("/api/chat/bobur")
async def chat_bobur(
    user_id: str = Form(default="demo_user"),
    session_id: str = Form(default="default"),
    message: str = Form(default=""),
    policy_id: Optional[str] = Form(default=None),
    file: Optional[UploadFile] = File(default=None),
):
    ensure_user(user_id)
    user_text = (message or "").strip()
    if not user_text and file is None:
        raise HTTPException(status_code=400, detail="Xabar yoki zarar rasmini yuboring.")

    attachment_name: Optional[str] = None
    uploaded: Optional[Dict[str, Any]] = None
    if file is not None:
        uploaded = await save_upload(file)
        attachment_name = uploaded["original_name"]

    # Faqat 'bobur' tarixini o'qish
    history = get_chat_history(user_id, session_id, "bobur", limit=12)

    save_chat_message(
        user_id=user_id,
        session_id=session_id,
        agent_role="bobur",
        sender="user",
        message=user_text or f"Zarar rasmi yuklandi: {attachment_name}",
        attachment_name=attachment_name,
    )

    matched_policy: Optional[Dict[str, Any]] = None
    if policy_id:
        with get_db() as conn:
            row = conn.execute(
                "SELECT * FROM policies WHERE id = ? AND user_id = ?",
                (policy_id, user_id),
            ).fetchone()
        if row:
            matched_policy = dict(row)
    else:
        matched_policy = auto_match_policy(user_id, today_uz().isoformat(), user_text)

    lower_msg = user_text.lower()
    is_buy_intent = any(
        w in lower_msg for w in ["sotib ol", "yangi polis", "narxi qancha", "rasmiylashtir", "osago ol", "kasko ol"]
    )

    preview_assessment: Optional[Dict[str, Any]] = None
    if uploaded and matched_policy:
        preview_assessment = await assess_damage_with_ai(
            policy=matched_policy,
            description=user_text or "Yuklangan rasm bo'yicha dastlabki baholash",
            incident_date=today_uz().isoformat(),
            uploaded_files=[uploaded],
        )

    gemini_contents: List[Dict[str, Any]] = []
    for h in history:
        gemini_contents.append(
            {
                "role": "user" if h["sender"] == "user" else "model",
                "parts": [{"text": h["message"]}],
            }
        )
    extra = user_text or "Zarar rasmi yuborildi."
    if matched_policy:
        extra += f"\n[Topilgan faol polis]: {matched_policy['policy_number']} ({matched_policy['insurance_name']})"
    else:
        extra += "\n[Faol polis topilmadi]"
    if preview_assessment:
        extra += f"\n[Dastlabki AI tahlil]: {json.dumps(preview_assessment, ensure_ascii=False)}"
    gemini_contents.append({"role": "user", "parts": [{"text": extra}]})

    reply_text = await call_gemini(
        system_prompt=BOBUR_SYSTEM_PROMPT,
        contents=gemini_contents,
        json_mode=False,
        temperature=0.3,
    )

    if not reply_text:
        if is_buy_intent:
            reply_text = (
                "Yangi sug'urta sotib olish yoki narxlarni solishtirish uchun Malika AI bo'limiga o'ting. "
                "Men esa baxtsiz hodisa va zararlarni tekshirib, to'lov arizasini ko'rib chiqaman."
            )
        elif not matched_policy:
            reply_text = (
                "Salom! Men Bobur AI. Hozircha sizda faol sug'urta polisi topilmadi. "
                "Avval Malika AI orqali sug'urta rasmiylashtiring, so'ngra zarar rasmini yuborsangiz "
                "uni tekshirib to'lov jarayonini boshlayman."
            )
        elif preview_assessment:
            reply_text = (
                f"Rasmni ko'rib chiqdim ({matched_policy['policy_number']} — {matched_policy['insurance_name']}). "
                f"Dastlabki baho: {format_uzs(preview_assessment['estimated_amount_uzs'])} "
                f"(ishonchlilik: {int(preview_assessment['confidence'] * 100)}%). "
                "To'liq tekshiruv va karta/hamyonga tezkor to'lov uchun 'Ariza yuborish' (/api/claims/submit) tugmasini bosing."
            )
        else:
            reply_text = (
                f"Salom! Men Bobur AI. Sizda faol polis topildi: {matched_policy['policy_number']} "
                f"({matched_policy['insurance_name']}). Hodisa qachon va qanday bo'lganini qisqa yozing "
                "va zarar rasmini yuklang — tizim uni tekshirib natijasini darhol aytadi."
            )

    policy_public = None
    if matched_policy:
        policy_public = {
            "id": matched_policy["id"],
            "policy_number": matched_policy["policy_number"],
            "insurance_code": matched_policy["insurance_code"],
            "insurance_name": matched_policy["insurance_name"],
            "remaining_coverage_uzs": matched_policy["remaining_coverage_uzs"],
            "auto_payout_limit_uzs": matched_policy["auto_payout_limit_uzs"],
        }

    meta = {
        "matched_policy_id": matched_policy["id"] if matched_policy else None,
        "preview_assessment": preview_assessment,
    }
    save_chat_message(
        user_id=user_id,
        session_id=session_id,
        agent_role="bobur",
        sender="assistant",
        message=reply_text,
        meta=meta,
    )

    return {
        "agent_role": "bobur",
        "agent_name": "Bobur AI",
        "reply": reply_text,
        "redirect_to": "malika" if is_buy_intent else None,
        "matched_policy": policy_public,
        "preview_assessment": preview_assessment,
    }


@app.get("/api/chat/bobur/history")
async def bobur_history(
    user_id: str = Query(default="demo_user"),
    session_id: str = Query(default="default"),
    limit: int = Query(default=30, ge=1, le=100),
):
    return {
        "agent_role": "bobur",
        "messages": get_chat_history(user_id, session_id, "bobur", limit=limit),
    }


@app.delete("/api/chat/{agent_role}/history")
async def clear_chat_history(
    agent_role: str,
    user_id: str = Query(default="demo_user"),
    session_id: str = Query(default="default"),
):
    role = validate_agent_role(agent_role)
    with get_db() as conn:
        conn.execute(
            "DELETE FROM chat_messages WHERE user_id = ? AND session_id = ? AND agent_role = ?",
            (user_id, session_id, role),
        )
    return {"cleared": True, "agent_role": role}


# -------------------- ZARAR ARIZASI VA TEZKOR TO'LOV PIPELINE --------------------
@app.post("/api/claims/submit")
async def submit_claim(
    user_id: str = Form(default="demo_user"),
    policy_id: Optional[str] = Form(default=None),
    incident_date: str = Form(default=""),
    description: str = Form(..., min_length=5),
    payout_target: str = Form(default="8600 0000 0000 1234"),
    payout_channel: str = Form(default="humo_demo"),
    files: Optional[List[UploadFile]] = File(default=None),
):
    ensure_user(user_id)
    inc_date_str = (incident_date or today_uz().isoformat()).strip()
    try:
        date.fromisoformat(inc_date_str)
    except ValueError:
        raise HTTPException(status_code=400, detail="incident_date YYYY-MM-DD formatida bo'lishi kerak.")

    # 1-TEKSHIRUV: Faol polisni topish va muddatini tekshirish
    policy: Optional[Dict[str, Any]] = None
    if policy_id and policy_id.strip():
        with get_db() as conn:
            row = conn.execute(
                "SELECT * FROM policies WHERE id = ? AND user_id = ?",
                (policy_id.strip(), user_id),
            ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Ko'rsatilgan polis topilmadi.")
        policy = dict(row)
    else:
        policy = auto_match_policy(user_id, inc_date_str, description)
        if not policy:
            raise HTTPException(
                status_code=400,
                detail="Ushbu sana va hodisa uchun faol sug'urta polisi topilmadi. Avval Malika AI orqali polis oling.",
            )

    if policy["status"] != "active":
        raise HTTPException(status_code=400, detail="Tanlangan polis faol emas.")
    if not (policy["start_date"] <= inc_date_str <= policy["end_date"]):
        raise HTTPException(
            status_code=400,
            detail=f"Hodisa sanasi ({inc_date_str}) polis muddati ({policy['start_date']} — {policy['end_date']}) tashqarisida.",
        )
    if int(policy["remaining_coverage_uzs"]) <= 0:
        raise HTTPException(status_code=400, detail="Bu polis bo'yicha qoplama limiti to'liq ishlatilgan.")

    # Fayllarni yuklash
    saved_files: List[Dict[str, Any]] = []
    if files:
        for f in files[:5]:
            if f and f.filename:
                saved_files.append(await save_upload(f))
    if not saved_files:
        raise HTTPException(status_code=400, detail="Kamida bitta zarar rasmi yoki hujjat yuklang.")

    # 2-TEKSHIRUV: Anti-fraud (rasm dublikati va 30 kunlik chastota)
    fraud_flags: List[str] = []
    duplicate_detected = False
    cutoff_30d = (now_uz() - timedelta(days=30)).isoformat(timespec="seconds")

    with get_db() as conn:
        for up in saved_files:
            dup = conn.execute(
                "SELECT claim_id FROM claim_hashes WHERE sha256 = ?",
                (up["sha256"],),
            ).fetchone()
            if dup:
                duplicate_detected = True
                fraud_flags.append(f"dublikat_rasm:{up['original_name']}")

        recent_auto = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM claims
            WHERE user_id = ? AND status = 'paid_instant' AND created_at >= ?
            """,
            (user_id, cutoff_30d),
        ).fetchone()["cnt"]
        if recent_auto >= MAX_AUTO_CLAIMS_PER_30D:
            fraud_flags.append(f"tezkor_ariza_limiti_oshgan:{recent_auto}")

    # 3-TEKSHIRUV: AI zarar baholash (pul o'tkazish huquqi AI da YO'Q!)
    assessment = await assess_damage_with_ai(
        policy=policy,
        description=description,
        incident_date=inc_date_str,
        uploaded_files=saved_files,
    )
    if assessment.get("visual_fraud_signals"):
        fraud_flags.extend([str(s)[:80] for s in assessment["visual_fraud_signals"]])
    if not assessment.get("is_plausible_match", True):
        fraud_flags.append("hodisa_polisga_mos_emas")

    # 4-TEKSHIRUV: Qat'iy Python to'lov qaror qoidalari
    estimated = int(assessment["estimated_amount_uzs"])
    remaining = int(policy["remaining_coverage_uzs"])
    auto_limit = min(int(policy["auto_payout_limit_uzs"]), AUTO_PAYOUT_GLOBAL_LIMIT)
    confidence = float(assessment["confidence"])

    status = "manual_review"
    approved_amount = 0
    payout_txn_id: Optional[str] = None
    reason = ""

    if duplicate_detected:
        reason = "Yuklangan rasm avval boshqa arizada ishlatilgan — inson mutaxassis tekshiruviga yuborildi."
    elif "hodisa_polisga_mos_emas" in fraud_flags:
        reason = "Hodisa tavsifi/rasmi tanlangan polis shartiga to'liq mos kelmadi — mutaxassis ko'rib chiqadi."
    elif fraud_flags:
        reason = "Qo'shimcha xavfsizlik tekshiruvi talab qilinadi — mutaxassis ko'rib chiqadi."
    elif confidence < 0.65:
        reason = f"Rasm aniqligi yetarli emas ({int(confidence * 100)}%) — mutaxassis qo'shimcha tekshiradi."
    elif estimated <= 0:
        reason = "Zarar summasini avtomatik aniqlab bo'lmadi — mutaxassis baholaydi."
    elif estimated <= auto_limit and estimated <= remaining and assessment["severity"] != "high":
        status = "paid_instant"
        approved_amount = estimated
        payout_txn_id = f"PAY-DEMO-{uuid.uuid4().hex[:8].upper()}"
        reason = (
            f"Barcha tekshiruvlardan o'tdi! {format_uzs(approved_amount)} "
            f"({payout_channel} -> {mask_target(payout_target)}) simulyatsiya qilib o'tkazildi."
        )
    else:
        reason = (
            f"Zarar summasi ({format_uzs(estimated)}) avtomatik tezkor to'lov limitidan "
            f"({format_uzs(auto_limit)}) yuqori yoki murakkab — mutaxassis ko'rib chiqadi."
        )

    claim_id = f"clm_{uuid.uuid4().hex[:12]}"
    claim_number = f"CLM-{today_uz().year}-{secrets.randbelow(899999) + 100000}"
    created_at = now_iso()
    masked = mask_target(payout_target)

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO claims (
                id, claim_number, user_id, policy_id, policy_number, insurance_code,
                incident_date, description, payout_target, payout_channel,
                damage_type, severity, confidence, estimated_amount_uzs,
                approved_amount_uzs, status, decision_reason, fraud_flags_json,
                payout_txn_id, image_paths_json, ai_summary, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                claim_id,
                claim_number,
                user_id,
                policy["id"],
                policy["policy_number"],
                policy["insurance_code"],
                inc_date_str,
                description.strip(),
                masked,
                payout_channel.strip(),
                assessment["damage_type"],
                assessment["severity"],
                confidence,
                estimated,
                approved_amount,
                status,
                reason,
                json.dumps(fraud_flags, ensure_ascii=False),
                payout_txn_id,
                json.dumps([u["stored_name"] for u in saved_files], ensure_ascii=False),
                assessment["summary_uz"],
                created_at,
            ),
        )

        # Dublikat bo'lmagan rasm hashlarini saqlash
        for up in saved_files:
            conn.execute(
                """
                INSERT OR IGNORE INTO claim_hashes (sha256, claim_id, user_id, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (up["sha256"], claim_id, user_id, created_at),
            )

        if status == "paid_instant" and approved_amount > 0:
            conn.execute(
                """
                UPDATE policies
                SET remaining_coverage_uzs = MAX(0, remaining_coverage_uzs - ?)
                WHERE id = ?
                """,
                (approved_amount, policy["id"]),
            )

    return {
        "claim_id": claim_id,
        "claim_number": claim_number,
        "status": status,
        "mode": "demo_payout_simulation",
        "policy_number": policy["policy_number"],
        "insurance_name": policy["insurance_name"],
        "damage_assessment": assessment,
        "estimated_amount_formatted": format_uzs(estimated),
        "approved_amount_uzs": approved_amount,
        "approved_amount_formatted": format_uzs(approved_amount),
        "payout_channel": payout_channel,
        "payout_target_masked": masked,
        "payout_txn_id": payout_txn_id,
        "fraud_flags": fraud_flags,
        "decision_reason": reason,
    }


@app.get("/api/claims")
async def list_claims(user_id: str = Query(default="demo_user")):
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM claims WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()

    claims = []
    for r in rows:
        d = dict(r)
        d.pop("image_paths_json", None)
        try:
            d["fraud_flags"] = json.loads(d.pop("fraud_flags_json", "[]"))
        except json.JSONDecodeError:
            d["fraud_flags"] = []
        d["estimated_amount_formatted"] = format_uzs(d["estimated_amount_uzs"])
        d["approved_amount_formatted"] = format_uzs(d["approved_amount_uzs"])
        claims.append(d)
    return {"user_id": user_id, "count": len(claims), "claims": claims}


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("server:app", host="0.0.0.0", port=port, reload=True)