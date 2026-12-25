-- Reference schema (PostgreSQL), matching the models in app.py.
-- The app creates tables itself in development and via Alembic in production; this file is for reading and review.

-- Education hierarchy: region > district > circuit > school
CREATE TABLE region   (id SERIAL PRIMARY KEY, name TEXT UNIQUE);
CREATE TABLE district (id SERIAL PRIMARY KEY, name TEXT, region TEXT DEFAULT '', region_id INT REFERENCES region(id));
CREATE TABLE circuit  (id SERIAL PRIMARY KEY, district_id INT REFERENCES district(id), name TEXT, UNIQUE (district_id, name));
CREATE TABLE school (
  id SERIAL PRIMARY KEY, name TEXT,
  school_type TEXT DEFAULT 'basic_full',          -- basic_full | kg_primary | primary_only | jhs_only
  circuit_id INT REFERENCES circuit(id), requested_circuit_id INT,
  jhs_mode TEXT DEFAULT 'stanine',    -- stanine | bands (JHS grading)
  head_name TEXT DEFAULT '', address TEXT DEFAULT '', promotion_mark REAL DEFAULT 40, cat_max REAL DEFAULT 20, brand_color TEXT DEFAULT '#1f3a5f', logo BYTEA);

-- Accounts. school_id is empty for SISO, district, regional, national and platform staff.
CREATE TABLE app_user (
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), email TEXT UNIQUE, password_hash TEXT, name TEXT DEFAULT '',
  role TEXT,   -- headteacher | teacher | parent | student | siso | district_director | district_officer
               -- | regional_director | regional_officer | national_director | national_officer | super_admin
  must_change BOOLEAN DEFAULT FALSE, active BOOLEAN DEFAULT TRUE,
  circuit_id INT, district_id INT, region_id INT);
CREATE TABLE contact (id SERIAL PRIMARY KEY, user_id INT REFERENCES app_user(id), phone TEXT);

-- Students and subjects
CREATE TABLE student (id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), admission_no TEXT, name TEXT, class_name TEXT, photo BYTEA,
  admission_year INT, date_of_birth TEXT,            -- ISO date; age is calculated, never stored
  sex TEXT, health_condition TEXT, home_town TEXT, guardian_name TEXT, guardian_contact TEXT);
CREATE TABLE subject (id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), name TEXT);
CREATE TABLE class_subject (            -- which subjects each class takes
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), class_name TEXT, subject_id INT REFERENCES subject(id),
  optional BOOLEAN DEFAULT FALSE, UNIQUE (school_id, class_name, subject_id));
CREATE TABLE student_subject (          -- optional subjects a student has chosen
  id SERIAL PRIMARY KEY, student_id INT REFERENCES student(id), subject_id INT REFERENCES subject(id), UNIQUE (student_id, subject_id));
CREATE TABLE user_student (id SERIAL PRIMARY KEY, user_id INT REFERENCES app_user(id), student_id INT REFERENCES student(id));  -- parent/student login links

-- Teaching
CREATE TABLE teacher_assignment (       -- subject_id NULL = class teacher (KG/Primary); set = JHS subject teacher
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), user_id INT REFERENCES app_user(id),
  class_name TEXT, subject_id INT REFERENCES subject(id), UNIQUE (school_id, class_name, subject_id));
CREATE TABLE timetable (
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), class_name TEXT, day INT, period INT,
  subject_id INT REFERENCES subject(id), teacher_id INT REFERENCES app_user(id), UNIQUE (school_id, class_name, day, period));

-- Assessment (three terms per academic year)
CREATE TABLE exam (
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), name TEXT,
  term INT DEFAULT 1,                   -- 1, 2 or 3
  date TEXT DEFAULT '', academic_year TEXT DEFAULT '',   -- e.g. 2026/2027
  kind TEXT DEFAULT 'exam');                               -- group_work | class_test | project (CAT 1-12) or exam
CREATE TABLE exam_result (
  id SERIAL PRIMARY KEY, exam_id INT REFERENCES exam(id), student_id INT REFERENCES student(id), subject_id INT REFERENCES subject(id),
  marks REAL, max_marks REAL DEFAULT 100, pass_marks REAL DEFAULT 40, is_absent BOOLEAN DEFAULT FALSE,
  UNIQUE (exam_id, student_id, subject_id));
CREATE TABLE grade_boundary (id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), min_mark REAL, max_mark REAL, grade TEXT);
CREATE TABLE assessment_weight (   -- optional override of the default 30% SBA / 70% exam; weights add up to 100
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), level TEXT DEFAULT 'all',   -- all | kg | primary | jhs
  kind TEXT, weight REAL, UNIQUE (school_id, level, kind));   -- kind: group_work | class_test | project | exam
CREATE TABLE attendance (id SERIAL PRIMARY KEY, student_id INT REFERENCES student(id), day TEXT, status TEXT, UNIQUE (student_id, day));  -- P | A | L

-- Alerts
CREATE TABLE notification (
  id SERIAL PRIMARY KEY, school_id INT, student_id INT, message TEXT, created TEXT, sent BOOLEAN DEFAULT FALSE, status TEXT DEFAULT '');

-- Report card extras
CREATE TABLE report_remark (id SERIAL PRIMARY KEY, student_id INT REFERENCES student(id), academic_year TEXT, term INT,
  teacher_remark TEXT DEFAULT '', head_remark TEXT DEFAULT '', promotion TEXT DEFAULT '', UNIQUE (student_id, academic_year, term));
