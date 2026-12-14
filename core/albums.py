"""אלבומים (v2.2): מעלים סרטון / תמונות / תיקייה / ZIP, והתוכנה מייצרת תיקיית תמונות לכל אדם שמופיע —
מוכר בשמו, לא-מוכר כ"לא מוכר N". מודול טהור (בלי Qt): נקרא מ-AlbumWorker ב-webui/backend.py ומ-tests/test_albums.py.
הכול מקומי — שום תמונה לא יוצאת מהמחשב (בלי Gemini)."""
import os
import re
import shutil
import tempfile
import time
import zipfile

import cv2
import numpy as np

from .utils import IMAGE_EXT, VIDEO_EXT, fmt_time, imread, jpg_bytes, short_path

FRAME_SIDE = 1280        # הצלע הארוכה של פריים שנשמר מסרטון
MIN_GAP = 2.0            # שניות מינימום בין שני פריימים של אותו אדם מאותו סרטון
UNK_JOIN = 0.50          # דמיון מינימלי לצירוף פנים לא-מוכרות לאותו "אדם" (בזמן הסריקה)
UNK_MERGE = 0.45         # דמיון מינימלי לאיחוד שתי קבוצות לא-מוכרות בסוף (כמו הקיבוץ של בדיקת סרטון)
MAX_TRACKS = 40          # תקרה לקבוצות לא-מוכרות פתוחות בו-זמנית (זיכרון)
ZIP_MAX = 6 << 30        # תקרת נפח לפריסת ZIP (הגנה מפצצת ZIP)
ALBUM_DIR = re.compile(r"^אלבומים \d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2}( \(\d+\))?$")   # תיקיות שהתוכנה עצמה יצרה — לא נסרקות שוב

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_name(name, default="ללא שם", limit=60):
    """שם תקין לתיקייה/קובץ ב-Windows: בלי תווים אסורים, בלי נקודה/רווח בסוף, בלי שמות שמורים."""
    s = _BAD.sub("_", str(name)).strip().strip(".").strip()[:limit].strip().strip(".").strip()
    if not s:
        return default
    return s + "_" if s.split(".")[0].lower() in _RESERVED else s


def _kind(path):
    ext = os.path.splitext(path)[1].lower()
    return "image" if ext in IMAGE_EXT else ("video" if ext in VIDEO_EXT else None)


# ---------------------------------------------------------------- קלט
def _unzip(zpath, tmp, items, skipped):
    """פורס תמונות/סרטונים מ-ZIP לתיקייה זמנית. שמות הקבצים בדיסק נקבעים בלבד (מספר + סיומת) — שום רכיב נתיב מתוך ה-ZIP לא נכנס אליהם,
    ובנוסף נדחים נתיבים חשודים (מוחלט, כונן, '..')."""
    label = os.path.basename(zpath)
    try:
        zf = zipfile.ZipFile(zpath)
    except (zipfile.BadZipFile, OSError):
        skipped.append(f"{label}: לא נפתח כקובץ ZIP")
        return
    with zf:
        sub = tempfile.mkdtemp(dir=tmp)
        total = 0
        for k, info in enumerate(zf.infolist()):
            if info.is_dir():
                continue
            raw = info.filename.replace("\\", "/")
            parts = [p for p in raw.split("/") if p]
            if (raw.startswith("/") or ".." in parts or (len(raw) > 1 and raw[1] == ":")):
                skipped.append(f"{label}: נתיב חשוד נדחה ({info.filename})")
                continue
            ext = os.path.splitext(raw)[1].lower()
            kind = "image" if ext in IMAGE_EXT else ("video" if ext in VIDEO_EXT else None)
            if kind is None:
                continue
            out = os.path.join(sub, f"{k:05d}{ext}")
            ok = True
            with zf.open(info) as src, open(out, "wb") as dst:
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > ZIP_MAX:      # גודל אמיתי ולא מה שהכותרת מצהירה
                        ok = False
                        break
                    dst.write(chunk)
            if not ok:
                os.remove(out)
                skipped.append(f"{label}: חרג מהנפח המותר ({ZIP_MAX >> 30}GB), נעצרה הפריסה")
                break
            items.append((out, kind, os.path.basename(raw)))


