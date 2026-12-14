"""בדיקת "אלבום לכל ילד" (core/sorter.py) בלי ממשק, מקצה לקצה על תיקייה סינתטית:
שני אנשים × כמה תמונות, תמונה משותפת, סרטון, כפולה מדויקת, כפולה מוקטנת, תמונה מטושטשת, תמונה בלי פנים.
חומר הגלם: תמונה אחת עם לפחות שני אנשים ברורים תחת Pictures (או התיקייה שבארגומנט).
שימוש: test_sorter.py [תיקיית תמונות]"""
import hashlib
import os
import shutil
import sys
import tempfile

import cv2
import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import sorter  # noqa: E402
from core.engine import FaceEngine  # noqa: E402
from core.utils import IMAGE_EXT, crop_square, imread, imwrite, short_path  # noqa: E402

root = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~\\Pictures")
work = tempfile.mkdtemp(prefix="sorttest_")
sorter.PEOPLE_FILE = os.path.join(work, "people.npz")      # לא נוגעים בזיכרון האמיתי של התוכנה
eng = FaceEngine()

# ---- חומר גלם: תמונה עם שני אנשים ברורים לפחות
big = faces = None
for d, _, fs in os.walk(root):
    for f in fs:
        if os.path.splitext(f)[1].lower() in IMAGE_EXT:
            img = imread(os.path.join(d, f), 1920)
            if img is None:
                continue
            fc = [x for x in eng.detect(img, 0.6) if x.size >= 70]
            if len(fc) >= 2:
                eng.embed(img, fc)
                fc.sort(key=lambda x: -x.size)
                if float(fc[0].emb @ fc[1].emb) < 0.3:
                    big, faces = img, fc[:2]
                    break
    if big is not None:
        break
assert big is not None, f"לא נמצאה תמונה עם שני אנשים שונים וברורים תחת {root}"


def variants(face):
    out = [crop_square(big, face.bbox, margin=m, size=480) for m in (0.6, 0.9, 1.3)]
    M = cv2.getRotationMatrix2D((240, 240), 9, 1.0)
    out.append(cv2.warpAffine(out[1], M, (480, 480), borderValue=(90, 90, 90)))
    out.append(cv2.flip(out[2], 1))
    return out


A, B = variants(faces[0]), variants(faces[1])
src = os.path.join(work, "כל התמונות")           # שמות עבריים בכוונה
os.makedirs(os.path.join(src, "חנוכה"))
os.makedirs(os.path.join(src, "קיץ"))
for k, im in enumerate(A):
    imwrite(os.path.join(src, "חנוכה", f"א{k}.jpg"), im)
for k, im in enumerate(B):
    imwrite(os.path.join(src, "קיץ", f"ב{k}.jpg"), im)
