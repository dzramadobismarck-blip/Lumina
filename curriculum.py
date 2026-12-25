
KG = ["Language and Literacy", "Numeracy", "Creative Arts", "Our World and Our People (OWOP)"]
LOWER = ["English Language", "Mathematics", "Science", "Ghanaian Language", "Our World and Our People (OWOP)", "History",
         "Creative Arts", "Religious and Moral Education (RME)", "Physical Education (PE)"]
UPPER = LOWER + ["Computing", "French"]
JHS = ["English Language", "Mathematics", "Integrated Science", "Social Studies", "Computing", "Career Technology",
       "Creative Arts and Design", "Religious and Moral Education (RME)", "Ghanaian Language", "French", "Arabic",
       "Physical Education and Health (PEH)"]

# optional subjects (offered only in designated schools / by choice)
OPTIONAL = {"Arabic", "French (Upper Primary foreign language options)"}
UPPER_OPTIONAL = ["Arabic (optional)", "Chinese (optional)"]

LEVELS = {
    "Kindergarten": (["KG 1", "KG 2"], KG, []),
    "Lower Primary": ([f"Basic {i}" for i in (1, 2, 3)], LOWER, []),
    "Upper Primary": ([f"Basic {i}" for i in (4, 5, 6)], UPPER, UPPER_OPTIONAL),
    "Junior High School": ([f"Basic {i}" for i in (7, 8, 9)], JHS, ["Arabic"]),
}

def class_subjects():
    """-> {class_name: [(subject, is_optional), ...]}"""
    out = {}
    for _, (classes, core, opt) in LEVELS.items():
        for c in classes:
            out[c] = [(s, s in opt) for s in core if s not in opt] + [(s, True) for s in opt]
    return out

import re as _re
STD_CLASSES = ["KG 1", "KG 2"] + [f"Basic {i}" for i in range(1, 10)]
_STD = _re.compile(r"^(KG [12]|Basic [1-9])(?:\s+[A-Za-z0-9]{1,6})?$")

def base_class(class_name):
    m = _STD.match(class_name or "")
    return m.group(1) if m else None

def level_of(class_name):
    """A division such as 'Basic 4 A' has the level of its year group."""
    base = base_class(class_name)
    for lvl, (classes, _, _) in LEVELS.items():
        if base in classes: return lvl


SCHOOL_TYPES = {
    "basic_full": {"label": "Basic school (KG, Primary and Junior High)", "levels": ["Kindergarten", "Lower Primary", "Upper Primary", "Junior High School"]},
    "kg_primary": {"label": "KG and Primary", "levels": ["Kindergarten", "Lower Primary", "Upper Primary"]},
    "primary_only": {"label": "Primary only", "levels": ["Lower Primary", "Upper Primary"]},
    "jhs_only": {"label": "Junior High only", "levels": ["Junior High School"]},
}

def classes_for(school_type):
    return [c for lvl in SCHOOL_TYPES[school_type]["levels"] for c in LEVELS[lvl][0]]

def class_subjects_for(school_type):
    allowed = set(classes_for(school_type))
    return {k: v for k, v in class_subjects().items() if k in allowed}
