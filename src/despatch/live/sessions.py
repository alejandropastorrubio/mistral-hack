"""Sittings the live dashboard can follow.

A sitting is a recording (or live stream) of the House plus what is known before it starts:
who chairs it, the question before the House, a short neutral briefing. Nothing here comes from
the transcript or from later results.

Built-in sittings are below. Sittings imported from parliamentlive.tv (see catalog.py) are saved
as JSON under _local/sessions/ and loaded with the same fields.
"""

from __future__ import annotations

import functools
import json
import re
import threading
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import date as _date, datetime, timezone
from pathlib import Path

from .feeds import is_lords

ROOT = Path(__file__).resolve().parents[3]
VIDEO_DIR = ROOT / "_local/video"
IMPORTED = ROOT / "_local/sessions"

COUNTRY_TIMEZONES = {
    "uk": "Europe/London",
    "es": "Europe/Madrid",
    "ru": "Europe/Moscow",
    "cn": "Asia/Shanghai",
    "intl": "UTC",
}

LANGUAGE_COUNTRIES = {
    "en": "uk",
    "es": "es",
    "ru": "ru",
    "zh": "cn",
}

# How a sitting's briefing names the official sources facts are checked against.
COUNTRY_SOURCE_LABELS = {"uk": "UK", "es": "Spanish", "ru": "Russian", "cn": "Chinese", "intl": "International"}


def fact_check_sources(country: str) -> str:
    """'UK and international official sources', or just 'international official sources' for intl."""
    if country == "intl":
        return "international official sources"
    return f"{COUNTRY_SOURCE_LABELS.get(country, country.upper())} and international official sources"


def _normalize_participant(entry: dict) -> dict:
    out = dict(entry)
    name = str(out.get("name") or "")
    if not out.get("display_name"):
        out["display_name"] = name
    out.setdefault("surname", None)
    return out


