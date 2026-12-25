"""Rules for school documents: which files are accepted and what they are. No web framework needed."""
import io, re, zipfile

MAX_BYTES = 10_000_000
SCHOOL_QUOTA = 300_000_000
CATEGORIES = ("Policy", "Circular", "Timetable", "Form", "Syllabus or scheme of work", "Report", "Minutes", "Certificate", "Other")
AUDIENCES = {"head": "Headteacher only", "staff": "Headteacher and teachers", "all": "Everyone (including parents and learners)", "committee": "School Management Committee and PTA"}

OOXML = {"docx": ("word/", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
         "xlsx": ("xl/", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
         "pptx": ("ppt/", "application/vnd.openxmlformats-officedocument.presentationml.presentation")}
OLE = {"doc": "application/msword", "xls": "application/vnd.ms-excel", "ppt": "application/vnd.ms-powerpoint"}

def sniff(filename, raw):
    """(content type, extension) judged from the file's contents, or None if it is not an accepted document."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if raw.startswith(b"%PDF"): return "application/pdf", "pdf"
    if raw.startswith(b"\x89PNG"): return "image/png", "png"
    if raw.startswith(b"\xff\xd8"): return "image/jpeg", "jpg"
    if raw.startswith(b"PK\x03\x04") and ext in OOXML:
        try:
            names = zipfile.ZipFile(io.BytesIO(raw)).namelist()
            if "[Content_Types].xml" in names and any(n.startswith(OOXML[ext][0]) for n in names): return OOXML[ext][1], ext
        except zipfile.BadZipFile: return None
    if raw.startswith(b"\xd0\xcf\x11\xe0") and ext in OLE: return OLE[ext], ext
    return None

def download_name(title, ext):
    """A safe file name built from the document's name, e.g. 'Staff Code of Conduct.pdf'."""
    base = re.sub(r"[^\w\- ().]", "", title, flags=re.UNICODE).strip()[:80] or "document"
    return f"{base}.{ext}"

def inline(content_type): return content_type == "application/pdf" or content_type.startswith("image/")