CREATE TABLE term_date (id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), academic_year TEXT, term INT,
  closing TEXT DEFAULT '', reopening TEXT DEFAULT '', start_date TEXT DEFAULT '',  -- start_date: ISO first day of term
  weeks INT,                   -- how many weeks the term lasts (set by the headteacher)
  UNIQUE (school_id, academic_year, term));
CREATE TABLE kg_rating (   -- KG observation ratings (no marks): HP | P | AP | D
  id SERIAL PRIMARY KEY, student_id INT REFERENCES student(id), subject_id INT REFERENCES subject(id),
  academic_year TEXT, term INT, level TEXT, note TEXT DEFAULT '', UNIQUE (student_id, subject_id, academic_year, term));
CREATE TABLE sync_op (   -- offline captures already applied (makes re-sending safe)
  id SERIAL PRIMARY KEY, op_id TEXT UNIQUE, user_id INT REFERENCES app_user(id), school_id INT REFERENCES school(id),
  op_type TEXT, status TEXT, detail TEXT DEFAULT '', captured_at TEXT DEFAULT '', received_at TEXT DEFAULT '');
CREATE TABLE teacher_attendance (   -- marked by the headteacher; a teacher sees own rows only after the term ends
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), teacher_id INT REFERENCES app_user(id), academic_year TEXT, term INT,
  day TEXT, status TEXT,                       -- P present | L late | A absent
  permission BOOLEAN, reason TEXT DEFAULT '',  -- permission is set only when absent
  letter BYTEA, letter_name TEXT DEFAULT '', letter_type TEXT DEFAULT '',   -- permission letter (PDF, PNG or JPEG, max 2 MB)
  marked_by INT REFERENCES app_user(id), UNIQUE (teacher_id, day));
CREATE TABLE school_day (   -- days school is closed; no attendance is taken and they are left out of expected days
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), day TEXT, kind TEXT,   -- kind: holiday | strike
  note TEXT DEFAULT '', UNIQUE (school_id, day));
CREATE TABLE class_teacher (   -- JHS: the teacher designated to mark and close the class register (KG/primary use the whole-class assignment)
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), class_name TEXT, user_id INT REFERENCES app_user(id), UNIQUE (school_id, class_name));
CREATE TABLE class_register (   -- a day's register, closed by the class teacher
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), class_name TEXT, day TEXT, closed_by INT REFERENCES app_user(id), closed_at TEXT, UNIQUE (school_id, class_name, day));
CREATE TABLE term_register (   -- the term's register, closed at the end of term
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), class_name TEXT, academic_year TEXT, term INT, days_open INT,
  closed_by INT REFERENCES app_user(id), closed_at TEXT, boys_on_roll INT, girls_on_roll INT, boys_attendances INT, girls_attendances INT,
  UNIQUE (school_id, class_name, academic_year, term));
CREATE TABLE month_register (   -- the month's register, closed by the class teacher; totals saved at closing
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), class_name TEXT, month TEXT, days_open INT,
  closed_by INT REFERENCES app_user(id), closed_at TEXT, boys_on_roll INT, girls_on_roll INT, boys_attendances INT, girls_attendances INT, UNIQUE (school_id, class_name, month));
CREATE TABLE document_folder (   -- folders for school documents, up to 3 levels deep
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), name TEXT, parent_id INT REFERENCES document_folder(id),
  default_audience TEXT DEFAULT 'staff', created_by INT REFERENCES app_user(id), created_at TEXT);
CREATE TABLE school_document (   -- documents the headteacher uploads, shown by name
  id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), name TEXT, category TEXT DEFAULT 'Other', description TEXT DEFAULT '',
  audience TEXT DEFAULT 'staff',                -- head | staff | all
  folder_id INT REFERENCES document_folder(id),
  filename TEXT DEFAULT '', content_type TEXT, ext TEXT, size INT, data BYTEA, uploaded_by INT REFERENCES app_user(id), uploaded_at TEXT);

CREATE TABLE school_class (id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), name TEXT NOT NULL, base TEXT NOT NULL, UNIQUE (school_id, name));

CREATE TABLE improvement_goal (id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), title TEXT NOT NULL, target TEXT, owner TEXT, due TEXT, status TEXT, progress INT, notes TEXT, review TEXT, reviewed_by TEXT, updated TEXT);

CREATE TABLE sms_log (id SERIAL PRIMARY KEY, school_id INT, student_id INT, to_number TEXT, kind TEXT, message TEXT, status TEXT, detail TEXT, created TEXT);
CREATE TABLE fee_item (id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), name TEXT, amount FLOAT, class_name TEXT, academic_year TEXT, term INT);
CREATE TABLE fee_payment (id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), student_id INT REFERENCES student(id), amount FLOAT, method TEXT, reference TEXT, paid_on TEXT, academic_year TEXT, term INT, note TEXT, status TEXT, recorded_by INT, created TEXT);
CREATE TABLE school_setting (id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), key TEXT, value TEXT, UNIQUE (school_id, key));
CREATE TABLE school_visit (id SERIAL PRIMARY KEY, school_id INT REFERENCES school(id), siso_id INT REFERENCES app_user(id), visit_date TEXT, purpose TEXT, observations TEXT, strengths TEXT, concerns TEXT, actions TEXT, follow_up_date TEXT, status TEXT, school_response TEXT, responded_by TEXT, created TEXT, updated TEXT);
