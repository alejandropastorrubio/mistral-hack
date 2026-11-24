# Reusable open source, open data, models and research for Marx

*Scouting report, 24 November 2026. Scope: everything we could reuse directly to make Marx the best live political-debate intelligence product. Mistral stays the LLM and ASR; other open models are helpers only. Pricing and accounts are out of scope.*

**How this was checked.** Repository metadata (licence, stars, last push, archived flag) comes from the GitHub API on 2026-11-24. Licences were read from the LICENSE file or README itself whenever GitHub reported `NOASSERTION` or nothing. Model and dataset licences come from the Hugging Face API tags and model cards. Public APIs were called with `curl` from this machine on 2026-11-24, while the House of Commons was sitting. Each claim is marked:

- **[tested]**: we called the endpoint or ran the code ourselves today.
- **[read]**: we read it at source (licence file, README, official page).
- **[unverified]**: it comes from secondary sources or memory and needs checking before we rely on it.

---

## 0. The ten things that matter most

1. **We can ingest Parliament's live video on the server, with no browser.** [tested] parliamentlive.tv streams through Red Bee Media's "exposure" API. An anonymous session token returns an **unencrypted HLS** master playlist (`drm: None`) with these parts:
   - audio-only AAC renditions (64, 96 and 160 kbps);
   - video from 180p to 1080p;
   - a **live English closed-caption WebVTT track**;
   - `EXT-X-PROGRAM-DATE-TIME` (wall-clock UTC);
   - a **DVR window back to the start of the event**.

   `ffmpeg` turned 6 s of today's live Commons audio into 16 kHz mono PCM (RMS ≈ 1,360, so real signal). This removes our biggest robustness flaw: the browser owning the feed, so that a second viewer starts a second transcription. The legal caveat is in item 3.
2. **The same HLS server accepts `?start=…&end=…`** [tested]. It returns a closed VOD playlist (`#EXT-X-ENDLIST`) for any UTC window. This gives us exact backfill after a crash and frame-accurate clip extraction without any guesswork about offsets.
3. **Parliament's video is *not* under the Open Parliament Licence.** [read] The parliamentlive.tv *Downloading and Sharing Terms* say four things that matter to us:
   - the material may be used "only to make a fair and accurate report";
   - it may **not** be used "for corporate, commercial, or professional purposes";
   - it may not be "edit[ed], alter[ed], add[ed] to";
   - it does not apply to commercial use at all.

   A paid Marx therefore needs a **Parliamentary Recording Unit (PRU) licence** (pru@parliament.uk). Text data (Hansard, the APIs) is under the OPL and is fine for commercial use with attribution. See §9.
4. **There is an official clip mechanism we can use today.** [tested] `GetShareVideo/{event}?in=…&out=…` returns an embeddable official player with in and out points (`videoplayback.parliamentlive.tv/Player/Index/{event}?in=…&out=…`). Linking or embedding a clip is the lowest-risk clip path.
5. **The Hansard API gives `MemberId` plus a wall-clock `Timecode` for many contributions.** [tested] This is the key to >95 % speaker naming. It lets us auto-label hundreds of hours of archive video, which gives us three things:
   - an MP voice library and face gallery for all 650 MPs;
   - an evaluation set for speaker attribution;
   - retroactive correction of live turns once Hansard is published.
6. **Spain has per-speech, speaker-labelled video in open data.** [tested] The Congreso's `IntervencionesCronologicamente` JSON (2,300 rows in today's file) gives the speaker (`ORADOR`), the start and end time, and a **direct MP4 per intervention**. Its reuse conditions are verified (cite the source, do not alter, give the date). The Senado's open data is CC BY 4.0 [read].
7. **The EU Parliament is the most reuse-friendly legislature.** [read] Its open data is CC BY 4.0 (Bureau Decision C/2025/341, Art. 4). Its audiovisual material may be reused for **commercial dissemination** if the source is acknowledged. The EP Open Data API v2 and HowTheyVote.eu's API both answered [tested].
8. **Evasion detection has a fresh benchmark and taxonomy.** SemEval-2026 Task 6 (CLARITY) has 3 clarity labels and 9 evasion strategies. The best system reached 0.89 macro-F1 on clarity with LLM prompting plus taxonomy hierarchy [read]. Its data (QEvasion) is **CC BY-NC-ND 4.0**, so we adopt the taxonomy and evaluate internally but do not train a commercial model on it.
9. **Most open fact-checking frameworks have gone stale; Full Fact's PASTEL is the exception.** Loki (last push Oct 2024), FacTool (Aug 2024) and OpenFactCheck (archived) are stale. Reuse their *ideas and prompts*, not their code. The one active, permissive library is **Full Fact's PASTEL** (Apache-2.0, pushed Nov 2026) for check-worthiness. It has pluggable backends, so we can add a Mistral backend.
10. **A Postgres-only backbone is enough for robustness.** It has three parts:
    - an append-only `events` table with idempotency keys;
    - `LISTEN/NOTIFY` to wake the SSE fan-out;
    - **DBOS Transact** (MIT) for durable steps.

    It replaces the in-memory hub and JSONL with no Redis, NATS or Temporal to run. **Mistral Workflows** (Temporal-based, public preview) is an option for the slow, human-in-the-loop paths.

---

## 1. Executive summary: top 20 reusable assets, ranked by value/effort

| # | Asset | Licence | Pipeline stage it improves | Value | Effort | Why it ranks here |
|---|---|---|---|---|---|---|
| 1 | **parliamentlive.tv HLS via Red Bee + `ffmpeg` server-side ingest** | Stream: Parliament AV terms (PRU licence for commercial). Tools: yt-dlp Unlicense, FFmpeg LGPL/GPL | Audio in → Voxtral | Very high | S–M | Fixes "browser owns the feed", the duplicate transcriptions and the turn-ID resets, all in one go. DVR plus `start/end` gives exact backfill. Tested today. |
| 2 | **Hansard API** (`hansard-api.parliament.uk`) | OPL v3.0 | Speaker ID, eval, retro-correction, "previously said" | Very high | M | `MemberId` + `Timecode` per contribution means free ground truth at scale. |
| 3 | **Postgres event log + `LISTEN/NOTIFY`** (+ asyncpg Apache-2.0) | PostgreSQL licence | Hub | Very high | M | Durable, ordered, idempotent, resumable. Our hub already speaks `Last-Event-ID`. |
| 4 | **Speaker embeddings: WeSpeaker ResNet34-LM (via pyannote) or SpeechBrain ECAPA** | CC BY 4.0 / Apache-2.0 | Who is speaking | Very high | M | A persistent library for all MPs, enrolled automatically from item 2. |
| 5 | **parliamentlive.tv speaker log + `GetShareVideo` stacks + `now-api`** (already partly used) | Parliament site terms / OPL (API) | Who is speaking, agenda | High | S | `stacks[].iasDisplayAs` gives the call list (who asks each question) before they speak. |
| 6 | **DBOS Transact (Python)** | MIT | Claim → check → review durability | High | S–M | Durable workflows and queues on the same Postgres. No new infrastructure. |
| 7 | **inspect-ai** (UK AI Security Institute) | MIT | Eval harness | High | M | Python-native, has `mistral` and `mistral_conversation` providers [read], and UK-government provenance. |
| 8 | **UK Parliament APIs**: Members, Commons/Lords Votes, Written Questions and Statements, Bills, Oral Questions/EDMs, Interests, Committees, Erskine May, What's On | OPL v3.0 | Fact-check evidence, context, roles | High | S each | All tested. Authoritative sources for "official source + literal quote". |
| 9 | **Official statistics APIs**: ONS time series JSON, ONS beta API, Eurostat, INE | OGL v3 / Eurostat reuse / INE conditions | Numeric claims | High | M | Exact figures with release dates. Tested. |
| 10 | **Official embed clips (`?in=&out=`)** | Parliament AV terms | Media outputs | High | S | Shareable clips without re-hosting footage. |
| 11 | **Face pipeline: OpenCV Zoo YuNet + SFace, Light-ASD** | MIT / Apache-2.0 / MIT | Who is speaking (on-screen confirmation) | High | M–L | Avoids InsightFace's non-commercial models. The camera follows the floor holder (see frames, §5). |
| 12 | **Full Fact PASTEL** | Apache-2.0 | Check-worthiness filter | Med–High | S–M | Active, interpretable (yes/no questions → linear score); add a Mistral backend. |
| 13 | **CLARITY / QEvasion taxonomy and results** | Data CC BY-NC-ND 4.0 | Reader ("did they answer?") | Med–High | S | A peer-reviewed label set; our current direct/partial/not addressed maps onto it. |
| 14 | **Congreso open data `Intervenciones*`** | Congreso reuse conditions | Spain: speaker labels, clips, eval | Med–High | S | Per-speech speaker, timing and MP4. |
| 15 | **hls.js + Hyperaudio Lite** | Apache-2.0 / MIT | Dashboard playback with transcript sync | Medium | S | DVR scrubbing in the browser; click a word to seek. |
| 16 | **Google Fact Check Tools API + ClaimReview** | Google API ToS | Previously fact-checked claims | Medium | S | Matches Full Fact, Maldita and Newtral checks. |
| 17 | **OpenTelemetry → Langfuse (self-host) or Mistral Studio observability** | Apache-2.0 / MIT core | Observability | Medium | S | Traces per turn and claim; cost and latency. |
| 18 | **SaT / wtpsplit sentence segmentation** | MIT (code and models) | Turn → sentence before claim split | Medium | S | Robust on unpunctuated, streaming ASR text; multilingual. |
| 19 | **ParlaMint v5.0 + ParlSpeech V2** | CC BY 4.0 / CC0 1.0 | Topic map priors, eval, ES/EU expansion | Medium | M | Speaker-and-party-tagged speeches for GB, ES and ES regions. |
| 20 | **EP Open Data API v2 + HowTheyVote.eu data/API** | CC BY 4.0 / ODbL 1.0 | EU expansion: MEPs, votes, speeches | Medium | S–M | Both tested; the most permissive video reuse of any target. |

Honourable mentions: TreeSeg (Apache-2.0, archived) for non-parliament topic segmentation; CheckThat! 2026 Task 2 numeric-claim data; IBM Project Debater datasets (CC BY-SA 3.0) as argument-mining evaluation sets; i.AI `parliament-mcp` (MIT) as reference code for Hansard and PQ semantic search; React Aria Components (Apache-2.0) for an accessible rebuild of the dashboard.

---

## 2. The big table

*Activity = last push to the default branch · GitHub stars, as of 2026-11-24. Effort: S ≤ 3 days, M ≤ 3 weeks, L > 3 weeks for one engineer.*

### 2.1 Parliamentary data and tooling

