"""Small, dependency-free NLU for English + Hinglish ordering phrases.

It is used (1) by the offline rule-based brain and (2) in LLM mode as a *safety net* that records the user's stated
hard limits (budget, ETA) so the executor can enforce them in code even if the model forgets.
"""
from __future__ import annotations

import re

NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
             "ek": 1, "teen": 3, "char": 4, "paanch": 5, "panch": 5}
_NUM_RE = r"(\d{1,2}|" + "|".join(NUM_WORDS) + r")"

AFFIRM_WORDS = {"yes", "y", "yeah", "yep", "yup", "sure", "ok", "okay", "k", "confirm", "confirmed", "go", "ahead", "proceed",
                "haan", "han", "ha", "haa", "hanji", "ji", "theek", "thik", "hai", "kar", "karo", "do", "done", "yess", "yesss",
                "correct", "right", "perfect", "great", "fine", "absolutely", "definitely", "place", "order", "it", "the", "this",
                "please", "pls", "plz", "thanks", "thank", "you", "now", "bilkul", "pakka", "sounds", "good", "looks", "lets", "let's"}
AFFIRM_CORE = {"yes", "y", "yeah", "yep", "yup", "sure", "ok", "okay", "k", "confirm", "confirmed", "proceed", "haan", "han", "ha", "haa",
               "hanji", "done", "yess", "yesss", "correct", "absolutely", "definitely", "bilkul", "pakka", "perfect", "theek", "thik", "go"}
NEG_RE = re.compile(r"^\s*(no+|nope|nah|nahi+|nahin|na|cancel|stop|don'?t|do not|dont|wait|hold on|mat karo|rehne do|abort|not now|never ?mind)\b", re.I)


def _norm(text: str) -> str:
    t = (text or "").lower().replace("₹", " rs ").replace("rs.", " rs ")
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)
    return re.sub(r"\s+", " ", t).strip()


def is_affirmative(text: str) -> bool:
    """True only for a bare confirmation ("yes", "yes please", "haan kar do"); 'yes but make it two' is NOT one."""
    t = re.sub(r"[^\w\s']", " ", _norm(text))
    words = t.split()
    if not words or len(words) > 6:
        return False
    if not any(w in AFFIRM_CORE for w in words):
        return False
    return all(w in AFFIRM_WORDS for w in words)


def is_negative(text: str) -> bool:
    return bool(NEG_RE.match(text or ""))


# ---------------------------------------------------------------------------------------------
ALLERGEN_WORDS = {
    "peanut": "peanut", "peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut", "moongphali": "peanut",
    "nut": "nuts", "nuts": "nuts", "tree nut": "tree_nut", "tree nuts": "tree_nut", "cashew": "tree_nut", "cashews": "tree_nut",
    "almond": "tree_nut", "almonds": "tree_nut", "dairy": "dairy", "milk": "dairy", "lactose": "dairy",
    "gluten": "gluten", "wheat": "gluten", "egg": "egg", "eggs": "egg", "soy": "soy", "soya": "soy",
    "fish": "fish", "shellfish": "shellfish", "prawn": "shellfish", "prawns": "shellfish", "seafood": "seafood",
    "sesame": "sesame", "mustard": "mustard",
}
_ALLERGEN_RE = re.compile(r"\b(" + "|".join(sorted(map(re.escape, ALLERGEN_WORDS), key=len, reverse=True)) + r")\b")
_CUE_BEFORE = re.compile(r"(allerg\w*|\bno\b|without|\bbina\b|free of|\bavoid\w*|can'?t eat|cannot eat|don'?t eat|do not eat|\bnot\b|\bnahi\b|intoleran\w*)[^.;!?]{0,30}$")
_CUE_AFTER = re.compile(r"^[\s-]*(free|allergy|allergic)\b")
EXCLUDE_TERMS = ["onion", "garlic", "mushroom", "coriander", "tomato", "cheese", "mayo", "capsicum", "chilli", "chili", "olives"]

FOOD_WORDS = [
    "butter chicken", "chicken tikka", "paneer tikka", "fried rice", "hakka noodles", "pav bhaji", "vada pav", "pani puri",
    "garlic bread", "ice cream", "cold coffee", "gulab jamun", "spring roll", "biryani", "pulao", "paneer", "dal", "dosa", "idli",
    "vada", "uttapam", "thali", "noodles", "rice", "manchurian", "momos", "dimsum", "soup", "pizza", "pasta", "burger", "sandwich",
    "wrap", "roll", "fries", "salad", "bowl", "naan", "roti", "paratha", "chole", "rajma", "kebab", "tikka", "chicken", "mutton",
    "fish", "egg", "curry", "masala", "samosa", "chaat", "bhel", "dhokla", "khichdi", "cake", "brownie", "kulfi", "rasmalai", "jalebi",
    "shake", "coffee", "chai", "tea", "smoothie", "maggi", "pancake", "toast", "lasagna", "dessert", "sweet", "kadhi", "bhaji",
]
GENERIC = {"something", "anything", "food", "khana", "meal", "dinner", "lunch", "breakfast", "snack", "snacks", "dish", "item",
           "items", "thing", "stuff", "eat", "kuch", "kuchh"}
