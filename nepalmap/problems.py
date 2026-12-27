"""Words that describe a bad road, in English and Nepali, and how to read them.

Works without any AI. When an AI model is available it does the same job on pictures.
"""
from __future__ import annotations

import re

KINDS = {
    "potholes": "Potholes", "broken": "Broken or caved-in surface", "landslide": "Landslide", "flooding": "Flooding",
    "blocked": "Blocked", "construction": "Construction", "debris": "Debris or mud", "drain": "Open drain or manhole",
    "bridge": "Damaged bridge", "encroachment": "Street taken up by building or goods", "other": "Other problem",
}

# The first kind that matches wins, so causes come before "blocked".
WORDS = [
    ("landslide", r"landslides?|landslip|mudslides?|rock ?falls?|falling rocks|boulders?|पहिरो|ढुङ्गा खस"),
    ("bridge", r"bridges? (?:has |have |was |were |is |are )?(?:partially |completely )?(?:collaps|damag|broke|swept|wash)\w*|"
               r"(?:damaged|collapsed|broken) bridges?|पुल (?:भाँचि|भत्कि|बगा|क्षतिग्रस्त)"),
    ("flooding", r"flood(?:s|ed|ing)?|inundat\w+|waterlogg\w+|submerged|swept away|बाढी|डुबान|जलमग्न"),
    ("potholes", r"pot ?holes?|खाल्डो|खाल्डा|खाल्टा"),
    ("drain", r"manholes?|open drains?|sewer\w*|म्यानहोल|ढल"),
    ("broken", r"cave[ds]?[- ]?in|caving in|eroded|erosion|sunk|subsid\w+|cracks?|cracked|dilapidated|damaged roads?|"
               r"road damage|bad condition|भासि|भत्कि|बिग्रि|जीर्ण|कटान"),
    ("debris", r"debris|mud|muddy|rubble|लेदो|हिलो|धुलाम्य"),
    ("encroachment", r"encroach\w*|अतिक्रमण"),
    ("construction", r"under construction|construction works?|road expansion|widening|being (?:built|repaired|blacktopped)|"
                     r"maintenance|repair works?|blacktopping|निर्माण|विस्तार|मर्मत|कालोपत्रे"),
    ("blocked", r"block(?:ed|ade|ages?)|obstruct\w+|closed|impassable|halted|disrupt\w+|अवरुद्ध|बन्द|ठप्प"),
]
WORDS = [(k, re.compile(rf"(?<![a-z])(?:{p})", re.I)) for k, p in WORDS]
ROAD = re.compile(r"\b(?:roads?|highways?|streets?|bridges?|marg|rajmarg|lokmarg|chowk|corridor|traffic|vehicles?)\b|"
                  r"सडक|राजमार्ग|लोकमार्ग|मार्ग|बाटो|पुल|यातायात|चोक", re.I)
CLOSED = re.compile(r"(?:complete|full|total)\w* (?:block|clos|obstruct|halt|disrupt)|impassable|cut off|पूर्ण रूप", re.I)
PARTLY = re.compile(r"one[- ]way|single lane|partial\w*|एकतर्फी|आंशिक", re.I)
FIXED = re.compile(r"re-?opened|resumed|has been cleared|have been cleared|back to normal|repaired and|work (?:is |was |has been )?complete|"
                   r"two-way traffic (?:has )?resum|खुल्यो|खुलेको|खुला भएको|सुचारु|सञ्चालनमा आ|मर्मत सम्पन्न", re.I)
NOT_YET = re.compile(r"yet to|not (?:yet )?(?:been )?(?:re-?opened|resumed|cleared)|until|efforts? (?:are |is )?(?:underway|on)|"
                     r"will be|to be (?:cleared|reopened|resumed)|सकेको छैन|खुलेको छैन", re.I)


def sentences(text):
    text = re.sub(r"\s+", " ", text or "")
    return [s.strip() for s in re.split(r"(?<=[.!?।])\s+(?=[\"'A-Z\u0900-\u097f])", text) if len(s.strip()) > 15]


def read(sentence, about_roads=False):
    """What a sentence says about a road: {kind, level, state}, or None.
    about_roads: the post is already known to be about roads, for example by its hashtag."""
    if not about_roads and not ROAD.search(sentence):
        return None
    kind = next((k for k, p in WORDS if p.search(sentence)), None)
    fixed = bool(FIXED.search(sentence)) and not NOT_YET.search(sentence)
    if kind is None and not fixed:
        return None
    level = 3 if CLOSED.search(sentence) else 2
    if PARTLY.search(sentence) or kind in ("construction", "potholes", "debris", "drain", "encroachment"):
        level = 2 if CLOSED.search(sentence) else 1 if kind in ("construction", "encroachment") else 2
    return dict(kind=kind or "blocked", level=level, state="fixed" if fixed else "open")