| Name | Link | Licence (exact) | Activity | What it gives us | How we'd integrate it | Effort | Risks |
|---|---|---|---|---|---|---|---|
| parliamentlive.tv HLS (Red Bee exposure API) | `https://exposure.api.redbee.live/v2/customer/UKParliament/businessunit/ParliamentLive/entitlement/{event}/play` | Footage: Parliament AV terms, **not OPL** | Live (tested today) | Unencrypted HLS: audio-only AAC, video, live WebVTT captions, PDT clock, DVR from event start, `start/end` windows | New `ingest` worker replaces the browser PCM in `live/server.py`. Audio → Voxtral, captions → cross-check | S–M | Undocumented endpoint; commercial use needs a PRU licence; the URL format may change |
| parliamentlive.tv event log | `https://parliamentlive.tv/Event/Logs/{event}` | Parliament website terms | Live | Who holds the floor, with UTC times | Already in `live/feeds.py`. Keep as the primary identity prior | — | HTML scraping; logging lag not yet measured |
| parliamentlive.tv `GetShareVideo` | `https://www.parliamentlive.tv/Event/GetShareVideo/{event}?in=&out=` | Parliament website terms | Live | Event metadata (`actualStartTime`, `playerState`), `stacks` (agenda items, with `iasDisplayAs` = MP called), embed code with in/out | Agenda priors in `live/catalog.py`; clip links in the dashboard and briefing | S | Undocumented JSON |
| Parliament Now (annunciator) | `https://now-api.parliament.uk/api/Message/message/CommonsMain/current` | OPL v3.0 | Live (tested) | Current business ("URGENT QUESTION / CIVIL SERVICE PENSION SCHEME") and sometimes the member | Already used (`ParliamentNowFeed`): session state and business label | — | Once hung for >120 s in our test; always use timeouts |
| Hansard API | `https://hansard-api.parliament.uk` | OPL v3.0 | Live (tested) | Section trees per day, debates with `MemberId`, `AttributedTo`, `Timecode`, full text; contribution search | Retro-correction, eval ground truth, voice and face enrolment, "previously said" checks | M | `Timecode` present for only some contributions; Hansard lags the live debate by hours |
| Members API | `https://members-api.parliament.uk/api` | OPL v3.0 (portraits: see §9) | Live (tested) | IDs, names, party, constituency, roles, portraits | Already used (`live/members.py`): canonical IDs for every event | S | Portrait licence is not OPL |
| Commons Votes / Lords Votes | `https://commonsvotes-api.parliament.uk/data`, `https://lordsvotes-api.parliament.uk/data` | OPL v3.0 | Live (tested) | Divisions and member votes | Already used (`factcheck/library.py`). Add Lords and per-member vote history | S | — |
| Written Questions and Statements | `https://questions-statements-api.parliament.uk/api` | OPL v3.0 | Live (tested) | 713,677 written questions and answers; written ministerial statements | Evidence source with literal ministerial answers (figures) | S | `searchTerm` returned HTTP 500 once in testing; retry or paginate |
| Bills | `https://bills-api.parliament.uk/api/v1` | OPL v3.0 | Live (tested) | Bills, stages, sponsors, publications | Context notes ("this Bill is at 2nd reading") | S | — |
| Oral Questions and EDMs | `https://oralquestionsandmotions-api.parliament.uk` | OPL v3.0 | Live (tested) | Tabled oral questions (UIN, asking member), EDMs | PMQs and departmental questions: who asks what, in order, before they stand | S | — |
| Committees, Interests, Erskine May, What's On, Statutory Instruments | `committees-api`, `interests-api`, `erskinemay-api`, `whatson-api`, `statutoryinstruments-api` `.parliament.uk` | OPL v3.0 | Live (SI API was down: "Service temporarily unavailable") | Committee membership and evidence; registered interests; procedure; calendar | Interests feed "declared interest" notes; What's On schedules ingest workers | S | — |
| i.AI `parliament-mcp` | https://github.com/i-dot-ai/parliament-mcp | MIT | 2026-11-21 · 31 stars | MCP server (13 tools) over the Parliament APIs + Qdrant semantic search of Hansard and PQs | Reference code for loaders and chunking; could be exposed to Mistral agents as an MCP tool | S | Assumes Azure OpenAI embeddings; would need swapping to `mistral-embed` |
| `kupad95/uk-parliament-mcp-server` | https://github.com/kupad95/uk-parliament-mcp-server | MIT | 2026-04-08 · 9 stars | Alternative UK Parliament MCP | Reference only | S | Small, low activity |
| TheyWorkForYou | https://github.com/mysociety/theyworkforyou | BSD-3-Clause-style (FaxYourMP Ltd); bundled HTMLPurifier LGPL | 2026-11-17 · 265 stars | Site code; API (paid tiers; 10 calls/day free) | Study only; use its XML data, not its code | — | API terms: attribution "Data service provided by TheyWorkForYou" |
| parlparse (TWFY/PublicWhip data) | https://github.com/mysociety/parlparse | **AGPL-3.0-or-later** | 2026-11-21 · 71 stars | `members/people.json` (cross-walk of person IDs across UK parliaments); scraped Hansard XML with `person_id` | Use the **data** (download), not the code. A build-time ID cross-walk | S | AGPL code; TWFY's own member lists are CC BY-SA 2.5 per its API terms [read] |
| TWFY scraped XML | `https://www.theyworkforyou.com/pwdata/scrapedxml/debates/debates2026-11-18a.xml` | Hansard: OPL; TWFY lists: CC BY-SA 2.5 | Daily (tested) | Speech-level Hansard with stable TWFY person IDs | Alternative Hansard source for back-filling the eval set | S | `data.theyworkforyou.com` timed out in our test |
| SayIt | https://github.com/mysociety/sayit | AGPL-3.0-or-later | **2020-04-14** (inactive) · 110 stars | Transcript publishing model (Akoma Ntoso) | Design reference only | — | Dead project |
| twfy-votes | https://github.com/mysociety/twfy-votes | AGPL-3.0-or-later | 2024-08-29 · 0 stars | Voting-record analysis | Study only | — | AGPL |
| OpenParliament.ca | https://github.com/michaelmulley/openparliament | **AGPL-3.0** | 2026-11-15 · 312 stars | Mature Django Hansard site: speech parsing, member pages, search, alerts | Product and UX reference; do not copy code | — | AGPL |
| Open States / Plural scrapers | https://github.com/openstates/openstates-scrapers | **GPL-3.0** | 2026-11-24 · 929 stars | US state legislature scrapers | Pattern reference (scraper framework) | — | GPL; US only |
| openstates-core / people | https://github.com/openstates/openstates-core · https://github.com/openstates/people | MIT / CC0-1.0 | 2026-11-19 | Scraper framework (MIT); people data (CC0) | `openstates-core` patterns are reusable code | S | US-centric |
| ParlaMint v5.0 | http://hdl.handle.net/11356/2004 · https://github.com/clarin-eric/ParlaMint | Corpora **CC BY 4.0**; repo has no licence file | 2026-11-23 · 88 stars | 29 parliaments incl. **GB, ES, ES-CT, ES-GA, ES-PV**, 2015 to mid-2022, speaker, role, party, gender, minister flag | Topic and stance priors, multilingual eval, Spanish regional expansion | M | TEI XML is heavy; ends in 2022 |
| ParlSpeech V2 | https://doi.org/10.7910/DVN/L4OAKN | **CC0 1.0** | Released 2020-03 | 6.3 M speeches, 9 chambers incl. **UK House of Commons** and **Congreso** | Long-run speaker and party corpora for eval and topic priors | S | Stale (ends ~2018–2019); `.rds` format |
| HowTheyVote.eu (data + API) | https://github.com/HowTheyVote/data · `https://howtheyvote.eu/api/votes` | Data **ODbL 1.0** (+ DbCL 1.0); code AGPL-3.0 | 2026-11-21 · 21 stars (data), 91 stars (code) | EP roll-call votes, MEPs, groups; API (tested) | EU mode: vote evidence for MEP claims | S | ODbL share-alike on a publicly used derived database |
| EP Open Data API v2 | `https://data.europarl.europa.eu/api/v2/meps/show-current`, `/api/v2/speeches` | **CC BY 4.0** (Bureau Decision C/2025/341, Art. 4) | Live (tested) | MEPs, plenary activities and speeches, documents | EU mode: speaker metadata and agenda | S–M | JSON-LD; verbatim texts lag |
| `Hack23/European-Parliament-MCP-Server` | https://github.com/Hack23/European-Parliament-MCP-Server | Apache-2.0 | 2026-11-06 · 30 stars | EP MCP tools | Reference / agent tool | S | Small project |
| Congreso open data | `https://www.congreso.es/es/opendata/intervenciones` → `/webpublica/opendata/intervenciones/IntervencionesCronologicamente__<timestamp>.json` | Congreso *Aviso legal* reuse conditions (a–e) | Daily (tested) | Per intervention: `ORADOR`, `INICIOINTERVENCION`/`FIN`, `ENLACEDESCARGADIRECTA` (MP4), `ENLACEDIFERIDO`, initiative, phase | Spanish speaker labels, voice enrolment, clip links, eval | S | File names carry unpredictable timestamps; scrape the listing page |
| Political Watch `qhld-engine` (Qué Hacen Los Diputados, Parlamento 2030) | https://github.com/politicalwatch/qhld-engine | **AGPL-3.0** | 2026-10-16 · 3 stars | Congreso scrapers: initiatives, votes, **video interventions** (`busqueda-de-intervenciones` JSON endpoint) | Study the endpoints, then re-implement them clean-room | S | AGPL |
| Senado open data | https://www.senado.es/web/relacionesciudadanos/datosabiertos/ | **CC BY 4.0** + conditions (do not alter, cite, give the date, no endorsement) | Live | Senators, plenary votes, initiatives (XML) | Spanish Senate mode | S | Senado does not publish per-intervention speech data [unverified] |
| Civio `verba` | https://github.com/civio/verba | AGPL-3.0 | 2026-11-14 · 38 stars | Search over RTVE news transcripts since 2014 | UX reference for transcript search and clips | — | AGPL |
| Ciudadanía Inteligente (Chile) | https://github.com/ciudadanointeligente | GPL-3.0 (votainteligente, write-it) | Inactive since 2022–23 | Historical civic-tech code | Reference only | — | Stale |
| Chile Cámara open data | `https://opendata.camara.cl/camaradiputados/WServices/` | [unverified] | Reachable (HTTP 200) | SOAP web services for legislative data | Later LatAm expansion | M | SOAP; licence unchecked |

### 2.2 Fact-checking and claim pipelines