STOP = set("""i im i'm me my mine we us you your please pls plz can could would will want wanna need get give order orders ordering
buy have has a an the some any of to for from with and or also plus aur mujhe mera meri chahiye chahie kar karo karna do dena de dedo
bhej bhejo mangwa mangao lao is am are be it this that these those which who arrives arrive arriving delivered deliver delivery
deliver in within under by at near nearby on tonight today now hungry cheap best good nice tasty yummy really just one two three
something anything food khana meal dinner lunch breakfast snack snacks dish item items thing stuff eat kuch kuchh like love
hello hi hey ok okay yes no thanks thank im make but suggest recommend without teekha tikha chatpata haan swap replace less
more kam thoda bahut ekdum not nahi mild bland rated rating usual best add remove show what whats what's my cart plate plates portion portions people persons please""".split())
SYNONYMS = {"sweet": "dessert", "tea": "chai", "noodle": "noodles", "tikki": "tikki"}

CUISINES = {"north indian": "North Indian", "south indian": "South Indian", "chinese": "Chinese", "italian": "Italian",
            "street food": "Street Food", "gujarati": "Gujarati", "healthy": "Healthy", "cafe": "Cafe", "fast food": "Fast Food"}

MEAT_WORDS = {"chicken", "mutton", "fish", "prawn", "prawns", "lamb", "beef", "pork", "keema", "egg", "meat"}


def _num(tok: str) -> int | None:
    if tok.isdigit():
        return int(tok)
    return NUM_WORDS.get(tok)


