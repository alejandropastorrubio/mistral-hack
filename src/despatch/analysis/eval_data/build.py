"""Rebuild the D1 / D5 evaluation sets from their sources (network: hansard-api.parliament.uk).

    uv run --no-sync python -m despatch.analysis.eval_data.build

Labels are written below by hand: a reference to the source (Hansard debate + item index, or a turn
id of the Spanish demo session in this repository) and the gold label. The script fetches the text
and writes qa.jsonl and commitments.jsonl next to this file, so the text in them is exactly the
source text. Hansard text: UK Parliament, Open Parliament Licence v3.0.

Labelling notes (single annotator, Claude, reading the full exchange; not yet reviewed by a human):
- qa: the label refers to the operative request of the question turn (with several sub-questions,
  the main/final ask) and follows the CLARITY definitions in analysis/qa.py. gold "none" = the
  "answer" turn does not answer that question (pairing negatives).
- commitments: one entry per distinct pledged action; ongoing activity, slogans and expectations
  ("I expect there will be a response") are not commitments; hedged/conditional ones are "soft".
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

import httpx

HERE = Path(__file__).parent
REPO = HERE.parents[3]
API = "https://hansard-api.parliament.uk"
SPANISH = REPO / "demo/analysis/2026-11-19-sanchez-feijoo-dashboard.json"

DEBATES = {
    "PMQ": "A8A9B825-68F6-494E-AD08-4723820DA876",   # Commons 18 Nov 2026, Prime Minister: Engagements
    "COT": "9E3A74F3-AAAE-46AB-A56B-60AC8748A01C",   # Commons 19 Nov 2026, Cabinet Office topical questions
    "LUF": "018B5BA6-4981-4075-B082-656974EA6D7B",   # Lords 18 Nov 2026, Land Use Framework (oral question)
    "PRI": "0C649012-FB43-4688-AC42-002F512B1F55",   # Lords 18 Nov 2026, Prisons: education and employment
    "BOH": "89A0C295-273F-42B9-9910-B23D8F88DE68",   # Commons 19 Nov 2026, Business of the House
    "PBC": "08f05171-9111-4c41-8a33-95f9f6802b1a",   # Public Bill Committee 19 Nov 2026, Building Safety Bill (5th)
    "HTQ": "44F92727-AD1D-4B78-924F-5C9619487E54",   # Commons 24 Nov 2026, Health and Social Care topical questions
}
HELD_OUT = {"HTQ"}   # labelled after the prompts were revised, before any model was run on it
CONTEXT = {
    "PMQ": ("House of Commons", "en", "Prime Minister's Questions"),
    "COT": ("House of Commons", "en", "Cabinet Office oral questions: topical questions"),
    "LUF": ("House of Lords", "en", "Oral question: Land Use Framework"),
    "PRI": ("House of Lords", "en", "Oral question: prison education and employment programmes"),
    "BOH": ("House of Commons", "en", "Business of the House (questions to the Leader of the House)"),
    "PBC": ("Public Bill Committee", "en", "Building Safety (Remediation of Unsafe Cladding etc) Bill, line by line"),
    "ES": ("Academia de Televisión · Electoral debate", "es", "Moderated TV debate, Sánchez vs Feijóo"),
    "HTQ": ("House of Commons", "en", "Health and Social Care oral questions: topical questions"),
}

# (source, question item, [items in between], [answer items], gold evasion type or "none", note)
QA = [
    ("PMQ", 2, [], [3], "Partial/half-answer", "asked the PM to meet; offered a Minister instead"),
    ("PMQ", 4, [], [5], "Implicit", "commitment to farmers implied by 'I will work with my hon. Friend to that end'"),
    ("PMQ", 7, [], [9], "General", "will he cut welfare THIS Parliament: 'as quickly as possible', no timeframe"),
    ("PMQ", 10, [], [11], "Deflection", "welfare party jibe: attacks the Opposition's cuts"),
    ("PMQ", 12, [], [13], "Dodging", "who is right (no one loses vs some get less): not addressed"),
    ("PMQ", 14, [], [16], "Dodging", "why not cut the jobs tax: talks unemployment and growth"),
    ("PMQ", 17, [], [18], "Implicit", "where will jobs come from: growth from the EU deal"),
    ("PMQ", 20, [], [21], "Implicit", "'isn't Labour not working': growth up, unemployment down"),
    ("PMQ", 22, [], [23], "Explicit", "pays tribute, men's health strategy"),
    ("PMQ", 26, [25], [27], "Partial/half-answer", "new deal on Friday, not 'ditch the whole TCA'"),
    ("PMQ", 28, [], [29], "Deflection", "steps on Nvidia: pivots to Ukraine"),
    ("PMQ", 30, [], [31], "Deflection", "can he find out how many are on trials: talks other actions"),
    ("PMQ", 32, [], [33], "Explicit", "when rejoining the EU: will honour the manifesto red lines"),
    ("PMQ", 35, [], [36], "Explicit", "'I completely agree'"),
    ("PMQ", 37, [], [38], "Declining to answer", "live procurement: will not comment"),
    ("PMQ", 39, [], [40], "Implicit", "how will every young person in Hyndburn: devolved support, youth hub"),
    ("PMQ", 42, [], [43], "Explicit", "'I will also support our fishing industry'"),
    ("PMQ", 44, [], [45], "General", "urge Welsh Government on powers: general devolution talk"),
    ("PMQ", 48, [], [49], "Dodging", "sentencing guidance principle not addressed"),
    ("PMQ", 50, [], [51], "Claims ignorance", "'I am not aware of the case'"),
    ("PMQ", 52, [], [53], "Explicit", "supports a local census"),
    ("PMQ", 55, [54], [56], "Partial/half-answer", "asked the PM to meet; Housing Minister will"),
    ("PMQ", 59, [], [60], "Partial/half-answer", "condemn + meet: 'do not know all the details', a Minister will meet"),
    ("PMQ", 61, [], [62], "Explicit", "'Yes, I will'"),
    ("PMQ", 63, [], [64], "Explicit", "'I will ensure one is found'"),
    ("PMQ", 65, [], [66], "Implicit", "agreement implied by criticising the remarks"),
    ("PMQ", 67, [], [68], "Partial/half-answer", "will look at freelancers; meeting not addressed"),
    ("PMQ", 69, [], [70], "General", "more research funding: 'more is needed', no commitment"),
    ("COT", 3, [], [4], "General", "260 warheads commitment: general defence-spending pledge"),
    ("COT", 5, [], [6], "Declining to answer", "'I will reflect on it and come back to him'"),
    ("COT", 9, [], [10], "Partial/half-answer", "dead cost estimated?: assessments where we diverged"),
    ("COT", 11, [], [12], "Declining to answer", "will he publish it: will talk once the detail is agreed"),
    ("COT", 13, [], [14], "Dodging", "national emergency broadcast: talks Be Ready campaign"),
    ("COT", 16, [], [18], "General", "progress and when finished: no timeline"),
    ("COT", 19, [], [20], "General", "AI at heart of spending review: vague"),
    ("COT", 25, [], [26], "Declining to answer", "statutory footing: decision after the review"),
    ("COT", 27, [], [28], "Partial/half-answer", "Englishness reaffirmed; census not addressed"),
    ("LUF", 3, [4], [5], "Explicit", "tabled question answered directly"),
    ("LUF", 6, [], [7], "Partial/half-answer", "BMV land: NPPF; solar as permanent change not addressed"),
    ("LUF", 9, [], [10], "General", "when will the review begin: 'as soon as we can'"),
    ("LUF", 11, [], [12], "Implicit", "report when: once the framework has bedded in"),
    ("LUF", 13, [], [14], "Dodging", "Rothbury rewilding grant not mentioned"),
    ("LUF", 15, [], [16], "Explicit", "'I agree with the noble Lord'"),
    ("LUF", 19, [], [21], "Deflection", "farmers wasting water: 'we all need to consider our water use'"),
    ("LUF", 22, [], [23], "Implicit", "'I talk regularly to my colleagues'"),
    ("PRI", 3, [], [4], "Explicit", "assessment: up to nine percentage points"),
    ("PRI", 5, [], [6], "Clarification", "keys that lock, or key as in core?"),
    ("PRI", 5, [6, 8], [9], "Partial/half-answer", "general reassurance; specific point taken back to the team"),
    ("PRI", 10, [], [11], "Explicit", "homelessness among prison leavers: plan and money"),
    ("PRI", 12, [], [13], "Claims ignorance", "'I am unaware of the specific details'"),
    ("PRI", 15, [], [16], "General", "preventive DEL: 'every single lever'"),
    ("PRI", 17, [], [18], "Dodging", "early-release breakdown not addressed"),
    ("PRI", 19, [], [20], "Deflection", "extend the guarantee to prisons: describes current provision"),
    ("PRI", 21, [], [22], "Claims ignorance", "'I do not have it in my pack'"),
    ("PRI", 23, [], [24], "Partial/half-answer", "libraries yes; librarian shortage not addressed"),
    ("PRI", 25, [], [26], "General", "which programmes: 'committed to tackling', none named"),
    ("BOH", 11, [], [12], "Explicit", "meeting: 'I will ensure that he gets a meeting'"),
    ("BOH", 21, [], [22], "General", "what more can the Government do: strategy exists, will pass it on"),
    ("BOH", 23, [], [24], "Declining to answer", "'I cannot guarantee when'"),
    ("BOH", 29, [], [30], "General", "statement on the commission: Ministers will update when progress made"),
    ("BOH", 33, [], [34], "General", "when will it be published: 'when parliamentary time allows'"),
    ("BOH", 35, [], [36], "Implicit", "debate in Government time: there have been debates already"),
    ("BOH", 37, [], [38], "Implicit", "debate on coastal NEETs: apply for Westminster Hall"),
    ("PBC", 35, [], [36], "Implicit", "fines not a cost of business: penalties must be a deterrent"),
    ("PBC", 40, [], [41], "Partial/half-answer", "skills yes (assessment); apprenticeships not addressed"),
    ("PBC", 42, [], [44], "Implicit", "importance of the authority: extending powers is vital"),
    ("PBC", 88, [], [89], "Explicit", "one-year review: no, five years is better"),
    ("ES", "t_0002", [], ["t_0003", "t_0008"], "Explicit", "balance de la legislatura"),
    ("ES", "t_0009", [], ["t_0010", "t_0011"], "Implicit", "por qué es tan difícil: un mercado que no funciona"),
    ("ES", "t_0009", ["t_0010", "t_0011"], ["t_0012", "t_0013", "t_0014"], "Deflection",
     "Feijóo: Puigdemont, then attacks Sánchez's record"),
    ("ES", "t_0021", ["t_0022", "t_0023"], ["t_0024"], "Explicit", "por qué no lo has hecho: hemos construido un millón"),
    ("ES", "t_0025", [], ["t_0026"], "Declining to answer", "¿puedo continuar mi reflexión?"),
    ("ES", "t_0036", [], ["t_0037"], "Dodging", "50% del presupuesto: verificadores, continuar"),
    # held-out (HTQ)
    ("HTQ", 2, [], [3], "Implicit", "workforce update: national GP figures, not how she works with practices"),
    ("HTQ", 5, [], [6], "Deflection", "waiting lists rising: a different metric and the previous Government"),
    ("HTQ", 7, [], [8], "Partial/half-answer", "meeting yes; 'gay tax' not addressed"),
    ("HTQ", 9, [], [10], "Claims ignorance", "'I do not know the details'"),
    ("HTQ", 11, [], [12], "Partial/half-answer", "asked the Secretary of State; a Minister will meet, no funding route"),
    ("HTQ", 13, [], [14], "General", "visit and timetable: neither, 'happy to continue talking'"),
    ("HTQ", 15, [], [16], "General", "hospice funding: 'a lot to do'"),
    ("HTQ", 17, [], [18], "Explicit", "'I am happy to meet the hon. Lady'"),
    ("HTQ", 19, [], [20], "Explicit", "will work with NHS England; north-west coverage"),
    ("HTQ", 21, [], [22], "General", "rural staffing plan: 'look more widely'"),
    ("HTQ", 23, [], [24], "Dodging", "is NHS Property Services fit for purpose: not addressed"),
    ("HTQ", 25, [], [26], "Explicit", "steps: changing funding responsibilities, consultation"),
    ("HTQ", 27, [], [28], "General", "when a response: 'shortly'; implementation not addressed"),
    ("HTQ", 29, [], [30], "Explicit", "a meeting with the responsible Minister"),
    ("HTQ", 31, [], [32], "General", "steps for dads: father-inclusive services, more later"),
    # pairing negatives: the next speaker asks their own question; nobody answers the earlier one here
    ("LUF", 6, [7], [9], "none", "Grender asks her own question"),
    ("PRI", 12, [13], [15], "none", "Lord Foster asks his own question"),
    ("PMQ", 22, [23, 25], [26], "none", "Ed Davey's own question after the Speaker calls him"),
    ("BOH", 21, [22], [23], "none", "Dawn Butler's own question"),
]

# (source, item, [(quote, kind, due, firmness), ...])  [] = a turn with no commitment
COMMITMENTS = [
    ("PMQ", 3, [("I will arrange for a Minister to meet him", "meet", None, "firm"),
                ("we will look into it", "review", None, "soft")]),
    ("PMQ", 5, [("I will be fighting in Brussels on Friday for a new arrangement", "other", "on Friday", "firm"),
                ("I will work with my hon. Friend to that end", "other", None, "soft")]),
    ("PMQ", 9, [("I will do everything I can as quickly as possible to get the welfare bill down", "other", None, "soft"),
                ("I have asked the Cabinet to reprioritise spending plans for ’27-28 to put the beginnings of a fund "
                 "together", "fund", "’27-28", "firm")]),
    ("PMQ", 11, []),
    ("PMQ", 13, []),
    ("PMQ", 16, [("bring forward our response next month", "publish", "next month", "firm")]),
    ("PMQ", 21, []),
    ("PMQ", 23, [("I look forward to welcoming Andy’s Man Club into 10 Downing Street later today", "meet", "later today",
                  "firm"),
                 ("We are launching the first ever men’s health strategy", "publish", None, "firm")]),
    ("PMQ", 31, [("agreed to appoint a new national brain cancer clinical lead", "other", None, "firm"),
                 ("we will use the G20 next year to see if we can bring a catalyst for change", "other", "next year",
                  "soft")]),
    ("PMQ", 33, [("That is a contract with the people, and I will honour it", "other", None, "firm")]),
    ("PMQ", 36, [("I can commit to work with my hon. Friend and her colleagues to improve transport infrastructure "
                  "across Wales", "other", None, "soft")]),
    ("PMQ", 40, [("I will ensure that she gets support for the youth hub in Hyndburn", "other", None, "firm")]),
    ("PMQ", 43, [("I will also support our fishing industry", "other", None, "soft")]),
    ("PMQ", 49, [("I will ask for an update on it myself", "review", None, "firm"),
                 ("If appropriate, I will raise this with the Latvian Prime Minister when I next see him", "other", None,
                  "soft"),
                 # annotator omission found after the first run (kept: it is a genuine conditional offer)
                 ("if she would like to discuss it further, I would be available for that", "meet", None, "soft")]),
    ("PMQ", 51, [("I will look into it", "review", None, "soft")]),
    ("PMQ", 53, [("I will make sure that there is the right focus in councils across the country on women’s homelessness",
                  "other", None, "soft")]),
    ("PMQ", 56, [("I will ensure that the Housing Minister meets campaigners", "meet", None, "firm"),
                 ("We will see if we can come back to the issue with a workable solution", "review", None, "soft")]),
    ("PMQ", 60, [("I will ensure that a Minister meets the hon. Member to discuss this", "meet", None, "firm")]),
    ("PMQ", 62, [("I will correct this in this House", "legislate", None, "firm")]),
    ("PMQ", 64, [("We need to find a solution, and I will ensure one is found", "other", None, "firm")]),
    ("PMQ", 68, [("We will look at freelancers and do exactly what the hon. Lady says", "legislate", None, "firm")]),
    ("PMQ", 70, [("The Health Secretary will soon be meeting Beth to discuss her experiences", "meet", "soon", "firm"),
                 ("We will ensure that my hon. Friend is kept updated", "write", None, "firm")]),
    ("COT", 4, [("we are committed to reaching 3% of GDP on defence spending by 2030", "fund", "by 2030", "firm")]),
    ("COT", 6, [("I will reflect on it and come back to him with more detail", "review", None, "soft")]),
    ("COT", 12, [("we are very happy to come back to this place and talk about the full impacts", "publish",
                  "Once the detail is agreed at the summit", "soft")]),
    ("COT", 14, []),
    ("COT", 18, [("I have asked the group to meet the hon. Lady to brief her on their work", "meet", None, "firm")]),
    ("COT", 26, [("we will present that to Parliament early next year", "publish", "early next year", "firm")]),
    ("LUF", 10, [("We hope to see it as soon as we can", "publish", "as soon as we can", "soft")]),
    ("LUF", 16, []),
    ("LUF", 23, []),
    ("PRI", 9, [("I will take the query about the core training provision back to the team", "review", None, "firm")]),
    ("PRI", 11, [("the Government have committed to halving the proportion of prison leavers released homeless",
                  "other", "by the end of this Parliament", "firm")]),
    ("PRI", 13, [("I will happily write to the noble Baroness about that specific prison", "write", None, "firm")]),
    ("PRI", 18, []),
    ("PRI", 22, [("I will need to confirm that and write to her", "write", None, "firm")]),
    ("BOH", 10, [("The Government’s intention if things go well, as we anticipate they will, is to bring forward a Bill",
                  "legislate", None, "soft"),
                 ("If the Chancellor needs to announce anything further, I am sure he will come to the House in the "
                  "usual way", "publish", None, "soft")]),
    ("BOH", 12, [("I will ensure that he gets a meeting with the relevant Minister", "meet", None, "firm"),
                 ("the Government will take a decision in due course on what happens past that point", "review",
                  "in due course", "soft")]),
    ("BOH", 22, [("I will take that to Transport Ministers", "review", None, "firm"),
                 ("I am sure that those Ministers will be keen to meet him", "meet", None, "soft")]),
    ("BOH", 24, []),
    ("BOH", 26, [("I will certainly take this away and talk to Ministers to see what more can be done", "review", None,
                  "firm")]),
    ("BOH", 28, [("I will be happy, on his behalf, to raise the matter with Transport Ministers and the Office of Rail "
                  "and Road", "review", None, "firm"),
                 ("if he seeks a meeting, I will help him to arrange one", "meet", None, "soft")]),
    ("BOH", 30, [("I am sure that Ministers will want to come to this place and update the House on that", "publish",
                  None, "soft")]),
    ("BOH", 34, [("we would bring forward a strengthened water Bill when parliamentary time allows", "legislate",
                  "when parliamentary time allows", "soft")]),
    ("BOH", 36, []),
    # held-out (HTQ)
    ("HTQ", 3, []),
    ("HTQ", 6, []),
    ("HTQ", 8, [("I am of course always very happy to meet Members", "meet", None, "soft")]),
    ("HTQ", 10, []),
    ("HTQ", 12, [("I am very happy to meet him to discuss them", "meet", None, "firm")]),
    ("HTQ", 14, [("I am happy to continue talking to the hon. Lady", "meet", None, "soft")]),
    ("HTQ", 18, [("I am happy to meet the hon. Lady", "meet", None, "firm")]),
    ("HTQ", 20, [("we will work with NHS England on implementation once final guidance is published", "other",
                  "once final guidance is published", "firm"),
                 ("I am very happy to work with my hon. Friend to ensure north-west coverage", "other", None, "soft")]),
    ("HTQ", 22, []),
    ("HTQ", 24, [("I would be very happy to discuss this issue with her", "meet", None, "soft")]),
    ("HTQ", 26, [("exiting managed access with a consultation in early 2027", "other", "early 2027", "firm")]),
    ("HTQ", 28, [("the Government will respond shortly on the wider breadth of issues", "publish", "shortly", "firm")]),
    ("HTQ", 30, [("I will ensure that the hon. Member and campaign groups get a meeting with the Minister responsible "
                  "for maternity services", "meet", None, "firm")]),
    ("HTQ", 32, [("we will have more to say about it in the mental health strategy", "publish", None, "soft")]),
    ("ES", "t_0008", []),
    ("ES", "t_0010", [("Lo que queremos es construir, sobre todo vivienda protegida, rehabilitar", "other", None, "soft")]),
    ("ES", "t_0017", [("lo que proponemos es no cobrar el impuesto de la renta el primer año", "legislate",
                       "el primer año", "firm"),
                      ("si sus padres le ayudan, no le vamos a cobrar impuestos", "legislate", None, "firm")]),
    ("ES", "t_0018", [("Les vamos a dar avales hasta el 100%", "fund", None, "firm"),
                      ("el IVA se lo vamos a rebajar del 10 al 4%", "legislate", None, "firm"),
                      ("lo que vamos a hacer es construir vivienda", "other", None, "firm")]),
]


def _clean(v: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", v or ""))).strip()


def _slug(title: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "", title.title())


def fetch_debates() -> dict[str, dict]:
    out = {}
    with httpx.Client(headers={"User-Agent": "Marx-eval/0.1"}, timeout=40, follow_redirects=True) as client:
        for key, ext in DEBATES.items():
            d = client.get(f"{API}/debates/debate/{ext}.json").json()
            ov = d.get("Overview", {})
            items = [{"who": _clean(it.get("AttributedTo")) if it.get("ItemType") == "Contribution" else None,
                      "member_id": it.get("MemberId"), "text": _clean(it.get("Value")), "ext": it.get("ExternalId")}
                     for it in d.get("Items") or []]
            day = (ov.get("Date") or "")[:10]
            house = ov.get("House") or "Commons"
            url = f"https://hansard.parliament.uk/{house}/{day}/debates/{ext}/{_slug(ov.get('Title') or '')}"
            out[key] = {"items": items, "url": url, "date": day, "title": (ov.get("Title") or "").strip()}
            for it in items:                      # first (fullest) attribution of each member names them
                if it["who"] and it["member_id"] and not _is_chair(it["who"]):
                    speaker_name(out[key], it["who"], it["member_id"])
    return out


def _is_chair(who: str) -> bool:
    return bool(re.match(r"^(Mr|Madam) (Deputy )?Speaker$|^The Chair$|^The Lord Speaker$|^The Deputy Speaker", who))


PARTY = re.compile(r"\s*\((?:Lab|Con|LD|SNP|DUP|Green|Reform|PC|Ind|SDLP|Alliance|UUP|TUV|CB|Lab/Co-op|Non-Afl|Bishops)\)$")
HONORIFIC = re.compile(r"^(?:Mr|Mrs|Ms|Miss|Dr|Sir|Dame|The Rt Hon\.?|Rt Hon\.?)\s+")


def speaker_name(deb: dict, attributed: str, member_id: int | None) -> str:
    """One name per person across a debate: 'The Prime Minister (Andy Burnham)', 'The Prime Minister' and
    'Andy Burnham' are the same speaker; 'Tim Farron (Westmorland and Lonsdale) (LD)' -> 'Tim Farron'."""
    names = deb.setdefault("names", {})
    if member_id and member_id in names:
        return names[member_id]
    who = PARTY.sub("", attributed.strip())
    m = re.match(r"^(.*?)\s*\(([^()]+)\)$", who)
    if m and (who.startswith("The ") or "/" in m.group(1) or re.search(
            r"Minister|Secretary|Chancellor|Leader|Whip|Attorney|Solicitor|Baroness in Waiting|Lord in Waiting", m.group(1))):
        name = m.group(2)
    elif m:
        name = m.group(1)                     # 'Name (Constituency)'
    else:
        name = who
    name = HONORIFIC.sub("", name).strip()
    if member_id:
        names[member_id] = name
    return name


def hansard_turn(deb: dict, key: str, idx: int) -> dict:
    it = deb["items"][idx]
    if not it["who"] or not it["text"]:
        raise ValueError(f"{key} item {idx} is not a contribution")
    chair = _is_chair(it["who"])
    who = it["who"] if chair else speaker_name(deb, it["who"], it["member_id"])
    return {"id": f"t_{key.lower()}_{idx:03d}", "speaker": who, "attributed": it["who"], "member_id": it["member_id"],
            "party": "Speaker" if chair else None, "side": "chair" if chair else None, "text": it["text"],
            "source": f"{deb['url']}#contribution-{it['ext']}" if it["ext"] else deb["url"]}


def spanish_turns() -> dict[str, dict]:
    raw = json.loads(SPANISH.read_text())
    out = {}
    for t in raw["turns"]:
        out[t["id"]] = {"id": t["id"], "speaker": t["speaker"], "member_id": None, "party": t.get("party"),
                        "side": t.get("side"), "text": t["text"], "t_start": t["t_start"], "t_end": t["t_end"],
                        "source": f"repo:demo/analysis/2026-11-19-sanchez-feijoo-dashboard.json#{t['id']}"}
    return out


def turn_of(source: str, ref, debates: dict, es: dict) -> dict:
    return dict(es[ref]) if source == "ES" else hansard_turn(debates[source], source, ref)


def main() -> None:
    debates, es = fetch_debates(), spanish_turns()
    problems = []
    with (HERE / "qa.jsonl").open("w") as f:
        for n, (source, q, between, answers, gold, note) in enumerate(QA, 1):
            refs = [q, *between, *answers]
            if source != "ES":
                refs = sorted(refs)
            turns = [turn_of(source, r, debates, es) for r in refs]
            house, lang, forum = CONTEXT[source]
            qid = turn_of(source, q, debates, es)["id"]
            aids = [turn_of(source, a, debates, es)["id"] for a in answers]
            f.write(json.dumps({"id": f"qa_{n:03d}", "source": source, "house": house, "lang": lang, "forum": forum,
                                "date": debates[source]["date"] if source != "ES" else "2026-11-19",
                                "turns": turns, "question_turn_id": qid, "answer_turn_ids": aids,
                                "split": "heldout" if source in HELD_OUT else "dev",
                                "gold": {"evasion_type": gold}, "note": note}, ensure_ascii=False) + "\n")
    with (HERE / "commitments.jsonl").open("w") as f:
        for n, (source, ref, gold) in enumerate(COMMITMENTS, 1):
            turn = turn_of(source, ref, debates, es)
            for quote, *_ in gold:
                if quote not in turn["text"]:
                    problems.append(f"{source} {ref}: quote not in text: {quote!r}")
            house, lang, forum = CONTEXT[source]
            f.write(json.dumps({"id": f"cm_{n:03d}", "source": source, "house": house, "lang": lang, "forum": forum,
                                "date": debates[source]["date"] if source != "ES" else "2026-11-19", "turn": turn,
                                "split": "heldout" if source in HELD_OUT else "dev",
                                "gold": [{"quote": q, "kind": k, "due": d, "firmness": fm} for q, k, d, fm in gold]},
                               ensure_ascii=False) + "\n")
    print(f"{len(QA)} qa items, {len(COMMITMENTS)} commitment turns "
          f"({sum(len(g) for *_, g in COMMITMENTS)} commitments)")
    for p in problems:
        print("PROBLEM", p)


if __name__ == "__main__":
    main()