def _iso_date_or_none(value) -> str | None:
    """A valid `YYYY-MM-DD` string, canonicalised, or None: a malformed date never drops the whole session."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        return None
    try:
        return _date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


_BILL_KEYS = ("jurisdiction", "bill_id", "title", "house", "stage", "via")


def normalize_bills(value) -> tuple:
    """Manual Bill bindings as a tuple of small dicts of strings; anything malformed is dropped, never raised on."""
    if not isinstance(value, (list, tuple)):
        return ()
    found = []
    for entry in value[:20]:
        if not isinstance(entry, dict):
            continue
        item = {}
        for key in _BILL_KEYS:
            raw = entry.get(key)
            if isinstance(raw, (str, int)) and not isinstance(raw, bool) and str(raw).strip():
                item[key] = " ".join(str(raw).split())[:200]
            else:
                item[key] = None
        if item["jurisdiction"]:
            item["jurisdiction"] = item["jurisdiction"].lower()
        if item["bill_id"] or item["title"]:
            found.append(item)
    return tuple(found)


FORMATS = (None, "parliament", "debate", "briefing", "press_conference", "interview", "panel", "monologue")
LAYOUTS = (None, "split", "single")


def recording_dates(as_of, evidence_mode=None) -> dict:
    """Validate operator input strictly. Keep legacy config loading tolerant."""
    day = _iso_date_or_none(as_of)
    today = datetime.now(timezone.utc).date().isoformat()
    if as_of not in (None, "") and (not day or day > today):
        raise ValueError("Use a valid event date (YYYY-MM-DD), no later than today (UTC).")
    if evidence_mode is None:
        evidence_mode = "historical" if day else "unknown"
    if evidence_mode not in ("historical", "unknown", "current"):
        raise ValueError("Choose historical, unknown or current evidence mode.")
    if evidence_mode == "historical" and not day:
        raise ValueError("Historical verification requires the event date.")
    if evidence_mode == "unknown" and day:
        raise ValueError("Clear the event date to mark it unknown.")
    return {"as_of": day, "evaluated_on": today if evidence_mode == "current" else None}


@dataclass(frozen=True)
class SessionConfig:
    id: str
    title: str                     # what the dashboard calls the sitting
    house: str
    date: str                      # ISO date of the sitting
    clip_start_utc: str            # UTC time of second 0 of the video
    video: str                     # file name under _local/video/
    parliamentlive_event: str | None
    chair: str                     # who "Mr Speaker" is that day
    government_parties: tuple[str, ...]
    briefing: str                  # neutral context known before the sitting
    question: str | None = None    # the decision before the House, in plain English
    stance_labels: tuple[str, str] = ("For", "Against")
    topics: tuple[tuple[str, str], ...] = ()      # (slug, label) for block 2; empty = its defaults
    vote_keywords: tuple[str, ...] = ()           # recent divisions worth showing on a speaker card
    vote_window_days: int = 60
    # Voice library: name -> (video file, start s, length s). A clip can come from another sitting:
    # the same Speaker chairs many sittings. In production the library is built from earlier
    # sittings, using the official log to label each clip.
    voice_refs: dict[str, tuple[str, float, float]] = field(default_factory=dict)
    context_bias: tuple[str, ...] = ()
    start_at: float = 0.0          # where the player opens
    live: bool = False             # a sitting happening now: re-read the speaker log as it grows
    source_language: str = "en"
    output_languages: tuple[str, ...] = ()
    country: str = "uk"
    timezone: str = "Europe/London"
    uk_commons: bool = True
    speaker_cues: tuple[tuple[float, float, str], ...] = ()  # time-limited handovers verified in the recording
    portraits: dict[str, str] = field(default_factory=dict)
    participant_parties: dict[str, str] = field(default_factory=dict)
    imported: bool = False
    mic: bool = False              # our own debate, from the microphone: voices enrolled at the start
    tab_audio: bool = False        # live audio captured from a browser tab (getDisplayMedia): nobody enrolled
    preset: str | None = None      # named debate preset (e.g. "uk-tax")
    participants: tuple = ()       # ({"name", "display_name", "surname", "side", ...}, ...)
    script: tuple = ()             # rehearsed speaking order (names), if any
    translation_glossary: dict[str, str] = field(default_factory=dict)
    # Who an anonymous voice may be. "closed": everyone who speaks is enrolled, so a new voice is paired
    # with an enrolled participant. "open": strangers speak too (journalists, MPs), so it stays unknown.
    # None: closed for our own mic debates, open otherwise (see effective_voice_policy).
    voice_policy: str | None = None
    # What kind of event this is, and how the timeline draws it: "split" puts two sides either side of an
    # aisle, "single" is one column (a briefing, one side speaking). None: the dashboard decides from format.
    format: str | None = None
    layout: str | None = None
    lane_labels: tuple[str, str] | None = None   # headings for the two lanes, overriding the bench names
    workspace_id: str = "default"  # the archive (team or person) this sitting belongs to
    owner_id: str | None = None    # who added it, when known
    # The real sitting date of an old recording (ISO YYYY-MM-DD), when it differs from `date` (the import date).
    # This is also the historical evidence cutoff, unless current evidence was explicitly requested.
    as_of: str | None = None
    # Bills bound by hand on the Desk (a Bill print upload, or an explicit binding): ({"jurisdiction", "bill_id",
    # "title", "house", "stage", "via"}, ...). Auto-resolved Bills never land here: they live in the statute index.
    bills: tuple = ()
    # Pin a current assessment to the UTC day selected. Reopening a report must never advance its cutoff.
    evaluated_on: str | None = None
    pending_references: int = 0  # first batch waits for this many confirmed documents or an explicit waiver

    def __post_init__(self):
        object.__setattr__(self, "as_of", _iso_date_or_none(self.as_of))
        object.__setattr__(self, "evaluated_on", _iso_date_or_none(self.evaluated_on))
        object.__setattr__(self, "bills", normalize_bills(self.bills))
        if self.voice_policy not in (None, "open", "closed"):
            raise ValueError(f"voice_policy must be 'open', 'closed' or None, not {self.voice_policy!r}")
        if self.format not in FORMATS:
            raise ValueError(f"format must be one of {sorted(f for f in FORMATS if f)} or None, not {self.format!r}")
        if self.layout not in LAYOUTS:
            raise ValueError(f"layout must be 'split', 'single' or None, not {self.layout!r}")
        if self.lane_labels is not None and not (
                isinstance(self.lane_labels, tuple) and len(self.lane_labels) == 2
                and all(isinstance(label, str) and label.strip() for label in self.lane_labels)):
            raise ValueError(f"lane_labels must be two non-empty strings or None, not {self.lane_labels!r}")
        langs = self.output_languages or ("en", self.source_language)
        object.__setattr__(self, "output_languages", tuple(dict.fromkeys(langs)))
        object.__setattr__(self, "participants", tuple(_normalize_participant(p) for p in self.participants))

    @property
    def audio_language(self) -> str:
        return self.source_language

    @property
    def effective_voice_policy(self) -> str:
        if self.voice_policy is not None:
            return self.voice_policy
        return "closed" if self.mic and not self.tab_audio else "open"

    @property
    def source_kind(self) -> str:
        """Where the sitting's media came from: mic, tab, builtin, parliamentlive, url or upload."""
        if self.mic:
            return "mic"
        if self.tab_audio:
            return "tab"
        if not self.imported:
            return "builtin"
        if self.parliamentlive_event:
            return "parliamentlive"
        if self.video.startswith("url_") or re.match(r"^\d{4}-\d{2}-\d{2}-url-", self.id):
            return "url"
        return "upload"

    @property
    def review_recorded_speakers(self) -> bool:
        return bool(self.video) and self.source_kind in ("url", "upload") and self.effective_voice_policy == "open"

    @property
    def event_date(self) -> str | None:
        if self.source_kind in ("upload", "url"):
            return self.as_of
        return self.as_of or self.date

    @property
    def evidence_mode(self) -> str:
        if self.evaluated_on:
            return "current"
        return "historical" if self.event_date else "unknown"

    @property
    def evidence_cutoff(self) -> str:
        return self.evaluated_on or self.as_of or self.date

    @property
    def report_date(self) -> str:
        if self.source_kind not in ("upload", "url"):
            return self.event_date or self.date
        return f"{self.event_date or 'Unknown'} · Evidence through {self.evidence_cutoff} ({self.evidence_mode})"

    def public(self) -> dict:
        return {"id": self.id, "title": self.title, "house": self.house, "date": self.date,
                "event_date": self.event_date, "evidence_mode": self.evidence_mode, "evidence_cutoff": self.evidence_cutoff,
                "clip_start_utc": self.clip_start_utc, "video": f"/media/{self.video}",
                "chair": self.chair, "government_parties": list(self.government_parties),
                "participant_parties": dict(self.participant_parties),
                "question": self.question, "stance_labels": list(self.stance_labels),
                "uk_commons": self.uk_commons, "start_at": self.start_at, "imported": self.imported,
                "available": self.mic or self.tab_audio or bool(self.video and (VIDEO_DIR / self.video).exists()),
                "pending_references": self.pending_references,
                "review_recorded_speakers": self.review_recorded_speakers,
                "mic": self.mic, "tab_audio": self.tab_audio, "preset": self.preset,
                "participants": [dict(p) for p in self.participants], "script": list(self.script),
                "source_language": self.source_language, "audio_language": self.audio_language,
                "output_languages": list(self.output_languages),
                "country": self.country, "timezone": self.timezone,
                "feed": "parliamentlive" if self.parliamentlive_event else "voice-only",
                "voice_policy": self.effective_voice_policy,
                "format": self.format, "layout": self.layout,
                "lane_labels": list(self.lane_labels) if self.lane_labels is not None else None,
                "workspace_id": self.workspace_id, "source_kind": self.source_kind, "as_of": self.as_of,
                "bills": [{key: bill.get(key) for key in ("jurisdiction", "bill_id", "title")} for bill in self.bills],
                "briefing": self.briefing, "context_bias": list(self.context_bias)}

    def participant(self, name: str) -> dict | None:
        from despatch.text import name_key
        return next((p for p in self.participants if name_key(p["name"]) == name_key(name)), None)

    @property
    def voice_dir(self) -> Path:
        return ROOT / "_local/voices" / self.id

    @property
    def video_path(self) -> Path:
        return VIDEO_DIR / self.video

    def save(self):
        if not self.imported and self.id in BUILT_IN:
            # A built-in sitting keeps its definition in code; only its Desk-editable fields persist, as an override
            # that `all_sessions` applies on load (so a manual Bill binding survives a restart).
            folder = IMPORTED / "overrides"
            folder.mkdir(parents=True, exist_ok=True)
            data = {name: getattr(self, name) for name in OVERRIDE_FIELDS}
            temp = folder / f".{self.id}.json.tmp"
            temp.write_text(json.dumps(data, indent=2))
            temp.replace(folder / f"{self.id}.json")
            return
        IMPORTED.mkdir(parents=True, exist_ok=True)
        temp = IMPORTED / f".{self.id}.json.tmp"
        temp.write_text(json.dumps(asdict(self), indent=2))
        temp.replace(IMPORTED / f"{self.id}.json")


