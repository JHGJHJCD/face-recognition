"""אלבום לכל ילד — ליבת המיון (בלי Qt, בלי מסד נתונים, בלי ענן).

המסע:  scan() סורק תיקייה (תמונות + סרטונים) ומחזיר Session עם קבוצות פנים  →  המשתמש נותן שמות  →
maybes() מציע פנים גבוליות ("גם זה מוישי?")  →  plan() מחשב מה ייווצר וכמה מקום  →  build() מעתיק.
התיקייה המקורית נקראת בלבד. נקרא מ-sorter/backend.py ומ-tests/test_sorter.py."""
import datetime
import hashlib
import io
import os
import shutil
import time

import cv2
import numpy as np

from .albums import safe_name
from .db import cluster_embeddings
from .engine import sharpness
from .utils import DATA_DIR, IMAGE_EXT, VIDEO_EXT, _jpeg_max_side, crop_square, jpg_bytes, short_path

CLUSTER_T = 0.48     # דמיון מינימלי בין שתי פנים באותה קבוצה
MERGE_T = 0.60       # שתי קבוצות שהמרכזים שלהן דומים כל כך = אותו אדם
MIN_GROUP = 3        # קבוצה מוצגת למשתמש רק אם האדם מופיע בלפחות כך וכך קבצים
MAX_GROUPS = 30      # לא שואלים "מי זה?" יותר מכך
GUESS_T = 0.30       # "אולי זה מוישי?" — רמז לקבוצה שדומה לקבוצה קודמת
AUTO_T = 0.45        # פנים בודדות שדומות לילד מעל הסף הזה מצורפות לבד
MAYBE_T = 0.33       # בין זה ל-AUTO_T שואלים את המשתמש
KNOWN_T = 0.45       # זיהוי ילד מהפעם הקודמת
MIN_FACE = 40
VIDEO_SAMPLES = 240  # מקסימום פריימים שנבדקים בסרטון אחד
VIDEO_JOIN = 0.50
FACE_BLUR, IMG_BLUR, VERY_BLUR = 12.0, 30.0, 8.0   # חדות (שונות לפלסיאן); כויל על תיקיית בדיקה קטנה בלבד
DUP_BITS = 2         # הבדל מרבי בטביעת התמונה (64 ביט) כדי להיחשב כפולה
MARKER = ".album-per-child"          # קובץ סימון בתיקייה שהתוכנה יצרה — לא נסרקת שוב
PEOPLE_FILE = os.path.join(DATA_DIR, "sorter_people.npz")
REST, ASIDE, DUPS, BLURRY = "שאר התמונות", "בצד", "כפולות", "מטושטשות"
MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"]


def kind_of(path):
    ext = os.path.splitext(path)[1].lower()
    return "image" if ext in IMAGE_EXT else ("video" if ext in VIDEO_EXT else None)


def list_media(src):
    """כל התמונות והסרטונים בתיקייה (כולל תת-תיקיות), בלי תיקיות שהתוכנה עצמה יצרה."""
    out = []
    for d, dirs, fs in os.walk(src):
        if MARKER in fs:
            dirs[:] = []
            continue
        dirs.sort()
        for f in sorted(fs):
            k = kind_of(f)
            if k:
                out.append((os.path.join(d, f), k))
    return out


def quick_count(src):
    photos = videos = size = 0
    for p, k in list_media(src):
        photos += k == "image"
        videos += k == "video"
        try:
            size += os.path.getsize(p)
        except OSError:
            pass
    return {"photos": photos, "videos": videos, "bytes": size}


def month_label(ts):
    d = datetime.datetime.fromtimestamp(ts)
    return f"{MONTHS[d.month - 1]} {d.year}"


# ---------------------------------------------------------------- קריאת קובץ
def _exif_time(data):
    try:
        from PIL import Image
        ex = Image.open(io.BytesIO(data)).getexif()
        s = ex.get_ifd(0x8769).get(36867) or ex.get(306)
        return time.mktime(time.strptime(str(s)[:19], "%Y:%m:%d %H:%M:%S")) if s else None
    except Exception:
        return None


