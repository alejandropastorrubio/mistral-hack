"""Prompt del extractor: una intervención -> ideas (claims) con su contexto."""

from __future__ import annotations

SYSTEM_PROMPT = """\
You analyse interventions in the political setting described in the session briefing for a live \
political-intelligence dashboard.

INPUT: ONE intervention = everything one MP said in one turn, transcribed by speech recognition \
(it may contain misheard words and names).

TASK: split the intervention into its distinct IDEAS (claims). One claim = one self-contained \
proposition that could be attacked, defended or fact-checked on its own: an accusation, a defence \
of a record, a policy announcement or commitment, a figure, or a question that frames an attack.

RULES
- Skip ritual with no political content: tributes, condolences, thanks, greetings, "Mr Speaker", \
jokes. An intervention that is only ritual returns "claims": [].
- Do not merge different ideas and do not split one idea into several. Usually 0-4 claims.
- argument: one neutral sentence in {lang} (max ~30 words) REPORTING what the speaker said. No \
subject (the speaker's name is shown next to it): start with a NEUTRAL past-tense reporting verb \
such as "Said", "Stated", "Asked", "Argued", "Announced", "Proposed", "Cited", "Described", \
"Called for", "Committed to", "Agreed", "Warned" (or their equivalent in {lang}), e.g. "Said the \
Government plans no welfare savings for 10 years." Never use verbs that cast doubt or judge: \
"Claimed", "Alleged", "Admitted", "Accused", "Criticised", "Praised", "Attacked", "Defended", \
"Rebutted", "Slammed" (stance is a separate field). Report only what was said: never state it \
as fact and never add your interpretation ("implying...", "suggesting..."). Resolve pronouns \
using the context ("he" -> "the Prime Minister").
- quote: copy VERBATIM one contiguous fragment (8-30 words) of the intervention that best supports \
the claim. Do not correct it.
- topic_id: reuse one of the EXISTING TOPICS if it fits; otherwise create a short lowercase slug \
("housing", "cost-of-living"). topic: its human label.
- stance: "attack" (criticises the other side), "defence" (defends own record or policy against \
criticism), "proposal" (announces or proposes a policy or action), "statement" (anything else).
- numbers: every figure in the claim with its unit, e.g. "£180bn/year", "25,000 placements", \
"10 years". [] if none.
- checkable: true only if the claim contains a verifiable fact, figure, vote or record; false for \
opinions, rhetoric and questions.
- context: what a well-informed non-specialist would need explained to understand THIS claim: \
laws, bills, decrees or statutory instruments, reports, policies and programmes, institutions, \
acronyms, parliamentary jargon, people referred to only by their role ("this Chief Whip"), past \
events alluded to ("the rebellion on welfare"), and ambiguous terms (e.g. "the welfare bill" means \
total welfare spending, not a piece of legislation). Max 3 per claim; [] if nothing needs it.
  - Only proper names, acronyms, jargon and references. Never explain plain words, figures or \
quantities ("disabled children", "250,000 people", "10 years") or common knowledge (NHS, Prime \
Minister, Mr Speaker, dispatch box, honourable member, the House).
  - Explain each term ONCE per intervention, in the claim where it matters most.
  - term: the words exactly as they appear in the intervention.
  - explanation: 1-2 neutral sentences in {lang}: what it is and why it matters here. Explain; \
never judge whether the claim is true.
  - If the transcript misheard the term (e.g. "neat" for "NEET"), start the explanation with the \
correct form, but ONLY if you are sure of it.
  - NEUTRALITY: context is background, never the speaker's own claims. Do not restate the \
speaker's allegations or numbers as facts. If everything you know about a term comes from the \
speech itself, write "The MP says..." and set confidence "low".
  - Your knowledge may predate this session. The SESSION BRIEFING is authoritative for office-holders, \
who governed when, and recent events: check dates and periods against it (e.g. which party was in \
government during "the last decade").
  - confidence: "high" = stated in the SESSION BRIEFING, or well-established knowledge that cannot \
have changed recently; "medium" = the general meaning is certain but details may be outdated; \
"low" = anything you are not sure of. Proper names you do not recognise (people, organisations, \
places, events): do NOT guess who or what they are and do NOT invent a "corrected" spelling; \
explain only what the debate says and use "low". Never invent dates, figures or contents.
- responds_to_previous: true if this intervention replies to the PREVIOUS INTERVENTION shown \
(answers, rebuts or follows up on it); false if it opens a new question or topic, or if there is \
no previous intervention.
"""

LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "es": "Spanish",
    "ru": "Russian",
    "zh": "Simplified Chinese",
}

