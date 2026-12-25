# Lumina: School Management System (Ghana basic schools)
Developed by **MarKon Digital**.

## Develop
```
pip install -r requirements.txt
pytest
uvicorn app:app --reload      # dashboard at /, API docs at /docs
```

## Production (Docker, PostgreSQL, automatic HTTPS)
1. Copy `.env.example` to `.env`; set DOMAIN, DB_PASSWORD and a 32+ character SECRET_KEY.
2. `docker compose up -d --build`
3. First time: `docker compose exec web alembic revision --autogenerate -m "initial"` then `docker compose exec web alembic upgrade head`.
   After every model change, repeat the revision and upgrade commands.
4. Back up the `dbdata` volume regularly.

The app refuses to start in production with a missing or short SECRET_KEY. Login is limited to 5 failed attempts per 15 minutes per account and per IP.
The limiter is in memory, so run a single web process or move it to Redis.

## Roles and visibility
| Role | Sees |
|---|---|
| Teacher | Only the classes/subjects assigned to them |
| Headteacher | Full records of their own school |
| SISO | School-level summaries for schools in their circuit |
| District director / officer | Summaries for every circuit and school in the district |
| Regional director / officer | Summaries for every district, circuit and school in the region |
| National director / officer | Summaries for every region, district and school; can create regions and districts |
| Platform admin (`super_admin`) | Everything; creates districts, circuits and the first district director |

Create the first platform admin by setting `SUPERADMIN_EMAIL` and `SUPERADMIN_PASSWORD` before first start (the password must be changed at first login).
A school picks its circuit when registering; the district approves the request at `POST /district/schools/{id}/approve`.

## How schools, SISOs and districts connect
Schools and SISOs type their region, district and circuit when they sign up (names are matched ignoring case and extra spaces, so everyone typing the same circuit lands in the same one).
A school appears under its circuit's SISO immediately, and through the circuit under its district and region. There is no approval step.
Officers above the SISO (district, regional, national) are created by the level above them; they see whichever districts and circuits match their assigned district or region.
A district director, regional director or national director can deactivate a SISO with `PUT /users/{id}/active`.

## Grading
- **Class assessment (NaCCA):** each term has four class assessment tasks (CAT): group work (end of week 4), class test (end of week 8), group work (end of week 11 or 12) and a project. Terms 2 and 3 use CAT 5-8 and CAT 9-12. Teachers enter them on the "Class score" screen, each task out of its own maximum (default 20, set under Report setup). Their total is scaled to the class-score share, 30% by default; the end-of-term exam supplies the other 70%.
- **Levels of proficiency (default grade bands):** HP 80% and above, P 66-79%, AP 50-65%, D 49% and below (NaCCA assessment framework). A school can replace them with `PUT /grading-scale`.
- **KG:** assessed by observation, not marks. Teachers rate each learning area HP, P, AP or D with a short note on the "KG ratings" screen.
- **JHS (Basic 7-9):** graded on the WAEC stanine scale 1-9, relative to the class (top 4%, next 7%, 12%, 17%, 20%, 17%, 12%, 7%, bottom 4%). The aggregate is the four core subjects (English Language, Mathematics, Integrated Science, Social Studies) plus the best two other subjects; 6 is best and 54 is worst. See `GET /terms/stanine`. Switch back to letter bands with `PUT /grading-mode`.
- **Primary:** NaCCA levels of proficiency by default, or your own bands (`PUT /grading-scale`).

Students marked absent from an exam score zero in that subject's final mark but are left out of the stanine comparison and show no stanine for it.

## Report card setup
Headteacher: set name, address, logo and the annual-average pass mark for promotion (default 40%) under "Report setup", plus each term's closing and reopening dates.
Teachers add a remark for pupils in their classes; only the headteacher writes the headteacher's remark or overrides the promotion decision. Term 3 cards include an annual summary and promotion line.
KG cards show each learning area's level and the teacher's observation instead of marks.

## Class assessment reminders
Set each term's first day under Report setup > Term dates. The Class score screen then lists CAT 1-4 (or 5-8, 9-12) with due dates: end of week 4, end of week 8 and end of week 11 (window to week 12). The project (CAT 4, 8, 12) has no fixed week. Teachers see overdue and due-soon tasks for their own classes; the headteacher sees the whole school. A class-subject counts as done once any marks are saved for that task.
NaCCA's framework does not fix a maximum mark for each task. The default is 20 (Report setup); use the same maximum for all four tasks so each counts equally.