| Name | Link | Licence (exact) | Activity | What it gives us | How we'd integrate it | Effort | Risks |
|---|---|---|---|---|---|---|---|
| Full Fact **PASTEL** | https://github.com/FullFact/pastel | Apache-2.0 | 2026-11-02 · 0 stars | Check-worthiness = fixed yes/no questions → linear regression; Gemini and local-encoder backends; weight fitting | Add `PastelMistral`; use it as an interpretable "checkable" gate before the fact-checker | S–M | New, tiny community |
| Full Fact AI Trust Benchmark | https://github.com/FullFact/benchmark-public-release | Apache-2.0 | 2026-11-18 · 3 stars | Atomic-fact extraction and scoring code + SQLite data (22 questions) | Pattern for scoring our briefings; atom extraction | S | Gemini-specific |
| Full Fact `nso-stats-fetcher` | https://github.com/FullFact/nso-stats-fetcher | MIT | **Unmaintained since Jan 2026** | Tidy CPI series fetchers incl. ONS D7G7/L55O | Code reference for ONS series | S | No longer maintained |
| ClaimBuster spotter | https://github.com/utaresearch/claimbuster-spotter | **GPL-3.0** | 2023-11-29 · 87 stars | Check-worthiness model code | Study only. The API path `/claimbuster/api/v2/score/text/…` returned **404** in our test | — | GPL; API status unclear |
| ClaimBuster dataset (HF mirror) | https://huggingface.co/datasets/Nithiwat/claimbuster | CC BY-SA 4.0 (HF tag) | 2022 | 23k labelled US debate sentences | Eval set for our check-worthiness gate | S | Mirror; check the original licence |
| CheckThat! 2024 Task 1 EN | https://huggingface.co/datasets/iai-group/clef2024_checkthat_task1_en | CC BY-SA 4.0 | 2024 | Check-worthiness (political debates and tweets) | Eval set | S | Share-alike on redistribution |
| CheckThat! 2026 (CLEF) | https://checkthat.gitlab.io/clef2026/ · https://gitlab.com/checkthat_lab/clef2026-checkthat-lab | Per task [unverified for Task 2 data] | 2026 edition done (Sept 2026) | Task 2: **numeric and temporal claims** (EN 8,000, ES 2,808, AR 3,260) with evidence corpus and reasoning traces; Task 3: generating full fact-check articles | Numeric-claim eval in EN and ES; inspiration for the briefing writer | M | Data licence not confirmed |
| QuanTemp | https://github.com/factiverse/QuanTemp | **No licence file** | 2025-06-10 · 8 stars | Numeric claims benchmark (EN) | Use via CheckThat 2026 Task 2 terms only | — | Cannot copy without a licence |
| Loki / OpenFactVerification | https://github.com/Libr-AI/OpenFactVerification | MIT | **2024-10-03** · 1,166 stars | Decompose → check-worthiness → query generation → evidence → verdict pipeline | Borrow its prompt structure; do not depend on it | S | Stale |
| FacTool | https://github.com/GAIR-NLP/factool | Apache-2.0 | **2024-08-19** · 937 stars | Tool-augmented claim verification | Ideas only | — | Stale |
| OpenFactCheck | https://github.com/hasaniqbal777/openfactcheck | GPL-3.0 | **Archived** | Unified fact-check eval framework | None | — | Archived, GPL |
| DeepMind SAFE / LongFact | https://github.com/google-deepmind/long-form-factuality | Apache-2.0 (+ MIT for `third_party/factscore`) | 2026-06-18 · 698 stars | Search-augmented atomic-fact evaluation | Pattern for *evaluating* our briefing factuality | S | Uses Serper/Google search |
| FActScore | https://github.com/shmsw25/FActScore | MIT | 2025-04-13 · 465 stars | Atomic-fact precision metric | Eval metric for briefings | S | Wikipedia-oriented |
| FIRE | https://github.com/mbzuai-nlp/fire | **No licence file** | 2025-06-04 · 27 stars | Iterative retrieval-verification agent | Read the paper only | — | No licence |
| MultiClaim / SemEval-2025 Task 7 | https://zenodo.org/records/15413169 | **Research-only** (restricted access) | v2 2025-05 | 435k fact-checked claims, multilingual claim retrieval | Not usable commercially; use the *method* (multilingual embeddings + rerank) | — | Licence forbids our use |
| Google Fact Check Tools API | `GET https://factchecktools.googleapis.com/v1alpha1/claims:search?query=&languageCode=&maxAgeDays=` | Google APIs ToS | Live [read] | ClaimReview items from Full Fact, Maldita, Newtral, etc. | "Previously fact-checked" lookup before full verification | S | Needs an API key (not tested); coverage is uneven |
| Factiverse models (HF) | https://huggingface.co/Factiverse | Mostly **no licence tag**; `T5-3B-ClaimDecomp` MIT | 2023–2026 | Claim detection, decomposition, stance | Ideas; the MIT ClaimDecomp only if needed | — | Unlicensed models cannot be used |
| ONS time series + beta API | `https://www.ons.gov.uk/economy/inflationandpriceindices/timeseries/d7g7/mm23/data` · `https://api.beta.ons.gov.uk/v1/datasets` | OGL v3.0 [unverified: standard ONS terms] | Live (tested: CPI Oct 2026 = 3.6 %, released 2026-11-18) | Exact official series with release dates | Numeric-claim verifier: series lookup by CDID | M | Series discovery needs a curated CDID map |
| Eurostat API | `https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/{dataset}?geo=ES&...` | Eurostat reuse policy (CC BY 4.0) [unverified] | Live (tested) | EU statistics (JSON-stat) | EU and Spain numeric claims | M | Legacy `prc_hicp_manr` stops at 2025-12; codes changed in 2026 (verify) |
| INE Tempus3 API | `https://servicios.ine.es/wstempus/js/ES/DATOS_SERIE/{code}?nult=1` | INE reuse conditions (Ley 37/2007) [unverified] | Live (tested) | Spanish official series | Spain numeric claims | M | `IPC251856` last value is Dec 2025: series rebased, so map to current codes |
| GOV.UK Search API | `https://www.gov.uk/api/search.json?q=` | OGL v3.0 | Live (tested) | Official publications | Already used (`factcheck/retrieval.py`) | — | — |

### 2.3 Debate understanding

| Name | Link | Licence (exact) | Activity | What it gives us | How we'd integrate it | Effort | Risks |
|---|---|---|---|---|---|---|---|
| SemEval-2026 Task 6 CLARITY | https://konstantinosftw.github.io/CLARITY-SemEval-2026/ · https://aclanthology.org/2026.semeval-1.449/ | Paper (ACL, CC BY 4.0 [unverified]) | 2026 | Taxonomy: Clear Reply / Ambivalent / Clear Non-Reply + 9 strategies; best 0.89 / 0.68 macro-F1 | Re-label the reader output on this taxonomy; prompt design follows the winning hierarchical prompting | S | US interviews, not Westminster |
| QEvasion dataset | https://huggingface.co/datasets/ailsntua/QEvasion | **CC BY-NC-ND 4.0** | 2025-10 | 3,448 train + 308 val QA pairs | Internal eval only; ask the authors for commercial permission | S | NC-ND: no commercial use, no derivatives |
| IBM Project Debater datasets | https://research.ibm.com/labs/israel/project-debater-datasets | **CC BY-SA 3.0** (© Wikipedia, © IBM 2014) | Static | Claims and evidence, argument quality (30k), ASR debate argument sentences, multilingual XArgMining | Eval sets for argument extraction and quality ranking | S | Share-alike; mostly Wikipedia text |
| IBM ArgQ 30k (HF) | https://huggingface.co/datasets/ibm-research/argument_quality_ranking_30k | HF tag says CC BY 3.0 (IBM page says CC BY-SA) | 2023 | Argument quality + stance | Quality score eval | S | Licence inconsistency; assume CC BY-SA |
| TARGER | https://github.com/achernodub/targer | **No licence file** | 2019 | Argument-mining tagger | None | — | Unlicensed, stale |
| BEADS (Bias Evaluation Across Domains) | https://huggingface.co/datasets/shainar/BEAD | `creativeml-openrail-m` (HF tag) | 2025-06 | Bias, toxicity and sentiment labels, incl. political news | Low value: not debate-specific | — | Odd licence for a dataset |
| SaT / wtpsplit | https://github.com/segment-any-text/wtpsplit · `segment-any-text/sat-12l-sm` | MIT (code and model) | 2026-11-05 · 1,383 stars | Sentence segmentation of unpunctuated or streaming text, multilingual (EN and ES included) | Split Voxtral text into sentences before `analysis/analyzer.py` | S | Small CPU or GPU cost |
| TreeSeg | https://github.com/AugmendTech/treeseg | Apache-2.0 | **Archived** · 56 stars | Hierarchical unsupervised topic segmentation (embeddings + divisive clustering) | Mic or TV debates with no agenda: swap in `mistral-embed` | S | Archived (vendor it) |
| `unsupervised_topic_segmentation` | https://github.com/gdamaskinos/unsupervised_topic_segmentation | MIT | Old | BERT-embedding TextTiling baseline | Baseline | S | — |
| BERTopic | https://github.com/MaartenGr/BERTopic | MIT | 2026-11-14 · 7,972 stars | Cross-session topic modelling | Long-run topic taxonomy for `graph/taxonomy.py` | M | Must be tuned to stay stable |
| Zero-shot NLI (DeBERTa-v3 large zeroshot v2.0) | https://huggingface.co/MoritzLaurer/deberta-v3-large-zeroshot-v2.0 | MIT | — | Cheap entailment and contradiction | Helper: flag "contradicts previous statement" candidates for Mistral | S | English-centric |
| Election pledges (CPPP scheme) | Fornaciari et al. 2021 (ACL Findings) | Paper; data licence [unverified] | — | Pledge definition: "a statement that can be tested for fulfilment" | Promise extraction prompt + `commitment` event type | S | No open UK dataset |
| PromiseEval / ML-Promise | https://sites.google.com/view/promiseeval/promiseeval | [unverified] | SemEval-2025 Task 6 | Promise + evidence + timing labels (ESG reports) | Schema inspiration only | — | Corporate ESG, not politics |
| Fallacy datasets (logical-fallacy, MAFALDA, ElecDeb60to20) | https://github.com/causalNLP/logical-fallacy · https://github.com/ChadiHelwe/MAFALDA · https://github.com/pierpaologoffredo/ElecDeb60to20 | **No licence files** | 2023–2024 | Fallacy labels (ElecDeb: US presidential debates) | Study only | — | Unlicensed; reputational risk of labelling MPs' "fallacies" |

### 2.4 Speech and speaker identification

| Name | Link | Licence (exact) | Activity | What it gives us | How we'd integrate it | Effort | Risks |
|---|---|---|---|---|---|---|---|
| pyannote.audio | https://github.com/pyannote/pyannote-audio | MIT | v4.1.1 (2026-11-19) · 10,838 stars | Diarization, embeddings, overlap detection | Offline re-diarization and enrolment tooling | S–M | Models are gated |
| pyannote `speaker-diarization-community-1` | https://huggingface.co/pyannote/speaker-diarization-community-1 | **CC BY 4.0**, gated (accept conditions, HF token) | 2025-09 | DER e.g. AMI-IHM 17.0, VoxConverse 11.2; `exclusive_speaker_diarization` output | Offline cross-check of Voxtral diarization; archive enrolment | S | Gating and attribution |
| `pyannote/wespeaker-voxceleb-resnet34-LM` | https://huggingface.co/pyannote/wespeaker-voxceleb-resnet34-LM | CC BY 4.0 (not gated) | 5.3 M downloads | 256-d speaker embeddings | **Primary voice-library embedder** | S | VoxCeleb domain (but celebrity speech is close to ours) |
| SpeechBrain ECAPA-TDNN | https://huggingface.co/speechbrain/spkrec-ecapa-voxceleb | Apache-2.0 | SpeechBrain v1.1.2 (2026-10-14) | 192-d embeddings (model card reports ~0.8 % EER on VoxCeleb1 [unverified]) | Second embedder for score fusion | S | — |
| NVIDIA NeMo (now `NVIDIA-NeMo/Speech`) | https://github.com/NVIDIA-NeMo/Speech | Apache-2.0 | v3.0.0 · 18,784 stars | TitaNet, Sortformer diarizers | Optional | M | Heavy dependency |
| TitaNet-L | https://huggingface.co/nvidia/speakerverification_en_titanet_large | CC BY 4.0 | 2023 | Speaker embeddings | Optional third embedder | S | — |
| Streaming Sortformer | `nvidia/diar_streaming_sortformer_4spk-v2` (CC BY 4.0) · v1 is **CC BY-NC 4.0** · v2.1 "other" | Mixed | 2026-09 | Streaming 4-speaker diarization | Only v2 is usable commercially | M | Licence varies by version |
| WeSpeaker | https://github.com/wenet-e2e/wespeaker | Apache-2.0 | 2026-09-22 · 1,477 stars | Training and recipes; ResNet293 (CC BY 4.0) | Fine-tune on Parliament audio later | M | — |
| 3D-Speaker | https://github.com/modelscope/3D-Speaker | Apache-2.0 | 2025-12 · 3,226 stars | CAM++, ERes2Net embeddings, diarization | Alternative embedder | M | — |
| WhisperX | https://github.com/m-bain/whisperX | BSD-2-Clause | v3.8.6 · 25,639 stars | wav2vec2 forced alignment → word timestamps | Use only the **alignment** step on Voxtral text, for captions and clips | S–M | Alignment models vary by licence |
| wav2vec2 aligners | `facebook/wav2vec2-base-960h`, `jonatasgrosman/wav2vec2-large-xlsr-53-{english,spanish}` | Apache-2.0 | — | CTC alignment | Word timing for EN and ES | S | — |
| `ctc-forced-aligner` | https://github.com/MahmoudAshraf97/ctc-forced-aligner | BSD-2 code; default MMS model **CC BY-NC 4.0** | 2026-11-17 | Multilingual alignment | Only with an Apache-licensed model | S | NC default model |
| Silero VAD | https://github.com/snakers4/silero-vad | MIT | 2026-11-23 · 10,758 stars | Voice activity detection | Pick clean enrolment segments | S | — |
| OpenCV Zoo YuNet + SFace | https://github.com/opencv/opencv_zoo | YuNet MIT; SFace Apache-2.0 | 2026-10-20 | Face detection and recognition (ONNX, CPU) | Face gallery of MPs → on-screen identity signal | M | Biometric data (GDPR Art. 9) |
| Light-ASD | https://github.com/Junhua-Liao/Light-ASD | MIT | 2025-03 · 197 stars | Active speaker detection (is the visible face talking?) | Gate the face signal | M | Trained on AVA (CC BY 4.0) |
| TalkNet-ASD | https://github.com/TaoRuijie/TalkNet-ASD | MIT | 2023 · 522 stars | Active speaker detection | Alternative | M | Stale |
| InsightFace | https://github.com/deepinsight/insightface | Code MIT; **models non-commercial research only** (contact for licence) | 2026-10-19 · 30,292 stars | Best-known face recognition | **Avoid** unless licensed | — | Non-commercial models |
| PaddleOCR / EasyOCR / docTR | https://github.com/PaddlePaddle/PaddleOCR · https://github.com/JaidedAI/EasyOCR · https://github.com/mindee/doctr | Apache-2.0 (all three) | Active | OCR | Only for broadcaster feeds with lower-thirds (not parliamentlive.tv; see §5) | S | Low value for UK |
| pyannote-metrics / dscore | https://github.com/pyannote/pyannote-metrics · https://github.com/nryant/dscore | MIT / BSD-2 | Active | DER, JER and identification error rate | Eval harness metrics | S | — |

