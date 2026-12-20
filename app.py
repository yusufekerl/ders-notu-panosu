"""Ders Notu Paylaşım Panosu - YMH437 Bulut Bilişim dönem projesi.

Aynı kod hem PaaS (Render) hem IaaS (Ubuntu VM + Nginx + Gunicorn) ortamında
çalışır. Ortamlar arasındaki tek fark ortam değişkenleridir (bkz. .env.example).
"""
import hmac
import io
import os
import secrets
import uuid
from datetime import datetime, timezone
from functools import wraps

from dotenv import load_dotenv
from flask import (Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, send_file, session, url_for)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

load_dotenv()

ALLOWED_EXTENSIONS = {"pdf", "png", "jpg", "jpeg"}
MIME_TYPES = {"pdf": "application/pdf", "png": "image/png",
              "jpg": "image/jpeg", "jpeg": "image/jpeg"}
# Dosyanın gerçekten uzantısının söylediği tür olup olmadığını ilk baytlardan kontrol ederiz.
MAGIC_BYTES = {"pdf": [b"%PDF"], "png": [b"\x89PNG"],
               "jpg": [b"\xff\xd8\xff"], "jpeg": [b"\xff\xd8\xff"]}


def _database_url():
    url = os.environ.get("DATABASE_URL") or "sqlite:///local.db"
    # Sürücüyü açıkça psycopg2 olarak belirtiriz: SQLAlchemy 2.1'de "postgresql://"
    # varsayılan olarak psycopg (v3) arar. Eski "postgres://" şeması da burada düzelir.
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg2://" + url[len(prefix):]
    return url


app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

secret_key = os.environ.get("SECRET_KEY")
if not secret_key:
    # Yerel geliştirme için geçici anahtar. Sunucuda mutlaka SECRET_KEY verilmeli.
    secret_key = secrets.token_hex(32)
    print("UYARI: SECRET_KEY tanımlı değil, geçici anahtar kullanılıyor.")

app.config.update(
    SECRET_KEY=secret_key,
    SQLALCHEMY_DATABASE_URI=_database_url(),
    SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
    MAX_CONTENT_LENGTH=int(os.environ.get("MAX_UPLOAD_MB", "5")) * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "0") == "1",
)

STORAGE_BACKEND = os.environ.get("STORAGE_BACKEND", "local").lower()
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(os.path.dirname(__file__), "uploads"))
INVITE_CODE = os.environ.get("INVITE_CODE", "")
ENV_LABEL = os.environ.get("APP_ENV_LABEL", "Yerel geliştirme")
ADMIN_USERNAMES = {u.strip().lower() for u in os.environ.get("ADMIN_USERNAMES", "").split(",") if u.strip()}

if STORAGE_BACKEND not in {"local", "db"}:
    raise RuntimeError("STORAGE_BACKEND 'local' veya 'db' olmalı.")
if STORAGE_BACKEND == "local":
    os.makedirs(UPLOAD_DIR, exist_ok=True)

db = SQLAlchemy(app)


# ---------------------------------------------------------------- Modeller
class User(db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(40), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    @property
    def is_admin(self):
        return self.username.lower() in ADMIN_USERNAMES


class Note(db.Model):
    __tablename__ = "notes"
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(120), nullable=False)
    course = db.Column(db.String(60), nullable=False, index=True)
    original_name = db.Column(db.String(255), nullable=False)
    extension = db.Column(db.String(10), nullable=False)
    size_bytes = db.Column(db.Integer, nullable=False)
    storage = db.Column(db.String(10), nullable=False)       # "local" veya "db"
    storage_key = db.Column(db.String(64), nullable=True)    # diskteki dosya adı
    data = db.deferred(db.Column(db.LargeBinary, nullable=True))  # db modunda içerik
    uploader_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    uploader = db.relationship("User")
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))


with app.app_context():
    db.create_all()
    # Gunicorn --preload ile ana süreçte açılan bağlantılar işçilere paylaşılmasın.
    db.engine.dispose()


# ---------------------------------------------------------------- Depolama
def save_file(note, raw):
    """Dosyayı seçili depolama arka ucuna yazar."""
    note.storage = STORAGE_BACKEND
    if STORAGE_BACKEND == "local":
        key = f"{uuid.uuid4().hex}.{note.extension}"
        with open(os.path.join(UPLOAD_DIR, key), "wb") as f:
            f.write(raw)
        note.storage_key = key
    else:
        note.data = raw


def load_file(note):
    if note.storage == "local":
        path = os.path.join(UPLOAD_DIR, note.storage_key)
        if not os.path.exists(path):
            abort(404)
        with open(path, "rb") as f:
            return f.read()
    if note.data is None:
        abort(404)
    return note.data


def delete_file(note):
    if note.storage == "local" and note.storage_key:
        path = os.path.join(UPLOAD_DIR, note.storage_key)
        if os.path.exists(path):
            os.remove(path)


# ---------------------------------------------------------------- Güvenlik
@app.before_request
def load_user_and_check_csrf():
    g.user = db.session.get(User, session["user_id"]) if "user_id" in session else None
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    if request.method == "POST":
        token = request.form.get("csrf", "")
        if not hmac.compare_digest(token, session["csrf"]):
            abort(400, "Geçersiz form anahtarı. Sayfayı yenileyip tekrar deneyin.")


