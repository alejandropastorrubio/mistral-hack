"""Sessions the live dashboard can follow.

A session is a sitting of the House plus where its audio, video and official speaker feed
come from. Everything here is known before the sitting starts (order paper, who chairs it,
the motion); nothing is taken from the transcript or from later results.

To follow another sitting, add an entry: the parliamentlive.tv event id gives the official
speaker log (archived sittings) and the Parliament Now feed covers sittings that are live now.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class SessionConfig:
    id: str
    title: str                     # what the dashboard calls the sitting
    house: str
    date: str                      # ISO date of the sitting
    clip_start_utc: str            # UTC time of second 0 of the video
    video: str                     # served under /media/
    parliamentlive_event: str | None
    chair: str                     # who "Mr Speaker" is that day
    government_parties: tuple[str, ...]
    briefing: str                  # neutral context known before the sitting
    question: str | None = None    # the decision before the House, in plain English
    motion: str | None = None      # the formal motion, if there is one
    stance_labels: tuple[str, str] = ("For", "Against")   # how to name each side of the question
    topics: tuple[tuple[str, str], ...] = ()   # topic list for block 2 (slug, label); empty = its defaults
    vote_keywords: tuple[str, ...] = ()   # recent divisions worth showing on a speaker card
    voice_refs: dict[str, tuple[float, float]] = field(default_factory=dict)  # name -> (start, seconds)
    context_bias: tuple[str, ...] = ()
    start_at: float = 0.0          # where the player opens
    discover_question: bool = False   # one agenda item covered by this recording
    audio_language: str = "en"
    uk_commons: bool = True
    speaker_cues: tuple[tuple[float, float, str], ...] = ()  # time-limited handovers verified in the recording
    participant_parties: dict[str, str] = field(default_factory=dict)
    live: bool = False             # a sitting happening now: re-read the speaker log as it grows

    def public(self) -> dict:
        return {"id": self.id, "title": self.title, "house": self.house, "date": self.date,
                "clip_start_utc": self.clip_start_utc, "video": f"/media/{self.video}",
                "chair": self.chair, "government_parties": list(self.government_parties),
                "uk_commons": self.uk_commons, "discover_question": self.discover_question, "question": self.question, "motion": self.motion, "start_at": self.start_at,
                "stance_labels": list(self.stance_labels),
                "feed": "parliamentlive" if self.parliamentlive_event else "voice-only"}

    @property
    def video_path(self) -> Path:
        return ROOT / "_local/video" / self.video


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
    motion=("That this House approves the negotiated withdrawal agreement and the framework "
            "for the future relationship between the United Kingdom and the European Union."),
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
    # Voice library: short clips of the regular voices. In production this is built
    # automatically from earlier sittings, using the official log to label each clip.
    voice_refs={"Theresa May": (430.6, 11.8), "Sir Edward Leigh": (472.7, 11.2),
                "Mr Speaker": (549.8, 7.7), "Nigel Dodds": (650.7, 9.3),
                "Ian Blackford": (1012.8, 7.2)},
    context_bias=("backstop", "Withdrawal Agreement", "Political Declaration", "Northern Ireland",
                  "Article 50", "DUP", "Belfast Agreement", "Brexit", "Theresa May", "Bercow",
                  "Leigh", "Dodds", "Blackford", "Corbyn", "Vienna Convention", "customs union"),
    start_at=0.0,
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
    context_bias=("Burnham", "Badenoch", "welfare", "Milburn", "NHS", "Hoyle"),
    start_at=130.0,
)

EUROPEAN_COUNCIL = SessionConfig(
    id="2016-02-22-european-council", title="European Council statement",
    house="House of Commons", date="2016-02-22", clip_start_utc="2016-02-22T15:30:23Z",
    video="european-council-opening.mp4", parliamentlive_event="0efcd00b-79dd-4536-8eef-cfe29ccb6dab",
    chair="John Bercow", government_parties=("Conservative",), discover_question=True,
    briefing="David Cameron is Prime Minister. House of Commons, 22 February 2016.",
)

SPAIN_DEBATE = SessionConfig(
    id="2026-11-19-sanchez-feijoo", title="Pedro Sánchez and Alberto Núñez Feijóo",
    house="Academia de Televisión · Electoral debate", date="2026-11-19",
    clip_start_utc="2026-11-19T21:00:00Z", video="sanchez-feijoo-2026-11-19.mp4",
    parliamentlive_event=None, chair="María Casado", government_parties=("PSOE",),
    audio_language="es", uk_commons=False,
    participant_parties={"Pedro Sánchez": "PSOE", "Alberto Núñez Feijóo": "PP"},
    speaker_cues=((149.7, 180.2, "María Casado"), (181.5, 264.0, "Alberto Núñez Feijóo"),
                  (265.2, 268.1, "María Casado"), (268.2, 355.2, "Pedro Sánchez"),
                  (356.2, 407.8, "María Casado")),
    voice_refs={"María Casado": (24, 9), "Alberto Núñez Feijóo": (186, 10), "Pedro Sánchez": (289, 9)},
    context_bias=("Sánchez", "Feijóo", "María Casado", "PP", "PSOE", "Puigdemont"),
    briefing="Spanish electoral debate, moderated by María Casado. Pedro Sánchez represents PSOE "
             "and Alberto Núñez Feijóo represents PP. They discuss several questions. Preserve quotations in Spanish.",
    topics=(("housing", "Housing"), ("economy", "Economy and taxation"), ("public-services", "Public services"),
            ("corruption", "Corruption and democratic reform"), ("migration", "Migration and foreign policy")),
    start_at=174,
)

SESSIONS = {s.id: s for s in (BREXIT, PMQS, EUROPEAN_COUNCIL, SPAIN_DEBATE)}
DEFAULT = BREXIT.id