def expand_sources(paths, tmp):
    """קבצים/תיקיות/ZIP → ([(נתיב, "image"|"video", שם להצגה)], [הערות על מה שדולג])."""
    items, skipped, seen = [], [], set()

    def add(p, label=None):
        key = os.path.normcase(os.path.realpath(p))
        k = _kind(p)
        if k and key not in seen:
            seen.add(key)
            items.append((p, k, label or os.path.basename(p)))

    for p in paths:
        label = os.path.basename(p)
        if os.path.isdir(p):
            for d, dirs, fs in os.walk(p):
                dirs[:] = sorted(x for x in dirs if not ALBUM_DIR.match(x))
                for f in sorted(fs):
                    if os.path.splitext(f)[1].lower() == ".zip":
                        _unzip(os.path.join(d, f), tmp, items, skipped)
                    else:
                        add(os.path.join(d, f))
        elif not os.path.isfile(p):
            skipped.append(f"{label}: לא נמצא")
        elif os.path.splitext(p)[1].lower() == ".zip":
            _unzip(p, tmp, items, skipped)
        elif _kind(p):
            add(p)
        else:
            skipped.append(f"{label}: סוג קובץ שלא נתמך")
    return items, skipped


# ---------------------------------------------------------------- איסוף
class _Bucket:
    """מה שנאסף לאדם אחד: תמונות מקוריות (מועתקות כמות שהן) + פריימים מסרטונים (עד cap, הטובים ביותר, במרווח זמן)."""

    def __init__(self, cap):
        self.cap = cap
        self.files = {}          # נתיב -> (איכות, שם להצגה)
        self.frames = []         # {"q","t","src","name","jpg"}

    def add_file(self, path, q, name):
        if path not in self.files or q > self.files[path][0]:
            self.files[path] = (q, name)

    def offer_frame(self, src, t, q, name, make):
        """make() מייצר את ה-JPEG רק אם הפריים באמת נשמר (חיסכון בקידוד)."""
        near = next((e for e in self.frames if e["src"] == src and abs(e["t"] - t) < MIN_GAP), None)
        if near is not None:
            if q > near["q"]:
                near.update(q=q, t=t, jpg=make())
            return
        if len(self.frames) < self.cap:
            self.frames.append({"q": q, "t": t, "src": src, "name": name, "jpg": make()})
            return
        worst = min(self.frames, key=lambda e: e["q"])
        if q > worst["q"]:
            worst.update(q=q, t=t, src=src, name=name, jpg=make())

    def absorb(self, other):
        for p, (q, name) in other.files.items():
            self.add_file(p, q, name)
        self.frames = sorted(self.frames + other.frames, key=lambda e: -e["q"])[:self.cap]

    def count(self):
        return len(self.files) + len(self.frames)


class _Track:
    """אדם לא-מוכר בזמן הסריקה: וקטור ממוצע + מה שנאסף."""

    def __init__(self, emb, cap):
        self.sum, self.n, self.bucket = np.array(emb, np.float32), 1, _Bucket(cap)

    def centroid(self):
        return self.sum / (np.linalg.norm(self.sum) or 1.0)

    def join(self, emb):
        self.sum += emb
        self.n += 1