imwrite(os.path.join(src, "קיץ", "יחד.jpg"), np.hstack([A[1], B[1]]))
shutil.copy2(os.path.join(src, "חנוכה", "א0.jpg"), os.path.join(src, "קיץ", "העתק.jpg"))          # כפולה מדויקת
imwrite(os.path.join(src, "קיץ", "קטן.jpg"), cv2.resize(A[2], (240, 240), interpolation=cv2.INTER_AREA))   # אותה תמונה מוקטנת
imwrite(os.path.join(src, "קיץ", "מרוח.jpg"), cv2.GaussianBlur(crop_square(big, faces[1].bbox, margin=2.0, size=480), (0, 0), 14))
rng = np.random.default_rng(1)
imwrite(os.path.join(src, "נוף.jpg"), rng.integers(0, 255, (300, 400, 3), dtype=np.uint8))
os.makedirs(os.path.join(src, "שם זהה"))
imwrite(os.path.join(src, "שם זהה", "א1.jpg"), crop_square(big, faces[0].bbox, margin=1.6, size=480))      # אותו שם קובץ, תיקייה אחרת
vid = os.path.join(src, "חנוכה", "סרטון.mp4")
vw = cv2.VideoWriter(os.path.join(work, "v.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), 4, (480, 480))
for k in range(16):
    vw.write(A[k % len(A)])
vw.release()
shutil.move(os.path.join(work, "v.mp4"), vid)
assert cv2.VideoCapture(short_path(vid)).isOpened(), "הסרטון הסינתטי לא נפתח"


def snapshot(folder):
    out = {}
    for d, _, fs in os.walk(folder):
        for f in fs:
            p = os.path.join(d, f)
            out[os.path.relpath(p, folder)] = (hashlib.md5(open(p, "rb").read()).hexdigest(), os.path.getmtime(p))
    return out


before = snapshot(src)
print("source ready:", len(before), "files")

# ---- סריקה
seen = []
ses = sorter.scan(eng, src, lambda p, msg, c, t: seen.append((p, msg)))
assert seen and seen[-1][0] == 1.0 and any("חנוכה" in m for _, m in seen), seen[-3:]
assert not ses.skipped, ses.skipped
c = ses.counts()
assert c["photos"] == len(before) - 1 and c["videos"] == 1, c
assert len(ses.groups) == 2, [len(g["files"]) for g in ses.groups]
infos = [ses.group_info(i) for i in range(2)]
ga = next(i for i in infos if i["videos"] == 1)          # הקבוצה של א' היא זו שיש בה הסרטון
gb = next(i for i in infos if i["id"] != ga["id"])
assert ga["videos"] == 1 and gb["videos"] == 0 and all(i["known"] is None for i in infos), infos
assert all(len(i["thumbs"]) >= 3 and ses.thumbs[i["thumbs"][0]][:2] == b"\xff\xd8" for i in infos)
rel = {f["rel"]: f for f in ses.files}
assert rel[os.path.join("קיץ", "מרוח.jpg")]["blurry"], "התמונה המרוחה לא סומנה כמטושטשת"
assert not rel["נוף.jpg"]["blurry"] and not any(rel[os.path.join("חנוכה", f"א{k}.jpg")]["blurry"] for k in range(5))
assert rel[os.path.join("קיץ", "העתק.jpg")]["dup"] != rel[os.path.join("חנוכה", "א0.jpg")]["dup"], "כפולה מדויקת: בדיוק אחת מהשתיים בצד"
assert rel[os.path.join("קיץ", "קטן.jpg")]["dup"], "העותק המוקטן לא סומן ככפולה"
ndup = sum(f["dup"] for f in ses.files)
assert ndup == 2, [f["rel"] for f in ses.files if f["dup"]]
print("scan OK: groups", [(i["photos"], i["videos"]) for i in infos], "dups", ndup)

# ---- שמות → תכנון
names = {str(ga["id"]): "מוישי", str(gb["id"]): "  שרי:כהן "}      # תו אסור ורווחים — השם מנוקה
sorter.maybes(ses, names)
pl = sorter.plan(ses, names, (), {"rest": True, "aside": True}, work)
got = {r["name"]: r for r in pl["kids"]}
assert set(got) == {"מוישי", "שרי_כהן"}, got
assert got["מוישי"]["videos"] == 1 and pl["shared"] == 1 and pl["dups"] == 2 and pl["blurry"] == 1, pl
assert pl["rest"]["photos"] == 1 and pl["free"] > 0 and pl["bytes"] > 0, pl
slim = sorter.plan(ses, names, (), {"rest": True, "aside": True, "slim": True}, work)
assert slim["bytes"] < pl["bytes"], (slim["bytes"], pl["bytes"])
assert sorter.plan(ses, {}, (), {}, work)["kids"] == []
print("plan OK:", {k: (v["photos"], v["videos"]) for k, v in got.items()})

# ---- העתקה
dest = os.path.join(work, "כל התמונות - מסודר")
steps = []
res = sorter.build(ses, names, (), {"rest": True, "aside": True}, dest, lambda p, m: steps.append(p))
assert "error" not in res and not res["errors"] and steps[-1] == 1.0, res
ls = lambda *p: sorted(os.listdir(os.path.join(res["root"], *p)))  # noqa: E731
assert "יחד.jpg" in ls("מוישי") and "יחד.jpg" in ls("שרי_כהן") and "סרטון.mp4" in ls("מוישי"), (ls("מוישי"), ls("שרי_כהן"))
assert "א1.jpg" in ls("מוישי") and "א1 (2).jpg" in ls("מוישי"), ls("מוישי")      # שני קבצים באותו שם — שניהם נשמרו
assert ls(sorter.REST) == ["נוף.jpg"], ls(sorter.REST)
assert len(ls(sorter.ASIDE, sorter.DUPS)) == 2 and ls(sorter.ASIDE, sorter.BLURRY) == ["מרוח.jpg"]
assert "סיכום.txt" in ls() and sorter.MARKER in ls()
assert all(imread(os.path.join(res["root"], "מוישי", f)) is not None for f in ls("מוישי") if f.endswith(".jpg"))
total = sum(len(fs) for _, _, fs in os.walk(res["root"])) - 2
assert total == res["copied"] == len(before) + 1, (total, res["copied"], len(before))       # כל קובץ פעם אחת + התמונה המשותפת פעמיים
assert snapshot(src) == before, "תיקיית המקור השתנתה!"
print("build OK:", res["copied"], "files →", os.path.basename(res["root"]))

# ---- אותו יעד שוב → תיקייה חדשה לצידו; מצב חסכוני → התמונה המשותפת היא אותו קובץ בשני המקומות
res2 = sorter.build(ses, names, (), {"rest": False, "aside": False, "slim": True}, dest)
assert res2["root"] == dest + " (2)" and not os.path.exists(os.path.join(res2["root"], sorter.REST)), res2["root"]
assert os.stat(os.path.join(res2["root"], "מוישי", "יחד.jpg")).st_nlink == 2, "מצב חסכוני לא יצר קישור"
assert not os.path.exists(os.path.join(res2["root"], sorter.ASIDE)), "בלי 'בצד' — לא נוצרת תיקיית בצד"
assert len(os.listdir(os.path.join(res2["root"], "מוישי"))) == len(ls("מוישי")) + 2, "בלי 'בצד' — שתי הכפולות חוזרות לאלבום"

# ---- שני שמות שנבדלים רק באותיות גדולות/קטנות = אותה תיקייה ב-Windows: ילד אחד, ושום קובץ לא נדרס
same = {str(ga["id"]): "Moshe", str(gb["id"]): "moshe"}
assert [r["name"] for r in sorter.plan(ses, same, (), {}, work)["kids"]] == ["Moshe"], sorter.plan(ses, same, (), {}, work)["kids"]
res4 = sorter.build(ses, same, (), {"rest": False, "aside": False}, dest)
on_disk = sum(len(fs) for _, _, fs in os.walk(res4["root"])) - 2
assert os.listdir(res4["root"]).count("Moshe") == 1 and on_disk == res4["copied"], (os.listdir(res4["root"]), on_disk, res4["copied"])
# שם שמתנגש בתיקיות של התוכנה עצמה מקבל סיומת
assert [r["name"] for r in sorter.plan(ses, {str(ga["id"]): sorter.REST}, (), {}, work)["kids"]] == [sorter.REST + "_"]
assert sorter._clean({"²": "x", "abc": "y", "1": " "}) == {}
print("same-name OK")

# ---- יעד בתוך המקור נדחה; בלי שמות נדחה; עצירה באמצע
assert "error" in sorter.build(ses, names, (), {}, os.path.join(src, "פנימי"))
assert not os.path.exists(os.path.join(src, "פנימי")) and "error" in sorter.build(ses, {}, (), {}, dest)
n = [0]


def stop_soon():
    n[0] += 1
    return n[0] > 3


res3 = sorter.build(ses, names, (), {}, dest, stop=stop_soon)
assert res3["stopped"] and 0 < res3["copied"] < res["copied"], res3
assert snapshot(src) == before
print("edge cases OK")

# ---- פעם שנייה: התוכנה זוכרת את הילדים, ולא סורקת תיקייה שהיא עצמה יצרה
shutil.copytree(res["root"], os.path.join(src, "פלט ישן"))
assert len(sorter.list_media(src)) == len(before), "תיקייה מסומנת נסרקה שוב"
shutil.rmtree(os.path.join(src, "פלט ישן"))
ses2 = sorter.scan(eng, src)
known = sorted(g["known"] for g in ses2.groups)
assert known == ["מוישי", "שרי_כהן"], known
ses3 = sorter.scan(eng, src, stop=lambda: True)
assert ses3.files == [] and ses3.groups == []
print("memory OK:", known)

if os.environ.get("SORTER_KEEP"):          # משאיר עותק של תיקיית המקור הסינתטית, לבדיקת הממשק ביד
    shutil.copytree(src, os.environ["SORTER_KEEP"], dirs_exist_ok=True)
shutil.rmtree(work, ignore_errors=True)
print("ALL OK")
