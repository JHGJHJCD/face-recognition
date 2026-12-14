"""בדיקת "אלבומים" (v2.2) בלי ממשק: תמונות / סרטון סינתטי / ZIP (כולל נתיבים זדוניים) / עצירה / תיקיית יעד בתוך תיקיית המקור.
המקור לפנים: תמונות ב-Pictures (או התיקייה הראשונה בארגומנטים) — נדרשת לפחות תמונה אחת עם פנים ברורות; הבדיקה משכפלת אותה
כך שלא צריך כמה אנשים שונים.
שימוש: test_albums.py [תיקיית תמונות]"""
import os
import shutil
import sys
import tempfile
import zipfile

import cv2

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import albums  # noqa: E402
from core.albums import _faces, build_albums, expand_sources, safe_name  # noqa: E402
from core.db import DEFAULTS, Database  # noqa: E402
from core.engine import FaceEngine  # noqa: E402
from core.utils import IMAGE_EXT, crop_square, imread, imwrite  # noqa: E402

NEVER = lambda: False  # noqa: E731
QUIET = lambda *a: None  # noqa: E731


def count_files(folder):
    return sum(len(fs) for _, _, fs in os.walk(folder))


# ---- שמות
assert safe_name('a:b*c?') == "a_b_c_", safe_name('a:b*c?')
assert safe_name("CON") == "CON_" and safe_name("") == "ללא שם" and safe_name("  x. ") == "x" and safe_name("דני כהן") == "דני כהן"
assert len(safe_name("א" * 200)) <= 60
print("safe_name OK")

# ---- חומר גלם: תמונה עם פנים ברורות
root = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~\\Pictures")
eng = FaceEngine()
st = dict(DEFAULTS)
work = tempfile.mkdtemp(prefix="albtest_")
newdb = lambda name: Database(eng.rec_name, os.path.join(work, name))  # noqa: E731
face_img = None
for d, _, fs in os.walk(root):
    for f in fs:
        if os.path.splitext(f)[1].lower() in IMAGE_EXT:
            p = os.path.join(d, f)
            img = imread(p, 1920)
            if img is not None and any(x.size >= 80 and x.det > 0.75 for x in _faces(eng, newdb("probe.db"), st, img, 36)):
                face_img = p
                break
    if face_img:
        break
assert face_img, f"לא נמצאה תמונה עם פנים ברורות תחת {root}"
# התמונה שנמצאה יכולה להכיל כמה אנשים — חותכים ממנה את הפנים הגדולות ביותר, כדי שלכל בדיקה יהיה אדם אחד מוגדר
big = imread(face_img, 1920)
fmax = max(_faces(eng, newdb("probe.db"), st, big, 36), key=lambda x: x.size)
face_img = os.path.join(work, "פנים.jpg")
imwrite(face_img, crop_square(big, fmax.bbox, margin=1.0, size=480))
clean = [x for x in _faces(eng, newdb("probe.db"), st, imread(face_img, 1920), 36) if x.size >= 60 and x.det > 0.65]
assert len(clean) == 1, f"החיתוך אמור להכיל פנים אחת, יש {len(clean)}"
print("face crop ready from:", os.path.basename(root))

src = os.path.join(work, "מקור תמונות")        # שם עברי בכוונה
os.makedirs(src)
for n in ("א", "ב"):
    shutil.copy2(face_img, os.path.join(src, f"תמונה {n}.jpg"))
dest = os.path.join(work, "יעד")
os.makedirs(dest)

# ---- א. תמונות, מאגר ריק → "לא מוכר 1" עם שני הקבצים
db = newdb("a.db")
res = build_albums(eng, db, st, [src], dest, QUIET, NEVER)
assert "error" not in res, res
assert res["images"] == 2 and len(res["people"]) == 1 and res["people"][0]["name"] == "לא מוכר 1", res
folder = os.path.join(res["dest"], res["people"][0]["dir"])
assert count_files(folder) == 2 and all(imread(os.path.join(folder, f)) is not None for f in os.listdir(folder)), os.listdir(folder)
assert os.path.isfile(res["zip"]) and zipfile.ZipFile(res["zip"]).testzip() is None
assert any(n.endswith("סיכום.txt") for n in zipfile.ZipFile(res["zip"]).namelist())
print("א. תמונות/לא מוכר OK ·", res["people"])

# ---- ב. פנים שהופיעו פעם אחת בלבד לא נשמרות, ולא נוצרת תיקייה
one = os.path.join(work, "אחת")
os.makedirs(one)
shutil.copy2(face_img, os.path.join(one, "x.jpg"))
r1 = build_albums(eng, newdb("b.db"), st, [one], dest, QUIET, NEVER)
assert r1["people"] == [] and r1["dest"] == "" and r1["single"] == 1, r1
print("ב. פנים בודדות OK")