_orig_session_init = SessionConfig.__init__


@functools.wraps(_orig_session_init)
def _session_init(self, *args, audio_language: str | None = None, **kwargs):
    if audio_language is not None:
        if "source_language" in kwargs and kwargs["source_language"] != audio_language:
            raise ValueError(f"conflicting source_language={kwargs['source_language']!r} and audio_language={audio_language!r}")
        kwargs.setdefault("source_language", audio_language)
    _orig_session_init(self, *args, **kwargs)


SessionConfig.__init__ = _session_init
_CONFIG_FIELDS = {f.name for f in fields(SessionConfig)}


BERCOW = ("brexit_2019-01-15.mp4", 549.8, 7.7)     # John Bercow, Speaker 2009-2019

BREXIT = SessionConfig(
    id="2019-01-15-meaningful-vote",
    title="Meaningful vote on the Brexit deal",
    house="House of Commons",
    date="2019-01-15",
    clip_start_utc="2019-01-15T18:40:00Z",
    video="brexit_2019-01-15.mp4",
    parliamentlive_event="27d512b5-9b1d-43a4-80dd-371b0c5c1a5e",
    chair="John Bercow",
    government_parties=("Conservative",),
    source_language="en",
    country="uk",
    timezone="Europe/London",
    question="Should the Commons approve Theresa May's Brexit deal?",
    stance_labels=("Backs the deal", "Opposes the deal"),
    topics=(("backstop", "Northern Ireland backstop"), ("the-deal", "The withdrawal deal"),
            ("no-deal", "No-deal Brexit"), ("referendum", "Referendum and democracy"),
            ("economy", "Economy, jobs and trade"), ("future-relationship", "Future relationship with the EU"),
            ("union", "Scotland and the Union"), ("parliament", "Parliament and procedure"),
            ("security", "Security"), ("general-election", "General election")),
    briefing="""House of Commons, Tuesday 15 January 2019. Final day of the debate on the motion under
section 13 of the European Union (Withdrawal) Act 2018 to approve the Withdrawal Agreement and the
Political Declaration agreed with the EU (the "meaningful vote"). The vote was first due on 11 December
2018 and was postponed; the debate resumed on 9 January 2019. The House votes at the end of tonight's debate.
Government: Conservative minority government, supported by the Democratic Unionist Party (DUP) under a
2017 confidence-and-supply agreement. Prime Minister: Theresa May (Conservative, Maidenhead).
Leader of the Opposition: Jeremy Corbyn (Labour). SNP Westminster leader: Ian Blackford.
DUP Westminster leader: Nigel Dodds. Speaker: John Bercow. Leader of the House: Andrea Leadsom.
The UK is due to leave the EU on 29 March 2019 under Article 50.
The Northern Ireland backstop is the part of the Withdrawal Agreement that keeps the UK in a single
customs territory with the EU, with Northern Ireland aligned to some single market rules, unless and until
other arrangements avoid a hard border on the island of Ireland. Critics object that the UK could not leave
it unilaterally. Several amendments were selected for tonight, including ones about the backstop.""",
    vote_keywords=("Withdrawal", "Brexit", "European Union (Withdrawal)", "Exiting the European Union",
                   "Business of the House"),
    voice_refs={"Theresa May": ("brexit_2019-01-15.mp4", 430.6, 11.8),
                "Sir Edward Leigh": ("brexit_2019-01-15.mp4", 472.7, 11.2),
                "Mr Speaker": BERCOW,
                "Nigel Dodds": ("brexit_2019-01-15.mp4", 650.7, 9.3),
                "Ian Blackford": ("brexit_2019-01-15.mp4", 1012.8, 7.2)},
    context_bias=("backstop", "Withdrawal Agreement", "Political Declaration", "Northern Ireland",
                  "Article 50", "DUP", "Belfast Agreement", "Brexit", "Theresa May", "Bercow",
                  "Leigh", "Dodds", "Blackford", "Corbyn", "Vienna Convention", "customs union"),
)