@app.context_processor
def inject_globals():
    return {"csrf_token": session.get("csrf", ""), "env_label": ENV_LABEL,
            "storage_backend": STORAGE_BACKEND}


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if g.user is None:
            flash("Bu işlem için giriş yapmalısınız.", "error")
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapper


# ---------------------------------------------------------------- Sayfalar
@app.route("/")
def index():
    course = request.args.get("ders", "").strip()
    query = Note.query.order_by(Note.created_at.desc())
    if course:
        query = query.filter(Note.course == course)
    notes = query.all()
    courses = [c for (c,) in db.session.query(Note.course).distinct().order_by(Note.course)]
    return render_template("index.html", notes=notes, courses=courses, selected=course)


@app.route("/kayit", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        invite = request.form.get("invite", "")
        if not INVITE_CODE or not hmac.compare_digest(invite, INVITE_CODE):
            flash("Davet kodu hatalı.", "error")
        elif not (3 <= len(username) <= 40) or not username.replace("_", "").replace(".", "").isalnum():
            flash("Kullanıcı adı 3-40 karakter olmalı; harf, rakam, nokta ve alt çizgi içerebilir.", "error")
        elif len(password) < 6:
            flash("Şifre en az 6 karakter olmalı.", "error")
        elif User.query.filter(db.func.lower(User.username) == username.lower()).first():
            flash("Bu kullanıcı adı alınmış.", "error")
        else:
            user = User(username=username, password_hash=generate_password_hash(password))
            db.session.add(user)
            db.session.commit()
            session.clear()
            session["user_id"] = user.id
            flash("Hoş geldiniz! Kaydınız oluşturuldu.", "success")
            return redirect(url_for("index"))
    return render_template("register.html")


@app.route("/giris", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        user = User.query.filter(db.func.lower(User.username) == username.lower()).first()
        if user and check_password_hash(user.password_hash, request.form.get("password", "")):
            session.clear()
            session["user_id"] = user.id
            flash(f"Hoş geldin, {user.username}.", "success")
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("index"))
        flash("Kullanıcı adı veya şifre hatalı.", "error")
    return render_template("login.html")


@app.route("/cikis", methods=["POST"])
def logout():
    session.clear()
    flash("Çıkış yapıldı.", "success")
    return redirect(url_for("index"))


@app.route("/yukle", methods=["GET", "POST"])
@login_required
def upload():
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        course = request.form.get("course", "").strip().upper()
        file = request.files.get("file")
        if not title or len(title) > 120:
            flash("Başlık 1-120 karakter olmalı.", "error")
        elif not course or len(course) > 60:
            flash("Ders kodu 1-60 karakter olmalı.", "error")
        elif not file or not file.filename:
            flash("Bir dosya seçin.", "error")
        else:
            name = secure_filename(file.filename) or "dosya"
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            raw = file.read()
            if ext not in ALLOWED_EXTENSIONS:
                flash("Yalnızca PDF, PNG ve JPG dosyaları kabul edilir.", "error")
            elif not any(raw.startswith(m) for m in MAGIC_BYTES[ext]):
                flash("Dosya içeriği uzantısıyla uyuşmuyor.", "error")
            else:
                note = Note(title=title, course=course, original_name=name, extension=ext,
                            size_bytes=len(raw), uploader_id=g.user.id)
                save_file(note, raw)
                db.session.add(note)
                db.session.commit()
                flash("Not yüklendi.", "success")
                return redirect(url_for("index"))
    return render_template("upload.html")


@app.route("/not/<int:note_id>/indir")
def download(note_id):
    note = db.get_or_404(Note, note_id)
    return send_file(io.BytesIO(load_file(note)), mimetype=MIME_TYPES[note.extension],
                     as_attachment=True, download_name=note.original_name)


@app.route("/not/<int:note_id>/sil", methods=["POST"])
@login_required
def delete(note_id):
    note = db.get_or_404(Note, note_id)
    if note.uploader_id != g.user.id and not g.user.is_admin:
        abort(403)
    delete_file(note)
    db.session.delete(note)
    db.session.commit()
    flash("Not silindi.", "success")
    return redirect(url_for("index"))


@app.route("/health")
def health():
    """Sunumda curl ile gösterilecek örnek istek/yanıt."""
    try:
        db.session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    return jsonify(status="ok" if db_ok else "degraded",
                   environment=ENV_LABEL,
                   database=db.engine.dialect.name,
                   database_ok=db_ok,
                   storage_backend=STORAGE_BACKEND,
                   note_count=Note.query.count() if db_ok else None,
                   time_utc=datetime.now(timezone.utc).isoformat(timespec="seconds")), 200 if db_ok else 503


@app.errorhandler(413)
def too_large(_):
    flash(f"Dosya çok büyük. Sınır: {app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)} MB.", "error")
    return redirect(url_for("upload"))


@app.template_filter("size")
def human_size(n):
    return f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


@app.template_filter("date")
def human_date(d):
    return d.strftime("%d.%m.%Y %H:%M") if d else ""


if __name__ == "__main__":
    app.run(debug=True)