class _Collector:
    def __init__(self, db, st, cap):
        self.db, self.thr, self.cap = db, st["threshold"], cap
        self.known = {}          # pid -> _Bucket
        self.tracks = []
        self.single = 0          # פנים לא-מוכרות שהופיעו פעם אחת בלבד — לא נשמרות

    def _track(self, emb):
        best, bs = None, -1.0
        for t in self.tracks:
            s = float(t.centroid() @ emb)
            if s > bs:
                best, bs = t, s
        if best is not None and (bs >= UNK_JOIN or len(self.tracks) >= MAX_TRACKS):
            best.join(emb)
            return best
        t = _Track(emb, self.cap)
        self.tracks.append(t)
        return t

    def bucket_for(self, f):
        """הדלי של הפנים (מוכר לפי DB, אחרת קבוצה לא-מוכרת) או None אם הפנים קטנות/חלשות מדי ללא-מוכר."""
        pid, _ = self.db.match(f.emb, self.thr)
        if pid is not None:
            return self.known.setdefault(pid, _Bucket(self.cap))
        if not (f.size >= 60 and f.det > 0.65):
            return None
        return self._track(f.emb).bucket

    def finish(self):
        """מאחד קבוצות לא-מוכרות דומות, זורק את מי שנצפה פעם אחת בלבד. מחזיר [_Bucket] לפי גודל יורד."""
        tracks = sorted(self.tracks, key=lambda t: -t.n)
        merged = []
        for t in tracks:
            for m in merged:
                if float(m.centroid() @ t.centroid()) >= UNK_MERGE:
                    m.sum += t.sum
                    m.n += t.n
                    m.bucket.absorb(t.bucket)
                    break
            else:
                merged.append(t)
        keep = [t for t in merged if t.n >= 2]
        self.single += sum(1 for t in merged if t.n < 2)
        return [t.bucket for t in sorted(keep, key=lambda t: -t.bucket.count())]


def _quality(f):
    return float(f.size * (0.3 + f.frontal) * f.det)


def _faces(engine, db, st, img, min_size):
    """זיהוי + וקטורים; מדידה כפולה (תמונה+ראי) רק לפנים גבוליות — כמו סריקת התמונות הרגילה."""
    thr = st["threshold"]
    faces = [f for f in engine.detect(img, 0.55) if f.size >= min_size]
    engine.embed(img, faces, tta=False)
    edge = [f for f in faces if thr - 0.12 <= db.match(f.emb, thr)[1] < thr + 0.15]
    engine.embed(img, edge, tta=True)
    return faces


def _fit(img, side):
    if max(img.shape[:2]) > side:
        s = side / max(img.shape[:2])
        return cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    return img


def _lazy_jpg(frame):
    box = []

    def make():
        if not box:
            box.append(jpg_bytes(_fit(frame, FRAME_SIDE), 88))
        return box[0]
    return make


def _do_image(engine, db, st, col, path, label):
    img = imread(path, 1920)
    if img is None:
        raise RuntimeError("לא הצלחתי לקרוא את התמונה")
    for f in _faces(engine, db, st, img, 36):
        b = col.bucket_for(f)
        if b is not None:
            b.add_file(path, _quality(f), label)
    return img


def _do_video(engine, db, st, col, path, label, src, on_pct, stop):
    cap = cv2.VideoCapture(short_path(path))
    if not cap.isOpened():
        raise RuntimeError("לא הצלחתי לפתוח את הסרטון")
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
        every = max(1, int(round(fps * max(0.2, float(st["video_step"])))))
        idx = n = 0
        while not stop():
            if not cap.grab():
                break
            if idx % every == 0:
                ok, frame = cap.retrieve()
                if ok and frame is not None:
                    frame = _fit(frame, 1920)
                    make = _lazy_jpg(frame)
                    for f in _faces(engine, db, st, frame, 40):
                        b = col.bucket_for(f)
                        if b is not None:
                            b.offer_frame(src, idx / fps, _quality(f), label, make)
                    n += 1
                    on_pct(min(1.0, idx / total), frame if n % 3 == 1 else None)
            idx += 1
    finally:
        cap.release()


# ---------------------------------------------------------------- פלט
def _write_album(root, people):
    """people = [(שם, מוכר?, _Bucket)] → תיקייה לכל אדם. מחזיר [{"name","dir","count","known"}]."""
    out, used = [], set()
    for name, known, b in people:
        base = safe_name(name)
        d, k = base, 1
        while d.lower() in used:
            k += 1
            d = f"{base} ({k})"
        used.add(d.lower())
        folder = os.path.join(root, d)
        os.makedirs(folder)
        entries = [(q, "file", p, nm) for p, (q, nm) in b.files.items()] + [(e["q"], "frame", e, e["name"]) for e in b.frames]
        entries.sort(key=lambda x: -x[0])
        for i, (_, kind, x, nm) in enumerate(entries, 1):
            stem = safe_name(os.path.splitext(nm)[0], "תמונה", 40)
            if kind == "file":
                shutil.copy2(x, os.path.join(folder, f"{i:03d} {stem}{os.path.splitext(x)[1].lower()}"))
            else:
                with open(os.path.join(folder, f"{i:03d} {stem} {fmt_time(x['t']).replace(':', '-')}.jpg"), "wb") as f:
                    f.write(x["jpg"])
        out.append({"name": name, "dir": d, "count": len(entries), "known": known})
    return out