CAMERON = SessionConfig(
    id="2016-02-22-european-council",
    title="Cameron's statement on the EU deal",
    house="House of Commons",
    date="2016-02-22",
    clip_start_utc="2016-02-22T16:03:40Z",
    video="cameron_2016-02-22.mp4",
    parliamentlive_event="0efcd00b-79dd-4536-8eef-cfe29ccb6dab",
    chair="John Bercow",
    government_parties=("Conservative",),
    source_language="en",
    country="uk",
    timezone="Europe/London",
    question="Should the United Kingdom remain a member of the European Union?",
    stance_labels=("Remain", "Leave"),
    topics=(("sovereignty", "Sovereignty and Parliament"), ("the-deal", "The renegotiated deal"),
            ("economy", "Economy, trade and the City"), ("security", "Security and influence in the world"),
            ("scotland", "Scotland and the Union"), ("immigration", "Immigration and welfare"),
            ("referendum", "The referendum campaign"), ("leaving", "What leaving would mean")),
    briefing="""House of Commons, Monday 22 February 2016. The Prime Minister, David Cameron (Conservative,
Witney), reports on the European Council of 18-19 February 2016, where EU leaders agreed a settlement on
the UK's membership after his renegotiation. On 20 February he announced a referendum on 23 June 2016 on
whether the UK should remain in or leave the European Union. Cabinet ministers may campaign on either side.
Conservative majority government. Leader of the Opposition: Jeremy Corbyn (Labour). SNP Westminster
leader: Angus Robertson. Speaker: John Bercow. Boris Johnson is Mayor of London and MP for Uxbridge and
South Ruislip. Nick Clegg (Liberal Democrat) was Deputy Prime Minister until 2015. Ed Miliband led the
Labour Party until 2015.""",
    vote_keywords=("European Union", "Referendum", "European"),
    vote_window_days=150,
    voice_refs={"Mr Speaker": BERCOW,
                "David Cameron": ("cameron_2016-02-22.mp4", 121.0, 9.0)},
    context_bias=("Cameron", "Bercow", "referendum", "European Union", "sovereignty", "Brussels",
                  "ever closer union", "Robertson", "Cash", "Clegg", "Boris Johnson", "Miliband",
                  "Project Fear", "Bloomberg speech", "European Communities Act"),
    start_at=95.0,     # demo: Robertson's closing question, then Cameron, Cash, Clegg, Johnson, Miliband
)

