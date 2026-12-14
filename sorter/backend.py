"""אלבום לכל ילד — הגשר בין הממשק (sorter/static/index.html) לליבה (core/sorter.py).
שרת HTTP מקומי בלבד (127.0.0.1, פורט אקראי, אסימון בכתובת). שום דבר לא יוצא מהמחשב."""
import json
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QFileDialog

from core import sorter

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
FONTS = os.path.join(os.path.dirname(HERE), "webui", "static", "fonts")
FONT_FILES = {"assistant-hebrew.woff2", "assistant-latin.woff2"}
SUFFIX = " - מסודר"


class Sorter(QObject):
    ask_pick = pyqtSignal(str)          # נפלט מחוט השרת, מטופל בחוט הראשי (חלון בחירת תיקייה)

    def __init__(self):
        super().__init__()
        self.window = None
        self.engine = self.engine_error = None
        self.lock = threading.Lock()
        self.work = threading.Lock()
        self.reset()
        self.ask_pick.connect(self._pick)
        threading.Thread(target=self._load_engine, daemon=True).start()

    def reset(self):
        self.stop = True                 # עוצר עבודה שרצה מסשן קודם
        self.src = self.dest = self.info = self.ses = self.result = None
        self.stage, self.error, self.thumb, self.thumb_v = "start", "", None, 0
        self.scan_st = {"pct": 0, "msg": "", "counts": {}}
        self.build_st = {"pct": 0, "msg": ""}
        self.job = getattr(self, "job", 0) + 1     # מזהה עבודה — חוט ישן שמסיים אחרי reset לא דורס מצב חדש

    def _load_engine(self):
        try:
            from core.engine import FaceEngine
            self.engine = FaceEngine()
        except Exception as e:
            self.engine_error = f"מנוע הזיהוי לא נטען: {e}"

    # ---------- בחירת תיקיות
    def set_source(self, path):
        if self.stage != "start" or not os.path.isdir(path):
            return
        path = os.path.normpath(path)
        base = os.path.basename(path)
        self.src, self.info, self.error = path, None, ""
        parent = os.path.dirname(path) if base else os.path.expanduser("~\\Pictures")
        self.dest = os.path.join(parent, (base or "תמונות") + SUFFIX)

        def count(p=path):
            info = sorter.quick_count(p)
            if self.src == p:
                self.info = info
        threading.Thread(target=count, daemon=True).start()

    def _pick(self, what):
        if what == "source":
            d = QFileDialog.getExistingDirectory(self.window, "איפה התמונות?", self.src or os.path.expanduser("~\\Pictures"))
            if d:
                self.set_source(d)
        elif self.src:
            d = QFileDialog.getExistingDirectory(self.window, "איפה ליצור את התיקייה המסודרת?", os.path.dirname(self.dest))
            if d:
                dest = os.path.join(os.path.normpath(d), (os.path.basename(self.src) or "תמונות") + SUFFIX)
                if sorter.inside(dest, self.src):
                    self.error = "התיקייה המסודרת לא יכולה להיות בתוך תיקיית התמונות. בחרו מקום אחר."
                else:
                    self.dest, self.error = dest, ""

    # ---------- סריקה
    def start_scan(self):
        with self.lock:
            if self.stage != "start" or not self.src:
                return
            self.stage, self.stop, self.error = "scanning", False, ""
            self.job += 1
            job, src = self.job, self.src
        self.scan_st = {"pct": 0, "msg": "מעירים את מנוע הזיהוי", "counts": {}}

        def run():
            import time
            while self.engine is None and not self.engine_error and not self.stop:
                time.sleep(0.2)
            if self.engine_error or self.stop:
                if job == self.job:
                    self.stage, self.error = "start", self.engine_error or ""
                return

            def prog(p, msg, counts, thumb):
                if job != self.job:
                    return
                self.scan_st = {"pct": round(p * 100, 1), "msg": msg, "counts": counts}
                if thumb:
                    self.thumb, self.thumb_v = thumb, self.thumb_v + 1
            try:
                with self.work:          # עבודה אחת בכל רגע על המנוע, גם אם סריקה קודמת עוד לא הספיקה לעצור
                    ses = sorter.scan(self.engine, src, prog, lambda: self.stop or job != self.job)
            except Exception as e:
                if job == self.job:
                    self.stage, self.error = "start", f"הסריקה נכשלה: {e}"
                return
            if job != self.job:
                return
            if self.stop:
                self.stage = "start"
            else:
                self.ses, self.stage = ses, "naming"
        threading.Thread(target=run, daemon=True).start()

    def groups(self):
        ses = self.ses
        return [ses.group_info(i) for i in range(len(ses.groups))] if ses else []

    # ---------- העתקה
    def start_build(self, names, accepted, opts):
        with self.lock:
            if self.stage != "naming" or not self.ses:
                return
            self.stage, self.stop, self.error = "building", False, ""
            self.job += 1
            job, ses, dest = self.job, self.ses, self.dest
        self.build_st = {"pct": 0, "msg": ""}

        def run():
            def prog(p, label):
                if job == self.job:
                    self.build_st = {"pct": round(p * 100, 1), "msg": label}
            try:
                res = sorter.build(ses, names, accepted, opts, dest, prog, lambda: self.stop or job != self.job)
            except Exception as e:
                res = {"error": f"ההעתקה נכשלה: {e}"}
            if job != self.job:
                return
            if "error" in res:
                self.stage, self.error = "naming", res["error"]
            else:
                covers = {}
                for g, n in sorter._clean(names).items():
                    if 0 <= g < len(ses.groups) and n not in covers:
                        covers[n] = ses.group_info(g)["thumbs"][:4]
                for r in res["kids"]:
                    r["thumbs"] = covers.get(r["name"], [])
                self.result, self.stage = res, "done"
        threading.Thread(target=run, daemon=True).start()

    def state(self):
        return {"stage": self.stage, "error": self.error, "engine": self.engine is not None,
                "source": {"path": self.src, "name": os.path.basename(self.src) or self.src, "info": self.info} if self.src else None,
                "dest": self.dest, "scan": dict(self.scan_st, thumb_v=self.thumb_v), "build": self.build_st,
                "groups": len(self.ses.groups) if self.ses else 0, "result": self.result}

    def shutdown(self):
        self.stop = True
        self.job += 1


