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
import traceback
import wave
from datetime import datetime
from pathlib import Path

APP_NAME = "عيون"
VERSION = "0.4.0"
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
    "auto_update": True,
    "update_check_hours": 6,
    "startup_delay_s": 6,
}

# ---------------------------------------------------------------- logging

_log_lock = threading.Lock()


def log(msg):
    line = "[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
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

FILLERS = ("لو سمحتي", "لو سمحت", "من فضلك", "يا عيون", "يا عيوني", "يا حبيبتي",
           "يا غاليه", "يا غالية", "ممكن", "بقى", "بقي", "كده", "دلوقتي", "طب", "يا")


def fem_normalize(text):
    """نسخة من النص بأفعال المؤنث محوّلة للمذكر (عشان المطابقة المرنة)."""
    words = [FEM_WORDS.get(w, w) for w in (text or "").split()]
    return " ".join(words)


def clean_fillers(text):
    t = text or ""
    for f in FILLERS:
        t = re.sub(r"(?<!\w)" + re.escape(f) + r"(?!\w)", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def contains_any(text, words):
    t2 = fem_normalize(text)
    return any(w in text or w in t2 for w in words)


def extract_after_verb(text, verbs):
    t = fem_normalize(text)
    best = None
    for v in verbs:
        i = t.find(v)
        if i >= 0 and (best is None or i < best[0]):
            best = (i, v)
    if best is None:
        return ""
    rest = t[best[0] + len(best[1]):].strip()
    rest = re.sub(r"^(?:يلي|يلى|لي|لى|علي|على|بس)\s+", "", rest)
    return rest.strip()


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
    """طابور كلام: بيستنى سكوت السماعة (NVDA) قبل ما يتكلم، وبيوقف الاستماع وهو بيتكلم."""

    def __init__(self, cfg):
        threading.Thread.__init__(self, name="speaker", daemon=True)
        self.cfg = cfg
        self.q = queue.Queue()
        self.speaking = threading.Event()
        self._stop = threading.Event()
        self._interrupt = threading.Event()
        self._lock = threading.Lock()
        self.last_text = ""
        self._np = None
        self._sd = None

    # ---- queue
    def say(self, text, clear=False):
        text = (text or "").strip()
        if not text:
            return
        if clear:
            self.clear()
        self.last_text = text
        self.q.put(text)

    def say_many(self, parts):
        for p in parts:
            self.say(p)

    def clear(self):
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        self._interrupt.set()
        self._stop_playback()

    def _stop_playback(self):
        try:
            if self._sd is not None:
                self._sd.stop()
        except Exception:
            pass

    def busy(self):
        return self.speaking.is_set() or not self.q.empty()

    # ---- audio out helpers
    def _quiet_before_speaking(self, max_wait=25.0):
        if not self.cfg.get("output_gate", True):
            return
        t0 = time.time()
        while time.time() - t0 < max_wait:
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
        tmp = path.with_suffix(".part")
        asyncio.run(gen())
        if path.is_file() and path.stat().st_size > 500:
            return path
        raise RuntimeError("edge-tts produced no audio")

    def _speak_online(self, text):
        import miniaudio
        path = self._synthesize(text)
        dec = miniaudio.decode_file(str(path), output_format=miniaudio.SampleFormat.SIGNED16,
                                    nchannels=1, sample_rate=24000)
        if self._interrupt.is_set():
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
                        time.sleep(2.0)   # النت بيكون لسه صاحي أول ما الجهاز يقوم
            log("edge-tts failed twice → SAPI fallback")
        sapi_speak(text)

    # ---- thread
    def run(self):
        if IS_WIN:
            com_init()
        log("speaker started")
        while not self._stop.is_set():
            try:
                text = self.q.get(timeout=0.3)
            except queue.Empty:
                continue
            if self._interrupt.is_set():
                self._interrupt.clear()
                continue
            self.speaking.set()
            try:
                self._quiet_before_speaking()
                if not self._interrupt.is_set():
                    self._speak_text(text)
            except Exception as e:
                log("speak error: %s" % traceback.format_exc())
            finally:
                self.speaking.clear()
                try:
                    self.q.task_done()
                except Exception:
                    pass

    def shutdown(self):
        self._stop.set()
        self.clear()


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
        while not self._stop.is_set():
            try:
                data, overflow = stream.read(BLOCK)
            except Exception as e:
                log("mic read error: %s" % e)
                time.sleep(0.3)
                continue
            now = time.time()
            blocked = self.speaker.speaking.is_set() or (gate and output_peak() > 0.004)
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
                    self.out.put(pcm)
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
        import speech_recognition as sr
        rec = sr.Recognizer()
        audio = self._to_audio_data(pcm)
        engine = self.cfg.get("asr_engine", "google")
        if engine == "vosk":
            return self._recognize_vosk(pcm)
        return rec.recognize_google(audio, language=self.cfg.get("asr_language", "ar-EG"))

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
                pcm = self.inq.get(timeout=0.4)
            except queue.Empty:
                continue
            t0 = time.time()
            try:
                text = self.recognize(pcm)
                self.fails = 0
                self.warned = False
                text = (text or "").strip()
                if text:
                    log("heard: %s (%.1fs)" % (text, time.time() - t0))
                    self.brain.handle(text)
                else:
                    log("heard nothing usable")
                    dur = len(pcm) / float(SAMPLE_RATE * 2)
                    if dur >= 1.0 and time.time() - self.last_complaint > 20:
                        self.last_complaint = time.time()
                        self.speaker.say("مسمعتش كلام واضح. قرّب من الميكروفون وقول تاني.",
                                         clear=True)
            except sr.UnknownValueError:
                dur = len(pcm) / float(SAMPLE_RATE * 2)
                log("asr: unclear speech (%.1fs)" % dur)
                if dur >= 1.0 and time.time() - self.last_complaint > 20:
                    self.last_complaint = time.time()
                    self.speaker.say("مسمعتش كلام واضح. قرّب من الميكروفون وقول تاني.", clear=True)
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


# ---------------------------------------------------------------- العقل: فهم الأوامر

PUNCT = {
    "نقطه": ".", "نقطه جديده": ".", "فاصله": "،", "علامه استفهام": "؟",
    "علامه تعجب": "!", "نقطتين": ":", "شرطه": "-", "قوس": "(", "قوسين": ")",
    "سطر جديد": "\n", "سطرين": "\n\n", "مسافه": " ", "سطر": "\n",
}

DICTATION_END = ("خلص", "خلصت", "قف الكتابه", "وقف الكتابه", "بس كده", "انتهيت",
                 "ستوب", "خلاص كده", "تمام كده", "كفايه", "كفايه كده", "وقفي الكتابه")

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

READ_SCREEN_WORDS = ("اقرا الشاشه", "اقرا لي الشاشه", "اقرالي الشاشه", "ايه علي الشاشه",
                     "ايه اللي علي الشاشه", "الشاشه", "النافذه", "اقرا الصفحه", "اقرا",
                     "وين انا", "شوف الشاشه", "اقرا التركيز", "اقرا السطر")


class Brain(object):
    def __init__(self, cfg, speaker, typer, screen, launcher):
        self.cfg = cfg
        self.speaker = speaker
        self.typer = typer
        self.screen = screen
        self.launcher = launcher
        self.dictating = False
        self.last_typed = ""
        self.last_spoken = ""
        self.pending = {}
        self._last_echo = 0.0
        self.listener_ref = None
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
    def handle(self, raw):
        raw = (raw or "").strip()
        if not raw:
            return
        text = normalize_ar(raw)
        if not text:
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

    def _handle_dictation(self, text, raw):
        if text in DICTATION_END or text.startswith("خلص"):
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
        if text in ("الغاء", "تراجع", "الغي"):
            self.typer.undo()
            self.say("مسحت آخر حاجة.", clear=True)
            return
        if text in ("امسح", "امسح حرف"):
            self.typer.backspace(1)
            return
        if text in ("امسح كلمه", "امسح كلمة"):
            self.typer.backspace_word(1)
            return
        body = self._dictation_text(raw)
        if not body:
            return
        tail = "" if body.endswith("\n") else " "
        self.typer.type_text(body + tail)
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

    def _handle_command(self, text, raw, forced):
        text = clean_fillers(text)
        if not text:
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
                                   "اقفل البرنامج", "اغلق عيون")) or text in ("خروج", "اخرجي"):
            self.say("تمام، هقفل عيون. تصبح على خير يا عم وفيق.")
            time.sleep(0.2)
            self.quit.set()
            return

        # --- إعادة تشغيل / إطفاء الجهاز (بتأكيد)
        if contains_any(text, REBOOT_WORDS) and "شاشه" not in text:
            self._set_pending("restart")
            self.say("متأكد إنك عايز أعمل إعادة تشغيل للكمبيوتر؟ قول «أيوه» أو «لأ».")
            return
        if contains_any(text, SHUTDOWN_WORDS) and "عيون" not in text:
            self._set_pending("shutdown")
            self.say("متأكد إنك عايز أقفل الكمبيوتر؟ قول «أيوه» أو «لأ».")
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

        # --- اسكت
        if text in ("اسكت", "اسكتي", "بس", "هدوء", "اقطع", "وقف", "قفي", "بلاش كلام", "اسكتي شويه"):
            self.speaker.clear()
            return

        # --- تاني / كرري
        if text in ("تاني", "كرري", "قولي تاني", "اعدي", "قوليها تاني"):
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

        # --- اختبار الميكروفون
        if contains_any(text, ("اختبر الميكروفون", "اختبر المايك", "جربي الميكروفون",
                                   "الميكروفون شغال", "سامعاني", "انت سامعاني", "بتسمعيني")):
            self.test_microphone()
            return

        # --- اقرا الحافظة
        if "الحافظه" in text and "اقرا" in text:
            try:
                import pyperclip
                val = (pyperclip.paste() or "").strip()
            except Exception:
                val = ""
            if val:
                self.speak_text(val)
            else:
                self.say("الحافظة فاضية.")
            return

        # --- طريقة الكتابة
        if text in ("اكتب حرف حرف", "اكتبي حرف حرف", "اكتب بالحروف"):
            self.cfg["type_method"] = "unicode"
            save_config(self.cfg)
            self.say("تمام، هكتب حرف حرف.")
            return
        if text in ("اكتب بالحافظه", "اكتبي بالحافظه", "اكتب باللصق"):
            self.cfg["type_method"] = "clipboard"
            save_config(self.cfg)
            self.say("تمام، هكتب بالحافظة.")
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
        if any(w in text for w in ("حدثي نفسك", "حدث نفسك", "اعملي تحديث", "نزلي التحديث",
                                   "جبي التحديث", "شوفي فيه تحديث")):
            self.say("بدور على تحديث.", clear=True)
            try:
                data, remote = check_update()
            except Exception:
                data, remote = None, None
            if data and apply_update(data, remote):
                self.say("نزلت النسخة %s، هحدّث نفسي وأرجع حالاً." % remote)
                time.sleep(3)
                relaunch(["--startup"])
                os._exit(0)
            else:
                self.say("مفيش تحديث جديد، أنا على أحدث نسخة.")
            return
        if any(w in text for w in ("بطلي التحديث التلقائي", "مش عايز تحديثات", "اقفلي التحديث")):
            self.cfg["auto_update"] = False
            save_config(self.cfg)
            self.say("تمام، مش هدور على تحديثات لوحدي.")
            return
        if any(w in text for w in ("شغلي التحديث التلقائي", "خليكي تحدثي نفسك")):
            self.cfg["auto_update"] = True
            save_config(self.cfg)
            self.say("تمام، هدور على تحديثات كل شوية.")
            return

        # --- قائمة البرامج
        if text in ("ايه البرامج", "البرامج", "ايه اللي تعرفي تفتحيه", "قائمة البرامج"):
            self.launcher.list_apps()
            return

        # --- مساعدة
        if contains_any(text, ("مساعده", "ساعدني", "الاوامر", "بتعملي ايه", "تعملي ايه",
                                   "ايه اللي بتعرفي تعمليه", "اوامرك")):
            self.help()
            return

        # --- أوامر النوافذ والأزرار
        if self._window_or_button(text):
            return

        # --- الإملاء
        m = DICTATE_RE.match(text)
        if m or contains_any(text, ("اكتبلي", "اكتب لي", "املا لي", "املي", "سجللي")):
            rest = ""
            m_raw = DICTATE_RAW_RE.match(raw)
            if m_raw:
                rest = m_raw.group(1).strip()
            elif m:
                rest = m.group(1).strip()
            self.dictating = True
            if rest:
                body = self._dictation_text(rest)
                if body:
                    self.typer.type_text(body + ("" if body.endswith("\n") else " "))
                    self.last_typed = body
            self.say("مستعدة، اتكلم وأنا بكتب. ولما تخلص قول: خلص.", clear=True)
            return

        # --- فيديوهات يوتيوب
        if any(w in text for w in ("اقرا الفيديوهات", "اقري الفيديوهات", "الفيديوهات اللي",
                                   "قولي الفيديوهات", "اعرضي الفيديوهات", "اقرا فيديوهات")):
            self.read_videos()
            return
        if "فيديو" in text:
            if any(w in text for w in ("وقفي", "اوقف", "اوقفي", "اقفلي الفيديو", "بس الفيديو")):
                self.press_key(VK_SPACE)
                self.say("وقفت الفيديو.")
                return
            if any(w in text for w in ("كملي", "كمل", "شغلي الفيديو", "شغل الفيديو")) and \
                    not re.search(r"فيديو\s+\S+", fem_normalize(text)):
                self.press_key(VK_SPACE)
                self.say("تمام، شغلت الفيديو.")
                return
            m = re.search(r"فيديو\s+(.+)$", fem_normalize(text))
            if m:
                self.play_video(m.group(1).strip())
                return

        # --- تشخيص: «جربي تفتحي كروم وقوليلي إيه حصل»
        if any(w in text for w in ("جرب", "اختبر", "قوليلي ايه حصل", "ايه حصل")) and \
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

        # --- مفيش فهم: نقول له هو سمع إيه بالظبط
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
            self.say("مش لاقية فيديوهات في الصفحة. افتحي يوتيوب الأول، وبعدين قولي «اقري الفيديوهات».")
            return
        self.say("لقيت %d فيديو في الصفحة." % len(titles))
        for i, (nm, _ctrl) in enumerate(titles, 1):
            self.speaker.say("%d. %s" % (i, nm))

    def play_video(self, name):
        try:
            titles = self.screen.video_titles(15)
        except Exception:
            log("video_titles error: %s" % traceback.format_exc())
            titles = []
        if not titles:
            self.say("مش لاقية فيديوهات في الصفحة. افتحي يوتيوب الأول.")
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
            self.say("سمعتك بتقول: %s. مش فاهمة الأمر ده. قول «مساعده»." % heard, clear=True)
        else:
            self.say("مسمعتش حاجة. قرّب من الميكروفون وقول تاني.", clear=True)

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
        self.say("أنا عيون. قولي: اكتب، وبعدها اتكلم وأنا بكتب في أي مكان. "
                 "اقرا الشاشة، أقرا لك اللي قدامك. افتحي كروم، أو أي برنامج. "
                 "اضغطي انتر، اضغطي على التالي، اقفلي النافذة، كبّري النافذة، روحي للتاني. "
                 "الساعة كام، أو التاريخ. اعملي ريستارت، أو اقفلي الكمبيوتر، وأنا هسألك الأول. "
                 "اختبر الميكروفون، عشان أقولك الصوت واضح ولا لأ. "
                 "اسكت، عشان أسكت. اقفلي عيون، عشان أقفل. "
                 "وأنا بحدّث نفسي لوحدي من على جيت هاب، فمش محتاج تنزّل حاجة تاني. "
                 "وقول «مساعده» في أي وقت تسمع ده تاني.")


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
    "https://raw.githubusercontent.com/asdfg409/eyoun/main/eyoun.py",
    "https://github.com/asdfg409/eyoun/releases/latest/download/eyoun.py",
)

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


