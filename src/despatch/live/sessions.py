"""Sittings the live dashboard can follow.

A sitting is a recording (or live stream) of the House plus what is known before it starts:
who chairs it, the question before the House, a short neutral briefing. Nothing here comes from
the transcript or from later results.

Built-in sittings are below. Sittings imported from parliamentlive.tv (see catalog.py) are saved
as JSON under _local/sessions/ and loaded with the same fields.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
VIDEO_DIR = ROOT / "_local/video"
IMPORTED = ROOT / "_local/sessions"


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
    audio_language: str = "en"
    uk_commons: bool = True
    speaker_cues: tuple[tuple[float, float, str], ...] = ()  # time-limited handovers verified in the recording
    portraits: dict[str, str] = field(default_factory=dict)
    participant_parties: dict[str, str] = field(default_factory=dict)
    imported: bool = False
    mic: bool = False              # our own debate, from the microphone: voices enrolled at the start
    participants: tuple = ()       # ({"name", "side": for|against|neutral}, ...) for mic debates
    script: tuple = ()             # rehearsed speaking order (names), if any

    def public(self) -> dict:
        return {"id": self.id, "title": self.title, "house": self.house, "date": self.date,
                "clip_start_utc": self.clip_start_utc, "video": f"/media/{self.video}" if self.has_video else None,
                "chair": self.chair, "government_parties": list(self.government_parties),
                "question": self.question, "stance_labels": list(self.stance_labels),
                "uk_commons": self.uk_commons, "start_at": self.start_at, "imported": self.imported,
                "available": self.mic or self.has_video or bool(self.parliamentlive_event),
                "live": self.live, "parliamentlive_event": self.parliamentlive_event,
                "mic": self.mic, "participants": [dict(p) for p in self.participants], "script": list(self.script),
                "feed": "parliamentlive" if self.parliamentlive_event else "voice-only"}

    def participant(self, name: str) -> dict | None:
        from .feeds import key
        return next((p for p in self.participants if key(p["name"]) == key(name)), None)

    @property
    def voice_dir(self) -> Path:
        return ROOT / "_local/voices" / self.id

    @property
    def has_video(self) -> bool:
        return bool(self.video) and (VIDEO_DIR / self.video).is_file()

    @property
    def video_path(self) -> Path:
        return VIDEO_DIR / self.video

    def save(self):
        IMPORTED.mkdir(parents=True, exist_ok=True)
        (IMPORTED / f"{self.id}.json").write_text(json.dumps(asdict(self), indent=2))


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
    audio_language="es", uk_commons=False,
    portraits={"Pedro Sánchez": "/portraits/sanchez.jpg", "Alberto Núñez Feijóo": "/portraits/feijoo.jpg"},
    participant_parties={"Pedro Sánchez": "PSOE", "Alberto Núñez Feijóo": "PP"},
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
)

BUILT_IN = {s.id: s for s in (CAMERON, BREXIT, PMQS, SPAIN_DEBATE)}
DEFAULT = CAMERON.id


def load_imported() -> dict[str, SessionConfig]:
    out = {}
    for path in sorted(IMPORTED.glob("*.json")) if IMPORTED.exists() else []:
        try:
            raw = json.loads(path.read_text())
            raw["voice_refs"] = {k: tuple(v) for k, v in raw.get("voice_refs", {}).items()}
            for name in ("government_parties", "stance_labels", "vote_keywords", "context_bias"):
                raw[name] = tuple(raw.get(name) or ())
            raw["topics"] = tuple(tuple(t) for t in raw.get("topics") or ())
            raw["participants"] = tuple(raw.get("participants") or ())
            raw["script"] = tuple(raw.get("script") or ())
            out[raw["id"]] = SessionConfig(**raw)
        except (ValueError, TypeError, KeyError):
            continue
    return out


def all_sessions() -> dict[str, SessionConfig]:
    return {**BUILT_IN, **load_imported()}