# ---- ג. אדם רשום → תיקייה בשמו
db = newdb("c.db")
img = imread(face_img, 1920)
fc = max(_faces(eng, db, st, img, 36), key=lambda x: x.size)
pid = db.add_person("דני בדיקה")
db.add_sample(pid, fc.emb)
db.reload_gallery()
r2 = build_albums(eng, db, st, [src], dest, QUIET, NEVER, make_zip=False)
assert [p["name"] for p in r2["people"]] == ["דני בדיקה"] and r2["zip"] == "" and r2["people"][0]["count"] == 2, r2
print("ג. אדם רשום OK")

# ---- ד. סרטון סינתטי: לכל אדם לכל היותר per_person_max פריימים, במרווח של לפחות 2 שנ'
vid = os.path.join(work, "סרטון.mp4")
vw = cv2.VideoWriter(vid, cv2.VideoWriter_fourcc(*"mp4v"), 10, (640, 480))
canvas = cv2.resize(imread(face_img, 640), (640, 480))
for _ in range(80):      # 8 שניות → דגימות ב-0..7 → נשמרים 0,2,4,6
    vw.write(canvas)
vw.release()
r3 = build_albums(eng, db, st, [vid], dest, QUIET, NEVER, per_person_max=3, make_zip=False)
assert "error" not in r3 and r3["videos"] == 1 and len(r3["people"]) == 1, r3
n3 = r3["people"][0]["count"]
assert 1 <= n3 <= 3, n3
fr = [os.path.join(r3["dest"], r3["people"][0]["dir"], f) for f in os.listdir(os.path.join(r3["dest"], r3["people"][0]["dir"]))]
assert all(imread(p) is not None and p.endswith(".jpg") for p in fr)
r4 = build_albums(eng, db, st, [vid], dest, QUIET, NEVER, per_person_max=30, make_zip=False)
assert r4["people"][0]["count"] >= 3, r4          # עם תקרה גבוהה נשמרים יותר (רווח 2 שנ')
print(f"ד. סרטון OK · cap3→{n3} cap30→{r4['people'][0]['count']}")

# ---- ה. ZIP עם נתיבים זדוניים
zp = os.path.join(work, "חבילה.zip")
data = open(face_img, "rb").read()
with zipfile.ZipFile(zp, "w") as z:      # writestr (ולא write) — כדי ששמות זדוניים לא ינורמלו בדרך
    for name in ("ok/a.jpg", "../evil.jpg", "sub/../../evil2.jpg", "C:/evil3.jpg", "/abs.jpg"):
        z.writestr(zipfile.ZipInfo(name), data)
    z.writestr("notes.txt", "x")
tmp = tempfile.mkdtemp(dir=work)
items, skipped = expand_sources([zp], tmp)
assert len(items) == 1 and items[0][2] == "a.jpg", items
assert sum("נתיב חשוד" in s for s in skipped) == 4, skipped
assert not any(os.path.exists(os.path.join(d, "evil.jpg")) for d in (work, os.path.dirname(work), tmp, os.path.dirname(tmp)))
rz = build_albums(eng, db, st, [zp], dest, QUIET, NEVER, make_zip=False)
assert "error" not in rz and rz["skipped"], rz
print("ה. ZIP OK ·", len(skipped), "נדחו")

# ---- ו. עצירה: אחרי הקובץ הראשון — מסכמים מה שנאסף, בלי קריסה
calls = {"n": 0}


def stop_after_first():
    calls["n"] += 1
    return calls["n"] > 1


r5 = build_albums(eng, newdb("e.db"), st, [src], dest, QUIET, stop_after_first)
assert "error" not in r5 and r5["stopped"] is True and r5["images"] == 1, r5
print("ו. עצירה OK")

# ---- ז. יעד בתוך תיקיית המקור: אלבומים קודמים לא נסרקים שוב
before = len(expand_sources([src], tmp)[0])
build_albums(eng, newdb("f.db"), st, [src], src, QUIET, NEVER, make_zip=False)
assert len(expand_sources([src], tmp)[0]) == before, "תיקיית אלבומים נסרקה שוב"
print("ז. אי-סריקה חוזרת OK")

# ---- ח. קובץ לא תקין לא מפיל הכול
bad = os.path.join(work, "תקול")
os.makedirs(bad)
open(os.path.join(bad, "x.jpg"), "wb").write(b"not an image")
shutil.copy2(face_img, os.path.join(bad, "a.jpg"))
shutil.copy2(face_img, os.path.join(bad, "b.jpg"))
r6 = build_albums(eng, newdb("g.db"), st, [bad], dest, QUIET, NEVER, make_zip=False)
assert r6["notes"] and len(r6["people"]) == 1, r6
print("ח. קובץ פגום OK")

assert not any(n.startswith("faceid_albums_") for n in os.listdir(tempfile.gettempdir())), "תיקייה זמנית נשארה"
shutil.rmtree(work, ignore_errors=True)
print("OK")