PMQS = SessionConfig(
    id="2026-11-18-pmqs",
    title="Prime Minister's Questions",
    house="House of Commons",
    date="2026-11-18",
    clip_start_utc="2026-11-18T11:58:49Z",
    video="pmqs_2026-11-18.mp4",
    parliamentlive_event="d0897357-58b5-4775-9162-6513214dc0ef",
    chair="Lindsay Hoyle",
    government_parties=("Labour", "Labour (Co-op)"),
    source_language="en",
    country="uk",
    timezone="Europe/London",
    briefing="Prime Minister's Questions, House of Commons, Wednesday 18 November 2026. "
             "Prime Minister: Andy Burnham (Labour). Leader of the Opposition: Kemi Badenoch (Conservative).",
    vote_keywords=("Welfare", "Universal Credit", "Budget", "Finance"),
    context_bias=("Burnham", "Badenoch", "welfare", "Milburn", "NHS", "Hoyle", "Youth Guarantee", "NEET"),
    start_at=368.0,    # demo: the Leader of the Opposition's welfare questions
)

SPAIN_VIDEO = "sanchez-feijoo-2026-11-19.mp4"
SPAIN_DEBATE = SessionConfig(
    id="2026-11-19-sanchez-feijoo", title="Pedro Sánchez and Alberto Núñez Feijóo",
    house="Academia de Televisión · Electoral debate", date="2026-11-19",
    clip_start_utc="2026-11-19T21:00:00Z", video=SPAIN_VIDEO,
    parliamentlive_event=None, chair="María Casado", government_parties=("PSOE",),
    source_language="es", country="es", timezone="Europe/Madrid", uk_commons=False,
    portraits={"Pedro Sánchez": "/portraits/sanchez.jpg", "Alberto Núñez Feijóo": "/portraits/feijoo.jpg"},
    participant_parties={"Pedro Sánchez": "PSOE", "Alberto Núñez Feijóo": "PP"},
    participants=(
        {"name": "Pedro Sánchez", "display_name": "Pedro Sánchez", "surname": "Sánchez", "party": "PSOE", "side": "for",
         "role": "candidate"},
        {"name": "Alberto Núñez Feijóo", "display_name": "Alberto Núñez Feijóo", "surname": "Feijóo", "party": "PP", "side": "against",
         "role": "candidate"},
        {"name": "María Casado", "display_name": "María Casado", "surname": "Casado", "side": "neutral",
         "role": "moderator"},
    ),
    speaker_cues=((149.7, 180.2, "María Casado"), (181.5, 264.0, "Alberto Núñez Feijóo"),
                  (265.2, 268.1, "María Casado"), (268.2, 355.2, "Pedro Sánchez"),
                  (356.2, 407.8, "María Casado")),
    voice_refs={"María Casado": (SPAIN_VIDEO, 24, 9), "Alberto Núñez Feijóo": (SPAIN_VIDEO, 186, 10), "Pedro Sánchez": (SPAIN_VIDEO, 289, 9)},
    context_bias=("Sánchez", "Feijóo", "María Casado", "PP", "PSOE", "Puigdemont"),
    briefing="Spanish electoral debate, moderated by María Casado. Pedro Sánchez represents PSOE "
             "and Alberto Núñez Feijóo represents PP. They discuss several questions. Preserve quotations in Spanish.",
    topics=(("housing", "Housing"), ("economy", "Economy and taxation"), ("public-services", "Public services"),
            ("corruption", "Corruption and democratic reform"), ("migration", "Migration and foreign policy")),
    start_at=0,
    voice_policy="closed",
)