### 2.5 Media outputs

| Name | Link | Licence (exact) | Activity | What it gives us | How we'd integrate it | Effort | Risks |
|---|---|---|---|---|---|---|---|
| FFmpeg | https://ffmpeg.org | LGPL-2.1+ (GPL with GPL components) | Active | HLS → PCM, clips, subtitle burn-in, WebVTT | Ingest worker and clip service (run as a binary, no linking) | S | GPL builds include x264 (fine as a separate process) |
| yt-dlp (Red Bee extractor) | https://github.com/yt-dlp/yt-dlp | Unlicense | 2026-11-23 · 210k stars | The canonical reference for the Red Bee flow (`extractor/redbee.py`) | Already a dependency; we can call Red Bee directly | — | — |
| Streamlink | https://github.com/streamlink/streamlink | BSD-2-Clause | 2026-11-18 · 11,997 stars | Robust HLS fetching | Optional alternative to raw `ffmpeg -i` | S | — |
| hls.js | https://github.com/video-dev/hls.js | Apache-2.0 | 2026-11-23 · 17,065 stars | HLS playback in browsers, DVR, subtitle tracks | Dashboard player from our own proxy or the official URL | S | Hotlinking needs a licence |
| Shaka Player | https://github.com/shaka-project/shaka-player | Apache-2.0 | Active · 8,286 stars | HLS/DASH player | Alternative | S | — |
| media-chrome / Vidstack | https://github.com/muxinc/media-chrome · https://github.com/vidstack/player | MIT / MIT | Active | Accessible player UI web components | Player chrome (captions toggle, keyboard) | S | — |
| Hyperaudio Lite | https://github.com/hyperaudio/hyperaudio-lite | MIT | 2026-10-30 · 183 stars | Interactive transcript: words linked to media time, click to seek, highlight as it plays | Live transcript panel | S | Needs word timings |
| BBC react-transcript-editor | https://github.com/bbc/react-transcript-editor | MIT | 2026-11-11 · 625 stars | Transcript correction UI | Human correction mode (if React) | M | React |
| wavesurfer.js | https://github.com/katspaugh/wavesurfer.js | BSD-3-Clause | 2026-11-24 · 10,480 stars | Waveform scrubber | Clip editor | S | — |
| peaks.js (BBC) | https://github.com/bbc/peaks.js | **LGPL-3.0** | Active | Waveform UI | Prefer wavesurfer (licence) | — | LGPL in a JS bundle is awkward |
| vis-timeline | https://github.com/visjs/vis-timeline | Apache-2.0 OR MIT | Active | Timeline component | Agenda and speaker timeline | S | — |
| FunClip | https://github.com/modelscope/FunClip | MIT | 2026-11-01 · 6,629 stars | LLM-driven clipping with SRT | Pattern for "clip by query" | S | Built for FunASR/Paraformer |
| auto-editor | https://github.com/WyattBlue/auto-editor | Unlicense | Active · 6,089 stars | Silence trimming | Tighten clips | S | Footage may not be "edited" (see §9) |
| LINE Lighthouse | https://github.com/line/lighthouse | Apache-2.0 | 2026-11-01 · 275 stars | Moment retrieval and highlight detection | Optional; our own signals beat it | M | Generic, not political |

### 2.6 Robust real-time architecture

| Name | Link | Licence (exact) | Activity | What it gives us | How we'd integrate it | Effort | Risks |
|---|---|---|---|---|---|---|---|
| PostgreSQL (+ `LISTEN/NOTIFY`) | https://www.postgresql.org | PostgreSQL Licence | — | Durable ordered log, wake-ups, snapshots, FTS | Replace `hub/store.py` memory and JSONL | M | NOTIFY payload ≤ 8,000 bytes (send `seq` only); no LISTEN through PgBouncer transaction pooling |
| asyncpg | https://github.com/MagicStack/asyncpg | Apache-2.0 | Active · 8,124 stars | Async driver with LISTEN support | Hub and API | S | (psycopg 3 is LGPL-3.0, also fine dynamically) |
| DBOS Transact (Python) | https://github.com/dbos-inc/dbos-transact-py | MIT | 3.6.0 (2026-11-17) · 1,700 stars | Durable workflows, durable queues with concurrency limits, scheduling, on Postgres | claim → evidence → verdict → review as checkpointed steps; Mistral rate limits via queue concurrency | S–M | Young project; workflow code must be deterministic |
| Mistral Workflows | https://docs.mistral.ai/studio/workflows/overview | Hosted (Public Preview); powered by Temporal | 2026 | Durable workflows, signals, human-in-the-loop, OTel traces; hybrid (workers in our infra) | Slow paths: deep fact-checks with human approval, end-of-sitting briefing | M | Preview; 2 s between activities; 2 MB payload limit; hosted orchestrator |
| Temporal | https://github.com/temporalio/temporal | MIT | v1.32.2 · 24,580 stars | The gold-standard durable execution | Only if we outgrow DBOS | L | Ops-heavy for a small team |
| Hatchet | https://github.com/hatchet-dev/hatchet | MIT | Active · 8,338 stars | Postgres-based task orchestration | Alternative to DBOS | M | Separate service |
| procrastinate / pgqueuer / pgmq | https://github.com/procrastinate-org/procrastinate · https://github.com/janbjorge/pgqueuer · https://github.com/pgmq/pgmq | MIT / MIT / PostgreSQL | Active | Postgres job queues | Simpler alternative if no workflows | S | — |
| NATS JetStream | https://github.com/nats-io/nats-server | Apache-2.0 | v2.15.3 · 21,130 stars | Durable streams, replay, KV | When we run many ingest workers or regions | M | Another service |
| Redis 8 Streams | https://github.com/redis/redis | **RSALv2 / SSPLv1 / AGPLv3** tri-licence (≤7.2: BSD-3) | Active | Streams + consumer groups | Not needed; if used, prefer Valkey | — | Licence |
| Valkey | https://github.com/valkey-io/valkey | BSD-3-Clause | Active · 27,848 stars | Redis-compatible streams | Cache and pub/sub if needed | S | — |
| sse-starlette | https://github.com/sysid/sse-starlette | BSD-3-Clause | 2026-11-22 · 860 stars | SSE response with ping and disconnect handling | Replace the hand-rolled framing in `hub/app.py` | S | — |
| Centrifugo | https://github.com/centrifugal/centrifugo | Apache-2.0 | 2026-11-23 · 11,023 stars | Scalable SSE/WebSocket fan-out with history and recovery | When concurrent viewers exceed ~1–5k | M | Extra service |
| Mercure | https://github.com/dunglas/mercure | AGPL-3.0 | Active | SSE hub | Avoid (AGPL) | — | — |
| inspect-ai | https://github.com/UKGovernmentBEIS/inspect_ai | MIT | 0.3.292 (2026-11-23) · 3,324 stars | Eval framework; `mistral` provider; logs viewer | Speaker, claim, verdict and reader evals in CI | M | — |
| promptfoo | https://github.com/promptfoo/promptfoo | MIT ("now part of OpenAI", README) | Active · 27,618 stars | YAML prompt evals and red-teaming | Prompt regression tests | S | Owner now OpenAI |
| DeepEval | https://github.com/confident-ai/deepeval | Apache-2.0 | Active · 19,634 stars | Pytest-style LLM metrics | Alternative | S | — |
| Mistral evaluations and observability | https://docs.mistral.ai/studio/observability | Hosted | 2026 | Offline evals (SDK `mistralai-evaluations`), online LLM judges on spans, datasets, OTel traces | Natural fit if available on our org tier | S | "Offline evaluations are available to Enterprise-tier organizations" (docs) |
| Langfuse | https://github.com/langfuse/langfuse | MIT (except `ee/` directories) | v4.84.0 · 37,791 stars | Tracing, prompt management, evals; self-host | Observability if we self-host | S | Owned by ClickHouse since Jan 2026 (README) |
| OpenTelemetry + OpenLLMetry | https://github.com/open-telemetry · https://github.com/traceloop/openllmetry | Apache-2.0 | Active | Vendor-neutral traces | Instrument every stage | S | — |
| Arize Phoenix | https://github.com/Arize-ai/phoenix | **Elastic License 2.0** | Active | LLM tracing UI | Internal use OK; not as a managed service | — | Source-available |

### 2.7 Frontend

| Name | Link | Licence (exact) | Activity | What it gives us | How we'd integrate it | Effort | Risks |
|---|---|---|---|---|---|---|---|
| GOV.UK Frontend | https://github.com/alphagov/govuk-frontend | MIT (docs: OGL v3.0) | v6.6.0 (2026-10-15) · 1,483 stars | Battle-tested accessible components and patterns (vanilla JS + Sass) | Pattern and accessibility reference; unbranded tokens if we stay vanilla | S–M | **Must not** use the crown, GOV.UK logotype, GDS Transport font or brand colours, or imply government |
| `govuk-frontend-jinja` | https://github.com/LandRegistry/govuk-frontend-jinja | MIT | 2026-10-12 | Jinja port of the Nunjucks macros | Server-rendered pages from FastAPI | S | — |
| React Aria Components | https://github.com/adobe/react-spectrum | Apache-2.0 | Active · 16,063 stars | Best-in-class accessible primitives (combobox, grid, virtualised listbox, dialogs, date pickers) | Recommended UI foundation if we move to React | M | React only |
| Radix Primitives / shadcn/ui | https://github.com/radix-ui/primitives · https://github.com/shadcn-ui/ui | MIT / MIT | Active | Headless primitives / copy-paste components | Acceptable alternative | M | Tailwind-centric styling |
| Lit / Preact / Svelte | https://github.com/lit/lit · https://github.com/preactjs/preact · https://github.com/sveltejs/svelte | BSD-3 / MIT / MIT | Active | Lighter alternatives | See §8 decision | — | — |
| Cytoscape.js | https://github.com/cytoscape/cytoscape.js | MIT | 2026-11-10 · 11,307 stars | Graph rendering with compound nodes | Argument and rebuttal network | S | Canvas accessibility needs a table fallback |
| sigma.js + graphology | https://github.com/jacomyal/sigma.js · https://github.com/graphology/graphology | MIT / MIT | Active | WebGL graphs (10k+ nodes) | Cross-session MP–topic network | S | — |
| d3 / Observable Plot | https://github.com/d3/d3 · https://github.com/observablehq/plot | ISC / ISC | Active | Hierarchies (treemap/icicle) and charts | Topic map as icicle/treemap; stats charts in fact-checks | S | — |
| TanStack Virtual | https://github.com/TanStack/virtual | MIT | Active · 7,203 stars | Virtualised long lists (framework-agnostic core) | Transcript and claim feeds | S | — |
| Meilisearch | https://github.com/meilisearch/meilisearch | `MIT AND OpenLDAP AND BUSL-1.1` (EE parts BUSL) | Active · 59,983 stars | Instant typo-tolerant search | Only if Postgres FTS is not enough | M | Keep to the MIT parts |
| Typesense | https://github.com/typesense/typesense | **GPL-3.0** | Active | Search engine | Separate service only | — | GPL |
| pgvector | https://github.com/pgvector/pgvector | PostgreSQL Licence | Active · 23,796 stars | Vector search in Postgres | `mistral-embed` vectors for claim matching and transcript search | S | — |
| ParadeDB | https://github.com/paradedb/paradedb | AGPL-3.0 | Active | BM25 in Postgres | Avoid (AGPL) unless unmodified as a separate DB | — | — |