def _zip_dir(root):
    zpath = root + ".zip"
    base = os.path.dirname(root)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:      # JPEG כבר דחוס — בלי דחיסה, מהיר
        for d, _, fs in os.walk(root):
            for fn in fs:
                full = os.path.join(d, fn)
                z.write(full, os.path.relpath(full, base))
    return zpath


def build_albums(engine, db, st, sources, dest, progress, stop, per_person_max=30, make_zip=True):
    """sources = רשימת נתיבים (קובץ/תיקייה/ZIP) · dest = תיקיית יעד קיימת · progress(pct, frame|None, msg) · stop() → True לעצירה.
    מחזיר {"dest","zip","people":[{name,dir,count,known}],"images","videos","skipped","single","notes","stopped"} או {"error": ...}."""
    if not os.path.isdir(dest):
        return {"error": "תיקיית היעד לא קיימת."}
    tmp = tempfile.mkdtemp(prefix="faceid_albums_")
    try:
        items, skipped = expand_sources(sources, tmp)
        if not items:
            return {"error": "לא נמצאו תמונות או סרטונים בקבצים שנבחרו." + (" " + skipped[0] if skipped else "")}
        col = _Collector(db, st, max(1, int(per_person_max)))
        notes, n, n_img, n_vid = [], len(items), 0, 0
        for i, (path, kind, label) in enumerate(items):
            if stop():
                break
            lo = i * 100.0 / n
            progress(int(lo), None, f"{label} ({i + 1}/{n})")
            try:
                if kind == "image":
                    img = _do_image(engine, db, st, col, path, label)
                    n_img += 1
                    progress(int(lo), img if i % 5 == 0 else None, f"{label} ({i + 1}/{n})")
                else:
                    _do_video(engine, db, st, col, path, label, i,
                              lambda frac, fr, lo=lo, label=label, i=i: progress(int(lo + frac * 100.0 / n), fr, f"{label} ({i + 1}/{n})"),
                              stop)
                    n_vid += 1
            except Exception as e:      # קובץ אחד פגום לא מפיל את כל העבודה
                notes.append(f"{label}: {e}")
        stopped = stop()
        known = sorted(col.known.items(), key=lambda kv: -kv[1].count())
        people = [(db.names.get(pid, f"אדם {pid}"), True, b) for pid, b in known]
        people += [(f"לא מוכר {k}", False, b) for k, b in enumerate(col.finish(), 1)]
        res = {"dest": "", "zip": "", "people": [], "images": n_img, "videos": n_vid, "skipped": skipped,
               "single": col.single, "notes": notes, "stopped": stopped}
        if not people:
            return res
        progress(99, None, "כותב את האלבומים…")
        stamp = "אלבומים " + time.strftime("%Y-%m-%d %H-%M-%S")
        root = os.path.join(dest, stamp)
        k = 1
        while os.path.exists(root) or os.path.exists(root + ".zip"):      # שתי הרצות באותה שנייה לא דורסות ולא מתנגשות
            k += 1
            root = os.path.join(dest, f"{stamp} ({k})")
        os.makedirs(root)
        res["people"] = _write_album(root, people)
        with open(os.path.join(root, "סיכום.txt"), "w", encoding="utf-8-sig") as f:
            f.write(f"אלבומים · {time.strftime('%d/%m/%Y %H:%M')} · {n_img} תמונות, {n_vid} סרטונים\n\n")
            for p in res["people"]:
                f.write(f"{p['dir']}: {p['count']} תמונות\n")
        res["dest"] = root
        if make_zip:
            res["zip"] = _zip_dir(root)
        return res
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