DUMA_OPPOSITION = "КПРФ"
DUMA_SOURCE = "2022-01-25-duma-source.webm"
DUMA = SessionConfig(
    id="2022-01-25-duma", title="Брифинг КПРФ о местном самоуправлении",
    house="Государственная Дума", date="2022-01-25", clip_start_utc="2022-01-25T00:00:00Z",
    video="2022-01-25-duma.mp4", parliamentlive_event=None, chair="",
    government_parties=("Единая Россия",), source_language="ru", country="ru",
    timezone="Europe/Moscow", uk_commons=False, format="briefing", layout="single",
    question="Как законопроект изменит местное самоуправление?",
    stance_labels=("За законопроект", "Против законопроекта"),
    participant_parties={"Николай Коломейцев": DUMA_OPPOSITION, "Михаил Матвеев": DUMA_OPPOSITION},
    participants=(
        {"name": "Николай Коломейцев", "display_name": "Николай Коломейцев", "surname": "Коломейцев",
         "party": DUMA_OPPOSITION, "side": "against"},
        {"name": "Михаил Матвеев", "display_name": "Михаил Матвеев", "surname": "Матвеев",
         "party": DUMA_OPPOSITION, "side": "against"},
    ),
    speaker_cues=((0.0, 93.1, "Николай Коломейцев"), (93.1, 155.0, "Михаил Матвеев")),
    voice_refs={"Николай Коломейцев": (DUMA_SOURCE, 8, 10), "Михаил Матвеев": (DUMA_SOURCE, 200, 10)},
    context_bias=("Государственная Дума", "Коломейцев", "Матвеев", "КПРФ", "131-й закон",
                  "Красноярского края", "местное самоуправление", "Самарской Губернской Думы",
                  "единая система публичной власти", "сельских советов", "поселенческий уровень"),
    translation_glossary={"Николай Коломейцев": "Nikolay Kolomeytsev", "Коломейцев": "Kolomeytsev",
                          "Михаил Матвеев": "Mikhail Matveev", "Матвеев": "Matveev",
                          "Государственная Дума": "State Duma", "КПРФ": "CPRF"},
    briefing="25 января 2022 года депутаты КПРФ Николай Коломейцев и Михаил Матвеев выступают "
             "перед журналистами до пленарного заседания Государственной Думы. В повестке заседания "
             "законопроект об общих принципах организации местного самоуправления в единой системе "
             "публичной власти. Фрагмент передаёт позицию депутатов одной фракции.",
)