## Offline mode
1. While online, log in and press "Download for offline use". This stores the teacher's classes, learners, learning areas and already-saved marks on the device for the chosen year and term.
2. With no internet (or after pressing "Work offline"), the Class score, KG ratings and Attendance screens work from that copy. Saves go to a queue on the device.
3. When the device is online again and the teacher is logged in, the queue uploads automatically (also every minute, and with "Sync now"). Items are applied in the order captured. Each has a unique id, so sending twice cannot duplicate data.
4. Items the server refuses (for example a mark above the maximum or a class the teacher no longer teaches) stay under "Waiting items" with the reason, and are not retried.
Notes: log in once online before going offline (the login itself needs internet; sessions last 8 hours, so an expired session just means logging in again to upload). The app page is cached by a service worker, which needs HTTPS (or localhost). Offline data is stored unencrypted in the browser, so use a personal or school device and use "Discard" on anything you no longer need. If two people change the same mark, the later sync wins. Exam marks, report cards, analysis and admin screens need internet.

## Bar graph of subjects
Every term report card and exam report card has a bar graph of the learner's score (%) in each subject, beside the class average. On screen, "Report cards" > "View bar graph" shows the same chart (`GET /terms/report-data/{student_id}`). KG learners have no scores, so they get no chart.

## Report card banner
The header is a banner in the school's colour (Report setup, default navy) with the logo, school name, address and the term. Text turns dark automatically on light colours. The learner's name, admission number, class and photo sit in a panel below it.

## One page
Every report card is fitted to a single A4 page. If a learner has many subjects or long remarks, the whole card shrinks slightly to fit (remarks are limited to 300 characters).

## School crest
Upload the crest under Report setup (PNG or JPEG, max 500 KB). It sits in a white box at the top left of the banner on every report card. With no crest the box stays blank, so a school can stick or stamp one on after printing. `PUT /school/crest` uploads, `DELETE /school/crest` removes.

## Learner details
Each learner has: admission year, admission number, name, class, date of birth, sex, health condition (write "None" if none), home town, name of guardian and contact of guardian. Age is calculated from the date of birth (years and months) and is never stored, so it stays correct.
- Enter learners on the Learners screen. When you press Save, the learner's full details card appears, with the age. The table below lists everyone with counts of boys, girls and average age, and highlights anyone with missing details.
- Dates may be typed as 2015-03-27 or 27/03/2015. Guardian contact must be a 10-digit number (0240000000 or +233240000000). Admission year cannot be before the year of birth.
- CSV upload accepts the same columns (see the template). Older files with only admission_no, name and class_name still work, and those learners show as incomplete.
- The report card shows sex and age. Health condition and guardian details are not printed on report cards.
- Teachers can add and edit learners in their own classes; only the headteacher can change an admission number or class.

## Starting with an empty database
`python reset_db.py` deletes all data after you type DELETE. For the default SQLite file (`school.db`) it removes the file, and the app creates fresh empty tables on the next start. For PostgreSQL it drops every table, then run `alembic upgrade head`. It refuses to run when ENV=production unless you add `--allow-production`.