---

## 3. Area 1: Parliamentary data and tooling (details)

### 3.1 What we tested today (copy-paste ready)

```bash
UA="Mozilla/5.0 (marx-research)"
# Members (ID 4514 = Keir Starmer)
curl -s -A "$UA" "https://members-api.parliament.uk/api/Members/Search?Name=Starmer&take=1"
# Commons divisions by keyword
curl -s -A "$UA" "https://commonsvotes-api.parliament.uk/data/divisions.json/search?queryParameters.searchTerm=welfare&queryParameters.take=1"
# Lords divisions
curl -s -A "$UA" "https://lordsvotes-api.parliament.uk/data/Divisions/search?SearchTerm=welfare&take=1"
# Hansard: spoken contributions search
curl -s -A "$UA" "https://hansard-api.parliament.uk/search/contributions/Spoken.json?queryParameters.searchTerm=child%20poverty&queryParameters.take=1&queryParameters.house=Commons"
# Hansard: a day's structure → a debate with MemberId + Timecode
curl -s -A "$UA" "https://hansard-api.parliament.uk/overview/sectiontrees.json?date=2026-11-18&house=Commons&section=Debate"
curl -s -A "$UA" "https://hansard-api.parliament.uk/debates/debate/A8A9B825-68F6-494E-AD08-4723820DA876.json"   # PMQs "Engagements"
# Written questions/statements
curl -s -A "$UA" "https://questions-statements-api.parliament.uk/api/writtenquestions/questions?take=1"
curl -s -A "$UA" "https://questions-statements-api.parliament.uk/api/writtenstatements/statements?take=1"
# Bills, Committees, Oral questions, EDMs, What's On, Interests, Erskine May
curl -s -A "$UA" "https://bills-api.parliament.uk/api/v1/Bills?SearchTerm=welfare&Take=1"
curl -s -A "$UA" "https://committees-api.parliament.uk/api/Committees?SearchTerm=Treasury&Take=1"
curl -s -A "$UA" "https://oralquestionsandmotions-api.parliament.uk/oralquestions/list?parameters.take=1"
curl -s -A "$UA" "https://oralquestionsandmotions-api.parliament.uk/EarlyDayMotions/list?parameters.take=1"
curl -s -A "$UA" "https://whatson-api.parliament.uk/calendar/events/list.json?queryParameters.startDate=2026-11-24&queryParameters.endDate=2026-11-24&queryParameters.house=Commons"
curl -s -A "$UA" "https://interests-api.parliament.uk/api/v1/Interests?Take=1"
curl -s -A "$UA" "https://erskinemay-api.parliament.uk/api/Search/ParagraphSearchResults/urgent%20question?take=1"
# Annunciator (live). Always use a timeout: it hung once for >120 s today
curl -s --max-time 10 "https://now-api.parliament.uk/api/Message/message/CommonsMain/current"
```

Observed specifics that matter:

- **Hansard `Items[]`** have `ItemType`, `MemberId`, `AttributedTo` ("Tim Farron (Westmorland and Lonsdale) (LD)"), `Value` (HTML), `Timecode` (e.g. `2026-11-18T11:59:06`, UK wall-clock time; check the offset during BST) and `ExternalId`. In the PMQs sample the **first 3 of 6 contributions had a `Timecode`; the rest were `null`.** Timecodes are therefore anchors, not a full alignment. Interpolate between anchors and use the speaker log for the rest.
- **`now-api`** right now: `"URGENT QUESTION" / "CIVIL SERVICE PENSION SCHEME"`, `speakerTime 2026-11-24T12:44:00`. Our existing note in `feeds.py` is right: it gives business context, not turn-by-turn identity.
- **`GetShareVideo`** contains `event.actualStartTime`, `states.playerState` (`LIVE`), and `stacks[]`. A stack is an agenda line, e.g. *"Q1. What recent assessment … (902195)"* with `iasDisplayAs: "Dave Doogan MP (Angus and Perthshire Glens, Scottish National Party)"`. This is the **call list**: who is expected to speak next. It is a strong prior for speaker naming at question time.
- The developer hub (`developer.parliament.uk`) states "All data is made available under the Open Parliament Licence" [read]. The Hansard API is not listed there but is live.

### 3.2 parliamentlive.tv internals (the ingest path)

Flow, reverse-engineered from yt-dlp's `RedBeeBaseIE` / `ParliamentLiveUKIE` and verified live:

1. `POST https://exposure.api.redbee.live/v2/customer/UKParliament/businessunit/ParliamentLive/auth/anonymous` with `{"deviceId": "...", "device": {"deviceId": "...", "name": "...", "type": "WEB"}}` returns `sessionToken`.
2. `GET …/entitlement/{eventId}/play` with `Authorization: Bearer <token>` returns `formats[]`. Today: one `HLS` format, `drm: None`, `mediaLocator: https://d29v48pe1zgac5.cloudfront.net/ukp/clr-premium/<id>/index.m3u8?start=2026-11-24T11:00:00Z`. Also `contractRestrictions.timeshiftEnabled: true` and `streamInfo.live: true`.
3. The master playlist (Quortex JIT packager) has these renditions:
   - video `320x180` … `1920x1080` at 25 fps;
   - audio groups `audio-eng-aaclc64|96|160`;
   - `SUBTITLES` group `subtitles-hoh` ("English (caption)", `public.accessibility.transcribes-spoken-dialog`).
4. The media playlists carry `#EXT-X-PROGRAM-DATE-TIME`, with 5.76 s segments. **`?start=<UTC>&end=<UTC>`** returns a bounded playlist with `#EXT-X-ENDLIST`. Tested: `start=12:00:00Z&end=12:02:00Z` gave 51 lines, first PDT `12:00:00Z`.
5. Caption segments are WebVTT with `X-TIMESTAMP-MAP`. Cue times are on an internal clock (e.g. `10:45:16` at about 13:12 UTC), so **align captions via the playlist PDT, not the cue text**. Captions are roll-up style (each cue repeats the previous line plus new words), so de-duplicate.

What this unlocks:

- **One ingest per sitting, owned by the server.** Viewers only subscribe to events, which fixes the duplicate transcription sessions.
- **A stable clock.** Every audio sample maps to a UTC time via the PDT, so turn IDs can be derived from UTC start time and survive reconnects and restarts.
- **Gap-free recovery.** After a crash, request `?start=<last_processed_utc>&end=<now>` and feed it through faster than real time.
- **A free second transcript.** The live captions are an independent signal for keyword alerts, ASR sanity checks (rolling WER vs Voxtral) and a degraded-mode fallback.

Sketch (Python, uses only httpx and the `ffmpeg` binary we already ship via `static_ffmpeg`):

```python
API = "https://exposure.api.redbee.live/v2/customer/UKParliament/businessunit/ParliamentLive"

async def hls_master(client: httpx.AsyncClient, event_id: str, device_id: str) -> str:
    dev = {"deviceId": device_id, "device": {"deviceId": device_id, "name": "marx-ingest", "type": "WEB"}}
    tok = (await client.post(f"{API}/auth/anonymous", json=dev, timeout=15)).json()["sessionToken"]
    play = (await client.get(f"{API}/entitlement/{event_id}/play",
                             headers={"Authorization": f"Bearer {tok}"}, timeout=15)).json()
    return next(f["mediaLocator"] for f in play["formats"] if f.get("format") == "HLS" and not f.get("drm"))

def audio_playlist(master: str, start_utc: str, end_utc: str | None = None) -> str:
    base = master.split("index.m3u8")[0]
    q = f"start={quote(start_utc)}" + (f"&end={quote(end_utc)}" if end_utc else "")
    return f"{base}audio-eng-aaclc64/index.m3u8?{q}"

# ffmpeg → 16 kHz mono s16le on stdout → Voxtral Realtime (same frames the browser sends today)
cmd = [FFMPEG, "-hide_banner", "-loglevel", "warning", "-i", audio_playlist(m, resume_from),
       "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"]
```

Keep the clock by parsing the playlist yourself (it is plain text): read `EXT-X-PROGRAM-DATE-TIME` and the `EXTINF` durations. Then sample *n* of the PCM stream maps to `pdt0 + n/16000`.

### 3.3 mySociety, TheyWorkForYou and parlparse

- **Code licences** [read]:
  - TheyWorkForYou is BSD-3-style ("Copyright (c) 2003-2004, FaxYourMP Ltd"), with bundled HTMLPurifier under LGPL;
  - parlparse, SayIt and twfy-votes are AGPL-3.0-or-later.

  Do not import AGPL code into Marx.
- **The data is the valuable part.** Two pieces matter:
  - `parlparse/members/people.json` is a Popolo cross-walk of person IDs (TWFY person IDs, Parliament IDs and more) across the Commons, Lords and devolved parliaments;
  - the scraped Hansard XML (`https://www.theyworkforyou.com/pwdata/scrapedxml/debates/debates2026-11-18a.xml`, tested) gives every speech with `person_id`, `speakername` and `oral-qnum`.

  Useful for back-filling evaluation data and for Scotland, Wales and Northern Ireland later.
- **TWFY API terms** [read]:
  - 10 calls/day without a plan;
  - attribution "Data service provided by TheyWorkForYou";
  - Hansard content is OPL;
  - TWFY's own lists of MPs, Lords and constituencies are CC BY-SA 2.5.

  Prefer the official Members API IDs as our canonical key and use TWFY only as a cross-walk.

### 3.4 MCP servers

- **i.AI `parliament-mcp`** (MIT, active) exposes 13 tools: elections, members search, state of the parties, ministerial roles, committees, PQ search, debate titles, contributors and Hansard contributions. It loads Hansard and PQs into Qdrant for semantic search. Two ways to reuse it:
  - copy its loaders (MIT) and swap the embeddings to `mistral-embed`;
  - give the fact-checker's Mistral agent MCP tools so it can query Parliament directly ("what has this MP said about X before?").

  The README requires Azure OpenAI, so a fork is needed.
- Others: `kupad95/uk-parliament-mcp-server` (MIT, small), `Hack23/European-Parliament-MCP-Server` (Apache-2.0), `cyanheads/eu-parliament-mcp-server` (Apache-2.0, 1 star), and `chrisbrooksbank-parliament/uk-parliament-mcp-lab` ("no longer actively maintained").

### 3.5 Spain

- **Congreso open data** [tested]. `https://www.congreso.es/es/opendata/intervenciones` links to `IntervencionesCronologicamente__<timestamp>.json/.csv/.xml` and `IntervencionesIniciativa__…`. A row looks like this:

  ```json
  {"LEGISLATURA":"Leg.15","OBJETOINICIATIVA":"Subcomisión ... discursos de odio.","SESION":"30/09/2026","ORGANO":"Pleno",
   "FASE":"Fijación de posición","ORADOR":"Montesinos de Miguel, Macarena (GP)","CARGOORADOR":"Diputada",
   "INICIOINTERVENCION":"13:39","FININTERVENCION":"13:39",
   "ENLACEDIFERIDO":"https://app.congreso.es/v1/1579702I",
   "ENLACEDESCARGADIRECTA":"https://www.congreso.es/audiovisual/video/leg15/400/.../15_000400_202_1_27703_779702.mp4"}
  ```

  This is a ready-made speaker-labelled corpus for Spanish:
  - voice enrolment for every diputado;
  - a speaker-attribution eval set;
  - clip links for the briefing.

  The listing-page file names change daily, so scrape the links.