NPC_SOURCE = "2026-03-06-npc-source.mkv"
NPC_REPORTER = "今日俄罗斯电视台记者"
NPC_NDRC = "郑栅洁"
NPC = SessionConfig(
    id="2026-03-06-npc", title="十四届全国人大四次会议经济主题记者会",
    house="全国人民代表大会", date="2026-03-06", clip_start_utc="2026-03-06T07:01:13Z",
    video="2026-03-06-npc.mp4", parliamentlive_event=None, chair="",
    government_parties=("中国共产党",), source_language="zh", country="cn",
    timezone="Asia/Shanghai", uk_commons=False,
    format="press_conference", layout="split", lane_labels=("发布方", "提问方"),
    question="中国将如何实现2026年经济增长预期目标？",
    stance_labels=("发布方", "提问方"),
    participant_parties={NPC_NDRC: "中国共产党"},
    participants=(
        {"name": NPC_REPORTER, "display_name": NPC_REPORTER, "surname": None, "side": "against"},
        {"name": NPC_NDRC, "display_name": NPC_NDRC, "surname": "郑", "party": "中国共产党", "side": "for"},
    ),
    speaker_cues=((0.0, 16.0, NPC_REPORTER), (16.0, 245.0, NPC_NDRC)),
    voice_refs={NPC_REPORTER: (NPC_SOURCE, 66, 7), NPC_NDRC: (NPC_SOURCE, 108, 7)},
    context_bias=("郑栅洁", "国家发改委", "全国人大", "提质增效", "逆周期", "跨周期", "集成效应", "叠加效应",
                  "组合拳", "预期目标", "十五五", "六万亿", "全球瞩目", "惠及人民群众"),
    translation_glossary={NPC_REPORTER: "RT reporter", NPC_NDRC: "Zheng Shanjie",
                          "国家发改委": "National Development and Reform Commission (NDRC)",
                          "全国人大": "National People's Congress", "十五五": "15th Five-Year Plan"},
    briefing="2026年3月6日，十四届全国人大四次会议召开经济主题记者会。"
             "俄罗斯RT电视台记者询问中国将如何实现政府工作报告中的经济增长预期目标。"
             "国家发展和改革委员会主任郑栅洁作答。",
)

BUILT_IN = {s.id: s for s in (CAMERON, BREXIT, PMQS, SPAIN_DEBATE, DUMA, NPC)}
DEFAULT = CAMERON.id


