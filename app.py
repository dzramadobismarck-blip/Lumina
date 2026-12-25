
import re, os, hashlib, hmac, secrets, datetime as dt
import jwt, pandas as pd
from fastapi import FastAPI, Depends, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from sqlalchemy import LargeBinary, func, create_engine, Column, Integer, String, Float, Boolean, ForeignKey, UniqueConstraint, Index, event, text
from sqlalchemy.orm import declarative_base, sessionmaker, Session, deferred
from predict import Forecaster, risk_flags, predicted_aggregates
from shs import recommend as shs_recommend, canon as shs_canon
import staffatt, docs
import sms as smsmod, fees as feesmod, exporter
import registers
from learner import clean_profile, profile as learner_profile, age_text, missing_fields
from analytics import subject_stats, rank_students, grade_distribution, attendance_pct, term_trend, at_risk, stanine_grades, bece_aggregate, combine_term, cat_due_dates, cat_status, grade_for, DEFAULT_BOUNDS
from reports import report_card_pdf, term_report_card_pdf, class_comparison, comparison_text
from notifier import send_email, send_sms
from bulk import parse_students, parse_teachers
from fastapi import UploadFile, File, Form, Request
from ratelimit import Limiter, make_limiter
from cache import TTLCache
from security import hash_pw, check_pw, needs_rehash, ITERATIONS as PBKDF2_ITERATIONS
import logging, threading
from starlette.concurrency import run_in_threadpool
from fastapi.middleware.gzip import GZipMiddleware
from curriculum import class_subjects, level_of, LEVELS, SCHOOL_TYPES, classes_for, class_subjects_for, base_class, STD_CLASSES
from fastapi.responses import Response
from datetime import date, timedelta

ENV = os.getenv("ENV", "development")
SECRET = os.getenv("SECRET_KEY", "change-me")
if ENV == "production" and (SECRET == "change-me" or len(SECRET) < 32):
    raise RuntimeError("Set SECRET_KEY to a random value of 32+ characters in production")
DB_URL = os.getenv("DATABASE_URL", "sqlite:///school.db").replace("postgres://", "postgresql://", 1)
log = logging.getLogger("school")
login_limiter = make_limiter("login", 5, 900)
reset_limiter = make_limiter("reset", 5, 3600)
signup_limiter = make_limiter("signup", 10, 3600)
IS_SQLITE = DB_URL.startswith("sqlite")
if ENV == "production" and PBKDF2_ITERATIONS < 300_000: raise RuntimeError("PBKDF2_ITERATIONS must be at least 300000 in production")
RATE_LIMIT_IP = int(os.getenv("RATE_LIMIT_PER_MIN", "0")); RATE_LIMIT_USER = int(os.getenv("RATE_LIMIT_USER_PER_MIN", "0"))   # 0 = off (turned on in docker-compose)
FORECAST_CACHE_SECONDS = float(os.getenv("FORECAST_CACHE_SECONDS", "30"))
AUDIT_RETENTION_DAYS = int(os.getenv("AUDIT_RETENTION_DAYS", "365"))
engine = create_engine(DB_URL, connect_args={"check_same_thread": False, "timeout": 30} if IS_SQLITE else {}, pool_pre_ping=True,
                       **({} if IS_SQLITE else dict(pool_size=int(os.getenv("DB_POOL_SIZE", "10")), max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "20")), pool_timeout=30, pool_recycle=1800)))
if IS_SQLITE:
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(conn, _):          # let readers and a writer work together, and wait instead of failing when busy
        cur = conn.cursor(); cur.execute("PRAGMA journal_mode=WAL"); cur.execute("PRAGMA synchronous=NORMAL"); cur.execute("PRAGMA busy_timeout=30000"); cur.close()
SessionLocal = sessionmaker(bind=engine)
Base = declarative_base()

class Region(Base):
    __tablename__ = "region"; id = Column(Integer, primary_key=True); name = Column(String, unique=True)
class District(Base):
    __tablename__ = "district"; id = Column(Integer, primary_key=True); name = Column(String); region = Column(String, default=""); region_id = Column(Integer, ForeignKey("region.id"), nullable=True)
class Circuit(Base):
    __tablename__ = "circuit"; id = Column(Integer, primary_key=True); district_id = Column(Integer, ForeignKey("district.id")); name = Column(String)
    __table_args__ = (UniqueConstraint("district_id", "name"),)
class School(Base):
    __tablename__ = "school"; id = Column(Integer, primary_key=True); name = Column(String); school_type = Column(String, default="basic_full"); circuit_id = Column(Integer, ForeignKey("circuit.id"), nullable=True); requested_circuit_id = Column(Integer, nullable=True); jhs_mode = Column(String, default="stanine")
    head_name = Column(String, default=""); address = Column(String, default=""); promotion_mark = Column(Float, default=40.0); cat_max = Column(Float, default=20.0); brand_color = Column(String, default="#1f3a5f"); logo = Column(LargeBinary, nullable=True)
class User(Base):
    __tablename__ = "app_user"; id = Column(Integer, primary_key=True)
    token_version = Column(Integer, default=1)    # raised whenever the password changes, which signs the user out everywhere
    school_id = Column(Integer, ForeignKey("school.id")); email = Column(String, unique=True)
    password_hash = Column(String); role = Column(String); name = Column(String, default=""); must_change = Column(Boolean, default=False)
    circuit_id = Column(Integer, nullable=True); district_id = Column(Integer, nullable=True); region_id = Column(Integer, nullable=True); active = Column(Boolean, default=True)
class Student(Base):
    __tablename__ = "student"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); admission_no = Column(String); name = Column(String)
    class_name = Column(String); photo = Column(LargeBinary, nullable=True)
    admission_year = Column(Integer, nullable=True); date_of_birth = Column(String, nullable=True); sex = Column(String, nullable=True)
    health_condition = Column(String, nullable=True); home_town = Column(String, nullable=True)
    guardian_name = Column(String, nullable=True); guardian_contact = Column(String, nullable=True)
class Subject(Base):
    __tablename__ = "subject"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); name = Column(String)
class SchoolClass(Base):
    __tablename__ = "school_class"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); name = Column(String); base = Column(String)
    __table_args__ = (UniqueConstraint("school_id", "name"),)
class ImprovementGoal(Base):
    __tablename__ = "improvement_goal"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); title = Column(String); target = Column(String, default=""); owner = Column(String, default="")
    due = Column(String, default=""); status = Column(String, default="not_started"); progress = Column(Integer, default=0); notes = Column(String, default="")
    review = Column(String, default=""); reviewed_by = Column(String, default=""); updated = Column(String, default="")
class SmsLog(Base):
    __tablename__ = "sms_log"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, index=True); student_id = Column(Integer, nullable=True); to_number = Column(String); kind = Column(String); message = Column(String)
    status = Column(String); detail = Column(String, default=""); created = Column(String, index=True)
class FeeItem(Base):
    __tablename__ = "fee_item"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id"), index=True); name = Column(String); amount = Column(Float); class_name = Column(String, default="")
    academic_year = Column(String); term = Column(Integer)
class Payment(Base):
    __tablename__ = "fee_payment"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id"), index=True); student_id = Column(Integer, ForeignKey("student.id"), index=True); amount = Column(Float)
    method = Column(String, default="cash"); reference = Column(String, default="", index=True); paid_on = Column(String); academic_year = Column(String, default=""); term = Column(Integer, default=0)
    note = Column(String, default=""); status = Column(String, default="confirmed"); recorded_by = Column(Integer, nullable=True); created = Column(String)
class SchoolSetting(Base):
    __tablename__ = "school_setting"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); key = Column(String); value = Column(String, default="")
    __table_args__ = (UniqueConstraint("school_id", "key"),)
class SchoolVisit(Base):
    __tablename__ = "school_visit"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id"), index=True); siso_id = Column(Integer, ForeignKey("app_user.id")); visit_date = Column(String); purpose = Column(String)
    observations = Column(String, default=""); strengths = Column(String, default=""); concerns = Column(String, default=""); actions = Column(String, default="")
    follow_up_date = Column(String, default=""); status = Column(String, default="open"); school_response = Column(String, default=""); responded_by = Column(String, default="")
    created = Column(String); updated = Column(String)
class Exam(Base):
    __tablename__ = "exam"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); name = Column(String); term = Column(Integer, default=1); date = Column(String, default=""); academic_year = Column(String, default=""); kind = Column(String, default="exam")
class Result(Base):
    __tablename__ = "exam_result"; id = Column(Integer, primary_key=True)
    exam_id = Column(Integer, ForeignKey("exam.id")); student_id = Column(Integer, ForeignKey("student.id"))
    subject_id = Column(Integer, ForeignKey("subject.id")); marks = Column(Float)
    max_marks = Column(Float, default=100); pass_marks = Column(Float, default=40); is_absent = Column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("exam_id", "student_id", "subject_id"),)
class Attendance(Base):
    __tablename__ = "attendance"; id = Column(Integer, primary_key=True)
    student_id = Column(Integer, ForeignKey("student.id")); day = Column(String); status = Column(String)
    __table_args__ = (UniqueConstraint("student_id", "day"),)
class Link(Base):
    __tablename__ = "user_student"; id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("app_user.id")); student_id = Column(Integer, ForeignKey("student.id"))
class Notification(Base):
    __tablename__ = "notification"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer); student_id = Column(Integer); message = Column(String); created = Column(String)
    sent = Column(Boolean, default=False); status = Column(String, default="")
class GradeBound(Base):
    __tablename__ = "grade_boundary"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); min_mark = Column(Float); max_mark = Column(Float); grade = Column(String)
class Slot(Base):
    __tablename__ = "timetable"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); class_name = Column(String); day = Column(Integer); period = Column(Integer)
    subject_id = Column(Integer, ForeignKey("subject.id")); teacher_id = Column(Integer, ForeignKey("app_user.id"))
    __table_args__ = (UniqueConstraint("school_id", "class_name", "day", "period"),)
class ClassSubject(Base):
    __tablename__ = "class_subject"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); class_name = Column(String); subject_id = Column(Integer, ForeignKey("subject.id"))
    optional = Column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("school_id", "class_name", "subject_id"),)
class TeacherAssignment(Base):
    __tablename__ = "teacher_assignment"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); user_id = Column(Integer, ForeignKey("app_user.id"))
    class_name = Column(String); subject_id = Column(Integer, ForeignKey("subject.id"), nullable=True)  # null = class teacher (all subjects)
    __table_args__ = (UniqueConstraint("school_id", "class_name", "subject_id"),)
class StudentSubject(Base):
    __tablename__ = "student_subject"; id = Column(Integer, primary_key=True)
    student_id = Column(Integer, ForeignKey("student.id")); subject_id = Column(Integer, ForeignKey("subject.id"))
    __table_args__ = (UniqueConstraint("student_id", "subject_id"),)
class AssessmentWeight(Base):
    __tablename__ = "assessment_weight"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); level = Column(String, default="all"); kind = Column(String); weight = Column(Float)
    __table_args__ = (UniqueConstraint("school_id", "level", "kind"),)
class Remark(Base):
    __tablename__ = "report_remark"; id = Column(Integer, primary_key=True)
    student_id = Column(Integer, ForeignKey("student.id")); academic_year = Column(String); term = Column(Integer)
    teacher_remark = Column(String, default=""); head_remark = Column(String, default=""); promotion = Column(String, default="")
    __table_args__ = (UniqueConstraint("student_id", "academic_year", "term"),)
class TermDate(Base):
    __tablename__ = "term_date"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); academic_year = Column(String); term = Column(Integer)
    closing = Column(String, default=""); reopening = Column(String, default=""); start_date = Column(String, default=""); weeks = Column(Integer, nullable=True)
    __table_args__ = (UniqueConstraint("school_id", "academic_year", "term"),)
class DocumentFolder(Base):
    __tablename__ = "document_folder"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); name = Column(String); parent_id = Column(Integer, ForeignKey("document_folder.id"), nullable=True)
    default_audience = Column(String, default="staff"); created_by = Column(Integer, ForeignKey("app_user.id")); created_at = Column(String)
class SchoolDocument(Base):
    __tablename__ = "school_document"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); name = Column(String); category = Column(String, default="Other"); description = Column(String, default="")
    audience = Column(String, default="staff")   # head | staff | all
    folder_id = Column(Integer, ForeignKey("document_folder.id"), nullable=True)
    filename = Column(String, default=""); content_type = Column(String); ext = Column(String); size = Column(Integer); data = deferred(Column(LargeBinary))   # not loaded when listing documents
    uploaded_by = Column(Integer, ForeignKey("app_user.id")); uploaded_at = Column(String)
class AuditEvent(Base):
    __tablename__ = "audit_event"; id = Column(Integer, primary_key=True)
    at = Column(String, index=True); user_id = Column(Integer); school_id = Column(Integer); method = Column(String); path = Column(String); status = Column(Integer); ip = Column(String)
class ClassTeacher(Base):
    __tablename__ = "class_teacher"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); class_name = Column(String); user_id = Column(Integer, ForeignKey("app_user.id"))   # used for JHS; KG/primary use the teacher assigned to the whole class
    __table_args__ = (UniqueConstraint("school_id", "class_name"),)
class ClassRegister(Base):
    __tablename__ = "class_register"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); class_name = Column(String); day = Column(String)
    closed_by = Column(Integer, ForeignKey("app_user.id")); closed_at = Column(String)
    __table_args__ = (UniqueConstraint("school_id", "class_name", "day"),)
class TermRegister(Base):
    __tablename__ = "term_register"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); class_name = Column(String); academic_year = Column(String); term = Column(Integer)
    days_open = Column(Integer); closed_by = Column(Integer, ForeignKey("app_user.id")); closed_at = Column(String)
    boys_on_roll = Column(Integer); girls_on_roll = Column(Integer); boys_attendances = Column(Integer); girls_attendances = Column(Integer)
    __table_args__ = (UniqueConstraint("school_id", "class_name", "academic_year", "term"),)
class MonthRegister(Base):
    __tablename__ = "month_register"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); class_name = Column(String); month = Column(String)      # YYYY-MM
    days_open = Column(Integer); closed_by = Column(Integer, ForeignKey("app_user.id")); closed_at = Column(String)
    boys_on_roll = Column(Integer); girls_on_roll = Column(Integer); boys_attendances = Column(Integer); girls_attendances = Column(Integer)
    __table_args__ = (UniqueConstraint("school_id", "class_name", "month"),)
class SchoolDay(Base):
    __tablename__ = "school_day"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); day = Column(String); kind = Column(String); note = Column(String, default="")   # kind: holiday | strike
    __table_args__ = (UniqueConstraint("school_id", "day"),)
class TeacherAttendance(Base):
    __tablename__ = "teacher_attendance"; id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("school.id")); teacher_id = Column(Integer, ForeignKey("app_user.id"))
    academic_year = Column(String); term = Column(Integer); day = Column(String); status = Column(String)
    permission = Column(Boolean, nullable=True); reason = Column(String, default="")
    letter = Column(LargeBinary, nullable=True); letter_name = Column(String, default=""); letter_type = Column(String, default="")
    marked_by = Column(Integer, ForeignKey("app_user.id"))
    __table_args__ = (UniqueConstraint("teacher_id", "day"),)
class KGRating(Base):
    __tablename__ = "kg_rating"; id = Column(Integer, primary_key=True)
    student_id = Column(Integer, ForeignKey("student.id")); subject_id = Column(Integer, ForeignKey("subject.id"))
    academic_year = Column(String); term = Column(Integer); level = Column(String); note = Column(String, default="")
    __table_args__ = (UniqueConstraint("student_id", "subject_id", "academic_year", "term"),)
class SyncOp(Base):
    __tablename__ = "sync_op"; id = Column(Integer, primary_key=True)
    op_id = Column(String, unique=True, index=True); user_id = Column(Integer, ForeignKey("app_user.id")); school_id = Column(Integer, ForeignKey("school.id"))
    op_type = Column(String); status = Column(String); detail = Column(String, default=""); captured_at = Column(String, default=""); received_at = Column(String, default="")
class Contact(Base):
    __tablename__ = "contact"; id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("app_user.id")); phone = Column(String)
@event.listens_for(User.password_hash, "set")
def _password_changed(target, value, old, initiator):
    target.token_version = (target.token_version or 0) + 1

_INDEXED = {"school_id", "student_id", "user_id", "exam_id", "subject_id", "class_name", "day", "district_id", "circuit_id", "region_id", "folder_id", "parent_id", "teacher_id"}
for _t in Base.metadata.tables.values():
    for _c in _t.columns:
        if _c.name in _INDEXED and not _c.primary_key and not _c.unique and not _c.index: Index(f"ix_{_t.name}_{_c.name}", _c)
    if {"student_id", "day"} <= set(_t.columns.keys()): Index(f"ix_{_t.name}_student_day", _t.c.student_id, _t.c.day)
    if {"school_id", "class_name"} <= set(_t.columns.keys()): Index(f"ix_{_t.name}_school_class", _t.c.school_id, _t.c.class_name)

if ENV != "production": Base.metadata.create_all(engine)  # in production, use: alembic upgrade head

DUMMY_HASH = hash_pw("not-a-real-password")       # checked when the email is unknown so response time does not reveal which emails exist

def bootstrap_super_admin():
    em, pw = os.getenv("SUPERADMIN_EMAIL"), os.getenv("SUPERADMIN_PASSWORD")
    if not em or not pw: return
    try:
        with SessionLocal() as s:
            if not s.query(User).filter_by(email=em).first():
                s.add(User(email=em, name="Platform administrator", password_hash=hash_pw(pw), role="super_admin", must_change=True)); s.commit()
    except Exception as e: print("super admin bootstrap skipped:", e)
bootstrap_super_admin()

_docs_on = ENV != "production" or os.getenv("ENABLE_DOCS") == "1"
app = FastAPI(title="Lumina School Management System", description="Developed by MarKon Digital", contact={"name": "MarKon Digital"}, **({} if _docs_on else dict(docs_url=None, redoc_url=None, openapi_url=None)))
app.add_middleware(GZipMiddleware, minimum_size=1024)
if ENV == "production":
    @app.middleware("http")
    async def secure(request: Request, call_next):
        if request.headers.get("x-forwarded-proto", "https") == "http":
            from fastapi.responses import RedirectResponse
            return RedirectResponse(str(request.url).replace("http://", "https://", 1), status_code=308)
        resp = await call_next(request)
        resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        resp.headers["X-Content-Type-Options"] = "nosniff"; resp.headers["X-Frame-Options"] = "DENY"
        return resp
def client_ip(request: Request):
    return (request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "unknown"))

# ---------- Protection for every request: size limit, throttling, security headers, audit trail ----------
from fastapi.responses import JSONResponse
BIG_UPLOADS = ("/documents", "/committee/minutes", "/students/bulk", "/teachers/bulk", "/school/logo", "/photo", "/letter")
STATIC_PATHS = ("/", "/markon-logo.jpg", "/photos/hero.jpg", "/sw.js")
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; "
       "object-src 'self' blob:; frame-src 'self' blob:; worker-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
ip_throttle = make_limiter("ip", max(1, RATE_LIMIT_IP), 60); user_throttle = make_limiter("user", max(1, RATE_LIMIT_USER), 60)

def body_limit(path):
    if path.startswith("/sync/batch"): return 5_000_000
    return 11_000_000 if any(p in path for p in BIG_UPLOADS) else 1_000_000

def write_audit(uid, school_id, method, path, status, ip):
    s = SessionLocal()
    try: s.add(AuditEvent(at=dt.datetime.utcnow().isoformat() + "Z", user_id=uid, school_id=school_id, method=method, path=path[:200], status=status, ip=(ip or "")[:64])); s.commit()
    except Exception: log.exception("audit write failed")
    finally: s.close()

def too_many(retry=60):
    return JSONResponse({"detail": "Too many requests. Please slow down and try again shortly."}, status_code=429, headers={"Retry-After": str(retry)})

@app.middleware("http")
async def guard(request: Request, call_next):
    path, method = request.url.path, request.method
    if path in ("/health", "/ready"): return await call_next(request)
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > body_limit(path): return JSONResponse({"detail": "That request is too large"}, status_code=413)
    ip = client_ip(request); auth = request.headers.get("authorization", ""); claims = token_claims(auth[7:]) if auth.lower().startswith("bearer ") else None
    if RATE_LIMIT_IP:
        if ip_throttle.blocked(ip): return too_many(ip_throttle.retry_after(ip))
        ip_throttle.fail(ip)
    if RATE_LIMIT_USER and claims:
        k = str(claims["sub"])
        if user_throttle.blocked(k): return too_many(user_throttle.retry_after(k))
        user_throttle.fail(k)
    resp = await call_next(request)
    h = resp.headers
    h["X-Content-Type-Options"] = "nosniff"; h["X-Frame-Options"] = "DENY"; h["Referrer-Policy"] = "no-referrer"
    h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"; h["Cross-Origin-Opener-Policy"] = "same-origin"
    if ENV == "production": h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if not path.startswith(("/docs", "/redoc", "/openapi.json")): h["Content-Security-Policy"] = CSP
    if path not in STATIC_PATHS and "cache-control" not in h: h["Cache-Control"] = "no-store"
    if path not in STATIC_PATHS and (method not in ("GET", "HEAD", "OPTIONS") or resp.status_code in (401, 403, 429)):
        try: await run_in_threadpool(write_audit, int(claims["sub"]) if claims else None, claims.get("sch") if claims else None, method, path, resp.status_code, ip)
        except Exception: log.exception("audit failed")
    return resp

@app.on_event("startup")
def purge_old_audit():
    if AUDIT_RETENTION_DAYS <= 0: return
    s = SessionLocal()
    try: s.query(AuditEvent).filter(AuditEvent.at < (dt.datetime.utcnow() - dt.timedelta(days=AUDIT_RETENTION_DAYS)).isoformat()).delete(); s.commit()
    except Exception: log.exception("audit purge failed")
    finally: s.close()
oauth = OAuth2PasswordBearer(tokenUrl="login")
def db():
    s = SessionLocal()
    try: yield s
    finally: s.close()

def make_token(u):
    now = dt.datetime.utcnow()
    return jwt.encode({"sub": str(u.id), "tv": u.token_version or 0, "sch": u.school_id, "iat": now, "exp": now + dt.timedelta(hours=8)}, SECRET, algorithm="HS256")

def token_claims(token):
    try: c = jwt.decode(token, SECRET, algorithms=["HS256"], options={"require": ["exp", "sub"]})
    except jwt.PyJWTError: return None
    return None if c.get("typ") else c            # password-reset tokens are never accepted as logins

def load_user(token: str = Depends(oauth), s: Session = Depends(db)) -> User:
    c = token_claims(token)
    if not c: raise HTTPException(401, "Invalid token")
    u = s.get(User, int(c["sub"]))
    if not u or u.active is False: raise HTTPException(401, "Unknown or deactivated user")
    if c.get("tv", 0) != (u.token_version or 0): raise HTTPException(401, "Your session has ended. Please log in again")
    return u
COMMITTEE_ROLES = ("smc", "pta")        # School Management Committee and PTA members: school-wide summary only
COMMITTEE_PATHS = ("/home", "/committee/overview", "/committee/report.pdf", "/committee/minutes", "/improvement-plan")
def current_user(request: Request, u: User = Depends(load_user)) -> User:
    if u.must_change: raise HTTPException(403, "Password change required: use POST /me/password")
    if u.role in COMMITTEE_ROLES and not any(request.url.path == p or request.url.path.startswith(p + "/") for p in COMMITTEE_PATHS):
        raise HTTPException(403, "This account can see the school summary and the improvement plan only")
    return u
def require(*roles):
    def dep(u: User = Depends(current_user)):
        if ("admin" if u.role == "headteacher" else u.role) not in roles: raise HTTPException(403, "Forbidden")
        return u
    return dep

class Register(BaseModel):
    school_name: str; email: str; password: str; school_type: str; circuit_id: int = 0
    region: str = ""; district: str = ""; circuit: str = ""
@app.get("/school-types")
def school_types():
    return [dict(value=k, label=v["label"], classes=classes_for(k)) for k, v in SCHOOL_TYPES.items()]
@app.post("/register-school")
def register_school(b: Register, request: Request, s: Session = Depends(db)):
    check_signup(request)
    if b.school_type not in SCHOOL_TYPES: raise HTTPException(422, "Choose the level of your school: " + ", ".join(SCHOOL_TYPES))
    if s.query(User).filter_by(email=b.email).first(): raise HTTPException(409, "Email already registered")
    cid = b.circuit_id or None
    if cid and not s.get(Circuit, cid): raise HTTPException(422, "Unknown circuit")
    if b.circuit.strip(): cid = place(s, b.region, b.district, b.circuit).id
    sc = School(name=b.school_name, school_type=b.school_type, circuit_id=cid, requested_circuit_id=cid); s.add(sc); s.flush()
    s.add(User(school_id=sc.id, email=b.email, password_hash=hash_pw(b.password), role="headteacher")); s.flush()
    for cls, items in class_subjects_for(b.school_type).items():
        for name, optional in items:
            sb = s.query(Subject).filter_by(school_id=sc.id, name=name).first()
            if not sb: sb = Subject(school_id=sc.id, name=name); s.add(sb); s.flush()
            s.add(ClassSubject(school_id=sc.id, class_name=cls, subject_id=sb.id, optional=optional))
    s.commit()
    return {"school_id": sc.id, "school_type": b.school_type, "classes": classes_for(b.school_type), "circuit_id": cid}

@app.post("/login")
def login(request: Request, f: OAuth2PasswordRequestForm = Depends(), s: Session = Depends(db)):
    keys = [f"u:{f.username.lower()}", f"ip:{client_ip(request)}"]
    for k in keys:
        if login_limiter.blocked(k): raise HTTPException(429, f"Too many attempts. Try again in {login_limiter.retry_after(k) // 60 + 1} minutes", headers={"Retry-After": str(login_limiter.retry_after(k))})
    u = s.query(User).filter_by(email=f.username).first()
    if not u: check_pw(f.password, DUMMY_HASH)
    if not u or not check_pw(f.password, u.password_hash) or u.active is False:
        for k in keys: login_limiter.fail(k)
        raise HTTPException(401, "Bad credentials")
    login_limiter.reset(keys[0])
    if needs_rehash(u.password_hash):      # move old hashes to the current strength without signing the user out elsewhere
        s.query(User).filter_by(id=u.id).update({"password_hash": hash_pw(f.password)}, synchronize_session=False); s.commit(); s.refresh(u)
    return {"access_token": make_token(u), "token_type": "bearer", "must_change_password": bool(u.must_change)}

class NewUser(BaseModel):
    email: str; password: str; role: str
@app.post("/users")
def add_user(b: NewUser, u: User = Depends(require("admin")), s: Session = Depends(db)):
    if b.role not in ("teacher", "parent", "student"): raise HTTPException(422, "role must be teacher, parent or student")
    if s.query(User).filter_by(email=b.email).first(): raise HTTPException(409, "Email already registered")
    valid_pw(b.password)
    s.add(User(school_id=u.school_id, email=b.email, password_hash=hash_pw(b.password), role=b.role)); s.commit(); return {"ok": True}

class NewStudent(BaseModel):
    admission_no: str; name: str; class_name: str
    admission_year: int | None = None; date_of_birth: str | None = None; sex: str | None = None; health_condition: str | None = None
    home_town: str | None = None; guardian_name: str | None = None; guardian_contact: str | None = None
PROFILE_KEYS = ("admission_year", "date_of_birth", "sex", "health_condition", "home_town", "guardian_name", "guardian_contact")

