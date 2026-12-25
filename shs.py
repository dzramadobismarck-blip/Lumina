"""Suggest Senior High School learning areas from (predicted) JHS performance.

Structure follows the Ministry of Education / NaCCA guidance on SHS learning areas and subject combinations (July 2024):
every learner takes the core (Mathematics, Social Studies, English Language, General Science, PEH) and then electives within a
learning area. The links between JHS subjects and SHS electives below are a transparent rule table, not an official mapping:
change them to match your school's experience.
"""
import re

CANON = {"english": "English", "mathematics": "Mathematics", "integrated science": "Science", "science": "Science", "social studies": "Social Studies",
         "computing": "Computing", "career technology": "Career Technology", "creative arts and design": "Creative Arts", "creative arts": "Creative Arts",
         "religious and moral education": "RME", "ghanaian language": "Ghanaian Language", "french": "French", "arabic": "Arabic",
         "physical education and health": "PEH", "english language": "English"}

def canon(name):
    n = re.sub(r"\s*\(.*?\)", "", name).strip().lower()
    return CANON.get(n, name)

# SHS elective -> {JHS subject: weight}
LINKS = {
    "Biology": {"Science": 3, "Mathematics": 1}, "Chemistry": {"Science": 3, "Mathematics": 2}, "Physics": {"Science": 2, "Mathematics": 3},
    "Additional Mathematics": {"Mathematics": 4}, "Computing": {"Computing": 4, "Mathematics": 1}, "ICT": {"Computing": 4, "Mathematics": 1},
    "Agriculture": {"Science": 2, "Career Technology": 2}, "Agricultural Science": {"Science": 2, "Career Technology": 2},
    "Engineering": {"Mathematics": 2, "Science": 2, "Computing": 1, "Career Technology": 1}, "Robotics": {"Mathematics": 2, "Science": 1, "Computing": 3},
    "Biomedical Science": {"Science": 3, "Mathematics": 2}, "Aviation & Aerospace": {"Mathematics": 2, "Science": 2, "Computing": 1},
    "Economics": {"Mathematics": 2, "Social Studies": 2, "English": 1}, "Geography": {"Social Studies": 3, "Science": 1}, "Government": {"Social Studies": 3, "English": 1},
    "History": {"Social Studies": 3, "English": 1}, "Religious Studies": {"RME": 3, "English": 1}, "Literature in English": {"English": 4},
    "Ghanaian Languages": {"Ghanaian Language": 4}, "French": {"French": 4}, "Arabic": {"Arabic": 4},
    "Business Studies": {"Mathematics": 2, "English": 1, "Social Studies": 1, "Computing": 1}, "Business Management": {"English": 2, "Social Studies": 2, "Mathematics": 1},
    "Accounting": {"Mathematics": 3, "English": 1, "Computing": 1}, "Home Economics": {"Career Technology": 3, "Science": 1, "Creative Arts": 1},
    "Art and Design Studio": {"Creative Arts": 4}, "Art and Design Foundation": {"Creative Arts": 4}, "Performing Arts": {"Creative Arts": 3, "English": 1},
    "Design & Communication Technology": {"Creative Arts": 2, "Career Technology": 2, "Mathematics": 1}, "Applied Technology": {"Career Technology": 3, "Mathematics": 1, "Science": 1},
    "PEH (elective)": {"PEH": 4},
}

