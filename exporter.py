"""A school's own copy of its data: a ZIP of CSV files. Teacher password hashes are never included."""
import io, csv, zipfile, datetime as dt

README = ("This is a copy of your school's data from Lumina, made on {when}.\n\nEach .csv file opens in Excel or Google Sheets. "
          "Keep this ZIP somewhere safe, such as a flash disk kept by the headteacher and a copy in your email.\nPasswords are not included.\n\nFiles:\n{files}\n")

def build_zip(tables, when=None):
    """tables: {file name: (header list, list of rows)} -> ZIP bytes."""
    when = when or dt.datetime.utcnow().strftime("%d %B %Y %H:%M UTC")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, (head, rows) in tables.items():
            out = io.StringIO(); w = csv.writer(out); w.writerow(head)
            for r in rows: w.writerow(["" if v is None else v for v in r])
            z.writestr(name, "\ufeff" + out.getvalue())
        z.writestr("READ-ME.txt", README.format(when=when, files="\n".join(f"- {n} ({len(r)} rows)" for n, (h, r) in tables.items())))
    return buf.getvalue()