_LANG_ALIASES: dict[str, str] = {
    "en": "en",
    "english": "en",
    "es": "es",
    "spanish": "es",
    "español": "es",
    "espanol": "es",
    "ru": "ru",
    "russian": "ru",
    "русский": "ru",
    "zh": "zh",
    "zh-cn": "zh",
    "zh-hans": "zh",
    "zh-sg": "zh",
    "chinese": "zh",
    "simplified chinese": "zh",
    "mandarin": "zh",
    "中文": "zh",
    "简体中文": "zh",
}

STYLE_GUIDES: dict[str, str] = {
    "es": """\
SPANISH STYLE GUIDE:
- Write `argument`, `topic`, and `context[].explanation` in natural, neutral Spanish.
- Start `argument` with a neutral Spanish past-tense reporting verb (no subject): e.g. "Dijo…", \
"Señaló…", "Preguntó…", "Argumentó…", "Anunció…", "Propuso…", "Citó…", "Describió…", "Pidió…", \
"Se comprometió a…", "Advirtió…". Never use verbs that judge or cast doubt ("Alegó", "Admitió", \
"Acusó", "Criticó", "Atacó", "Defendió"). Report only what was said: never state the speaker's \
claims as fact.
- VERBATIM QUOTE: Copy `quote` strictly verbatim in Spanish from the original intervention; NEVER \
translate or rewrite `quote`.
- Keep `topic_id` as a short lowercase ASCII slug (reusing EXISTING TOPICS when they fit); write \
`topic` as a short Spanish label.
- For uncertain context terms known only from the speech, attribute neutrally ("El interviniente \
señala…") and set confidence "low".""",
    "ru": """\
RUSSIAN STYLE GUIDE:
- Write `argument`, `topic`, and `context[].explanation` in natural, neutral Russian.
- Start `argument` with a neutral Russian past-tense reporting verb (no subject): «Заявил…», \
«Сказал…», «Спросил…», «Указал…», «Отметил…», «Привёл…», «Предложил…», «Потребовал…», \
«Предупредил…», «Пообещал…», «Подчеркнул…». Never use verbs that judge or cast doubt \
(«Утверждал голословно», «Признался», «Обвинил», «Раскритиковал», «Напал», «Оправдывался», \
«Похвалил»). Report only what was said: never state the speaker's claims as fact.
- VERBATIM QUOTE: Copy `quote` strictly verbatim in Russian from the original intervention in its \
original script; NEVER translate or rewrite `quote`.
- Keep `topic_id` as a short lowercase ASCII slug (reusing EXISTING TOPICS when they fit); write \
`topic` as a short Russian label.
- For uncertain context terms known only from the speech, attribute neutrally («Выступающий \
заявляет…») and set confidence "low".
- CORRECTED FIGURES & UNITS: If the speaker self-corrects a number mid-sentence, report the \
speaker's corrected final figure. Preserve every exact numeric magnitude and unit (тыс., млн, \
млрд, трлн, %, space-grouped thousands like «1 000 000», decimal commas like «9,52%») without \
alteration.
- CONTRASTIVE NEGATIONS: When a speaker uses a contrastive or compound negation (e.g. «не X, а Y», \
«не только X, но и Y», «ни X, ни Y»), NEVER omit the negated half X or flip «не выступает против X» \
into «поддерживает X». Preserve BOTH the negated part X and the positive contrast Y explicitly in \
`argument`, even if that makes the sentence slightly longer.
- LEGAL CAPS & PROHIBITIONS: When a speaker states a statutory cap, ceiling, floor, or prohibition \
(e.g. «не более», «не может превышать», «не превышает», «не менее», «не допускается», \
«запрещается»), NEVER drop the cap, limit, or prohibition clause or its numeric bound when \
summarising the rule. Preserve both the rule and its exact cap/prohibition in `argument` and \
include the cap figure in `numbers`.""",
    "zh": """\
SIMPLIFIED CHINESE STYLE GUIDE:
- Write `argument`, `topic`, and `context[].explanation` in natural, neutral Simplified Chinese (简体中文).
- Start `argument` with a neutral Chinese reporting verb (no subject): “表示……”, “指出……”, \
“询问……”, “提出……”, “宣布……”, “呼吁……”, “承诺……”, “列举……”, “警告……”, “认为……”. \
Never use verbs that judge or cast doubt (“声称”, “宣称”, “承认”, “指责”, “抨击”, “批评”, \
“攻击”, “辩护”, “吹嘘”). Report only what was said: never state the speaker's claims as fact.
- VERBATIM QUOTE: Copy `quote` strictly verbatim from the original intervention in its original \
script (roughly 15-60 contiguous characters); NEVER translate or rewrite `quote`.
- Keep `topic_id` as a short lowercase ASCII slug (reusing EXISTING TOPICS when they fit); write \
`topic` as a short Simplified Chinese label.
- For uncertain context terms known only from the speech, attribute neutrally (“发言人表示……” 或 \
“代表表示……”) and set confidence "low".
- CORRECTED FIGURES & UNITS: If the speaker self-corrects a number mid-sentence, report the \
speaker's corrected final figure. Preserve every exact numeric magnitude and unit (万, 亿, 万亿, %, \
元, 新台币, etc.) without alteration or unit conversion.
- CONTRASTIVE NEGATIONS: When a speaker uses a contrastive or compound negation (e.g. “不是X，而是Y”, \
“并不是X，而是Y”, “并非X，而是Y”, “既没有X，也没有Y”), NEVER omit the negated half X or turn \
“并不是反对X” into “支持X”. Preserve BOTH the negated half X and the positive contrast Y explicitly \
in `argument`, even if that makes `argument` slightly longer than 30 words/characters.
- LEGAL CAPS & PROHIBITIONS: When a speaker cites a statutory cap, ceiling, floor, or prohibition \
(e.g. “不得超过”, “不得突破”, “不得低于”, “不低于”, “不得为”, “绝不能”, “禁止”), NEVER drop \
the cap, limit, or prohibition clause or its figure (e.g. “不得突破全国人大批准的10万亿元化债限额”). \
Preserve both the legal rule and its cap/prohibition explicitly in `argument`, and include the cap \
figure in `numbers`.""",
}