# name, required SHS subjects (always taken in that area), electives to choose from, how many electives to choose, note
AREAS = [
    ("Science", [], ["Biology", "Chemistry", "Physics", "Additional Mathematics", "Computing", "Agricultural Science"], 3, "Choose 2 to 4 science electives."),
    ("General Arts", [], ["Economics", "Geography", "Government", "History", "Religious Studies", "Literature in English"], 2, "Choose 2 to 4 arts electives."),
    ("Business", ["Business Studies", "Accounting", "Business Management"], ["Economics", "ICT", "Additional Mathematics"], 1, "Business Studies in Year 1, then Business Management and Accounting; plus 1 to 3 more."),
    ("Applied Technology", ["Design & Communication Technology", "Applied Technology"], ["ICT", "Physics", "Additional Mathematics", "Art and Design Foundation"], 1, "Design & Communication Technology is mandatory, plus one specialisation."),
    ("Home Economics", ["Home Economics"], ["Biology", "Design & Communication Technology", "Agriculture", "PEH (elective)"], 1, "Home Economics is mandatory, plus 1 to 3 more."),
    ("Visual and Performing Arts", ["Art and Design Foundation"], ["Art and Design Studio", "Performing Arts", "Design & Communication Technology", "ICT"], 1, "Art and Design Foundation is mandatory, plus 1 to 3 more."),
    ("Agriculture", ["Agriculture"], ["Chemistry", "Physics", "Biology", "Computing", "Additional Mathematics"], 1, "Agriculture is mandatory, plus 1 to 3 more."),
    ("Languages", [], ["Ghanaian Languages", "French", "Arabic", "Literature in English"], 1, "Choose 1 to 3 language electives."),
    ("STEM", [], ["Engineering", "Biomedical Science", "Aviation & Aerospace", "Robotics", "Chemistry", "Physics", "Biology", "Additional Mathematics", "Computing"], 4, "Only in designated STEM schools."),
]
CORE = ("English", "Mathematics", "Science", "Social Studies")
PASS = 40.0

def fit(subject, pred):
    """Weighted predicted JHS score behind one SHS subject (None if the learner has none of the linked subjects)."""
    pairs = [(pred[j], w) for j, w in LINKS.get(subject, {}).items() if j in pred]
    return sum(v * w for v, w in pairs) / sum(w for _, w in pairs) if pairs else None

def recommend(pred, low=None, stem_school=False, top=3):
    """pred: {JHS subject name: predicted %}; low: {subject: lower end of the range}. Returns ranked learning areas."""
    p = {canon(k): v for k, v in pred.items()}; lo = {canon(k): v for k, v in (low or {}).items()}
    out = []
    for name, req, opts, k, note in AREAS:
        if name == "STEM" and not stem_school: continue
        scored = sorted(((fit(o, p), o) for o in opts if fit(o, p) is not None), reverse=True)
        req_scores = [(fit(r, p), r) for r in req if fit(r, p) is not None]
        if not scored and not req_scores: continue
        chosen = scored[:k]; pool = [s for s, _ in chosen] + [s for s, _ in req_scores]
        score = sum(pool) / len(pool)
        cautions = []
        for sub, why in (("Mathematics", "Mathematics is a core subject in every area"), ("English", "English Language is a core subject in every area")):
            if sub in p and p[sub] < 50: cautions.append(f"Predicted {sub} is {p[sub]:.0f}%. {why}; extra support may be needed.")
        if name in ("Science", "STEM", "Applied Technology") and p.get("Mathematics", 100) < 50: cautions.append("This area leans on Mathematics, which is currently predicted below 50%.")
        out.append(dict(area=name, score=round(score, 1), electives=[dict(subject=o, fit=round(s, 1)) for s, o in chosen], required=[r for _, r in req_scores],
                        why=_why(name, p), cautions=cautions, note=note))
    out.sort(key=lambda r: -r["score"])
    for i, r in enumerate(out): r["rank"] = i + 1
    return dict(suggestions=out[:top], all=out, intervention=[s for s in ("English", "Mathematics") if s in p and p[s] < PASS])

def _why(area, p):
    keys = {"Science": ("Science", "Mathematics"), "General Arts": ("Social Studies", "English"), "Business": ("Mathematics", "English"), "Applied Technology": ("Career Technology", "Mathematics"),
            "Home Economics": ("Career Technology", "Science"), "Visual and Performing Arts": ("Creative Arts", "English"), "Agriculture": ("Science", "Career Technology"),
            "Languages": ("English", "French"), "STEM": ("Mathematics", "Science")}[area]
    return ", ".join(f"{k} {p[k]:.0f}%" for k in keys if k in p)