def parse(text: str) -> dict:
    """Extract structured constraints from a user message. Keys are present only when found."""
    t = _norm(text)
    out: dict = {}
    work = t

    def cut(pattern, flags=0):
        nonlocal work
        m = re.search(pattern, work, flags)
        if m:
            work = work[:m.start()] + " | " + work[m.end():]
        return m

    # ETA ---------------------------------------------------------------------------------------
    m = (cut(r"(?:in|within|under|less than|before|inside|by|max(?:imum)?(?: of)?|arrives?(?: in)?)\s*(\d{1,3})\s*(?:min|mins|minute|minutes|mnts)\b")
         or cut(r"(\d{1,3})\s*(?:min|mins|minutes?)\s*(?:me|mein|tak|ke andar|or less|max)\b"))
    if m:
        out["max_eta"] = int(m.group(1))
    elif cut(r"\b(?:in|within|under)\s+(?:half an hour|30 ?mins?)\b"):
        out["max_eta"] = 30
    elif cut(r"\b(?:in|within|under)\s+an hour\b"):
        out["max_eta"] = 60
    if re.search(r"(doesn'?t|does not|dont|don't) matter|any ?time|(late|longer|later) is (fine|ok|okay)|relax (the )?(eta|time)|ok with (a )?(longer|delay)|time (is )?no (issue|problem)", t):
        out["eta_relaxed"] = True

    # Budget ------------------------------------------------------------------------------------
    pats = [
        r"(?:under|below|within|less than|lesser than|upto|up to|maximum|max|at most|not more than|no more than|budget(?: is| of| around)?|around|within a budget of|spend(?:ing)?(?: only)?)\s*(?:rs|inr|rupees)?\s*(\d{2,5})\b(?!\s*(?:min|mins|minute|minutes|m\b|km))",
        r"(?:rs|inr)\s*(\d{2,5})\s*(?:ke andar|ke ander|tak|se kam|max|or less)",
        r"(\d{2,5})\s*(?:rs|rupees|inr)?\s*(?:ke andar|ke ander|tak|se kam|or less)\b",
    ]
    for p in pats:
        m = cut(p)
        if m:
            out["max_total"] = int(m.group(1))
            break

    # Spice ---------------------------------------------------------------------------------------
    if re.search(r"(?:very|extra|super|bahut|ekdum|really|extremely)\s+(?:spicy|hot|teekha|tikha)|fiery|extra hot", t):
        out["min_spice"] = 4
    elif re.search(r"(?:not|no|non)[- ](?:too |very |at all )?(?:spicy|spice)|\bbland\b|(?:spicy|teekha|tikha) nahi|zyada teekha nahi|without spice", t):
        out["max_spice"] = 1
    elif re.search(r"(?:less|kam|little|slightly|thoda)\s+(?:spicy|teekha|tikha|hot|mirchi|masala)|\bmild\b|not too spicy", t):
        out["max_spice"] = 2
        out["less_spicy"] = True
    elif re.search(r"\bspicy\b|\bteekha\b|\btikha\b|\bchatpata\b|\bhot\b|\bmasaledar\b|\bjhal\b|\bspice\b", t):
        out["min_spice"] = 3

    # Diet identity (persisted) vs request-level veg filter --------------------------------------
    if re.search(r"\b(?:i am|i'm|im|main|mai|hum|we are|i eat|i follow)\b[^.,;!?]{0,12}\b(?:a |an )?(?:pure[- ]?)?(jain|vegan|vegetarian|veg|eggetarian)\b", t) or re.search(r"\b(?:pure[- ]?veg|shakahari)\b", t):
        m = re.search(r"(jain|vegan|eggetarian|vegetarian|veg)\b", t)
        out["diet_identity"] = {"jain": "jain", "vegan": "veg", "eggetarian": "eggetarian"}.get(m.group(1) if m else "veg", "veg")
        if m and m.group(1) == "vegan":
            out["vegan"] = True
    elif re.search(r"\b(?:i )?(?:don'?t|do not|never) eat (?:meat|non[- ]?veg|chicken|mutton|fish)", t):
        out["diet_identity"] = "veg"
    elif re.search(r"\b(?:veg|vegetarian|vegan|jain)\b", t) and not re.search(r"non[- ]?veg", t):
        out["veg_only"] = True
        if re.search(r"\bjain\b", t):
            out["want_jain"] = True

    # Allergens (persisted as stricter profile) ----------------------------------------------------
    found, drop = [], set()
    for m in _ALLERGEN_RE.finditer(t):
        before, after = t[:m.start()], t[m.end():]
        if _CUE_BEFORE.search(before) or _CUE_AFTER.search(after):
            found.append(ALLERGEN_WORDS[m.group(1)])
            drop.add(m.group(1))
    if found:
        out["allergens"] = sorted(set(found))
    ex = []
    for term in EXCLUDE_TERMS:
        if re.search(r"(?:\bno\b|without|\bbina\b|hold the|skip|avoid)\s+(?:any\s+)?" + term, t):
            ex.append(term)
    if ex:
        out["exclude_terms"] = ex
        drop |= set(ex)

    # Named restaurant ("from Spice Route", "at Tandoor Bhavan") --------------------------------------
    m = re.search(r"\b(?:from|at)\s+((?:[a-z'.]+\s?){1,4}?)(?=\s+(?:under|in|within|for|with|and|please|pls|plz|no|without|that|which|arriv\w*|ke|se|aur)\b|\s*\||[,;!?]|\.?$)", work)
    if m and not re.match(r"(?:the |my |home|work|scratch|last|now|once|here|there)", m.group(1)):
        out["restaurant"] = re.sub(r"\s+(?:please|pls|plz)$", "", m.group(1).strip(" ."))
        work = work[:m.start()] + " | " + work[m.end():]

    # Cuisine ---------------------------------------------------------------------------------------
    for k, v in CUISINES.items():
        if re.search(r"\b" + k + r"\b", t):
            out["cuisine"] = v
            work = work.replace(k, " | ")
            break

    # Quantity ----------------------------------------------------------------------------------------
    m = (re.search(r"\b" + _NUM_RE + r"\s*(?:x\b|plates?|portions?|servings?|pieces?|pcs|orders? of|nos?)\b", t)
         or re.search(r"\bx\s*(\d{1,2})\b", t) or re.search(r"\bfor\s+" + _NUM_RE + r"\b(?:\s*(?:people|persons|of us|pax|ppl))?", t))
    if m:
        q = _num(m.group(1))
        if q and 1 <= q <= 20:
            out["qty"] = q
    elif re.search(r"\bdouble\b|\bdugna\b", t):
        out["qty"] = 2

    # Dish phrases ---------------------------------------------------------------------------------------
    out["dishes"] = extract_dishes(work, drop)
    return out


def extract_dishes(work: str, drop: set[str] | None = None) -> list[str]:
    """Pull dish phrases out of the part of the message that is NOT a constraint."""
    work = re.sub(r"\b(?:allerg\w*|no|without|bina|free|avoid\w*)\b\s*[a-z]*", " | ", work) if _ALLERGEN_RE.search(work) else work
    work = re.sub(r"\b(?:i am|i'm|im|main|mai)\b[^|,]*\b(?:veg|vegetarian|jain|vegan|eggetarian)\b", " | ", work)
    chunks = re.split(r"[|,;.!?]|\band\b|\baur\b|\bplus\b|\+|\balso\b", work)
    phrases: list[str] = []
    for ch in chunks:
        toks = [tok for tok in re.findall(r"[a-z']+", ch) if tok not in STOP and tok not in GENERIC and tok not in (drop or ()) and len(tok) > 1]
        toks = [tok for tok in toks if tok not in ("veg", "vegetarian", "vegan", "jain", "spicy", "mild", "plates", "plate", "portion", "portions", "people")]
        toks = [SYNONYMS.get(tok, tok) for tok in toks]
        if not toks:
            continue
        phrase = " ".join(toks[:4])
        if phrase and phrase not in phrases:
            phrases.append(phrase)
    return phrases[:3]