def load_imported() -> dict[str, SessionConfig]:
    out = {}
    for path in sorted(IMPORTED.glob("*.json")) if IMPORTED.exists() else []:
        try:
            raw = json.loads(path.read_text())
            if not isinstance(raw, dict):
                continue
            data = dict(raw)
            if "source_language" not in data and "audio_language" in data:
                data["source_language"] = data["audio_language"]
            data = {k: v for k, v in data.items() if k in _CONFIG_FIELDS}
            if "voice_refs" in data:
                data["voice_refs"] = {k: tuple(v) for k, v in (data["voice_refs"] or {}).items()}
            # Older Parliamentlive imports applied Commons defaults in both chambers.
            if data.get("parliamentlive_event") and is_lords(data.get("house") or "") and data.get("uk_commons", True):
                data["uk_commons"] = False
                if data.get("chair") in ("Mr Speaker", "John Bercow", "Lindsay Hoyle"):
                    data["chair"] = "Lord Speaker"
                if data.get("voice_refs", {}).get("Mr Speaker") == BERCOW:
                    del data["voice_refs"]["Mr Speaker"]
            if "government_parties" in data:
                data["government_parties"] = tuple(data["government_parties"] or ())
            for name in ("stance_labels", "vote_keywords", "context_bias", "output_languages", "script"):
                if name in data:
                    if data[name] is None:
                        data.pop(name)
                    else:
                        data[name] = tuple(data[name])
            for name in ("topics", "speaker_cues"):
                if name in data:
                    if data[name] is None:
                        data.pop(name)
                    else:
                        data[name] = tuple(tuple(t) for t in data[name])
            if "participants" in data:
                data["participants"] = tuple(data["participants"] or ())
            if not isinstance(data.get("workspace_id", "default"), str) or not data.get("workspace_id", "default"):
                data.pop("workspace_id", None)
            if data.get("owner_id") is not None and not isinstance(data["owner_id"], str):
                data["owner_id"] = str(data["owner_id"])
            if "lane_labels" in data and data["lane_labels"] is not None:
                if not isinstance(data["lane_labels"], (list, tuple)):
                    raise ValueError(f"lane_labels must be a list, not {data['lane_labels']!r}")
                data["lane_labels"] = tuple(data["lane_labels"])
            if "as_of" in data:
                data["as_of"] = _iso_date_or_none(data["as_of"])  # never let a bad cutoff drop the session
            if "bills" in data:
                data["bills"] = normalize_bills(data["bills"])  # nor a malformed Bill binding
            cfg = SessionConfig(**data)
            out[cfg.id] = cfg
        except (ValueError, TypeError, KeyError):
            continue
    return out


OVERRIDE_FIELDS = ("bills",)


def load_overrides() -> dict[str, SessionConfig]:
    """Built-in sittings with their persisted Desk overrides applied (malformed overrides are ignored)."""
    out = dict(BUILT_IN)
    folder = IMPORTED / "overrides"
    for sid, cfg in BUILT_IN.items():
        path = folder / f"{sid}.json"
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text())
            changes = {name: normalize_bills(raw.get(name)) for name in OVERRIDE_FIELDS
                       if isinstance(raw, dict) and name in raw}
            out[sid] = replace(cfg, **changes)
        except (OSError, ValueError, TypeError):
            continue
    return out


def all_sessions() -> dict[str, SessionConfig]:
    return {**load_overrides(), **load_imported()}


# Serialises every read-replace-save of a sitting's config (Desk settings, Bill bindings): two writers never save
# from the same stale copy. Saving a built-in sitting writes its override to `_local/sessions`, which
# `all_sessions` loads over the built-in one, so a manual edit survives a restart.
CONFIG_LOCK = threading.RLock()


def update_config(session_id: str, change) -> SessionConfig | None:
    """`change(current) -> new | current`, applied to the sitting's config as it is on disk now, under
    `CONFIG_LOCK`; saved when it changed. Returns the config in force afterwards (None for an unknown sitting)."""
    with CONFIG_LOCK:
        current = all_sessions().get(session_id)
        if current is None:
            return None
        new = change(current)
        if new is not None and new is not current and new != current:
            new.save()
            return new
        return current