- **Live and per-intervention video search.** Political Watch's AGPL `qhld-engine` uses the Liferay resource `https://www.congreso.es/web/guest/busqueda-de-intervenciones?p_p_id=intervenciones&p_p_lifecycle=2&...&p_p_resource_id=filtrarListado&_intervenciones_legislatura=XV&_intervenciones_id_iniciativa=<ref>` (POST, paginated by 25, returns `lista_intervenciones[].video_intervencion.enlace_descarga02`, `orador`). Re-implement it; do not copy the code.
- **Votes.** `congreso.es/es/opendata/votaciones` has per-session ZIP/JSON/XML [read via votoenclaro.es; not tested].
- **Senado.** Open data is CC BY 4.0 with conditions [read]. Plenary votes and senators are in XML; all catalogues are integrated into datos.gob.es (Feb 2026).
- **Civic projects.**
  - Qué Hacen Los Diputados was revived by Political Watch (AGPL code; API and CSV exports).
  - Parlamento 2030 is the same platform family (AGPL).
  - Civio publishes budgets and `verba`, a TV transcript search (AGPL).
  - Politicómetro and Voto en claro publish derived datasets. Their licence claims about the source differ: Politicómetro says Congreso data is CC BY 4.0, but the Congreso's own *aviso legal* sets conditions a–e (§9). Rely on the source.

### 3.6 EU and Chile

- **EP Open Data API v2** [tested]: `meps/show-current` and `speeches` (multilingual activity labels). The licence is CC BY 4.0 by Bureau Decision C/2025/341 Art. 4 [read].
- **HowTheyVote.eu**:
  - API `https://howtheyvote.eu/api/votes?page_size=1` returned today's vote (`2026-11-24T12:26:11`) [tested];
  - data is ODbL 1.0 with DbCL 1.0 contents (MEP photos and vote summaries excluded) [read];
  - code is AGPL-3.0.
- **Chile.** Ciudadanía Inteligente's parliamentary tools (VotaInteligente, WriteIt) are GPL-3.0 and inactive since 2022–2023. The Cámara's SOAP open data endpoint answered HTTP 200; its licence was not checked.

---

## 4. Area 2: Fact-checking and claim pipelines (details)

**Where we stand.** The current pipeline is GOV.UK search, Commons Votes, Mistral web search and a Mistral Large review. A verdict requires an official source and a literal quote. The research shows the open frameworks follow the same loop (decompose → check-worthiness → query generation → retrieve → verify → explain):

- Loki, FacTool and SAFE all follow it;
- **none is maintained in a way we would depend on**;
- their value is in prompts and evaluation methodology.

**What to add, in order:**

1. **Parliament-native evidence (S).** Add four evidence sources:
   - Hansard search, to retrieve what a member or minister said before;
   - written answers (`questions-statements-api`), which hold most official figures in literal form;
   - written ministerial statements;
   - Bills stages.

   These satisfy our "official source + literal quote" rule better than web search does.
2. **Numeric verifier (M).** Numeric claims are where the CheckThat! 2026 Task 2 data (EN and ES) and QuanTemp concentrate. Build a curated `metric → source` map:
   - ONS CDIDs, e.g. D7G7 CPI and L55O CPIH;
   - DWP Stat-Xplore [unverified API];
   - OBR databank spreadsheets [no API; unverified];
   - Eurostat and INE series.

   A Mistral tool then fetches the exact figure and release date. **Gotcha found today:** the legacy Eurostat HICP code and INE's `IPC251856` both stop at 2025-12, because the series were re-coded or rebased in 2026. Maintain the map with tests that fail when a series stops updating.
3. **Previously-fact-checked retrieval (S).**
   - Query the Google Fact Check Tools API (`claims:search`) for each checkable claim.
   - Store only claim, rating, publisher and URL, never article bodies.
   - Embed with `mistral-embed` in pgvector and rerank with Mistral.
   - Do not use MultiClaim or SemEval-2025 Task 7: research-only, restricted access, and it forbids our use.
4. **Check-worthiness gate (S–M).**
   - Port **PASTEL** (Apache-2.0) with a Mistral backend: one prompt answers N yes/no questions per sentence ("contains a number?", "attributable to an official statistic?", "could harm if false?"), and fitted weights produce the score.
   - Evaluate on ClaimBuster (US debates) and CheckThat! 2024 EN (both CC BY-SA 4.0 on HF).
   - The benefit is an *auditable* reason for "why we checked this", which political buyers will ask for.
5. **Factuality eval of the briefing (S).**
   - Use FActScore/SAFE-style atomic-fact scoring (MIT/Apache) with our evidence corpus as the knowledge source.
   - Full Fact's benchmark repo (Apache-2.0) shows a current atom-extraction approach.

**Not worth it:**

- ClaimBuster code (GPL; its API path returned 404 today);
- OpenFactCheck (archived, GPL);
- FIRE and QuanTemp code (no licence);
- Factiverse HF models (mostly unlicensed).

---

## 5. Area 3: Debate understanding (details)

- **Evasion and answer quality (the reader).**
  - Adopt the CLARITY taxonomy:
    - *Clear Reply*: Explicit;
    - *Ambivalent*: Implicit, Dodging, General, Deflection, Partial;
    - *Clear Non-Reply*: Declining, Claims Ignorance, Clarification.

    The groups follow the paper; check the exact mapping against the dataset card. Our current direct, partial and not-addressed labels map onto the top level.
  - Results to copy: hierarchical prompting (predict the strategy, then derive the clarity level) beat independent classifiers, reaching 0.89 / 0.68 macro-F1 vs 0.82 / 0.57 for a fine-tuned Llama-70B baseline.
  - Inter-annotator κ for Ambivalent vs others is only 0.65–0.71, so show **reasons and quotes**, not just labels.
  - Westminster has a structural advantage: the question is known, because the Oral Questions API gives the substantive question text and the `stacks` give the order. Pair each answer with the *tabled* question, not only with the last thing said.
- **Argument mining.**
  - Keep Mistral Medium for extraction.
  - Use IBM Debater datasets (CC BY-SA 3.0) to evaluate claim and evidence detection and argument quality. Of particular interest is "Argumentative Sentences in Recorded Debates", which comes from ASR.
  - TARGER has no licence and was last touched in 2019.
- **Stance and contradiction.**
  - Mistral is the judge.
  - The MIT DeBERTa-v3 zero-shot NLI model is a fast pre-filter to find candidate contradictions between today's claim and that MP's Hansard history.
- **Sentence segmentation.** Insert SaT (wtpsplit, MIT) between Voxtral output and `analysis/analyzer.py`. It handles unpunctuated streaming text, so claim boundaries stop depending on ASR punctuation.
- **Topic segmentation.** For Parliament, **use the official structure first**:
  - `Event/Logs` item entries;
  - `GetShareVideo` `stacks`;
  - the Hansard section tree, which arrives hours later.

  These are ground-truth topic boundaries for free. For mic debates or TV debates, vendor TreeSeg (Apache-2.0, archived) with `mistral-embed`. BERTopic (MIT) suits long-run topic taxonomies across sessions, to stabilise `graph/taxonomy.py`.
- **Promises and commitments.** There is no open UK dataset. Define a `commitment` event using the CPPP definition ("a statement whose fulfilment can be objectively tested"). Extract it with Mistral, then track it against the Bills API and written statements over time. This is a strong differentiator for public-affairs buyers.
- **Fallacies and rhetoric.**
  - Datasets are unlicensed (logical-fallacy, MAFALDA, ElecDeb60to20). Study them only.
  - Product advice: avoid labelling MPs' statements as "fallacies" in a commercial product for political clients. Use neutral, quote-backed descriptors ("did not address the cost figure").
- **BEADS** is "Bias Evaluation Across Domains" (Vector Institute): bias, toxicity and sentiment over news and comments, with a `creativeml-openrail-m` tag on HF. It is not a debate-tagging resource, so it is low value for Marx.

---

## 6. Area 4: Speech and speaker identification: how to reach >95 % correct names

### 6.1 Evidence gathered today

- **No on-screen name captions on parliamentlive.tv.** Six frames sampled from the live 576p Commons feed (5 s apart) show the speaking member in close-up with only a portcullis bug in the corner. There was no lower-third or "aston". **OCR of chyrons does not apply to parliamentlive.tv.** It applies only to broadcaster re-feeds such as BBC Parliament, which are not ours to use. Whether the Congreso feed has lower-thirds is [unverified].
- **The camera holds the speaker in close-up.** All frames showed the person speaking. (The Commons broadcasting rules of coverage say the camera shows the member who has the floor [unverified wording].) A face signal is therefore strong when it is present.
- **We have an official, timed speaker log** (already used) and an **agenda with named members** (`stacks.iasDisplayAs`).
- **Hansard** gives `MemberId` per contribution and partial `Timecode`s.
- **Congreso** gives speaker plus start and end time plus MP4 per intervention.

### 6.2 Recommended approach (multi-signal fusion with abstention)

1. **Segmentation.** Keep Voxtral's diarization for live turns. Offline, cross-check with pyannote `community-1` (`exclusive_speaker_diarization`) on the archive to tune boundaries.
2. **Voice library for every member, built automatically (the big win).**
   - For each archived sitting, take Hansard contributions (`MemberId`, text) and anchor them in video time:
     - by `Timecode` where present;
     - by `Event/Logs` entries elsewhere;
     - verify by fuzzy-matching Voxtral text against Hansard text.
   - Cut 3–10 clean windows per member (Silero VAD; drop the first 2 s and any overlap with the chair).
   - Embed with **WeSpeaker ResNet34-LM** (CC BY 4.0) and **ECAPA** (Apache-2.0).
   - Keep exemplars that agree with the member's median (cosine above a threshold).
   - Store `(member_id, model, vector, source_event, utc, quality)` in pgvector.

   Doing this over ~2 years of sittings covers essentially every active MP and the four chairs (Speaker and deputies). The same procedure works for Spain using `ORADOR` and the per-intervention MP4s.
3. **Face gallery.**
   - Run YuNet (MIT) for detection and SFace (Apache-2.0) for embeddings on frames at 1 fps.
   - Use Light-ASD (MIT) to confirm the visible face is the one talking, which rules out reaction shots.
   - Enrol from the same Hansard-labelled windows (*not* from official portraits, whose licence is restrictive; see §9).
4. **Priors.** These are known before anyone speaks:
   - the call list (`stacks`, Oral Questions API);
   - who currently holds the floor in `Event/Logs`;
   - chair rotation;
   - government vs opposition side;
   - the "Order!" and "Mr Speaker" lexical cues already in `turns.py`.
5. **Fusion.**
   - Per diarized segment, compute closed-set scores over the ~10–30 members plausible at that moment (prior-filtered, not 650): `s(m) = w_v·z_voice(m) + w_f·z_face(m) + w_l·log P_log(m) + w_a·log P_agenda(m)`.
   - Use AS-norm on voice scores against a cohort.
   - Smooth over time with an HMM/Viterbi pass with a speaker-change penalty, so one bad window does not flip the name.
   - **Abstain** ("Unidentified member") when `top1 − top2 < margin`.
   - Calibrate the weights by logistic regression on Hansard-labelled data.
6. **Retroactive correction.** When Hansard for the sitting lands, re-align and emit `turn.update` events (§7) for any changed attribution. The dashboard and graph converge, and the briefing is regenerated.
7. **Measure.** The metric is **% of words (and % of claims) attributed to the correct `MemberId`**, plus abstention rate. Ground truth comes from Hansard alignment, so we can measure on hundreds of hours, not 10 turns.

**Expected outcome [unverified until measured].** The speaker log plus agenda priors already name most long turns. The failures in our 10-turn sample (6/10 correct) are handovers and chair interjections:

- voice-library scoring fixes the handovers;
- the chair closed-set fixes "Mr Speaker" mislabels;
- the face signal fixes log lag.