@app.post("/students")
def add_student(b: NewStudent, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    allowed = school_classes(s, u.school_id)
    if b.class_name not in allowed: raise HTTPException(422, f"Class must be one of: {', '.join(allowed)}")
    if u.role == "teacher" and not can_teach(s, u, b.class_name): raise HTTPException(403, f"You are not assigned to {b.class_name}")
    clean, errs = clean_profile({k: getattr(b, k) for k in PROFILE_KEYS})
    if errs: raise HTTPException(422, "; ".join(errs).capitalize())
    st = Student(school_id=u.school_id, admission_no=b.admission_no.strip(), name=b.name.strip(), class_name=b.class_name, **clean); s.add(st); s.commit()
    return dict(id=st.id, profile=learner_profile(st))

class StudentUpdate(BaseModel):
    name: str | None = None; admission_no: str | None = None; class_name: str | None = None
    admission_year: int | None = None; date_of_birth: str | None = None; sex: str | None = None; health_condition: str | None = None
    home_town: str | None = None; guardian_name: str | None = None; guardian_contact: str | None = None

@app.put("/students/{student_id}")
def update_student(student_id: int, b: StudentUpdate, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    st = s.get(Student, student_id)
    if not st or st.school_id != u.school_id: raise HTTPException(404, "Student not found")
    if u.role == "teacher" and not can_teach(s, u, st.class_name): raise HTTPException(403, f"You are not assigned to {st.class_name}")
    if u.role == "teacher" and ((b.admission_no and b.admission_no.strip() != st.admission_no) or (b.class_name and b.class_name != st.class_name)): raise HTTPException(403, "Only the headteacher can change the admission number or class")
    if b.class_name and b.class_name not in school_classes(s, u.school_id): raise HTTPException(422, "Unknown class for this school")
    raw = {k: getattr(b, k) for k in PROFILE_KEYS}
    clean, errs = clean_profile(raw)
    if errs: raise HTTPException(422, "; ".join(errs).capitalize())
    for k, v in clean.items(): setattr(st, k, v)
    if b.name and b.name.strip(): st.name = b.name.strip()
    if b.admission_no and b.admission_no.strip():
        if s.query(Student).filter(Student.school_id == u.school_id, Student.admission_no == b.admission_no.strip(), Student.id != st.id).first(): raise HTTPException(422, "Another learner already has that admission number")
        st.admission_no = b.admission_no.strip()
    if b.class_name: st.class_name = b.class_name
    s.commit(); return learner_profile(st)

@app.get("/students")
def students(u: User = Depends(current_user), s: Session = Depends(db)):
    return [learner_profile(x) for x in allowed_students(u, s)]

@app.get("/students/{student_id}")
def student_profile(student_id: int, u: User = Depends(current_user), s: Session = Depends(db)):
    if student_id not in [x.id for x in allowed_students(u, s)]: raise HTTPException(403, "Not allowed")
    return learner_profile(s.get(Student, student_id))

class Named(BaseModel):
    name: str
class NewExam(BaseModel):
    name: str; date: str = ""; term: int = 1; academic_year: str = ""; kind: str = "exam"

# ---------- School Management Committee / PTA ----------
MIN_GROUP = 5      # groups smaller than this are not shown, so no single learner can be picked out

def _pct(num, den): return round(float(num) / float(den) * 100, 1) if den else None

def term_window(s, sid, year, term):
    x = s.query(TermDate).filter_by(school_id=sid, academic_year=year, term=term).first()
    if not x or not x.start_date or not x.weeks: return None
    st = date.fromisoformat(x.start_date); return str(st), str(staffatt.term_end(st, x.weeks))

def attendance_in(s, sid, ids, start, end):
    la = ta = None
    if ids:
        rows = [r.status for r in s.query(Attendance).filter(Attendance.student_id.in_(ids), Attendance.day >= start, Attendance.day <= end)]
        if rows: la = _pct(sum(x in ("P", "L") for x in rows), len(rows))
    trows = [r.status for r in s.query(TeacherAttendance).filter(TeacherAttendance.school_id == sid, TeacherAttendance.day >= start, TeacherAttendance.day <= end)]
    if trows: ta = _pct(sum(x in ("P", "L") for x in trows), len(trows))
    return la, ta

def committee_home(u, s, year="", term=0, hy=""):
    sid = u.school_id; sc = s.get(School, sid); tp = term_progress(s, sid)
    studs = s.query(Student).filter_by(school_id=sid).all(); sex = {x.id: x.sex for x in studs}; ids = [x.id for x in studs]
    boys = sum(x.sex == "M" for x in studs); girls = sum(x.sex == "F" for x in studs)
    levels = {}
    for x in studs: lv = level_of(x.class_name) or "Other"; levels[lv] = levels.get(lv, 0) + 1
    f, long, used = forecast_for_school(s, sid); used = list(used or [])[-12:]
    frames = {}
    for yr, tm in used:
        try: frames[(yr, tm)] = term_df(s, sid, yr, tm)
        except HTTPException: pass
    used = [p for p in used if p in frames]
    history = []; prev_avg = None
    for yr, tm in used:
        g = frames[(yr, tm)]; avg = _pct(g.marks.sum(), g.max_marks.sum())
        win = term_window(s, sid, yr, tm); la, ta = attendance_in(s, sid, ids, *win) if win else (None, None)
        by_subj = {n: _pct(grp.marks.sum(), grp.max_marks.sum()) for n, grp in g.groupby("subject")}
        by_cls = {c: _pct(grp.marks.sum(), grp.max_marks.sum()) for c, grp in g.groupby("class_name") if grp.sid.nunique() >= MIN_GROUP}
        history.append(dict(year=yr, term=tm, label=f"Term {tm}, {yr}", short=f"T{tm} {yr}", average=avg, pass_rate=round(float((g.marks >= g.pass_marks).mean() * 100), 1),
                            change=round(avg - prev_avg, 1) if prev_avg is not None and avg is not None else None, learners_with_results=int(g.sid.nunique()),
                            learner_attendance=la, teacher_attendance=ta, by_subject=by_subj, by_class=by_cls)); prev_avg = avg
    years = sorted({x["year"] for x in history}); hy = hy if hy in years else ""
    view = [x for x in history if not hy or x["year"] == hy]            # the academic year filter applies to the history shown, not to the term-to-term change
    keys = {(x["year"], x["term"]) for x in view}
    sel = (year, term) if (year, term) in keys else ((view[-1]["year"], view[-1]["term"]) if view else None)
    trend = [dict(label=x["short"], average=x["average"], pass_rate=x["pass_rate"]) for x in view]
    subjects = sorted({n for x in view for n in x["by_subject"]})
    subject_history = dict(labels=[x["short"] for x in view], series=[dict(subject=n, values=[x["by_subject"].get(n) for x in view]) for n in subjects])
    perf = None; selected = None
    if sel:
        yr, tm = sel; g = frames[sel]; cur = next(x for x in history if (x["year"], x["term"]) == sel); idx = history.index(cur)
        by_class = sorted([dict(class_name=c, average=v, pass_rate=round(float((grp.marks >= grp.pass_marks).mean() * 100), 1)) for c, grp in g.groupby("class_name") for v in [_pct(grp.marks.sum(), grp.max_marks.sum())] if grp.sid.nunique() >= MIN_GROUP], key=lambda d0: cls_key(d0["class_name"]))
        by_subject = sorted([dict(subject=n, average=_pct(grp.marks.sum(), grp.max_marks.sum())) for n, grp in g.groupby("subject")], key=lambda d0: d0["average"] or 0)
        g2 = g.assign(sex=g.sid.map(sex)); by_sex = []
        for code, label in (("M", "Boys"), ("F", "Girls")):
            grp = g2[g2.sex == code]
            if grp.sid.nunique() >= MIN_GROUP: by_sex.append(dict(group=label, average=_pct(grp.marks.sum(), grp.max_marks.sum()), pass_rate=round(float((grp.marks >= grp.pass_marks).mean() * 100), 1)))
        prev = history[idx - 1]["average"] if idx > 0 else None
        perf = dict(label=cur["label"], average=cur["average"], pass_rate=cur["pass_rate"], previous=prev, change=cur["change"], by_class=by_class, by_subject=by_subject, by_sex=by_sex, learners_with_results=cur["learners_with_results"])
        selected = dict(year=yr, term=tm, label=cur["label"], latest=(sel == used[-1]))
    la, ta, period = None, None, "all recorded days"
    if selected:
        win = term_window(s, sid, *sel)
        if win: la, ta = attendance_in(s, sid, ids, *win); period = selected["label"]
    if la is None and ta is None and tp and (selected is None or selected["latest"] or (selected["year"], selected["term"]) == (tp["year"], tp["term"])):
        la, ta = attendance_in(s, sid, ids, tp["start"], tp["end"]); period = tp["label"]
    goals = s.query(ImprovementGoal).filter_by(school_id=sid).all()
    return dict(kind="committee", school=sc.name, school_type=sc.school_type or "basic_full", term=tp,
                learners=dict(total=len(studs), boys=boys, girls=girls, by_level=levels), teachers=dict(total=len(teachers_of(s, sid))), classes=len(school_classes(s, sid)),
                attendance=dict(learners=la, teachers=ta, period=period), performance=perf, trend=trend, history=view, subject_history=subject_history, years=years, year_filter=hy,
                periods=[dict(year=x["year"], term=x["term"], label=x["label"]) for x in view], selected=selected, min_group=MIN_GROUP,
                plan=dict(total=len(goals), done=sum(g0.status == "done" for g0 in goals), in_progress=sum(g0.status == "in_progress" for g0 in goals), delayed=sum(g0.status == "delayed" for g0 in goals)), alerts=[])

@app.get("/committee/overview")
def committee_overview(year: str = "", term: int = 0, hy: str = "", u: User = Depends(require("smc", "pta", "admin")), s: Session = Depends(db)):
    return committee_home(u, s, year, term, hy)

@app.get("/committee/report.pdf")
def committee_report(year: str = "", term: int = 0, hy: str = "", u: User = Depends(require("smc", "pta", "admin")), s: Session = Depends(db)):
    import committee_pdf
    d = committee_home(u, s, year, term, hy); goals = [goal_row(x) for x in s.query(ImprovementGoal).filter_by(school_id=u.school_id).order_by(ImprovementGoal.id)]
    pdf = committee_pdf.build(d, goals, os.path.join(os.path.dirname(__file__), "assets"))
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": 'attachment; filename="school-summary.pdf"', "Cache-Control": "no-store"})

class NewMember(BaseModel):
    name: str; email: str; password: str; role: str = "smc"
@app.post("/committee")
def add_member(b: NewMember, u: User = Depends(require("admin")), s: Session = Depends(db)):
    if b.role not in COMMITTEE_ROLES: raise HTTPException(422, "Role must be smc or pta")
    email = b.email.strip().lower()
    if not b.name.strip() or "@" not in email: raise HTTPException(422, "A name and a valid email are required")
    if len(b.password) < 8: raise HTTPException(422, "Password must be at least 8 characters")
    if s.query(User).filter(User.email == email).first(): raise HTTPException(409, "Email already registered")
    m = User(school_id=u.school_id, email=email, name=b.name.strip(), password_hash=hash_pw(b.password), role=b.role, must_change=True); s.add(m); s.commit()
    return {"id": m.id, "note": "Share the temporary password privately. The member must change it at first login."}
@app.get("/committee")
def list_members(u: User = Depends(require("admin")), s: Session = Depends(db)):
    return [dict(id=m.id, name=m.name, email=m.email, role=m.role, active=m.active is not False) for m in s.query(User).filter(User.school_id == u.school_id, User.role.in_(COMMITTEE_ROLES)).order_by(User.name)]
@app.put("/committee/{member_id}/active")
def set_member_active(member_id: int, active: bool, u: User = Depends(require("admin")), s: Session = Depends(db)):
    m = s.get(User, member_id)
    if not m or m.school_id != u.school_id or m.role not in COMMITTEE_ROLES: raise HTTPException(404, "Member not found")
    m.active = active; m.token_version = (m.token_version or 0) + 1; s.commit(); return {"ok": True, "active": active}

GOAL_STATUS = ("not_started", "in_progress", "done", "delayed")
class GoalIn(BaseModel):
    title: str; target: str = ""; owner: str = ""; due: str = ""; status: str = "not_started"; progress: int = 0; notes: str = ""
class ReviewIn(BaseModel):
    review: str
def goal_row(g0):
    return dict(id=g0.id, title=g0.title, target=g0.target or "", owner=g0.owner or "", due=g0.due or "", status=g0.status, progress=g0.progress or 0, notes=g0.notes or "", review=g0.review or "", reviewed_by=g0.reviewed_by or "", updated=g0.updated or "")
def apply_goal(g0, b):
    t = b.title.strip()
    if not t or len(t) > 200: raise HTTPException(422, "Give the goal a short title (up to 200 characters)")
    if b.status not in GOAL_STATUS: raise HTTPException(422, "Status must be one of: " + ", ".join(GOAL_STATUS))
    if not 0 <= b.progress <= 100: raise HTTPException(422, "Progress must be between 0 and 100")
    if b.due:
        try: date.fromisoformat(b.due)
        except ValueError: raise HTTPException(422, "Due date must look like 2027-03-31")
    if max(len(b.target), len(b.notes), len(b.owner)) > 600: raise HTTPException(422, "Text is too long (600 characters at most)")
    g0.title, g0.target, g0.owner, g0.due, g0.status, g0.notes = t, b.target.strip(), b.owner.strip(), b.due, b.status, b.notes.strip()
    g0.progress = 100 if b.status == "done" else b.progress; g0.updated = dt.datetime.utcnow().date().isoformat()
@app.get("/improvement-plan")
def get_plan(u: User = Depends(require("admin", "smc", "pta")), s: Session = Depends(db)):
    return [goal_row(x) for x in s.query(ImprovementGoal).filter_by(school_id=u.school_id).order_by(ImprovementGoal.id)]
@app.post("/improvement-plan")
def add_goal(b: GoalIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    x = ImprovementGoal(school_id=u.school_id); apply_goal(x, b); s.add(x); s.commit(); return goal_row(x)
@app.put("/improvement-plan/{goal_id}")
def edit_goal(goal_id: int, b: GoalIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    x = s.get(ImprovementGoal, goal_id)
    if not x or x.school_id != u.school_id: raise HTTPException(404, "Goal not found")
    apply_goal(x, b); s.commit(); return goal_row(x)
@app.put("/improvement-plan/{goal_id}/review")
def review_goal(goal_id: int, b: ReviewIn, u: User = Depends(require("smc")), s: Session = Depends(db)):
    x = s.get(ImprovementGoal, goal_id)
    if not x or x.school_id != u.school_id: raise HTTPException(404, "Goal not found")
    if len(b.review) > 500: raise HTTPException(422, "Keep the review under 500 characters")
    x.review = b.review.strip(); x.reviewed_by = u.name or u.email; x.updated = dt.datetime.utcnow().date().isoformat(); s.commit(); return goal_row(x)
@app.delete("/improvement-plan/{goal_id}")
def delete_goal(goal_id: int, u: User = Depends(require("admin")), s: Session = Depends(db)):
    x = s.get(ImprovementGoal, goal_id)
    if not x or x.school_id != u.school_id: raise HTTPException(404, "Goal not found")
    s.delete(x); s.commit(); return {"ok": True}

@app.post("/subjects")
def add_subject(b: Named, u: User = Depends(require("admin")), s: Session = Depends(db)):
    name = (b.name or "").strip()
    if not name or len(name) > 80: raise HTTPException(422, "Type the subject name (up to 80 characters)")
    if any((x.name or "").strip().lower() == name.lower() for x in s.query(Subject).filter_by(school_id=u.school_id)): raise HTTPException(409, f"{name} is already in your subject list")
    x = Subject(school_id=u.school_id, name=name); s.add(x); s.commit(); return {"id": x.id, "name": name}

# ---------- Classes and subjects chosen by the headteacher ----------
def school_classes(s, school_id):
    """Standard classes for the school type plus any classes or divisions the headteacher added."""
    sc = s.get(School, school_id)
    out = list(classes_for((sc.school_type if sc else None) or "basic_full"))
    for c in s.query(SchoolClass).filter_by(school_id=school_id):
        if c.name not in out: out.append(c.name)
    return sorted(out, key=cls_key)

def ensure_subject(s, school_id, name):
    for x in s.query(Subject).filter_by(school_id=school_id):
        if (x.name or "").strip().lower() == name.strip().lower(): return x
    x = Subject(school_id=school_id, name=name.strip()); s.add(x); s.flush(); return x

@app.get("/school/setup")
def school_setup(u: User = Depends(current_user), s: Session = Depends(db)):
    if not u.school_id: raise HTTPException(403, "This account is not attached to a school")
    sc = s.get(School, u.school_id); custom = {c.name for c in s.query(SchoolClass).filter_by(school_id=u.school_id)}
    counts = {}
    for (cn,) in s.query(Student.class_name).filter(Student.school_id == u.school_id): counts[cn] = counts.get(cn, 0) + 1
    cs = {}
    for c, sb in s.query(ClassSubject, Subject).join(Subject, Subject.id == ClassSubject.subject_id).filter(ClassSubject.school_id == u.school_id):
        cs.setdefault(c.class_name, []).append(dict(id=sb.id, name=sb.name, optional=bool(c.optional)))
    subjects = sorted([dict(id=x.id, name=x.name) for x in s.query(Subject).filter_by(school_id=u.school_id)], key=lambda d: d["name"].lower())
    return dict(school_type=sc.school_type or "basic_full", bases=STD_CLASSES, subjects=subjects, class_subjects=cs,
                classes=[dict(name=n, level=level_of(n), custom=n in custom, learners=counts.get(n, 0)) for n in school_classes(s, u.school_id)])

class NewClass(BaseModel):
    base: str; division: str = ""
@app.post("/classes")
def add_class(b: NewClass, u: User = Depends(require("admin")), s: Session = Depends(db)):
    base = b.base.strip()
    if base not in STD_CLASSES: raise HTTPException(422, "Choose a year group from the list")
    div = (b.division or "").strip()
    if div and not (div.isalnum() and len(div) <= 6): raise HTTPException(422, "A division is up to 6 letters or digits, such as A, B or Gold")
    name = f"{base} {div.upper() if len(div) == 1 else div}" if div else base
    if name in school_classes(s, u.school_id): raise HTTPException(409, f"{name} already exists")
    s.add(SchoolClass(school_id=u.school_id, name=name, base=base))
    own = s.query(ClassSubject).filter_by(school_id=u.school_id, class_name=base).all()
    if own:
        for c in own: s.add(ClassSubject(school_id=u.school_id, class_name=name, subject_id=c.subject_id, optional=c.optional))
    else:
        for sname, optional in class_subjects().get(base, []):
            s.add(ClassSubject(school_id=u.school_id, class_name=name, subject_id=ensure_subject(s, u.school_id, sname).id, optional=optional))
    s.commit(); return {"name": name}

@app.delete("/classes/{class_name}")
def remove_class(class_name: str, u: User = Depends(require("admin")), s: Session = Depends(db)):
    row = s.query(SchoolClass).filter_by(school_id=u.school_id, name=class_name).first()
    if not row: raise HTTPException(422, "Only classes you added can be removed")
    if s.query(Student).filter_by(school_id=u.school_id, class_name=class_name).count(): raise HTTPException(409, "This class still has learners. Move them to another class first")
    for M in (ClassSubject, TeacherAssignment, ClassTeacher): s.query(M).filter_by(school_id=u.school_id, class_name=class_name).delete()
    s.delete(row); s.commit(); return {"ok": True}

class SubjectPick(BaseModel):
    id: int; optional: bool = False
class ClassSubjectsIn(BaseModel):
    subjects: list[SubjectPick]
@app.put("/classes/{class_name}/subjects")
def set_class_subjects(class_name: str, b: ClassSubjectsIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    if class_name not in school_classes(s, u.school_id): raise HTTPException(422, f"{class_name} is not a class in this school")
    mine = {x.id for x in s.query(Subject).filter_by(school_id=u.school_id)}
    picks = {}
    for p in b.subjects:
        if p.id not in mine: raise HTTPException(422, "One of the subjects does not belong to this school")
        picks[p.id] = p.optional
    s.query(ClassSubject).filter_by(school_id=u.school_id, class_name=class_name).delete()
    for sid, opt in picks.items(): s.add(ClassSubject(school_id=u.school_id, class_name=class_name, subject_id=sid, optional=opt))
    s.commit(); return {"ok": True, "count": len(picks)}

@app.post("/exams")
def add_exam(b: NewExam, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    if b.term not in (1, 2, 3): raise HTTPException(422, "term must be 1, 2 or 3")
    if b.kind in SBA_KINDS: raise HTTPException(422, "Class assessments (CAT 1-12) are entered on the Class score screen")
    if b.kind not in KINDS: raise HTTPException(422, "kind must be group_work, class_test, project or exam")
    year = b.academic_year or default_year(b.date)
    if len(year.split("/")) != 2 or not all(p.isdigit() for p in year.split("/")): raise HTTPException(422, "academic_year must look like 2026/2027")
    x = Exam(school_id=u.school_id, name=b.name, date=b.date, term=b.term, academic_year=year, kind=b.kind); s.add(x); s.commit(); return {"id": x.id}

class Mark(BaseModel):
    student_id: int; subject_id: int; marks: float; max_marks: float = 100; pass_marks: float = 40; is_absent: bool = False
@app.post("/exams/{exam_id}/results")
def enter_marks(exam_id: int, items: list[Mark], u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    ex = s.get(Exam, exam_id)
    if not ex or ex.school_id != u.school_id: raise HTTPException(404, "Exam not found")
    for m in items:
        if m.marks < 0 or m.marks > m.max_marks: raise HTTPException(422, f"Invalid marks for student {m.student_id}")
        st = s.get(Student, m.student_id)
        if not st or st.school_id != u.school_id: raise HTTPException(404, f"Student {m.student_id} not found")
        if level_of(st.class_name) == "Kindergarten": raise HTTPException(422, "KG learners are assessed by observation, not marks. Use the KG ratings")
        if u.role == "teacher" and not can_teach(s, u, st.class_name, m.subject_id):
            raise HTTPException(403, f"You are not assigned to teach this subject in {st.class_name}")
        offered = s.query(ClassSubject).filter_by(school_id=u.school_id, class_name=st.class_name, subject_id=m.subject_id).first()
        if s.query(ClassSubject).filter_by(school_id=u.school_id, class_name=st.class_name).first() and not offered:
            raise HTTPException(422, f"Subject {m.subject_id} is not offered in {st.class_name}")
        if offered and offered.optional and not s.query(StudentSubject).filter_by(student_id=m.student_id, subject_id=m.subject_id).first():
            raise HTTPException(422, f"{st.name} is not enrolled in this optional subject")
        r = s.query(Result).filter_by(exam_id=exam_id, student_id=m.student_id, subject_id=m.subject_id).first()
        if r:
            for k, v in m.dict().items(): setattr(r, k, v)
        else: s.add(Result(exam_id=exam_id, **m.dict()))
    s.commit(); return {"saved": len(items)}

def school_bounds(s, school_id):
    rows = s.query(GradeBound).filter_by(school_id=school_id).order_by(GradeBound.min_mark.desc()).all()
    return [(r.min_mark, r.max_mark, r.grade) for r in rows] or None

class Bound(BaseModel):
    min_mark: float; max_mark: float; grade: str
@app.put("/grading-scale")
def set_scale(items: list[Bound], u: User = Depends(require("admin")), s: Session = Depends(db)):
    for i in items:
        if i.min_mark > i.max_mark: raise HTTPException(422, "min_mark must be <= max_mark")
    srt = sorted(items, key=lambda x: x.min_mark)
    for p, n in zip(srt, srt[1:]):
        if n.min_mark <= p.max_mark: raise HTTPException(422, f"Grade bands overlap: {p.grade} and {n.grade}")
    s.query(GradeBound).filter_by(school_id=u.school_id).delete()
    for i in items: s.add(GradeBound(school_id=u.school_id, **i.dict()))
    s.commit(); return {"saved": len(items)}
@app.get("/grading-scale")
def get_scale(u: User = Depends(current_user), s: Session = Depends(db)):
    return school_bounds(s, u.school_id) or "default"

def can_teach(s, u, class_name, subject_id=None):
    if u.role in ("admin", "headteacher"): return True
    for a in s.query(TeacherAssignment).filter_by(user_id=u.id, class_name=class_name):
        if a.subject_id is None or subject_id is None or a.subject_id == subject_id: return True
    return False

def exam_df(s, exam_id, school_id):
    ex = s.get(Exam, exam_id)
    if not ex or ex.school_id != school_id: raise HTTPException(404, "Exam not found")
    rows = s.query(Result, Student, Subject).join(Student, Student.id == Result.student_id).join(Subject, Subject.id == Result.subject_id).filter(Result.exam_id == exam_id).all()
    if not rows: raise HTTPException(404, "No results yet")
    return pd.DataFrame([dict(student=st.name, subject=sb.name, marks=0 if r.is_absent else r.marks, max_marks=r.max_marks, pass_marks=r.pass_marks) for r, st, sb in rows])

@app.get("/analytics/{exam_id}/subjects")
def a_subjects(exam_id: int, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    return subject_stats(exam_df(s, exam_id, u.school_id)).reset_index().to_dict("records")
@app.get("/analytics/{exam_id}/ranking")
def a_rank(exam_id: int, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    return rank_students(exam_df(s, exam_id, u.school_id), school_bounds(s, u.school_id)).reset_index().to_dict("records")
@app.get("/analytics/{exam_id}/grades")
def a_grades(exam_id: int, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    return grade_distribution(exam_df(s, exam_id, u.school_id), school_bounds(s, u.school_id)).reset_index().to_dict("records")

@app.get("/markon-logo.jpg", include_in_schema=False)
def markon_logo():
    return Response(open(os.path.join(os.path.dirname(__file__), "assets", "markon-digital.jpg"), "rb").read(), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

@app.get("/photos/hero.jpg", include_in_schema=False)
def hero_photo():
    return Response(open(os.path.join(os.path.dirname(__file__), "assets", "hero.jpg"), "rb").read(), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

@app.get("/sw.js")
def service_worker():
    return Response(open(os.path.join(os.path.dirname(__file__), "sw.js")).read(), media_type="application/javascript", headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})

@app.get("/", response_class=HTMLResponse)
def home():
    return open(os.path.join(os.path.dirname(__file__), "dashboard.html")).read()


# ---------- Attendance ----------
class AttItem(BaseModel):
    student_id: int; status: str
class AttBatch(BaseModel):
    day: str = ""; items: list[AttItem]
@app.post("/attendance")
def mark_attendance(b: AttBatch, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    day = b.day or date.today().isoformat()
    try: date.fromisoformat(day)
    except ValueError: raise HTTPException(422, "day must look like 2026-10-05")
    cl = closure(s, u.school_id, day)
    if cl: raise HTTPException(422, f"{day} is marked as {KIND_LABEL[cl.kind]}{' (' + cl.note + ')' if cl.note else ''}. Attendance is not taken on that day.")
    for i in b.items:
        if i.status not in ("P", "A", "L"): raise HTTPException(422, "status must be P, A or L")
        st = s.get(Student, i.student_id)
        if not st or st.school_id != u.school_id: raise HTTPException(404, f"Student {i.student_id} not found")
        guard_register(s, u, st.class_name, day)
        r = s.query(Attendance).filter_by(student_id=i.student_id, day=day).first()
        if r: r.status = i.status
        else: s.add(Attendance(student_id=i.student_id, day=day, status=i.status))
    s.commit(); return {"saved": len(b.items), "day": day}

def allowed_students(u, s):
    if u.role in ("smc", "pta"): return []      # committee members never see individual learners
    q = s.query(Student).filter_by(school_id=u.school_id)
    if u.role in ("parent", "student"):
        ids = [l.student_id for l in s.query(Link).filter_by(user_id=u.id)]
        q = q.filter(Student.id.in_(ids))
    return q.all()

# ---------- At-risk alerts ----------
@app.get("/at-risk")
def at_risk_list(drop: float = 15, min_att: float = 75, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    studs = {x.id: x.name for x in s.query(Student).filter_by(school_id=u.school_id)}
    att = pd.DataFrame([dict(student=studs[a.student_id], status=a.status) for a in s.query(Attendance).filter(Attendance.student_id.in_(studs))])
    exams = sorted(s.query(Exam).filter_by(school_id=u.school_id), key=lambda e: (e.date or "", e.id)); order = {e.id: i for i, e in enumerate(exams)}
    res = pd.DataFrame([dict(student=studs[r.student_id], exam_order=order[r.exam_id], marks=0 if r.is_absent else r.marks, max_marks=r.max_marks) for r in s.query(Result).filter(Result.student_id.in_(studs))])
    if att.empty or res.empty: return []
    t = term_trend(res)
    if "change" not in t.columns: t["change"] = 0.0
    d = at_risk(t[["change"]], attendance_pct(att), drop, min_att)
    return d[d.at_risk].reset_index().to_dict("records")

@app.post("/at-risk/notify")
def notify(u: User = Depends(require("admin")), s: Session = Depends(db)):
    flagged = at_risk_list(u=u, s=s); names = {x.name: x.id for x in s.query(Student).filter_by(school_id=u.school_id)}
    for f in flagged:
        s.add(Notification(school_id=u.school_id, student_id=names[f["student"]], created=date.today().isoformat(),
              message=f"{f['student']} flagged: attendance {f.get('attendance')}%, change {f.get('change')} pts"))
    s.commit(); return {"created": len(flagged)}

# ---------- Report card PDF ----------
@app.get("/exams/{exam_id}/report-card/{student_id}")
def report_card(exam_id: int, student_id: int, u: User = Depends(current_user), s: Session = Depends(db)):
    if student_id not in [x.id for x in allowed_students(u, s)]: raise HTTPException(403, "Not allowed")
    ex = s.get(Exam, exam_id); st = s.get(Student, student_id); sc = s.get(School, u.school_id)
    if not ex or ex.school_id != u.school_id: raise HTTPException(404, "Exam not found")
    rows = [dict(subject=sb.name, marks=0 if r.is_absent else r.marks, max_marks=r.max_marks, pass_marks=r.pass_marks)
            for r, sb in s.query(Result, Subject).join(Subject, Subject.id == Result.subject_id).filter(Result.exam_id == exam_id, Result.student_id == student_id)]
    if not rows: raise HTTPException(404, "No results")
    bd = school_bounds(s, u.school_id); rk = rank_students(exam_df(s, exam_id, u.school_id), bd); rank = int(rk.loc[st.name, "rank"]) if st.name in rk.index else None
    ap = [a.status for a in s.query(Attendance).filter_by(student_id=student_id)]
    pct = (sum(x in ("P", "L") for x in ap) / len(ap) * 100) if ap else None
    pdf = report_card_pdf(sc.name, dict(name=st.name, admission_no=st.admission_no, class_name=st.class_name), ex.name, rows, rank, pct, bd)
    return Response(pdf, media_type="application/pdf")

# ---------- Parent / student portal ----------
@app.post("/users/{user_id}/link/{student_id}")
def link(user_id: int, student_id: int, u: User = Depends(require("admin")), s: Session = Depends(db)):
    tu, st = s.get(User, user_id), s.get(Student, student_id)
    if not tu or not st or tu.school_id != u.school_id or st.school_id != u.school_id: raise HTTPException(404, "Not found")
    s.add(Link(user_id=user_id, student_id=student_id)); s.commit(); return {"ok": True}

@app.get("/portal/children")
def portal(u: User = Depends(require("parent", "student")), s: Session = Depends(db)):
    out = []
    for st in allowed_students(u, s):
        res = [dict(exam_id=r.exam_id, exam=ex.name, term=ex.term, academic_year=ex.academic_year, subject=sb.name, marks=0 if r.is_absent else r.marks, max_marks=r.max_marks)
               for r, sb, ex in s.query(Result, Subject, Exam).join(Subject, Subject.id == Result.subject_id).join(Exam, Exam.id == Result.exam_id).filter(Result.student_id == st.id)]
        ap = [a.status for a in s.query(Attendance).filter_by(student_id=st.id)]
        out.append(dict(student=st.name, class_name=st.class_name, results=res,
                        attendance_pct=round(sum(x in ("P", "L") for x in ap) / len(ap) * 100, 1) if ap else None,
                        notices=[n.message for n in s.query(Notification).filter_by(student_id=st.id)]))
    return out


# ---------- Timetable ----------
class NewSlot(BaseModel):
    class_name: str; day: int; period: int; subject_id: int; teacher_id: int = 0
@app.post("/timetable")
def add_slot(b: NewSlot, u: User = Depends(require("admin")), s: Session = Depends(db)):
    if not 0 <= b.day <= 6: raise HTTPException(422, "day must be 0-6")
    if not s.query(ClassSubject).filter_by(school_id=u.school_id, class_name=b.class_name, subject_id=b.subject_id).first():
        raise HTTPException(422, "This subject is not taught in this class")
    q = s.query(TeacherAssignment).filter_by(school_id=u.school_id, class_name=b.class_name)
    owners = [a.user_id for a in q if a.subject_id is None or a.subject_id == b.subject_id]
    if not owners: raise HTTPException(422, "No teacher is assigned to this subject in this class. Assign one first")
    if b.teacher_id and b.teacher_id not in owners: raise HTTPException(422, "That teacher is not assigned to this subject in this class")
    tid = b.teacher_id or owners[0]
    if s.query(Slot).filter_by(school_id=u.school_id, class_name=b.class_name, day=b.day, period=b.period).first(): raise HTTPException(409, "Slot already used for this class")
    if s.query(Slot).filter_by(school_id=u.school_id, teacher_id=tid, day=b.day, period=b.period).first(): raise HTTPException(409, "Teacher already teaching another class in this period")
    s.add(Slot(school_id=u.school_id, class_name=b.class_name, day=b.day, period=b.period, subject_id=b.subject_id, teacher_id=tid)); s.commit(); return {"ok": True, "teacher_id": tid}
@app.get("/timetable/{class_name}")
def timetable(class_name: str, u: User = Depends(current_user), s: Session = Depends(db)):
    q = s.query(Slot, Subject).join(Subject, Subject.id == Slot.subject_id).filter(Slot.school_id == u.school_id, Slot.class_name == class_name).order_by(Slot.day, Slot.period)
    return [dict(day=sl.day, period=sl.period, subject=sb.name, teacher_id=sl.teacher_id, teacher=(s.get(User, sl.teacher_id).name if s.get(User, sl.teacher_id) else "")) for sl, sb in q]

# ---------- Delivery ----------
class PhoneIn(BaseModel):
    phone: str
@app.put("/users/{user_id}/phone")
def set_phone(user_id: int, b: PhoneIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    tu = s.get(User, user_id)
    if not tu or tu.school_id != u.school_id: raise HTTPException(404, "Not found")
    c = s.query(Contact).filter_by(user_id=user_id).first()
    if c: c.phone = b.phone
    else: s.add(Contact(user_id=user_id, phone=b.phone))
    s.commit(); return {"ok": True}
@app.post("/notifications/send")
def deliver(u: User = Depends(require("admin")), s: Session = Depends(db)):
    done = failed = 0
    for n in s.query(Notification).filter_by(school_id=u.school_id, sent=False):
        ok_any, msgs = False, []
        for l in s.query(Link).filter_by(student_id=n.student_id):
            guardian = s.get(User, l.user_id); ph = s.query(Contact).filter_by(user_id=l.user_id).first()
            ok, m = send_email(guardian.email, "School alert", n.message); ok_any |= ok; msgs.append("email:" + m)
            if ph: ok, m = send_sms(ph.phone, n.message); ok_any |= ok; msgs.append("sms:" + m)
        n.sent, n.status = ok_any, "; ".join(msgs) or "no linked guardian"
        done += ok_any; failed += (not ok_any)
    s.commit(); return {"delivered": done, "not_delivered": failed}


# ---------- Ghana curriculum ----------
@app.post("/curriculum/seed")
def seed_curriculum(u: User = Depends(require("admin")), s: Session = Depends(db)):
    stype = s.get(School, u.school_id).school_type or "basic_full"
    subj = {x.name: x.id for x in s.query(Subject).filter_by(school_id=u.school_id)}
    created = 0
    for cls, items in class_subjects_for(stype).items():
        for name, optional in items:
            if name not in subj:
                sb = Subject(school_id=u.school_id, name=name); s.add(sb); s.flush(); subj[name] = sb.id
            if not s.query(ClassSubject).filter_by(school_id=u.school_id, class_name=cls, subject_id=subj[name]).first():
                s.add(ClassSubject(school_id=u.school_id, class_name=cls, subject_id=subj[name], optional=optional)); created += 1
    s.commit(); return {"subjects": len(subj), "class_subject_links": created}

@app.get("/curriculum/{class_name}")
def curriculum(class_name: str, u: User = Depends(current_user), s: Session = Depends(db)):
    q = s.query(ClassSubject, Subject).join(Subject, Subject.id == ClassSubject.subject_id).filter(ClassSubject.school_id == u.school_id, ClassSubject.class_name == class_name)
    return dict(level=level_of(class_name), subjects=[dict(id=sb.id, name=sb.name, optional=c.optional) for c, sb in q])


# ---------- Teachers (added by admin) ----------
# KG and Primary: one class teacher per class, teaches every subject.
# JHS: subject teachers; one teacher per (class, subject); a teacher may take several subjects and classes.
class AssignItem(BaseModel):
    class_name: str; subject: str = ""; class_teacher: bool = False   # JHS: also make this teacher the class teacher of the class
class NewTeacher(BaseModel):
    name: str; email: str; password: str; phone: str = ""; assignments: list[AssignItem] = []

def build_assignments(s, school_id, teacher_id, items):
    allowed = school_classes(s, school_id)
    whole = {it.class_name for it in items if not it.subject and level_of(it.class_name) != "Junior High School"}
    if len(whole) > 1: raise HTTPException(422, "A KG or primary class teacher is assigned to one class permanently: " + ", ".join(sorted(whole)))
    seen, rows = set(), []
    for it in items:
        if it.class_name not in allowed: raise HTTPException(422, f"{it.class_name} is not offered by this school")
        jhs = level_of(it.class_name) == "Junior High School"
        if jhs:
            if not it.subject: raise HTTPException(422, f"{it.class_name} is JHS: specify the subject")
            sb = s.query(Subject).filter_by(school_id=school_id, name=it.subject).first()
            link = sb and s.query(ClassSubject).filter_by(school_id=school_id, class_name=it.class_name, subject_id=sb.id).first()
            if not link: raise HTTPException(422, f"{it.subject} is not taught in {it.class_name}")
            sid = sb.id
        else:
            if it.subject: raise HTTPException(422, f"{it.class_name} has one class teacher for all subjects; leave subject empty")
            sid = None
        if (it.class_name, sid) in seen: continue
        seen.add((it.class_name, sid))
        q = s.query(TeacherAssignment).filter_by(school_id=school_id, class_name=it.class_name)
        if sid is None: clash = q.filter(TeacherAssignment.user_id != teacher_id).first() or q.filter(TeacherAssignment.subject_id.is_(None), TeacherAssignment.user_id != teacher_id).first()
        else: clash = q.filter_by(subject_id=sid).filter(TeacherAssignment.user_id != teacher_id).first()
        if clash: raise HTTPException(409, f"{it.class_name}{' / ' + it.subject if it.subject else ''} already has a teacher")
        rows.append(TeacherAssignment(school_id=school_id, user_id=teacher_id, class_name=it.class_name, subject_id=sid))
    return rows

@app.post("/teachers")
def add_teacher(b: NewTeacher, u: User = Depends(require("admin")), s: Session = Depends(db)):
    if s.query(User).filter_by(email=b.email).first(): raise HTTPException(409, "Email already registered")
    if len(b.password) < 8: raise HTTPException(422, "Password must be at least 8 characters")
    t = User(school_id=u.school_id, email=b.email, name=b.name, password_hash=hash_pw(b.password), role="teacher"); s.add(t); s.flush()
    rows = build_assignments(s, u.school_id, t.id, b.assignments); designate = check_designations(s, u.school_id, t.id, b.assignments)
    for r in rows: s.add(r)
    for c in designate: s.add(ClassTeacher(school_id=u.school_id, class_name=c, user_id=t.id))
    if b.phone: s.add(Contact(user_id=t.id, phone=b.phone))
    s.commit(); return {"id": t.id, "class_teacher_of": designate}

def describe(s, t):
    names = {x.id: x.name for x in s.query(Subject).filter_by(school_id=t.school_id)}
    return [dict(class_name=a.class_name, subject=names.get(a.subject_id, "All subjects (class teacher)"), class_teacher=class_teacher_id(s, t.school_id, a.class_name) == t.id) for a in s.query(TeacherAssignment).filter_by(user_id=t.id)]

def check_designations(s, school_id, teacher_id, items):
    """JHS classes this teacher is to become class teacher of, after checking nobody else holds them. Raises before anything is saved."""
    wanted = []
    for it in items:
        if not it.class_teacher or level_of(it.class_name) != "Junior High School" or it.class_name in wanted: continue
        cur = s.query(ClassTeacher).filter_by(school_id=school_id, class_name=it.class_name).first()
        if cur and cur.user_id != teacher_id:
            who = s.get(User, cur.user_id); raise HTTPException(409, f"{it.class_name} already has a class teacher ({(who.name or who.email) if who else 'another teacher'}). Change it under Class teachers first.")
        wanted.append(it.class_name)
    if len(wanted) > 1: raise HTTPException(422, "A teacher can be class teacher of one class only: " + ", ".join(wanted))
    if wanted:
        other = s.query(ClassTeacher).filter(ClassTeacher.school_id == school_id, ClassTeacher.user_id == teacher_id, ClassTeacher.class_name != wanted[0]).first()
        if other: raise HTTPException(409, f"This teacher is already the class teacher of {other.class_name}")
    return wanted
@app.get("/teachers")
def list_teachers(u: User = Depends(require("admin")), s: Session = Depends(db)):
    return [dict(id=t.id, name=t.name, email=t.email, assignments=describe(s, t)) for t in s.query(User).filter_by(school_id=u.school_id, role="teacher")]

class Assign(BaseModel):
    assignments: list[AssignItem]
@app.put("/teachers/{teacher_id}/assignments")
def set_assignments(teacher_id: int, b: Assign, u: User = Depends(require("admin")), s: Session = Depends(db)):
    t = s.get(User, teacher_id)
    if not t or t.school_id != u.school_id or t.role != "teacher": raise HTTPException(404, "Teacher not found")
    rows = build_assignments(s, u.school_id, teacher_id, b.assignments); designate = check_designations(s, u.school_id, teacher_id, b.assignments)
    s.query(TeacherAssignment).filter_by(user_id=teacher_id).delete()
    for r in rows: s.add(r)
    for c in designate:
        if not s.query(ClassTeacher).filter_by(school_id=u.school_id, class_name=c).first(): s.add(ClassTeacher(school_id=u.school_id, class_name=c, user_id=teacher_id))
    keep = {r.class_name for r in rows}
    for ct in s.query(ClassTeacher).filter_by(school_id=u.school_id, user_id=teacher_id):
        if ct.class_name not in keep: s.delete(ct)
    s.commit(); return {"ok": True}

@app.get("/classes/{class_name}/teachers")
def class_teachers(class_name: str, u: User = Depends(current_user), s: Session = Depends(db)):
    names = {x.id: x.name for x in s.query(Subject).filter_by(school_id=u.school_id)}
    return [dict(teacher=s.get(User, a.user_id).name, subject=names.get(a.subject_id, "All subjects")) for a in s.query(TeacherAssignment).filter_by(school_id=u.school_id, class_name=class_name)]


# ---------- Passwords ----------
import secrets
def valid_pw(p):
    if len(p) < 8: raise HTTPException(422, "Password must be at least 8 characters")
class ChangePw(BaseModel):
    current_password: str; new_password: str
@app.get("/me")
def me(u: User = Depends(load_user), s: Session = Depends(db)):
    sc = s.get(School, u.school_id) if u.school_id else None
    return dict(id=u.id, name=u.name or "", email=u.email, role="admin" if u.role == "headteacher" else u.role, school_id=u.school_id, school_type=(sc.school_type if sc else "") or "")

@app.post("/me/password")
def change_password(b: ChangePw, u: User = Depends(load_user), s: Session = Depends(db)):
    if not check_pw(b.current_password, u.password_hash): raise HTTPException(401, "Current password is wrong")
    valid_pw(b.new_password)
    if b.new_password == b.current_password: raise HTTPException(422, "Choose a different password")
    u.password_hash = hash_pw(b.new_password); u.must_change = False; s.commit()
    return {"ok": True, "access_token": make_token(u)}      # old sessions end; this is the new one

@app.post("/users/{user_id}/reset-password")
def admin_reset(user_id: int, u: User = Depends(require("admin")), s: Session = Depends(db)):
    t = s.get(User, user_id)
    if not t or t.school_id != u.school_id or t.id == u.id: raise HTTPException(404, "User not found")
    temp = secrets.token_urlsafe(9); t.password_hash = hash_pw(temp); t.must_change = True; s.commit()
    return {"temporary_password": temp, "note": "Share privately. The user must change it at next login."}

class Forgot(BaseModel):
    email: str
@app.post("/forgot-password")
def forgot(b: Forgot, request: Request, s: Session = Depends(db)):
    k = f"ip:{client_ip(request)}"
    if reset_limiter.blocked(k): raise HTTPException(429, "Too many requests. Try again later")
    reset_limiter.fail(k)
    u = s.query(User).filter_by(email=b.email).first()
    if u:
        tok = jwt.encode({"sub": str(u.id), "pw": u.password_hash[-12:], "typ": "reset", "exp": dt.datetime.utcnow() + dt.timedelta(minutes=30)}, SECRET, algorithm="HS256")
        send_email(u.email, "Password reset", f"Use this code within 30 minutes to reset your password:\n\n{tok}")
    return {"message": "If the email exists, a reset code has been sent."}

class ResetPw(BaseModel):
    token: str; new_password: str
@app.post("/reset-password")
def reset_pw(b: ResetPw, request: Request, s: Session = Depends(db)):
    k = f"rp:{client_ip(request)}"
    if reset_limiter.blocked(k): raise HTTPException(429, "Too many attempts. Try again later")
    try: p = jwt.decode(b.token, SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        reset_limiter.fail(k); raise HTTPException(400, "Invalid or expired code")
    u = s.get(User, int(p["sub"])) if p.get("typ") == "reset" else None
    if not u or u.password_hash[-12:] != p.get("pw"):
        reset_limiter.fail(k); raise HTTPException(400, "Invalid or expired code")
    valid_pw(b.new_password); u.password_hash = hash_pw(b.new_password); u.must_change = False; s.commit(); return {"ok": True}


# ---------- Bulk upload (CSV) ----------
async def read_csv(f: UploadFile):
    raw = await f.read()
    if len(raw) > 2_000_000: raise HTTPException(413, "File too large (max 2 MB)")
    try: return raw.decode("utf-8")
    except UnicodeDecodeError: raise HTTPException(422, "File must be UTF-8 CSV")

@app.get("/templates/students.csv")
def students_template():
    return Response("admission_no,name,class_name,admission_year,date_of_birth,sex,health_condition,home_town,guardian_name,guardian_contact\nGH001,Ama Mensah,Basic 4,2021,2015-03-27,F,None,Kumasi,Kofi Mensah,0240000000\n", media_type="text/csv")
@app.get("/templates/teachers.csv")
def teachers_template():
    return Response("name,email,phone,password,assignments\nKofi Boateng,kofi@example.com,0240000000,,Basic 4\nAkua Owusu,akua@example.com,,,Basic 7:Mathematics;Basic 8:Mathematics*\n", media_type="text/csv")

@app.post("/students/bulk")
async def bulk_students(file: UploadFile = File(...), u: User = Depends(require("admin")), s: Session = Depends(db)):
    allowed = school_classes(s, u.school_id)
    existing = [x.admission_no for x in s.query(Student).filter_by(school_id=u.school_id)]
    rows, errors = parse_students(await read_csv(file), allowed, existing)
    if errors: return Response(content=__import__("json").dumps({"imported": 0, "errors": errors}), status_code=422, media_type="application/json")
    for r in rows: s.add(Student(school_id=u.school_id, **r))
    s.commit(); return {"imported": len(rows), "errors": []}

@app.post("/teachers/bulk")
async def bulk_teachers(file: UploadFile = File(...), u: User = Depends(require("admin")), s: Session = Depends(db)):
    existing = [x.email for x in s.query(User)]
    rows, errors = parse_teachers(await read_csv(file), existing)
    created = []
    try:
        for r in rows:
            temp = r.get("password") or secrets.token_urlsafe(9)
            t = User(school_id=u.school_id, email=r["email"], name=r["name"], password_hash=hash_pw(temp), role="teacher", must_change=True); s.add(t); s.flush()
            items = [AssignItem(**i) for i in r["items"]]
            for a in build_assignments(s, u.school_id, t.id, items): s.add(a); s.flush()
            for c in check_designations(s, u.school_id, t.id, items): s.add(ClassTeacher(school_id=u.school_id, class_name=c, user_id=t.id)); s.flush()
            if r.get("phone"): s.add(Contact(user_id=t.id, phone=r["phone"]))
            created.append({"email": r["email"], "temporary_password": temp})
    except HTTPException as e:
        s.rollback(); errors.append({"row": len(created) + 2, "error": e.detail})
    if errors:
        return Response(content=__import__("json").dumps({"imported": 0, "errors": errors}), status_code=422, media_type="application/json")
    s.commit(); return {"imported": len(created), "accounts": created, "note": "Share temporary passwords privately; users must change them at first login."}


# ---------- Terms (3 per academic year) ----------
def default_year(day: str = ""):
    d0 = date.fromisoformat(day) if day else date.today()
    start = d0.year if d0.month >= 9 else d0.year - 1
    return f"{start}/{start + 1}"

def check_term(term):
    if term not in (1, 2, 3): raise HTTPException(422, "term must be 1, 2 or 3")

# SBA (school based assessment) = class exercises, tests and projects. Final score = SBA share + end-of-term exam share.
# Default 30/70 (NaCCA internal assessment / end-of-term exam; WAEC CA / external exam for the BECE). Schools can change it per level.
KINDS = ("group_work", "class_test", "project", "exam")
SBA_KINDS = ("group_work", "class_test", "project")
# NaCCA National Pre-Tertiary Learning Assessment Framework: four class assessment tasks (CAT) each term.
CAT_MODES = [("group_work", "Group work", "end of week 4"), ("class_test", "Class test", "end of week 8"),
             ("group_work", "Group work", "end of week 11 or 12"), ("project", "Project", "over an extended period")]
def cat_plan(term):
    base = (term - 1) * 4
    return [dict(cat=base + n + 1, name=f"CAT {base + n + 1}", kind=k, label=l, timing=t) for n, (k, l, t) in enumerate(CAT_MODES)]
LEVEL_KEYS = ("all", "kg", "primary", "jhs")

def level_key(class_name):
    lv = level_of(class_name)
    return "jhs" if lv == "Junior High School" else "kg" if lv == "Kindergarten" else "primary"

def term_df(s, school_id, year, term, student_id=None):
    """One row per student and subject: final score (SBA share + exam share) as a percentage, plus the class and exam parts."""
    q = s.query(Result, Student, Subject, Exam).join(Student, Student.id == Result.student_id).join(Subject, Subject.id == Result.subject_id).join(Exam, Exam.id == Result.exam_id).filter(Exam.school_id == school_id, Exam.academic_year == year, Exam.term == term)
    rows = q.all()
    if not rows: raise HTTPException(404, "No results for that term")
    df = pd.DataFrame([dict(sid=st.id, student=st.name, class_name=st.class_name, subject=sb.name, kind=ex.kind or "exam",
                            m=0 if r.is_absent else r.marks, x=r.max_marks, passp=r.pass_marks / r.max_marks * 100, absent=bool(r.is_absent)) for r, st, sb, ex in rows])
    keys = ["sid", "student", "class_name", "subject"]
    comp = df.groupby(keys + ["kind"], as_index=False).agg(msum=("m", "sum"), xsum=("x", "sum"), passp=("passp", "mean"), absent=("absent", "max"))
    stored = {}
    for x in s.query(AssessmentWeight).filter_by(school_id=school_id): stored.setdefault(x.level or "all", {})[x.kind] = x.weight
    return combine_term(comp, stored, level_key)

class Weight(BaseModel):
    kind: str; weight: float
class WeightSet(BaseModel):
    level: str = "all"; weights: list[Weight]
@app.put("/assessment-weights")
def set_weights(b: WeightSet, u: User = Depends(require("admin")), s: Session = Depends(db)):
    if b.level not in LEVEL_KEYS: raise HTTPException(422, "level must be all, kg, primary or jhs")
    kinds = [i.kind for i in b.weights]
    if len(set(kinds)) != len(kinds) or not set(kinds) <= set(KINDS) or "exam" not in kinds: raise HTTPException(422, "Give a weight for exam and for each SBA part you use: exercise, test, project")
    if any(i.weight < 0 for i in b.weights) or abs(sum(i.weight for i in b.weights) - 100) > 0.01: raise HTTPException(422, "Weights must be zero or more and add up to 100")
    s.query(AssessmentWeight).filter_by(school_id=u.school_id, level=b.level).delete()
    for i in b.weights: s.add(AssessmentWeight(school_id=u.school_id, level=b.level, kind=i.kind, weight=i.weight))
    s.commit(); return {"ok": True}
@app.get("/assessment-weights")
def get_weights(u: User = Depends(current_user), s: Session = Depends(db)):
    out = {}
    for x in s.query(AssessmentWeight).filter_by(school_id=u.school_id): out.setdefault(x.level or "all", {})[x.kind] = x.weight
    return out or "default: SBA 30%, end-of-term exam 70%"

class Mode(BaseModel):
    jhs_mode: str
@app.put("/grading-mode")
def set_mode(b: Mode, u: User = Depends(require("admin")), s: Session = Depends(db)):
    if b.jhs_mode not in ("stanine", "bands"): raise HTTPException(422, "jhs_mode must be stanine or bands")
    s.get(School, u.school_id).jhs_mode = b.jhs_mode; s.commit(); return {"ok": True}

def jhs_stanine(s, school_id, year, term, class_name):
    """Stanine per subject across the class, plus each student's aggregate."""
    g = term_df(s, school_id, year, term); g = g[g.class_name == class_name].copy()
    if g.empty: raise HTTPException(404, "No results for that class and term")
    g["stanine"] = float("nan")
    for sub, idx in g.groupby("subject").groups.items():
        present = g.loc[idx][~g.loc[idx, "absent_exam"]]          # students absent from the exam are left out of the comparison
        g.loc[present.index, "stanine"] = stanine_grades(present["marks"])
    aggs = {sid: bece_aggregate(dict(zip(x.subject, x.stanine))) for sid, x in g.groupby("sid")}
    return g, aggs

@app.get("/terms/stanine")
def term_stanine(year: str, term: int, class_name: str, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    check_term(term)
    if level_of(class_name) != "Junior High School": raise HTTPException(422, "Stanine grading applies to JHS classes (Basic 7-9)")
    g, aggs = jhs_stanine(s, u.school_id, year, term, class_name)
    out = [dict(student=x.student.iloc[0], aggregate=aggs[sid], grades={r.subject: (None if pd.isna(r.stanine) else int(r.stanine)) for r in x.itertuples()}) for sid, x in g.groupby("sid")]
    return dict(class_size=len(out), note="Grades are relative to this class; students absent from the exam are not graded in that subject. Small classes give less reliable stanines.",
                students=sorted(out, key=lambda r: (r["aggregate"] is None, r["aggregate"] or 0)))

@app.get("/terms/ranking")
def term_ranking(year: str, term: int, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    check_term(term)
    return rank_students(term_df(s, u.school_id, year, term), school_bounds(s, u.school_id)).reset_index().to_dict("records")

@app.get("/terms/subjects")
def term_subjects(year: str, term: int, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    check_term(term)
    return subject_stats(term_df(s, u.school_id, year, term)).reset_index().to_dict("records")

@app.get("/students/{student_id}/term-trend")
def student_trend(student_id: int, year: str, u: User = Depends(current_user), s: Session = Depends(db)):
    if student_id not in [x.id for x in allowed_students(u, s)]: raise HTTPException(403, "Not allowed")
    out = []
    for t in (1, 2, 3):
        try: g = term_df(s, u.school_id, year, t)
        except HTTPException: out.append(dict(term=t, percentage=None)); continue
        mine = g[g.sid == student_id]
        out.append(dict(term=t, percentage=round(mine.marks.sum() / mine.max_marks.sum() * 100, 2) if len(mine) else None))
    return out

def kg_ctx(s, u, st, sc, year, term):
    subs = [(c.subject_id, s.get(Subject, c.subject_id).name) for c in s.query(ClassSubject).filter_by(school_id=u.school_id, class_name=st.class_name)]
    got = {x.subject_id: x for x in s.query(KGRating).filter_by(student_id=st.id, academic_year=year, term=term)}
    if not got: raise HTTPException(404, "No ratings recorded for this child in that term")
    rows = [dict(subject=n, level=got[i].level if i in got else "", label=KG_LEVELS.get(got[i].level, "Not yet rated") if i in got else "Not yet rated", note=got[i].note if i in got else "") for i, n in subs]
    kpct, katt = term_attendance(s, st.id, u.school_id, year, term)
    rm = s.query(Remark).filter_by(student_id=st.id, academic_year=year, term=term).first()
    td = s.query(TermDate).filter_by(school_id=u.school_id, academic_year=year, term=term).first()
    ctx = dict(school=dict(name=sc.name, address=sc.address, head_name=sc.head_name, logo=sc.logo, brand_color=sc.brand_color), student=dict(name=st.name, admission_no=st.admission_no, class_name=st.class_name, photo=st.photo, sex=st.sex, age=age_text(st.date_of_birth)),
               label=f"Term {term}, {year}", kg=True, kg_rows=rows, rows=[], attendance=kpct, attendance_days=katt,
               remarks=dict(teacher=rm.teacher_remark if rm else "", head=rm.head_remark if rm else ""), closing=td.closing if td else "", reopening=td.reopening if td else "")
    return ctx

ORDER = ["KG 1", "KG 2"] + [f"Basic {n}" for n in range(1, 10)]

def cls_key(c):
    b = base_class(c)
    return (ORDER.index(b) if b in ORDER else 99, c)

def promotion_text(sc, class_name, average, override=""):
    if override: return override
    allowed = classes_for(sc.school_type or "basic_full"); class_name_full = class_name; class_name = base_class(class_name) or class_name
    nxt = ORDER[ORDER.index(class_name) + 1] if class_name in ORDER and ORDER.index(class_name) + 1 < len(ORDER) else None
    if average < (sc.promotion_mark if sc.promotion_mark is not None else 40.0): return f"Repeat {class_name_full}"
    if class_name == "Basic 9": return "Completed JHS (BECE candidate)"
    if class_name == "Basic 6" and nxt not in allowed: return "Completed Primary (proceed to JHS)"
    if nxt and nxt in allowed: return f"Promoted to {nxt}"
    return f"Promoted to {nxt} (at another school)" if nxt else "Promoted"

def term_card_ctx(student_id: int, year: str, term: int, u: User, s: Session):
    check_term(term)
    if student_id not in [x.id for x in allowed_students(u, s)]: raise HTTPException(403, "Not allowed")
    st = s.get(Student, student_id); sc = s.get(School, u.school_id); bd = school_bounds(s, u.school_id)
    if level_of(st.class_name) == "Kindergarten": return kg_ctx(s, u, st, sc, year, term)
    g = term_df(s, u.school_id, year, term); mine = g[g.sid == student_id]
    if mine.empty: raise HTTPException(404, "No results for this student in that term")
    kg = False
    classg = g[g.class_name == st.class_name]
    stats = classg.groupby("subject").marks.agg(["mean", "max"])
    nn = lambda v: None if pd.isna(v) else float(v)
    rows = [dict(subject=r.subject, marks=r.marks, max_marks=r.max_marks, pass_marks=r.pass_marks, sba=nn(r.sba_score), exam=nn(r.exam_score),
                 sba_max=r.sba_max, exam_max=r.exam_max, class_avg=float(stats.loc[r.subject, "mean"]), class_max=float(stats.loc[r.subject, "max"])) for r in mine.itertuples()]
    agg = note = None
    if level_of(st.class_name) == "Junior High School" and (sc.jhs_mode or "stanine") == "stanine":
        sg, aggs = jhs_stanine(s, u.school_id, year, term, st.class_name)
        stn = {r.subject: ("ABS" if pd.isna(r.stanine) else int(r.stanine)) for r in sg[sg.sid == student_id].itertuples()}
        for r in rows: r["grade"] = str(stn.get(r["subject"], "")) or "-"
        agg = aggs.get(student_id); note = f"Stanine grades compare this student with {sg.sid.nunique()} students in {st.class_name}."
    rk = rank_students(classg.assign(student=classg.sid.astype(str)), bd)
    rank = int(rk.loc[str(student_id), "rank"]) if str(student_id) in rk.index else None
    pct, att_days = term_attendance(s, student_id, u.school_id, year, term)
    rm = s.query(Remark).filter_by(student_id=student_id, academic_year=year, term=term).first()
    td = s.query(TermDate).filter_by(school_id=u.school_id, academic_year=year, term=term).first()
    annual = None
    if term == 3 and not kg:
        per = {}
        for t in (1, 2, 3):
            try: gt = term_df(s, u.school_id, year, t)
            except HTTPException: continue
            per[t] = {r.subject: r.marks for r in gt[gt.sid == student_id].itertuples()}
        subs = sorted({x for v in per.values() for x in v}); arows = []
        for sub in subs:
            vals = [per[t][sub] for t in per if sub in per[t]]
            arows.append(dict(subject=sub, t1=per.get(1, {}).get(sub), t2=per.get(2, {}).get(sub), t3=per.get(3, {}).get(sub), avg=sum(vals) / len(vals)))
        if arows:
            av = sum(x["avg"] for x in arows) / len(arows)
            annual = dict(rows=arows, average=av, decision=promotion_text(sc, st.class_name, av, rm.promotion if rm else ""),
                          note=f"Based on {len(per)} term(s). Pass mark for promotion: {sc.promotion_mark if sc.promotion_mark is not None else 40:g}%.")
    ctx = dict(school=dict(name=sc.name, address=sc.address, head_name=sc.head_name, logo=sc.logo, brand_color=sc.brand_color),
               student=dict(name=st.name, admission_no=st.admission_no, class_name=st.class_name, photo=st.photo, sex=st.sex, age=age_text(st.date_of_birth)),
               label=f"Term {term}, {year}", rows=rows, legend=bd is None and not any(r.get("grade") for r in rows), rank=rank, class_size=int(classg.sid.nunique()), attendance=pct, attendance_days=att_days,
               aggregate=agg, aggregate_note=note, bounds=bd,
               remarks=dict(teacher=rm.teacher_remark if rm else "", head=rm.head_remark if rm else ""),
               closing=td.closing if td else "", reopening=td.reopening if td else "", annual=annual)
    return ctx

@app.get("/terms/report-card/{student_id}")
def term_report_card(student_id: int, year: str, term: int, u: User = Depends(current_user), s: Session = Depends(db)):
    return Response(term_report_card_pdf(term_card_ctx(student_id, year, term, u, s)), media_type="application/pdf")

@app.get("/terms/report-data/{student_id}")
def term_report_data(student_id: int, year: str, term: int, u: User = Depends(current_user), s: Session = Depends(db)):
    """The same figures as the report card, for the on-screen bar graph."""
    c = term_card_ctx(student_id, year, term, u, s); bd = c.get("bounds") or DEFAULT_BOUNDS
    if c.get("kg"): return dict(kg=True, label=c["label"], student=c["student"]["name"], class_name=c["student"]["class_name"], subjects=[dict(subject=r["subject"], level=r["level"], label=r["label"], note=r["note"]) for r in c["kg_rows"]])
    subs = [dict(subject=r["subject"], score=round(r["marks"], 1), class_avg=round(r["class_avg"], 1), class_max=round(r["class_max"], 1),
                 difference=round(r["marks"] - r["class_avg"], 1), grade=r.get("grade") or grade_for(r["marks"] / r["max_marks"] * 100, bd), result="Pass" if r["marks"] >= r["pass_marks"] else "Fail") for r in c["rows"]]
    return dict(kg=False, label=c["label"], student=c["student"]["name"], class_name=c["student"]["class_name"], rank=c.get("rank"), class_size=c.get("class_size"),
                attendance=c.get("attendance"), aggregate=c.get("aggregate"), subjects=subs, comparison=class_comparison(c["rows"]), comparison_text=comparison_text(c["rows"]), annual=c.get("annual") and dict(average=c["annual"]["average"], decision=c["annual"]["decision"]))



# ---------- Optional subject enrolment ----------
class OptIn(BaseModel):
    subjects: list[str]
@app.put("/students/{student_id}/optional-subjects")
def set_optional(student_id: int, b: OptIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    st = s.get(Student, student_id)
    if not st or st.school_id != u.school_id: raise HTTPException(404, "Student not found")
    ids = []
    for name in b.subjects:
        sb = s.query(Subject).filter_by(school_id=u.school_id, name=name).first()
        link = sb and s.query(ClassSubject).filter_by(school_id=u.school_id, class_name=st.class_name, subject_id=sb.id, optional=True).first()
        if not link: raise HTTPException(422, f"{name} is not an optional subject in {st.class_name}")
        ids.append(sb.id)
    s.query(StudentSubject).filter_by(student_id=student_id).delete()
    for i in set(ids): s.add(StudentSubject(student_id=student_id, subject_id=i))
    s.commit(); return {"ok": True, "subjects": b.subjects}
@app.get("/students/{student_id}/optional-subjects")
def get_optional(student_id: int, u: User = Depends(current_user), s: Session = Depends(db)):
    if student_id not in [x.id for x in allowed_students(u, s)]: raise HTTPException(403, "Not allowed")
    return [s.get(Subject, x.subject_id).name for x in s.query(StudentSubject).filter_by(student_id=student_id)]


# ---------- Education hierarchy: school < circuit (SISO) < district ----------
DISTRICT_ROLES = ("district_director", "district_officer")
REGION_ROLES = ("regional_director", "regional_officer")
NATIONAL_ROLES = ("national_director", "national_officer")
OVERSIGHT_ROLES = ("headteacher", "admin", "siso") + DISTRICT_ROLES + REGION_ROLES + NATIONAL_ROLES + ("super_admin",)
ALL_SEEING = NATIONAL_ROLES + ("super_admin",)

def district_access(s, u, district_id):
    d0 = s.get(District, district_id)
    if not d0: raise HTTPException(404, "District not found")
    ok = (u.role in ALL_SEEING or (u.role == "district_director" and u.district_id == district_id)
          or (u.role == "regional_director" and u.region_id and d0.region_id == u.region_id))
    if not ok: raise HTTPException(403, "Not your district")
    return d0

@app.get("/geo")
def geo(s: Session = Depends(db)):
    rn = {r.id: r.name for r in s.query(Region)}
    return [dict(id=d0.id, name=d0.name, region=rn.get(d0.region_id, d0.region), circuits=[dict(id=c.id, name=c.name) for c in s.query(Circuit).filter_by(district_id=d0.id)]) for d0 in s.query(District)]

class NewDistrict(BaseModel):
    name: str; region: str = ""; region_id: int = 0
@app.post("/districts")
def add_district(b: NewDistrict, u: User = Depends(require("super_admin", "national_director")), s: Session = Depends(db)):
    if b.region_id and not s.get(Region, b.region_id): raise HTTPException(422, "Unknown region")
    x = District(name=b.name, region=b.region, region_id=b.region_id or None); s.add(x); s.commit(); return {"id": x.id}

class NewCircuit(BaseModel):
    name: str
@app.post("/districts/{district_id}/circuits")
def add_circuit(district_id: int, b: NewCircuit, u: User = Depends(require("super_admin", "national_director", "district_director", "regional_director")), s: Session = Depends(db)):
    district_access(s, u, district_id)
    if s.query(Circuit).filter_by(district_id=district_id, name=b.name).first(): raise HTTPException(409, "Circuit already exists")
    c = Circuit(district_id=district_id, name=b.name); s.add(c); s.commit(); return {"id": c.id}

class NewStaff(BaseModel):
    name: str; email: str; password: str; role: str; circuit_id: int = 0
@app.post("/districts/{district_id}/staff")
def add_staff(district_id: int, b: NewStaff, u: User = Depends(require("super_admin", "national_director", "district_director", "regional_director")), s: Session = Depends(db)):
    district_access(s, u, district_id)
    if b.role not in ("district_director", "district_officer", "siso"): raise HTTPException(422, "role must be district_director, district_officer or siso")
    if u.role == "district_director" and b.role == "district_director": raise HTTPException(403, "Directors can add officers and SISOs only")
    if b.role == "siso":
        c = s.get(Circuit, b.circuit_id)
        if not c or c.district_id != district_id: raise HTTPException(422, "A SISO needs a circuit in this district")
    valid_pw(b.password)
    if s.query(User).filter_by(email=b.email).first(): raise HTTPException(409, "Email already registered")
    x = User(email=b.email, name=b.name, password_hash=hash_pw(b.password), role=b.role, district_id=district_id, circuit_id=b.circuit_id or None, must_change=True)
    s.add(x); s.commit(); return {"id": x.id, "note": "User must change the password at first login."}

def district_of_school(s, sc):
    c = s.get(Circuit, sc.circuit_id) if sc.circuit_id else None
    return c.district_id if c else None

def scope_schools(s, u):
    if u.role in ("headteacher", "admin"): return [x for x in s.query(School).filter_by(id=u.school_id)]
    if u.role == "siso": return s.query(School).filter_by(circuit_id=u.circuit_id).all()
    if u.role in REGION_ROLES:
        dids = [x.id for x in s.query(District).filter_by(region_id=u.region_id)]
        cids = [c.id for c in s.query(Circuit).filter(Circuit.district_id.in_(dids or [0]))]
        return s.query(School).filter(School.circuit_id.in_(cids)).all() if cids else []
    if u.role in DISTRICT_ROLES:
        cids = [c.id for c in s.query(Circuit).filter_by(district_id=u.district_id)]
        return s.query(School).filter(School.circuit_id.in_(cids)).all() if cids else []
    if u.role in ALL_SEEING: return s.query(School).all()
    raise HTTPException(403, "Forbidden")

def clean(n): return " ".join((n or "").split())

def place(s, region, district, circuit):
    """Find or create region > district > circuit from names typed by the user (case-insensitive)."""
    region, district, circuit = clean(region), clean(district), clean(circuit)
    if not district or not circuit: raise HTTPException(422, "Enter both your district and your circuit")
    reg = None
    if region:
        reg = s.query(Region).filter(func.lower(Region.name) == region.lower()).first()
        if not reg: reg = Region(name=region); s.add(reg); s.flush()
    cands = s.query(District).filter(func.lower(District.name) == district.lower()).all()
    d0 = None
    if reg:
        d0 = next((x for x in cands if x.region_id == reg.id), None) or next((x for x in cands if x.region_id is None), None)
        if d0 and not d0.region_id: d0.region_id = reg.id
    elif len(cands) == 1: d0 = cands[0]
    elif len(cands) > 1: raise HTTPException(422, "Several districts share that name. Enter your region too")
    if not d0:
        d0 = District(name=district, region=region, region_id=reg.id if reg else None); s.add(d0); s.flush()
    c = s.query(Circuit).filter(Circuit.district_id == d0.id, func.lower(Circuit.name) == circuit.lower()).first()
    if not c: c = Circuit(district_id=d0.id, name=circuit); s.add(c); s.flush()
    return c

def check_signup(request):
    k = f"signup:{client_ip(request)}"
    if signup_limiter.blocked(k): raise HTTPException(429, "Too many sign-ups from this address. Try again later")
    signup_limiter.fail(k)

class CircuitReq(BaseModel):
    region: str = ""; district: str; circuit: str
@app.put("/school/circuit")
def set_circuit(b: CircuitReq, u: User = Depends(require("admin")), s: Session = Depends(db)):
    c = place(s, b.region, b.district, b.circuit)
    sc = s.get(School, u.school_id); sc.circuit_id = sc.requested_circuit_id = c.id; s.commit()
    return {"circuit_id": c.id, "note": "Your school now appears under this circuit's SISO, district and region."}

class SisoSignup(BaseModel):
    name: str; email: str; password: str; region: str = ""; district: str; circuit: str
@app.post("/register-siso")
def register_siso(b: SisoSignup, request: Request, s: Session = Depends(db)):
    check_signup(request); valid_pw(b.password)
    if s.query(User).filter_by(email=b.email).first(): raise HTTPException(409, "Email already registered")
    c = place(s, b.region, b.district, b.circuit)
    u = User(email=b.email, name=b.name, password_hash=hash_pw(b.password), role="siso", circuit_id=c.id, district_id=c.district_id); s.add(u); s.commit()
    n = s.query(School).filter_by(circuit_id=c.id).count()
    return {"id": u.id, "circuit_id": c.id, "schools_in_circuit": n}

class ActiveFlag(BaseModel):
    active: bool
@app.put("/users/{user_id}/active")
def set_active(user_id: int, b: ActiveFlag, u: User = Depends(require("district_director", "regional_director", "national_director", "super_admin")), s: Session = Depends(db)):
    t = s.get(User, user_id); c = s.get(Circuit, t.circuit_id) if t and t.circuit_id else None
    if not t or t.role != "siso" or not c or not can_manage_circuit(s, u, c): raise HTTPException(404, "SISO not found in your area")
    t.active = b.active; s.commit(); return {"ok": True}

def can_manage_circuit(s, u, c):
    if u.role in ALL_SEEING: return True
    d0 = s.get(District, c.district_id)
    if u.role in DISTRICT_ROLES: return c.district_id == u.district_id
    if u.role in REGION_ROLES: return bool(u.region_id) and d0 is not None and d0.region_id == u.region_id
    return False
APPROVERS = DISTRICT_ROLES + REGION_ROLES + ("super_admin", "national_director", "national_officer")

class Move(BaseModel):
    circuit_id: int
@app.put("/district/schools/{school_id}/circuit")
def move_school(school_id: int, b: Move, u: User = Depends(require("district_director", "regional_director", "national_director", "super_admin")), s: Session = Depends(db)):
    sc, c = s.get(School, school_id), s.get(Circuit, b.circuit_id)
    if not sc or not c or not can_manage_circuit(s, u, c): raise HTTPException(404, "Not found in your area")
    if sc.circuit_id:
        cur = s.get(Circuit, sc.circuit_id)
        if cur and not can_manage_circuit(s, u, cur): raise HTTPException(403, "School belongs to another area")
    sc.circuit_id = sc.requested_circuit_id = c.id; s.commit(); return {"ok": True}

def school_metrics(s, sc, year, term):
    ids = [x.id for x in s.query(Student).filter_by(school_id=sc.id)]
    out = dict(school_id=sc.id, school=sc.name, circuit_id=sc.circuit_id, students=len(ids),
               teachers=s.query(User).filter_by(school_id=sc.id, role="teacher").count(), average=None, pass_rate=None, attendance=None)
    try:
        g = term_df(s, sc.id, year, term)
        out["average"] = round(float(g.marks.sum() / g.max_marks.sum() * 100), 2)
        out["pass_rate"] = round(float((g.marks >= g.pass_marks).mean() * 100), 1)
    except HTTPException: pass
    st = [a.status for a in s.query(Attendance).filter(Attendance.student_id.in_(ids or [0]))]
    if st: out["attendance"] = round(sum(x in ("P", "L") for x in st) / len(st) * 100, 1)
    return out

@app.get("/oversight/summary")
def oversight_summary(year: str, term: int, u: User = Depends(require(*OVERSIGHT_ROLES)), s: Session = Depends(db)):
    check_term(term)
    schools = scope_schools(s, u); rows = [school_metrics(s, sc, year, term) for sc in schools]
    names = {c.id: c.name for c in s.query(Circuit)}
    for r in rows: r["circuit"] = names.get(r["circuit_id"], "")
    regions = []
    if u.role in ALL_SEEING:
        cdist0 = {c.id: c.district_id for c in s.query(Circuit)}; dreg = {x.id: x.region_id for x in s.query(District)}; rnames = {x.id: x.name for x in s.query(Region)}
        for rid in sorted({dreg.get(cdist0[r["circuit_id"]]) for r in rows if r["circuit_id"]} - {None}):
            grp = [r for r in rows if r["circuit_id"] and dreg.get(cdist0[r["circuit_id"]]) == rid]; avgs = [r["average"] for r in grp if r["average"] is not None]
            regions.append(dict(region_id=rid, region=rnames[rid], schools=len(grp), students=sum(r["students"] for r in grp),
                                average=round(sum(avgs) / len(avgs), 2) if avgs else None, note="average of school averages"))
    districts = []
    if u.role in REGION_ROLES or u.role in ALL_SEEING:
        cdist = {c.id: c.district_id for c in s.query(Circuit)}; dnames = {x.id: x.name for x in s.query(District)}
        for did in sorted({cdist[r["circuit_id"]] for r in rows if r["circuit_id"]}):
            grp = [r for r in rows if r["circuit_id"] and cdist[r["circuit_id"]] == did]; avgs = [r["average"] for r in grp if r["average"] is not None]
            districts.append(dict(district_id=did, district=dnames[did], schools=len(grp), students=sum(r["students"] for r in grp),
                                  average=round(sum(avgs) / len(avgs), 2) if avgs else None, note="average of school averages"))
    circuits = []
    if u.role in DISTRICT_ROLES or u.role in REGION_ROLES or u.role in ALL_SEEING:
        for cid in sorted({r["circuit_id"] for r in rows if r["circuit_id"]}):
            grp = [r for r in rows if r["circuit_id"] == cid]; avgs = [r["average"] for r in grp if r["average"] is not None]
            circuits.append(dict(circuit_id=cid, circuit=names[cid], schools=len(grp), students=sum(r["students"] for r in grp),
                                 average=round(sum(avgs) / len(avgs), 2) if avgs else None, note="average of school averages"))
    return dict(scope=u.role, regions=regions, districts=districts, schools=sorted(rows, key=lambda r: (r["average"] is None, -(r["average"] or 0))), circuits=circuits)

@app.get("/oversight/schools/{school_id}/subjects")
def oversight_subjects(school_id: int, year: str, term: int, u: User = Depends(require(*OVERSIGHT_ROLES)), s: Session = Depends(db)):
    check_term(term)
    if school_id not in [x.id for x in scope_schools(s, u)]: raise HTTPException(403, "School is outside your area")
    return subject_stats(term_df(s, school_id, year, term)).reset_index().to_dict("records")


# ---------- Regions ----------
class NewRegion(BaseModel):
    name: str
@app.post("/regions")
def add_region(b: NewRegion, u: User = Depends(require("super_admin", "national_director")), s: Session = Depends(db)):
    if s.query(Region).filter_by(name=b.name).first(): raise HTTPException(409, "Region already exists")
    r = Region(name=b.name); s.add(r); s.commit(); return {"id": r.id}

class RegionStaff(BaseModel):
    name: str; email: str; password: str; role: str
@app.post("/regions/{region_id}/staff")
def add_region_staff(region_id: int, b: RegionStaff, u: User = Depends(require("super_admin", "national_director", "regional_director")), s: Session = Depends(db)):
    if not s.get(Region, region_id): raise HTTPException(404, "Region not found")
    if b.role not in ("regional_director", "regional_officer"): raise HTTPException(422, "role must be regional_director or regional_officer")
    if u.role == "regional_director" and (u.region_id != region_id or b.role == "regional_director"): raise HTTPException(403, "Regional directors can add officers in their own region only")
    valid_pw(b.password)
    if s.query(User).filter_by(email=b.email).first(): raise HTTPException(409, "Email already registered")
    x = User(email=b.email, name=b.name, password_hash=hash_pw(b.password), role=b.role, region_id=region_id, must_change=True); s.add(x); s.commit()
    return {"id": x.id, "note": "User must change the password at first login."}


# ---------- National level ----------
class NatStaff(BaseModel):
    name: str; email: str; password: str; role: str
@app.post("/national/staff")
def add_national_staff(b: NatStaff, u: User = Depends(require("super_admin", "national_director")), s: Session = Depends(db)):
    if b.role not in NATIONAL_ROLES: raise HTTPException(422, "role must be national_director or national_officer")
    if u.role == "national_director" and b.role == "national_director": raise HTTPException(403, "National directors can add officers only")
    valid_pw(b.password)
    if s.query(User).filter_by(email=b.email).first(): raise HTTPException(409, "Email already registered")
    x = User(email=b.email, name=b.name, password_hash=hash_pw(b.password), role=b.role, must_change=True); s.add(x); s.commit()
    return {"id": x.id, "note": "User must change the password at first login."}


# ---------- Report card setup ----------
class Profile(BaseModel):
    head_name: str = ""; address: str = ""; promotion_mark: float = 40.0; cat_max: float = 20.0; brand_color: str = "#1f3a5f"
@app.put("/school/profile")
def set_profile(b: Profile, u: User = Depends(require("admin")), s: Session = Depends(db)):
    if not 0 <= b.promotion_mark <= 100: raise HTTPException(422, "promotion_mark must be between 0 and 100")
    if b.cat_max <= 0: raise HTTPException(422, "cat_max must be above 0")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", b.brand_color): raise HTTPException(422, "brand_color must look like #006b3f")
    sc = s.get(School, u.school_id)
    sc.head_name, sc.address, sc.promotion_mark, sc.cat_max, sc.brand_color = b.head_name.strip(), b.address.strip(), b.promotion_mark, b.cat_max, b.brand_color; s.commit(); return {"ok": True}

async def read_image(f: UploadFile):
    raw = await f.read()
    if len(raw) > 500_000: raise HTTPException(413, "Image too large (max 500 KB)")
    if not (raw.startswith(b"\x89PNG") or raw.startswith(b"\xff\xd8")): raise HTTPException(422, "Upload a PNG or JPEG image")
    return raw
@app.put("/school/crest")
@app.put("/school/logo")
async def set_logo(file: UploadFile = File(...), u: User = Depends(require("admin")), s: Session = Depends(db)):
    s.get(School, u.school_id).logo = await read_image(file); s.commit(); return {"ok": True}
@app.delete("/school/crest")
def remove_crest(u: User = Depends(require("admin")), s: Session = Depends(db)):
    s.get(School, u.school_id).logo = None; s.commit(); return {"ok": True}

@app.put("/students/{student_id}/photo")
async def set_photo(student_id: int, file: UploadFile = File(...), u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    st = s.get(Student, student_id)
    if not st or st.school_id != u.school_id: raise HTTPException(404, "Student not found")
    if u.role == "teacher" and not can_teach(s, u, st.class_name): raise HTTPException(403, f"You are not assigned to {st.class_name}")
    st.photo = await read_image(file); s.commit(); return {"ok": True}

class Dates(BaseModel):
    year: str; term: int; closing: str = ""; reopening: str = ""; start_date: str = ""; weeks: int | None = None
@app.put("/term-dates")
def set_dates(b: Dates, u: User = Depends(require("admin")), s: Session = Depends(db)):
    check_term(b.term)
    x = s.query(TermDate).filter_by(school_id=u.school_id, academic_year=b.year, term=b.term).first()
    if not x: x = TermDate(school_id=u.school_id, academic_year=b.year, term=b.term); s.add(x)
    if b.start_date:
        try: date.fromisoformat(b.start_date)
        except ValueError: raise HTTPException(422, "start_date must look like 2026-09-14")
    if b.weeks is not None:
        if not 1 <= b.weeks <= staffatt.MAX_WEEKS: raise HTTPException(422, f"The term must last 1 to {staffatt.MAX_WEEKS} weeks")
        x.weeks = b.weeks
    x.closing, x.reopening, x.start_date = b.closing, b.reopening, b.start_date; s.commit(); return {"ok": True}

@app.get("/term-dates")
def get_dates(year: str, term: int, u: User = Depends(require("admin")), s: Session = Depends(db)):
    check_term(term)
    x = s.query(TermDate).filter_by(school_id=u.school_id, academic_year=year, term=term).first()
    if not x: return dict(start_date="", weeks=None, end_date=None, closing="", reopening="")
    end = staffatt.term_end(date.fromisoformat(x.start_date), x.weeks) if x.start_date and x.weeks else None
    return dict(start_date=x.start_date, weeks=x.weeks, end_date=str(end) if end else None, closing=x.closing, reopening=x.reopening)

class RemarkIn(BaseModel):
    year: str; term: int; teacher_remark: str = ""; head_remark: str = ""; promotion: str = ""
@app.put("/students/{student_id}/remarks")
def set_remarks(student_id: int, b: RemarkIn, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    check_term(b.term)
    st = s.get(Student, student_id)
    if not st or st.school_id != u.school_id: raise HTTPException(404, "Student not found")
    if u.role == "teacher":
        if not can_teach(s, u, st.class_name): raise HTTPException(403, f"You are not assigned to {st.class_name}")
        if b.head_remark or b.promotion: raise HTTPException(403, "Only the headteacher can write the headteacher's remarks or set promotion")
    if max(len(b.teacher_remark), len(b.head_remark)) > 300: raise HTTPException(422, "Remarks must be 300 characters or fewer")
    x = s.query(Remark).filter_by(student_id=student_id, academic_year=b.year, term=b.term).first()
    if not x: x = Remark(student_id=student_id, academic_year=b.year, term=b.term); s.add(x)
    if b.teacher_remark: x.teacher_remark = b.teacher_remark
    if u.role != "teacher":
        if b.head_remark: x.head_remark = b.head_remark
        if b.promotion: x.promotion = b.promotion
    s.commit(); return {"ok": True}


# ---------- Class score (SBA): NaCCA class assessment tasks ----------
@app.get("/terms/cat-plan")
def get_cat_plan(term: int, u: User = Depends(current_user), s: Session = Depends(db)):
    check_term(term)
    return dict(term=term, default_max=s.get(School, u.school_id).cat_max or 20.0, tasks=cat_plan(term),
                note="IAS (30%) is the result of these four tasks; the end-of-term exam supplies the other 70% (NaCCA National Pre-Tertiary Learning Assessment Framework). The framework does not fix a maximum mark for each task; use the same maximum for all four so they count equally.")

class CatEntry(BaseModel):
    cat: int; max_marks: float
class StudentScores(BaseModel):
    student_id: int; scores: list[float | None]
class ClassMarks(BaseModel):
    year: str; term: int; subject_id: int; assessments: list[CatEntry]; students: list[StudentScores]

@app.post("/terms/class-marks")
def save_class_marks(b: ClassMarks, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    """Record the term's class assessment tasks (CAT) for one subject. scores[i] belongs to assessments[i]."""
    check_term(b.term)
    plan = {t["cat"]: t for t in cat_plan(b.term)}
    if not b.assessments: raise HTTPException(422, "Add at least one class assessment task")
    if len({a.cat for a in b.assessments}) != len(b.assessments): raise HTTPException(422, "Each CAT can appear only once")
    for a in b.assessments:
        if a.cat not in plan: raise HTTPException(422, f"CAT {a.cat} is not part of term {b.term}. This term uses " + ", ".join(t["name"] for t in plan.values()))
        if a.max_marks <= 0: raise HTTPException(422, f"CAT {a.cat}: maximum marks must be above 0")
    if len(b.year.split("/")) != 2: raise HTTPException(422, "year must look like 2026/2027")
    for st in b.students:
        x = s.get(Student, st.student_id)
        if x and x.school_id == u.school_id and level_of(x.class_name) == "Kindergarten": raise HTTPException(422, "KG learners are assessed by observation. Use the KG ratings")
        if len(st.scores) != len(b.assessments): raise HTTPException(422, "Each student needs one score (or blank) per CAT")
        for sc_, a_ in zip(st.scores, b.assessments):
            if sc_ is not None and not 0 <= sc_ <= a_.max_marks: raise HTTPException(422, f"CAT {a_.cat}: mark {sc_:g} is outside 0 to {a_.max_marks:g}")
    saved = 0
    for idx, a in enumerate(b.assessments):
        t = plan[a.cat]
        ex = s.query(Exam).filter_by(school_id=u.school_id, academic_year=b.year, term=b.term, name=t["name"], kind=t["kind"]).first()
        if not ex: ex = Exam(school_id=u.school_id, name=t["name"], term=b.term, academic_year=b.year, kind=t["kind"]); s.add(ex); s.flush()
        items = [Mark(student_id=st.student_id, subject_id=b.subject_id, marks=st.scores[idx], max_marks=a.max_marks, pass_marks=round(a.max_marks * 0.4, 2))
                 for st in b.students if st.scores[idx] is not None]
        if items: enter_marks(ex.id, items, u, s); saved += len(items)
    s.commit(); return {"saved": saved, "tasks": len(b.assessments)}

@app.get("/terms/class-marks")
def load_class_marks(year: str, term: int, class_name: str, subject_id: int, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    check_term(term)
    if level_of(class_name) == "Kindergarten": raise HTTPException(422, "KG learners are assessed by observation. Use the KG ratings")
    if u.role == "teacher" and not can_teach(s, u, class_name, subject_id): raise HTTPException(403, "You are not assigned to this class and subject")
    studs = s.query(Student).filter_by(school_id=u.school_id, class_name=class_name).order_by(Student.name).all()
    plan = cat_plan(term); default = s.get(School, u.school_id).cat_max or 20.0
    exams = {e.name: e for e in s.query(Exam).filter_by(school_id=u.school_id, academic_year=year, term=term)}
    res = {(r.exam_id, r.student_id): r for r in s.query(Result).filter(Result.subject_id == subject_id, Result.student_id.in_([x.id for x in studs] or [0]))}
    tasks = []
    for t in plan:
        e = exams.get(t["name"]); got = [res[(e.id, x.id)] for x in studs if e and (e.id, x.id) in res]
        tasks.append(dict(t, max_marks=got[0].max_marks if got else default))
    return dict(tasks=tasks, students=[dict(student_id=x.id, name=x.name, admission_no=x.admission_no,
                scores=[(res[(exams[t["name"]].id, x.id)].marks if t["name"] in exams and (exams[t["name"]].id, x.id) in res else None) for t in plan]) for x in studs])

@app.get("/terms/cat-reminders")
def cat_reminders(year: str, term: int, today: str = "", u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    """Which class assessment tasks are due or late, and which class-subjects still have no marks for them."""
    check_term(term)
    try: now = date.fromisoformat(today) if today else date.today()
    except ValueError: raise HTTPException(422, "today must look like 2026-10-15")
    td = s.query(TermDate).filter_by(school_id=u.school_id, academic_year=year, term=term).first()
    start = date.fromisoformat(td.start_date) if td and td.start_date else None
    cs = [(c.class_name, c.subject_id) for c in s.query(ClassSubject).filter_by(school_id=u.school_id) if level_of(c.class_name) != "Kindergarten"]
    if u.role == "teacher":
        mine = list(s.query(TeacherAssignment).filter_by(user_id=u.id))
        cs = [(c, i) for c, i in cs if any(a.class_name == c and (a.subject_id is None or a.subject_id == i) for a in mine)]
    plan = cat_plan(term); dues = cat_due_dates(start) if start else [dict(due=None, window_end=None)] * 4
    have = set()
    for ex, r, st in s.query(Exam, Result, Student).join(Result, Result.exam_id == Exam.id).join(Student, Student.id == Result.student_id).filter(
            Exam.school_id == u.school_id, Exam.academic_year == year, Exam.term == term, Exam.kind != "exam"):
        have.add((ex.name, st.class_name, r.subject_id))
    out, notes = [], []
    for t, d in zip(plan, dues):
        missing = [dict(class_name=c, subject=s.get(Subject, i).name) for c, i in cs if (t["name"], c, i) not in have]
        done = bool(cs) and not missing
        status = cat_status(d["due"], now, done) if start else ("done" if done else "unscheduled")
        out.append(dict(t, due_date=str(d["due"]) if d["due"] else None, window_end=str(d["window_end"]) if d["window_end"] else None,
                        days_left=(d["due"] - now).days if d["due"] else None, status=status, missing=missing[:50], missing_count=len(missing)))
        if status in ("overdue", "due_soon") and missing:
            notes.append(f"{t['name']} ({t['label']}) {'was due on' if status == 'overdue' else 'is due by'} {d['due']}: {len(missing)} class-subject(s) have no marks yet.")
    return dict(term=term, start_date=str(start) if start else None, today=str(now), tasks=out, reminders=notes,
                note=None if start else "Set the term start date under Report setup to get due dates.")

# ---------- KG: observation-based ratings (no marks) ----------
KG_LEVELS = {"HP": "Highly proficient", "P": "Proficient", "AP": "Approaching proficiency", "D": "Developing"}
class KGItem(BaseModel):
    student_id: int; level: str; note: str = ""
class KGBatch(BaseModel):
    year: str; term: int; subject_id: int; ratings: list[KGItem]

@app.post("/kg/ratings")
def save_kg(b: KGBatch, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    check_term(b.term)
    if len(b.year.split("/")) != 2: raise HTTPException(422, "year must look like 2026/2027")
    for r in b.ratings:
        st = s.get(Student, r.student_id)
        if not st or st.school_id != u.school_id: raise HTTPException(404, f"Student {r.student_id} not found")
        if level_of(st.class_name) != "Kindergarten": raise HTTPException(422, f"{st.name} is not in KG")
        if r.level not in KG_LEVELS: raise HTTPException(422, "level must be HP, P, AP or D")
        if len(r.note) > 200: raise HTTPException(422, "Notes must be 200 characters or fewer")
        if not s.query(ClassSubject).filter_by(school_id=u.school_id, class_name=st.class_name, subject_id=b.subject_id).first(): raise HTTPException(422, f"This learning area is not taught in {st.class_name}")
        if u.role == "teacher" and not can_teach(s, u, st.class_name, b.subject_id): raise HTTPException(403, f"You are not assigned to {st.class_name}")
        x = s.query(KGRating).filter_by(student_id=r.student_id, subject_id=b.subject_id, academic_year=b.year, term=b.term).first()
        if not x: x = KGRating(student_id=r.student_id, subject_id=b.subject_id, academic_year=b.year, term=b.term); s.add(x)
        x.level, x.note = r.level, r.note
    s.commit(); return {"saved": len(b.ratings)}

@app.get("/kg/ratings")
def load_kg(year: str, term: int, class_name: str, subject_id: int, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    check_term(term)
    if level_of(class_name) != "Kindergarten": raise HTTPException(422, "Not a KG class")
    if u.role == "teacher" and not can_teach(s, u, class_name, subject_id): raise HTTPException(403, "You are not assigned to this class")
    studs = s.query(Student).filter_by(school_id=u.school_id, class_name=class_name).order_by(Student.name).all()
    got = {x.student_id: x for x in s.query(KGRating).filter_by(subject_id=subject_id, academic_year=year, term=term)}
    return dict(levels=KG_LEVELS, students=[dict(student_id=x.id, name=x.name, level=got[x.id].level if x.id in got else "", note=got[x.id].note if x.id in got else "") for x in studs])


# ---------- Offline mode: download for offline use, then sync captured data ----------
@app.get("/sync/bootstrap")
def sync_bootstrap(year: str, term: int, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    """Everything a teacher needs to capture data without internet: classes, learners, learning areas and the marks already saved."""
    check_term(term)
    if len(year.split("/")) != 2: raise HTTPException(422, "year must look like 2026/2027")
    classes = {}
    for c in s.query(ClassSubject).filter_by(school_id=u.school_id).order_by(ClassSubject.class_name):
        if can_teach(s, u, c.class_name, c.subject_id): classes.setdefault(c.class_name, []).append(c.subject_id)
    out = []
    for cn, sids in classes.items():
        kg = level_of(cn) == "Kindergarten"
        studs = s.query(Student).filter_by(school_id=u.school_id, class_name=cn).order_by(Student.name).all()
        data = {str(i): (load_kg(year, term, cn, i, u, s) if kg else load_class_marks(year, term, cn, i, u, s)) for i in sids}
        out.append(dict(class_name=cn, kg=kg, register=is_class_teacher(s, u, cn), subjects=[dict(id=i, name=s.get(Subject, i).name) for i in sids],
                        students=[dict(id=x.id, name=x.name, admission_no=x.admission_no) for x in studs], data=data))
    return dict(year=year, term=term, role=u.role, email=u.email, generated_at=dt.datetime.utcnow().isoformat() + "Z",
                default_max=s.get(School, u.school_id).cat_max or 20.0, closed_days=list_closed_days(u=u, s=s), classes=out)

class SyncItem(BaseModel):
    op_id: str; type: str; payload: dict; captured_at: str = ""
class SyncBatch(BaseModel):
    ops: list[SyncItem] = Field(max_length=1000)

SYNC_HANDLERS = {"class_marks": (ClassMarks, save_class_marks), "kg_ratings": (KGBatch, save_kg), "attendance": (AttBatch, mark_attendance)}

@app.post("/sync/batch")
def sync_batch(b: SyncBatch, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    """Apply data captured offline, in the order it was captured. Safe to resend: each op_id is applied only once.
    A rejected op (for example marks above the maximum) is reported and not retried. Later syncs overwrite earlier values for the same learner and task."""
    if len(b.ops) > 200: raise HTTPException(413, "Send at most 200 items at a time")
    results = []
    for op in b.ops:
        prior = s.query(SyncOp).filter_by(op_id=op.op_id).first()
        if prior:
            ok = prior.user_id == u.id
            results.append(dict(op_id=op.op_id, status=prior.status if ok else "rejected", detail=prior.detail if ok else "Operation id already used", duplicate=ok)); continue
        if op.type not in SYNC_HANDLERS:
            results.append(dict(op_id=op.op_id, status="rejected", detail=f"Unknown type {op.type}")); continue
        model, handler = SYNC_HANDLERS[op.type]
        try:
            handler(model(**op.payload), u, s); status, detail = "applied", ""
        except HTTPException as e:
            s.rollback(); status, detail = "rejected", str(e.detail)
        except ValueError as e:
            s.rollback(); status, detail = "rejected", "Invalid data: " + str(e)[:200]
        except Exception:
            s.rollback(); results.append(dict(op_id=op.op_id, status="error", detail="Server error, will retry")); continue
        s.add(SyncOp(op_id=op.op_id, user_id=u.id, school_id=u.school_id, op_type=op.type, status=status, detail=detail[:300], captured_at=op.captured_at, received_at=dt.datetime.utcnow().isoformat()))
        s.commit(); results.append(dict(op_id=op.op_id, status=status, detail=detail))
    return {"results": results}


# ---------- Predictions: future performance and SHS learning areas ----------
def school_history(s, school_id):
    """All term results of the school as one table: sid, class_name, subject, t (term index), pct. Also the list of (year, term)."""
    pairs = sorted({(e.academic_year, e.term) for e in s.query(Exam).filter_by(school_id=school_id) if e.academic_year})
    frames, used = [], []
    for year, term in pairs:
        try: g = term_df(s, school_id, year, term)
        except HTTPException: continue
        g = g[g.class_name.map(lambda c: level_of(c) != "Kindergarten")]
        if g.empty: continue
        frames.append(pd.DataFrame(dict(sid=g.sid, class_name=g.class_name, subject=g.subject, t=len(used), pct=g.marks / g.max_marks * 100))); used.append((year, term))
    if not frames: raise HTTPException(404, "No term results yet. Predictions need at least one term of marks.")
    return pd.concat(frames, ignore_index=True), used

def next_term_label(used, h):
    year, term = used[-1]
    for _ in range(h):
        if term < 3: term += 1
        else:
            a, b = year.split("/"); year, term = f"{int(a) + 1}/{int(b) + 1}", 1
    return f"Term {term}, {year}"

def check_predict_access(u, s, student_id):
    st = s.get(Student, student_id)
    if not st or student_id not in [x.id for x in allowed_students(u, s)]: raise HTTPException(403, "Not allowed")
    if u.role == "teacher" and not can_teach(s, u, st.class_name): raise HTTPException(403, f"You are not assigned to {st.class_name}")
    if level_of(st.class_name) == "Kindergarten": raise HTTPException(422, "KG learners are assessed by observation, so there are no scores to predict")
    return st

PREDICT_NOTE = ("A statistical estimate from past term scores, not a guarantee. The range shows where about 8 in 10 results are expected to fall. "
                "Attendance, health, teaching changes and effort can change results, so use it to start conversations and support, not to label a child.")

@app.get("/predict/learner/{student_id}")
def predict_learner(student_id: int, horizon: int = 1, u: User = Depends(current_user), s: Session = Depends(db)):
    if not 1 <= horizon <= 3: raise HTTPException(422, "horizon must be 1, 2 or 3 terms ahead")
    st = check_predict_access(u, s, student_id)
    long, used = school_history(s, u.school_id); f = Forecaster(long); rows = f.learner(student_id, horizon)
    if not rows: raise HTTPException(404, "No results yet for this learner")
    ap = [a.status for a in s.query(Attendance).filter_by(student_id=student_id)]
    return dict(student=st.name, class_name=st.class_name, predicting=next_term_label(used, horizon), based_on_terms=len(used), horizon=horizon, subjects=rows, overall=f.overall(rows),
                risks=risk_flags(rows), attendance=(sum(x in ("P", "L") for x in ap) / len(ap) * 100) if ap else None,
                model=dict(method=f.model, tested_on=f.stats["n"], average_error_points=f.stats["mae"].get(f.model), measured=f.stats["measured"]), note=PREDICT_NOTE)

@app.get("/predict/class")
def predict_class(class_name: str, horizon: int = 1, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    if not 1 <= horizon <= 3: raise HTTPException(422, "horizon must be 1, 2 or 3 terms ahead")
    if level_of(class_name) in (None, "Kindergarten"): raise HTTPException(422, "Choose a Basic 1 to Basic 9 class")
    if u.role == "teacher" and not can_teach(s, u, class_name): raise HTTPException(403, f"You are not assigned to {class_name}")
    long, used = school_history(s, u.school_id); f = Forecaster(long); out = []
    for st in s.query(Student).filter_by(school_id=u.school_id, class_name=class_name).order_by(Student.name):
        rows = f.learner(st.id, horizon)
        if not rows: continue
        ov = f.overall(rows); rk = risk_flags(rows)
        out.append(dict(student_id=st.id, name=st.name, last=ov["last"], predicted=ov["predicted"], low=ov["low"], high=ov["high"], change=ov["change"], trend=ov["trend"],
                        high_risk=[r["subject"] for r in rk if r["level"] == "high"], watch=[r["subject"] for r in rk if r["level"] == "watch"], terms=max(r["terms_of_data"] for r in rows)))
    out.sort(key=lambda r: r["predicted"])
    return dict(class_name=class_name, predicting=next_term_label(used, horizon), learners=out, needing_support=[r["name"] for r in out if r["high_risk"]],
                model=dict(method=f.model, tested_on=f.stats["n"], measured=f.stats["measured"]), note=PREDICT_NOTE)

@app.get("/predict/accuracy")
def predict_accuracy(u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    """How well each method predicted this school's own past terms (average error in percentage points; lower is better)."""
    long, used = school_history(s, u.school_id); f = Forecaster(long)
    return dict(terms_of_data=len(used), past_predictions_tested=f.stats["n"], average_error_by_method=f.stats["mae"], method_in_use=f.model, measured=f.stats["measured"],
                typical_error_points=round(f.sd, 1),
                note="With fewer than 30 past predictions the system uses a standard method and a wide range. Accuracy improves as more terms are recorded.")

def shs_for(f, s, st, stem=False):
    rows = f.learner(st.id, 1)
    if not rows: raise HTTPException(404, "No results yet for this learner")
    rec = shs_recommend({r["subject"]: r["predicted"] for r in rows}, {r["subject"]: r["low"] for r in rows}, stem_school=stem)
    return rows, rec

@app.get("/predict/shs/{student_id}")
def predict_shs(student_id: int, stem: bool = False, u: User = Depends(current_user), s: Session = Depends(db)):
    st = check_predict_access(u, s, student_id)
    if level_of(st.class_name) != "Junior High School": raise HTTPException(422, "SHS suggestions are for JHS learners (Basic 7 to 9)")
    long, used = school_history(s, u.school_id); f = Forecaster(long); rows, rec = shs_for(f, s, st, stem)
    cp = []
    for mate in s.query(Student).filter_by(school_id=u.school_id, class_name=st.class_name):
        for r in f.learner(mate.id, 1): cp.append(dict(sid=mate.id, subject=r["subject"], pct=r["predicted"], low=r["low"], high=r["high"]))
    agg = dict(estimate=None, best_case=None, worst_case=None)
    if len({c["sid"] for c in cp}) >= 5:
        agg = dict(estimate=predicted_aggregates(cp).get(student_id), best_case=predicted_aggregates(cp, student_id, "high").get(student_id), worst_case=predicted_aggregates(cp, student_id, "low").get(student_id))
    conf = "low" if len(used) <= 1 else "limited" if len(used) == 2 else "fair"
    return dict(student=st.name, class_name=st.class_name, based_on_terms=len(used), confidence=conf, suggestions=rec["suggestions"], other_areas=rec["all"][3:], needs_intervention_support=rec["intervention"],
                predicted_bece_aggregate=agg, subjects=[dict(subject=r["subject"], predicted=r["predicted"], low=r["low"], high=r["high"]) for r in rows],
                placement_note="Placement through the CSSPS uses the BECE aggregate: English, Mathematics, Integrated Science and Social Studies plus the two best other subjects (lower is better). The predicted aggregate is an estimate graded against this class, not an actual WAEC result.",
                note="Suggestions come from predicted JHS scores linked to SHS subjects by simple rules. They do not consider the learner's interests, career goals or which learning areas a school offers. A teacher or counsellor should talk it through with the learner and guardian. STEM is available only in designated STEM schools.")

@app.get("/predict/shs-class")
def predict_shs_class(class_name: str, stem: bool = False, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    if level_of(class_name) != "Junior High School": raise HTTPException(422, "Choose a JHS class (Basic 7 to 9)")
    if u.role == "teacher" and not can_teach(s, u, class_name): raise HTTPException(403, f"You are not assigned to {class_name}")
    long, used = school_history(s, u.school_id); f = Forecaster(long); out, counts = [], {}
    for st in s.query(Student).filter_by(school_id=u.school_id, class_name=class_name).order_by(Student.name):
        if not f.learner(st.id, 1): continue
        _, rec = shs_for(f, s, st, stem)
        top = rec["suggestions"][0] if rec["suggestions"] else None
        if top: counts[top["area"]] = counts.get(top["area"], 0) + 1
        out.append(dict(student_id=st.id, name=st.name, top_areas=[x["area"] for x in rec["suggestions"]], best_score=top["score"] if top else None, intervention=rec["intervention"]))
    return dict(class_name=class_name, learners=out, first_choice_counts=dict(sorted(counts.items(), key=lambda kv: -kv[1])), based_on_terms=len(used),
                note="Planning overview only. Each learner's own details are on their SHS suggestion page.")


# ---------- Teachers' attendance (marked by the headteacher; teachers see their own only after the term ends) ----------
def today_date(): return date.today()

KIND_LABEL = {"holiday": "a holiday", "strike": "an industrial strike", "midterm": "a mid-term break"}
KIND_TITLE = {"holiday": "Holiday", "strike": "Industrial strike", "midterm": "Mid-term break"}
def closure(s, school_id, day):
    return s.query(SchoolDay).filter_by(school_id=school_id, day=day).first()
def closed_set(s, school_id):
    return {date.fromisoformat(x.day) for x in s.query(SchoolDay).filter_by(school_id=school_id)}

def term_window(s, school_id, year, term):
    """(start, weeks, end) for a term, or a 422 telling the headteacher what to set first."""
    check_term(term)
    x = s.query(TermDate).filter_by(school_id=school_id, academic_year=year, term=term).first()
    if not x or not x.start_date or not x.weeks: raise HTTPException(422, "Set the term's start date and number of weeks first (Report setup > Term dates).")
    start = date.fromisoformat(x.start_date); return start, x.weeks, staffatt.term_end(start, x.weeks)

def teachers_of(s, school_id):
    return s.query(User).filter_by(school_id=school_id, role="teacher", active=True).order_by(User.name, User.email).all()

def att_row(r):
    return dict(id=r.id, day=r.day, status=r.status, permission=r.permission, reason=r.reason, has_letter=bool(r.letter), letter_name=r.letter_name)

class StaffMark(BaseModel):
    teacher_id: int; status: str; permission: bool | None = None; reason: str = ""
class StaffDay(BaseModel):
    year: str; term: int; day: str; items: list[StaffMark]

@app.post("/staff-attendance")
def mark_staff(b: StaffDay, u: User = Depends(require("admin")), s: Session = Depends(db)):
    start, weeks, _ = term_window(s, u.school_id, b.year, b.term)
    try: day = date.fromisoformat(b.day)
    except ValueError: raise HTTPException(422, "day must look like 2026-10-05")
    problem = staffatt.check_day(day, start, weeks, today_date())
    if problem: raise HTTPException(422, problem)
    cl = closure(s, u.school_id, day.isoformat())
    if cl: raise HTTPException(422, f"{day} is marked as {KIND_LABEL[cl.kind]}{' (' + cl.note + ')' if cl.note else ''}. Teachers' attendance is not taken on that day.")
    ids = {t.id: t for t in teachers_of(s, u.school_id)}
    for m in b.items:
        t = ids.get(m.teacher_id)
        if not t: raise HTTPException(404, f"Teacher {m.teacher_id} not found")
        if m.status not in staffatt.STATUSES: raise HTTPException(422, "status must be P (present), L (late) or A (absent)")
        if m.status == "A" and m.permission is None: raise HTTPException(422, f"Say whether {t.name or t.email} had permission for the absence")
        if len(m.reason) > 300: raise HTTPException(422, "Reason must be 300 characters or fewer")
    for m in b.items:
        x = s.query(TeacherAttendance).filter_by(teacher_id=m.teacher_id, day=day.isoformat()).first()
        if not x: x = TeacherAttendance(school_id=u.school_id, teacher_id=m.teacher_id, day=day.isoformat()); s.add(x)
        x.academic_year, x.term, x.status, x.marked_by = b.year, b.term, m.status, u.id
        if m.status == "A": x.permission, x.reason = m.permission, m.reason.strip()
        else: x.permission, x.reason, x.letter, x.letter_name, x.letter_type = None, "", None, "", ""
        if m.status == "A" and not m.permission: x.letter, x.letter_name, x.letter_type = None, "", ""
    s.commit(); return {"saved": len(b.items), "day": day.isoformat()}

@app.get("/staff-attendance/day")
def staff_day(year: str, term: int, day: str, u: User = Depends(require("admin")), s: Session = Depends(db)):
    start, weeks, end = term_window(s, u.school_id, year, term)
    recs = {r.teacher_id: r for r in s.query(TeacherAttendance).filter_by(school_id=u.school_id, day=day)}
    cl = closure(s, u.school_id, day)
    return dict(start_date=str(start), weeks=weeks, end_date=str(end), day=day, closed=dict(kind=cl.kind, label=KIND_TITLE[cl.kind], note=cl.note) if cl else None, teachers=[dict(teacher_id=t.id, name=t.name or t.email, record=att_row(recs[t.id]) if t.id in recs else None) for t in teachers_of(s, u.school_id)])

def term_expected(s, school_id, start, weeks):
    """(school days in the term, {holiday: n, strike: n}) counting only weekdays inside the term."""
    end = staffatt.term_end(start, weeks); days = {d: x for x in s.query(SchoolDay).filter_by(school_id=school_id) for d in [date.fromisoformat(x.day)] if start <= d <= end and d.weekday() < 5}
    closed = {k: sum(1 for x in days.values() if x.kind == k) for k in KIND_LABEL}
    return len(staffatt.weekdays(start, end)) - len(days), closed

def staff_summary_for(s, school_id, year, term, teacher_id, weeks, expected=None):
    recs = s.query(TeacherAttendance).filter_by(school_id=school_id, teacher_id=teacher_id, academic_year=year, term=term).order_by(TeacherAttendance.day).all()
    return dict(summary=staffatt.summarize([(r.status, r.permission) for r in recs], weeks, expected), absences=[att_row(r) for r in recs if r.status == "A"], late_days=[r.day for r in recs if r.status == "L"])

@app.get("/staff-attendance/summary")
def staff_summary(year: str, term: int, u: User = Depends(require("admin")), s: Session = Depends(db)):
    start, weeks, end = term_window(s, u.school_id, year, term)
    exp, closed = term_expected(s, u.school_id, start, weeks)
    return dict(year=year, term=term, start_date=str(start), weeks=weeks, end_date=str(end), ended=today_date() > end, expected_days=exp, closed_days=closed,
                teachers=[dict(teacher_id=t.id, name=t.name or t.email, **staff_summary_for(s, u.school_id, year, term, t.id, weeks, exp)) for t in teachers_of(s, u.school_id)])

ALLOWED_LETTER = 2_000_000
@app.put("/staff-attendance/{record_id}/letter")
async def attach_letter(record_id: int, file: UploadFile = File(...), u: User = Depends(require("admin")), s: Session = Depends(db)):
    r = s.get(TeacherAttendance, record_id)
    if not r or r.school_id != u.school_id: raise HTTPException(404, "Attendance record not found")
    if r.status != "A" or not r.permission: raise HTTPException(422, "A permission letter can only be attached to an absence marked as having permission")
    raw = await file.read()
    if len(raw) > ALLOWED_LETTER: raise HTTPException(413, "Letter too large (max 2 MB)")
    kind = staffatt.letter_kind(raw)
    if not kind: raise HTTPException(422, "Upload the letter as a PDF, PNG or JPEG")
    r.letter, r.letter_type, r.letter_name = raw, kind, (file.filename or "letter")[:120]; s.commit(); return att_row(r)

@app.delete("/staff-attendance/{record_id}/letter")
def remove_letter(record_id: int, u: User = Depends(require("admin")), s: Session = Depends(db)):
    r = s.get(TeacherAttendance, record_id)
    if not r or r.school_id != u.school_id: raise HTTPException(404, "Attendance record not found")
    r.letter, r.letter_type, r.letter_name = None, "", ""; s.commit(); return {"ok": True}

@app.get("/staff-attendance/{record_id}/letter")
def get_letter(record_id: int, u: User = Depends(current_user), s: Session = Depends(db)):
    r = s.get(TeacherAttendance, record_id)
    if not r or r.school_id != u.school_id or not r.letter: raise HTTPException(404, "No letter attached")
    if u.role == "headteacher" or u.role == "admin": pass
    elif u.role == "teacher" and r.teacher_id == u.id:
        _, _, end = term_window(s, u.school_id, r.academic_year, r.term)
        if today_date() <= end: raise HTTPException(403, f"Your attendance record is released after the term ends on {end}")
    else: raise HTTPException(403, "Forbidden")
    return Response(r.letter, media_type=r.letter_type or "application/octet-stream", headers={"Content-Disposition": f'inline; filename="{r.letter_name or "letter"}"'})

@app.get("/me/attendance")
def my_attendance(u: User = Depends(require("teacher")), s: Session = Depends(db)):
    """A teacher's own attendance, one entry per finished term. Terms still running show only when they will be released."""
    released, pending = [], []
    for x in s.query(TermDate).filter_by(school_id=u.school_id).order_by(TermDate.academic_year, TermDate.term):
        if not x.start_date or not x.weeks: continue
        end = staffatt.term_end(date.fromisoformat(x.start_date), x.weeks)
        if today_date() > end: released.append(dict(year=x.academic_year, term=x.term, end_date=str(end), weeks=x.weeks, closed_days=term_expected(s, u.school_id, date.fromisoformat(x.start_date), x.weeks)[1], **staff_summary_for(s, u.school_id, x.academic_year, x.term, u.id, x.weeks, term_expected(s, u.school_id, date.fromisoformat(x.start_date), x.weeks)[0])))
        else: pending.append(dict(year=x.academic_year, term=x.term, releases_after=str(end)))
    return dict(released=released, pending=pending, note="Your attendance for a term is shown after that term ends.")


# ---------- School calendar: holidays and teachers' strikes ----------
class CalendarIn(BaseModel):
    from_day: str; to_day: str = ""; kind: str; note: str = ""; confirm_remove: bool = False

@app.post("/calendar/days")
def add_closed_days(b: CalendarIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    """Mark school days (Monday to Friday) as a holiday or a teachers' strike. A range marks every weekday in it."""
    if b.kind not in KIND_LABEL: raise HTTPException(422, "kind must be holiday, strike (industrial strike) or midterm (mid-term break)")
    try: a = date.fromisoformat(b.from_day); z = date.fromisoformat(b.to_day) if b.to_day else a
    except ValueError: raise HTTPException(422, "Dates must look like 2026-10-05")
    if z < a: raise HTTPException(422, "The end date is before the start date")
    if (z - a).days > 120: raise HTTPException(422, "Mark at most about 4 months at a time")
    if len(b.note) > 120: raise HTTPException(422, "Note must be 120 characters or fewer")
    days = [x.isoformat() for x in staffatt.weekdays(a, z)]
    if not days: raise HTTPException(422, "That range has no school days (Monday to Friday)")
    if b.kind == "midterm":
        for dstr in (days[0], days[-1]):
            if not term_of_day(s, u.school_id, dstr): raise HTTPException(422, "A mid-term break must fall inside a term. Set the term's start date and weeks first (Report setup > Term dates).")
    learner_rows = s.query(Attendance).join(Student, Student.id == Attendance.student_id).filter(Student.school_id == u.school_id, Attendance.day.in_(days)).all()
    teacher_rows = s.query(TeacherAttendance).filter(TeacherAttendance.school_id == u.school_id, TeacherAttendance.day.in_(days)).all()
    if (learner_rows or teacher_rows) and not b.confirm_remove:
        raise HTTPException(409, f"Attendance was already recorded on these days ({len(learner_rows)} learner and {len(teacher_rows)} teacher entries). Marking them closed deletes it. Confirm to continue.")
    for r in learner_rows + teacher_rows: s.delete(r)
    for dstr in days:
        x = closure(s, u.school_id, dstr)
        if not x: x = SchoolDay(school_id=u.school_id, day=dstr); s.add(x)
        x.kind, x.note = b.kind, b.note.strip()
    s.commit(); return {"marked": len(days), "attendance_removed": len(learner_rows) + len(teacher_rows)}

@app.delete("/calendar/days")
def reopen_days(from_day: str, to_day: str = "", u: User = Depends(require("admin")), s: Session = Depends(db)):
    try: a = date.fromisoformat(from_day); z = date.fromisoformat(to_day) if to_day else a
    except ValueError: raise HTTPException(422, "Dates must look like 2026-10-05")
    n = 0
    for x in s.query(SchoolDay).filter(SchoolDay.school_id == u.school_id, SchoolDay.day >= a.isoformat(), SchoolDay.day <= z.isoformat()): s.delete(x); n += 1
    s.commit(); return {"reopened": n}

@app.get("/calendar/days")
def list_closed_days(from_day: str = "", to_day: str = "", u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    q = s.query(SchoolDay).filter_by(school_id=u.school_id)
    if from_day: q = q.filter(SchoolDay.day >= from_day)
    if to_day: q = q.filter(SchoolDay.day <= to_day)
    return [dict(day=x.day, kind=x.kind, label=KIND_TITLE[x.kind], note=x.note) for x in q.order_by(SchoolDay.day)]


# ---------- Class teachers and registers ----------
def class_teacher_id(s, school_id, class_name):
    """JHS: the teacher the headteacher designated. KG and primary: the teacher assigned to the whole class (one teacher, permanently)."""
    if level_of(class_name) == "Junior High School":
        x = s.query(ClassTeacher).filter_by(school_id=school_id, class_name=class_name).first(); return x.user_id if x else None
    a = s.query(TeacherAssignment).filter_by(school_id=school_id, class_name=class_name).filter(TeacherAssignment.subject_id.is_(None)).first()
    return a.user_id if a else None

def is_class_teacher(s, u, class_name):
    return u.role in ("admin", "headteacher") or class_teacher_id(s, u.school_id, class_name) == u.id

def register_closed(s, school_id, class_name, day):
    return s.query(ClassRegister).filter_by(school_id=school_id, class_name=class_name, day=day).first()

def guard_register(s, u, class_name, day):
    """Only the class teacher marks a class's register, and not after it is closed. The headteacher can always correct it."""
    if u.role != "teacher": return
    if not is_class_teacher(s, u, class_name): raise HTTPException(403, f"Only the class teacher of {class_name} marks its register")
    if register_closed(s, u.school_id, class_name, day): raise HTTPException(409, f"The {class_name} register for {day} is closed. Ask the headteacher to reopen it.")

def term_attendance(s, student_id, school_id, year, term):
    """(attendance %, (days present, days recorded)) for the term when its dates are set, otherwise over all recorded days."""
    x = s.query(TermDate).filter_by(school_id=school_id, academic_year=year, term=term).first()
    q = s.query(Attendance).filter_by(student_id=student_id)
    if x and x.start_date and x.weeks:
        start = date.fromisoformat(x.start_date); q = q.filter(Attendance.day >= start.isoformat(), Attendance.day <= staffatt.term_end(start, x.weeks).isoformat())
    rows = [a.status for a in q]
    if not rows: return None, None
    p = sum(v in ("P", "L") for v in rows); return p / len(rows) * 100, (p, len(rows))

class ClassTeacherIn(BaseModel):
    teacher_id: int

@app.put("/classes/{class_name}/class-teacher")
def set_class_teacher(class_name: str, b: ClassTeacherIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    if class_name not in school_classes(s, u.school_id): raise HTTPException(422, f"{class_name} is not offered by this school")
    if level_of(class_name) != "Junior High School": raise HTTPException(422, "A KG or primary class has one permanent class teacher: assign the teacher to the whole class under Teachers")
    t = s.get(User, b.teacher_id)
    if not t or t.school_id != u.school_id or t.role != "teacher": raise HTTPException(404, "Teacher not found")
    if not s.query(TeacherAssignment).filter_by(school_id=u.school_id, user_id=t.id, class_name=class_name).first(): raise HTTPException(422, f"{t.name or t.email} does not teach any subject in {class_name}. Assign the teacher to the class first.")
    other = s.query(ClassTeacher).filter(ClassTeacher.school_id == u.school_id, ClassTeacher.user_id == t.id, ClassTeacher.class_name != class_name).first()
    if other: raise HTTPException(409, f"{t.name or t.email} is already the class teacher of {other.class_name}")
    x = s.query(ClassTeacher).filter_by(school_id=u.school_id, class_name=class_name).first()
    if not x: x = ClassTeacher(school_id=u.school_id, class_name=class_name); s.add(x)
    x.user_id = t.id; s.commit(); return {"class_name": class_name, "class_teacher": t.name or t.email}

@app.delete("/classes/{class_name}/class-teacher")
def clear_class_teacher(class_name: str, u: User = Depends(require("admin")), s: Session = Depends(db)):
    s.query(ClassTeacher).filter_by(school_id=u.school_id, class_name=class_name).delete(); s.commit(); return {"ok": True}

@app.get("/class-teachers")
def list_class_teachers(u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    out = []
    for c in school_classes(s, u.school_id):
        tid = class_teacher_id(s, u.school_id, c); t = s.get(User, tid) if tid else None; jhs = level_of(c) == "Junior High School"
        cand = [dict(id=x.id, name=x.name or x.email) for x in {s.get(User, a.user_id) for a in s.query(TeacherAssignment).filter_by(school_id=u.school_id, class_name=c)}] if jhs else []
        out.append(dict(class_name=c, level=level_of(c), class_teacher_id=tid, class_teacher=(t.name or t.email) if t else None, how="designated by the headteacher" if jhs else "assigned to the class permanently", candidates=cand))
    return out

class RegIn(BaseModel):
    class_name: str; day: str

def school_day_checked(s, u, day_str):
    try: d = date.fromisoformat(day_str)
    except ValueError: raise HTTPException(422, "day must look like 2026-10-05")
    if d.weekday() >= 5: raise HTTPException(422, "That date is a weekend")
    if d > today_date(): raise HTTPException(422, "You cannot close the register for a future date")
    cl = closure(s, u.school_id, day_str)
    if cl: raise HTTPException(422, f"{day_str} is marked as {KIND_LABEL[cl.kind]}: there is no register to close")
    return d

def register_totals(s, school_id, class_name, days):
    """Days each learner attended and the boys' and girls' totals for the given school days."""
    studs = s.query(Student).filter_by(school_id=school_id, class_name=class_name).order_by(Student.name).all()
    learners = [dict(id=x.id, name=x.name, sex=x.sex) for x in studs]; keys = {d.isoformat() for d in days}
    marks = {(a.student_id, a.day): a.status for a in s.query(Attendance).filter(Attendance.student_id.in_([x.id for x in studs] or [0])) if a.day in keys}
    return registers.totals(learners, marks, days)

def need_sex(s, school_id, class_name):
    names = registers.missing_sex([dict(name=x.name, sex=x.sex) for x in s.query(Student).filter_by(school_id=school_id, class_name=class_name)])
    if names: raise HTTPException(422, "Record whether each learner is a boy or a girl before closing the register (Learners > Edit). Missing: " + ", ".join(names[:10]) + (f" and {len(names) - 10} more" if len(names) > 10 else ""))

def brief(t):
    return dict(school_days=t["school_days"], boys=t["boys"], girls=t["girls"], total_days_attended=t["total_days_attended"], average_daily_attendance=t["average_daily_attendance"],
                learners=[dict(student_id=r["student_id"], name=r["name"], sex=r["sex"], days_attended=r["days_attended"], absent=r["absent"], unmarked=r["unmarked"]) for r in t["learners"]])

def term_school_days(s, school_id):
    """Every school day (weekday, not a holiday or strike) that falls inside a term whose dates are set."""
    closed = closed_set(s, school_id); out = set()
    for x in s.query(TermDate).filter_by(school_id=school_id):
        if x.start_date and x.weeks: out |= set(staffatt.school_days(date.fromisoformat(x.start_date), x.weeks, closed))
    return out

@app.post("/registers/close")
def close_register(b: RegIn, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    """The class teacher closes a day's register once every learner is marked. After that only the headteacher can change it."""
    if level_of(b.class_name) is None: raise HTTPException(422, "Unknown class")
    if u.role == "teacher" and not is_class_teacher(s, u, b.class_name): raise HTTPException(403, f"Only the class teacher of {b.class_name} closes its register")
    school_day_checked(s, u, b.day)
    if register_closed(s, u.school_id, b.class_name, b.day): return {"closed": True, "already": True}
    studs = s.query(Student).filter_by(school_id=u.school_id, class_name=b.class_name).all()
    if not studs: raise HTTPException(422, f"{b.class_name} has no learners")
    need_sex(s, u.school_id, b.class_name)
    marked = {a.student_id for a in s.query(Attendance).filter(Attendance.student_id.in_([x.id for x in studs]), Attendance.day == b.day)}
    missing = [x.name for x in studs if x.id not in marked]
    if missing: raise HTTPException(422, f"Mark every learner before closing the register. Not marked: {', '.join(missing[:10])}" + (f" and {len(missing) - 10} more" if len(missing) > 10 else ""))
    s.add(ClassRegister(school_id=u.school_id, class_name=b.class_name, day=b.day, closed_by=u.id, closed_at=dt.datetime.utcnow().isoformat() + "Z")); s.commit()
    d = date.fromisoformat(b.day); closed = closed_set(s, u.school_id)
    wk = [x for x in staffatt.weekdays(registers.week_start(d), d) if x not in closed]
    return {"closed": True, "already": False, "week_so_far": dict(week_of=registers.week_start(d).isoformat(), **brief(register_totals(s, u.school_id, b.class_name, wk)))}

def term_of_day(s, school_id, day):
    for x in s.query(TermDate).filter_by(school_id=school_id):
        if x.start_date and x.weeks and x.start_date <= day <= staffatt.term_end(date.fromisoformat(x.start_date), x.weeks).isoformat(): return x
    return None

class ReopenIn(RegIn):
    reason: str = ""

@app.post("/registers/reopen")
def reopen_register(b: ReopenIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    if len(b.reason.strip()) < 3: raise HTTPException(422, "Give a reason for reopening the register")
    r = register_closed(s, u.school_id, b.class_name, b.day)
    if not r: raise HTTPException(404, "That register is not closed")
    t = term_of_day(s, u.school_id, b.day)
    if t and s.query(TermRegister).filter_by(school_id=u.school_id, class_name=b.class_name, academic_year=t.academic_year, term=t.term).first(): raise HTTPException(409, "The term register is closed. Reopen the term register first.")
    if s.query(MonthRegister).filter_by(school_id=u.school_id, class_name=b.class_name, month=b.day[:7]).first(): raise HTTPException(409, "The month's register is closed. Reopen the month register first.")
    s.delete(r); s.commit(); return {"reopened": True}

@app.get("/registers/day")
def register_day(class_name: str, day: str, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    if u.role == "teacher" and not can_teach(s, u, class_name): raise HTTPException(403, f"You are not assigned to {class_name}")
    studs = [x.id for x in s.query(Student).filter_by(school_id=u.school_id, class_name=class_name)]
    marked = s.query(Attendance).filter(Attendance.student_id.in_(studs or [0]), Attendance.day == day).count()
    r = register_closed(s, u.school_id, class_name, day); ct = class_teacher_id(s, u.school_id, class_name); cu = s.get(User, r.closed_by) if r else None
    return dict(class_name=class_name, day=day, closed=bool(r), closed_by=(cu.name or cu.email) if cu else None, closed_at=r.closed_at if r else None, marked=marked, learners=len(studs),
                class_teacher=(s.get(User, ct).name or s.get(User, ct).email) if ct else None, you_are_class_teacher=is_class_teacher(s, u, class_name))

def term_days(s, school_id, year, term):
    start, weeks, end = term_window(s, school_id, year, term)
    return staffatt.school_days(start, weeks, closed_set(s, school_id)), end

@app.get("/registers/status")
def register_status(class_name: str, year: str, term: int, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    if u.role == "teacher" and not is_class_teacher(s, u, class_name): raise HTTPException(403, f"Only the class teacher of {class_name} sees this")
    days, end = term_days(s, u.school_id, year, term); today = today_date()
    studs = [x.id for x in s.query(Student).filter_by(school_id=u.school_id, class_name=class_name)]
    closed = {r.day for r in s.query(ClassRegister).filter_by(school_id=u.school_id, class_name=class_name)}
    out = []
    for d in days:
        if d > today: break
        ds = d.isoformat(); n = s.query(Attendance).filter(Attendance.student_id.in_(studs or [0]), Attendance.day == ds).count()
        out.append(dict(day=ds, state="closed" if ds in closed else "open" if n else "not started", marked=n, learners=len(studs)))
    tr = s.query(TermRegister).filter_by(school_id=u.school_id, class_name=class_name, academic_year=year, term=term).first()
    return dict(class_name=class_name, year=year, term=term, school_days_in_term=len(days), days=out, unclosed=[x["day"] for x in out if x["state"] != "closed"],
                term_closed=bool(tr), term_closed_at=tr.closed_at if tr else None, can_close_term=bool(days) and today >= days[-1] and all(x["state"] == "closed" for x in out) and len(out) == len(days) and not tr)

class TermRegIn(BaseModel):
    class_name: str; year: str; term: int

@app.post("/registers/close-term")
def close_term_register(b: TermRegIn, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    """Close the class's register for the whole term. Needs the term to be over and every school day's register closed."""
    if u.role == "teacher" and not is_class_teacher(s, u, b.class_name): raise HTTPException(403, f"Only the class teacher of {b.class_name} closes its register")
    days, end = term_days(s, u.school_id, b.year, b.term)
    if not days: raise HTTPException(422, "The term has no school days")
    need_sex(s, u.school_id, b.class_name)
    if today_date() < days[-1]: raise HTTPException(422, f"The term is not over. Close the term register on or after {days[-1]}.")
    if s.query(TermRegister).filter_by(school_id=u.school_id, class_name=b.class_name, academic_year=b.year, term=b.term).first(): return {"closed": True, "already": True}
    closed = {r.day for r in s.query(ClassRegister).filter_by(school_id=u.school_id, class_name=b.class_name)}
    unclosed = [d.isoformat() for d in days if d.isoformat() not in closed]
    if unclosed: raise HTTPException(422, f"{len(unclosed)} school day(s) have no closed register, for example {', '.join(unclosed[:5])}. Close them, or mark the day as a holiday or strike if school was not held.")
    t = register_totals(s, u.school_id, b.class_name, days)
    s.add(TermRegister(school_id=u.school_id, class_name=b.class_name, academic_year=b.year, term=b.term, days_open=len(days), closed_by=u.id, closed_at=dt.datetime.utcnow().isoformat() + "Z",
                       boys_on_roll=t["boys"]["on_roll"], girls_on_roll=t["girls"]["on_roll"], boys_attendances=t["boys"]["days_attended"], girls_attendances=t["girls"]["days_attended"])); s.commit()
    return {"closed": True, "already": False, "days_open": len(days), "boys": t["boys"], "girls": t["girls"], "total_days_attended": t["total_days_attended"]}

@app.post("/registers/reopen-term")
def reopen_term_register(b: TermRegIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    n = s.query(TermRegister).filter_by(school_id=u.school_id, class_name=b.class_name, academic_year=b.year, term=b.term).delete(); s.commit()
    if not n: raise HTTPException(404, "That term register is not closed")
    return {"reopened": True}

@app.get("/registers/term-summary")
def term_summary(class_name: str, year: str, term: int, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    """The term register: each learner's days attended, boys' and girls' totals, with a breakdown by week and by month."""
    if u.role == "teacher" and not is_class_teacher(s, u, class_name): raise HTTPException(403, f"Only the class teacher of {class_name} sees this")
    days, end = term_days(s, u.school_id, year, term)
    t = register_totals(s, u.school_id, class_name, days)
    tr = s.query(TermRegister).filter_by(school_id=u.school_id, class_name=class_name, academic_year=year, term=term).first()
    weeks = [dict(week_of=w.isoformat(), **{k: v for k, v in brief(register_totals(s, u.school_id, class_name, ds)).items() if k != "learners"}) for w, ds in registers.group_weeks(days).items()]
    closed_months = {m.month: m for m in s.query(MonthRegister).filter_by(school_id=u.school_id, class_name=class_name)}
    months = [dict(month=m, closed=m in closed_months, **{k: v for k, v in brief(register_totals(s, u.school_id, class_name, ds)).items() if k != "learners"}) for m, ds in registers.group_months(days).items()]
    learners = [dict(r, times_present=r["days_attended"], attendance_pct=r["pct"]) for r in t["learners"]]
    for r in learners: r.pop("marks", None)
    return dict(class_name=class_name, year=year, term=term, times_school_opened=len(days), closed=bool(tr), closed_at=tr.closed_at if tr else None, learners=learners,
                boys=t["boys"], girls=t["girls"], total_days_attended=t["total_days_attended"], average_daily_attendance=t["average_daily_attendance"], sex_not_recorded=t["sex_not_recorded"],
                weeks=weeks, months=months)

class MonthIn(BaseModel):
    class_name: str; month: str

def month_days(s, school_id, month):
    try: y, m = (int(x) for x in month.split("-")); assert 1 <= m <= 12
    except Exception: raise HTTPException(422, "month must look like 2026-10")
    days = sorted(d for d in term_school_days(s, school_id) if d.year == y and d.month == m)
    if not days: raise HTTPException(422, "No school days in that month (check the term dates and the School calendar)")
    return days

@app.get("/registers/week")
def register_week(class_name: str, week_of: str, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    """Days each learner came to school in a week, with the boys' and girls' totals."""
    if u.role == "teacher" and not can_teach(s, u, class_name): raise HTTPException(403, f"You are not assigned to {class_name}")
    try: d0 = registers.week_start(date.fromisoformat(week_of))
    except ValueError: raise HTTPException(422, "week_of must look like 2026-10-05")
    closed = closed_set(s, u.school_id); days = [x for x in staffatt.weekdays(d0, d0 + timedelta(days=4)) if x not in closed and x <= today_date()]
    t = register_totals(s, u.school_id, class_name, days); regs = {r.day for r in s.query(ClassRegister).filter_by(school_id=u.school_id, class_name=class_name)}
    return dict(class_name=class_name, week_of=d0.isoformat(), closed_days=[x.isoformat() for x in staffatt.weekdays(d0, d0 + timedelta(days=4)) if x in closed],
                registers_closed=[k for k in t["days"] if k in regs], **t)

@app.get("/registers/month")
def register_month(class_name: str, month: str, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    if u.role == "teacher" and not can_teach(s, u, class_name): raise HTTPException(403, f"You are not assigned to {class_name}")
    days = [d for d in month_days(s, u.school_id, month) if d <= today_date()]
    t = register_totals(s, u.school_id, class_name, days); mr = s.query(MonthRegister).filter_by(school_id=u.school_id, class_name=class_name, month=month).first()
    return dict(class_name=class_name, month=month, closed=bool(mr), closed_at=mr.closed_at if mr else None, **{k: v for k, v in t.items() if k != "per_day"})

@app.post("/registers/close-month")
def close_month_register(b: MonthIn, u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    """Close the month's register: every school day in the month must have a closed register, and the month must be over."""
    if u.role == "teacher" and not is_class_teacher(s, u, b.class_name): raise HTTPException(403, f"Only the class teacher of {b.class_name} closes its register")
    days = month_days(s, u.school_id, b.month)
    if today_date() < days[-1]: raise HTTPException(422, f"The month's school days are not over. Close the month register on or after {days[-1]}.")
    if s.query(MonthRegister).filter_by(school_id=u.school_id, class_name=b.class_name, month=b.month).first(): return {"closed": True, "already": True}
    need_sex(s, u.school_id, b.class_name)
    closed = {r.day for r in s.query(ClassRegister).filter_by(school_id=u.school_id, class_name=b.class_name)}
    unclosed = [d.isoformat() for d in days if d.isoformat() not in closed]
    if unclosed: raise HTTPException(422, f"{len(unclosed)} school day(s) have no closed register, for example {', '.join(unclosed[:5])}.")
    t = register_totals(s, u.school_id, b.class_name, days)
    s.add(MonthRegister(school_id=u.school_id, class_name=b.class_name, month=b.month, days_open=len(days), closed_by=u.id, closed_at=dt.datetime.utcnow().isoformat() + "Z",
                        boys_on_roll=t["boys"]["on_roll"], girls_on_roll=t["girls"]["on_roll"], boys_attendances=t["boys"]["days_attended"], girls_attendances=t["girls"]["days_attended"])); s.commit()
    return {"closed": True, "already": False, "days_open": len(days), "boys": t["boys"], "girls": t["girls"], "total_days_attended": t["total_days_attended"]}

@app.post("/registers/reopen-month")
def reopen_month_register(b: MonthIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    n = s.query(MonthRegister).filter_by(school_id=u.school_id, class_name=b.class_name, month=b.month).delete(); s.commit()
    if not n: raise HTTPException(404, "That month register is not closed")
    return {"reopened": True}

SYNC_HANDLERS["register_close"] = (RegIn, close_register)


# ---------- School documents ----------
def doc_visible(u, d):
    r = "admin" if u.role == "headteacher" else u.role
    return r == "admin" or d.audience == "all" or (d.audience == "staff" and r == "teacher")

def doc_row(s, d):
    who = s.get(User, d.uploaded_by) if d.uploaded_by else None
    f = s.get(DocumentFolder, d.folder_id) if d.folder_id else None
    return dict(id=d.id, name=d.name, folder_id=d.folder_id, folder_path=folder_path(s, f) if f else "", category=d.category, description=d.description, audience=d.audience, audience_label=docs.AUDIENCES[d.audience], filename=d.filename,
                type=d.ext, size=d.size, uploaded_at=d.uploaded_at, uploaded_by=(who.name or who.email) if who else None)

def check_doc_meta(name, category, description, audience):
    name = name.strip()
    if not name: raise HTTPException(422, "Give the document a name")
    if len(name) > 150: raise HTTPException(422, "The name must be 150 characters or fewer")
    if category not in docs.CATEGORIES: raise HTTPException(422, "category must be one of: " + ", ".join(docs.CATEGORIES))
    if audience not in docs.AUDIENCES: raise HTTPException(422, "audience must be head, staff or all")
    if len(description) > 300: raise HTTPException(422, "The description must be 300 characters or fewer")
    return name

async def read_doc(f, s, school_id, replacing=0):
    raw = await f.read()
    if not raw: raise HTTPException(422, "The file is empty")
    if len(raw) > docs.MAX_BYTES: raise HTTPException(413, f"File too large (max {docs.MAX_BYTES // 1_000_000} MB)")
    kind = docs.sniff(f.filename or "", raw)
    if not kind: raise HTTPException(422, "Upload a PDF, Word (docx, doc), Excel (xlsx, xls), PowerPoint (pptx, ppt), PNG or JPEG file")
    used = sum(x[0] or 0 for x in s.query(SchoolDocument.size).filter(SchoolDocument.school_id == school_id, SchoolDocument.id != replacing))
    if used + len(raw) > docs.SCHOOL_QUOTA: raise HTTPException(413, "Your school's document storage is full. Delete documents you no longer need.")
    return raw, kind

def dup_name(s, school_id, name, folder_id=None, skip=0):
    if any(x.name.lower() == name.lower() and x.id != skip for x in s.query(SchoolDocument).filter_by(school_id=school_id, folder_id=folder_id or None)):
        raise HTTPException(409, f'A document called "{name}" already exists in this folder. Choose a different name, or replace that file.')

@app.post("/documents")
async def upload_document(name: str = Form(...), file: UploadFile = File(...), category: str = Form("Other"), description: str = Form(""), audience: str = Form(""), folder_id: int = Form(0),
                          u: User = Depends(require("admin")), s: Session = Depends(db)):
    fo = folder_of(s, u, folder_id) if folder_id else None
    audience = audience or (fo.default_audience if fo else "staff")
    name = check_doc_meta(name, category, description, audience); dup_name(s, u.school_id, name, fo.id if fo else None)
    raw, (ctype, ext) = await read_doc(file, s, u.school_id)
    d = SchoolDocument(school_id=u.school_id, name=name, category=category, description=description.strip(), audience=audience, folder_id=fo.id if fo else None, filename=(file.filename or "")[:150], content_type=ctype, ext=ext,
                       size=len(raw), data=raw, uploaded_by=u.id, uploaded_at=dt.datetime.utcnow().isoformat() + "Z"); s.add(d); s.commit()
    return doc_row(s, d)

@app.get("/documents")
def list_documents(q: str = "", u: User = Depends(current_user), s: Session = Depends(db)):
    rows = [d for d in s.query(SchoolDocument).filter_by(school_id=u.school_id).order_by(SchoolDocument.name) if doc_visible(u, d) and q.strip().lower() in d.name.lower()]
    return dict(documents=[doc_row(s, d) for d in rows], categories=list(docs.CATEGORIES), audiences=docs.AUDIENCES)

class DocEdit(BaseModel):
    name: str | None = None; category: str | None = None; description: str | None = None; audience: str | None = None; folder_id: int | None = None   # 0 = no folder

def doc_of(s, u, doc_id):
    d = s.get(SchoolDocument, doc_id)
    if not d or d.school_id != u.school_id: raise HTTPException(404, "Document not found")
    return d

@app.put("/documents/{doc_id}")
def edit_document(doc_id: int, b: DocEdit, u: User = Depends(require("admin")), s: Session = Depends(db)):
    d = doc_of(s, u, doc_id)
    name = check_doc_meta(b.name if b.name is not None else d.name, b.category or d.category, b.description if b.description is not None else d.description, b.audience or d.audience)
    target = d.folder_id if b.folder_id is None else (folder_of(s, u, b.folder_id).id if b.folder_id else None)
    dup_name(s, u.school_id, name, target, d.id)
    d.folder_id = target
    d.name, d.category, d.description, d.audience = name, b.category or d.category, (b.description if b.description is not None else d.description).strip(), b.audience or d.audience
    s.commit(); return doc_row(s, d)

@app.put("/documents/{doc_id}/file")
async def replace_document_file(doc_id: int, file: UploadFile = File(...), u: User = Depends(require("admin")), s: Session = Depends(db)):
    d = doc_of(s, u, doc_id); raw, (ctype, ext) = await read_doc(file, s, u.school_id, replacing=d.id)
    d.data, d.content_type, d.ext, d.size, d.filename = raw, ctype, ext, len(raw), (file.filename or "")[:150]
    d.uploaded_by, d.uploaded_at = u.id, dt.datetime.utcnow().isoformat() + "Z"; s.commit(); return doc_row(s, d)

@app.delete("/documents/{doc_id}")
def delete_document(doc_id: int, u: User = Depends(require("admin")), s: Session = Depends(db)):
    d = doc_of(s, u, doc_id); s.delete(d); s.commit(); return {"ok": True}

@app.get("/documents/{doc_id}/file")
def download_document(doc_id: int, u: User = Depends(current_user), s: Session = Depends(db)):
    d = s.get(SchoolDocument, doc_id)
    if not d or d.school_id != u.school_id or not doc_visible(u, d): raise HTTPException(404, "Document not found")
    disp = "inline" if docs.inline(d.content_type) else "attachment"
    return Response(d.data, media_type=d.content_type, headers={"Content-Disposition": f'{disp}; filename="{docs.download_name(d.name, d.ext)}"', "X-Content-Type-Options": "nosniff"})


# ---------- Document folders ----------
MAX_FOLDER_DEPTH = 3
MAX_FOLDERS = 100

def folder_of(s, u, folder_id):
    f = s.get(DocumentFolder, folder_id)
    if not f or f.school_id != u.school_id: raise HTTPException(404, "Folder not found")
    return f

def folder_path(s, f):
    names = []
    while f and len(names) < 10: names.append(f.name); f = s.get(DocumentFolder, f.parent_id) if f.parent_id else None
    return " / ".join(reversed(names))

def folder_depth(s, f):
    n = 1
    while f.parent_id and n < 10: f = s.get(DocumentFolder, f.parent_id); n += 1
    return n

def folder_subtree(s, school_id, folder_id):
    """The folder's id and the ids of every folder inside it."""
    kids = {}
    for x in s.query(DocumentFolder).filter_by(school_id=school_id): kids.setdefault(x.parent_id, []).append(x.id)
    out, todo = {folder_id}, [folder_id]
    while todo:
        for k in kids.get(todo.pop(), []): out.add(k); todo.append(k)
    return out

def check_folder_name(s, school_id, name, parent_id, skip=0):
    name = name.strip()
    if not name: raise HTTPException(422, "Give the folder a name")
    if len(name) > 80: raise HTTPException(422, "The folder name must be 80 characters or fewer")
    if "/" in name: raise HTTPException(422, "A folder name cannot contain /")
    if any(x.name.lower() == name.lower() and x.id != skip for x in s.query(DocumentFolder).filter_by(school_id=school_id, parent_id=parent_id or None)):
        raise HTTPException(409, f'A folder called "{name}" already exists here')
    return name

class FolderIn(BaseModel):
    name: str; parent_id: int = 0; default_audience: str = "staff"

@app.post("/document-folders")
def create_folder(b: FolderIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    if b.default_audience not in docs.AUDIENCES: raise HTTPException(422, "default_audience must be head, staff or all")
    parent = folder_of(s, u, b.parent_id) if b.parent_id else None
    if parent and folder_depth(s, parent) >= MAX_FOLDER_DEPTH: raise HTTPException(422, f"Folders can be nested {MAX_FOLDER_DEPTH} levels deep at most")
    if s.query(DocumentFolder).filter_by(school_id=u.school_id).count() >= MAX_FOLDERS: raise HTTPException(422, f"A school can have at most {MAX_FOLDERS} folders")
    name = check_folder_name(s, u.school_id, b.name, parent.id if parent else None)
    f = DocumentFolder(school_id=u.school_id, name=name, parent_id=parent.id if parent else None, default_audience=b.default_audience, created_by=u.id, created_at=dt.datetime.utcnow().isoformat() + "Z")
    s.add(f); s.commit(); return dict(id=f.id, name=f.name, parent_id=f.parent_id, path=folder_path(s, f))

@app.post("/document-folders/standard")
def create_standard_folders(u: User = Depends(require("admin")), s: Session = Depends(db)):
    """One folder for each document type (Policy, Circular, Timetable, ...), skipping any that already exist."""
    have = {x.name.lower() for x in s.query(DocumentFolder).filter_by(school_id=u.school_id, parent_id=None)}; made = []
    for c in docs.CATEGORIES:
        if c.lower() in have or c == "Other": continue
        s.add(DocumentFolder(school_id=u.school_id, name=c, parent_id=None, default_audience="staff", created_by=u.id, created_at=dt.datetime.utcnow().isoformat() + "Z")); made.append(c)
    s.commit(); return {"created": made}

class FolderEdit(BaseModel):
    name: str | None = None; parent_id: int | None = None; default_audience: str | None = None      # parent_id 0 = top level

@app.put("/document-folders/{folder_id}")
def edit_folder(folder_id: int, b: FolderEdit, u: User = Depends(require("admin")), s: Session = Depends(db)):
    f = folder_of(s, u, folder_id)
    parent_id = f.parent_id if b.parent_id is None else (folder_of(s, u, b.parent_id).id if b.parent_id else None)
    if b.parent_id is not None and parent_id:
        if parent_id in folder_subtree(s, u.school_id, f.id): raise HTTPException(422, "A folder cannot be moved into itself or a folder inside it")
        deepest = max(folder_depth(s, s.get(DocumentFolder, i)) - folder_depth(s, f) for i in folder_subtree(s, u.school_id, f.id))
        if folder_depth(s, s.get(DocumentFolder, parent_id)) + 1 + deepest > MAX_FOLDER_DEPTH: raise HTTPException(422, f"Folders can be nested {MAX_FOLDER_DEPTH} levels deep at most")
    name = check_folder_name(s, u.school_id, b.name if b.name is not None else f.name, parent_id, f.id)
    if b.default_audience is not None:
        if b.default_audience not in docs.AUDIENCES: raise HTTPException(422, "default_audience must be head, staff or all")
        f.default_audience = b.default_audience
    f.name, f.parent_id = name, parent_id; s.commit(); return dict(id=f.id, name=f.name, parent_id=f.parent_id, path=folder_path(s, f))

@app.delete("/document-folders/{folder_id}")
def delete_folder(folder_id: int, move_contents_up: bool = False, u: User = Depends(require("admin")), s: Session = Depends(db)):
    f = folder_of(s, u, folder_id)
    n_docs = s.query(SchoolDocument).filter_by(school_id=u.school_id, folder_id=f.id).count(); n_sub = s.query(DocumentFolder).filter_by(school_id=u.school_id, parent_id=f.id).count()
    if (n_docs or n_sub) and not move_contents_up:
        raise HTTPException(409, f'"{f.name}" holds {n_docs} document(s) and {n_sub} folder(s). Move them first, or delete the folder and move its contents up one level.')
    if move_contents_up:
        for sub in s.query(DocumentFolder).filter_by(school_id=u.school_id, parent_id=f.id):
            check_folder_name(s, u.school_id, sub.name, f.parent_id, sub.id); sub.parent_id = f.parent_id
        for d in s.query(SchoolDocument).filter_by(school_id=u.school_id, folder_id=f.id):
            dup_name(s, u.school_id, d.name, f.parent_id, d.id); d.folder_id = f.parent_id
    s.delete(f); s.commit(); return {"ok": True, "moved_documents": n_docs, "moved_folders": n_sub}

@app.get("/document-folders")
def list_folders(u: User = Depends(current_user), s: Session = Depends(db)):
    """Folders with how many documents the user can open in each (including subfolders). People other than the headteacher see only folders that hold something for them."""
    folders = s.query(DocumentFolder).filter_by(school_id=u.school_id).order_by(DocumentFolder.name).all(); admin = u.role in ("admin", "headteacher")
    vis = [d for d in s.query(SchoolDocument).filter_by(school_id=u.school_id) if doc_visible(u, d)]; out = []
    for f in folders:
        sub = folder_subtree(s, u.school_id, f.id); n = sum(1 for d in vis if d.folder_id in sub)
        if n or admin: out.append(dict(id=f.id, name=f.name, parent_id=f.parent_id, path=folder_path(s, f), default_audience=f.default_audience, documents=n,
                                       direct_documents=sum(1 for d in vis if d.folder_id == f.id)))
    return dict(folders=sorted(out, key=lambda x: x["path"].lower()), unfiled=sum(1 for d in vis if not d.folder_id), max_depth=MAX_FOLDER_DEPTH)


# ---------- Home: an executive overview for every role ----------
def current_term(s, school_id):
    """(TermDate, start, end) for the term running today, or the most recent one that has started."""
    today = today_date(); best = None
    for x in s.query(TermDate).filter_by(school_id=school_id):
        if not x.start_date or not x.weeks: continue
        st = date.fromisoformat(x.start_date); en = staffatt.term_end(st, x.weeks)
        if st <= today <= en: return x, st, en
        if st <= today and (best is None or st > best[1]): best = (x, st, en)
    return best

def term_progress(s, school_id):
    ct = current_term(s, school_id)
    if not ct: return None
    x, st, en = ct; today = today_date(); running = today <= en
    return dict(label=f"Term {x.term}, {x.academic_year}", year=x.academic_year, term=x.term, start=str(st), end=str(en), weeks=x.weeks, running=running,
                week_no=min(x.weeks, (today - st).days // 7 + 1) if running else x.weeks, days_left=max(0, (en - today).days) if running else 0, reopening=x.reopening or "")

def upcoming_closures(s, school_id, days=14):
    today = today_date()
    return [dict(day=x.day, label=KIND_TITLE[x.kind], note=x.note) for x in s.query(SchoolDay).filter(SchoolDay.school_id == school_id, SchoolDay.day >= today.isoformat(),
            SchoolDay.day <= (today + timedelta(days=days)).isoformat()).order_by(SchoolDay.day)]

def register_today(s, school_id, class_name):
    today = today_date().isoformat(); ids = [x.id for x in s.query(Student).filter_by(school_id=school_id, class_name=class_name)]
    marks = [a.status for a in s.query(Attendance).filter(Attendance.student_id.in_(ids or [0]), Attendance.day == today)]
    return dict(class_name=class_name, learners=len(ids), marked=len(marks), present=sum(x in ("P", "L") for x in marks), closed=bool(register_closed(s, school_id, class_name, today)))

forecast_cache = TTLCache(ttl=FORECAST_CACHE_SECONDS, maxsize=int(os.getenv("FORECAST_CACHE_SIZE", "64")))
DATA_VERSION = [0]
@event.listens_for(SessionLocal, "after_commit")
def _data_changed(session): DATA_VERSION[0] += 1          # any save makes cached forecasts in this process out of date

def forecast_for_school(s, school_id):
    key = (school_id, DATA_VERSION[0]); hit = forecast_cache.get(key)
    if hit is not None: return hit
    try: long, used = school_history(s, school_id)
    except HTTPException: return None, None, []
    out = (Forecaster(long), long, used); forecast_cache.set(key, out); return out

def support_list(f, students, limit=8):
    out = []
    if not f: return out
    for st in students:
        rows = f.learner(st.id, 1); hi = [r for r in risk_flags(rows) if r["level"] == "high"]
        if hi: out.append(dict(student_id=st.id, name=st.name, class_name=st.class_name, subjects=[r["subject"] for r in hi], predicted=f.overall(rows)["predicted"]))
    return sorted(out, key=lambda r: r["predicted"])[:limit] if limit else sorted(out, key=lambda r: r["predicted"])

def head_home(u, s):
    sid = u.school_id; sc = s.get(School, sid); today = today_date(); iso = today.isoformat()
    studs = s.query(Student).filter_by(school_id=sid).all(); teachers = teachers_of(s, sid)
    boys = sum(x.sex == "M" for x in studs); girls = sum(x.sex == "F" for x in studs)
    cl = closure(s, sid, iso); school_day = today.weekday() < 5 and not cl
    classes = sorted({x.class_name for x in studs}, key=cls_key)
    regs = [register_today(s, sid, c) for c in classes] if school_day else []
    tatt = {}
    for r in s.query(TeacherAttendance).filter_by(school_id=sid, day=iso): tatt[r.status] = tatt.get(r.status, 0) + 1
    no_ct = [c for c in classes if class_teacher_id(s, sid, c) is None]
    f, long, used = forecast_for_school(s, sid); perf = None
    if used:
        year, term = used[-1]; g = term_df(s, sid, year, term); prev = None
        if len(used) > 1:
            try: gp = term_df(s, sid, *used[-2]); prev = round(float(gp.marks.sum() / gp.max_marks.sum() * 100), 1)
            except HTTPException: pass
        avg = round(float(g.marks.sum() / g.max_marks.sum() * 100), 1)
        by = (g.groupby("class_name").marks.sum() / g.groupby("class_name").max_marks.sum() * 100).round(1)
        perf = dict(label=f"Term {term}, {year}", average=avg, previous_average=prev, change=round(avg - prev, 1) if prev is not None else None, pass_rate=round(float((g.marks >= g.pass_marks).mean() * 100), 1),
                    by_class=[dict(class_name=c, average=float(v)) for c, v in sorted(by.items(), key=lambda kv: cls_key(kv[0]))])
    support = support_list(f, [x for x in studs if level_of(x.class_name) != "Kindergarten"], 6)
    incomplete = sum(1 for x in studs if missing_fields(x))
    cats = []
    tp = term_progress(s, sid)
    if tp and tp["running"]:
        try: cats = cat_reminders(tp["year"], tp["term"], "", u, s)["reminders"]
        except HTTPException: pass
    alerts = []
    if no_ct: alerts.append(dict(level="high", text=f"{len(no_ct)} class(es) have no class teacher: {', '.join(no_ct[:6])}", go="teachers"))
    if cl: alerts.append(dict(level="info", text=f"Today is {KIND_TITLE[cl.kind].lower()}{' (' + cl.note + ')' if cl.note else ''}: no attendance is taken", go="calendar"))
    if school_day and regs:
        un = [r["class_name"] for r in regs if r["marked"] < r["learners"]]
        if un: alerts.append(dict(level="watch", text=f"{len(un)} class(es) have not finished marking today's register", go="attendance"))
    if school_day and len(teachers) and sum(tatt.values()) < len(teachers): alerts.append(dict(level="watch", text=f"Teachers' attendance is not marked for {len(teachers) - sum(tatt.values())} teacher(s) today", go="staff"))
    if support: alerts.append(dict(level="watch", text=f"{len(support)}+ learner(s) are predicted to fall below the pass mark next term", go="predict"))
    if incomplete: alerts.append(dict(level="watch", text=f"{incomplete} learner(s) have incomplete details", go="learners"))
    if len(studs) - boys - girls: alerts.append(dict(level="watch", text=f"Sex is not recorded for {len(studs) - boys - girls} learner(s), so boys and girls totals will not add up", go="learners"))
    alerts += [dict(level="watch", text=t, go="csc") for t in cats]
    up = upcoming_closures(s, sid)
    if up: alerts.append(dict(level="info", text="Coming up: " + "; ".join(f"{x['day']} {x['label']}" for x in up[:3]), go="calendar"))
    docs_n = s.query(SchoolDocument).filter_by(school_id=sid).count()
    return dict(kind="head", school=sc.name, term=tp, learners=dict(total=len(studs), boys=boys, girls=girls, not_recorded=len(studs) - boys - girls, incomplete=incomplete), teachers=dict(total=len(teachers)),
                classes=len(classes), today=dict(day=iso, school_day=school_day, closed=KIND_TITLE[cl.kind] if cl else None, registers=regs,
                learner_attendance=round(sum(r["present"] for r in regs) / max(1, sum(r["marked"] for r in regs)) * 100, 1) if any(r["marked"] for r in regs) else None, teachers_marked=tatt, teachers_total=len(teachers)),
                performance=perf, needing_support=support, alerts=alerts, documents=docs_n)

def teacher_home(u, s):
    sid = u.school_id; sc = s.get(School, sid); today = today_date()
    mine = list(s.query(TeacherAssignment).filter_by(user_id=u.id)); names = {x.id: x.name for x in s.query(Subject).filter_by(school_id=sid)}
    classes = sorted({a.class_name for a in mine}, key=cls_key)
    ct_classes = [c for c in classes if class_teacher_id(s, sid, c) == u.id]
    cl = closure(s, sid, today.isoformat()); school_day = today.weekday() < 5 and not cl
    regs = [register_today(s, sid, c) for c in ct_classes] if school_day else []
    tp = term_progress(s, sid); cats = []
    if tp and tp["running"]:
        try: cats = cat_reminders(tp["year"], tp["term"], "", u, s)
        except HTTPException: pass
    studs = [x for x in s.query(Student).filter(Student.school_id == sid, Student.class_name.in_(classes or ["-"])) if level_of(x.class_name) != "Kindergarten"]
    f, long, used = forecast_for_school(s, sid); support = support_list(f, studs, 8)
    alerts = []
    if cl: alerts.append(dict(level="info", text=f"Today is {KIND_TITLE[cl.kind].lower()}: no attendance is taken", go="calendar"))
    for r in regs:
        if not r["closed"]: alerts.append(dict(level="watch", text=f"{r['class_name']} register: {r['marked']} of {r['learners']} marked" + (", not closed" if r["marked"] == r["learners"] and r["learners"] else ""), go="attendance"))
    alerts += [dict(level="watch", text=t, go="csc") for t in (cats["reminders"] if cats else [])]
    if support: alerts.append(dict(level="watch", text=f"{len(support)}+ learner(s) in your classes are predicted to fall below the pass mark", go="predict"))
    up = upcoming_closures(s, sid)
    if up: alerts.append(dict(level="info", text="Coming up: " + "; ".join(f"{x['day']} {x['label']}" for x in up[:3]), go="calendar"))
    pending = [x for x in my_attendance(u, s)["pending"]]
    visible_docs = sum(1 for d in s.query(SchoolDocument).filter_by(school_id=sid) if doc_visible(u, d))
    snaps = []
    for c in ct_classes:
        o = class_overview(s, u, c); snaps.append(dict(class_name=c, learners=o["learners"], register=o["register"], attendance=o["attendance"], academics=o["academics"], alerts=o["alerts"][:4]))
    return dict(kind="teacher", school=sc.name, term=tp, class_snapshots=snaps, assignments=[dict(class_name=a.class_name, subject=names.get(a.subject_id, "All subjects")) for a in mine], class_teacher_of=ct_classes,
                today=dict(day=today.isoformat(), school_day=school_day, closed=KIND_TITLE[cl.kind] if cl else None, registers=regs), cat_tasks=cats["tasks"] if cats else [],
                needing_support=support, alerts=alerts, attendance_release=pending[:1], documents=visible_docs)

def family_home(u, s):
    sc = s.get(School, u.school_id); out = []; f, long, used = forecast_for_school(s, u.school_id); latest = used[-1] if used else None
    g = None
    if latest:
        try: g = term_df(s, u.school_id, *latest)
        except HTTPException: pass
    bd = school_bounds(s, u.school_id)
    for st in allowed_students(u, s):
        kg = level_of(st.class_name) == "Kindergarten"; c = dict(student_id=st.id, name=st.name, class_name=st.class_name, age=age_text(st.date_of_birth), kg=kg)
        pct, days = term_attendance(s, st.id, u.school_id, *(latest or ("", 0))) if latest else (None, None)
        c["attendance_pct"] = round(pct, 1) if pct is not None else None; c["attendance_days"] = days
        if kg: c["ratings"] = s.query(KGRating).filter_by(student_id=st.id).count()
        elif f:
            rows = f.learner(st.id, 1)
            if rows:
                ov = f.overall(rows); c["overall"] = dict(last=ov["last"], predicted=ov["predicted"], low=ov["low"], high=ov["high"], trend=ov["trend"], label=f"Term {latest[1]}, {latest[0]}")
                c["strong"] = [r["subject"] for r in sorted(rows, key=lambda r: -r["last"])[:2]]; c["needs_attention"] = [r["subject"] for r in risk_flags(rows)]
                if g is not None:
                    cg = g[g.class_name == st.class_name]
                    try:
                        rk = rank_students(cg.assign(student=cg.sid.astype(str)), bd); c["position"] = int(rk.loc[str(st.id), "rank"]); c["class_size"] = int(cg.sid.nunique())
                    except Exception: pass
        c["notices"] = [n.message for n in s.query(Notification).filter_by(student_id=st.id).order_by(Notification.id.desc()).limit(3)]
        out.append(c)
    tp = term_progress(s, u.school_id); docs_n = sum(1 for d in s.query(SchoolDocument).filter_by(school_id=u.school_id) if doc_visible(u, d))
    return dict(kind="family", school=sc.name, term=tp, children=out, upcoming=upcoming_closures(s, u.school_id, 30), documents=docs_n)

def area_home(u, s, year="", term=0):
    schools = scope_schools(s, u); ids = [x.id for x in schools]
    pairs = sorted({(e.academic_year, e.term) for e in s.query(Exam).filter(Exam.school_id.in_(ids or [0])) if e.academic_year})
    base = dict(kind="area", scope=u.role, schools=len(schools), learners=s.query(Student).filter(Student.school_id.in_(ids or [0])).count(), teachers=s.query(User).filter(User.school_id.in_(ids or [0]), User.role == "teacher").count())
    if u.role == "super_admin": base["platform"] = dict(users=s.query(User).count(), regions=s.query(Region).count(), districts=s.query(District).count(), circuits=s.query(Circuit).count())
    if not pairs: return dict(base, empty=True, periods=[])
    year, term = (year, term) if year and term else pairs[-1]
    summ = oversight_summary(year, term, u, s); rows = summ["schools"]; reporting = [r for r in rows if r["average"] is not None]
    avg = lambda k: round(sum(r[k] for r in reporting if r[k] is not None) / max(1, len([r for r in reporting if r[k] is not None])), 1) if any(r[k] is not None for r in reporting) else None
    return dict(base, period=dict(year=year, term=term), periods=[dict(year=y, term=t) for y, t in pairs], reporting=len(reporting), average=avg("average"), pass_rate=avg("pass_rate"), attendance=avg("attendance"),
                top=reporting[:5], bottom=list(reversed(reporting[-5:])) if len(reporting) > 5 else [], not_reporting=[dict(school=r["school"], circuit=r["circuit"]) for r in rows if r["average"] is None][:10],
                regions=summ["regions"], districts=summ["districts"], circuits=summ["circuits"], note="Averages of areas are the average of their schools' averages.")

@app.get("/home")
def home(year: str = "", term: int = 0, hy: str = "", u: User = Depends(current_user), s: Session = Depends(db)):
    r = u.role
    if r in ("admin", "headteacher"): d = head_home(u, s)
    elif r == "teacher": d = teacher_home(u, s)
    elif r in ("parent", "student"): d = family_home(u, s)
    elif r in COMMITTEE_ROLES: d = committee_home(u, s, year, term, hy)
    elif r in OVERSIGHT_ROLES: d = area_home(u, s, year, term)
    else: raise HTTPException(403, "Forbidden")
    return dict(d, role="admin" if r == "headteacher" else r, name=u.name or u.email)


# ---------- Class teacher's view of their own class ----------
def class_overview(s, u, class_name):
    sid = u.school_id; today = today_date(); kg = level_of(class_name) == "Kindergarten"
    studs = s.query(Student).filter_by(school_id=sid, class_name=class_name).order_by(Student.name).all()
    tid = class_teacher_id(s, sid, class_name); tu = s.get(User, tid) if tid else None
    boys = sum(x.sex == "M" for x in studs); girls = sum(x.sex == "F" for x in studs)
    cur = current_term(s, sid); days = []; term_label = None; term_row = None
    if cur:
        x, st, en = cur; term_row = x; term_label = f"Term {x.term}, {x.academic_year}"
        closed = closed_set(s, sid); days = [d for d in staffatt.school_days(st, x.weeks, closed) if d <= today]
    tot = register_totals(s, sid, class_name, days) if days else None
    closed_regs = {r.day for r in s.query(ClassRegister).filter_by(school_id=sid, class_name=class_name)}
    unclosed = [d.isoformat() for d in days if d.isoformat() not in closed_regs]
    past_unclosed = [x for x in unclosed if x < today.isoformat()]
    today_reg = register_today(s, sid, class_name) if today.weekday() < 5 and not closure(s, sid, today.isoformat()) else None
    mr = s.query(MonthRegister).filter_by(school_id=sid, class_name=class_name, month=today.strftime("%Y-%m")).first()
    tr = s.query(TermRegister).filter_by(school_id=sid, class_name=class_name, academic_year=term_row.academic_year, term=term_row.term).first() if term_row else None
    att = {r["student_id"]: r for r in tot["learners"]} if tot else {}
    f, long, used = forecast_for_school(s, sid); latest = used[-1] if used else None
    acad = None; marks = {}; ranks = {}
    if latest and not kg:
        try:
            g = term_df(s, sid, *latest); cg = g[g.class_name == class_name]
            if not cg.empty:
                per = cg.groupby("sid"); pct = (per.marks.sum() / per.max_marks.sum() * 100).round(1); marks = pct.to_dict()
                rk = rank_students(cg.assign(student=cg.sid.astype(str)), school_bounds(s, sid)); ranks = {int(k): int(v) for k, v in rk["rank"].items()}
                sub = (cg.groupby("subject").marks.sum() / cg.groupby("subject").max_marks.sum() * 100).round(1)
                acad = dict(label=f"Term {latest[1]}, {latest[0]}", average=round(float(cg.marks.sum() / cg.max_marks.sum() * 100), 1), pass_rate=round(float((cg.marks >= cg.pass_marks).mean() * 100), 1),
                            subjects=[dict(subject=k, average=float(v)) for k, v in sub.sort_values().items()])
        except HTTPException: pass
    rem = {r.student_id for r in s.query(Remark).filter_by(academic_year=latest[0], term=latest[1]) if r.teacher_remark} if latest else set()
    rows = []
    for st in studs:
        fr = f.learner(st.id, 1) if (f and not kg) else []; ov = f.overall(fr) if fr else None; flags = [x["subject"] for x in risk_flags(fr) if x["level"] == "high"]
        a = att.get(st.id)
        rows.append(dict(student_id=st.id, name=st.name, sex=st.sex, age=age_text(st.date_of_birth), days_attended=a["days_attended"] if a else None, attendance_pct=a["pct"] if a else None,
                         latest=marks.get(st.id), position=ranks.get(st.id), predicted=ov["predicted"] if ov else None, trend=ov["trend"] if ov else None, needs_support=flags,
                         remark_done=st.id in rem, incomplete=missing_fields(st)))
    low = [r for r in rows if r["attendance_pct"] is not None and r["attendance_pct"] < 80 and len(days) >= 5]
    alerts = []
    if not studs: alerts.append(dict(level="info", text="No learners have been added to this class yet"))
    if past_unclosed: alerts.append(dict(level="watch", text=f"{len(past_unclosed)} earlier school day(s) have no closed register" + (": " + ", ".join(past_unclosed[:4]) + ("..." if len(past_unclosed) > 4 else "") if len(past_unclosed) <= 12 else ""), go="attendance"))
    if today_reg and today_reg["marked"] < today_reg["learners"]: alerts.append(dict(level="watch", text=f"Today's register: {today_reg['marked']} of {today_reg['learners']} marked", go="attendance"))
    elif today_reg and not today_reg["closed"] and today_reg["learners"]: alerts.append(dict(level="info", text="Today's register is complete and ready to close", go="attendance"))
    if low: alerts.append(dict(level="watch", text=f"{len(low)} learner(s) have attendance below 80% this term: {', '.join(r['name'] for r in low[:5])}"))
    sup = [r for r in rows if r["needs_support"]]
    if sup: alerts.append(dict(level="watch", text=f"{len(sup)} learner(s) are predicted to fall below the pass mark next term", go="predict"))
    if latest and not kg and studs and len(rem) < len(studs): alerts.append(dict(level="watch", text=f"Report card remarks: {len(rem)} of {len(studs)} written for {acad['label'] if acad else 'the latest term'}", go="reports"))
    inc = [r for r in rows if r["incomplete"]]
    if inc: alerts.append(dict(level="watch", text=f"{len(inc)} learner(s) have incomplete details (including sex, which the register totals need)", go="learners"))
    all_days = staffatt.school_days(date.fromisoformat(term_row.start_date), term_row.weeks, closed_set(s, sid)) if term_row else []
    can_close_term = bool(all_days) and today >= all_days[-1] and not unclosed and not tr
    if can_close_term: alerts.append(dict(level="info", text="Every school day is closed: you can close the term register", go="attendance"))
    return dict(class_name=class_name, kg=kg, class_teacher=(tu.name or tu.email) if tu else None, term=term_label, learners=dict(total=len(studs), boys=boys, girls=girls),
                register=dict(today=today_reg, school_days_so_far=len(days), unclosed_days=len(past_unclosed), month_closed=bool(mr), term_closed=bool(tr), can_close_term=bool(can_close_term)),
                attendance=dict(boys_days=tot["boys"]["days_attended"] if tot else None, girls_days=tot["girls"]["days_attended"] if tot else None,
                                average_daily=tot["average_daily_attendance"] if tot else None, low=[r["name"] for r in low]),
                academics=acad, learners_list=rows, alerts=alerts)

@app.get("/my-class")
def my_class(class_name: str = "", u: User = Depends(require("admin", "teacher")), s: Session = Depends(db)):
    """The class teacher's overview of their own class (the headteacher can open any class)."""
    if not class_name:
        mine = [c for c in school_classes(s, u.school_id) if class_teacher_id(s, u.school_id, c) == u.id]
        if len(mine) != 1: raise HTTPException(422, "You are not the class teacher of a class" if not mine else "Choose a class")
        class_name = mine[0]
    if level_of(class_name) is None: raise HTTPException(422, "Unknown class")
    if not is_class_teacher(s, u, class_name): raise HTTPException(403, f"Only the class teacher of {class_name} sees this")
    return class_overview(s, u, class_name)


# ---------- Health checks and audit trail ----------
@app.get("/health", include_in_schema=False)
def health(): return {"status": "ok"}

@app.get("/ready", include_in_schema=False)
def ready(s: Session = Depends(db)):
    try: s.execute(text("SELECT 1"))
    except Exception: raise HTTPException(503, "Database not reachable")
    return {"status": "ready"}

@app.get("/audit")
def audit_log(limit: int = 100, user_id: int = 0, u: User = Depends(require("admin", "super_admin")), s: Session = Depends(db)):
    """Who changed what and when: every save, delete and refused request, without the data itself. A headteacher sees their own school."""
    q = s.query(AuditEvent)
    if u.role != "super_admin": q = q.filter(AuditEvent.school_id == u.school_id)
    if user_id: q = q.filter(AuditEvent.user_id == user_id)
    rows = q.order_by(AuditEvent.id.desc()).limit(max(1, min(limit, 500))).all()
    names = {x.id: (x.name or x.email) for x in s.query(User).filter(User.id.in_({r.user_id for r in rows if r.user_id} or {0}))}
    return [dict(at=r.at, user=names.get(r.user_id, "not signed in" if not r.user_id else f"user {r.user_id}"), method=r.method, path=r.path, status=r.status, ip=r.ip) for r in rows]


# ======================================================================================================================
# Data safety, parent SMS, SMC minutes, school visits, school fees and the setup checklist
# ======================================================================================================================
def now_iso(): return dt.datetime.utcnow().isoformat(timespec="seconds") + "Z"

# ---------- Data safety ----------
@app.get("/system/status")
def system_status(u: User = Depends(require("admin")), s: Session = Depends(db)):
    warn = ("This system stores data in a file on its host. On a free host that file can be erased when the service restarts or is rebuilt. "
            "Download a backup regularly, and move to a hosted PostgreSQL database before using real learner data.") if IS_SQLITE else None
    return dict(database="sqlite" if IS_SQLITE else "postgresql", durable=not IS_SQLITE, warning=warn, sms_ready=smsmod.configured(), payments_ready=bool(os.getenv("PAYSTACK_SECRET_KEY")))

@app.get("/backup/export")
def backup_export(u: User = Depends(require("admin")), s: Session = Depends(db)):
    sid = u.school_id; studs = s.query(Student).filter_by(school_id=sid).order_by(Student.class_name, Student.name).all(); adm = {x.id: x for x in studs}
    subj = {x.id: x.name for x in s.query(Subject).filter_by(school_id=sid)}; users = {x.id: x for x in s.query(User).filter_by(school_id=sid)}
    T = {}
    T["students.csv"] = (["admission_no", "name", "class_name", "sex", "date_of_birth", "admission_year", "health_condition", "home_town", "guardian_name", "guardian_contact"],
                         [[x.admission_no, x.name, x.class_name, x.sex, x.date_of_birth, x.admission_year, x.health_condition, x.home_town, x.guardian_name, x.guardian_contact] for x in studs])
    T["staff_and_accounts.csv"] = (["name", "email", "role", "active"], [[x.name, x.email, "headteacher" if x.role == "headteacher" else x.role, x.active is not False] for x in users.values()])
    T["classes_and_subjects.csv"] = (["class_name", "subject", "optional"], [[c.class_name, subj.get(c.subject_id, ""), bool(c.optional)] for c in s.query(ClassSubject).filter_by(school_id=sid).order_by(ClassSubject.class_name)])
    T["teacher_assignments.csv"] = (["teacher_email", "class_name", "subject"], [[users[t.user_id].email if t.user_id in users else "", t.class_name, subj.get(t.subject_id, "All subjects")] for t in s.query(TeacherAssignment).filter_by(school_id=sid)])
    res = []
    for r, ex in s.query(Result, Exam).join(Exam, Exam.id == Result.exam_id).filter(Exam.school_id == sid).order_by(Exam.academic_year, Exam.term, Exam.id):
        st = adm.get(r.student_id)
        if st: res.append([ex.academic_year, ex.term, ex.name, ex.kind, st.admission_no, st.name, st.class_name, subj.get(r.subject_id, ""), r.marks, r.max_marks, bool(r.is_absent)])
    T["results.csv"] = (["academic_year", "term", "assessment", "kind", "admission_no", "learner", "class_name", "subject", "marks", "max_marks", "absent"], res)
    ids = list(adm)
    att = [[adm[r.student_id].admission_no, adm[r.student_id].name, r.day, r.status] for r in s.query(Attendance).filter(Attendance.student_id.in_(ids or [0])).order_by(Attendance.day)]
    T["learner_attendance.csv"] = (["admission_no", "learner", "day", "status"], att)
    T["teacher_attendance.csv"] = (["teacher_email", "day", "status"], [[users[r.teacher_id].email if r.teacher_id in users else "", r.day, r.status] for r in s.query(TeacherAttendance).filter_by(school_id=sid).order_by(TeacherAttendance.day)])
    T["fee_items.csv"] = (["name", "amount", "class_name", "academic_year", "term"], [[x.name, x.amount, x.class_name, x.academic_year, x.term] for x in s.query(FeeItem).filter_by(school_id=sid)])
    T["fee_payments.csv"] = (["receipt_no", "admission_no", "learner", "amount", "method", "reference", "paid_on", "academic_year", "term", "status", "note"],
                             [[feesmod.receipt_no(p.id), adm[p.student_id].admission_no if p.student_id in adm else "", adm[p.student_id].name if p.student_id in adm else "", p.amount, p.method, p.reference, p.paid_on, p.academic_year, p.term, p.status, p.note] for p in s.query(Payment).filter_by(school_id=sid).order_by(Payment.id)])
    T["improvement_plan.csv"] = (["title", "target", "owner", "due", "status", "progress", "notes", "committee_review"], [[g0.title, g0.target, g0.owner, g0.due, g0.status, g0.progress, g0.notes, g0.review] for g0 in s.query(ImprovementGoal).filter_by(school_id=sid)])
    sc = s.get(School, sid); zbytes = exporter.build_zip(T)
    safe = re.sub(r"[^A-Za-z0-9]+", "-", sc.name or "school").strip("-")[:40] or "school"
    return Response(zbytes, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="Lumina-backup-{safe}-{today_date().isoformat()}.zip"', "Cache-Control": "no-store"})

# ---------- Parent SMS ----------
SMS_DAILY_CAP = int(os.getenv("SMS_DAILY_CAP", "300"))

def sms_used_today(s, school_id):
    return s.query(SmsLog).filter(SmsLog.school_id == school_id, SmsLog.created >= today_date().isoformat(), SmsLog.status.in_(("sent", "dry_run"))).count()

def guardian_numbers(s, school_id, class_name=""):
    out, seen, skipped = [], set(), 0
    for st in s.query(Student).filter_by(school_id=school_id).order_by(Student.class_name, Student.name):
        if class_name and st.class_name != class_name and base_class(st.class_name) != class_name: continue
        n = smsmod.normalize_phone(st.guardian_contact)
        if not n: skipped += 1; continue
        if n in seen: continue
        seen.add(n); out.append((st, n))
    return out, skipped

@app.get("/sms/status")
def sms_status(u: User = Depends(require("admin")), s: Session = Depends(db)):
    used = sms_used_today(s, u.school_id)
    return dict(ready=smsmod.configured(), sender=smsmod.sender_id(), daily_cap=SMS_DAILY_CAP, used_today=used, remaining_today=max(0, SMS_DAILY_CAP - used), max_length=smsmod.MAX_LEN)

@app.get("/sms/recipients")
def sms_recipients(class_name: str = "", u: User = Depends(require("admin")), s: Session = Depends(db)):
    nums, skipped = guardian_numbers(s, u.school_id, class_name); return dict(count=len(nums), without_valid_number=skipped)

@app.get("/sms/absence-preview")
def sms_absence_preview(u: User = Depends(require("admin")), s: Session = Depends(db)):
    day = today_date().isoformat(); rows = []
    for st in s.query(Student).filter_by(school_id=u.school_id).order_by(Student.class_name, Student.name):
        if not s.query(Attendance).filter_by(student_id=st.id, day=day, status="A").first(): continue
        done = s.query(SmsLog).filter(SmsLog.school_id == u.school_id, SmsLog.student_id == st.id, SmsLog.kind == "absence", SmsLog.created >= day).first() is not None
        rows.append(dict(student_id=st.id, name=st.name, class_name=st.class_name, has_number=smsmod.normalize_phone(st.guardian_contact) is not None, already_sent=done))
    return dict(day=day, learners=rows)

@app.post("/sms/absence-today")
def sms_absence_today(u: User = Depends(require("admin")), s: Session = Depends(db)):
    prev = sms_absence_preview(u, s); sc = s.get(School, u.school_id); sent = failed = no_number = already = 0; status_seen = "sent"
    room = max(0, SMS_DAILY_CAP - sms_used_today(s, u.school_id)); day = prev["day"]
    for r in prev["learners"][:200]:
        if r["already_sent"]: already += 1; continue
        if not r["has_number"]: no_number += 1; continue
        if room <= 0: raise HTTPException(429, f"The daily limit of {SMS_DAILY_CAP} messages is reached. Try again tomorrow.")
        st = s.get(Student, r["student_id"]); num = smsmod.normalize_phone(st.guardian_contact); msg = smsmod.absence_message(sc.name, st.name, day)
        status, detail = smsmod.send([num], msg); status_seen = status
        s.add(SmsLog(school_id=u.school_id, student_id=st.id, to_number=num, kind="absence", message=msg, status=status, detail=detail, created=now_iso()))
        room -= 1
        if status == "failed": failed += 1
        else: sent += 1
    s.commit(); return dict(sent=sent, failed=failed, without_number=no_number, already_sent=already, dry_run=not smsmod.configured())

class Announce(BaseModel):
    message: str; class_name: str = ""
@app.post("/sms/announce")
def sms_announce(b: Announce, u: User = Depends(require("admin")), s: Session = Depends(db)):
    try: msg = smsmod.check_message(b.message)
    except ValueError as e: raise HTTPException(422, str(e))
    if b.class_name and b.class_name not in school_classes(s, u.school_id): raise HTTPException(422, "Choose one of your classes, or leave it blank for the whole school")
    nums, skipped = guardian_numbers(s, u.school_id, b.class_name)
    if not nums: raise HTTPException(422, "No guardian in that group has a valid phone number")
    room = max(0, SMS_DAILY_CAP - sms_used_today(s, u.school_id))
    if len(nums) > room: raise HTTPException(429, f"This message is for {len(nums)} parents but only {room} messages are left today (daily limit {SMS_DAILY_CAP}).")
    status, detail = smsmod.send([n for _, n in nums], msg); at = now_iso()
    for st, n in nums: s.add(SmsLog(school_id=u.school_id, student_id=st.id, to_number=n, kind="announcement", message=msg, status=status, detail=detail[:200], created=at))
    s.commit(); return dict(recipients=len(nums), status=status, without_valid_number=skipped, dry_run=not smsmod.configured(), detail=detail if status == "failed" else "")

@app.get("/sms/log")
def sms_log(limit: int = 100, u: User = Depends(require("admin")), s: Session = Depends(db)):
    names = {x.id: x.name for x in s.query(Student).filter_by(school_id=u.school_id)}
    rows = s.query(SmsLog).filter_by(school_id=u.school_id).order_by(SmsLog.id.desc()).limit(max(1, min(limit, 300))).all()
    return [dict(at=r.created, kind=r.kind, learner=names.get(r.student_id, ""), to="*******" + (r.to_number or "")[-4:], message=r.message, status=r.status) for r in rows]

# ---------- SMC and PTA meeting minutes ----------
MINUTES_FOLDER = "SMC and PTA minutes"

def minutes_folder(s, u):
    f = s.query(DocumentFolder).filter_by(school_id=u.school_id, name=MINUTES_FOLDER, parent_id=None).first()
    if not f:
        f = DocumentFolder(school_id=u.school_id, name=MINUTES_FOLDER, parent_id=None, default_audience="committee", created_by=u.id, created_at=now_iso()); s.add(f); s.flush()
    return f

def minutes_rows(s, school_id):
    return [d for d in s.query(SchoolDocument).filter_by(school_id=school_id, audience="committee").order_by(SchoolDocument.uploaded_at.desc())]

@app.get("/committee/minutes")
def list_minutes(u: User = Depends(require("admin", "smc", "pta")), s: Session = Depends(db)):
    return dict(minutes=[dict(doc_row(s, d), mine=d.uploaded_by == u.id) for d in minutes_rows(s, u.school_id)], can_upload=u.role in ("smc", "headteacher", "admin"))

@app.post("/committee/minutes")
async def upload_minutes(name: str = Form(...), file: UploadFile = File(...), description: str = Form(""), u: User = Depends(require("admin", "smc")), s: Session = Depends(db)):
    fo = minutes_folder(s, u); name = check_doc_meta(name, "Minutes", description, "committee"); dup_name(s, u.school_id, name, fo.id)
    raw, (ctype, ext) = await read_doc(file, s, u.school_id)
    d = SchoolDocument(school_id=u.school_id, name=name, category="Minutes", description=description.strip(), audience="committee", folder_id=fo.id, filename=(file.filename or "")[:150], content_type=ctype, ext=ext,
                       size=len(raw), data=raw, uploaded_by=u.id, uploaded_at=now_iso()); s.add(d); s.commit()
    return doc_row(s, d)

def minutes_of(s, u, doc_id):
    d = s.get(SchoolDocument, doc_id)
    if not d or d.school_id != u.school_id or d.audience != "committee": raise HTTPException(404, "Minutes not found")
    return d

@app.get("/committee/minutes/{doc_id}/file")
def minutes_file(doc_id: int, u: User = Depends(require("admin", "smc", "pta")), s: Session = Depends(db)):
    d = minutes_of(s, u, doc_id); disp = "inline" if docs.inline(d.content_type) else "attachment"
    return Response(d.data, media_type=d.content_type, headers={"Content-Disposition": f'{disp}; filename="{docs.download_name(d.name, d.ext)}"', "X-Content-Type-Options": "nosniff"})

@app.delete("/committee/minutes/{doc_id}")
def delete_minutes(doc_id: int, u: User = Depends(require("admin", "smc")), s: Session = Depends(db)):
    d = minutes_of(s, u, doc_id)
    if u.role == "smc" and d.uploaded_by != u.id: raise HTTPException(403, "You can remove only minutes you uploaded")
    s.delete(d); s.commit(); return {"ok": True}

# ---------- School visits (circuit supervisors) ----------
VISIT_PURPOSES = ("Routine monitoring", "Classroom observation", "Curriculum support", "Follow-up visit", "Special investigation", "Other")
VISIT_READERS = ("siso",) + DISTRICT_ROLES + REGION_ROLES + NATIONAL_ROLES + ("super_admin",)

class VisitIn(BaseModel):
    school_id: int; visit_date: str; purpose: str = "Routine monitoring"; observations: str = ""; strengths: str = ""; concerns: str = ""; actions: str = ""; follow_up_date: str = ""

def check_visit(b):
    for label, v in (("Visit date", b.visit_date), ("Follow-up date", b.follow_up_date)):
        if v:
            try: date.fromisoformat(v)
            except ValueError: raise HTTPException(422, f"{label} must look like 2027-03-31")
    if not b.visit_date: raise HTTPException(422, "Enter the visit date")
    if b.visit_date > (today_date() + timedelta(days=1)).isoformat(): raise HTTPException(422, "The visit date cannot be in the future")
    if b.purpose not in VISIT_PURPOSES: raise HTTPException(422, "Choose the purpose of the visit from the list")
    if max(len(b.observations), len(b.strengths), len(b.concerns), len(b.actions)) > 2000: raise HTTPException(422, "Each box can hold up to 2000 characters")
    if not (b.observations.strip() or b.strengths.strip() or b.concerns.strip() or b.actions.strip()): raise HTTPException(422, "Write at least one note about the visit")

def visit_row(s, v, names=None):
    sc = s.get(School, v.school_id); who = s.get(User, v.siso_id) if v.siso_id else None
    return dict(id=v.id, school_id=v.school_id, school=sc.name if sc else "", supervisor=(who.name or who.email) if who else "", visit_date=v.visit_date, purpose=v.purpose, observations=v.observations or "", strengths=v.strengths or "",
                concerns=v.concerns or "", actions=v.actions or "", follow_up_date=v.follow_up_date or "", status=v.status, school_response=v.school_response or "", responded_by=v.responded_by or "", updated=v.updated or v.created)

@app.get("/visits/schools")
def visit_schools(u: User = Depends(require("siso")), s: Session = Depends(db)):
    return dict(schools=[dict(id=x.id, name=x.name) for x in sorted(scope_schools(s, u), key=lambda z: z.name or "")], purposes=list(VISIT_PURPOSES))

@app.post("/visits")
def add_visit(b: VisitIn, u: User = Depends(require("siso")), s: Session = Depends(db)):
    if b.school_id not in {x.id for x in scope_schools(s, u)}: raise HTTPException(403, "That school is not in your circuit")
    check_visit(b); v = SchoolVisit(school_id=b.school_id, siso_id=u.id, created=now_iso(), updated=now_iso(), status="open" if (b.actions.strip() or b.follow_up_date) else "closed")
    v.visit_date, v.purpose, v.observations, v.strengths, v.concerns, v.actions, v.follow_up_date = b.visit_date, b.purpose, b.observations.strip(), b.strengths.strip(), b.concerns.strip(), b.actions.strip(), b.follow_up_date
    s.add(v); s.commit(); return visit_row(s, v)

def visit_of(s, u, vid, mine=True):
    v = s.get(SchoolVisit, vid)
    if not v: raise HTTPException(404, "Visit record not found")
    if mine and v.siso_id != u.id: raise HTTPException(403, "Only the supervisor who wrote this record can change it")
    return v

@app.put("/visits/{visit_id}")
def edit_visit(visit_id: int, b: VisitIn, u: User = Depends(require("siso")), s: Session = Depends(db)):
    v = visit_of(s, u, visit_id)
    if b.school_id != v.school_id: raise HTTPException(422, "A visit cannot be moved to another school")
    check_visit(b); v.visit_date, v.purpose, v.observations, v.strengths, v.concerns, v.actions, v.follow_up_date = b.visit_date, b.purpose, b.observations.strip(), b.strengths.strip(), b.concerns.strip(), b.actions.strip(), b.follow_up_date
    v.updated = now_iso(); s.commit(); return visit_row(s, v)

class VisitStatus(BaseModel):
    status: str
@app.put("/visits/{visit_id}/status")
def set_visit_status(visit_id: int, b: VisitStatus, u: User = Depends(require("siso")), s: Session = Depends(db)):
    v = visit_of(s, u, visit_id)
    if b.status not in ("open", "closed"): raise HTTPException(422, "Status must be open or closed")
    v.status = b.status; v.updated = now_iso(); s.commit(); return visit_row(s, v)

@app.delete("/visits/{visit_id}")
def delete_visit(visit_id: int, u: User = Depends(require("siso")), s: Session = Depends(db)):
    v = visit_of(s, u, visit_id); s.delete(v); s.commit(); return {"ok": True}

@app.get("/visits")
def list_visits(school_id: int = 0, u: User = Depends(require(*VISIT_READERS)), s: Session = Depends(db)):
    ids = {x.id for x in scope_schools(s, u)}
    q = s.query(SchoolVisit).filter(SchoolVisit.school_id.in_(ids or {0}))
    if u.role == "siso": q = q.filter(SchoolVisit.siso_id == u.id)
    if school_id:
        if school_id not in ids: raise HTTPException(403, "That school is not in your area")
        q = q.filter(SchoolVisit.school_id == school_id)
    return [visit_row(s, v) for v in q.order_by(SchoolVisit.visit_date.desc(), SchoolVisit.id.desc()).limit(300)]

@app.get("/school/visits")
def my_school_visits(u: User = Depends(require("admin")), s: Session = Depends(db)):
    return [visit_row(s, v) for v in s.query(SchoolVisit).filter_by(school_id=u.school_id).order_by(SchoolVisit.visit_date.desc(), SchoolVisit.id.desc())]

class VisitResponse(BaseModel):
    response: str
@app.put("/school/visits/{visit_id}/response")
def respond_to_visit(visit_id: int, b: VisitResponse, u: User = Depends(require("admin")), s: Session = Depends(db)):
    v = visit_of(s, u, visit_id, mine=False)
    if v.school_id != u.school_id: raise HTTPException(404, "Visit record not found")
    if len(b.response) > 1500: raise HTTPException(422, "Keep the response under 1500 characters")
    v.school_response = b.response.strip(); v.responded_by = u.name or u.email; v.updated = now_iso(); s.commit(); return visit_row(s, v)

# ---------- School fees ----------
FEE_METHODS = ("cash", "momo", "bank", "cheque")

def valid_year(y): return bool(re.fullmatch(r"\d{4}/\d{4}", y or "")) and int(y[5:]) == int(y[:4]) + 1

def period_now(s, school_id):
    tp = term_progress(s, school_id); return (tp["year"], tp["term"]) if tp else ("", 0)

class FeeIn(BaseModel):
    name: str; amount: float; class_name: str = ""; academic_year: str; term: int
@app.get("/fees/items")
def fee_items(year: str = "", term: int = 0, u: User = Depends(require("admin")), s: Session = Depends(db)):
    q = s.query(FeeItem).filter_by(school_id=u.school_id)
    if year: q = q.filter(FeeItem.academic_year == year)
    if term: q = q.filter(FeeItem.term == term)
    cy, ct = period_now(s, u.school_id)
    return dict(items=[dict(id=x.id, name=x.name, amount=x.amount, class_name=x.class_name or "", academic_year=x.academic_year, term=x.term) for x in q.order_by(FeeItem.academic_year.desc(), FeeItem.term.desc(), FeeItem.class_name, FeeItem.name)], current=dict(year=cy, term=ct))
@app.post("/fees/items")
def add_fee_item(b: FeeIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    name = b.name.strip()
    if not name or len(name) > 80: raise HTTPException(422, "Give the fee a short name, such as Tuition")
    if not 0 < b.amount <= 1_000_000: raise HTTPException(422, "Enter an amount in cedis, above 0")
    if not valid_year(b.academic_year): raise HTTPException(422, "Academic year must look like 2026/2027")
    if b.term not in (1, 2, 3): raise HTTPException(422, "Term must be 1, 2 or 3")
    if b.class_name and b.class_name not in school_classes(s, u.school_id) and b.class_name not in STD_CLASSES: raise HTTPException(422, "Choose one of your classes, or leave it for all classes")
    if s.query(FeeItem).filter_by(school_id=u.school_id, name=name, class_name=b.class_name, academic_year=b.academic_year, term=b.term).first(): raise HTTPException(409, "That fee is already set for the same class and term")
    x = FeeItem(school_id=u.school_id, name=name, amount=round(b.amount, 2), class_name=b.class_name, academic_year=b.academic_year, term=b.term); s.add(x); s.commit(); return dict(id=x.id)
@app.delete("/fees/items/{item_id}")
def delete_fee_item(item_id: int, u: User = Depends(require("admin")), s: Session = Depends(db)):
    x = s.get(FeeItem, item_id)
    if not x or x.school_id != u.school_id: raise HTTPException(404, "Fee not found")
    s.delete(x); s.commit(); return {"ok": True}

def fee_dicts(s, school_id):
    return [dict(name=x.name, amount=x.amount or 0, class_name=x.class_name or "", academic_year=x.academic_year, term=x.term) for x in s.query(FeeItem).filter_by(school_id=school_id)]
def pay_dicts(s, school_id, student_id=None):
    q = s.query(Payment).filter_by(school_id=school_id)
    if student_id: q = q.filter_by(student_id=student_id)
    out = {}
    for p in q: out.setdefault(p.student_id, []).append(dict(id=p.id, amount=p.amount or 0, status=p.status, academic_year=p.academic_year or "", term=p.term or 0, method=p.method, reference=p.reference or "", paid_on=p.paid_on or "", note=p.note or ""))
    return out
def ledger_for(items, pays, st, year="", term=0):
    c = feesmod.charged(items, st.class_name, year, term); p = feesmod.paid(pays.get(st.id, []), year, term); return dict(charged=c, paid=p, balance=round(c - p, 2))

class PayIn(BaseModel):
    student_id: int; amount: float; method: str = "cash"; reference: str = ""; paid_on: str = ""; academic_year: str = ""; term: int = 0; note: str = ""
def payment_row(p, st=None):
    return dict(id=p.id, receipt_no=feesmod.receipt_no(p.id), student_id=p.student_id, learner=st.name if st else "", class_name=st.class_name if st else "", amount=p.amount, method=p.method, reference=p.reference or "", paid_on=p.paid_on, academic_year=p.academic_year or "", term=p.term or 0, status=p.status, note=p.note or "")

@app.post("/fees/payments")
def record_payment(b: PayIn, u: User = Depends(require("admin")), s: Session = Depends(db)):
    st = s.get(Student, b.student_id)
    if not st or st.school_id != u.school_id: raise HTTPException(404, "Learner not found")
    if not 0 < b.amount <= 1_000_000: raise HTTPException(422, "Enter the amount paid in cedis, above 0")
    if b.method not in FEE_METHODS: raise HTTPException(422, "Method must be one of: " + ", ".join(FEE_METHODS))
    ref = b.reference.strip()[:60]
    if ref and s.query(Payment).filter(Payment.school_id == u.school_id, Payment.reference == ref, Payment.status != "voided").first(): raise HTTPException(409, "A payment with that reference is already recorded")
    day = b.paid_on or today_date().isoformat()
    try: date.fromisoformat(day)
    except ValueError: raise HTTPException(422, "Date must look like 2027-01-15")
    year, term = (b.academic_year, b.term) if b.academic_year or b.term else period_now(s, u.school_id)
    if year and not valid_year(year): raise HTTPException(422, "Academic year must look like 2026/2027")
    if term not in (0, 1, 2, 3): raise HTTPException(422, "Term must be 1, 2 or 3")
    p = Payment(school_id=u.school_id, student_id=st.id, amount=round(b.amount, 2), method=b.method, reference=ref, paid_on=day, academic_year=year, term=term, note=b.note.strip()[:200], status="confirmed", recorded_by=u.id, created=now_iso())
    s.add(p); s.commit()
    bal = ledger_for(fee_dicts(s, u.school_id), pay_dicts(s, u.school_id, st.id), st)["balance"]
    return dict(payment=payment_row(p, st), balance_after=bal)

@app.get("/fees/payments")
def list_payments(student_id: int = 0, limit: int = 100, u: User = Depends(require("admin")), s: Session = Depends(db)):
    q = s.query(Payment).filter_by(school_id=u.school_id)
    if student_id: q = q.filter_by(student_id=student_id)
    studs = {x.id: x for x in s.query(Student).filter_by(school_id=u.school_id)}
    return [payment_row(p, studs.get(p.student_id)) for p in q.order_by(Payment.id.desc()).limit(max(1, min(limit, 500)))]

@app.put("/fees/payments/{payment_id}/void")
def void_payment(payment_id: int, u: User = Depends(require("admin")), s: Session = Depends(db)):
    p = s.get(Payment, payment_id)
    if not p or p.school_id != u.school_id: raise HTTPException(404, "Payment not found")
    p.status = "voided"; s.commit(); return {"ok": True}

def fee_summary(s, school_id, year, term):
    items, pays = fee_dicts(s, school_id), pay_dicts(s, school_id); studs = s.query(Student).filter_by(school_id=school_id).all()
    by_class, arrears = {}, []
    for st in studs:
        L = ledger_for(items, pays, st, year, term); c = by_class.setdefault(st.class_name, dict(class_name=st.class_name, learners=0, charged=0.0, paid=0.0, outstanding=0.0))
        c["learners"] += 1; c["charged"] += L["charged"]; c["paid"] += L["paid"]; c["outstanding"] += max(0, L["balance"])
        if L["balance"] > 0.004: arrears.append(dict(student_id=st.id, name=st.name, admission_no=st.admission_no, class_name=st.class_name, charged=L["charged"], paid=L["paid"], balance=L["balance"], guardian=st.guardian_name or "", contact=st.guardian_contact or ""))
    rows = sorted(by_class.values(), key=lambda r: cls_key(r["class_name"]))
    for r in rows:
        for k in ("charged", "paid", "outstanding"): r[k] = round(r[k], 2)
        r["rate"] = round(r["paid"] / r["charged"] * 100, 1) if r["charged"] else None
    tc, tp_ = round(sum(r["charged"] for r in rows), 2), round(sum(r["paid"] for r in rows), 2)
    return dict(year=year, term=term, totals=dict(charged=tc, paid=tp_, outstanding=round(sum(r["outstanding"] for r in rows), 2), rate=round(tp_ / tc * 100, 1) if tc else None, learners=len(studs), in_arrears=len(arrears)),
                by_class=rows, arrears=sorted(arrears, key=lambda r: -r["balance"]))

@app.get("/fees/summary")
def fees_summary(year: str = "", term: int = 0, u: User = Depends(require("admin")), s: Session = Depends(db)):
    d = fee_summary(s, u.school_id, year, term); d["arrears"] = d["arrears"][:300]
    d["periods"] = sorted({(x.academic_year, x.term) for x in s.query(FeeItem).filter_by(school_id=u.school_id)}, reverse=True); d["periods"] = [dict(year=y, term=t, label=f"Term {t}, {y}") for y, t in d["periods"]]
    d["payments_ready"] = bool(os.getenv("PAYSTACK_SECRET_KEY")); return d

@app.get("/fees/arrears.csv")
def fees_arrears_csv(year: str = "", term: int = 0, u: User = Depends(require("admin")), s: Session = Depends(db)):
    import csv, io
    d = fee_summary(s, u.school_id, year, term); out = io.StringIO(); w = csv.writer(out)
    w.writerow(["admission_no", "name", "class_name", "charged_ghs", "paid_ghs", "balance_ghs", "guardian", "guardian_contact"])
    for r in d["arrears"]: w.writerow([r["admission_no"], r["name"], r["class_name"], r["charged"], r["paid"], r["balance"], r["guardian"], r["contact"]])
    return Response("\ufeff" + out.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="fee-arrears.csv"', "Cache-Control": "no-store"})

@app.get("/fees/receipt/{payment_id}.pdf")
def fee_receipt(payment_id: int, u: User = Depends(require("admin", "parent", "student")), s: Session = Depends(db)):
    p = s.get(Payment, payment_id)
    if not p or p.school_id != u.school_id or p.status != "confirmed": raise HTTPException(404, "Receipt not found")
    st = s.get(Student, p.student_id)
    if u.role in ("parent", "student") and st.id not in [x.id for x in allowed_students(u, s)]: raise HTTPException(403, "Not allowed")
    bal = ledger_for(fee_dicts(s, u.school_id), pay_dicts(s, u.school_id, st.id), st)["balance"]
    pdf = feesmod.receipt_pdf(s.get(School, u.school_id).name, dict(name=st.name, admission_no=st.admission_no, class_name=st.class_name), payment_row(p, st), max(0, bal), os.path.join(os.path.dirname(__file__), "assets"))
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="receipt-{feesmod.receipt_no(p.id)}.pdf"', "Cache-Control": "no-store"})

@app.get("/fees/my")
def my_fees(u: User = Depends(require("parent", "student")), s: Session = Depends(db)):
    items, pays = fee_dicts(s, u.school_id), pay_dicts(s, u.school_id); out = []
    for st in allowed_students(u, s):
        L = ledger_for(items, pays, st); lines = [i for i in items if feesmod.applies(i["class_name"], st.class_name)]
        out.append(dict(student_id=st.id, name=st.name, class_name=st.class_name, **L, items=sorted(lines, key=lambda i: (i["academic_year"], i["term"]), reverse=True)[:30],
                        payments=[dict(p, receipt_no=feesmod.receipt_no(p["id"])) for p in sorted(pays.get(st.id, []), key=lambda p: -p["id"])[:20]]))
    return dict(children=out, online=bool(os.getenv("PAYSTACK_SECRET_KEY")))

class FeeSettings(BaseModel):
    paystack_subaccount: str = ""
def setting(s, school_id, key):
    x = s.query(SchoolSetting).filter_by(school_id=school_id, key=key).first(); return x.value if x else ""
@app.get("/fees/settings")
def get_fee_settings(u: User = Depends(require("admin")), s: Session = Depends(db)):
    return dict(paystack_subaccount=setting(s, u.school_id, "paystack_subaccount"), online_enabled=bool(os.getenv("PAYSTACK_SECRET_KEY")))
@app.put("/fees/settings")
def put_fee_settings(b: FeeSettings, u: User = Depends(require("admin")), s: Session = Depends(db)):
    v = b.paystack_subaccount.strip()
    if v and not re.fullmatch(r"ACCT_[A-Za-z0-9]{6,40}", v): raise HTTPException(422, "A Paystack subaccount code looks like ACCT_xxxxxxxxxx")
    x = s.query(SchoolSetting).filter_by(school_id=u.school_id, key="paystack_subaccount").first()
    if not x: x = SchoolSetting(school_id=u.school_id, key="paystack_subaccount"); s.add(x)
    x.value = v; s.commit(); return {"ok": True}

class OnlinePay(BaseModel):
    student_id: int; amount: float
@app.post("/fees/pay")
def pay_online(b: OnlinePay, u: User = Depends(require("parent", "student")), s: Session = Depends(db)):
    key = os.getenv("PAYSTACK_SECRET_KEY")
    if not key: raise HTTPException(503, "Online payment is not switched on yet. Please pay at the school office.")
    st = s.get(Student, b.student_id)
    if not st or st.id not in [x.id for x in allowed_students(u, s)]: raise HTTPException(403, "Not allowed")
    if "@" not in (u.email or ""): raise HTTPException(422, "Your account needs a real email address to pay online. Ask the school to update it.")
    bal = ledger_for(fee_dicts(s, u.school_id), pay_dicts(s, u.school_id, st.id), st)["balance"]
    if bal <= 0: raise HTTPException(422, f"{st.name} has nothing left to pay")
    if not 1 <= b.amount <= bal + 0.004: raise HTTPException(422, f"Enter an amount from GHS 1 up to the balance of GHS {bal:,.2f}")
    year, term = period_now(s, u.school_id); ref = feesmod.new_reference(u.school_id, st.id)
    p = Payment(school_id=u.school_id, student_id=st.id, amount=round(b.amount, 2), method="momo", reference=ref, paid_on=today_date().isoformat(), academic_year=year, term=term, note="Online (Mobile Money or card)", status="pending", recorded_by=u.id, created=now_iso())
    s.add(p); s.commit()
    base = os.getenv("APP_BASE_URL", "").rstrip("/")
    payload = feesmod.initialize_payload(u.email, p.amount, ref, (base + "/?paid=" + ref) if base else "", setting(s, u.school_id, "paystack_subaccount"), {"school_id": u.school_id, "student_id": st.id})
    try: res = feesmod.paystack_initialize(key, payload)
    except Exception as e:
        p.status = "failed"; s.commit(); log.warning("paystack initialize failed: %s", e); raise HTTPException(502, "The payment service could not be reached. Please try again in a moment.")
    if not res.get("status"): p.status = "failed"; s.commit(); raise HTTPException(502, str(res.get("message") or "The payment could not be started"))
    return dict(authorization_url=res["data"]["authorization_url"], reference=ref)

def confirm_payment(s, p, data):
    if p.status == "confirmed": return True
    if not feesmod.is_success(data, p.amount): return False
    p.status = "confirmed"; p.paid_on = today_date().isoformat(); s.commit(); return True

@app.get("/fees/verify/{reference}")
def verify_online(reference: str, u: User = Depends(require("parent", "student")), s: Session = Depends(db)):
    p = s.query(Payment).filter_by(school_id=u.school_id, reference=reference).first()
    if not p or p.student_id not in [x.id for x in allowed_students(u, s)]: raise HTTPException(404, "Payment not found")
    key = os.getenv("PAYSTACK_SECRET_KEY")
    if p.status == "pending" and key:
        try:
            data = feesmod.paystack_verify(key, reference).get("data") or {}
            if not confirm_payment(s, p, data) and str(data.get("status", "")).lower() in ("failed", "abandoned", "reversed"): p.status = "failed"; s.commit()
        except Exception as e: log.warning("paystack verify failed: %s", e)
    return dict(status=p.status, amount=p.amount, receipt_no=feesmod.receipt_no(p.id) if p.status == "confirmed" else "")

@app.post("/webhooks/paystack", include_in_schema=False)
async def paystack_webhook(request: Request, s: Session = Depends(db)):
    raw = await request.body()
    if not feesmod.verify_signature(os.getenv("PAYSTACK_SECRET_KEY", ""), raw, request.headers.get("x-paystack-signature", "")): raise HTTPException(401, "Bad signature")
    try: ev = __import__("json").loads(raw)
    except ValueError: raise HTTPException(400, "Bad body")
    if ev.get("event") == "charge.success":
        data = ev.get("data") or {}; p = s.query(Payment).filter_by(reference=str(data.get("reference", ""))).first()
        if p: confirm_payment(s, p, data)
    return {"ok": True}

# ---------- Setup checklist ----------
@app.get("/setup/progress")
def setup_progress(u: User = Depends(require("admin")), s: Session = Depends(db)):
    sid = u.school_id; sc = s.get(School, sid)
    has = lambda q: q.first() is not None
    terms = any(x.start_date and x.weeks for x in s.query(TermDate).filter_by(school_id=sid))
    steps = [
        dict(key="details", title="Add your school's details", hint="The headteacher's name and the address appear on every report card.", done=bool((sc.head_name or "").strip() and (sc.address or "").strip()), go="setup"),
        dict(key="terms", title="Set this term's dates", hint="Term dates drive attendance, registers and the SMC summary.", done=terms, go="setup"),
        dict(key="teachers", title="Add your teachers", hint="One by one, or upload a CSV list.", done=has(s.query(User).filter_by(school_id=sid, role="teacher")), go="teachers"),
        dict(key="assign", title="Give each teacher their classes and subjects", hint="Under Classes & subjects, choose a teacher and tick what they take.", done=has(s.query(TeacherAssignment).filter_by(school_id=sid)), go="classes"),
        dict(key="learners", title="Add your learners", hint="Add them one by one, or upload a CSV list.", done=has(s.query(Student).filter_by(school_id=sid)), go="learners"),
        dict(key="classes", title="Add divisions or extra subjects", hint="Only if you need Basic 4 A and B, or a subject that is not listed.", done=has(s.query(SchoolClass).filter_by(school_id=sid)), go="classes", optional=True),
        dict(key="committee", title="Invite your SMC and PTA", hint="They get a summary of the school, never learner names.", done=has(s.query(User).filter(User.school_id == sid, User.role.in_(COMMITTEE_ROLES))), go="committee", optional=True),
        dict(key="fees", title="Set up school fees", hint="List the fees, record payments and see who owes.", done=has(s.query(FeeItem).filter_by(school_id=sid)), go="fees", optional=True),
        dict(key="sms", title="Switch on parent SMS", hint="Needs an SMS account. Until then messages are only recorded.", done=smsmod.configured(), go="sms", optional=True),
    ]
    req = [x for x in steps if not x.get("optional")]
    return dict(steps=steps, percent=round(sum(x["done"] for x in req) / len(req) * 100), complete=all(x["done"] for x in req))

# smart search
import search
search.install(app, globals())