def _read_image(path, max_side=1920):
    """→ (תמונה מוקטנת, טביעת תוכן, זמן צילום או None). קריאה אחת מהדיסק לכל השלושה."""
    data = np.fromfile(path, dtype=np.uint8)
    digest = hashlib.blake2b(data, digest_size=16).digest()
    side = _jpeg_max_side(data)
    flag = cv2.IMREAD_REDUCED_COLOR_4 if side >= max_side * 4 else cv2.IMREAD_REDUCED_COLOR_2 if side >= max_side * 2 else cv2.IMREAD_COLOR
    img = cv2.imdecode(data, flag)
    if img is None:
        return None, digest, None
    if max(img.shape[:2]) > max_side:
        s = max_side / max(img.shape[:2])
        img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    return img, digest, (_exif_time(data) if side else None)


def _dhash(img):
    g = cv2.cvtColor(cv2.resize(img, (9, 8), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    return int.from_bytes(np.packbits(g[:, 1:] > g[:, :-1]).tobytes(), "big")


def _blur(img):
    s = 640 / max(img.shape[:2])
    g = cv2.cvtColor(cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(g, cv2.CV_64F).var())


def _quality(f):
    return float(f.size * (0.3 + f.frontal) * f.det)


# ---------------------------------------------------------------- סשן
class Session:
    def __init__(self, src):
        self.src = src
        self.files = []      # {path, rel, kind, size, when, faces:[אינדקס פנים], blurry, dup, digest, dhash, ratio}
        self.embs, self.face_file, self.face_q, self.thumbs = [], [], [], []
        self.groups = []     # {faces, files, centroid, guess, known}
        self.skipped = []

    def add_face(self, fi, emb, q, thumb):
        self.files[fi]["faces"].append(len(self.embs))
        self.embs.append(np.asarray(emb, np.float32))
        self.face_file.append(fi)
        self.face_q.append(q)
        self.thumbs.append(thumb)

    def counts(self):
        return {"photos": sum(f["kind"] == "image" for f in self.files), "videos": sum(f["kind"] == "video" for f in self.files),
                "faces": len(self.embs)}

    def group_info(self, gi):
        g = self.groups[gi]
        fs = [self.files[i] for i in g["files"]]
        best = sorted(g["faces"], key=lambda i: -self.face_q[i])
        return {"id": gi, "photos": sum(f["kind"] == "image" for f in fs), "videos": sum(f["kind"] == "video" for f in fs),
                "oldest": month_label(min(f["when"] for f in fs)), "thumbs": best[:5],
                "guess": g["guess"], "known": g["known"]}


def _scan_image(engine, ses, fi, path):
    img, digest, when = _read_image(path)
    f = ses.files[fi]
    f["digest"] = digest
    if when:
        f["when"] = when
    if img is None:
        raise RuntimeError("לא הצלחתי לקרוא את התמונה")
    f["dhash"], f["ratio"] = _dhash(img), img.shape[1] / img.shape[0]
    faces = [x for x in engine.detect(img, 0.55) if x.size >= MIN_FACE]
    engine.embed(img, faces, tta=True)
    for x in faces:
        ses.add_face(fi, x.emb, _quality(x), jpg_bytes(crop_square(img, x.bbox, size=150), 82))
    whole = _blur(img)
    if faces:
        f["blurry"] = whole < IMG_BLUR and max(sharpness(img, x.bbox) for x in faces) < FACE_BLUR
    else:
        f["blurry"] = whole < VERY_BLUR
    return img


def _scan_video(engine, ses, fi, path, stop):
    with open(path, "rb") as fh:
        ses.files[fi]["digest"] = hashlib.blake2b(fh.read(1 << 20) + str(ses.files[fi]["size"]).encode(), digest_size=16).digest()
    cap = cv2.VideoCapture(short_path(path))
    if not cap.isOpened():
        raise RuntimeError("לא הצלחתי לפתוח את הסרטון")
    tracks, sampled = [], 0       # מסלול = [סכום וקטורים, כמה פעמים, איכות הכי טובה, תמונה ממוזערת]
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
        every = max(1, int(round(fps)), total // VIDEO_SAMPLES)
        idx = 0
        while not stop():
            if not cap.grab():
                break
            if idx % every == 0:
                ok, frame = cap.retrieve()
                if ok and frame is not None:
                    sampled += 1
                    if max(frame.shape[:2]) > 1920:
                        s = 1920 / max(frame.shape[:2])
                        frame = cv2.resize(frame, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
                    faces = [x for x in engine.detect(frame, 0.55) if x.size >= MIN_FACE]
                    engine.embed(frame, faces, tta=False)
                    for x in faces:
                        q = _quality(x)
                        t = max(tracks, key=lambda t: float(x.emb @ t[0]) / max(np.linalg.norm(t[0]), 1e-9), default=None)
                        if t is not None and float(x.emb @ t[0]) / max(np.linalg.norm(t[0]), 1e-9) >= VIDEO_JOIN:
                            t[0] = t[0] + x.emb
                            t[1] += 1
                            if q > t[2]:
                                t[2], t[3] = q, jpg_bytes(crop_square(frame, x.bbox, size=150), 82)
                        else:
                            tracks.append([x.emb.copy(), 1, q, jpg_bytes(crop_square(frame, x.bbox, size=150), 82)])
            idx += 1
    finally:
        cap.release()
    need = 2 if sampled > 3 else 1          # פנים שנראו בפריים בודד בסרטון ארוך = רעש
    for emb, n, q, thumb in tracks:
        if n >= need:
            ses.add_face(fi, emb / max(np.linalg.norm(emb), 1e-9), q, thumb)


def scan(engine, src, progress=lambda *a: None, stop=lambda: False):
    """progress(חלק 0..1, הודעה, מונים, תמונה ממוזערת או None)."""
    ses = Session(src)
    items = list_media(src)
    for i, (path, kind) in enumerate(items):
        if stop():
            break
        try:
            stt = os.stat(path)
        except OSError:
            ses.skipped.append(f"{os.path.basename(path)}: לא נגיש")
            continue
        fi = len(ses.files)
        ses.files.append({"path": path, "rel": os.path.relpath(path, src), "kind": kind, "size": stt.st_size, "when": stt.st_mtime,
                          "faces": [], "blurry": False, "dup": False, "digest": None, "dhash": None, "ratio": 0.0})
        n0 = len(ses.embs)
        try:
            if kind == "image":
                _scan_image(engine, ses, fi, path)
            else:
                _scan_video(engine, ses, fi, path, stop)
        except Exception as e:
            ses.skipped.append(f"{os.path.basename(path)}: {e}")
        folder = os.path.basename(os.path.dirname(path)) or os.path.basename(src)
        progress((i + 1) / len(items), f"עוברים על {folder}", ses.counts(), ses.thumbs[n0] if len(ses.embs) > n0 else None)
    if not stop():
        progress(1.0, "מחפשים מי דומה למי", ses.counts(), None)
        _mark_duplicates(ses)
        _make_groups(ses)
    return ses


# ---------------------------------------------------------------- כפולות
def _popcount(x):
    if hasattr(np, "bitwise_count"):
        return np.bitwise_count(x)
    return np.unpackbits(x.view(np.uint8).reshape(x.shape + (8,)), axis=-1).sum(-1)


def _mark_duplicates(ses):
    """כפולה = אותו תוכן בדיוק, או אותה תמונה בגודל/דחיסה אחרים. נשאר העותק הגדול ביותר; האחרים מסומנים dup."""
    parent = list(range(len(ses.files)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    by_digest = {}
    for i, f in enumerate(ses.files):
        if f["digest"] is not None:
            j = by_digest.setdefault(f["digest"], i)
            parent[find(i)] = find(j)
    imgs = [i for i, f in enumerate(ses.files) if f["dhash"] is not None and 6 <= bin(f["dhash"]).count("1") <= 58]
    if 1 < len(imgs) <= 30000:
        h = np.array([ses.files[i]["dhash"] for i in imgs], np.uint64)
        r = np.array([ses.files[i]["ratio"] for i in imgs])
        for a in range(0, len(imgs), 64):
            near = (_popcount(h[a:a + 64, None] ^ h[None, :]) <= DUP_BITS) & (np.abs(r[a:a + 64, None] / r[None, :] - 1) < 0.02)
            for x, y in zip(*np.nonzero(near)):
                if a + x < y:
                    # מצטרפים רק אם דומים גם לנציג הקבוצה — בלי שרשרת (א~ב, ב~ג) שהייתה בולעת רצף צילומים שלם
                    ra, ry = find(imgs[a + x]), find(imgs[y])
                    ha, hy = ses.files[ra]["dhash"], ses.files[ry]["dhash"]
                    if ra != ry and ha is not None and hy is not None and bin(ha ^ hy).count("1") <= DUP_BITS:
                        parent[ry] = ra
    sets = {}
    for i in range(len(ses.files)):
        sets.setdefault(find(i), []).append(i)
    for members in sets.values():
        if len(members) > 1:
            keep = max(members, key=lambda i: (bool(ses.files[i]["faces"]), ses.files[i]["size"], -i))   # קודם עותק שזוהו בו פנים
            for i in members:
                ses.files[i]["dup"] = i != keep


# ---------------------------------------------------------------- קיבוץ
def _centroid(ses, faces):
    c = np.sum([ses.embs[i] for i in faces], axis=0)
    return c / max(np.linalg.norm(c), 1e-9)


def load_people():
    try:
        z = np.load(PEOPLE_FILE, allow_pickle=False)
        return [str(n) for n in z["names"]], np.asarray(z["embs"], np.float32)
    except Exception:
        return [], np.zeros((0, 512), np.float32)


def save_people(named):
    """named = [(שם, מרכז)] — מצטרף למה שכבר שמור (עד 6 מראות לכל שם), כדי שבפעם הבאה השמות יוצעו לבד."""
    names, embs = load_people()
    rows = list(zip(names, embs)) + [(n, np.asarray(c, np.float32)) for n, c in named]
    out = {}
    for n, c in rows:
        out.setdefault(n, []).append(c)
    flat = [(n, c) for n, cs in out.items() for c in cs[-6:]]
    if flat:
        os.makedirs(os.path.dirname(PEOPLE_FILE), exist_ok=True)
        np.savez(PEOPLE_FILE, names=np.array([n for n, _ in flat]), embs=np.stack([c for _, c in flat]))


def _make_groups(ses):
    if not ses.embs:
        return
    clusters = [list(c) for c in cluster_embeddings(ses.embs, CLUSTER_T, min_size=1)]
    cents = [_centroid(ses, c) for c in clusters]
    k = 0
    while k < len(clusters):                     # איחוד קבוצות שהקיבוץ פיצל (אותו אדם בתאורה/זווית אחרת)
        j = k + 1
        while j < len(clusters):
            if float(cents[k] @ cents[j]) >= MERGE_T:
                clusters[k] += clusters.pop(j)
                cents.pop(j)
                cents[k] = _centroid(ses, clusters[k])
                j = k + 1
            else:
                j += 1
        k += 1
    groups = []
    for c, cen in zip(clusters, cents):
        files = sorted({ses.face_file[i] for i in c})
        if len(files) >= MIN_GROUP:
            groups.append({"faces": c, "files": files, "centroid": cen, "guess": None, "known": None})
    groups.sort(key=lambda g: -len(g["files"]))
    ses.groups = groups[:MAX_GROUPS]
    names, pe = load_people()
    for gi, g in enumerate(ses.groups):
        if gi:
            sims = [float(g["centroid"] @ ses.groups[j]["centroid"]) for j in range(gi)]
            j = int(np.argmax(sims))
            if sims[j] >= GUESS_T:
                g["guess"] = j
        if len(pe):
            s = pe @ g["centroid"]
            j = int(np.argmax(s))
            if s[j] >= KNOWN_T:
                g["known"] = names[j]


# ---------------------------------------------------------------- שמות → שיוך
def _clean(names):
    """{מזהה קבוצה: שם} → {int: שם תקין}; שם ריק = הקבוצה בלי אלבום."""
    out, canon = {}, {}
    for k, v in (names or {}).items():
        v, k = " ".join(str(v or "").split()), str(k)
        if v and k.isascii() and k.isdigit():
            v = safe_name(v)
            if v.lower() in (REST.lower(), ASIDE.lower()):      # לא מתערבב עם התיקיות של התוכנה עצמה
                v += "_"
            out[int(k)] = canon.setdefault(v.lower(), v)       # "Moshe" ו-"moshe" = אותה תיקייה ב-Windows = אותו ילד
    return out


def _loose(ses, names):
    """פנים שלא בשום קבוצה שהוצגה, מול מרכזי הילדים → [(אינדקס פנים, שם, דמיון)] לדמיון ≥ MAYBE_T."""
    owners = [(g, n) for g, n in names.items() if 0 <= g < len(ses.groups)]
    if not owners:
        return []
    in_group = {i for g in ses.groups for i in g["faces"]}
    loose = [i for i in range(len(ses.embs)) if i not in in_group]
    if not loose:
        return []
    S =np.stack([ses.embs[i] for i in loose]) @ np.stack([ses.groups[g]["centroid"] for g, _ in owners]).T
    best = S.argmax(1)
    return [(i, owners[b][1], float(S[r, b])) for r, (i, b) in enumerate(zip(loose, best)) if S[r, b] >= MAYBE_T]


def maybes(ses, names):
    """פנים גבוליות לכל ילד — "גם זה מוישי?". → [{"name", "faces": [עד 12], "files": כמה קבצים}]"""
    names = _clean(names)
    per = {}
    for i, n, s in _loose(ses, names):
        if s < AUTO_T:
            per.setdefault(n, []).append((s, i))
    out = []
    for n, lst in per.items():
        lst.sort(reverse=True)
        out.append({"name": n, "faces": [i for _, i in lst[:12]], "files": len({ses.face_file[i] for _, i in lst})})
    return out


def assign(ses, names, accepted=()):
    """→ {שם: קבוצת אינדקסי קבצים}. accepted = שמות שהמשתמש אישר להם את הפנים הגבוליות."""
    names = _clean(names)
    kids = {}
    for g, n in names.items():
        if 0 <= g < len(ses.groups):
            kids.setdefault(n, set()).update(ses.groups[g]["files"])
    for i, n, s in _loose(ses, names):
        if s >= AUTO_T or n in accepted:
            kids.setdefault(n, set()).add(ses.face_file[i])
    return kids


def _layout(ses, names, accepted, opts):
    """→ (kids {שם: [קבצים]}, rest [קבצים], dups [קבצים], blurry [קבצים]) אחרי החלת האפשרויות."""
    kids = assign(ses, names, accepted)
    dups, blurry, taken = [], [], set()
    if opts.get("aside", True):
        for i, f in enumerate(ses.files):
            if f["dup"]:
                dups.append(i)
            elif f["blurry"]:
                blurry.append(i)
        taken = set(dups) | set(blurry)
    kids = {n: sorted(fs - taken) for n, fs in kids.items()}
    in_kids = set().union(*kids.values()) if kids else set()
    rest = [i for i in range(len(ses.files)) if i not in in_kids and i not in taken] if opts.get("rest", True) else []
    return kids, rest, dups, blurry


def free_space(dest_parent):
    p = dest_parent
    while p and not os.path.isdir(p):
        p = os.path.dirname(p)
    try:
        return shutil.disk_usage(p or ".").free
    except OSError:
        return 0


def plan(ses, names, accepted=(), opts=None, dest_parent=None):
    opts = opts or {}
    kids, rest, dups, blurry = _layout(ses, names, accepted, opts)

    def row(label, idx):
        fs = [ses.files[i] for i in idx]
        return {"name": label, "photos": sum(f["kind"] == "image" for f in fs), "videos": sum(f["kind"] == "video" for f in fs),
                "bytes": sum(f["size"] for f in fs)}

    rows = [row(n, fs) for n, fs in sorted(kids.items(), key=lambda kv: -len(kv[1]))]
    in_kids = set().union(*kids.values()) if kids else set()
    shared = sum(1 for i in in_kids if sum(i in fs for fs in kids.values()) > 1)
    kid_bytes = sum(ses.files[i]["size"] for i in in_kids) if opts.get("slim") else sum(r["bytes"] for r in rows)
    extra = [row(REST, rest)] if opts.get("rest", True) else []
    aside = row(f"{DUPS} ו{BLURRY}", dups + blurry) if opts.get("aside", True) else None
    total = kid_bytes + sum(r["bytes"] for r in extra) + (aside["bytes"] if aside else 0)
    return {"kids": rows, "rest": extra[0] if extra else None, "aside": aside, "dups": len(dups), "blurry": len(blurry),
            "shared": shared, "bytes": total, "free": free_space(dest_parent) if dest_parent else 0}


# ---------------------------------------------------------------- העתקה
def _unique_dir(path):
    out, k = path, 2
    while os.path.exists(out):
        out, k = f"{path} ({k})", k + 1
    return out


class _Namer:
    """שם קובץ פנוי בתיקייה (לא תלוי רישיות) — שתי תמונות באותו שם מתיקיות שונות לא דורסות זו את זו."""
    def __init__(self):
        self.used = {}

    def path(self, folder, name):
        used = self.used.setdefault(os.path.normcase(folder), set())
        stem, ext = os.path.splitext(name)
        out, k = name, 2
        while out.lower() in used:
            out, k = f"{stem} ({k}){ext}", k + 1
        used.add(out.lower())
        return os.path.join(folder, out)


def inside(child, parent):
    c, p = os.path.normcase(os.path.realpath(child)), os.path.normcase(os.path.realpath(parent))
    return c == p or c.startswith(p.rstrip("\\/") + os.sep)


def build(ses, names, accepted, opts, dest_root, progress=lambda *a: None, stop=lambda: False):
    """יוצר את התיקייה המסודרת. dest_root = הנתיב המבוקש (אם קיים — נוצר לצידו ' (2)'). המקור נקרא בלבד."""
    opts = opts or {}
    if inside(dest_root, ses.src):
        return {"error": "התיקייה המסודרת לא יכולה להיות בתוך תיקיית התמונות המקורית. בחרו מקום אחר."}
    kids, rest, dups, blurry = _layout(ses, names, accepted, opts)
    if not kids:
        return {"error": "לא סומן אף ילד."}
    need = plan(ses, names, accepted, opts, os.path.dirname(dest_root))
    if need["free"] and need["bytes"] > need["free"]:
        return {"error": "אין מספיק מקום פנוי בכונן. נסו מצב חסכוני או כונן אחר."}
    root = _unique_dir(dest_root)
    os.makedirs(root)
    open(os.path.join(root, MARKER), "w").close()
    jobs = []                                             # (אינדקס קובץ, תיקיית יעד, תווית להתקדמות)
    for n, fs in sorted(kids.items(), key=lambda kv: -len(kv[1])):
        jobs += [(i, os.path.join(root, n), n) for i in fs]
    jobs += [(i, os.path.join(root, REST, os.path.dirname(ses.files[i]["rel"])), REST) for i in rest]
    jobs += [(i, os.path.join(root, ASIDE, DUPS), DUPS) for i in dups] + [(i, os.path.join(root, ASIDE, BLURRY), BLURRY) for i in blurry]
    namer, first, errors, done = _Namer(), {}, [], 0
    for k, (i, folder, label) in enumerate(jobs):
        if stop():
            break
        f = ses.files[i]
        try:
            os.makedirs(folder, exist_ok=True)
            out = namer.path(folder, os.path.basename(f["path"]))
            if opts.get("slim") and i in first:
                try:
                    os.link(first[i], out)        # אותו קובץ בשני מקומות, בלי לתפוס מקום כפול
                except OSError:
                    shutil.copy2(f["path"], out)
            else:
                shutil.copy2(f["path"], out)
                first.setdefault(i, out)
            done += 1
        except OSError as e:
            errors.append(f"{f['rel']}: {e.strerror or e}")
            if getattr(e, "errno", 0) == 28 or getattr(e, "winerror", 0) == 112:
                errors.append("נגמר המקום בכונן, ההעתקה נעצרה.")
                break
        progress((k + 1) / len(jobs), label)
    rows = [{"name": n, "photos": sum(ses.files[i]["kind"] == "image" for i in fs), "videos": sum(ses.files[i]["kind"] == "video" for i in fs),
             "oldest": month_label(min(ses.files[i]["when"] for i in fs)) if fs else ""} for n, fs in sorted(kids.items(), key=lambda kv: -len(kv[1]))]
    res = {"root": root, "kids": rows, "rest": len(rest), "dups": len(dups), "blurry": len(blurry), "copied": done,
           "errors": errors, "stopped": bool(stop()), "skipped": ses.skipped}
    _write_summary(root, ses, res)
    clean = _clean(names)
    save_people([(n, ses.groups[g]["centroid"]) for g, n in clean.items() if 0 <= g < len(ses.groups)])
    return res


def _write_summary(root, ses, res):
    lines = ["אלבום לכל ילד", time.strftime("%d/%m/%Y %H:%M"), f"המקור (לא השתנה): {ses.src}", ""]
    lines += [f"{r['name']}: {r['photos']} תמונות, {r['videos']} סרטונים" for r in res["kids"]]
    lines += ["", f"{REST}: {res['rest']}", f"{DUPS}: {res['dups']}", f"{BLURRY}: {res['blurry']}"]
    if res["errors"]:
        lines += ["", "קבצים שלא הועתקו:"] + res["errors"][:200]
    if res["skipped"]:
        lines += ["", "קבצים שלא נקראו בסריקה (הועתקו כמות שהם):"] + res["skipped"][:200]
    try:
        with open(os.path.join(root, "סיכום.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
    except OSError:
        pass