>95 % word-level accuracy on main-chamber business is a realistic target with abstention ≤ 3 %. Short sedentary interventions will remain the residual error.

### 6.3 Tooling notes

- **pyannote.audio** is MIT, v4.1.1. `community-1` is CC BY 4.0 and **gated**: each user accepts the conditions on HF and needs an HF token. `wespeaker-voxceleb-resnet34-LM` is *not* gated. The premium `precision-2` model runs on pyannoteAI servers, which we do not need.
- **NeMo** has moved to `NVIDIA-NeMo/Speech` (Apache-2.0). Sortformer v1 is **CC BY-NC 4.0**, so avoid it; streaming v2 is CC BY 4.0. TitaNet-L is CC BY 4.0.
- **WhisperX** is useful only for its wav2vec2 forced alignment (word timings for captions and clips). Use Apache-licensed aligners (`facebook/wav2vec2-base-960h`, `jonatasgrosman/wav2vec2-large-xlsr-53-{english,spanish}`). Avoid `ctc-forced-aligner`'s default MMS model (CC BY-NC 4.0).
- **InsightFace**: the code is MIT, but its 2025-11-24 README update says the open face recognition models (e.g. `buffalo_l`) require contacting `recognition-oss-pack@insightface.ai` for licensing. Avoid them.

---

## 7. Area 6: Robust real-time architecture (recommended stack)

### 7.1 Principles that fix our known issues

| Known issue | Fix |
|---|---|
| Browser owns the audio feed; a second viewer starts a second transcription | **Ingest worker per sitting** on the server (§3.2), supervised and restartable. Browsers only read events. |
| Turn IDs reset on reconnect | **Deterministic natural keys** from the media clock: `turn_key = f"{sitting}:{start_utc_ms}"` where `start_utc_ms` comes from HLS PDT + sample offset. Claims: `f"{turn_key}:{n}"`. |
| Corrections (`claim.retract`) do not always propagate | Every change is an **event with `(type, key, rev)`**. Projections (dashboard state, graph) are pure reducers over the log. `turn.update` / `claim.retract` carry `supersedes`. Tested by replay. |
| In-memory and JSONL state | **Postgres `events` table** (append-only) + `snapshots` table; JSONL becomes an export. |
| No eval harness | **inspect-ai** tasks over Hansard- and Congreso-derived datasets, run in CI on fixtures and nightly on real sittings. |

### 7.2 Minimal stack for a small team

- **PostgreSQL 17** with pgvector, one instance. It holds:
  - the event log;
  - snapshots;
  - DBOS workflow state and queues;
  - FTS plus vector search;
  - voice and face embeddings.
- **Processes**, all Python 3.12/uv, sharing the `despatch` package:
  1. `ingest@<sitting>`: HLS → ffmpeg → Voxtral; speaker fusion; publishes `turn` and `floor` events.
  2. `analysis` workers: **DBOS** workflows (claim split → check-worthiness → evidence → verdict → review → reader → graph patch), with DBOS queues limiting Mistral concurrency.
  3. `api`: FastAPI. It serves REST and **SSE** (sse-starlette), resumes from `Last-Event-ID` against Postgres, and wakes on `LISTEN events`.
- **Observability:** OpenTelemetry spans per event key (turn and claim IDs as attributes). Export to Mistral Studio observability if available on our tier, otherwise self-hosted Langfuse (MIT core).
- **Evals:** inspect-ai (MIT) with the `mistral` provider. Optionally use promptfoo for prompt regressions.
- **Not needed yet:** Redis, NATS, Temporal, Kafka. Add **Centrifugo** (Apache-2.0) only when fan-out exceeds a few thousand concurrent viewers. Add **NATS JetStream** only with multi-region ingest. Consider **Mistral Workflows** (public preview, Temporal-backed) for human-in-the-loop verdict review and scheduled briefings once it is GA.

### 7.3 Event log schema and fan-out

```sql
create table events (
  seq         bigserial primary key,
  sitting     text        not null,
  type        text        not null,            -- turn | turn.update | claim | claim.retract | check | reader | graph.patch | floor | commitment
  key         text        not null,            -- natural key, e.g. 'turn:2026-11-24T12:44:03.200Z'
  rev         integer     not null default 0,  -- bump on correction
  supersedes  bigint      references events(seq),
  payload     jsonb       not null,
  media_utc   timestamptz,                     -- when it was said (from HLS PDT)
  created_at  timestamptz not null default now(),
  unique (sitting, type, key, rev)             -- idempotency: retries and replays are no-ops
);
create index on events (sitting, seq);

-- publish (same transaction):
insert into events (sitting, type, key, rev, payload, media_utc)
values ($1, $2, $3, $4, $5, $6)
on conflict (sitting, type, key, rev) do nothing
returning seq;
select pg_notify('events', $1 || ':' || $seq);   -- payload is tiny; NOTIFY limit is 8000 bytes
```

The SSE handler:

1. Read `Last-Event-ID` (or `?since=`).
2. Run `select … where sitting=$1 and seq > $2 order by seq`.
3. Then wait on the LISTEN connection and re-query `seq > last` on every notification.

Notifications are wake-ups only, so a missed NOTIFY costs latency, not data. Our current `hub/app.py` already implements the `since`/`Last-Event-ID` semantics. Only the store changes.

### 7.4 Target architecture

```mermaid
flowchart LR
  subgraph Official sources
    RB["Red Bee exposure API<br/>anonymous token → HLS URL"]
    HLS["parliamentlive.tv HLS<br/>AAC audio · video · WebVTT captions<br/>PDT clock · DVR · start/end windows"]
    LOG["Event/Logs speaker log<br/>GetShareVideo stacks (call list)"]
    NOW["now-api annunciator"]
    HAN["Hansard API<br/>MemberId + Timecode (hours later)"]
    PAPI["Members · Votes · Written Q&A · Bills · Oral Qs · Interests"]
    STATS["ONS · Eurostat · INE · GOV.UK search"]
    GFC["Google Fact Check Tools"]
  end

  subgraph Ingest["ingest@sitting (supervised, restartable)"]
    FF["ffmpeg → 16 kHz PCM<br/>sample n ↦ UTC via PDT"]
    VOX["Voxtral Realtime<br/>(words, diarization)"]
    SEG["SaT sentence split"]
    SPK["Speaker fusion<br/>log + call list + voice (WeSpeaker/ECAPA)<br/>+ face (YuNet/SFace + Light-ASD)<br/>HMM smoothing · abstain"]
    CC["Caption cross-check<br/>(WER, keyword alerts)"]
  end

  subgraph Analysis["analysis workers (DBOS durable workflows)"]
    ARG["Mistral Medium<br/>claims + context"]
    CW["Check-worthiness<br/>(PASTEL-style, Mistral backend)"]
    FC["Fact-check<br/>Parliament APIs · stats · web search<br/>Mistral Large review"]
    RD["Reader<br/>CLARITY taxonomy"]
    TM["Topic map<br/>agenda-anchored"]
  end

  PG[("PostgreSQL + pgvector<br/>events (seq, key, rev, idempotent)<br/>snapshots · DBOS state · FTS · embeddings")]
  API["FastAPI API<br/>REST + SSE (Last-Event-ID)<br/>LISTEN/NOTIFY wake-ups"]
  UI["Dashboard<br/>transcript (Hyperaudio) · player (hls.js / official embed)<br/>claims · verdicts · topic map"]
  BR["Briefing + clip links<br/>(official in/out embeds)"]
  RETRO["Retro-correction<br/>Hansard alignment → turn.update"]
  EVAL["inspect-ai evals<br/>(Hansard/Congreso ground truth)"]
  OTEL["OpenTelemetry → Mistral Studio / Langfuse"]

  RB --> HLS --> FF --> VOX --> SEG --> SPK
  HLS --> CC
  LOG --> SPK
  NOW --> SPK
  SPK -->|turn events| PG
  CC -->|alerts| PG
  PG -->|DBOS queues| ARG --> CW --> FC
  ARG --> RD
  ARG --> TM
  PAPI --> FC
  STATS --> FC
  GFC --> FC
  FC & RD & TM -->|events| PG
  HAN --> RETRO -->|turn.update / claim.retract| PG
  PG --> API --> UI
  PG --> BR
  PG -.-> EVAL
  Ingest -.-> OTEL
  Analysis -.-> OTEL
```

### 7.5 Migration order (each step shippable)

1. Move `hub/store.py` to the Postgres `events` table, keeping the API and SSE contract (M).
2. Add the server-side ingest worker behind a flag, with the browser path kept as a fallback (S–M).
3. Switch turn and claim IDs to natural keys plus `rev`, and add `turn.update` (S).
4. Wrap the analyser, fact-checker, reader and graph calls in DBOS workflows and queues (S–M).
5. Build the Hansard-aligned eval set and inspect-ai tasks; set baselines for speaker accuracy, claim recall and verdict precision (M).
6. Build the voice library, then fusion, then the face signal (M–L).

---

## 8. Areas 5 and 7: media outputs and the frontend

### 8.1 Clips, subtitles and highlights

- **Safest clip.**
  - `https://www.parliamentlive.tv/Event/GetShareVideo/{event}?in=11:40:00&out=11:41:30` returns `requestedInPoint 2026-11-24T11:40:00Z`, `requestedOutPoint 2026-11-24T11:41:30Z` and an iframe `https://videoplayback.parliamentlive.tv/Player/Index/{event}?in=2026-11-24T11:40:00+00:00&out=…` [tested].
  - Use it in the dashboard and briefing.
  - Clause 4 of the Downloading and Sharing terms governs embedding (non-commercial). A commercial product still needs the PRU licence.
- **Rendered clip (needs the PRU licence for commercial use).** Fetch exactly the window via `?start=&end=` and cut with ffmpeg.
  - Prefer **soft subtitles** (a separate WebVTT track) over burnt-in ones. The Downloading and Sharing terms forbid "add[ing] to" the material, and the PRU licence may treat overlays the same way. Ask the PRU.
  - Command:

    ```bash
    M="$BASE/video-1024x576p25-1300/index.m3u8?start=2026-11-24T12:44:00Z&end=2026-11-24T12:45:10Z"
    A="$BASE/audio-eng-aaclc96/index.m3u8?start=2026-11-24T12:44:00Z&end=2026-11-24T12:45:10Z"
    ffmpeg -i "$M" -i "$A" -i clip.vtt -map 0:v -map 1:a -map 2 -c:v copy -c:a copy -c:s mov_text \
           -metadata:s:s:0 language=eng -movflags +faststart clip.mp4
    # burnt-in variant (only if licensed):  -vf "subtitles=clip.vtt:force_style='FontName=Inter,FontSize=20,BorderStyle=3,Outline=1'" -c:v libx264 -crf 20
    ```
- **Word timings for captions.** Align Voxtral text with wav2vec2 (Apache models) through WhisperX's alignment function. Write WebVTT ourselves: one cue per 32–42 characters, two lines maximum, ≤ 20 characters per second.
- **Highlight detection.** Our own signals beat generic models:
  - verdict changes (false or misleading);
  - Clear Non-Reply;
  - first mention of a tracked topic or commitment;
  - interruptions or "Order!";
  - a named-member call from the client's watchlist.

  LINE Lighthouse (Apache-2.0) is available for "find the moment where X discusses Y" queries if needed.
- **DVR in the browser.** Use hls.js (Apache-2.0) with the same playlist (`timeshiftEnabled: true`). Keep Hyperaudio Lite (MIT) in sync with `currentTime` → UTC via PDT. Serving the stream to *our* customers is covered by the PRU licence, not the Downloading and Sharing terms.

### 8.2 Frontend recommendation: move to React + TypeScript (Vite) with React Aria Components, incrementally

**Why move.**