def make_handler(app, token):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, ctype="application/json; charset=utf-8", code=200, cache=False):
            if not isinstance(body, (bytes, bytearray)):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _parts(self):
            parts = [p for p in self.path.split("?")[0].split("/") if p]
            if not parts or not secrets.compare_digest(parts[0], token):
                self._send({"error": "forbidden"}, code=403)
                return None
            return parts[1:]

        def do_GET(self):
            p = self._parts()
            if p is None:
                return
            try:
                if not p:
                    with open(os.path.join(STATIC, "index.html"), "rb") as f:
                        return self._send(f.read(), "text/html; charset=utf-8")
                if p[0] == "fonts" and len(p) == 2 and p[1] in FONT_FILES:
                    with open(os.path.join(FONTS, p[1]), "rb") as f:
                        return self._send(f.read(), "font/woff2", cache=True)
                if p == ["api", "state"]:
                    return self._send(app.state())
                if p == ["api", "groups"]:
                    return self._send(app.groups())
                if p[0] == "face" and len(p) == 2 and p[1].isascii() and p[1].isdigit() and app.ses and int(p[1]) < len(app.ses.thumbs):
                    return self._send(app.ses.thumbs[int(p[1])], "image/jpeg", cache=True)
                if p == ["thumb"] and app.thumb:
                    return self._send(app.thumb, "image/jpeg")
            except OSError:
                pass
            self._send({"error": "not found"}, code=404)

        def do_POST(self):
            p = self._parts()
            if p is None:
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if 0 < n < (1 << 20) else {}
                if not isinstance(body, dict):
                    body = {}
            except ValueError:
                return self._send({"error": "bad request"}, code=400)
            names, accepted, opts = body.get("names") or {}, body.get("accepted") or [], body.get("opts") or {}
            if not (isinstance(names, dict) and isinstance(accepted, list) and isinstance(opts, dict)):
                return self._send({"error": "bad request"}, code=400)
            act = p[1] if len(p) == 2 and p[0] == "api" else ""
            ses = app.ses
            try:
                if act == "pick" and body.get("what") in ("source", "dest"):
                    app.ask_pick.emit(body["what"])
                elif act == "scan":
                    app.start_scan()
                elif act == "stop":
                    app.stop = True
                elif act == "reset":
                    app.reset()
                elif act == "maybes" and ses:
                    return self._send(sorter.maybes(ses, names))
                elif act == "plan" and ses:
                    return self._send(sorter.plan(ses, names, accepted, opts, os.path.dirname(app.dest)))
                elif act == "build" and ses:
                    app.start_build(names, accepted, opts)
                elif act == "open" and app.result:
                    os.startfile(app.result["root"])
                else:
                    return self._send({"error": "not found"}, code=404)
            except Exception as e:
                return self._send({"error": str(e)}, code=500)
            self._send({"ok": True})
    return Handler


def start_server(app, port=0, token=None):
    token = token or secrets.token_urlsafe(16)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app, token))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/{token}/"
