#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
عيون (Eyoun) — مساعد صوتي عربي على ويندوز.
مصمم لوفيق: كفيف، من غير إيدين، كل التعامل بالصوت.

الأوامر الأساسية:
  اكتب ...        → يملي ويكتب في المكان اللي المؤشر فيه
  اقرا الشاشة     → يقرا نص النافذة الحالية
  افتح <برنامج>   → يفتح البرنامج بالاسم
  الساعة كام     → الوقت والتاريخ
  اسكت            → يوقف الكلام
  اقفل عيون      → يقفل البرنامج
"""

import base64
import hashlib
import json
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import urllib.request
import threading
import time
from difflib import SequenceMatcher
import traceback
import wave
from datetime import datetime
from pathlib import Path

APP_NAME = "عيون"
VERSION = "0.9.2"
IS_WIN = sys.platform.startswith("win")

if IS_WIN:
    _base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Eyoun"
else:
    _base = Path.home() / ".eyoun"
APP_DIR = _base
LOG_PATH = APP_DIR / "eyoun.log"
CONFIG_PATH = APP_DIR / "config.json"
CACHE_DIR = APP_DIR / "tts_cache"

DEFAULT_CONFIG = {
    "gemini_key": "",
    "gemini_model": "",
    "privacy_mode": False,
    "gemini_notice_done": False,
    "chat_enabled": True,
    "voice": "ar-EG-SalmaNeural",
    "rate": "+0%",
    "volume": "+0%",
    "pitch": "+0Hz",
    "asr_language": "ar-EG",
    "asr_engine": "google",
    "tts_engine": "edge",
    "type_method": "clipboard",
    "wake_word": "",
    "silence_ms": 700,
    "max_utterance_s": 20,
    "min_utterance_s": 0.35,
    "vad_multiplier": 3.0,
    "vad_min_rms": 160,
    "screen_max_chars": 2500,
    "speak_greeting": True,
    "output_gate": True,
    "autostart": True,
    "echo_unknown": True,
    "max_command_words": 8,
    "auto_update": True,
    "update_check_hours": 6,
    "startup_delay_s": 6,
}

# ---------------------------------------------------------------- logging

_log_lock = threading.Lock()


KEY_SCRUB_RE = re.compile(r"(?:AIza[0-9A-Za-z_\-]{10,}|AQ\.[0-9A-Za-z_.\-]{16,})")


def scrub(text):
    """ممنوع أي مفتاح يتكتب في اللوج."""
    try:
        return KEY_SCRUB_RE.sub("AIza***", str(text))
    except Exception:
        return str(text)


def log(msg):
    line = "[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), scrub(msg))
    with _log_lock:
        try:
            APP_DIR.mkdir(parents=True, exist_ok=True)
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
        try:
            if sys.stdout is not None:
                print(line, flush=True)
        except Exception:
            pass


def scrub_log_file():
    """بيمسح أي مفتاح اتكتب في اللوج بالغلط."""
    try:
        if not LOG_PATH.is_file():
            return
        raw = LOG_PATH.read_text(encoding="utf-8", errors="replace")
        clean = scrub(raw)
        if clean != raw:
            LOG_PATH.write_text(clean, encoding="utf-8")
    except Exception:
        pass


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    for path in (CONFIG_PATH, Path(__file__).with_name("config.json")):
        try:
            if path.is_file():
                with open(path, "r", encoding="utf-8") as f:
                    cfg.update(json.load(f))
                break
        except Exception as e:
            log("config read failed %s: %s" % (path, e))
    return cfg


def save_config(cfg):
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        if IS_WIN:
            try:
                user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
                if user:
                    subprocess.run(["icacls", str(CONFIG_PATH), "/inheritance:r",
                                    "/grant:r", "%s:F" % user],
                                   capture_output=True, timeout=15)
            except Exception as e:
                log("config lock failed: %s" % e)
    except Exception as e:
        log("config save failed: %s" % e)


# ---------------------------------------------------------------- Arabic text

TASHKEEL_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def normalize_ar(text):
    """تطبيع النص العربي: توحيد الهمزات والتاء المربوطة والياء، شيل التشكيل."""
    if not text:
        return ""
    t = text.translate(AR_DIGITS)
    t = TASHKEEL_RE.sub("", t)
    for a, b in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ٱ", "ا"), ("ى", "ي"),
                 ("ة", "ه"), ("ؤ", "و"), ("ئ", "ي"), ("ء", "")):
        t = t.replace(a, b)
    t = t.replace("ـ", "")
    t = t.replace("؟", " ").replace("،", " ").replace("؛", " ").replace("٪", " ")
    t = t.replace("«", " ").replace("»", " ").replace("ـ", " ")
    t = re.sub(r"[^\w\s\u0600-\u06FF]", " ", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip().lower()


def strip_al(word):
    w = word
    while w.startswith("ال") and len(w) > 3:
        w = w[2:]
    return w

FEM_WORDS = {
    "افتحي": "افتح", "شغلي": "شغل", "اقفلي": "اقفل", "اغلقي": "اغلق", "اضغطي": "اضغط",
    "دوسي": "دوس", "كبري": "كبر", "صغري": "صغر", "رجعي": "رجع", "روحي": "روح",
    "اعملي": "اعمل", "قولي": "قول", "كملي": "كمل", "سجلي": "سجل", "امسحي": "امسح",
    "سكري": "سكر", "عيدي": "عيد", "بدلي": "بدل", "غيري": "غير", "جربي": "جرب",
    "شوفي": "شوف", "هاتي": "هات", "املاي": "املا", "بطلي": "بطل", "وقفي": "وقف",
    "اقطعي": "اقطع", "اكتبي": "اكتب", "اقري": "اقرا", "اقراي": "اقرا", "كلميني": "كلمني",
    "قوللي": "قول", "قفلي": "اقفل", "طفي": "اطفي", "اطفيء": "اطفي", "سمعيني": "اسمعني",
    "تفتحي": "افتح", "تشغلي": "شغل", "تقفلي": "اقفل", "تقولي": "قول", "تعملي": "اعمل",
    "تكبري": "كبر", "تصغري": "صغر", "تضغطي": "اضغط", "تدوسي": "دوس", "تقري": "اقرا",
    "تكتبي": "اكتب", "تسجلي": "سجل", "تكلميني": "كلمني", "تحولي": "حول", "تعمليل": "اعمل",
    "اقفليها": "اقفلها", "تقفليها": "اقفلها", "افتحيلي": "افتح لي", "افتحلي": "افتح لي",
    "شغليلي": "شغل لي", "شغيلي": "شغل لي", "ناديلي": "نادي لي", "هاتيلي": "هات لي",
}

VERB_CANON = ("اسكت", "افتح", "فتح", "اقفل", "قفل", "اغلق", "كمل", "وقف", "اقرا", "قول",
              "خد", "روح", "سيب", "خليك", "خلي", "شغل", "اضغط", "دوس", "كبر", "صغر", "رجع",
              "نادي", "هات", "املا", "سجل", "امسح", "اكتب", "جرب", "اختبر", "بطل", "اقطع",
              "عيد", "بدل", "غير", "شوف", "اعمل", "اطفي", "سكر", "حول", "كلم", "ركز", "فكر",
              "ساعد", "علم", "دور", "نزل", "اطلع", "قوم", "افصل", "وصل", "سمع", "اسمع", "حط",
              "شيل", "انزل", "رجع", "واصل", "كمل", "استنى", "ابدا", "حدث", "عرض", "خفي",
              "كرر", "اخرج", "سامح", "جرب", "حاول", "سكت", "قيف", "بحث", "صوت", "كتم",
              "تراجع", "امسح", "اقرا")


def _build_verb_map():
    m = {}
    for v in VERB_CANON:
        m[v] = v
        for pre in ("", "ت", "ي", "ن", "ا"):
            for suf in ("", "ي", "ين", "وا", "و", "ت", "تي", "تو", "ه", "ها"):
                m[pre + v + suf] = v
    return m


VERB_VARIANTS = _build_verb_map()
FEM_WORDS.update(VERB_VARIANTS)

FILLERS = ("لو سمحتي", "لو سمحت", "من فضلك", "بليز", "please", "يا عيون", "يا عيوني",
           "يا حبيبتي", "يا غاليه", "يا غالية", "ممكن", "بقى", "بقي", "كده", "دلوقتي",
           "طب", "يا", "بس")


def fem_normalize(text):
    """نسخة من النص بأفعال المؤنث محوّلة للمذكر (عشان المطابقة المرنة)."""
    words = [FEM_WORDS.get(w, w) for w in (text or "").split()]
    return " ".join(words)


def clean_fillers(text):
    t = text or ""
    for f in FILLERS:
        if f == "بس" and t.strip() in ("بس", "بس كده"):
            continue
        t = re.sub(r"(?<!\w)" + re.escape(f) + r"(?!\w)", " ", t)
    t = re.sub(r"\s+([،,.!؟:;])", r"\1", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t or (text or "").strip()


def contains_any(text, words):
    t2 = fem_normalize(text)
    for w in words:
        cw = fem_normalize(normalize_ar(w))
        if w in text or cw in t2 or (cw and cw in text):
            return True
    return False


def extract_after_verb(text, verbs):
    t = fem_normalize(text)
    best = None
    for v in verbs:
        for cand in {v, fem_normalize(normalize_ar(v))}:
            if not cand:
                continue
            i = t.find(cand)
            if i >= 0 and (best is None or i < best[0]):
                best = (i, cand)
    if best is None:
        return ""
    rest = t[best[0] + len(best[1]):].strip()
    rest = re.sub(r"^(?:يلي|يلى|لي|لى|علي|على|بس)\s+", "", rest)
    return rest.strip()


# ---------------------------------------------------------------- الحافظة

def clip_get():
    """نص الحافظة، أو فراغ لو مفيش."""
    try:
        import pyperclip
        return (pyperclip.paste() or "").strip()
    except Exception as e:
        log("clipboard read failed: %s" % e)
        return ""


def save_clipboard(text):
    """يحفظ نص الحافظة في ملف نصي ويرجع مساره."""
    try:
        base = None
        if IS_WIN:
            base = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Documents"
            if not base.is_dir():
                base = Path(os.environ.get("USERPROFILE", str(Path.home())))
        if base is None or not base.is_dir():
            base = APP_DIR
        name = "eyoun-clipboard-%s.txt" % datetime.now().strftime("%Y%m%d-%H%M%S")
        path = base / name
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return str(path)
    except Exception as e:
        log("save clipboard failed: %s" % e)
        return ""


# ---------------------------------------------------------------- مطابقة متسامحة

FUZZY_COMMANDS = (
    "الساعة كام", "التاريخ النهارده", "اقرا الشاشة", "اقرا اللي كتبت",
    "اقرا الحافظة", "الحافظة فيها ايه", "اكتبي اللي في الحافظة",
    "احفظي اللي في الحافظة في ملف",
    "ابدأي الإملاء", "وقفي الإملاء", "خلص", "اسكتي", "اقفلي عيون",
    "اقفلي النافذة", "كبري النافذة", "صغري النافذة", "بدلي للنافذة التانية",
    "روحي للديسكتوب", "اقفلي الكمبيوتر", "اعملي ريستارت", "سكون",
    "اقفلي الشاشة", "تسجيل خروج",
    "علي الصوت", "وطي الصوت", "اكتمي", "شغلي الصوت", "الصوت كام",
    "افتحي كروم", "اقفلي كروم", "افتحي يوتيوب", "شغلي فيديو عن",
    "اقري الفيديوهات", "وقفي الفيديو", "كملي الفيديو",
    "ابحثي في جوجل عن", "ابحثي في يوتيوب عن",
    "افتحي مجلد التنزيلات", "افتحي مجلد المستندات", "افتحي مجلد سطح المكتب",
    "دوري على ملف اسمه", "مواصفات الجهاز", "اختبر الميكروفون",
    "مساعده", "مساعده كاملة", "افتحي نافذة الكتابة", "اقري النافذة",
    "امسحي النافذة", "تراجعي", "امسحي",
    "إيه اللي سمعتيه", "الحافظة فيها ايه", "وضع الخصوصية", "شغلي جيميني",
    "حطي مفتاح جيميني", "اقري المفتاح من الحافظة", "إزيك", "مين عملك",
    "إيه نسختك", "حدثي نفسك",
)


def fuzzy_best(text, min_ratio=0.78, max_words=6):
    """أقرب أمر معروف للنص اللي اتسمع. بيرجع (الأمر، نسبة التشابه) أو None."""
    t = fem_normalize(normalize_ar(text)).strip()
    if not t:
        return None
    words = t.split()
    if len(words) > max_words:
        return None
    best = (None, 0.0)
    for phrase in FUZZY_COMMANDS:
        p = fem_normalize(normalize_ar(phrase)).strip()
        if not p:
            continue
        # الأمر موجود جوه الجملة زي ما هو
        if p == t:
            return (phrase, 1.0)
        if len(p.split()) >= 2 and p in t:
            return (phrase, 0.97)
        r = SequenceMatcher(None, t, p).ratio()
        if r > best[1]:
            best = (phrase, r)
    if best[1] >= min_ratio:
        return best
    return None


# ---------------------------------------------------------------- numbers

_ONES = ["صفر", "واحد", "اتنين", "تلاتة", "أربعة", "خمسة", "ستة", "سبعة", "تمانية", "تسعة"]
_TEENS = ["عشرة", "حداشر", "اتناشر", "تلاتاشر", "أربعتاشر", "خمستاشر", "ستاشر",
          "سبعتاشر", "تمنتاشر", "تسعتاشر"]
_TENS = ["", "عشرة", "عشرين", "تلاتين", "أربعين", "خمسين", "ستين", "سبعين", "تمانين", "تسعين"]
_HUNDREDS = ["", "مية", "ميتين", "تلتمية", "أربعمية", "خمسمية", "ستمية", "سبعمية",
             "تمنممية", "تسعمية"]


def ar_num(n):
    """رقم بالعامية المصرية."""
    n = int(n)
    if n < 0:
        return "سالب " + ar_num(-n)
    if n < 10:
        return _ONES[n]
    if n < 20:
        return _TEENS[n - 10]
    if n < 100:
        t, o = divmod(n, 10)
        return (_ONES[o] + " و" + _TENS[t]) if o else _TENS[t]
    if n < 1000:
        h, r = divmod(n, 100)
        return _HUNDREDS[h] + (" و" + ar_num(r) if r else "")
    if n < 10000:
        th, r = divmod(n, 1000)
        if th == 1:
            head = "ألف"
        elif th == 2:
            head = "ألفين"
        else:
            head = ar_num(th) + " آلاف"
        return head + (" و" + ar_num(r) if r else "")
    return str(n)


_WEEKDAYS = ["الاتنين", "التلات", "الأربع", "الخميس", "الجمعة", "السبت", "الحد"]
_MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس",
           "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]


def time_words(now=None):
    now = now or datetime.now()
    h, m = now.hour, now.minute
    if 4 <= h < 12:
        period = "الصبح"
    elif 12 <= h < 17:
        period = "بعد الضهر"
    elif 17 <= h < 21:
        period = "بالليل"
    else:
        period = "بالليل"
    h12 = h % 12 or 12
    if m == 0:
        minute = ""
    elif m == 15:
        minute = " و ربع"
    elif m == 30:
        minute = " و نص"
    elif m == 45:
        minute = " إلا ربع"
        h12 = h12 % 12 + 1
    elif m == 1:
        minute = " و دقيقة"
    elif m == 2:
        minute = " و دقيقتين"
    elif 3 <= m <= 10:
        minute = " و " + ar_num(m) + " دقايق"
    else:
        minute = " و " + ar_num(m) + " دقيقة"
    return "الساعة دلوقتي %s%s %s" % (ar_num(h12), minute, period)


def date_words(now=None):
    now = now or datetime.now()
    wd = _WEEKDAYS[now.weekday()]
    mon = _MONTHS[now.month - 1]
    return "النهارده %s %s %s، سنة %s" % (wd, ar_num(now.day), mon, ar_num(now.year))


# التقويم الهجري (حسابي تقريبي، ممكن يفرق يوم)
def hijri_words(now=None):
    now = now or datetime.now()
    y, m, d = now.year, now.month, now.day
    if m < 3:
        y -= 1
        m += 12
    a = int(y / 100)
    b = 2 - a + int(a / 4)
    if y > 1582 or (y == 1582 and (m > 10 or (m == 10 and d >= 15))):
        jd = int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + b - 1524.5
    else:
        jd = int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d - 1524.5
    jd = int(jd) + 0.5
    l0 = int(jd) - 1948440 + 10632
    n = int((l0 - 1) / 10631)
    l0 = l0 - 10631 * n + 354
    j = int((10985 - l0) / 5316) * int((50 * l0) / 17719) + int(l0 / 5670) * int((43 * l0) / 15238)
    l0 = l0 - int((30 - j) / 15) * int((17719 * j) / 50) - int(j / 16) * int((15238 * j) / 43) + 29
    hm = int((24 * l0) / 709)
    hd = l0 - int((709 * hm) / 24)
    hy = 30 * n + j - 30
    hmonths = ["محرم", "صفر", "ربيع الأول", "ربيع التاني", "جمادى الأولى", "جمادى التانية",
               "رجب", "شعبان", "رمضان", "شوال", "ذو القعدة", "ذو الحجة"]
    if 1 <= hm <= 12:
        return "والهجري تقريباً %s %s %s" % (ar_num(hd), hmonths[hm - 1], ar_num(hy))
    return ""


# ---------------------------------------------------------------- Windows input

if IS_WIN:
    import ctypes
    from ctypes import wintypes

    ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                    ("wParamH", wintypes.WORD)]

    class _INPUTunion(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", _INPUTunion)]

    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004
    INPUT_KEYBOARD = 1

    def _send_inputs(events):
        n = len(events)
        if not n:
            return
        arr = (INPUT * n)(*events)
        ctypes.windll.user32.SendInput(n, arr, ctypes.sizeof(INPUT))

    def _kbd_unicode(ch):
        code = ord(ch)
        down = INPUT(type=INPUT_KEYBOARD, union=_INPUTunion(
            ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, 0)))
        up = INPUT(type=INPUT_KEYBOARD, union=_INPUTunion(
            ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)))
        return [down, up]

    def _kbd_vk(vk, up=False):
        flags = KEYEVENTF_KEYUP if up else 0
        return INPUT(type=INPUT_KEYBOARD, union=_INPUTunion(ki=KEYBDINPUT(vk, 0, flags, 0, 0)))

    VK_BACK = 0x08
    VK_RETURN = 0x0D
    VK_CTRL = 0x11
    VK_V = 0x56
    VK_Z = 0x5A
    VK_HOME = 0x24
    VK_SHIFT = 0x10
    VK_END = 0x23
    VK_DELETE = 0x2E
    VK_MENU = 0x12
    VK_F4 = 0x73
    VK_TAB = 0x09
    VK_LWIN = 0x5B
    VK_UP = 0x26
    VK_DOWN = 0x28
    VK_ESC = 0x1B
    VK_SPACE = 0x20

    def send_unicode(text):
        """كتابة النص حرف حرف عن طريق SendInput (بيخلي NVDA يقرا الحروف)."""
        events = []
        for ch in text:
            if ch == "\n":
                events.append(_kbd_vk(VK_RETURN))
                events.append(_kbd_vk(VK_RETURN, True))
            elif ch == "\t":
                events.append(_kbd_vk(0x09))
                events.append(_kbd_vk(0x09, True))
            else:
                events.extend(_kbd_unicode(ch))
        for i in range(0, len(events), 40):
            _send_inputs(events[i:i + 40])
            time.sleep(0.01)

    def send_combo(mods, vk):
        events = [_kbd_vk(m) for m in mods] + [_kbd_vk(vk), _kbd_vk(vk, True)]
        events += [_kbd_vk(m, True) for m in reversed(mods)]
        _send_inputs(events)

    def send_key(vk):
        _send_inputs([_kbd_vk(vk), _kbd_vk(vk, True)])

    def get_foreground_title():
        try:
            hwnd = ctypes.windll.user32.GetForegroundWindow()
            n = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            ctypes.windll.user32.GetWindowTextW(hwnd, buf, n + 1)
            return buf.value
        except Exception:
            return ""

    _tls = threading.local()

    def com_init():
        """تهيئة COM في الثريد الحالي (لازم قبل أي حاجة صوتية أو UIA)."""
        try:
            import comtypes
            comtypes.CoInitialize()
        except Exception:
            pass

    def _meter():
        m = getattr(_tls, "meter", "unset")
        if m != "unset":
            return m
        m = None
        try:
            from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
            from comtypes import CLSCTX_ALL
            from ctypes import cast, POINTER
            dev = AudioUtilities.GetSpeakers()
            iface = dev.Activate(IAudioMeterInformation._iid_, CLSCTX_ALL, None)
            m = cast(iface, POINTER(IAudioMeterInformation))
        except Exception as e:
            log("output meter unavailable: %s" % e)
        _tls.meter = m
        return m

    def output_peak():
        """أعلى مستوى صوت خارج من السماعة دلوقتي (لمعرفة إن NVDA أو صوت تاني بيتكلم)."""
        m = _meter()
        if m is None:
            return 0.0
        try:
            return float(m.GetPeakValue())
        except Exception:
            return 0.0
else:  # غير ويندوز: بدائل بسيطة عشان الاختبارات
    VK_BACK = 0x08
    VK_RETURN = 0x0D
    VK_CTRL = 0x11
    VK_V = 0x56
    VK_Z = 0x5A
    VK_HOME = 0x24
    VK_SHIFT = 0x10
    VK_END = 0x23
    VK_DELETE = 0x2E
    VK_MENU = 0x12
    VK_F4 = 0x73
    VK_TAB = 0x09
    VK_LWIN = 0x5B
    VK_UP = 0x26
    VK_DOWN = 0x28
    VK_ESC = 0x1B
    VK_SPACE = 0x20

    def send_unicode(text):
        raise RuntimeError("غير مدعوم على غير ويندوز")

    def send_combo(mods, vk):
        raise RuntimeError("غير مدعوم على غير ويندوز")

    def send_key(vk):
        raise RuntimeError("غير مدعوم على غير ويندوز")

    def com_init():
        pass

    def get_foreground_title():
        return ""

    def output_peak():
        return 0.0


# ---------------------------------------------------------------- الكتابة

class Typer(object):
    def __init__(self, cfg):
        self.cfg = cfg

    def type_text(self, text):
        if not text:
            return
        method = self.cfg.get("type_method", "clipboard")
        if method == "unicode":
            try:
                send_unicode(text)
                return
            except Exception as e:
                log("unicode typing failed: %s" % e)
        try:
            import pyperclip
            old = None
            try:
                old = pyperclip.paste()
            except Exception:
                old = None
            pyperclip.copy(text)
            time.sleep(0.08)
            send_combo([VK_CTRL], VK_V)
            time.sleep(0.45)
            if old is not None:
                try:
                    pyperclip.copy(old)
                except Exception:
                    pass
        except Exception as e:
            log("clipboard typing failed: %s" % e)
            send_unicode(text)

    def backspace(self, n=1):
        for _ in range(max(1, min(int(n), 200))):
            send_key(VK_BACK)
            time.sleep(0.02)

    def backspace_word(self, n=1):
        for _ in range(max(1, min(int(n), 50))):
            send_combo([VK_CTRL], VK_BACK)
            time.sleep(0.02)

    def undo(self):
        send_combo([VK_CTRL], VK_Z)

    def enter(self):
        send_key(VK_RETURN)


# ---------------------------------------------------------------- الكلام (TTS)

def _ps_run(script):
    """تشغيل سطر PowerShell بطريقة آمنة للعربي (EncodedCommand)."""
    b64 = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    creation = 0x08000000 if IS_WIN else 0
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                           "-EncodedCommand", b64],
                          capture_output=True, creationflags=creation, timeout=120)


def sapi_speak(text, rate=0):
    """كلام بديل من غير إنترنت عن طريق صوت ويندوز (System.Speech)."""
    if not IS_WIN:
        log("SAPI: %s" % text)
        return
    tmp = APP_DIR / "say.txt"
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
    except Exception as e:
        log("sapi tmp write failed: %s" % e)
        return
    p = str(tmp).replace("'", "''")
    script = (
        "$ErrorActionPreference='Stop';"
        "Add-Type -AssemblyName System.Speech;"
        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$s.Rate=%d;"
        "$ar=@($s.GetInstalledVoices()|Where-Object {$_.VoiceInfo.Culture.Name -like 'ar*'});"
        "if($ar.Count -gt 0){$s.SelectVoice($ar[0].VoiceInfo.Name)};"
        "$t=Get-Content -Raw -Encoding UTF8 '%s';"
        "$s.Speak($t);" % (int(rate), p)
    )
    try:
        _ps_run(script)
    except Exception as e:
        log("sapi speak failed: %s" % e)


def speak_blocking_simple(text):
    """كلام فوري من غير أي مكتبات — للرسائل الحرجة قبل تشغيل البرنامج."""
    sapi_speak(text)


class Speaker(threading.Thread):
    """طابور كلام: بيستنى سكوت السماعة (NVDA) قبل ما يتكلم، وبيوقف فورًا لو اتقال «اسكتي»."""

    def __init__(self, cfg):
        threading.Thread.__init__(self, name="speaker", daemon=True)
        self.cfg = cfg
        self.speaking = threading.Event()
        self._stop = threading.Event()
        self._abort = threading.Event()
        self._cv = threading.Condition()
        self._items = []
        self._current = None
        self._interrupted = None
        self.last_text = ""
        self._sd = None

    # ---- الطابور
    def say(self, text, clear=False, front=False):
        text = (text or "").strip()
        if not text:
            return
        with self._cv:
            if clear:
                self._items = []
                self._interrupted = None
                self._abort.set()
            if front:
                self._items.insert(0, text)
            else:
                self._items.append(text)
            self.last_text = text
            self._cv.notify_all()

    def say_many(self, parts):
        for p in parts:
            self.say(p)

    def _next(self):
        with self._cv:
            while not self._items and not self._stop.is_set():
                self._cv.wait(0.3)
            if self._stop.is_set():
                return None
            return self._items.pop(0)

    def clear(self):
        """يوقف الكلام فورًا ويفضّي الطابور."""
        with self._cv:
            self._items = []
            self._interrupted = None
            self._abort.set()
            self._cv.notify_all()
        self._stop_playback()

    def interrupt_for_barge(self):
        """حد اتكلم فوقها: نوقف حالًا ونحتفظ بالجملة عشان نكمّلها لو الأمر مش «اسكت»."""
        with self._cv:
            self._interrupted = self._current
            self._items = []
            self._abort.set()
            self._cv.notify_all()
        self._stop_playback()

    def resume_interrupted(self):
        with self._cv:
            txt = self._interrupted
            self._interrupted = None
            if txt:
                self._items.insert(0, txt)
                self._cv.notify_all()
        return bool(txt)

    def busy(self):
        with self._cv:
            queued = bool(self._items)
        return self.speaking.is_set() or queued

    def _stop_playback(self):
        try:
            if self._sd is not None:
                self._sd.stop()
        except Exception:
            pass

    # ---- helpers
    def _quiet_before_speaking(self, max_wait=25.0):
        if not self.cfg.get("output_gate", True):
            return
        t0 = time.time()
        while time.time() - t0 < max_wait:
            if self._abort.is_set():
                return
            if output_peak() < 0.004:
                time.sleep(0.15)
                if output_peak() < 0.004:
                    return
            time.sleep(0.1)

    def _play_pcm(self, samples, rate):
        import sounddevice as sd
        import numpy as np
        self._sd = sd
        arr = np.array(samples, dtype=np.int16)
        sd.play(arr, rate)
        try:
            sd.wait()
        except Exception:
            pass

    def _synthesize(self, text):
        """ملف mp3 من edge-tts (مع كاش)."""
        key = hashlib.sha1(("%s|%s|%s|%s" % (self.cfg.get("voice"), self.cfg.get("rate"),
                                            self.cfg.get("volume"), text)).encode("utf-8")).hexdigest()
        path = CACHE_DIR / (key + ".mp3")
        if path.is_file() and path.stat().st_size > 500:
            return path
        import asyncio
        import edge_tts

        async def gen():
            comm = edge_tts.Communicate(text, self.cfg.get("voice", "ar-EG-SalmaNeural"),
                                        rate=self.cfg.get("rate", "+0%"),
                                        volume=self.cfg.get("volume", "+0%"),
                                        pitch=self.cfg.get("pitch", "+0Hz"))
            await comm.save(str(path))

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        asyncio.run(gen())
        if path.is_file() and path.stat().st_size > 500:
            return path
        raise RuntimeError("edge-tts produced no audio")

    def _speak_online(self, text):
        import miniaudio
        path = self._synthesize(text)
        if self._abort.is_set():
            return
        dec = miniaudio.decode_file(str(path), output_format=miniaudio.SampleFormat.SIGNED16,
                                    nchannels=1, sample_rate=24000)
        if self._abort.is_set():
            return
        self._play_pcm(dec.samples, dec.sample_rate)

    def _speak_text(self, text):
        engine = self.cfg.get("tts_engine", "edge")
        if engine == "edge":
            for attempt in (1, 2):
                try:
                    self._speak_online(text)
                    return
                except Exception as e:
                    log("edge-tts attempt %d failed (%s)" % (attempt, e))
                    if attempt == 1:
                        time.sleep(2.0)
            log("edge-tts failed twice → SAPI fallback")
        sapi_speak(text)

    # ---- thread
    def run(self):
        if IS_WIN:
            com_init()
        log("speaker started")
        while not self._stop.is_set():
            text = self._next()
            if text is None:
                break
            self._abort.clear()
            self._current = text
            self.speaking.set()
            try:
                self._quiet_before_speaking()
                if not self._abort.is_set():
                    self._speak_text(text)
            except Exception:
                log("speak error: %s" % traceback.format_exc())
            finally:
                self._current = None
                self.speaking.clear()

    def shutdown(self):
        self._stop.set()
        with self._cv:
            self._items = []
            self._cv.notify_all()
        self._abort.set()
        self._stop_playback()


# ---------------------------------------------------------------- السماع (VAD)

SAMPLE_RATE = 16000
BLOCK_MS = 30
BLOCK = int(SAMPLE_RATE * BLOCK_MS / 1000)


class Listener(threading.Thread):
    """بيسمع دايمًا، وبيقطع الكلام لما حد يتكلم، ومش بيسمع وهو أو NVDA بيتكلموا."""

    def __init__(self, cfg, speaker, out_queue):
        threading.Thread.__init__(self, name="listener", daemon=True)
        self.cfg = cfg
        self.speaker = speaker
        self.out = out_queue
        self._stop = threading.Event()
        self.threshold = float(cfg.get("vad_min_rms", 220))
        self.noise = 0.0
        self.running = False

    def shutdown(self):
        self._stop.set()

    def _calibrate(self, stream, np):
        vals = []
        for _ in range(25):
            data, _ = stream.read(BLOCK)
            vals.append(float(np.sqrt(np.mean(np.square(data.astype(np.float32))))))
        vals.sort()
        self.noise = vals[len(vals) // 2] if vals else 0.0
        mult = float(self.cfg.get("vad_multiplier", 3.0))
        self.threshold = max(float(self.cfg.get("vad_min_rms", 220)), self.noise * mult)
        log("mic calibration: noise=%.0f threshold=%.0f" % (self.noise, self.threshold))

    def _capture_snippet(self, stream, np, max_s=5.0, silence_ms=600):
        """بياخد اللي اتقال فوق الكلام لحد ما يسكت."""
        buf = []
        silent = 0
        need = max(3, int(silence_ms / BLOCK_MS))
        t0 = time.time()
        while time.time() - t0 < max_s:
            try:
                d, _ = stream.read(BLOCK)
            except Exception:
                break
            buf.append(d.copy())
            rms = float(np.sqrt(np.mean(np.square(d.astype(np.float32)))))
            silent = silent + 1 if rms <= self.threshold else 0
            if silent >= need and len(buf) > 5:
                break
        return b"".join(b.tobytes() for b in buf) if buf else b""

    def run(self):
        if IS_WIN:
            com_init()
        try:
            import numpy as np
            import sounddevice as sd
        except Exception as e:
            log("listener disabled, missing audio libs: %s" % e)
            return
        silence_blocks = int(float(self.cfg.get("silence_ms", 700)) / BLOCK_MS)
        max_blocks = int(float(self.cfg.get("max_utterance_s", 20)) * 1000 / BLOCK_MS)
        min_bytes = int(float(self.cfg.get("min_utterance_s", 0.35)) * SAMPLE_RATE) * 2
        gate = bool(self.cfg.get("output_gate", True))
        try:
            stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                                    blocksize=BLOCK)
            stream.start()
        except Exception as e:
            log("cannot open microphone: %s" % e)
            self.speaker.say("مش قادرة أفتح الميكروفون. اتأكد إنه متوصل.")
            return
        self.running = True
        self._calibrate(stream, np)
        log("listener started")
        speech = False
        buf = []
        silence_run = 0
        quiet_since = time.time()
        last_heard = time.time()
        blocked_since = None
        barge_hits = 0
        self._echo_ema = None
        while not self._stop.is_set():
            try:
                data, overflow = stream.read(BLOCK)
            except Exception as e:
                log("mic read error: %s" % e)
                time.sleep(0.3)
                continue
            now = time.time()
            # لو هي بتتكلم: نسمع خفيف عشان «اسكتي» توقفها فورًا
            if self.speaker.speaking.is_set():
                rms_now = float(np.sqrt(np.mean(np.square(data.astype(np.float32)))))
                if self._echo_ema is None:
                    self._echo_ema = rms_now
                elif rms_now < self._echo_ema * 1.8:
                    self._echo_ema = 0.9 * self._echo_ema + 0.1 * rms_now
                if rms_now > max(self._echo_ema * 2.2, self.threshold * 1.2, 500):
                    barge_hits += 1
                else:
                    barge_hits = 0
                if barge_hits >= 5:
                    barge_hits = 0
                    log("barge-in detected (rms %.0f vs echo %.0f)" % (rms_now, self._echo_ema))
                    self.speaker.interrupt_for_barge()
                    snippet = self._capture_snippet(stream, np)
                    if snippet:
                        self.out.put((snippet, True))
                    speech = False
                    buf = []
                    quiet_since = time.time()
                    continue
                continue
            else:
                self._echo_ema = None
                barge_hits = 0

            blocked = gate and output_peak() > 0.004
            if blocked:
                if blocked_since is None:
                    blocked_since = now
                elif now - blocked_since > 45:
                    # الصوت الخارجي مش بيسكت (موسيقى مثلاً) — منمنعش السماع للأبد
                    blocked = False
                    blocked_since = None
            else:
                blocked_since = None
            if blocked:
                if speech:
                    speech = False
                    buf = []
                silence_run = 0
                quiet_since = now
                continue
            if now - quiet_since < 0.25:      # هدنة بعد أي صوت خارج
                silence_run = 0
                continue
            rms = float(np.sqrt(np.mean(np.square(data.astype(np.float32)))))
            if rms > self.threshold:
                if not speech:
                    speech = True
                    buf = []
                buf.append(data.copy())
                silence_run = 0
            elif speech:
                buf.append(data.copy())
                silence_run += 1
            if speech and (silence_run >= silence_blocks or len(buf) >= max_blocks):
                pcm = b"".join(b.tobytes() for b in buf)
                speech = False
                buf = []
                silence_run = 0
                if len(pcm) >= min_bytes:
                    self.out.put((pcm, False))
                    last_heard = time.time()
            # لو مسمعناش كلام مدة طويلة، نوطّي الحساسية شوية
            if now - last_heard > 120 and self.threshold > 90:
                self.threshold = max(90.0, self.threshold * 0.8)
                last_heard = now
                log("no speech for a while → threshold lowered to %.0f" % self.threshold)
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass
        self.running = False
        log("listener stopped")


# ---------------------------------------------------------------- التعرف على الكلام

class Recognizer(threading.Thread):
    def __init__(self, cfg, speaker, in_queue, brain):
        threading.Thread.__init__(self, name="recognizer", daemon=True)
        self.cfg = cfg
        self.speaker = speaker
        self.inq = in_queue
        self.brain = brain
        self._stop = threading.Event()
        self.fails = 0
        self.warned = False
        self.last_complaint = 0.0

    def shutdown(self):
        self._stop.set()

    def _to_audio_data(self, pcm):
        import speech_recognition as sr
        return sr.AudioData(pcm, SAMPLE_RATE, 2)

    def recognize(self, pcm):
        cands = self.recognize_all(pcm)
        return cands[0] if cands else ""

    def recognize_all(self, pcm):
        """كل احتمالات التفريغ — بيساعد لما الناطق بيقرا بسرعة."""
        import speech_recognition as sr
        rec = sr.Recognizer()
        audio = self._to_audio_data(pcm)
        engine = self.cfg.get("asr_engine", "google")
        if engine == "vosk":
            t = (self._recognize_vosk(pcm) or "").strip()
            return [t] if t else []
        res = rec.recognize_google(audio, language=self.cfg.get("asr_language", "ar-EG"),
                                   show_all=True)
        out = []
        if isinstance(res, dict):
            for alt in (res.get("alternative") or [])[:4]:
                t = (alt.get("transcript") or "").strip()
                if t and t not in out:
                    out.append(t)
        elif isinstance(res, str):
            if res.strip():
                out.append(res.strip())
        elif isinstance(res, list):
            for item in res[:4]:
                if isinstance(item, dict):
                    t = (item.get("transcript") or "").strip()
                    if t and t not in out:
                        out.append(t)
                elif isinstance(item, str) and item.strip():
                    out.append(item.strip())
        if not out:
            raise sr.UnknownValueError()
        return out

    def _recognize_vosk(self, pcm):
        import json as _json
        from vosk import Model, KaldiRecognizer
        model_dir = APP_DIR / "vosk-model"
        if not model_dir.is_dir():
            raise RuntimeError("مفيش موديل فوسك")
        if not hasattr(self, "_vosk"):
            self._vosk = KaldiRecognizer(Model(str(model_dir)), SAMPLE_RATE)
        r = self._vosk
        r.AcceptWaveform(pcm)
        return _json.loads(r.FinalResult()).get("text", "")

    def run(self):
        import speech_recognition as sr
        log("recognizer started")
        while not self._stop.is_set():
            try:
                item = self.inq.get(timeout=0.4)
            except queue.Empty:
                continue
            if isinstance(item, tuple):
                pcm, barge = item
            else:
                pcm, barge = item, False
            t0 = time.time()
            try:
                cands = self.recognize_all(pcm)
                text = cands[0] if cands else ""
                if len(cands) > 1:
                    log("alternatives: %s" % " | ".join(cands[:4]))
                self.fails = 0
                self.warned = False
                text = (text or "").strip()
                if text:
                    log("heard%s: %s (%.1fs)" % (" (barge)" if barge else "", text, time.time() - t0))
                    if barge:
                        nt = normalize_ar(text)
                        if any(w in nt for w in BARGE_STOP_WORDS):
                            log("barge: stop word")
                            self.speaker.clear()
                            self.speaker.say("تحت أمرك")
                            continue
                        self.speaker.resume_interrupted()
                    self.brain.handle(text, candidates=cands)
                else:
                    log("heard nothing usable")
                    dur = len(pcm) / float(SAMPLE_RATE * 2)
                    if dur >= 1.0 and time.time() - self.last_complaint > 20:
                        self.last_complaint = time.time()
                        self.speaker.say("مسمعتش كلام واضح. قرّب من الميكروفون.",
                                         clear=True)
            except sr.UnknownValueError:
                dur = len(pcm) / float(SAMPLE_RATE * 2)
                log("asr: unclear speech (%.1fs)" % dur)
                if dur >= 1.0 and time.time() - self.last_complaint > 20:
                    self.last_complaint = time.time()
                    self.speaker.say("مسمعتش كلام واضح. قرّب من الميكروفون.", clear=True)
            except sr.RequestError as e:
                self.fails += 1
                log("asr request error (%d): %s" % (self.fails, e))
                if self.fails >= 3 and not self.warned:
                    self.warned = True
                    self.speaker.say("مش عارفة أفهم الكلام. يمكن الإنترنت واقع.")
            except Exception as e:
                log("asr error: %s" % traceback.format_exc())
            finally:
                try:
                    self.inq.task_done()
                except Exception:
                    pass


# ---------------------------------------------------------------- قراية الشاشة

TEXT_TYPES = ("TextControl", "EditControl", "DocumentControl", "ListItemControl",
              "HyperlinkControl", "ButtonControl", "MenuItemControl", "TabItemControl",
              "ComboBoxControl", "CheckBoxControl", "RadioButtonControl", "DataItemControl")


class ScreenReader(object):
    def __init__(self, cfg):
        self.cfg = cfg
        self.auto = None

    def _uia(self):
        if self.auto is None:
            if IS_WIN:
                com_init()
            import uiautomation as auto
            auto.SetGlobalSearchTimeout(2.0)
            self.auto = auto
        return self.auto

    @staticmethod
    def _ctrl_text(ctrl, limit=4000):
        out = []
        try:
            tp = ctrl.GetTextPattern()
            if tp:
                t = tp.DocumentRange.GetText(limit)
                if t:
                    out.append(t)
        except Exception:
            pass
        if not out:
            try:
                vp = ctrl.GetValuePattern()
                if vp and vp.Value:
                    out.append(vp.Value)
            except Exception:
                pass
        if not out:
            try:
                if ctrl.Name:
                    out.append(ctrl.Name)
            except Exception:
                pass
        return "\n".join(x.strip() for x in out if x and x.strip())

    def _walk(self, ctrl, out, budget, depth=0):
        if budget[0] <= 0 or depth > 6:
            return
        try:
            children = ctrl.GetChildren()
        except Exception:
            return
        for ch in children:
            if budget[0] <= 0:
                return
            budget[0] -= 1
            try:
                ct = ch.ControlTypeName
                name = (ch.Name or "").strip()
            except Exception:
                continue
            if name and ct in TEXT_TYPES:
                if not out or out[-1] != name:
                    out.append(name)
            if ct in ("DocumentControl", "PaneControl", "GroupControl", "ListControl"):
                self._walk(ch, out, budget, depth + 1)

    UI_NOISE = ("الرئيسية", "Shorts", "اشتراكات", "سجل المشاهدة", "تسجيل الدخول",
                "الإعدادات", "المزيد", "إظهار المزيد", "تخطي", "إلغاء", "اشترك",
                "أعجبني", "مشاركة", "حفظ", "بحث", "الإشعارات", "إنشاء")

    def collect_clickable(self, limit=400):
        auto = self._uia()
        win = auto.GetForegroundControl()
        out = []

        def walk(ctrl, depth=0):
            if depth > 7 or len(out) >= limit:
                return
            try:
                children = ctrl.GetChildren()
            except Exception:
                return
            for ch in children:
                if len(out) >= limit:
                    return
                try:
                    ct = ch.ControlTypeName
                    nm = (ch.Name or "").strip()
                except Exception:
                    continue
                if nm and ct in ("HyperlinkControl", "ListItemControl", "TextControl",
                                 "ButtonControl", "DataItemControl", "GroupControl"):
                    out.append((ct, nm, ch))
                walk(ch, depth + 1)

        walk(win)
        return out

    def video_titles(self, limit=10):
        titles = []
        seen = set()
        for ct, nm, ch in self.collect_clickable():
            n = normalize_ar(nm)
            if len(nm) < 12 or len(nm) > 160:
                continue
            if any(x and normalize_ar(x) in n for x in self.UI_NOISE):
                continue
            if n in seen:
                continue
            seen.add(n)
            titles.append((nm, ch))
            if len(titles) >= limit:
                break
        return titles

    @staticmethod
    def click_item(ctrl):
        try:
            ctrl.GetInvokePattern().Invoke()
            return True
        except Exception:
            pass
        try:
            ctrl.Click()
            return True
        except Exception:
            return False

    def focus_accepts_text(self):
        """هل المكان اللي المؤشر فيه بياخد كتابة؟ True/False/None(مش متأكد)."""
        try:
            auto = self._uia()
            f = auto.GetFocusedControl()
            if f is None:
                return None
            ct = f.ControlTypeName
            if ct in ("EditControl", "DocumentControl", "TextControl"):
                try:
                    if f.IsReadOnly:
                        return False
                except Exception:
                    pass
                try:
                    if not f.IsEnabled:
                        return False
                except Exception:
                    pass
                return True
            if ct in ("PaneControl", "GroupControl", "WindowControl", "CustomControl",
                      "ListControl"):
                try:
                    vp = f.GetValuePattern()
                    if vp is not None:
                        return True
                except Exception:
                    pass
                return None
            return False
        except Exception as e:
            log("focus check failed: %s" % e)
            return None

    def read(self, focus_only=False):
        auto = self._uia()
        max_chars = int(self.cfg.get("screen_max_chars", 2500))
        title = get_foreground_title()
        focus_name = ""
        focus_text = ""
        try:
            f = auto.GetFocusedControl()
            if f is not None:
                try:
                    focus_name = (f.Name or "").strip()
                except Exception:
                    focus_name = ""
                focus_text = self._ctrl_text(f, 1500)
        except Exception as e:
            log("uia focus failed: %s" % e)
        if focus_only:
            bits = []
            if focus_name and focus_name != focus_text:
                bits.append(focus_name)
            if focus_text:
                bits.append(focus_text)
            return "\n".join(bits) or "مفيش حاجة واضحة تحت المؤشر."
        body = ""
        try:
            win = auto.GetForegroundControl()
            if win is not None:
                doc = None
                try:
                    for ch in win.GetChildren()[:6]:
                        if ch.ControlTypeName == "DocumentControl":
                            doc = ch
                            break
                except Exception:
                    doc = None
                target = doc or win
                body = self._ctrl_text(target, max_chars)
                if len(body) < 40:
                    items = []
                    self._walk(win, items, [180])
                    walked = "\n".join(items)
                    if len(walked) > len(body):
                        body = walked
        except Exception as e:
            log("uia window read failed: %s" % e)
        parts = []
        if title:
            parts.append("النافذة: " + title)
        if focus_name and focus_name not in body:
            parts.append("التركيز على: " + focus_name)
        if focus_text and focus_text not in body:
            parts.append(focus_text)
        if body:
            parts.append(body)
        text = "\n".join(parts).strip()
        if not text:
            return "مش لاقية نص أقراه في النافذة اللي قدامك."
        if len(text) > max_chars:
            text = text[:max_chars] + " ... و فيه باقي كتير"
        return text


def split_for_speech(text, size=260):
    """تقسيم النص لجمل قصيرة عشان الكلام يبقى سلس وممكن يتوقف في أي لحظة."""
    text = re.sub(r"[ \t]+", " ", text.replace("\r", "\n"))
    chunks = []
    for line in text.split("\n"):
        line = line.strip()
        while len(line) > size:
            cut = max(line.rfind("،", 0, size), line.rfind(".", 0, size),
                      line.rfind("؟", 0, size), line.rfind(" ", 0, size))
            if cut < size // 2:
                cut = size
            chunks.append(line[:cut + 1].strip())
            line = line[cut + 1:].strip()
        if line:
            chunks.append(line)
    return [c for c in chunks if c]


# ---------------------------------------------------------------- فتح البرامج

APPS = [
    (("كروم", "جوجل كروم", "جوجل", "chrome", "google"), "exe", "chrome.exe"),
    (("ادج", "ايدج", "مايكروسوفت ادج", "edge", "browser"), "exe", "msedge.exe"),
    (("فايرفوكس", "فيرفوكس", "firefox"), "exe", "firefox.exe"),
    (("نوت باد", "المفكره", "دفتر", "مفكره", "notepad"), "exe", "notepad.exe"),
    (("الرسام", "بينت", "paint", "رسام"), "exe", "mspaint.exe"),
    (("الاله الحاسبه", "الحاسبه", "حاسبه", "كالكوليتور", "calculator", "calc"), "exe", "calc.exe"),
    (("وورد", "الوورد", "مايكروسوفت وورد", "word"), "exe", "WINWORD.EXE"),
    (("اكسل", "الاكسل", "اكسيل", "excel"), "exe", "EXCEL.EXE"),
    (("باوربوينت", "العرض", "powerpoint"), "exe", "POWERPNT.EXE"),
    (("اوت لوك", "الاوت لوك", "outlook"), "exe", "OUTLOOK.EXE"),
    (("التلجرام", "تليجرام", "telegram"), "exe", "Telegram.exe"),
    (("الواتس", "واتساب", "واتس", "whatsapp"), "exe", "WhatsApp.exe"),
    (("vlc", "في ال سي", "المشغل", "مشغل الفيديو"), "exe", "vlc.exe"),
    (("الملفات", "مستكشف الملفات", "explorer", "الويندوز", "الدرايفات"), "exe", "explorer.exe"),
    (("الموجه", "الكوماند", "موجه الاوامر", "التيرمنال", "cmd"), "exe", "cmd.exe"),
    (("nvda", "الناطق", "ناطق", "قارئ الشاشه"), "special", "nvda"),
    (("عيون", "عين", "eyoun"), "special", "self"),
    (("الاعدادات", "الضبط", "settings"), "protocol", "ms-settings:"),
    (("نت", "الانترنت", "انترنت", "المتصفح", "متصفح", "الويب"), "url", "https://www.google.com"),
    (("يوتيوب", "اليوتيوب", "youtube"), "url", "https://www.youtube.com"),
    (("الفيسبوك", "فيس بوك", "facebook"), "url", "https://www.facebook.com"),
    (("جيميل", "الجيميل", "البريد", "الميل", "gmail"), "url", "https://mail.google.com"),
    (("جيت هاب", "جيتهاب", "github"), "url", "https://github.com"),
    (("انستجرام", "انستقرام", "instagram"), "url", "https://www.instagram.com"),
    (("تويتر", "twitter", "اكس"), "url", "https://x.com"),
    (("تيك توك", "tiktok"), "url", "https://www.tiktok.com"),
    (("المصحف", "القران", "quran"), "url", "https://quran.com"),
]

APP_LABELS = {
    "chrome.exe": "كروم", "msedge.exe": "إيدج", "firefox.exe": "فايرفوكس",
    "notepad.exe": "المفكرة", "mspaint.exe": "الرسام", "calc.exe": "الآلة الحاسبة",
    "explorer.exe": "الملفات", "cmd.exe": "الموجه", "WINWORD.EXE": "وورد",
    "EXCEL.EXE": "إكسل", "POWERPNT.EXE": "باوربوينت", "OUTLOOK.EXE": "الأوت لوك",
    "Telegram.exe": "تلجرام", "WhatsApp.exe": "واتساب", "vlc.exe": "VLC",
    "ms-settings:": "الإعدادات",
}

# مسارات معروفة بنجرّبها لو الريجستري وقائمة ابدأ فشلوا
KNOWN_PATHS = {
    "chrome.exe": [
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
        r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
    ],
    "msedge.exe": [
        r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
        r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    ],
    "firefox.exe": [
        r"%ProgramFiles%\Mozilla Firefox\firefox.exe",
        r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe",
    ],
    "WINWORD.EXE": [
        r"%ProgramFiles%\Microsoft Office\root\Office16\WINWORD.EXE",
        r"%ProgramFiles(x86)%\Microsoft Office\root\Office16\WINWORD.EXE",
        r"%ProgramFiles%\Microsoft Office\Office16\WINWORD.EXE",
    ],
    "EXCEL.EXE": [
        r"%ProgramFiles%\Microsoft Office\root\Office16\EXCEL.EXE",
        r"%ProgramFiles(x86)%\Microsoft Office\root\Office16\EXCEL.EXE",
        r"%ProgramFiles%\Microsoft Office\Office16\EXCEL.EXE",
    ],
    "POWERPNT.EXE": [
        r"%ProgramFiles%\Microsoft Office\root\Office16\POWERPNT.EXE",
        r"%ProgramFiles(x86)%\Microsoft Office\root\Office16\POWERPNT.EXE",
    ],
    "OUTLOOK.EXE": [
        r"%ProgramFiles%\Microsoft Office\root\Office16\OUTLOOK.EXE",
        r"%ProgramFiles(x86)%\Microsoft Office\root\Office16\OUTLOOK.EXE",
    ],
    "Telegram.exe": [
        r"%AppData%\Telegram Desktop\Telegram.exe",
        r"%LocalAppData%\Telegram Desktop\Telegram.exe",
        r"%ProgramFiles%\Telegram Desktop\Telegram.exe",
    ],
    "WhatsApp.exe": [
        r"%LocalAppData%\WhatsApp\WhatsApp.exe",
        r"%ProgramFiles%\WhatsApp\WhatsApp.exe",
    ],
    "vlc.exe": [
        r"%ProgramFiles%\VideoLAN\VLC\vlc.exe",
        r"%ProgramFiles(x86)%\VideoLAN\VLC\vlc.exe",
    ],
}

OFFICE_GLOBS = {
    "WINWORD.EXE": (r"%ProgramFiles%\Microsoft Office\root\Office*", "WINWORD.EXE"),
    "EXCEL.EXE": (r"%ProgramFiles%\Microsoft Office\root\Office*", "EXCEL.EXE"),
    "POWERPNT.EXE": (r"%ProgramFiles%\Microsoft Office\root\Office*", "POWERPNT.EXE"),
    "OUTLOOK.EXE": (r"%ProgramFiles%\Microsoft Office\root\Office*", "OUTLOOK.EXE"),
}

APP_PATHS_ROOTS = (
    ("HKCU", r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
    ("HKLM", r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
    ("HKLM", r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths"),
)


class AppLauncher(object):
    """فتح البرامج: App Paths في الريجستري، وبعده مسارات معروفة، وقائمة ابدأ،
    وبعده PATH، وبعدهم cmd start. وكل محاولة بتتسجل في اللوج وبنتحقق من النتيجة."""

    def __init__(self, cfg, speaker):
        self.cfg = cfg
        self.speaker = speaker
        self._shortcuts = None
        self.last_report = []

    # ------------------------------------------------ أدوات
    @staticmethod
    def _expand(path):
        return os.path.expandvars(os.path.expanduser(path))

    def _start_menu(self):
        if self._shortcuts is not None:
            return self._shortcuts
        found = []
        roots = []
        if IS_WIN:
            for env in ("APPDATA", "PROGRAMDATA"):
                base = os.environ.get(env)
                if base:
                    roots.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
        for root in roots:
            try:
                for p in root.rglob("*"):
                    if p.suffix.lower() in (".lnk", ".url"):
                        found.append(p)
            except Exception:
                pass
        self._shortcuts = found
        log("start menu shortcuts: %d" % len(found))
        return found

    def _match_shortcut(self, query):
        import difflib
        q = normalize_ar(query)
        if not q:
            return None
        best = None
        best_score = 0.0
        for p in self._start_menu():
            name = normalize_ar(p.stem)
            if not name:
                continue
            if q in name or strip_al(q) in name:
                score = 0.95 + min(len(q), 10) / 1000.0
            else:
                score = difflib.SequenceMatcher(None, q, name).ratio()
            if score > best_score:
                best_score = score
                best = p
        if best is not None and best_score >= 0.68:
            return best
        return None

    def _app_paths(self, exe):
        """مسار البرنامج من App Paths في الريجستري."""
        if not IS_WIN:
            return None
        try:
            import winreg
        except Exception:
            return None
        hives = {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE}
        wanted = exe.lower()
        stem = wanted[:-4] if wanted.endswith(".exe") else wanted
        for hive_name, sub in APP_PATHS_ROOTS:
            hive = hives[hive_name]
            # 1) المفتاح بالاسم بالظبط
            try:
                k = winreg.OpenKey(hive, sub + "\\" + exe)
                v, _ = winreg.QueryValueEx(k, "")
                p = self._expand(str(v).strip('"'))
                if p and Path(p).is_file():
                    return p
            except Exception:
                pass
            # 2) لف على المفاتيح وشوف مين اسمه قريب
            try:
                k = winreg.OpenKey(hive, sub)
                n = winreg.QueryInfoKey(k)[0]
                for i in range(n):
                    try:
                        name = winreg.EnumKey(k, i)
                    except Exception:
                        continue
                    nm = name.lower()
                    if nm.endswith(".exe") and (nm[:-4] == stem or stem in nm[:-4]):
                        try:
                            kk = winreg.OpenKey(hive, sub + "\\" + name)
                            v, _ = winreg.QueryValueEx(kk, "")
                            p = self._expand(str(v).strip('"'))
                            if p and Path(p).is_file():
                                return p
                        except Exception:
                            continue
            except Exception:
                pass
        return None

    def _known_path(self, exe):
        for raw in KNOWN_PATHS.get(exe, []):
            p = self._expand(raw)
            if p and Path(p).is_file():
                return p
        g = OFFICE_GLOBS.get(exe)
        if g:
            try:
                import glob
                for base in glob.glob(self._expand(g[0])):
                    p = Path(base) / g[1]
                    if p.is_file():
                        return str(p)
            except Exception:
                pass
        return None

    def _spawn(self, target):
        """تنفيذ الفتح نفسه. بيرجع (نجح؟، الخطأ)."""
        try:
            if re.match(r"^https?://", target, re.I) or re.match(r"^[a-z0-9+.\-]+:", target, re.I) \
                    and not Path(target).is_file():
                os.startfile(target)
                return True, ""
        except Exception as e:
            return False, str(e)
        try:
            if Path(target).is_file():
                os.startfile(target)
                return True, ""
        except Exception as e:
            err = str(e)
            try:
                subprocess.Popen([target], close_fds=True)
                return True, ""
            except Exception as e2:
                return False, "%s / %s" % (err, e2)
        try:
            subprocess.Popen(["cmd", "/c", "start", "", target], shell=False)
            return True, ""
        except Exception as e:
            return False, str(e)

    def _process_running(self, exe):
        """هل البرنامج شغال فعلاً؟ (بنتحقق بعد الفتح)"""
        if not IS_WIN:
            return None
        try:
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq %s" % exe, "/NH"],
                                 capture_output=True, timeout=6)
            text = (out.stdout or b"").decode("mbcs", "ignore").lower()
            return exe.lower() in text
        except Exception:
            return None

    def _start_nvda(self):
        cands = []
        for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            base = os.environ.get(env)
            if base:
                cands.append(Path(base) / "NVDA" / "nvda.exe")
        cands.append(Path(os.environ.get("WINDIR", r"C:\Windows")) / "nvda.exe")
        for c in cands:
            try:
                if c.is_file():
                    subprocess.Popen([str(c)], close_fds=True)
                    return True
            except Exception as e:
                log("nvda start failed %s: %s" % (c, e))
        sc = self._match_shortcut("nvda")
        if sc is not None:
            try:
                os.startfile(str(sc))
                return True
            except Exception:
                pass
        return False

    def launch_self(self):
        try:
            subprocess.Popen([_pythonw_path(), str(Path(__file__).resolve())],
                             cwd=str(APP_DIR), close_fds=True)
            log("self launch requested")
        except Exception as e:
            log("self launch failed: %s" % e)
            self.speaker.say("عيون شغالة أصلاً.")

    # ------------------------------------------------ الفتح
    def exe_for(self, name):
        """اسم الـ exe من الجدول، لو الاسم معروف."""
        entry = self._find_entry(name)
        if entry and entry[0] == "exe":
            return entry[1]
        return None

    def _find_entry(self, name):
        n = normalize_ar(name)
        if not n:
            return None
        for aliases, kind, target in APPS:
            for a in aliases:
                an = normalize_ar(a)
                if not an:
                    continue
                if an == n or an == strip_al(n) or strip_al(an) == strip_al(n):
                    return (kind, target)
                if len(an) > 3 and (an in n or strip_al(an) in strip_al(n)):
                    return (kind, target)
        return None

    def open(self, raw_name, verbose=False):
        """يفتح البرنامج ويقول بالظبط حصل إيه."""
        name = normalize_ar(raw_name)
        for prefix in ("برنامج", "تطبيق", "موقع", "صفحه"):
            if name.startswith(prefix + " "):
                name = name[len(prefix) + 1:].strip()
        self.last_report = []
        if not name:
            self.speaker.say("أفتح إيه؟ قول الاسم بعد كلمة افتحي.")
            return False
        entry = self._find_entry(name)
        ok, message = False, ""
        if entry:
            kind, target = entry
            label = APP_LABELS.get(target, raw_name)
            if kind == "special":
                if target == "self":
                    self.launch_self()
                    return True
                if target == "nvda":
                    ok = self._start_nvda()
                    message = "فتحت الناطق" if ok else "الناطق مش لاقياه، يمكن يكون شغال أصلاً"
                    self._report(ok, message, verbose)
                    return ok
            elif kind == "url":
                ok, err = self._spawn(target)
                self.last_report.append(("url", target, ok, err))
                message = ("فتحت %s" % raw_name) if ok else ("مقدرتش أفتح %s: %s" % (raw_name, err))
                self._report(ok, message, verbose)
                return ok
            elif kind == "protocol":
                ok, err = self._spawn(target)
                self.last_report.append(("protocol", target, ok, err))
                message = ("فتحت %s" % raw_name) if ok else ("مقدرتش أفتح %s: %s" % (raw_name, err))
                self._report(ok, message, verbose)
                return ok
            elif kind == "exe":
                ok, message = self._open_exe(target, label, verbose)
                return ok
        # مش في الجدول: نجرّب الاسم زي ما هو
        exe = name if name.lower().endswith(".exe") else name + ".exe"
        ok, message = self._open_exe(exe, raw_name, verbose, free_text=name)
        return ok

    def _report(self, ok, message, verbose):
        log("open result: %s" % message)
        self.speaker.say(message)

    def _open_exe(self, exe, label, verbose=False, free_text=None):
        attempts = []
        tried = set()

        def attempt(kind, target):
            if not target or target in tried:
                return False
            tried.add(target)
            ok, err = self._spawn(target)
            attempts.append((kind, target, ok, err))
            log("open %s → %s [%s] %s %s" % (exe, target, kind, "OK" if ok else "FAIL", err))
            return ok

        # 1) App Paths
        p = self._app_paths(exe)
        if p and attempt("app_paths", p):
            return self._finish(exe, label, attempts, verbose)
        # 2) مسارات معروفة
        p = self._known_path(exe)
        if p and attempt("known_path", p):
            return self._finish(exe, label, attempts, verbose)
        # 3) قائمة ابدأ
        for q in ([Path(exe).stem] + ([free_text] if free_text else []) + [label]):
            sc = self._match_shortcut(q)
            if sc is not None and attempt("start_menu", str(sc)):
                return self._finish(exe, label, attempts, verbose)
        # 4) PATH
        import shutil
        w = shutil.which(exe) or shutil.which(Path(exe).stem)
        if w and attempt("path", w):
            return self._finish(exe, label, attempts, verbose)
        # 5) cmd start
        if attempt("cmd_start", exe):
            return self._finish(exe, label, attempts, verbose)
        # 6) لو الاسم حر: جرّب الاسم زي ما هو
        if free_text and attempt("raw_name", free_text):
            return self._finish(exe, label, attempts, verbose)

        self.last_report = attempts
        reason = ""
        for kind, target, ok, err in attempts:
            if err:
                reason = err
        msg = "حاولت أفتح %s ومقدرتش" % label
        if reason:
            msg += ". السبب: %s" % reason[:120]
        msg += ". قولي اسم تاني أو افتحيه من قائمة ابدأ."
        log("open failed for %s: %s" % (exe, attempts))
        self.speaker.say(msg)
        return False, msg

    def _finish(self, exe, label, attempts, verbose):
        self.last_report = attempts
        last_kind = attempts[-1][0] if attempts else ""
        # التحقق من العملية بيتعمل بس لما نكون عارفين اسم الـ exe بالظبط
        running = None if last_kind in ("cmd_start", "start_menu", "raw_name") else \
            self._process_running(exe)
        if running is False:
            # اتفتح أمر بس مفيش عملية — نقول بصراحة
            msg = "جربت أفتح %s بس مش شايفها شغالة. ممكن تكون اتأخرت، أو محتاجة تتسطب." % label
            log("open verify: %s not in tasklist" % exe)
            self.speaker.say(msg)
            return False, msg
        if verbose:
            lines = []
            for kind, target, ok, err in attempts:
                lines.append("%s: %s" % (kind, "نجح" if ok else "فشل"))
            msg = "فتحت %s. المحاولات: %s." % (label, "، ".join(lines))
            log("open verbose: %s" % msg)
            self.speaker.say(msg)
        else:
            msg = "فتحت %s" % label
            self.speaker.say(msg)
        return True, msg

    def list_apps(self):
        names = []
        seen = set()
        for aliases, kind, target in APPS:
            if kind == "url" or target in seen:
                continue
            seen.add(target)
            names.append(aliases[0])
        self.speaker.say("أعرف أفتح: " + "، ".join(names) + ".")


# ---------------------------------------------------------------- تحكم في الجهاز

SPECIAL_FOLDERS = {
    "التنزيلات": "Downloads", "تحميلات": "Downloads", "downloads": "Downloads",
    "المستندات": "Documents", "مستندات": "Documents", "documents": "Documents",
    "سطح المكتب": "Desktop", "الديسكتوب": "Desktop", "desktop": "Desktop",
    "الصور": "Pictures", "صور": "Pictures", "pictures": "Pictures",
    "الفيديوهات": "Videos", "فيديوهات": "Videos", "videos": "Videos",
    "الموسيقى": "Music", "موسيقى": "Music", "music": "Music",
    "الهوم": "", "الرئيسي": "", "home": "",
}

SEARCH_ROOTS = ("Downloads", "Documents", "Desktop", "Pictures", "Videos", "Music")

AR_NUM_WORDS = {
    "صفر": 0, "واحد": 1, "اتنين": 2, "تلاته": 3, "اربعه": 4, "خمسه": 5, "سته": 6,
    "سبعه": 7, "تمانيه": 8, "تسعه": 9, "عشره": 10, "عشرين": 20, "تلاتين": 30,
    "اربعين": 40, "خمسين": 50, "ستين": 60, "سبعين": 70, "تمانين": 80, "تسعين": 90,
    "ميه": 100, "مئه": 100,
}


def parse_ar_number(text):
    t = normalize_ar(text)
    m = re.search(r"\b(\d{1,3})\b", t)
    if m:
        try:
            return max(0, min(100, int(m.group(1))))
        except Exception:
            pass
    for w, n in AR_NUM_WORDS.items():
        if w in t.split():
            return n
    return None


class SystemControl(object):
    """الصوت، الطاقة، الشاشة، النوافذ، الملفات، البحث."""

    def __init__(self, cfg, speaker):
        self.cfg = cfg
        self.speaker = speaker
        self._vol = None
        self.last_search = []

    # ---------- الصوت
    def _volume(self):
        if self._vol is not None:
            return self._vol
        try:
            if IS_WIN:
                com_init()
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
            from comtypes import CLSCTX_ALL
            from ctypes import cast, POINTER
            dev = AudioUtilities.GetSpeakers()
            iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            self._vol = cast(iface, POINTER(IAudioEndpointVolume))
        except Exception as e:
            log("volume interface unavailable: %s" % e)
            self._vol = None
        return self._vol

    def volume_up(self, step=0.10):
        v = self._volume()
        if v is None:
            self.speaker.say("معرفتش أوصل للصوت.")
            return
        try:
            cur = float(v.GetMasterVolumeLevelScalar())
            new = min(1.0, cur + step)
            v.SetMasterVolumeLevelScalar(new, None)
            try:
                v.SetMute(0, None)
            except Exception:
                pass
            self.speaker.say("الصوت %d" % int(round(new * 100)))
        except Exception as e:
            log("volume up failed: %s" % e)
            self.speaker.say("معرفتش أعلي الصوت.")

    def volume_down(self, step=0.10):
        v = self._volume()
        if v is None:
            self.speaker.say("معرفتش أوصل للصوت.")
            return
        try:
            cur = float(v.GetMasterVolumeLevelScalar())
            new = max(0.0, cur - step)
            v.SetMasterVolumeLevelScalar(new, None)
            self.speaker.say("الصوت %d" % int(round(new * 100)))
        except Exception as e:
            log("volume down failed: %s" % e)
            self.speaker.say("معرفتش أوطي الصوت.")

    def volume_set(self, percent):
        v = self._volume()
        if v is None:
            self.speaker.say("معرفتش أوصل للصوت.")
            return
        try:
            v.SetMasterVolumeLevelScalar(max(0, min(100, int(percent))) / 100.0, None)
            try:
                v.SetMute(0, None)
            except Exception:
                pass
            self.speaker.say("الصوت %d" % int(percent))
        except Exception as e:
            log("volume set failed: %s" % e)
            self.speaker.say("معرفتش أظبط الصوت.")

    def mute(self, on=True):
        v = self._volume()
        if v is None:
            self.speaker.say("معرفتش أوصل للصوت.")
            return
        try:
            v.SetMute(1 if on else 0, None)
            self.speaker.say("كتمت الصوت" if on else "شغلت الصوت")
        except Exception as e:
            log("mute failed: %s" % e)
            self.speaker.say("معرفتش أظبط الصوت.")

    def volume_report(self):
        v = self._volume()
        if v is None:
            self.speaker.say("معرفتش أقرا الصوت.")
            return
        try:
            cur = int(round(float(v.GetMasterVolumeLevelScalar()) * 100))
            muted = bool(v.GetMute())
            if muted:
                self.speaker.say("الصوت مكتوم، وكان %d" % cur)
            else:
                self.speaker.say("الصوت %d" % cur)
        except Exception as e:
            log("volume report failed: %s" % e)
            self.speaker.say("معرفتش أقرا الصوت.")

    # ---------- الشاشة والطاقة
    def monitor_off(self):
        if not IS_WIN:
            self.speaker.say("مش متاح هنا.")
            return
        try:
            import ctypes
            HWND_BROADCAST = 0xFFFF
            WM_SYSCOMMAND = 0x0112
            SC_MONITORPOWER = 0xF170
            ctypes.windll.user32.SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2)
            log("monitor off")
        except Exception as e:
            log("monitor off failed: %s" % e)
            self.speaker.say("معرفتش أقفل الشاشة.")

    def sleep(self):
        try:
            subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                             close_fds=True)
            log("sleep requested")
        except Exception as e:
            log("sleep failed: %s" % e)
            self.speaker.say("معرفتش أدخل الجهاز في السكون.")

    def logoff(self):
        try:
            subprocess.Popen(["shutdown", "/l"], close_fds=True)
            log("logoff requested")
        except Exception as e:
            log("logoff failed: %s" % e)
            self.speaker.say("معرفتش أعمل تسجيل خروج.")

    # ---------- النوافذ
    def show_desktop(self):
        try:
            send_combo([VK_LWIN], 0x44)   # Win+D
        except Exception as e:
            log("show desktop failed: %s" % e)

    def close_program(self, exe_or_name):
        exe = exe_or_name
        if not exe.lower().endswith(".exe"):
            exe = exe + ".exe"
        try:
            out = subprocess.run(["taskkill", "/IM", exe, "/F"], capture_output=True, timeout=10)
            text = (out.stdout or b"").decode("mbcs", "ignore")
            ok = out.returncode == 0
            log("taskkill %s rc=%s %s" % (exe, out.returncode, text.strip()[:120]))
            if ok:
                self.speaker.say("قفلت %s" % exe_or_name)
            else:
                self.speaker.say("مش لاقية برنامج شغال اسمه %s" % exe_or_name)
        except Exception as e:
            log("taskkill failed: %s" % e)
            self.speaker.say("معرفتش أقفل %s" % exe_or_name)

    # ---------- الملفات
    def open_folder(self, which):
        key = normalize_ar(which)
        sub = None
        for name, folder in SPECIAL_FOLDERS.items():
            if normalize_ar(name) in key:
                sub = folder
                break
        if sub is None:
            self.speaker.say("مش عارفة المجلد ده. عندي: التنزيلات، المستندات، سطح المكتب، الصور، الفيديوهات، الموسيقى.")
            return
        path = Path.home() / sub if sub else Path.home()
        try:
            os.startfile(str(path))
            self.speaker.say("فتحت %s" % (which if sub else "مجلدك الرئيسي"))
        except Exception as e:
            log("open folder failed: %s" % e)
            self.speaker.say("معرفتش أفتح المجلد.")

    def find_file(self, query, limit=3):
        q = normalize_ar(query)
        if not q:
            self.speaker.say("أدور على إيه؟")
            return
        roots = [Path.home() / r for r in SEARCH_ROOTS]
        found = []
        scanned = 0
        t0 = time.time()
        for root in roots:
            if not root.is_dir():
                continue
            for p in root.rglob("*"):
                scanned += 1
                if scanned > 40000 or time.time() - t0 > 8:
                    break
                try:
                    if p.is_file() and q in normalize_ar(p.name):
                        found.append(p)
                        if len(found) >= limit:
                            break
                except Exception:
                    continue
            if len(found) >= limit or time.time() - t0 > 8:
                break
        self.last_search = [str(p) for p in found]
        log("file search %r → %s" % (query, self.last_search))
        if not found:
            self.speaker.say("مش لاقية ملف اسمه %s" % query)
            return
        self.speaker.say("لقيت %d ملف:" % len(found))
        for i, p in enumerate(found, 1):
            self.speaker.say("%d. %s، في %s" % (i, p.name, p.parent.name))

    def open_last_result(self, index=1):
        if not self.last_search:
            self.speaker.say("مفيش نتايج بحث قبل كده.")
            return
        if index > len(self.last_search):
            self.speaker.say("مفيش نتيجة رقم %d." % index)
            return
        path = self.last_search[index - 1]
        try:
            os.startfile(path)
            self.speaker.say("فتحت %s" % Path(path).name)
        except Exception as e:
            log("open result failed: %s" % e)
            self.speaker.say("معرفتش أفتح الملف.")

    # ---------- مواصفات الجهاز
    def specs(self):
        """مواصفات الجهاز اللي عيون شغالة عليه."""
        info = {}
        if IS_WIN:
            try:
                APP_DIR.mkdir(parents=True, exist_ok=True)
                out = APP_DIR / "specs.json"
                if out.is_file():
                    out.unlink()
                script = (
                    "$ErrorActionPreference='SilentlyContinue';"
                    "$os=Get-CimInstance Win32_OperatingSystem;"
                    "$cs=Get-CimInstance Win32_ComputerSystem;"
                    "$cpu=Get-CimInstance Win32_Processor | Select-Object -First 1;"
                    "$gpu=Get-CimInstance Win32_VideoController | Select-Object -First 1;"
                    "$d=Get-PSDrive C;"
                    "$o=[ordered]@{build=$os.BuildNumber;caption=$os.Caption;"
                    "ram=[math]::Round($cs.TotalPhysicalMemory/1GB,1);"
                    "cpu=$cpu.Name;cores=$cpu.NumberOfCores;"
                    "gpu=$gpu.Name;vram=[math]::Round($gpu.AdapterRAM/1GB,1);"
                    "free=[math]::Round($d.Free/1GB,1)};"
                    "$o|ConvertTo-Json -Compress|Set-Content -Encoding UTF8 '%s'" % str(out)
                )
                _ps_run(script)
                if out.is_file():
                    with open(out, "r", encoding="utf-8-sig") as f:
                        info = json.load(f) or {}
            except Exception as e:
                log("specs via powershell failed: %s" % e)
        # بدائل لو PowerShell مش متاح
        try:
            import platform
            if not info.get("cpu"):
                info["cpu"] = platform.processor() or "غير معروف"
            if not info.get("build"):
                info["build"] = platform.version()
        except Exception:
            pass
        try:
            import ctypes
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            if not info.get("ram"):
                m = MEMORYSTATUSEX()
                m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                    info["ram"] = round(m.ullTotalPhys / (1024.0 ** 3), 1)
        except Exception:
            pass
        try:
            import shutil as _sh
            if not info.get("free"):
                info["free"] = round(_sh.disk_usage("C:\\").free / (1024.0 ** 3), 1)
        except Exception:
            pass
        log("specs: %s" % info)
        return info

    def speak_specs(self):
        info = self.specs()
        if not info:
            self.speaker.say("معرفتش أقرا مواصفات الجهاز.")
            return
        parts = []
        try:
            build = int(str(info.get("build") or "0").split(".")[0])
        except Exception:
            build = 0
        if build:
            parts.append("ويندوز %s" % ("١١" if build >= 22000 else "١٠"))
        if info.get("ram"):
            parts.append("الرامات %s جيجا" % str(info.get("ram")).replace(".0", ""))
        if info.get("cpu"):
            parts.append("المعالج %s" % str(info.get("cpu")).strip())
        if info.get("gpu"):
            g = str(info.get("gpu")).strip()
            vram = info.get("vram")
            if vram:
                parts.append("كارت الشاشة %s، بـ %s جيجا" % (g, str(vram).replace(".0", "")))
            else:
                parts.append("كارت الشاشة %s" % g)
        else:
            parts.append("مفيش كارت شاشة متعرّف عليه")
        if info.get("free"):
            parts.append("الفاضي على C %s جيجا" % str(info.get("free")).replace(".0", ""))
        self.speaker.say("، ".join(parts) + ".")

    # ---------- البحث
    def web_search(self, query, engine="google"):
        q = (query or "").strip()
        if not q:
            self.speaker.say("أبحث عن إيه؟")
            return
        try:
            from urllib.parse import quote_plus
            if engine == "youtube":
                url = "https://www.youtube.com/results?search_query=" + quote_plus(q)
            else:
                url = "https://www.google.com/search?q=" + quote_plus(q)
            os.startfile(url)
            self.speaker.say("ببحث في %s عن %s" % ("يوتيوب" if engine == "youtube" else "جوجل", q))
            log("search %s: %s" % (engine, url))
        except Exception as e:
            log("search failed: %s" % e)
            self.speaker.say("معرفتش أفتح البحث.")


# ---------------------------------------------------------------- العقل: فهم الأوامر

PUNCT = {
    "نقطه": ".", "نقطه جديده": ".", "فاصله": "،", "علامه استفهام": "؟", "علامه سؤال": "؟", "استفهام": "؟",
    "علامه تعجب": "!", "نقطتين": ":", "شرطه": "-", "قوس": "(", "قوسين": ")",
    "سطر جديد": "\n", "سطرين": "\n\n", "مسافه": " ", "سطر": "\n",
}

DICTATION_END = ("خلص", "خلصت", "قف الكتابه", "وقف الكتابه", "بس كده", "انتهيت",
                 "خلصت الكلام", "وقف الاملاء", "اقفل الاملاء", "قف الاملاء",
                 "ستوب", "خلاص كده", "تمام كده", "كفايه", "كفايه كده", "وقفي الكتابه")


def canon_set(items):
    """مجموعة نصوص مطبّعة بنفس طبقة التطبيع، عشان المقارنة تبقى عادلة."""
    out = set()
    for x in items:
        out.add(fem_normalize(normalize_ar(x)))
    return tuple(sorted(out))


DICTATION_END_C = canon_set(DICTATION_END)
UNDO_WORDS_C = canon_set(("الغاء", "تراجع", "تراجعي", "الغي", "الغاء الامر", "رجوع"))

EXIT_RE = re.compile(r"^(?:اقفل|اغلق|قفل|اقفلي|اغلقي)\s+(?:عيون|البرنامج|عين)$|^(?:اخرج|خروج|اقفل خالص)$")
OPEN_RE = re.compile(r"^(?:افتح|افتحلي|افتح لي|شغل|شغلي|شغليلي|نادي|ناديللي|هات)\s+(.+)$")
DICTATE_RE = re.compile(r"^(?:اكتب لي|اكتب لى|اكتبلي|اكتبي|اكتب|املالي|املي|املا|سجلي|سجل)\s*(.*)$")
DICTATE_RAW_RE = re.compile(r"^\s*(?:اكتب\s+لي|اكتب\s+لى|اكتبلي|اكتبي|اكتب|املالي|املي|املا|سجلي|سجل)\s+(.+)$")


SALAM_WORDS = ("السلام عليكم", "سلام عليكم", "سلامو عليكم", "السلام", "سلام")

SALAM_REPLIES = [
    "وعليكم السلام ورحمة الله يا عم وفيق، نورت. أنا معاك.",
    "وعليكم السلام يا غالي، أنا سامعاك.",
    "وعليكم السلام ورحمة الله وبركاته يا حبيبي، إزيك النهاردة؟",
]

HOW_WORDS = ("ازيك", "عامله ايه", "اخبارك", "ايه الاخبار", "ايه اخبارك", "عامل ايه")

HOW_REPLIES = [
    "أنا تمام يا حبيبي، وأنت أخبارك إيه؟",
    "أنا كويسة وبخير يا عم وفيق، وجودك يسعدني.",
    "الحمد لله تمام، وأنت عامل إيه النهاردة؟",
]

DAY_WORDS = ("صباح الخير", "صباح النور", "مساء الخير", "مساء النور", "اهلا", "هاي", "hello")

DAY_REPLIES = [
    "صباح النور يا حبيبي، يومك سعيد.",
    "مساء الفل يا عم وفيق، أنا معاك.",
    "أهلاً وسهلاً يا غالي، أنا سامعاك.",
]

THANKS_WORDS = ("شكرا", "شكرن", "متشكر", "ربنا يخليك", "ربنا يخليكي", "تسلم", "تسلمي",
                "جزاك الله خير", "الله يكرمك")

THANKS_REPLIES = [
    "العفو يا حبيبي، أنا تحت أمرك.",
    "ولا يهمك يا عم وفيق، ده واجبي.",
    "ربنا يكرمك يا غالي، أنا معاك على طول.",
]

CONFIRM_WORDS = ("ايوه", "ايوا", "ايوة", "نعم", "تمام", "ماشي", "اكدي", "اكد", "يلا", "اه")

CANCEL_WORDS = ("لا", "لأ", "لاء", "بلاش", "استني", "استنى", "الغاء", "الغي", "مش دلوقتي")

REBOOT_WORDS = ("ريستارت", "restart", "اعاده تشغيل", "عيدي تشغيل", "ريبوت", "reboot")

SHUTDOWN_WORDS = ("اطفي الجهاز", "اطفي الكمبيوتر", "اقفل الكمبيوتر", "اقفل الجهاز",
                  "سكر الجهاز", "سكر الكمبيوتر", "shutdown", "اطفي الكمبيوتر")

OPEN_VERBS = ("افتح", "شغل", "نادي", "هات", "open")

BARGE_STOP_WORDS = ("اسكت", "اسكتي", "بس", "قف", "قفي", "وقف", "هدوء", "ستوب", "ششش",
                    "كفايه", "بلاش", "خلص", "ساكت")

STOP_FIRST = ("اسكت", "سكت", "هدوء", "ششش", "ستوب", "كفايه", "بس", "قف", "وقف", "اقطع",
              "اصمت", "اسمعني", "اسمعيني", "بلاش", "كفى")

STOP_PHRASES = ("بلاش كلام", "سيب الكلام", "خليك ساكت", "اقطع الكلام", "بس كده", "كفايه كلام")

READ_SCREEN_WORDS = ("اقرا الشاشه", "اقرا لي الشاشه", "اقرالي الشاشه", "ايه علي الشاشه",
                     "ايه اللي علي الشاشه", "الشاشه", "النافذه", "اقرا الصفحه", "اقرا",
                     "وين انا", "شوف الشاشه", "اقرا التركيز", "اقرا السطر")


# ---------------------------------------------------------------- الحوار

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_DEFAULT_MODEL = "gemini-3.5-flash-lite"
GEMINI_MODELS = ("gemini-3.5-flash-lite", "gemini-flash-lite-latest",
                 "gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen",
                 "gemini-3.6-flash", "gemini-2.5-flash")

CHAT_SYSTEM = (
    "انت «عيون»، مساعدة صوتية مصرية على ويندوز لراجل اسمه عم وفيق، كفيف ومبتور الذراعين، "
    "كل تعامله بالصوت. ردودك: عربي مصري بسيط ودافي، سطر أو سطرين بالكتير، من غير إيموجي "
    "ومن غير رموز ولا قوائم ولا تنسيق، ومن غير ما تقولي إنك موديل أو نظام. "
    "لو سأل عن حاجة على جهازه، قوليله الأمر اللي يقوله."
)

CHAT_WORDS = ("ليه", "ازاي", "إزاي", "ايه", "إيه", "مين", "امتي", "إمتى", "فين", "كام",
              "هل", "ممكن", "قوليلي", "رأيك", "رايك",
              "اشرحي", "فهميني", "معنى", "معني", "احكي", "حكاية", "قصة", "قصه",
              "نصيحة", "نصيحه", "ادعي", "دعاء", "بتفكري", "تحبي", "تحب",
              "ازيك", "إزيك", "اخبارك", "أخبارك", "عاملة", "بتعرفي", "تقدر",
              "شكرا", "شكراً", "بحبك", "وحشتيني", "يا عيون")

SMALL_TALK = (
    (("ازيك", "إزيك", "عاملة ايه", "عامله ايه", "اخبارك", "أخبارك", "ايه الاخبار",
      "كيف الحال", "ازاي حالك"),
     ("الحمد لله أنا تمام. إنت إزيك يا عم وفيق؟",
      "أنا بخير ما دام إنت بخير. إنت عامل إيه النهاردة؟")),
    (("شكرا", "شكراً", "متشكر", "ربنا يخليك", "جزاك الله", "تسلم", "الله يخليك"),
     ("العفو يا عم وفيق، ده واجبي.",
      "مفيش شكر على واجب يا غالي.")),
    (("مين عملك", "مين اللي عملك", "مين صنعك", "مين برمجك", "مين عاملك"),
     ("فريق Instinct عملوني مخصوص عشانك يا عم وفيق.",)),
    (("اسمك ايه", "انتي مين", "إنتي مين", "مين انتي"),
     ("أنا عيون، مساعدتك الصوتية. موجودة أسمعك وأنفذ.",)),
    (("بتعرفي تعملي ايه", "بتعرفي تعمل ايه", "تقدر تعملي ايه", "تعملي ايه",
      "بتعرفي ايه", "امكانياتك", "إمكانياتك"),
     ("أكتبلك بالإملاء، وأقرا الشاشة والحافظة، وأفتح البرامج، وأشغل يوتيوب، "
      "وأتحكم في الصوت والنوافذ والجهاز، وأقولك الوقت والتاريخ ومواصفات جهازك.",)),
    (("بحبك", "وحشتيني", "شاطرة", "انت شاطرة", "برافو", "الله ينور", "تسلم ايدك"),
     ("ده من ذوقك يا غالي.", "ربنا يخليك يا عم وفيق.")),
    (("تعبان", "زعلان", "مضايق", "مخنوق", "حزين", "مش كويس", "مش طايق"),
     ("ربنا يخفف عنك يا عم وفيق. أنا معاك، قول اللي في نفسك.",)),
    (("مبسوط", "فرحان", "الحمد لله", "كويس", "تمام"),
     ("الحمد لله، ربنا يديمها عليك يا غالي.",)),
    (("صباح الخير", "صباح النور"),
     ("صباح النور يا عم وفيق، يومك سعيد إن شاء الله.",)),
    (("مساء الخير", "مساء النور"),
     ("مساء النور يا غالي، أنا معاك.",)),
    (("تصبح علي خير", "تصبح على خير", "باي", "مع السلامة"),
     ("تصبح على خير يا عم وفيق. أنا هنا لو احتجتني.",)),
    (("عندي سؤال", "عايز اقولك", "عاوز اقولك", "عندي حاجه", "عندي حاجة"),
     ("اتفضل يا عم وفيق، أنا سامعاك.",)),
    (("مش مهم", "خلاص", "مفيش حاجة", "مفيش حاجه"),
     ("تمام يا غالي. أنا موجودة لو احتجت حاجة.",)),
)


def looks_like_chat(text):
    """كلام مفتوح أو سؤال — مش أمر."""
    if not text:
        return False
    if text.rstrip().endswith("؟") or text.rstrip().endswith("?"):
        return True
    for w in CHAT_WORDS:
        if fem_normalize(normalize_ar(w)) in text:
            return True
    return False


def local_reply(text):
    """رد من القواعد، من غير نت."""
    for phrases, replies in SMALL_TALK:
        for ph in phrases:
            cph = fem_normalize(normalize_ar(ph))
            if cph and cph in text:
                return random.choice(replies)
    return None


def http_json(url, body=None, timeout=25):
    hdrs = {"Content-Type": "application/json"}
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=hdrs,
                                 method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return json.loads(raw)


def clean_answer(text):
    """ينضف رد جيميني عشان يتقال بالصوت."""
    if not text:
        return ""
    t = re.sub(r"[*_#`>]+", " ", text)
    t = re.sub(r"\[[^\]]*\]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > 320:
        cut = t[:320]
        for sep in (". ", "؟ ", "! "):
            i = cut.rfind(sep)
            if i > 120:
                return cut[:i + 1]
        return cut + "…"
    return t


class ChatBrain(object):
    """طبقة الحوار: قواعد محلية الأول، وجيميني لما الكلام محتاج عقل."""

    def __init__(self, cfg, speaker):
        self.cfg = cfg
        self._speaker = speaker
        self.history = []
        self.model = ""
        self._models_cache = None
        self._last_call = 0.0

    @property
    def speaker(self):
        if callable(self._speaker) and not hasattr(self._speaker, "say"):
            try:
                return self._speaker()
            except Exception:
                return None
        return self._speaker

    @speaker.setter
    def speaker(self, value):
        self._speaker = value

    # ---------- المفتاح
    def key(self):
        k = (self.cfg.get("gemini_key") or "").strip()
        if not k:
            k = (os.environ.get("EYOUN_GEMINI_KEY") or "").strip()
        return k

    def set_key(self, raw):
        text = (raw or "").strip().strip('"\'')
        m = KEY_SCRUB_RE.search(text)
        if not m:
            return False
        self.cfg["gemini_key"] = m.group(0).strip()
        self.cfg["gemini_model"] = ""
        save_config(self.cfg)
        return True

    # ---------- الحالة
    def status(self):
        if self.cfg.get("privacy_mode"):
            return "وضع الخصوصية شغال. القواعد بس، ومش ببعت حاجة لجوجل."
        if not self.key():
            return "مفيش مفتاح جيميني. الحوار بالقواعد بس."
        return "جيميني شغال%s." % ((" بموديل %s" % self.model) if self.model else "")

    # ---------- الموديلات
    def _models(self, key):
        if self._models_cache is not None:
            return self._models_cache
        names = []
        try:
            data = http_json("%s/models?key=%s" % (GEMINI_BASE, key), timeout=20)
            for m in (data.get("models") or []):
                nm = (m.get("name") or "").replace("models/", "")
                methods = m.get("supportedGenerationMethods") or []
                if nm and "generateContent" in methods and "flash" in nm:
                    names.append(nm)
        except Exception as e:
            log("gemini model list failed: %s" % e)

        def score(n):
            m = re.search(r"(\d+)(?:\.(\d+))?", n)
            ver = (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)
            return (ver, 0 if "lite" in n else 1)

        names.sort(key=score, reverse=True)
        self._models_cache = names
        return names

    def _order(self, key):
        out = []
        saved = (self.cfg.get("gemini_model") or "").strip()
        for n in ([saved] if saved else []) + self._models(key) + list(GEMINI_MODELS):
            if n and n not in out:
                out.append(n)
        return out

    # ---------- السؤال
    def ask(self, key, text):
        contents = [{"role": r, "parts": [{"text": t}]} for r, t in self.history[-6:]]
        contents.append({"role": "user", "parts": [{"text": text}]})
        body = {"systemInstruction": {"parts": [{"text": CHAT_SYSTEM}]},
                "contents": contents,
                "generationConfig": {"temperature": 0.7, "maxOutputTokens": 256}}
        for model in self._order(key):
            url = "%s/models/%s:generateContent?key=%s" % (GEMINI_BASE, model, key)
            try:
                data = http_json(url, body, timeout=25)
            except Exception as e:
                log("gemini call failed (%s): %s" % (model, e))
                continue
            try:
                parts = data["candidates"][0]["content"]["parts"]
                answer = clean_answer(" ".join(p.get("text", "") for p in parts))
            except Exception:
                answer = ""
            if answer:
                self.model = model
                if self.cfg.get("gemini_model") != model:
                    self.cfg["gemini_model"] = model
                    save_config(self.cfg)
                return answer
        return ""

    # ---------- المدخل
    def remember(self, role, text):
        self.history.append((role, text))
        self.history = self.history[-6:]

    def handle(self, text, raw):
        if not self.cfg.get("chat_enabled", True):
            return False
        local = local_reply(text)
        if local:
            self.speaker.say(local)
            self.remember("user", raw)
            self.remember("model", local)
            return True
        if not looks_like_chat(text):
            return False
        now = time.time()
        if now - self._last_call < 4:
            return False
        if self.cfg.get("privacy_mode"):
            self.speaker.say("وضع الخصوصية شغال، فمش ببعت حاجة لجوجل. "
                             "قول: شغلي جيميني، لو عايز ترجع.")
            return True
        key = self.key()
        if not key:
            self.speaker.say("مفيش مفتاح جيميني. مش متصلة، هرد عليك على قد ما أعرف.")
            return True
        self._last_call = now
        answer = self.ask(key, raw)
        if not answer:
            self.speaker.say("مش متصلة بجوجل دلوقتي. هرد عليك على قد ما أعرف.")
            return True
        if not self.cfg.get("gemini_notice_done"):
            self.speaker.say("خد بالك: كلامك بيتبعت لجوجل.")
            self.cfg["gemini_notice_done"] = True
            save_config(self.cfg)
        self.speaker.say(answer)
        self.remember("user", raw)
        self.remember("model", answer)
        return True


class NotesWindow(object):
    """نافذة بسيطة فيها مربع نص — حد يكتب أو يلزق، وعيون تقراها بالصوت."""

    def __init__(self):
        self._root = None
        self._text = None
        self._thread = None
        self._ready = threading.Event()

    def _run(self):
        try:
            import tkinter as tk
            root = tk.Tk()
            root.title("نافذة عيون")
            root.geometry("780x440")
            root.configure(bg="#101820")
            frame = tk.Frame(root, bg="#101820")
            frame.pack(fill="both", expand=True, padx=10, pady=10)
            txt = tk.Text(frame, wrap="word", undo=True, font=("Segoe UI", 18),
                          bg="#ffffff", fg="#000000", insertbackground="#000000")
            txt.pack(fill="both", expand=True)
            txt.focus_set()
            self._root = root
            self._text = txt
            self._ready.set()
            root.protocol("WM_DELETE_WINDOW", self._hide)
            root.mainloop()
        except Exception:
            log("notes window error: %s" % traceback.format_exc())
            self._ready.set()

    def _hide(self):
        try:
            self._root.withdraw()
        except Exception:
            pass

    def show(self):
        if self._root is None:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="notes-window", daemon=True)
                self._thread.start()
            self._ready.wait(8.0)
            return self._root is not None
        try:
            self._root.deiconify()
            self._root.lift()
            self._root.focus_force()
            self._text.focus_set()
            return True
        except Exception:
            log("notes window show failed: %s" % traceback.format_exc())
            return False

    def get_text(self):
        try:
            if self._text is None:
                return ""
            return self._text.get("1.0", "end-1c") or ""
        except Exception:
            return ""

    def clear(self):
        try:
            if self._text is not None:
                self._text.delete("1.0", "end")
                return True
        except Exception:
            pass
        return False


class Brain(object):
    def __init__(self, cfg, speaker, typer, screen, launcher):
        self.cfg = cfg
        self.speaker = speaker
        self.typer = typer
        self.screen = screen
        self.launcher = launcher
        self.dictating = False
        self.last_typed = ""
        self.last_chunk = ""
        self.last_spoken = ""
        self.pending = {}
        self._last_echo = 0.0
        self.listener_ref = None
        self.sys = SystemControl(cfg, speaker)
        self.chat = ChatBrain(cfg, lambda: self.speaker)
        self.notes = None
        self.last_heard = ""
        self._prev_heard = ""
        self._candidates = []
        self._last_long_hint = 0.0
        self._last_warn_write = 0.0
        self.quit = threading.Event()

    # ---------- helpers
    def say(self, text, clear=False):
        self.last_spoken = text
        self.speaker.say(text, clear=clear)

    def speak_text(self, text):
        """كلام نص طويل على أجزاء."""
        for i, chunk in enumerate(split_for_speech(text)):
            self.speaker.say(chunk)

    # ---------- entry
    def handle(self, raw, candidates=None):
        raw = (raw or "").strip()
        self._prev_heard = getattr(self, "last_heard", "")
        self.last_heard = raw
        self._candidates = [c for c in (candidates or []) if c and c.strip()]
        if not raw:
            return
        text = fem_normalize(normalize_ar(raw))
        if not text:
            return
        if not self.dictating:
            limit = int(self.cfg.get("max_command_words", 8) or 8)
            if len(text.split()) > limit:
                nwords = len(text.split())
                if nwords <= 30 and self.chat and looks_like_chat(text):
                    if self.chat.handle(text, raw):
                        return
                log("ignored long utterance (%d words): %s" % (nwords, text[:90]))
                now = time.time()
                if now - self._last_long_hint > 25:
                    self._last_long_hint = now
                    self.say("سمعت كلام طويل، مش أمر. قول الأمر لوحده.", clear=True)
                return
        forced = False
        wake = normalize_ar(self.cfg.get("wake_word", ""))
        if wake and wake in text:
            forced = True
            text = normalize_ar(text.replace(wake, " "))
        if self.dictating:
            self._handle_dictation(text, raw)
            return
        self._handle_command(text, raw, forced)

    # ---------- dictation
    def _dictation_text(self, raw):
        words = raw.split()
        out = ""
        i = 0
        while i < len(words):
            matched = False
            for n in (3, 2, 1):
                if i + n <= len(words):
                    phrase = normalize_ar(" ".join(words[i:i + n]))
                    if phrase in PUNCT:
                        sym = PUNCT[phrase]
                        if sym in (".", "،", "؟", "!", ":", ")"):
                            out = out.rstrip() + sym
                        elif sym == "(":
                            out = out.rstrip() + " ("
                        elif sym in ("\n", "\n\n"):
                            out = out.rstrip() + sym
                        else:
                            out = out.rstrip() + sym
                        i += n
                        matched = True
                        break
            if matched:
                continue
            w = words[i]
            if out and not out.endswith((" ", "\n", "(")):
                out += " "
            out += w
            i += 1
        return out.strip(" ")

    def _check_writable(self):
        """بيتحقق إن المؤشر في مكان بياخد كتابة، ويحذّر لو مش كده."""
        ok = None
        try:
            ok = self.screen.focus_accepts_text()
        except Exception:
            ok = None
        if ok is False:
            now = time.time()
            if now - getattr(self, "_last_warn_write", 0) > 15:
                self._last_warn_write = now
                self.say("المكان اللي فيه المؤشر مش بياخد كتابة. افتح حقل نص الأول.", clear=True)
            return False
        return True

    def _handle_dictation(self, text, raw):
        if text in DICTATION_END_C or text.startswith("خلص") or text.startswith("وقف الاملا") \
                or text.startswith("اقفل الاملا"):
            self.dictating = False
            self.say("تمام، قفلت الكتابة.")
            return
        if text.startswith("اسكت") or text == "بس":
            self.speaker.clear()
            return
        if "اقرا اللي كتبت" in text or "اقرا اللي كتبته" in text or text == "اقرا النص":
            if self.last_typed:
                self.speak_text(self.last_typed)
            else:
                self.say("لسه مكتبتش حاجة.")
            return
        if text in UNDO_WORDS_C:
            self.typer.undo()
            self.say("مسحت آخر حاجة.", clear=True)
            return
        if text in ("امسح", "امسحي", "امسح اللي كتبت", "امسح اللي كتبته"):
            n = len(self.last_chunk or "") + 1
            if n <= 1:
                self.typer.backspace(1)
            else:
                self.typer.backspace(min(n, 400))
                self.last_chunk = ""
            return
        if text in ("امسح حرف", "امسح حرف واحد"):
            self.typer.backspace(1)
            return
        if text in ("امسح كلمه", "امسح كلمة"):
            self.typer.backspace_word(1)
            return
        body = self._dictation_text(raw)
        if not body:
            return
        if not self._check_writable():
            return
        tail = "" if body.endswith("\n") else " "
        self.typer.type_text(body + tail)
        self.last_chunk = body
        self.last_typed = (self.last_typed + " " + body).strip() if self.last_typed else body

    # ---------- commands
    # ---------- أوامر
    def _pending_active(self):
        p = self.pending
        return bool(p) and time.time() < p.get("expires", 0)

    def _set_pending(self, action, seconds=18):
        self.pending = {"action": action, "expires": time.time() + seconds}

    def _clear_pending(self):
        self.pending = {}

    def _handle_command(self, text, raw, forced, fuzzy_ok=True):
        text = clean_fillers(text)
        if not text:
            return

        # --- جيميني: المفتاح والخصوصية
        if contains_any(text, ("حط مفتاح جيميني", "حطي مفتاح جيميني", "اعداد مفتاح",
                               "إعداد مفتاح", "عايز احط مفتاح", "مفتاح جيميني",
                               "اقرا المفتاح من الحافظه", "اقري المفتاح من الحافظه",
                               "خد المفتاح من الحافظه", "خدي المفتاح من الحافظه",
                               "المفتاح في الحافظه", "مفتاح في الحافظه")):
            if contains_any(text, ("امسح", "امسحي", "شيل", "شيلي", "الغي", "الغاء")):
                self.cfg["gemini_key"] = ""
                self.cfg["gemini_model"] = ""
                save_config(self.cfg)
                self.say("مسحت المفتاح. الحوار هيبقى بالقواعد بس.")
                return
            if contains_any(text, ("من الحافظه", "من الحافظة", "في الحافظه", "في الحافظة",
                                   "من الكليب", "نسخت", "خد", "خدي",
                                   "اقرا المفتاح", "اقري المفتاح")):
                if self.chat.set_key(clip_get()):
                    ok = False
                    try:
                        ok = bool(self.chat._models(self.chat.key()))
                    except Exception:
                        ok = False
                    if ok:
                        self.say("حفظت المفتاح، وهو شغال. اسألني أي حاجة.")
                    else:
                        self.say("حفظت المفتاح، بس معرفتش أتأكد منه دلوقتي.")
                else:
                    self.say("ملقتش مفتاح في الحافظة. انسخه الأول وبعدين قول: اقرا المفتاح من الحافظة.")
                return
            self.say("انسخ المفتاح على الجهاز، وبعدين قول: اقرا المفتاح من الحافظة. "
                     "وهو مش هيتقال بصوت ولا هيتكتب في اللوج.")
            return
        if contains_any(text, ("وضع الخصوصيه", "وضع الخصوصية", "خصوصيه", "خصوصية")):
            if contains_any(text, ("اقفل", "اقفلي", "الغي", "شغل", "شغلي", "اطفي", "ارجع", "بطل")):
                self.cfg["privacy_mode"] = False
                save_config(self.cfg)
                self.say("قفلت وضع الخصوصية. جيميني رجع شغال.")
                return
            self.cfg["privacy_mode"] = True
            save_config(self.cfg)
            self.say("وضع الخصوصية شغال. القواعد بس، ومش هبعت حاجة لجوجل.")
            return
        if contains_any(text, ("شغل جيميني", "شغلي جيميني", "جيميني شغال", "انتي متصله",
                               "إنتي متصلة", "حالة جيميني", "اخبار جيميني")):
            self.say(self.chat.status())
            return

        # --- تأكيد أو إلغاء أمر معلّق (ريستارت / إطفاء)
        if self._pending_active():
            action = self.pending.get("action")
            yes = any(w == text or w in text.split() for w in CONFIRM_WORDS) or \
                text.startswith(("ايوه", "تمام", "ماشي", "اكد", "اكدي", "يلا"))
            no = any(w == text or w in text.split() for w in CANCEL_WORDS) or \
                text.startswith(("لا ", "بلاش", "استني", "استنى", "الغاء", "الغي"))
            if action == "abort_power":
                if no:
                    self._clear_pending()
                    try:
                        subprocess.run(["shutdown", "/a"], capture_output=True, timeout=10)
                    except Exception:
                        pass
                    self.say("تمام، لغيت الإطفاء. الجهاز مش هيقفل.")
                    return
                # غير «بلاش»: الأوامر التانية تكمل عادي
            if yes:
                self._clear_pending()
                self._do_power(action)
                return
            if no:
                self._clear_pending()
                self.say("تمام، لغيت الموضوع.")
                return

        # --- قفل عيون
        if contains_any(text, ("اقفل عيون", "اقفلي عيون", "اقفلي البرنامج", "اغلقي عيون",
                                   "اقفل البرنامج", "اغلق عيون")) or text in ("خروج", "اخرج", "اخرجي"):
            self.say("تمام، هقفل عيون. تصبح على خير يا عم وفيق.")
            time.sleep(0.2)
            self.quit.set()
            return

        # --- سكون وتسجيل خروج
        if contains_any(text, ("سكون", "الجهاز ينام", "خليه ينام", "sleep")):
            self._set_pending("sleep")
            self.say("متأكد؟ هدخل الجهاز في السكون. قول أيوه أو لأ.")
            return
        if contains_any(text, ("تسجيل خروج", "اخرج من الحساب", "logoff", "sign out")):
            self._set_pending("logoff")
            self.say("متأكد إنك عايز تسجل خروج؟ قول أيوه أو لأ.")
            return

        # --- إعادة تشغيل / إطفاء الجهاز (بتأكيد)
        if contains_any(text, REBOOT_WORDS) and "شاشه" not in text:
            self._set_pending("restart")
            self.say("متأكد من إعادة التشغيل؟ قول أيوه أو لأ.")
            return
        if contains_any(text, SHUTDOWN_WORDS) and "عيون" not in text:
            self._set_pending("shutdown")
            self.say("متأكد إنك عايز تقفل الكمبيوتر؟ قول أيوه أو لأ.")
            return

        # --- تحية وشكر
        if len(text.split()) <= 8:
            if contains_any(text, SALAM_WORDS):
                self.say(random.choice(SALAM_REPLIES))
                return
            if contains_any(text, HOW_WORDS):
                self.say(random.choice(HOW_REPLIES))
                return
            if contains_any(text, DAY_WORDS):
                self.say(random.choice(DAY_REPLIES))
                return
        if contains_any(text, THANKS_WORDS):
            self.say(random.choice(THANKS_REPLIES))
            return

        # --- كلام مالوش لازمة يتسكت عليه
        if text in ("بلاش", "لا", "لأ", "لاء", "مش مهم", "خلاص", "معلش", "طيب", "تمام"):
            return

        # --- اسكت (أي صيغة، وبسرعة)
        words0 = text.split()
        first0 = words0[0] if words0 else ""
        if "فيديو" not in text and len(words0) <= 4 and (
                first0 in STOP_FIRST or contains_any(text, STOP_PHRASES)):
            self.speaker.clear()
            self.speaker.say("تحت أمرك")
            return

        # --- تاني / كرري
        if text in ("تاني", "كرر", "كرري", "قول تاني", "قولي تاني", "اعد", "اعدي", "قولها تاني"):
            if self.last_spoken:
                self.say(self.last_spoken)
            return

        # --- اقرا اللي كتبت
        if "اقرا اللي كتبت" in text or "اقرا اللي كتبته" in text or "قولي اللي كتبت" in text:
            if self.last_typed:
                self.speak_text(self.last_typed)
            else:
                self.say("لسه مكتبتش حاجة.")
            return

        # --- إيه اللي سمعتيه (تشخيص)
        if contains_any(text, ("اخر حاجه سمعتيها", "ايه اللي سمعتيه", "سمعتي ايه",
                               "انت سمعتي ايه", "ايه اخر حاجه سمعتيها", "قولي سمعتي ايه",
                               "سمعتيني ازاي")):
            heard = self._prev_heard
            if heard:
                self.say("سمعت: %s" % heard)
            else:
                self.say("لسه مسمعتش حاجة.")
            return

        # --- اختبار الميكروفون
        if contains_any(text, ("اختبر الميكروفون", "اختبر المايك", "جربي الميكروفون",
                                   "الميكروفون شغال", "سامعاني", "انت سامعاني", "بتسمعيني")):
            self.test_microphone()
            return


        # --- طريقة الكتابة
        if text in ("اكتب حرف حرف", "اكتب بالحروف"):
            self.cfg["type_method"] = "unicode"
            save_config(self.cfg)
            self.say("تمام، هكتب حرف حرف.")
            return
        if text in ("اكتب بالحافظه", "اكتب باللصق"):
            self.cfg["type_method"] = "clipboard"
            save_config(self.cfg)
            self.say("تمام، هكتب بالحافظة.")
            return

        # --- الحافظة: اقرا / احفظ / الصق
        if "الحافظه" in text or "الحافظة" in text or "اللي نسخت" in text or "النسخ" in text:
            val = clip_get()
            if "احفظ" in text or "خزن" in text or "ملف" in text:
                if not val:
                    self.say("الحافظة فاضية.")
                    return
                path = save_clipboard(val)
                if path:
                    self.say("حفظت اللي في الحافظة في ملف %s." % path)
                else:
                    self.say("معرفتش أحفظ الملف.")
                return
            if contains_any(text, ("اكتب", "الصق", "لزق", "حط", "انقل")):
                if not val:
                    self.say("الحافظة فاضية.")
                    return
                if not self._check_writable():
                    return
                try:
                    self.typer.type_text(val)
                except Exception:
                    log("paste clipboard failed: %s" % traceback.format_exc())
                    self.say("معرفتش ألصق اللي في الحافظة.")
                    return
                self.last_typed = val
                self.last_chunk = val
                self.say("لصقت اللي في الحافظة.")
                return
            if not val:
                self.say("الحافظة فاضية.")
                return
            if KEY_SCRUB_RE.search(val):
                self.say("في الحافظة مفتاح، مش هقراه بصوت. "
                         "قول: اقرا المفتاح من الحافظة، وأنا أحفظه.")
                return
            log("clipboard read: %d chars" % len(val))
            self.speak_text(val)
            return

        # --- نافذة الكتابة
        if contains_any(text, ("اقرا النافذه", "اقرا اللي في النافذه", "اقرا المربع",
                               "اقرا اللي في المربع", "اقري النافذه")):
            if self.notes is None:
                self.say("مفيش نافذة مفتوحة. قول: افتحي نافذة الكتابة.")
                return
            val = (self.notes.get_text() or "").strip()
            if val:
                self.speak_text(val)
            else:
                self.say("النافذة فاضية.")
            return
        if contains_any(text, ("امسح النافذه", "فضي النافذه", "امسحي النافذه")):
            if self.notes is not None and self.notes.clear():
                self.say("مسحت النافذة.")
            else:
                self.say("مفيش نافذة مفتوحة.")
            return
        if contains_any(text, ("افتح نافذه", "افتحي نافذه", "نافذه الكتابه", "نافذه جديده",
                               "نافذه الملاحظات", "نافذه نص")):
            if self.notes is None:
                self.notes = NotesWindow()
            if self.notes.show():
                self.say("فتحت النافذة. اكتب أو الزق فيها، وقول: اقرا النافذة.")
            else:
                # مفيش أدوات نافذة على الجهاز — المفكرة بديل شغال
                try:
                    self.launcher.open("notepad")
                    self.say("فتحت المفكرة بدل النافذة. اكتب فيها وقول: اقرا الشاشة.")
                except Exception:
                    self.say("معرفتش أفتح النافذة ولا المفكرة.")
            return

        # --- التشغيل التلقائي
        if contains_any(text, ("بطلي تشتغلي مع الويندوز", "مش عايزك تشتغلي مع الويندوز",
                                   "بطلي التشغيل التلقائي", "الغي التشغيل التلقائي")):
            self.cfg["autostart"] = False
            save_config(self.cfg)
            ok = set_autostart(False)
            self.say("تمام، مش هشتغل لوحدي مع الويندوز." if ok else "معرفتش ألغي التشغيل التلقائي.")
            return
        if contains_any(text, ("شغلي مع الويندوز", "خليكي تشتغلي مع الويندوز",
                                   "شغلي التشغيل التلقائي", "اشتغلي مع الويندوز")):
            self.cfg["autostart"] = True
            save_config(self.cfg)
            ok = set_autostart(True)
            self.say("تمام، هشتغل لوحدي كل مرة تدخل الويندوز." if ok else "معرفتش أظبط التشغيل التلقائي.")
            return

        # --- التحديث
        if contains_any(text, ("حدثي نفسك", "حدث نفسك", "اعملي تحديث", "نزلي التحديث",
                                   "جبي التحديث", "شوفي فيه تحديث")):
            self.say("بدور على تحديث.", clear=True)
            try:
                data, remote, why = check_update()
            except Exception:
                log("manual update error: %s" % traceback.format_exc())
                data, remote, why = None, None, "net"
            if data and apply_update(data, remote, self.cfg):
                self.say("نزلت النسخة %s، هحدّث نفسي وأرجع حالاً." % remote)
                time.sleep(3)
                relaunch(["--startup"])
                os._exit(0)
            if remote and _ver_tuple(remote) > _ver_tuple(VERSION):
                self.say("فيه نسخة %s بس مش عارفة أنزلها. هجرب تاني بعدين." % remote)
            elif why == "net":
                self.say("مش عارفة أوصل لجيت هاب. يمكن النت واقع دلوقتي.")
            else:
                self.say("مفيش تحديث، أنا على نسخة %s." % VERSION)
            return

        # --- إيه نسختك
        if contains_any(text, ("ايه نسختك", "إيه نسختك", "رقم النسخه", "رقم النسخة",
                               "نسختك كام", "انت نسخه كام", "اخر تحديث",
                               "إيه آخر تحديث", "ايه اخر تحديث")):
            when = self.cfg.get("installed_at") or "مش معروف"
            note = self.cfg.get("last_check_note") or ""
            msg = "أنا نسخة %s، اتنزلت %s." % (VERSION, when)
            if note:
                msg += " آخر فحص للتحديث: %s." % note
            self.say(msg)
            return
        if contains_any(text, ("بطلي التحديث التلقائي", "مش عايز تحديثات", "اقفلي التحديث")):
            self.cfg["auto_update"] = False
            save_config(self.cfg)
            self.say("تمام، مش هدور على تحديثات لوحدي.")
            return
        if contains_any(text, ("شغلي التحديث التلقائي", "خليكي تحدثي نفسك")):
            self.cfg["auto_update"] = True
            save_config(self.cfg)
            self.say("تمام، هدور على تحديثات كل شوية.")
            return

        # --- قائمة البرامج
        if text in ("ايه البرامج", "البرامج", "ايه اللي تعرفي تفتحيه", "قائمة البرامج"):
            self.launcher.list_apps()
            return

        # --- مساعدة
        if contains_any(text, ("مساعده كامله", "مساعده مفصله", "الاوامر كلها", "شرح كامل")):
            self.help_full()
            return
        if contains_any(text, ("مساعده", "ساعدني", "الاوامر", "بتعملي ايه", "تعملي ايه",
                                   "ايه اللي بتعرفي تعمليه", "اوامرك")):
            self.help()
            return

        # --- أوامر النوافذ والأزرار
        if self._window_or_button(text):
            return

        # --- الإملاء
        m = DICTATE_RE.match(text)
        if m or contains_any(text, ("اكتبلي", "اكتب لي", "املا لي", "املي", "سجللي",
                                     "ابدا الاملاء", "شغل الاملاء", "وضع الاملاء",
                                     "ابدا الكتابه", "ابدء الاملاء")):
            rest = ""
            m_raw = DICTATE_RAW_RE.match(raw)
            if m_raw:
                rest = m_raw.group(1).strip()
            elif m:
                rest = m.group(1).strip()
            self.dictating = True
            if rest:
                body = self._dictation_text(rest)
                if body and self._check_writable():
                    self.typer.type_text(body + ("" if body.endswith("\n") else " "))
                    self.last_chunk = body
                    self.last_typed = body
            self.say("مستعدة. اتكلم، وقول «خلص» لما تخلص.", clear=True)
            return

        # --- مواصفات الجهاز
        if contains_any(text, ("مواصفات الجهاز", "امكانيات الجهاز", "مواصفات الكمبيوتر",
                               "امكانيات الكمبيوتر", "الجهاز فيه ايه", "قولي مواصفات")):
            self.sys.speak_specs()
            return

        # --- الصوت
        if contains_any(text, ("الصوت كام", "مستوي الصوت", "الصوت اد ايه", "الصوت قد ايه")):
            self.sys.volume_report()
            return
        mnum = re.search(r"الصوت\s+(\d{1,3})\b", text)
        if mnum:
            self.sys.volume_set(int(mnum.group(1)))
            return
        mnum2 = re.search(r"(?:خلي|خليكي|اضبط|ظبط)\s+الصوت\s+(.+)$", text)
        if mnum2:
            val = parse_ar_number(mnum2.group(1))
            if val is not None:
                self.sys.volume_set(val)
                return
        if contains_any(text, ("اكتم الصوت", "كتم الصوت", "اكتمي", "mute")):
            self.sys.mute(True)
            return
        if contains_any(text, ("شغل الصوت", "فك الكتم", "الغاء الكتم", "unmute")):
            self.sys.mute(False)
            return
        if contains_any(text, ("علي الصوت", "ارفع الصوت", "زود الصوت", "الصوت عالي")):
            self.sys.volume_up()
            return
        if contains_any(text, ("وطي الصوت", "قلل الصوت", "نزل الصوت", "الصوت واطي")):
            self.sys.volume_down()
            return

        # --- الشاشة والديسكتوب
        if contains_any(text, ("اقفل الشاشة", "طفي الشاشة", "الشاشة تقفل", "اغلق الشاشة")):
            self.sys.monitor_off()
            self.say("قفلت الشاشة")
            return
        if contains_any(text, ("ديسكتوب", "سطح المكتب")) and not contains_any(text, OPEN_VERBS):
            self.sys.show_desktop()
            self.say("رحت للديسكتوب")
            return

        # --- قفل برنامج بالاسم
        mclose = re.match(r"^(?:اقفل|قفل|اغلق|غلق)\s+(?:البرنامج\s+)?(.+)$", text)
        if mclose:
            nm = mclose.group(1).strip()
            if nm not in ("عيون", "الكمبيوتر", "الجهاز", "النافذه", "الشباك", "الصفحه",
                          "الشاشه", "الويندوز"):
                exe = self.launcher.exe_for(nm) or nm
                self.sys.close_program(exe)
                return

        # --- مجلدات
        if contains_any(text, ("مجلد", "فولدر", "folder")) and contains_any(text, OPEN_VERBS):
            self.sys.open_folder(text)
            return

        # --- دوري على ملف
        mfind = re.search(r"(?:دور|بحث)\s+(?:لي\s+)?(?:علي|على|عن)\s+(?:ملف\s+)?(.+)$", text)
        if mfind:
            q = re.sub(r"^(?:اسمه|اسمها|باسم|بتاع)\s+", "", mfind.group(1).strip())
            self.sys.find_file(q)
            return
        if contains_any(text, ("افتح اول نتيجه", "افتح النتيجه الاولي", "افتح النتيجه الاولي",
                              "افتحي اول نتيجه")):
            self.sys.open_last_result(1)
            return

        # --- البحث في جوجل ويوتيوب
        msearch = re.search(r"(?:بحث|ابحث|دور)\s+(?:لي\s+)?في\s+(جوجل|يوتيوب|google|youtube)\s+"
                            r"(?:عن|علي|على)\s+(.+)$", text)
        if msearch:
            engine = "youtube" if "يوتيوب" in msearch.group(1) or "youtube" in msearch.group(1) else "google"
            self.sys.web_search(msearch.group(2).strip(), engine)
            return

        # --- فيديوهات يوتيوب
        if contains_any(text, ("اقرا الفيديوهات", "الفيديوهات اللي", "قول الفيديوهات",
                                   "اعرض الفيديوهات", "الفيديوهات")):
            self.read_videos()
            return
        if "فيديو" in text:
            if contains_any(text, ("وقف الفيديو", "اوقف", "اقفل الفيديو", "بس الفيديو")):
                self.press_key(VK_SPACE)
                self.say("وقفت الفيديو.")
                return
            if False:
                self.press_key(VK_SPACE)
                self.say("وقفت الفيديو.")
                return
            if contains_any(text, ("كمل الفيديو", "شغل الفيديو")) and \
                    not re.search(r"فيديو\s+\S+", fem_normalize(text)):
                self.press_key(VK_SPACE)
                self.say("تمام، شغلت الفيديو.")
                return
            mabout = re.search(r"فيديو\s+(?:عن|علي|على)\s+(.+)$", fem_normalize(text))
            if mabout:
                self.youtube_play_search(mabout.group(1).strip())
                return
            m = re.search(r"فيديو\s+(.+)$", fem_normalize(text))
            if m:
                self.play_video(m.group(1).strip())
                return

        # --- تشخيص: «جربي تفتحي كروم وقوليلي إيه حصل»
        if contains_any(text, ("جرب", "اختبر", "قوليلي ايه حصل", "ايه حصل")) and \
                contains_any(text, OPEN_VERBS) and "ميكروفون" not in text:
            name = extract_after_verb(text, OPEN_VERBS)
            if name:
                self.launcher.open(name, verbose=True)
                return

        # --- فتح برنامج
        if contains_any(text, OPEN_VERBS):
            name = extract_after_verb(text, OPEN_VERBS)
            if not name:
                self.say("أفتح إيه؟ قول الاسم بعد كلمة افتحي.")
                return
            self.launcher.open(name)
            return

        # --- الوقت والتاريخ
        if "هجري" in text:
            h = hijri_words()
            self.say(h or "معرفتش أحسب التاريخ الهجري.")
            return
        if ("تاريخ" in text or "النهارده" in text or "اليوم" in text) and "الساعه" not in text:
            self.say("%s، %s" % (date_words(), hijri_words()))
            return
        if "الساعه" in text or "الوقت" in text or "كام ساعه" in text or "الساعه كام" in text:
            self.say("%s، %s" % (time_words(), date_words()))
            return

        # --- قراية الشاشة
        if contains_any(text, READ_SCREEN_WORDS):
            focus_only = "السطر" in text or "التركيز" in text
            try:
                content = self.screen.read(focus_only=focus_only)
            except Exception:
                log("screen read error: %s" % traceback.format_exc())
                content = "حصلت مشكلة وأنا بقرا الشاشة."
            self.speak_text(content)
            return

        # --- مفيش فهم: نحاول نطابق بالتشابه، وبعدين نقول له هو سمع إيه بالظبط
        if fuzzy_ok:
            guess = fuzzy_best(text)
            if guess and fem_normalize(normalize_ar(guess[0])) == text:
                guess = None
            if guess:
                phrase, ratio = guess
                log("fuzzy match: %r -> %r (%.2f)" % (text, phrase, ratio))
                if ratio < 0.99:
                    self.say("فهمت: %s" % phrase)
                self._handle_command(fem_normalize(normalize_ar(phrase)), phrase, True, fuzzy_ok=False)
                return
            for cand in getattr(self, "_candidates", [])[1:4]:
                ct = fem_normalize(normalize_ar(cand))
                if not ct or ct == text:
                    continue
                g = fuzzy_best(ct, min_ratio=0.85)
                if g:
                    log("fuzzy from alternative: %r -> %r" % (cand, g[0]))
                    self._handle_command(fem_normalize(normalize_ar(g[0])), g[0], True, fuzzy_ok=False)
                    return
        # --- كلام مفتوح أو سؤال: الحوار
        if self.chat and self.chat.handle(text, raw):
            return
        self.echo_unknown(raw)

    def press_key(self, vk):
        try:
            send_key(vk)
        except Exception as e:
            log("press_key failed: %s" % e)

    def read_videos(self):
        try:
            titles = self.screen.video_titles(10)
        except Exception:
            log("video_titles error: %s" % traceback.format_exc())
            titles = []
        if not titles:
            self.say("مش لاقية فيديوهات. افتحي يوتيوب الأول.")
            return
        self.say("لقيت %d فيديو في الصفحة." % len(titles))
        for i, (nm, _ctrl) in enumerate(titles, 1):
            self.speaker.say("%d. %s" % (i, nm))

    def youtube_play_search(self, query):
        """يبحث في يوتيوب ويشغّل أول نتيجة فعلاً."""
        self.sys.web_search(query, "youtube")
        self.say("بدور على %s" % query)
        time.sleep(5)
        try:
            titles = self.screen.video_titles(5)
        except Exception:
            titles = []
        if titles:
            nm, ctrl = titles[0]
            if self.screen.click_item(ctrl):
                self.say("بشغل %s" % nm[:70])
                return
        self.say("فتحت نتايج البحث، قولي «شغلي الفيديو الأول».")

    def play_video(self, name):
        try:
            titles = self.screen.video_titles(15)
        except Exception:
            log("video_titles error: %s" % traceback.format_exc())
            titles = []
        if not titles:
            self.say("مش لاقية فيديوهات. افتحي يوتيوب الأول.")
            return
        nname = normalize_ar(name)
        idx = None
        for word, num in (("السادس", 6), ("الخامس", 5), ("الرابع", 4), ("التالت", 3),
                          ("التاني", 2), ("الاول", 1)):
            if word in nname:
                idx = num
                break
        target = None
        if idx:
            if idx <= len(titles):
                target = titles[idx - 1]
        else:
            for nm, ctrl in titles:
                nn = normalize_ar(nm)
                if nname and (nname in nn or nn in nname):
                    target = (nm, ctrl)
                    break
        if not target:
            self.say("مش لاقية الفيديو ده. قولي «اقري الفيديوهات» وأنا أقولك اللي موجود.")
            return
        ok = self.screen.click_item(target[1])
        if ok:
            self.say("بشغل %s" % target[0][:70])
        else:
            self.say("لاقيت الفيديو بس معرفتش أضغطه.")

    def echo_unknown(self, raw):
        """«سمعتك بتقول كذا» — أهم حاجة للتشخيص."""
        now = time.time()
        if not self.cfg.get("echo_unknown", True):
            return
        if now - getattr(self, "_last_echo", 0) < 4:
            return
        self._last_echo = now
        heard = (raw or "").strip()
        if len(heard.split()) > 16:
            heard = " ".join(heard.split()[:16]) + " …"
        if heard:
            self.say("سمعتك: %s. مش فاهمة." % heard, clear=True)
        else:
            self.say("مسمعتش حاجة. قرّب من الميكروفون.", clear=True)

    # ---------- نوافذ وأزرار
    def _window_or_button(self, text):
        if contains_any(text, ("اقفلي النافذه", "اقفل النافذه", "اقفلي الشباك", "اغلقي النافذه",
                                   "اقفلي الصفحه", "اقفل الصفحه")):
            try:
                send_combo([VK_MENU], VK_F4)
                self.say("قفلت النافذة.")
            except Exception as e:
                log("alt+f4 failed: %s" % e)
                self.say("معرفتش أقفل النافذة.")
            return True
        if contains_any(text, ("كبري النافذه", "كبر النافذه", "كبريها", "اعمليها كبيره",
                                   "كبري الشاشه", "تكبير النافذه")):
            try:
                send_combo([VK_LWIN], VK_UP)
            except Exception:
                pass
            return True
        if contains_any(text, ("صغري النافذه", "صغر النافذه", "صغريها", "اعمليها صغيره",
                                   "تصغير النافذه")):
            try:
                send_combo([VK_LWIN], VK_DOWN)
            except Exception:
                pass
            return True
        if contains_any(text, ("رجعي النافذه", "رجّعي النافذه", "رجعيها", "استرجاع النافذه")):
            try:
                send_combo([VK_LWIN], VK_UP)
            except Exception:
                pass
            return True
        if contains_any(text, ("روحي للتاني", "روحي للبرنامج التاني", "بدلي البرنامج",
                                   "روحي للنافذه التانيه", "غيري النافذه", "بدلي النافذه")):
            try:
                send_combo([VK_MENU], VK_TAB)
                self.say("اتنقلت للنافذة التانية.")
            except Exception:
                pass
            return True
        if contains_any(text, ("اضغطي انتر", "اضغط انتر", "دوسي انتر", "دوس انتر",
                                   "اضغطي اوك", "اضغطي اوكي", "دوسي اوكي", "اضغطي موافق",
                                   "اضغطي على موافق", "اضغطي علي موافق", "دوسي موافق",
                                   "اضغطي اوكي", "اضغطي ok")):
            try:
                send_key(VK_RETURN)
            except Exception:
                pass
            return True
        if contains_any(text, ("اضغطي الغاء", "اضغطي على الغاء", "دوسي الغاء", "اضغطي علي الغاء")):
            try:
                send_key(0x1B)  # Esc
            except Exception:
                pass
            return True
        if contains_any(text, ("اضغطي على التالي", "دوسي على التالي", "اضغطي التالي",
                                   "اضغطي على متابعه", "دوسي متابعه")):
            self.click_button(["التالي", "next", "متابعة", "متابعه", "تالي", "continue"])
            return True
        if contains_any(text, ("اضغطي على السابق", "دوسي على السابق", "اضغطي السابق")):
            self.click_button(["السابق", "back", "سابق", "رجوع"])
            return True
        if contains_any(text, ("اضغطي على الاول", "دوسي على الاول", "اضغطي الاول",
                                   "اضغطي على التاني", "دوسي على التاني", "اضغطي التاني",
                                   "اضغطي على التالت", "دوسي على التالت", "اضغطي التالت",
                                   "اضغطي على الرابع", "اضغطي على الخامس")):
            idx = 1
            for word, num in (("الخامس", 5), ("الرابع", 4), ("التالت", 3), ("التاني", 2), ("الاول", 1)):
                if word in text:
                    idx = num
                    break
            self.click_button(None, index=idx)
            return True
        m = re.search(r"(?:اضغطي|دوسي|اضغط|دوس)\s+(?:على|علي)\s+(.+)", text)
        if m:
            self.click_button([m.group(1).strip()])
            return True
        return False

    def click_button(self, names=None, index=None):
        """يدوّر على زرار في النافذة الحالية بالاسم أو بالترتيب ويضغطه."""
        try:
            auto = self.screen._uia()
            win = auto.GetForegroundControl()
            found = []

            def walk(ctrl, depth=0):
                if depth > 6 or len(found) > 120:
                    return
                try:
                    children = ctrl.GetChildren()
                except Exception:
                    return
                for ch in children:
                    try:
                        if ch.ControlTypeName in ("ButtonControl", "HyperlinkControl",
                                                  "MenuItemControl", "ListItemControl",
                                                  "TabItemControl", "CheckBoxControl"):
                            nm = (ch.Name or "").strip()
                            if nm:
                                found.append((nm, ch))
                    except Exception:
                        pass
                    walk(ch, depth + 1)

            walk(win)
            target = None
            if index:
                if 1 <= index <= len(found):
                    target = found[index - 1]
            else:
                wanted = [normalize_ar(n) for n in (names or []) if n]
                for nm, ctrl in found:
                    nn = normalize_ar(nm)
                    if any(w and (w == nn or w in nn or nn in w) for w in wanted):
                        target = (nm, ctrl)
                        break
            if not target:
                self.say("مش لاقية زرار بالاسم ده في النافذة اللي قدامك.")
                return
            nm, ctrl = target
            clicked = False
            try:
                ctrl.GetInvokePattern().Invoke()
                clicked = True
            except Exception:
                pass
            if not clicked:
                try:
                    ctrl.Click()
                    clicked = True
                except Exception:
                    pass
            if clicked:
                log("clicked button: %s" % nm)
                self.say("ضغطت على %s." % nm)
            else:
                self.say("لاقيت الزرار بس معرفتش أضغطه.")
        except Exception:
            log("click_button error: %s" % traceback.format_exc())
            self.say("حصلت مشكلة وأنا بدور على الزرار.")

    # ---------- طاقة
    def _do_power(self, action):
        if action == "sleep":
            self.sys.sleep()
            self.say("تمام، الجهاز هيدخل في السكون.")
            return
        if action == "logoff":
            self.sys.logoff()
            self.say("تمام، بسجل خروج.")
            return
        if action == "restart":
            try:
                subprocess.Popen(["shutdown", "/r", "/t", "15"], shell=False)
                self.pending = {"action": "abort_power", "expires": time.time() + 15}
                self.say("تمام، الجهاز هيعمل إعادة تشغيل بعد ١٥ ثانية. "
                         "لو غيرت رأيك قول «بلاش».")
            except Exception as e:
                log("restart failed: %s" % e)
                self.say("معرفتش أعمل إعادة تشغيل.")
        elif action == "shutdown":
            try:
                subprocess.Popen(["shutdown", "/s", "/t", "15"], shell=False)
                self.pending = {"action": "abort_power", "expires": time.time() + 15}
                self.say("تمام، الجهاز هيقفل بعد ١٥ ثانية. لو غيرت رأيك قول «بلاش».")
            except Exception as e:
                log("shutdown failed: %s" % e)
                self.say("معرفتش أقفل الجهاز.")

    # ---------- الميكروفون
    def test_microphone(self):
        try:
            import numpy as np
            import sounddevice as sd
        except Exception as e:
            log("mic test libs: %s" % e)
            self.say("معرفتش أختبر الميكروفون، مكتبة الصوت ناقصة.")
            return
        self.say("اتكلم دلوقتي لمدة تلات ثواني.", clear=True)
        peak = 0.0
        total = 0.0
        blocks = 0
        try:
            with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                                blocksize=BLOCK) as st:
                t0 = time.time()
                while time.time() - t0 < 3.0:
                    data, _ = st.read(BLOCK)
                    rms = float(np.sqrt(np.mean(np.square(data.astype(np.float32)))))
                    peak = max(peak, rms)
                    total += rms
                    blocks += 1
        except Exception as e:
            log("mic test failed: %s" % e)
            self.say("مش قادرة أفتح الميكروفون. اتأكد إنه متوصل ومش مستخدم في برنامج تاني.")
            return
        avg = total / max(1, blocks)
        log("mic test: peak=%.0f avg=%.0f threshold=%.0f" % (peak, avg, self.listener_threshold()))
        thr = self.listener_threshold()
        if peak >= thr * 2.5:
            self.say("سامعك واضح جدًا.")
        elif peak >= thr:
            self.say("سامعك، بس الصوت واطي شوية. قرّب من الميكروفون.")
        else:
            self.say("مش سامع أي صوت. اتأكد إن الميكروفون متوصل ومش مكتوم.")

    def listener_threshold(self):
        try:
            return float(self.listener_ref.threshold) if self.listener_ref else 220.0
        except Exception:
            return 220.0

    def help(self):
        self.say("أنا عيون. قول: «اكتب» وأنا بكتب اللي بتقوله، «اقرا الشاشة»، "
                 "«افتحي كروم»، «الساعة كام»، «اسكت»، «اقفلي عيون». "
                 "وللتفاصيل قول «مساعده كاملة».")

    def help_full(self):
        for line in (
            "الإملاء: «اكتب»، وبعدها اتكلم. ولما تخلص قول «خلص».",
            "الشاشة: «اقرا الشاشة»، أو «اقرا السطر».",
            "البرامج: «افتحي كروم»، «افتحي الوورد»، «افتحي الملفات»، «افتحي الإعدادات».",
            "الأزرار: «اضغطي انتر»، «اضغطي على التالي»، «اضغطي على الأول».",
            "النوافذ: «اقفلي النافذة»، «كبّري النافذة»، «صغّري النافذة»، «روحي للتاني».",
            "يوتيوب: «افتحي يوتيوب»، «اقري الفيديوهات»، «شغلي الفيديو الأول»، «وقفي الفيديو».",
            "الصوت: «علي الصوت»، «وطي الصوت»، «اكتمي»، «الصوت ٥٠».",
            "الشاشة: «اقفلي الشاشة»، «روحي للديسكتوب».",
            "الملفات: «افتحي مجلد التنزيلات»، «دوري على ملف اسمه كذا».",
            "البحث: «ابحثي في جوجل عن كذا»، «شغلي فيديو عن كذا».",
            "الحافظة: «اقرا اللي في الحافظة»، «احفظي اللي في الحافظة في ملف»، «اكتبي اللي في الحافظة».",
            "نافذة: «افتحي نافذة الكتابة»، «اقري النافذة»، «امسحي النافذة».",
            "الجهاز: «إيه مواصفات الجهاز».",
            "الوقت: «الساعة كام»، «التاريخ».",
            "الجهاز: «اعملي ريستارت» أو «اقفلي الكمبيوتر»، وأنا هسألك قبل ما أنفذ.",
            "الحوار: «إزيك»، «مين عملك»، «بتعرفي تعملي إيه»، وأي سؤال — وجيميني بيرد لو المفتاح موجود.",
            "الخصوصية: «وضع الخصوصية» يوقف الإرسال لجوجل، و«اقفلي وضع الخصوصية» يرجعه.",
            "المفتاح: «حطي مفتاح جيميني» وبعدها «اقري المفتاح من الحافظة».",
            "التشخيص: «اختبر الميكروفون»، «إيه اللي سمعتيه»، «جرّبي تفتحي كروم وقوليلي إيه حصل».",
            "التحديث: «حدثي نفسك»، «إيه نسختك».",
        ):
            self.speaker.say(line)

# ---------------------------------------------------------------- التشغيل

def single_instance_ok():
    if not IS_WIN:
        return True
    try:
        import ctypes
        ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\EyounWafiqSingleInstance")
        return ctypes.windll.kernel32.GetLastError() != 183
    except Exception:
        return True


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_NAME = "Eyoun"


def _pythonw_path():
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe":
        pw = exe.with_name("pythonw.exe")
        if pw.is_file():
            return str(pw)
    return str(exe)


def autostart_command():
    return '"%s" "%s" --startup' % (_pythonw_path(), Path(__file__).resolve())


def autostart_enabled():
    if not IS_WIN:
        return False
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ)
        v, _ = winreg.QueryValueEx(k, AUTOSTART_NAME)
        return str(v).strip() == autostart_command()
    except Exception:
        return False


def set_autostart(on):
    """تشغيل عيون تلقائي مع ويندوز من غير أي ضغطة (مفتاح Run في HKCU)."""
    if not IS_WIN:
        return False
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE)
        if on:
            winreg.SetValueEx(k, AUTOSTART_NAME, 0, winreg.REG_SZ, autostart_command())
            log("autostart installed: %s" % autostart_command())
        else:
            try:
                winreg.DeleteValue(k, AUTOSTART_NAME)
                log("autostart removed")
            except FileNotFoundError:
                pass
        return True
    except Exception as e:
        log("autostart failed: %s" % e)
        return False


CORE_MODULES = ("edge_tts", "speech_recognition", "sounddevice", "numpy",
                "uiautomation", "pycaw", "pyperclip", "miniaudio")


def missing_modules():
    import importlib
    missing = []
    for mod in CORE_MODULES:
        try:
            importlib.import_module(mod)
        except Exception:
            missing.append(mod)
    return missing


UPDATE_URLS = (
    # الأصول (assets) الأول — الريبو الرئيسي ممكن يبقى قديم
    "https://github.com/asdfg409/eyoun/releases/latest/download/eyoun.py",
    "https://raw.githubusercontent.com/asdfg409/eyoun/main/eyoun.py",
)

RELEASE_API = "https://api.github.com/repos/asdfg409/eyoun/releases/latest"

VERSION_RE = re.compile(r'^VERSION = "([0-9]+\.[0-9]+\.[0-9]+)"', re.M)


def _ver_tuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except Exception:
        return (0,)


def fetch_url(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "Eyoun/%s" % VERSION})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _local_hash():
    try:
        return hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest()
    except Exception:
        return ""


def _download_powershell(url):
    """خطة بديلة للتنزيل لو مكتبة بايثون فشلت."""
    if not IS_WIN:
        raise RuntimeError("powershell not available")
    APP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = APP_DIR / "dl_tmp.py"
    try:
        if tmp.is_file():
            tmp.unlink()
    except Exception:
        pass
    cmd = ("[Net.ServicePointManager]::SecurityProtocol=3072;"
           "try{Invoke-WebRequest -UseBasicParsing -Uri '%s?v=%d' -OutFile '%s'}"
           "catch{exit 1}" % (url, int(time.time()), tmp))
    try:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-Command", cmd], capture_output=True, timeout=180)
    except Exception as e:
        raise RuntimeError("powershell failed: %s" % e)
    if not tmp.is_file():
        raise RuntimeError("powershell produced no file")
    data = tmp.read_bytes()
    try:
        tmp.unlink()
    except Exception:
        pass
    return data


def download(url, timeout=30):
    """تنزيل مع إعادة محاولة + PowerShell كخطة بديلة."""
    last = None
    for _ in range(2):
        try:
            sep = "&" if "?" in url else "?"
            return fetch_url("%s%sv=%d" % (url, sep, int(time.time())), timeout=timeout)
        except Exception as e:
            last = e
            time.sleep(1.0)
    try:
        return _download_powershell(url)
    except Exception as e:
        log("download failed %s: %s / %s" % (url, last, e))
        raise last or e


def remote_tag():
    """رقم النسخة من GitHub API — مصدر مستقل عن الملف نفسه."""
    try:
        data = json.loads(download(RELEASE_API, timeout=20).decode("utf-8", "replace"))
        tag = (data.get("tag_name") or "").strip()
        m = re.search(r"([0-9]+\.[0-9]+\.[0-9]+)", tag)
        return m.group(1) if m else ""
    except Exception as e:
        log("release api failed: %s" % e)
        return ""


def check_update(force=False):
    """بيرجع (الملف الجديد أو None، أعلى نسخة على النت، السبب).

    السبب: new / same / net / bad
    """
    best = None
    best_ver = ""
    got_any = False
    for url in UPDATE_URLS:
        try:
            data = download(url)
        except Exception:
            continue
        got_any = True
        if len(data) < 20000:
            log("update: %s too small (%d)" % (url, len(data)))
            continue
        if b"#!/usr/bin/env python3" not in data[:300]:
            log("update: %s is not eyoun.py" % url)
            continue
        m = VERSION_RE.search(data.decode("utf-8", "ignore"))
        if not m:
            log("update: no VERSION in %s" % url)
            continue
        remote = m.group(1)
        log("update check: %s -> %s" % (url.rsplit("/", 2)[-2:], remote))
        if best is None or _ver_tuple(remote) > _ver_tuple(best_ver):
            best, best_ver = data, remote

    tag = remote_tag()
    tm = re.search(r"([0-9]+\.[0-9]+\.[0-9]+)", tag or "")
    tag = tm.group(1) if tm else ""
    if tag and (not best_ver or _ver_tuple(tag) > _ver_tuple(best_ver)):
        best_ver = tag

    if best is not None:
        same_bytes = hashlib.sha256(best).hexdigest() == _local_hash()
        if _ver_tuple(best_ver) > _ver_tuple(VERSION):
            return best, best_ver, "new"
        # نفس الرقم بس الملف مختلف => إصلاح نسخة بايظة (مش تنزيل نسخة أقدم)
        if _ver_tuple(best_ver) == _ver_tuple(VERSION) and (force or not same_bytes):
            return best, best_ver, "new"
        return None, best_ver, "same"
    if tag and _ver_tuple(tag) > _ver_tuple(VERSION):
        return None, tag, "net"
    if not got_any and not tag:
        return None, "", "net"
    return None, tag or "", "same"


def apply_update(data, remote_version, cfg=None):
    """بينزّل النسخة الجديدة مكان القديمة، بعد ما يتأكد إنها سليمة."""
    target = Path(__file__).resolve()
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        tmp = APP_DIR / "eyoun_new.py"
        tmp.write_bytes(data)
        import py_compile
        py_compile.compile(str(tmp), cfile=str(APP_DIR / "eyoun_new.pyc"), doraise=True)
        try:
            shutil.copy2(str(target), str(APP_DIR / "eyoun_prev.py"))
        except Exception:
            pass
        try:
            os.replace(str(tmp), str(target))
        except Exception:
            with open(str(target), "wb") as f:
                f.write(data)
        if cfg is not None:
            cfg["installed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            cfg["installed_version"] = remote_version
            save_config(cfg)
        log("updated %s -> %s" % (VERSION, remote_version))
        return True
    except Exception:
        log("update apply failed: %s" % traceback.format_exc())
        return False


def relaunch(args=()):
    try:
        subprocess.Popen([_pythonw_path(), str(Path(__file__).resolve())] + list(args),
                         cwd=str(APP_DIR), close_fds=True)
        log("relaunched with args %s" % (list(args),))
        return True
    except Exception as e:
        log("relaunch failed: %s" % e)
        return False


def update_watcher(cfg, speaker, brain, interval_h=6):
    """كل شوية بيسأل جيت هاب: فيه نسخة جديدة؟ لو فيه بيحدّث نفسه ويرجع."""
    while not brain.quit.is_set():
        for _ in range(int(interval_h * 3600 / 5)):
            if brain.quit.is_set():
                return
            time.sleep(5)
        try:
            data, remote, why = check_update()
        except Exception:
            data, remote = None, None
        if data and apply_update(data, remote, cfg):
            speaker.say("نزلت تحديث جديد للنسخة %s، هحدّث نفسي وأرجع في ثانية." % remote)
            time.sleep(4)
            relaunch(["--startup"])
            time.sleep(1)
            os._exit(0)


def selftest(cfg):
    import importlib
    checks = [
        ("edge-tts", "edge_tts"), ("speech_recognition", "speech_recognition"),
        ("sounddevice", "sounddevice"), ("numpy", "numpy"), ("uiautomation", "uiautomation"),
        ("pycaw", "pycaw"), ("pyperclip", "pyperclip"), ("miniaudio", "miniaudio"),
    ]
    results = []
    for label, mod in checks:
        try:
            importlib.import_module(mod)
            results.append((label, True))
        except Exception as e:
            results.append((label, False))
            log("selftest missing %s: %s" % (label, e))
    sp = Speaker(cfg)
    try:
        sp._speak_online("اختبار الصوت")
        results.append(("tts_online", True))
    except Exception as e:
        results.append(("tts_online", False))
        log("selftest tts failed: %s" % e)
    try:
        import sounddevice as sd
        with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=BLOCK) as st:
            st.read(BLOCK)
        results.append(("microphone", True))
    except Exception as e:
        results.append(("microphone", False))
        log("selftest mic failed: %s" % e)
    ok = [k for k, v in results if v]
    bad = [k for k, v in results if not v]
    log("SELFTEST ok=%s bad=%s" % (ok, bad))
    msg = "الفحص: %d تمام" % len(ok)
    if bad:
        msg += "، وفيه %d مش شغال: %s" % (len(bad), "، ".join(bad))
    sp._speak_text(msg) if not bad else sapi_speak(msg)
    return 0 if not bad else 1


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cfg = load_config()
    if "--version" in argv:
        print("%s %s" % (APP_NAME, VERSION))
        return 0
    if "--say" in argv:
        i = argv.index("--say")
        text = argv[i + 1] if i + 1 < len(argv) else ""
        if text:
            sp = Speaker(cfg)
            sp._speak_text(text)
        return 0
    if "--selftest" in argv:
        return selftest(cfg)
    if "--install-autostart" in argv:
        ok = set_autostart(True)
        print("autostart:", ok)
        return 0 if ok else 1
    if "--remove-autostart" in argv:
        ok = set_autostart(False)
        print("autostart removed:", ok)
        return 0 if ok else 1
    if "--check-update" in argv:
        data, remote, why = check_update()
        print("remote:", remote or "none", "| local:", VERSION, "| result:", why)
        return 0
    if cfg.get("installed_version") != VERSION:
        cfg["installed_version"] = VERSION
        cfg["installed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        save_config(cfg)
    scrub_log_file()
    if "--no-update" not in argv and cfg.get("auto_update", True):
        try:
            data, remote, why = check_update()
        except Exception:
            log("update check error: %s" % traceback.format_exc())
            data, remote, why = None, None, "net"
        cfg["last_check_note"] = {"new": "ولقيت نسخة %s" % (remote or ""),
                                  "same": "ومفيش تحديث",
                                  "net": "بس مش عارفة أوصل لجيت هاب",
                                  "bad": "بس الملف اللي نزل مش سليم"}.get(why, "")
        save_config(cfg)
        if data and apply_update(data, remote, cfg):
            try:
                sp0 = Speaker(cfg)
                sp0._speak_text("حدثت نفسي للنسخة %s، هرجع حالاً." % remote)
            except Exception:
                sapi_speak("حدثت نفسي، هرجع حالاً.")
            relaunch([a for a in argv if a == "--startup"])
            return 0

    if not single_instance_ok():
        log("another instance is running")
        speak_blocking_simple("عيون شغالة أصلاً يا عم وفيق.")
        return 0

    log("=== %s %s starting on %s ===" % (APP_NAME, VERSION, sys.platform))
    if "--startup" in argv:
        delay = float(cfg.get("startup_delay_s", 6) or 0)
        log("logon launch, waiting %.0fs for the desktop and audio" % delay)
        time.sleep(max(0.0, delay))
    missing = missing_modules()
    if missing:
        log("missing modules: %s" % ", ".join(missing))
    if any(m in missing for m in ("edge_tts", "speech_recognition", "sounddevice", "numpy")):
        speak_blocking_simple("عيون مش قادرة تشتغل. فيه مكتبات ناقصة. شغّل ملف التشغيل تاني.")
        return 2
    if cfg.get("autostart", True):
        try:
            if not autostart_enabled():
                set_autostart(True)
        except Exception as e:
            log("autostart check failed: %s" % e)
    speaker = Speaker(cfg)
    typer = Typer(cfg)
    screen = ScreenReader(cfg)
    launcher = AppLauncher(cfg, speaker)
    brain = Brain(cfg, speaker, typer, screen, launcher)

    audio_q = queue.Queue()
    listener = Listener(cfg, speaker, audio_q)
    recognizer = Recognizer(cfg, speaker, audio_q, brain)
    brain.listener_ref = listener

    speaker.start()
    time.sleep(0.2)
    listener.start()
    recognizer.start()
    if cfg.get("auto_update", True):
        try:
            threading.Thread(target=update_watcher,
                             args=(cfg, speaker, brain, float(cfg.get("update_check_hours", 6))),
                             daemon=True, name="updater").start()
        except Exception as e:
            log("updater thread failed: %s" % e)

    first = not (APP_DIR / "first_run_done").is_file()
    speaker.say("عيون شغالة يا عم وفيق، أنا معاك.")
    if first:
        time.sleep(0.5)
        brain.help()
        try:
            APP_DIR.mkdir(parents=True, exist_ok=True)
            (APP_DIR / "first_run_done").write_text(datetime.now().isoformat(), encoding="utf-8")
        except Exception:
            pass

    try:
        while not brain.quit.is_set():
            time.sleep(0.4)
    except KeyboardInterrupt:
        log("interrupted")
    log("shutting down")
    listener.shutdown()
    recognizer.shutdown()
    speaker.shutdown()
    time.sleep(1.0)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        err = traceback.format_exc()
        log("FATAL: " + err)
        reason = "حاجة مش معروفة"
        if "ModuleNotFoundError" in err or "ImportError" in err:
            reason = "فيه مكتبة ناقصة، ومحتاجة ملف التشغيل يتشغل تاني"
        elif "PermissionError" in err:
            reason = "مش قادرة أكتب في الملفات"
        elif "sounddevice" in err or "PortAudio" in err or "audio" in err.lower():
            reason = "مشكلة في الصوت أو الميكروفون"
        elif "winreg" in err:
            reason = "مشكلة في إعدادات الويندوز"
        try:
            speak_blocking_simple("عيون وقعت. السبب: %s. التفاصيل في ملف اللوج." % reason)
        except Exception:
            pass
        sys.exit(1)