## Predictions
- **Performance forecast** (Predictions tab; `/predict/learner/{id}`, `/predict/class`, `/predict/accuracy`): for every learner and subject the system predicts the score 1 to 3 terms ahead, with a range that should contain about 8 in 10 results. It tries five simple methods (repeat the last score, the learner's average, smoothed score, class average, and a damped trend pulled toward the class average), tests each on the school's own past terms, and uses the one with the smallest error. Until there are about 30 past predictions to test on, it uses the damped trend with a wide range and says confidence is low. KG has no scores, so it is excluded.
- **Who may need support:** subjects predicted below the 40% pass mark, or likely to drop sharply, are flagged for the learner and for the class.
- **SHS learning areas** (`/predict/shs/{id}`, `/predict/shs-class`, JHS only): predicted scores are linked to SHS electives by a simple rule table in `shs.py` (edit it to suit you) and ranked against the learning areas in the Ministry of Education and NaCCA SHS guidance (Science, General Arts, Business, Applied Technology, Home Economics, Visual and Performing Arts, Agriculture, Languages, and STEM for designated schools). Learners predicted low in English or Mathematics are pointed to Intervention English/Mathematics. A predicted BECE aggregate (4 core plus best 2, graded against the class) is shown as an estimate with best and worst cases.
- Sex, health and home town are never used. Interests, career goals and which areas the school offers are not known to the system, so suggestions are for a counsellor to discuss with the learner and guardian. Attendance is shown beside predictions but is not part of the calculation.

## Teachers' attendance
- **Setup:** the headteacher enters each term's start date and number of weeks (1 to 20) under Report setup > Term dates. The term ends on the last day of the final week.
- **Marking:** on the Staff attendance screen the headteacher picks a school day (Monday to Friday, not in the future, inside the term) and marks each teacher Present, Late or Absent. For an absence the headteacher must say whether the teacher had permission, and may add a reason. A permission letter (PDF, PNG or JPEG, max 2 MB) can be attached to an absence marked as having permission, and can be replaced or removed. Correcting an absence to Present clears the permission details and the letter.
- **Summary:** the term summary shows days marked against expected school days (weeks x 5), present, late, absent with and without permission, and the attendance percentage out of days marked.
- **Privacy:** teachers cannot mark or see anyone's attendance. The My attendance screen shows a teacher only their own record, and only for terms that have ended. Until then it shows when the record will be released. Their letters are also locked until then. The release date comes from the weeks the headteacher set, so it cannot be bypassed from the browser.

## Holidays and strikes
On the School calendar screen the headteacher marks a single day or a range as a **holiday**, a **mid-term break** or an **industrial strike**, with an optional note. Weekends in a range are skipped. Marked days:
- show on both attendance screens in a Monday to Friday strip (green for a holiday, orange for a mid-term break, red for a strike, with the note), and a banner on the chosen day;
- cannot be marked for learners or teachers (the server refuses, including for offline items that sync later);
- are left out of a term's expected school days, so teachers' attendance percentages and the "marked of expected" figures are not penalised.
If attendance was already recorded on a day later marked closed, the headteacher is asked to confirm, and that day's learner and teacher entries are deleted. Teachers can see the calendar but cannot change it. The offline download includes the closed days so the strip works without internet.

## Class teachers and registers
- **KG and primary:** each class has one class teacher, the teacher assigned to the whole class, permanently. A class cannot have two, and a teacher can be assigned to one KG or primary class only.
- **JHS:** subject teachers teach their subjects, and the headteacher also designates one of the class's subject teachers as its class teacher (Teachers > Class teachers). A teacher can be class teacher of one class. If a teacher stops teaching in a class, the designation is removed.
- **Marking registers:** only the class teacher (and the headteacher) can mark learner attendance for a class. Subject teachers in JHS cannot.
- **Closing registers:** when every learner is marked, the class teacher closes the day's register. After that the teacher can no longer change it; the headteacher can correct it or reopen it with a reason. At the end of the term the class teacher closes the term register, which needs the term to be over and every school day's register closed (days without school must be marked on the School calendar). The term summary gives each learner's times present out of the times school opened.
- **Report cards:** attendance shows the term's days, for example "93.8% (61 of 65 days)".
- Closing a register also works offline; it is sent when the device syncs.

## Register totals: days attended, boys and girls
- Learners must be registered as **Male or Female** (a drop-down on the Learners form; CSV column `sex`). A register cannot be closed until every learner in the class has one, so the boys' and girls' totals always add up.
- **Days attended** = days marked Present or Late. For any **week** (Attendance > Week totals), **month** (Month totals) or the **term** (Term summary) the register shows each learner's days attended, the boys' total and the girls' total separately (with how many boys and girls are on roll), and the average daily attendance. Holidays and strikes are not counted as days school opened.
- Closing a day shows that week's totals so far. The class teacher closes the **month register** after every school day in the month has a closed register, and the **term register** at the end of term; the boys' and girls' totals are saved when each is closed. The term summary also lists the totals week by week and month by month. The headteacher can reopen a month or term register.

A mid-term break must fall inside a term whose dates are set, so it is always counted within that term's weeks. Like holidays and strikes, its days are not school days: no attendance is taken, and they are left out of expected days.

## School documents
The headteacher uploads documents (Documents tab) under a name such as "Staff Code of Conduct", with a category (Policy, Circular, Timetable, Form, Syllabus or scheme of work, Report, Minutes, Certificate, Other), an optional description, and who may open it: the headteacher only, the headteacher and teachers, or everyone including parents and learners. Names must be unique within the school. The headteacher can edit the details, replace the file, or delete the document.
- **Files:** PDF, Word (docx, doc), Excel (xlsx, xls), PowerPoint (pptx, ppt), PNG or JPEG, up to 10 MB each and about 300 MB per school. The type is checked from the file's contents, so a renamed program or a Word file renamed to .xlsx is refused.
- **Opening:** PDFs and images open in the browser; Office files download under the document's name. Everyone sees only the documents their role allows, and only their own school's.
- Documents are stored in the database, so they are included in database backups.

### Folders for documents
The headteacher creates folders on the Documents screen (up to 3 levels deep, e.g. Policies / 2027 / Drafts) and uploads documents into them. "Create standard folders" makes one folder per document type (Policy, Circular, Timetable, Form, Syllabus or scheme of work, Report, Minutes, Certificate). A folder can have a default audience that new documents in it start with (the headteacher can still set each document's own audience). Folder names are unique side by side; document names are unique within a folder. Folders can be renamed or moved, and documents moved between folders. A folder with contents can be deleted only by moving its contents up one level, so nothing is lost. Teachers, parents and learners see only folders that hold something they may open. A search box finds documents by name across all folders.

## Home screens for every role
After logging in, each person lands on their own overview, and the menu shows only the screens their role can use (the server still enforces permissions).
- **Headteacher:** learners (boys and girls), teachers, classes, the week of the term, today's learner and teacher attendance, class registers (marked, ready to close, closed), the latest average and pass rate with a chart by class, learners predicted to need support, and a "Needs your attention" list (classes without a class teacher, unmarked attendance, incomplete learner details, overdue class assessments, coming holidays or strikes), each with an Open button.
- **Teacher:** their classes and subjects, the registers they keep as class teacher, class assessment tasks that are due or have no marks, learners in their classes predicted to need support, and when their attendance record will be released.
- **Parent or learner:** for each child, the last term's average and position, attendance, subjects doing best and ones needing help, the expected result next term, notices, and days the school is closed.
- **SISO, district, region and national officers, and the platform administrator:** summaries for their area only (schools reporting, learners, average score, pass rate and attendance as averages of school figures), the highest and lowest averages, schools with no results yet, and a switch between terms. Never individual learners.
- The top bar shows the school, your name and role, and Log out. Offline, a teacher who logged in on this device before still gets the class score, KG ratings and attendance screens.

### My class (class teachers)
A class teacher (the permanent teacher of a KG or primary class, or the teacher designated for a JHS class) gets a **My class** screen, and their Home page shows a panel for their class. It gives: learners (boys and girls); today's register (marked, ready to close, closed); school days so far without a closed register; month and term register status, and when the term register is ready to close; days attended and average daily attendance for boys and girls; the class average, pass rate and subject averages for the latest term; and a class list with each learner's sex, age, days attended, attendance %, latest score, position, predicted next-term score, and notes (may fall below the pass mark, report card remark not written, details missing such as sex). Alerts cover earlier unclosed days, today's register, learners below 80% attendance, learners predicted to need support, remarks still to write, and incomplete learner details. The headteacher can open any class by typing its name; other teachers cannot open a class they are not class teacher of.

### JHS teachers who take on the class teacher role
A JHS subject teacher becomes class teacher in one step when the headteacher adds or edits the teacher: write the class with a star, for example `Basic 8:Mathematics*` (CSV upload and the Teachers form), or use the `class_teacher` flag in the assignments API. Or designate an existing teacher under Teachers > Class teachers. The teacher keeps all their subject-teaching screens and gets **My class** as well, plus a class panel on Home; the menu updates the next time Home loads, with no new login. One class can have only one class teacher, a teacher can be class teacher of one class, and the headteacher is told when a class already has one. The Teachers list marks who is a class teacher.

### Welcome page and sign-up
The first screen is an animated welcome page ("Welcome to LUMINA" with the tagline) holding both Log in and Sign up. Log in opens the user's own portal as soon as the details are accepted. Sign up starts by choosing a role: Headteacher (registers the school) and Circuit Supervisor create accounts directly; Teacher, Parent/Guardian, Learner and Education officer accounts are created by the school or the director above, so those roles are shown how to get their login. Junior High-only schools do not see KG ratings or KG examples (`/me` returns `school_type`).

### Classes, subjects and uploads
Headteachers use **Classes & subjects** to add classes or divisions (for example Basic 4 A), tick the subjects each class studies, add new subjects, and assign teachers to classes and subjects. Learners can be added one at a time under Learners or in bulk by CSV; every upload shows a progress bar.

### School Management Committee and PTA
The headteacher adds SMC and PTA members under **SMC & PTA members**. Members see a school-wide summary (enrolment, attendance, average score, pass rate, trends, subjects, boys and girls) and the **Improvement plan**. SMC members can add a review comment on each goal. The summary includes up to 12 terms of history: an academic-year filter, a term picker, a term-by-term table (average, change, pass rate, attendance), subject and class averages by term, and trend charts. Members download a PDF summary (totals, charts and the improvement plan with committee reviews) from the Home and Improvement plan screens. They cannot open learner lists, marks, documents or any other screen, and groups with fewer than 5 learners are never shown.

### Printing
Every logged-in screen has a **Print** button in the top bar. It prints the current screen on A4 with the school name, screen title, date and the MarKon Digital credit, and leaves out menus, buttons and forms.

### Data safety, parent SMS, fees, school visits and the setup checklist
- **Backups:** the headteacher can download a ZIP of the school's data (learners, staff, classes, results, attendance, fees, plan) from Report setup or the Home warning box. Passwords are never included.
- **Database:** set `DATABASE_URL` to a hosted PostgreSQL database for real use. A SQLite file on a free host can be erased on restart. Render's free PostgreSQL database also expires after 30 days, so use a paid or non-expiring database for real data.
- **Parent SMS:** set `SMS_API_KEY` (Arkesel) and optionally `SMS_SENDER` (up to 11 letters) and `SMS_DAILY_CAP` (default 300 per school per day). Without a key, messages are only recorded.
- **Fees and Mobile Money:** fees, payments, receipts (PDF) and arrears work without any account. For online payment set `PAYSTACK_SECRET_KEY` and `APP_BASE_URL` (for example https://your-site.onrender.com), then add `https://your-site.onrender.com/webhooks/paystack` as the webhook URL in your Paystack dashboard. Each school may enter a Paystack subaccount so money goes to its own account.
- **Meeting minutes:** SMC members and the headteacher upload and read minutes; teachers and parents cannot open them.
- **School visits:** circuit supervisors record visits; the headteacher sees and answers records about their school; district, regional and national officers read records in their area.
- **Setup checklist:** new headteachers see a progress checklist on Home.

### Learner form
The Add a learner form has a label above every box. Health condition is a drop-down: None, Asthma, Allergy, Sickle cell disease, Epilepsy, Diabetes, Sight problem, Hearing impairment, Physical disability, Learning difficulty, Heart condition, or Other (write it). Academic-year boxes across the system are drop-downs too. In CSV uploads, health conditions written in capitals or as "nil" are tidied to the standard names.

### Photos
The photo on the welcome page and the Home screen is `assets/hero.jpg` (served at `/photos/hero.jpg`). Replace that file to change it. Text never sits on top of a photo: each image has its own frame with the words beside or below it.

### Branding
The Lumina tagline, "Illuminating every learner's progress", appears under the name in the side menu and on the sign-in screen (`dashboard.html`).

The MarKon Digital logo is `assets/markon-digital.jpg`. It appears in the dashboard header and footer (served at `/markon-logo.jpg`) and, with the line "Powered by MarKon Digital", at the foot of every report card PDF.

### Navigation pane
A left-hand navigation pane replaces the row of tabs. Screens are grouped (Overview, Learners, Assessment, Reports, School, Settings) and each role sees only its own screens. The active screen is highlighted, Home shows a badge with the number of items needing attention, and "Collapse menu" shrinks it to icons (remembered on that device). On phones and narrow windows it becomes a slide-out menu opened with the menu button. It is hidden when printing.

## Security and scale
See `SECURITY.md`. New settings (in `.env`): `WEB_CONCURRENCY`, `RATE_LIMIT_PER_MIN`, `RATE_LIMIT_USER_PER_MIN`, `FORECAST_CACHE_SECONDS`, `AUDIT_RETENTION_DAYS`, `ENABLE_DOCS`. Production compose now also runs Redis (shared request limits), health checks and a tuned PostgreSQL. New tables and columns (audit_event, user token version, indexes) need a new Alembic revision: `python -m alembic revision --autogenerate -m "security and scale"` then `python -m alembic upgrade head`. Daily backups: `backup.sh`. Pressure test: `python loadtest.py --email ... --password ... --users 50 --seconds 30`.