def check_update():
    """بيرجع (الملف الجديد، رقم النسخة) لو فيه نسخة أحدث على جيت هاب."""
    for url in UPDATE_URLS:
        try:
            data = fetch_url(url)
        except Exception as e:
            log("update check failed %s: %s" % (url, e))
            continue
        if len(data) < 20000:
            log("update: %s looks too small (%d)" % (url, len(data)))
            continue
        head = data[:300]
        if b"#!/usr/bin/env python3" not in head:
            log("update: %s does not look like eyoun.py" % url)
            continue
        m = VERSION_RE.search(data.decode("utf-8", "ignore"))
        if not m:
            log("update: no VERSION in %s" % url)
            continue
        remote = m.group(1)
        log("update check: remote %s, local %s" % (remote, VERSION))
        if _ver_tuple(remote) > _ver_tuple(VERSION):
            return data, remote
        return None, None
    return None, None


def apply_update(data, remote_version):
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
            # لو الأقراص مختلفة أو الملف مقفول: نكتب فوقه مباشرة
            with open(str(target), "wb") as f:
                f.write(data)
        log("updated %s → %s" % (VERSION, remote_version))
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
            data, remote = check_update()
        except Exception:
            data, remote = None, None
        if data and apply_update(data, remote):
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
        data, remote = check_update()
        print("remote:", remote or "none", "| local:", VERSION)
        return 0
    if "--no-update" not in argv and cfg.get("auto_update", True):
        try:
            data, remote = check_update()
        except Exception:
            log("update check error: %s" % traceback.format_exc())
            data, remote = None, None
        if data and apply_update(data, remote):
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