- `web/app.js` is ~2,000 lines with ~74 manual `addEventListener`/`innerHTML` sites, and the roadmap adds: a virtualised transcript, a scrubber and clip editor, graph views, filters and search, multi-sitting views, auth and annotations.
- Hand-rolling accessible composite widgets (combobox, grid, listbox, dialog, tabs, menus) is where vanilla apps fail audits.
- **React Aria** (Adobe, Apache-2.0) has the strongest accessibility track record among headless libraries. TanStack Virtual, Observable Plot and Cytoscape all have thin React wrappers.
- Hiring and AI-assisted development are easiest in React.

**How.**

1. Keep the SSE client and reducer framework-agnostic (one module, consumed with `useSyncExternalStore`).
2. Rebuild one panel at a time behind the same server.
3. Keep the GOV.UK Design System as the *pattern and content-style reference*: plain English, error summaries, focus states, no hidden-meaning colour. Its users are exactly our UK buyers.
4. Do **not** use GOV.UK branding: no crown, no GDS Transport, no GOV.UK colours or logotype (§9).

**Runner-up.** If the team prefers no virtual DOM, use Svelte 5 with Bits UI for primitives. **Stay vanilla** only if the dashboard scope freezes. In that case:

- adopt GOV.UK Frontend unbranded (MIT, v6.3+ supports a generic header and font override);
- build the live widgets as Lit web components.

**Concrete component picks.**

| Need | Pick |
|---|---|
| Transcript | Hyperaudio Lite (vanilla) or BBC react-transcript-editor (correction mode) |
| Player | hls.js + media-chrome |
| Agenda timeline | vis-timeline |
| Waveform | wavesurfer.js (BSD-3), not peaks.js (LGPL-3.0) |
| Topic map | d3-hierarchy icicle or treemap with a table fallback |
| Argument network | Cytoscape.js |
| Stats charts | Observable Plot |
| Long lists | TanStack Virtual |
| Search | Postgres FTS + pgvector first; Meilisearch (MIT core) only if typo-tolerant instant search is needed |

---

## 9. Licence and legal notes

### 9.1 UK Parliament

- **Open Parliament Licence v3.0** [read] covers Hansard, the APIs and parliamentary text and data.
  - You may copy, adapt and **exploit commercially**, with the attribution *"Contains Parliamentary information licensed under the Open Parliament Licence v3.0."* and a link where possible.
  - It excludes **personal data**, the Royal Arms and the **Crowned Portcullis** (do not reuse the portcullis bug that appears in video frames, or put it in our UI), and third-party rights.
  - There is a non-endorsement clause.
  - The parent copyright page lists what the OPL does **not** cover: "live and archive video or audio broadcasts", "parliamentary photographic images" and the Parliamentary Archives.
- **parliamentlive.tv *Downloading and Sharing Terms and Conditions*** [read in full]. Key clauses:
  - **1.1** use "only to make a fair and accurate report of parliamentary proceedings";
  - **1.2** not for "(a) satire, ridicule, or denigration; (b) entertainment …; (c) advertising, promotion, commercial sponsorship, or … financial gain";
  - **1.3** party political and campaign use only with every member's permission, notifying the Director of Parliamentary Audio/Video, and removing wide shots;
  - **1.4** no implied endorsement, no "exclusive access", nothing that brings Parliament or a member into disrepute;
  - **1.5** "Unless you have our express consent in writing, you may not rent or sell the material to third parties, charge third parties to view it, or use it for **corporate, commercial, or professional purposes**";
  - **2.1** no editing, altering, "add[ing] to", distorting or manipulating, except selecting excerpts and colour correction; nothing out of context;
  - **3.2** third-party platforms must commit to immediate takedown;
  - **5** strict advertising restrictions;
  - **General 3.1** Parliament may change or terminate the terms at any time.

  The PRU licence page says: "**Downloading and Sharing Terms and Conditions do not apply to commercial use.**"
- **What this means for Marx.**
  - Selling a dashboard that plays, clips or embeds Parliament video to consultancies and newsrooms is commercial and professional use. It needs a **PRU licence**: "Licence for Broadcast and Internet Use" or "Licence for Internet Publishing", separate for the Commons and Lords. Apply to pru@parliament.uk, tel. 020 7219 5511.
  - The licence wording available to secondary sources (2016) permits news packages, prohibits light entertainment, political satire and advertising, and requires **watermarking** for internet use [unverified; the current licence is a 2023 scanned PDF].
  - Ask the PRU explicitly about:
    - **automated ingestion and AI transcription/analysis of the live stream**;
    - captions and overlays;
    - clip length;
    - storage and retention;
    - customer redistribution.

  **Until licensed:** our *text* outputs (transcripts, claims, verdicts) are our own work built on OPL data, but downloading and processing the stream itself is "use of the material" under the non-commercial terms. Treat paid pilots as needing the licence first.
- **The Red Bee endpoint is undocumented.** It works with an anonymous token today, but it is not an official API and can change. Ask the PRU about an official feed: the page notes "Footage … can be obtained from the Parliamentary recording unit at modest cost".
- **Live captions** in the HLS are part of the broadcast material, not OPL text. Same terms as the video.
- **Official portraits** [read].
  - The 2017 portraits were released under CC BY 3.0 (BBC report).
  - The current page lists per-photographer attributions ("©House of Commons/Roger Harris", "/Laurie Noble"). Commons photos "can be used free of charge by media or non-commercially using the appropriate attribution"; commercial use goes to photoandvideo@parliament.uk.
  - Our `web/portraits/` folder needs an attribution audit and, for paid use, permission.
- **GOV.UK Frontend** [read].
  - The code is MIT.
  - Off GOV.UK you **must not** "identify itself as being part of GOV.UK; use the crown or GOV.UK logotype …; use the GDS Transport typeface; suggest that it's an official UK government website …; use the GOV.UK brand colours".

### 9.2 Spain and the EU

- **Congreso** (*Aviso legal → Reutilización*) [read]. Reuse is permitted if:
  - (a) the content is not altered;
  - (b) its meaning is not distorted;
  - (c) the source is cited;
  - (d) the date of last update is given;
  - (e) the content is used diligently.

  The interpretation (sign or language) "no constituye en ningún caso una grabación autentificada". No specific audiovisual restriction was found; confirm for commercial video [unverified].
- **Senado**: CC BY 4.0 plus the same style of conditions, including "no endorsement" [read].
- **European Parliament** [read].
  - Open data is CC BY 4.0 (raw data may be CC0) under Bureau Decision C/2025/341 Art. 4.
  - Website and audiovisual reuse is authorised "for personal use or for further non-commercial or commercial dissemination, provided that the entire item is reproduced and the source is acknowledged".
  - On the Multimedia Centre, *edited* material "may not be edited"; other video "may be edited for EU information and education purposes". Whether commercial clipping counts as "information" use is to be confirmed with the EP [unverified].
  - The EP trademarks and logo may not be used.

### 9.3 Datasets and models

| Asset | Licence | Can we use it commercially? |
|---|---|---|
| QEvasion (CLARITY) | CC BY-NC-ND 4.0 | **No** (eval only with permission; no training, no derivatives) |
| MultiClaim / SemEval-2025 T7 | Research-only, restricted | **No** |
| IBM Debater datasets | CC BY-SA 3.0 | Yes, with attribution. Derived *datasets* we publish must be CC BY-SA |
| ClaimBuster (HF mirror), CheckThat! 2024 T1 EN | CC BY-SA 4.0 | Yes for eval; share-alike on redistribution |
| ParlaMint v5.0 | CC BY 4.0 | Yes, with attribution |
| ParlSpeech V2 | CC0 1.0 | Yes (underlying Hansard is OPL) |
| HowTheyVote data | ODbL 1.0 / DbCL 1.0 | Yes; share-alike on a *publicly used* derived database |
| TWFY member lists | CC BY-SA 2.5 (per API terms) | Yes with attribution; share-alike |
| Open States people | CC0 | Yes |
| pyannote community-1 | CC BY 4.0, gated | Yes (accept conditions, attribute) |
| WeSpeaker ResNet34/293, TitaNet-L, streaming Sortformer v2 | CC BY 4.0 | Yes (attribute) |
| Sortformer v1, MMS forced aligner | CC BY-NC 4.0 | **No** |
| InsightFace models | Non-commercial research | **No** (licence required) |
| SpeechBrain ECAPA, OpenCV SFace | Apache-2.0 | Yes |
| YuNet, Light-ASD, TalkNet, SaT, NLI DeBERTa zero-shot | MIT | Yes |
| QuanTemp, FIRE, TARGER, fallacy datasets, most Factiverse models | **No licence** | **No** (cannot copy) |

### 9.4 Copyleft and source-available code

- **AGPL-3.0**: parlparse, SayIt, twfy-votes, OpenParliament.ca, HowTheyVote code, Political Watch `qhld-*`, Civio `verba`, Mercure, ParadeDB.
  - Study them, or run them unmodified as separate services.
  - If we modify and expose one over a network, we must publish the modified source.
  - Never import them into `despatch`.
- **GPL-3.0**: openstates-scrapers, Typesense, ClaimBuster spotter, OpenFactCheck, `que_hacen`. A separate process is OK; do not link or import.
- **Source-available, not open**:
  - Redis 8 (RSALv2/SSPLv1/AGPLv3; ≤7.2 BSD-3; use Valkey);
  - Arize Phoenix (ELv2: no managed-service offering);
  - Inngest (SSPL with delayed Apache);
  - Restate (BSL 1.1);
  - Meilisearch EE parts (BUSL-1.1).
- **Ownership changes to note**: promptfoo is "now part of OpenAI" (still MIT); Langfuse is part of ClickHouse since January 2026 (still MIT outside `ee/`).

### 9.5 Personal data and biometrics

- MPs' speech in Parliament is public, but **voiceprints and face templates used to identify people are biometric special-category data** under UK GDPR and EU GDPR Art. 9. Before building the voice library or face gallery:
  - complete a **DPIA**;
  - choose an Art. 9 condition (e.g. data "manifestly made public by the data subject", or substantial public interest under DPA 2018 Sch. 1) with legal advice;
  - follow the ICO's biometric recognition guidance [unverified details].
- In Spain, the AEPD is strict on biometrics.
- **Mic-mode debates with private individuals need explicit consent** for voice enrolment and the camera feature (`live/camera.py`).
- The OPL itself excludes personal data, so UK GDPR still governs member data we process.

---

## 10. What we could not verify (follow-ups)

- Current wording of the 2023 PRU licences: whether they permit automated or AI processing, burnt-in captions, clip length, the watermark requirement, and fees.
- Latency of the parliamentlive.tv `Event/Logs` entries relative to speech onset in live mode; also the delay of the live WebVTT captions. Measure on the next live sitting.
- Whether the Red Bee `mediaLocator` is stable per event or rotates. Today's URL carried no signed token.
- The Commons broadcasting "rules of coverage" wording (camera on the member with the floor); the frames are consistent with it.
- The Congreso live HLS and whether its feed carries name lower-thirds; Congreso audiovisual commercial reuse.
- The CheckThat! 2026 Task 2 data licence (gitlab); Google Fact Check Tools API behaviour (needs a key); the ClaimBuster API's current endpoint (v2 path returned 404).
- Current Eurostat and INE series codes after the 2026 re-coding and rebasing; OBR and IFS machine-readable access; DWP Stat-Xplore API terms.
- Mistral Studio observability and offline-evaluation availability on our organisation tier ("Enterprise-tier organizations" per the docs).
- The exact CLARITY label-to-group mapping, against the dataset card.

---

*Sources: GitHub API and repository files, Hugging Face API and model cards, parliament.uk copyright and PRU pages, the Open Parliament Licence, developer.parliament.uk, parliamentlive.tv and Red Bee endpoints (live test), the Congreso aviso legal and open data, Senado reuse conditions, EP legal notice and Bureau Decision C/2025/341, howtheyvote.eu/about and /data, CLARITY (ACL Anthology 2026.semeval-1.449), CheckThat! 2026 pages, IBM Project Debater datasets page, Zenodo MultiClaim records, docs.mistral.ai (Workflows, Observability), the GOV.UK Service Manual and GOV.UK Frontend docs. All accessed 2026-11-24.*