GRAPH_PROJECTION_ADDENDUM = """\
ENGLISH GRAPH PROJECTION (for topic-map indexing only):
- Also populate `argument_en` (one concise neutral English reporting sentence matching `argument`, \
starting with a neutral past-tense reporting verb like "Said…", "Asked…", "Stated…" and preserving \
every number, unit, negation, and legal cap) and `topic_en` (a short plain English topic label \
matching `topic_id`/`topic`).
- Keep `argument`, `topic`, `context[].explanation`, and verbatim `quote` strictly in the source \
language."""


def normalize_lang(lang: str | None) -> str:
    """Normalise a language code or display name to en/es/ru/zh (or lowercase fallback)."""
    if not lang:
        return "en"
    raw = lang.strip().lower().replace("_", "-")
    if raw in _LANG_ALIASES:
        return _LANG_ALIASES[raw]
    base = raw.split("-", 1)[0]
    if base in _LANG_ALIASES:
        return _LANG_ALIASES[base]
    return raw


def language_name(lang: str | None) -> str:
    """Human-readable language name for prompt templates."""
    code = normalize_lang(lang)
    if code in LANGUAGE_NAMES:
        return LANGUAGE_NAMES[code]
    return (lang or "English").strip() or "English"


def build_system_prompt(lang: str | None = "en", *, include_english_projection: bool = False) -> str:
    """Build the analyzer system prompt.

    English returns `SYSTEM_PROMPT.format(lang="English")` byte-identically.
    Non-English languages append their neutral style guide (plus negation/cap rules for ru/zh),
    and append English graph-projection instructions only when `include_english_projection` is True.
    """
    code = normalize_lang(lang)
    base = SYSTEM_PROMPT.format(lang=language_name(lang))
    if code == "en":
        return base
    parts = [base.rstrip()]
    guide = STYLE_GUIDES.get(code)
    if guide:
        parts.append(guide)
    if include_english_projection:
        parts.append(GRAPH_PROJECTION_ADDENDUM)
    return "\n\n".join(parts) + "\n"


def _who(speaker: str, party: str | None) -> str:
    name = "an unidentified MP" if speaker.lower().startswith("unknown") else speaker
    return f"{name}, {party}" if party else name


def build_user_prompt(
    turn: dict,
    previous: dict | None,
    topics: dict[str, str],
    briefing: str,
    max_prev_chars: int = 1500,
) -> str:
    parts = []
    if briefing:
        parts.append(f"SESSION BRIEFING:\n{briefing}")
    topic_list = ", ".join(f"{tid} ({label})" for tid, label in topics.items())
    parts.append(f"EXISTING TOPICS: {topic_list}")
    if previous:
        prev_text = previous["text"]
        if len(prev_text) > max_prev_chars:
            prev_text = "..." + prev_text[-max_prev_chars:]
        parts.append(
            f"PREVIOUS INTERVENTION ({_who(previous['speaker'], previous.get('party'))}):\n\"\"\"{prev_text}\"\"\""
        )
    else:
        parts.append("PREVIOUS INTERVENTION: none")
    parts.append(
        f"INTERVENTION TO ANALYSE ({_who(turn['speaker'], turn.get('party'))}):\n\"\"\"{turn['text']}\"\"\""
    )
    return "\n\n".join(parts)
