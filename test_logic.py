# -*- coding: utf-8 -*-
"""اختبارات المنطق الخالص — تشتغل على لينكس كمان (من غير ويندوز)."""
import sys, types, os
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eyoun as E

fails = []
def check(name, got, want):
    if got != want:
        fails.append("%s\n   got : %r\n   want: %r" % (name, got, want))

# --- تطبيع
check("norm hamza", E.normalize_ar("أفتح الشاشة"), "افتح الشاشه")
check("norm taa", E.normalize_ar("نقطة"), "نقطه")
check("norm tashkeel", E.normalize_ar("اكْتُب"), "اكتب")
check("norm digits", E.normalize_ar("الساعة ٥:٤٠"), "الساعه 5 40")
check("norm punctuation", E.normalize_ar("افتح كروم."), "افتح كروم")
check("norm ya", E.normalize_ar("على"), "علي")

# --- أرقام
check("num 0", E.ar_num(0), "صفر")
check("num 7", E.ar_num(7), "سبعة")
check("num 13", E.ar_num(13), "تلاتاشر")
check("num 21", E.ar_num(21), "واحد وعشرين")
check("num 40", E.ar_num(40), "أربعين")
check("num 45", E.ar_num(45), "خمسة وأربعين")
check("num 100", E.ar_num(100), "مية")
check("num 130", E.ar_num(130), "مية وتلاتين")
check("num 2026", E.ar_num(2026), "ألفين وستة وعشرين")
check("num 1990", E.ar_num(1990), "ألف وتسعمية وتسعين")

# --- الوقت والتاريخ
t = E.time_words(datetime(2026, 12, 30, 5, 40))
check("time 05:40", t, "الساعة دلوقتي خمسة و أربعين دقيقة الصبح")
check("time 23:05", E.time_words(datetime(2026,12,30,23,5)), "الساعة دلوقتي حداشر و خمسة دقايق بالليل")
check("time 13:15", E.time_words(datetime(2026, 12, 30, 13, 15)),
      "الساعة دلوقتي واحد و ربع بعد الضهر")
check("time 19:30", E.time_words(datetime(2026, 12, 30, 19, 30)),
      "الساعة دلوقتي سبعة و نص بالليل")
check("time 03:45", E.time_words(datetime(2026, 12, 30, 3, 45)),
      "الساعة دلوقتي أربعة إلا ربع بالليل")
check("time 12:00", E.time_words(datetime(2026, 12, 30, 12, 0)),
      "الساعة دلوقتي اتناشر بعد الضهر")
check("date", E.date_words(datetime(2026, 12, 30)), "النهارده الأربع تلاتين ديسمبر، سنة ألفين وستة وعشرين")

# --- هجري: 30 ديسمبر 2026 ≈ 20 رجب 1448
h = E.hijri_words(datetime(2026, 12, 30))
print("hijri:", h)
check("hijri month", "رجب" in h, True)
check("hijri year", "ألف وأربعمية وتمانية وأربعين" in h, True)

# --- الإملاء
class Stub:
    def __init__(self): self.said=[]; self.typed=[]; self.cleared=0
    def say(self, t, clear=False): self.said.append(t)
    def speak_text(self, t): self.said.append(t)
    def clear(self): self.cleared += 1
    def type_text(self, t): self.typed.append(t)
    def backspace(self, n=1): self.typed.append("<BS%d>" % n)
    def backspace_word(self, n=1): self.typed.append("<BSW%d>" % n)
    def undo(self): self.typed.append("<UNDO>")
    def read(self, focus_only=False): return "نص الشاشة"
    def open(self, name): self.said.append("OPEN:" + name)
    def list_apps(self): self.said.append("LIST")
    def busy(self): return False

class Spy(Stub):
    pass

def brain():
    b = E.Brain(dict(E.DEFAULT_CONFIG), None, None, None, None)
    s = Stub()
    b.speaker = s; b.typer = s; b.screen = s; b.launcher = s
    return b, s

b, s = brain()
b.handle("اكتب لي رسالة لمحمد")
check("dictate start", b.dictating, True)
check("dictate inline typed", s.typed, ["رسالة لمحمد "])
b.handle("انا هتأخر النهارده")
check("dictate typed 2", s.typed[-1], "انا هتأخر النهارده ")
b.handle("نقطة")
check("dictate punct", s.typed[-1], ". ")
b.handle("سطر جديد")
check("dictate newline", s.typed[-1], "\n")
b.handle("خلص")
check("dictate end", b.dictating, False)

b, s = brain()
b.handle("اقرا الشاشة")
check("read screen", s.said, ["نص الشاشة"])
b, s = brain()
b.handle("الساعة كام")
check("time cmd", "الساعة دلوقتي" in s.said[0], True)
b, s = brain()
b.handle("التاريخ")
check("date cmd", "النهارده" in s.said[0], True)
b, s = brain()
b.handle("افتح كروم")
check("open cmd", s.said, ["OPEN:كروم"])
b, s = brain()
b.handle("اسكت")
check("stop cmd cleared", s.cleared, 1)
b, s = brain()
b.handle("اقفل عيون")
check("exit cmd", b.quit.is_set(), True)
b, s = brain()
b.handle("ازيك يا عيون")
check("chit chat ignored", s.said, [])

# --- فتح البرامج: مطابقة الأسماء
L = E.AppLauncher(dict(E.DEFAULT_CONFIG), Stub())
check("app table has chrome", any(c=="chrome" for _,c in E.APPS), True)

# --- تقسيم النص
parts = E.split_for_speech("جملة اولى. " * 60, size=100)
check("split all short", all(len(p) <= 110 for p in parts), True)

print("\nFAILURES: %d" % len(fails))
for f in fails:
    print(" -", f)
sys.exit(1 if fails else 0)
