# Competitive feature teardown: live political-debate intelligence

**Researched:** 24 November 2026 · **For:** the Marx product team · **Scope:** features, UX and robustness only. Pricing, accounts, billing and sales are left out on purpose.

**How to read the evidence tags**
- **[E] Evidence.** Seen directly on a public page, a public document, or public front-end code and JSON that a public page loads. A URL is given every time.
- **[I] Inference.** Our reading of public evidence, such as field names in served JSON or route names in a JavaScript bundle. It is not a vendor claim.
- **[U] Unverified.** Claimed by a third party, such as a competitor's comparison page, or not checkable from public material.

Nothing here comes from behind a login. Where a page was gated, we say so. Vendor claims about accuracy and latency are their claims, not our measurements.

---

## 1. Executive summary

### The market in one paragraph

Four kinds of product overlap with Marx, and none does all of what Marx does:

1. **Live parliamentary transcription and monitoring** (Polyfact, PolicyMogul, PoliMonitor, Emily, Parallel Parliament, Parvel, Gnowit, Radar Legislativo, Billflo, Dods "Live Mentions"). These products have converged on the same set of features: a transcript a few seconds behind the broadcast, named speakers, keyword alerts, jump-to-video, and a chat with sources. **None of them checks facts, and none judges whether a question was answered.**
2. **Fact-checking technology** (Factiverse, Full Fact AI, ClaimBuster, Newtral, Chequeabot, Maldita, Defacto, InTruth). These products detect, rank and sometimes verify claims, but they are built for newsrooms or consumers. **None models Parliament**: no order paper, no divisions, no MP identity, no ministerial answers.
3. **Spanish election-debate analysers** that appeared for the 29 November 2026 general election (29N Responde, El Debate's Verificador, papeleta.es, electosfera.es, Parvel's elections page). They are the closest analogue to Marx's analysis layer: answered or dodged, talk time, interruptions, commitments, and dual-model verification. But they are **post-hoc or election-only, and none covers parliament**.
4. **Incumbent public-affairs suites** (Dods, DeHavilland/Helio, GovConnex, Vuelio, Navigate, Quorum, FiscalNote, Plural). They are strong on briefings, CRM and "why it matters to you", and weak on live analysis.

Marx's defensible gap is **live analysis plus verification of what is said in Parliament**. The parliamentary tools stop at "what was said". The fact-checkers do not understand Parliament.

### The 22 most valuable features in the market, and who does them best

| # | Feature | Best in market (evidence) | Marx today |
|---|---|---|---|
| 1 | **Transcript seconds behind the broadcast, with member, party and timecode on every passage; any sentence jumps to that second of video** | Polyfact: "Verbatim transcript, seconds behind the broadcast… Member, party and timecode on every passage" ([products/videos](https://www.polyfact.com/en/products/videos)) | Yes (about 0.5 s), with attribution weaker |
| 2 | **Abstain from naming a speaker when unsure** | Polyfact for POLITICO: "When Polyfact is not certain, it writes no name" ([partnership](https://www.polyfact.com/en/partnerships/politico)). Emily shows "Speaker names not announced" ([live](https://emilypolitics.com/live)) | Unclear |
| 3 | **Live chapter feed, latest first**: each chapter has a summary, its speakers and "moments" that open the video at the second | Polyfact Commons page ([HoC](https://www.polyfact.com/en/united-kingdom/house-of-commons-plenary-session)) | Partial (Timeline) |
| 4 | **Alerts "the minute your topic comes up"**, carrying the passage and its timecode | Polyfact ([alerts](https://www.polyfact.com/en/products/alerts)), PoliMonitor (under a minute; [blog](https://www.polimonitor.com/blog/ck6on9sd7nvktjwhfofi4kxpv5mzz8)), Dods Live Mentions ([LinkedIn](https://www.linkedin.com/posts/dods-group-ltd_at-dods-we-believe-political-monitoring-activity-7475141821308952576-oNh_)) | **No** |
| 5 | **Alerts defined in natural language**: an LLM judges relevance and a second LLM writes the alert | Polyfact: "Describe it, AI configures it" ([alerts](https://www.polyfact.com/en/products/alerts)). Parvel runs a two-stage relevance check, then writes a report ([tech](https://parvel.com/p/tech)) | No |
| 6 | **Chat with a sitting**, answered with timecoded sources and quick actions | Polyfact ([videos](https://www.polyfact.com/en/products/videos)), Quorum Quincy ([state](https://www.quorum.us/products/state/)), Parvel ([products](https://parvel.com/p/products)) | No |
| 7 | **MCP server**, so clients ask from Claude, ChatGPT, Mistral or Copilot | Polyfact (a guide per client; [mcp](https://www.polyfact.com/en/mcp)). Parvel (17 tools, including topic create/edit; [docs](https://parvel.com/docs/integrations/mcp)) | No |
| 8 | **Highlight words and get a clip**: an MP4 with subtitles burned in, 16:9 or 9:16, during a live sitting | Polyfact ([videos](https://www.polyfact.com/en/products/videos)), Civly Clip Library ([civly](https://civly.ai/command-center)) | No |
| 9 | **Claim detection ranked by check-worthiness and harm** | Full Fact AI: a SIFT score, a harm score out of 100, and claim types ([product](https://fullfact.ai/product/)). ClaimBuster scores 0–1 ([paper](https://par.nsf.gov/servlets/purl/10644849)) | Partial |
| 10 | **Repeat-claim matching** against an organisation's past fact-checks | Full Fact AI alerts and review queue ([product](https://fullfact.ai/product/)), Factiverse FactiSearch (about 280–300k checks; [arXiv](https://arxiv.org/html/2408.07448)) | No |
| 11 | **Live verdict card** with a 5-level verdict, a confidence meter, a plain-English reason and sources | Defacto ([askdefacto](https://askdefacto.com/)), InTruth ([site](https://intruth-beta.vercel.app/)), Factiverse LiveFC ([arXiv](https://arxiv.org/html/2408.07448)) | Yes, with confidence partial |
| 12 | **Two independent AI verifications, a judge agent, an automatic check that each cited link opens and contains the figure, then human sign-off and a public corrections log** | El Debate Verificador ([eldebate](https://www.eldebate.com/espana/20261120/verificador-cara-cara-feijoo-sanchez-2026_483106.html)) | Partial (Large reviews decisive verdicts) |
| 13 | **Data cards prepared before the debate**, so a matched claim gets a verdict in seconds | papeleta.es ([verificador](https://papeleta.es/verificador)) | Partial (demo-only `debate_facts.py`) |
| 14 | **Answered / partly answered / not answered**, counted per speaker, with question and answer shown side by side | 29N Responde: 718 / 129 / 63 of 910 questions ([home](https://29nresponde.es/es/)) | Yes (live, but not aggregated) |
| 15 | **Debate scoreboard**: talk time and share, turns, longest turn, interruptions given and received, an interruption matrix, a rhythm strip | electosfera ([cara a cara](https://electosfera.es/2026/generales/debates/cara-a-cara-19-noviembre-2026/)), 29N Responde ([debate](https://29nresponde.es/es/debate/2026-11-19-academia-tv-cara-a-cara-sanchez-feijoo/)) | No |
| 16 | **Counts of commitments and attacks per speaker**, plus phases, clashes and "datos enfrentados" (conflicting figures) | 29N Responde ([debate](https://29nresponde.es/es/debate/2026-11-19-academia-tv-cara-a-cara-sanchez-feijoo/)) | Promises in the briefing only |
| 17 | **Committee intelligence**: witness summaries, motion detection and vote outcomes | Gnowit ([blog](https://www.gnowit.com/witness-summaries-and-motion-detection/)) | No |
| 18 | **MP profile**: every intervention linked to its moment, voting summaries compared with the party, rebellions | Polyfact Biographies ([page](https://www.polyfact.com/en/products/policymakers)), TheyWorkForYou ([votes](https://www.theyworkforyou.com/mp/25353/keir_starmer/holborn_and_st_pancras/votes)), Emily (rebellion detection; [data-sources](https://emilypolitics.com/data-sources)) | Partial (majority, recent votes) |
| 19 | **"Why it matters to you"**: the organisation's name marked in transcripts, summaries tailored to the organisation | GovConnex ("you were mentioned 3 times"; [uk](https://www.govconnex.com/uk)), PolicyMogul tailored summaries ([blog](https://about.policymogul.com/blog/create-tailored-summaries-of-any-political-update-in-seconds-with-policymogul/)) | No |
| 20 | **Scheduled briefs**: 07:00 AM brief, sitting-day brief, one consolidated email per session | GovConnex ([uk](https://www.govconnex.com/uk)), Parvel (one email per session; [changelog](https://parvel.com/p/changelog)), Civly 06:00 brief ([civly](https://civly.ai/command-center)) | End-of-sitting briefing only |
| 21 | **Provisional transcript replaced by the official record** | Emily, about 3 h after the House rises ([live](https://emilypolitics.com/live)); PolicyMogul rolls over to Hansard ([blog](https://about.policymogul.com/blog/smarter-ai-dynamic-stakeholders-parliament-live-see-whats-new-in-policymogul/)) | No |
| 22 | **Public accuracy and freshness evidence**: word-by-word comparison with the official record, public metrics, a per-service status page | Polyfact ([transcription-quality](https://www.polyfact.com/en/transcription-quality), [api/public/metrics](https://www.polyfact.com/api/public/metrics)), Parvel 90-day status ([changelog](https://parvel.com/p/changelog)), Emily freshness ([data-sources](https://emilypolitics.com/data-sources)) | No |

### What this means for Marx, in five lines

1. **Close the table-stakes gaps first.** Marx needs alerts, search across sittings, a sourced Q&A on each sitting, a clip button, an MCP server, and a swap to the official Hansard text. Every live competitor has these.
2. **Fix speaker identification by combining signals**, and never guess. Combine the official log, the Speaker's "I call…", the call list, OCR of the on-screen name caption, and voice. This is the main weakness of Marx today, and also of Polyfact: its witness speakers show up as "Intervenant 5".
3. **Make the analysis layer the product.** That layer is: answered or dodged, verified claims, stance, commitments, interruptions, and change against what the MP said before. Nobody does any of it live in Parliament.
4. **Alert on analysis, not on words.** "The minister dodged a question on X." "A claim about Y was contradicted by ONS." "MP Z contradicted their own earlier vote." No product in the market fires alerts on these events.
5. **Publish proof.** That means measured latency, word error rate (WER) and speaker accuracy against Hansard, a published source hierarchy, and a corrections log. In this market, trust is a feature.

---

## 2. Master feature matrix

**Columns**
- **PF** Polyfact
- **PV** Parvel / Parlamento.ai
- **PM** PolicyMogul
- **PL** PoliMonitor
- **EM** Emily Politics
- **PT** Parallel Parliament and TheyWorkForYou
- **GC** GovConnex
- **IN** UK incumbents: Dods, DeHavilland/Helio, Vuelio, Navigate
- **GN** Gnowit
- **RL** Radar Legislativo
- **US** US legislative tools: Quorum, FiscalNote, Plural, Billflo, Hearing Highlights
- **FV** Factiverse
- **FF** Full Fact AI
- **OV** consumer overlays: Defacto, InTruth
- **ES** Spanish debate analysers: 29N Responde, El Debate Verificador, papeleta.es, electosfera
- **CW** campaign war rooms: Civly, WarRoom
- **CI** conversation and clip tools: Gong, Otter, Fireflies, Descript, OpusClip
- **MX** Marx today

**Values**
- **Y**: offered, with public evidence.
- **Y\***: inferred from public front-end code or route names.
- **P**: partial or limited.
- **N**: not found in the public material reviewed.
- **?**: unclear.

A group column shows Y when at least one member offers the feature (see the teardowns). Every cell is backed by the URLs in section 3.

### A. Ingestion and coverage

| Feature | PF | PV | PM | PL | EM | PT | GC | IN | GN | RL | US | FV | FF | OV | ES | CW | CI | MX | Opportunity for us |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| UK Commons chamber, live | Y | N | Y | Y | Y | Y | P | Y | N | N | N | P | P | P | N | N | N | Y | Table stakes; compete on what happens after the transcript |
| Lords, Westminster Hall, Grand Committee, live | Y | N | Y | Y | Y | Y | N | P | N | N | N | N | N | P | N | N | N | P | Turn on every parliamentlive.tv channel by default |
| Select and public bill committees, live | Y | N | Y | Y | Y | Y | P | P | Y | Y | Y | N | N | N | N | N | N | P | Committees are where public-affairs buyers live; add witness-aware analysis |
| Devolved parliaments (Holyrood, Senedd, Stormont) | N | N | P | P | P | P | Y | Y | N | N | N | N | N | N | N | N | N | N | GovConnex and DeHavilland market this; cheap win once the pipeline is generic |
| Spanish Congreso and Senado, live | ? | Y | N | N | N | N | N | N | N | N | N | N | N | P | P | N | N | P | Parvel's Congreso sample has no speaker names and uses 5-minute chunks: beat it on attribution |
| Spanish regional parliaments | ? | Y | N | N | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Later; Parvel covers 17 regions plus Ceuta and Melilla |
| Other parliaments (EU, FR, DE, US, CA, CL…) | Y | Y | N | N | N | N | P | Y | Y | Y | Y | P | P | P | N | P | N | N | Not a priority; keep the architecture multi-legislature |
| TV debates, YouTube, podcasts, social video | Y | Y | N | N | N | N | P | P | N | Y | N | Y | Y | Y | Y | Y | N | P | Election debates are the shared UK/Spain wedge |
| Paste a link or upload a recording | Y\* | Y | Y\* | N | N | N | N | N | N | N | N | Y | Y | N | N | Y | Y | P | One box: paste any URL and get the full Marx analysis |
| In-room microphone capture | N | N | N | N | N | N | N | N | N | N | N | N | N | Y | N | N | Y | Y | Rare. Sell to war rooms, hustings and rehearsal sessions |
| Agenda awareness (today's business, reminders, calendar) | Y | Y | Y | Y | Y | Y | Y | Y | P | Y | Y | N | Y | N | Y | Y | Y | P | Pre-load the order paper and call lists for anticipatory analysis |
| Own rehosted video archive | Y | P | ? | ? | N | N | ? | ? | ? | ? | ? | ? | ? | N | N | Y | Y | P | Keep durable copies for clips, audits and takedown resilience |

### B. Transcription and speaker identification

| Feature | PF | PV | PM | PL | EM | PT | GC | IN | GN | RL | US | FV | FF | OV | ES | CW | CI | MX | Opportunity for us |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Live latency (claimed) | Y (seconds) | P | Y | Y (alert in under 1 min) | Y (under 1 min) | Y | N (same day) | P | P (within 1 h of the end) | P (under 5 min) | P | Y (under 10 s) | Y | Y (2–4 s) | P | N | Y | Y (about 0.5 s) | Show measured latency on screen; it is a lead |
| Provisional text swapped for official text | Y | ? | Y | ? | Y | ? | ? | ? | ? | ? | Y | N | N | N | Y | N | P | N | Reconcile with Hansard automatically and highlight the differences |
| Speaker names from official metadata | Y | ? | ? | ? | Y | Y | ? | ? | Y | Y | Y | N | P | N | N | N | Y | Y | Combine the log, "I call…", call lists and caption OCR |
| Speaker recognition by voice | Y\* | Y | ? | ? | N | N | N | N | ? | ? | ? | Y | N | P | P | Y | Y | P (weak) | Biggest Marx weakness: enrol voices from the archive and combine with the other signals |
| Abstains rather than guessing a name | Y | Y | ? | ? | Y | ? | ? | ? | ? | ? | ? | ? | ? | N | Y | Y | ? | ? | An explicit "Unconfirmed" state with a confidence value |
| Role, party and constituency on each passage | Y | P | ? | ? | P | Y | ? | ? | ? | P | Y | P | P | N | Y | P | N | Y | Add "Minister for X", "Shadow", the witness's organisation |
| Public accuracy benchmark against the official record | Y | N | N | N | N | N | N | N | N | N | N | P | N | N | N | N | N | N | Publish WER and speaker accuracy against Hansard every day |
| Human review and correction loop | P\* | P\* | ? | Y | N | N | ? | Y | ? | N | Y | P | Y | N | Y | N | Y | N | Let users flag and correct a passage; feed the corrections back |
| Multilingual (interface, transcripts, translation) | Y | Y | N | N | N | N | N | P | P | N | P | Y | Y | Y | Y | N | Y | P | English/Spanish parity first |

### C. Understanding: claims, topics, stance, evasion

| Feature | PF | PV | PM | PL | EM | PT | GC | IN | GN | RL | US | FV | FF | OV | ES | CW | CI | MX | Opportunity for us |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Split each speech into arguments or claims | P | N | N | N | N | N | P | N | N | N | P | Y | Y | Y | Y | N | N | Y | Core differentiator; expose it as structured data |
| Check-worthiness score and claim type | N | N | N | N | N | N | N | N | N | N | N | Y | Y | Y | Y | N | N | P | Add claim types (quantity, causal, prediction, promise) and a priority score |
| Live chapters in a hierarchy, with summaries | Y | P | N | N | N | N | N | N | N | N | P | N | N | N | Y | N | Y | P | Build from the order paper plus detected topic shifts |
| Rolling "what is happening now" summary | P | N | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Y | Y | Already ahead; make it something users can subscribe to |
| Topic tagging and topic map | Y | Y | Y | Y | ? | ? | Y | Y | Y | Y | Y | Y | Y | N | Y | Y | Y | Y | Map topics onto each client's issue taxonomy |
| Each speaker's stance on an issue | N | N | Y | N | N | P | Y | P | N | N | P | N | N | N | P | P | N | Y | Merge speech stance, votes and Early Day Motions (EDMs) into a position card |
| Question answered, partly answered, or dodged | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Y | N | N | Y | Own this for PMQs, oral questions and committees |
| Commitments and promises extracted | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Y | N | Y | Y | Track each one to fulfilment |
| Attacks, interruptions, heckles | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Y | N | N | N | Label each turn as attack, defence or proposal |
| Talk time and interaction statistics | N | P | N | N | N | N | N | N | N | N | N | P | N | N | Y | N | Y | N | Cheap once speaker identification works |
| Motion, division and vote detection | N | N | N | N | P | P | N | N | Y | N | P | N | N | N | N | N | N | Y | Alert when a division is called, with a predicted outcome |
| Witness summaries (committees) | P | N | N | N | P | N | N | N | Y | N | P | N | N | N | N | N | N | N | Witness cards: organisation, ask, position |
| Relevance to the client ("why it matters to you") | N | Y | Y | N | Y | N | Y | P | Y | Y | Y | N | N | N | N | Y | N | N | Client profile, then a relevance score per argument |
| Sentiment or tone | N | N | Y | N | N | N | Y | P | N | N | N | N | N | P | N | Y | Y | N | Prefer stance over sentiment; sentiment is weak signal in Parliament |
| Talking-point lineage (who coined a phrase, who repeats it) | Y | N | N | N | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Track "lines to take" across parties, live |

### D. Verification

| Feature | PF | PV | PM | PL | EM | PT | GC | IN | GN | RL | US | FV | FF | OV | ES | CW | CI | MX | Opportunity for us |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Automated live verdicts | N | N | N | N | N | N | N | N | N | N | N | Y | P | Y | P | N | N | Y | Only Marx does this for Parliament |
| Official sources first | N | N | N | N | N | N | N | N | N | N | N | P | P | P | Y | N | N | Y | Publish the source hierarchy |
| Matching against earlier fact-checks | N | N | N | N | N | N | N | N | N | N | N | Y | Y | N | P | N | N | N | Ingest ClaimReview through Google Fact Check Tools, plus Full Fact and BBC Verify |
| Second-model review or judge | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Y | N | N | Y | Two verifiers plus a judge; show when they disagree |
| Automatic check that the source opens and contains the quote | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Y | N | N | Y | Show a "quote found in source" tick |
| Confidence shown | N | N | N | N | N | N | N | N | N | N | N | P | N | Y | P | N | N | P | Calibrated confidence meter |
| Data cards researched before the debate | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Y | N | N | P | Pre-load ONS, OBR and HMRC cards (INE and AIReF for Spain) before each sitting |
| Human sign-off before publishing | N | N | N | N | N | N | N | N | N | N | N | P | Y | N | Y | N | N | N | Optional editor mode for newsrooms |
| Harm or priority score | N | N | N | N | N | N | N | N | N | N | N | N | Y | N | N | N | N | N | Rank the verdict queue by harm and reach |
| Public corrections log | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Y | N | N | N | Version every verdict |

### E. Alerts and delivery

| Feature | PF | PV | PM | PL | EM | PT | GC | IN | GN | RL | US | FV | FF | OV | ES | CW | CI | MX | Opportunity for us |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Live keyword alert ("it was said in the chamber") | Y | Y | Y | Y | Y | P | Y | Y | Y | Y | Y | P | Y | N | N | Y | Y | N | Biggest table-stakes gap |
| Alerts defined in natural language | Y | Y | N | N | N | N | N | N | N | Y | N | N | N | N | N | Y | Y | N | Alert on meaning, e.g. "the minister concedes a delay" |
| Alert when a given speaker speaks | Y | N | N | N | N | Y | N | N | N | N | Y | N | N | N | N | N | N | N | "My MP has been called" |
| **Alert on an analysis event** (a dodge, a contradicted claim, a U-turn) | N | N | N | N | N | N | N | N | N | N | N | N | P | N | N | P | N | N | **Unique: alert on Marx's findings, not on words** |
| Cadence choice: instant or digest | Y | Y | Y | Y | N | ? | Y | Y | Y | Y | Y | Y | ? | N | N | Y | Y | N | Instant for war rooms, digests for consultancies |
| Email | Y | Y | Y | Y | ? | Y | Y | Y | Y | Y | Y | Y | ? | N | N | Y | Y | N | Required |
| Slack or Teams | N | N | Y | N | N | N | N | N | N | Y | N | Y | Y | N | N | N | Y | N | Slack first, for war rooms |
| SMS, WhatsApp or push app | N | N | N | N | Y | N | N | N | N | Y | Y | N | N | N | N | Y | N | N | WhatsApp in Spain; push for comms teams |
| Webhook or API delivery | N | Y | N | N | N | N | N | N | N | Y | Y | N | N | N | N | N | Y | N | Lets agencies wire Marx into their own tools |
| One consolidated alert email per session | N | Y | N | N | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Avoid alert fatigue during long sittings |
| Scheduled briefs (morning, sitting day) | N | P | Y | Y | N | N | Y | Y | Y | Y | Y | Y | N | N | N | Y | Y | N | Send a "rise brief" automatically when the House rises |

### F. Search, archive and memory

| Feature | PF | PV | PM | PL | EM | PT | GC | IN | GN | RL | US | FV | FF | OV | ES | CW | CI | MX | Opportunity for us |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Full-text search across the archive | Y | Y | Y | Y | Y | Y | Y | Y | Y | P | Y | Y | Y | N | Y | Y | Y | P | Search across sittings, filtered by speaker, claim, verdict and topic |
| Click any line to play that second of video | Y | P | ? | ? | N | P | ? | ? | ? | ? | Y | Y | P | N | Y | Y | Y | P | Every argument, verdict and quote should be playable |
| "What did this person say before on this?" | Y | P | Y | N | Y | Y | Y | Y | N | N | Y | Y | N | N | Y | Y | Y | N | A "previously said…" chip on each argument |
| Q&A over one sitting, with sources | Y | Y | Y | N | Y | N | P | P | N | N | Y | N | N | N | P | P | Y | N | Scope chip, e.g. "this chapter" or "this speaker" |
| Q&A across the whole corpus | Y | Y | Y | N | Y | N | Y | Y | N | N | Y | Y | N | N | Y | Y | Y | N | Answer from verified Marx data |
| MP profile with every intervention linked | Y | P | Y | Y | Y | Y | Y | Y | N | N | Y | N | N | N | Y | Y | N | P | Profile plus verdict record plus dodge rate |
| Voting summaries compared with the party, rebellions | N | N | N | N | Y | Y | N | N | N | N | Y | N | N | N | N | N | N | P | Link "says" to "voted" |
| Links to bills and amendments | Y | Y | N | N | Y | Y | Y | Y | Y | Y | Y | N | N | N | N | Y | N | N | Pull up the amendment text when it is debated |

### G. Outputs: briefings, clips, reports, exports, API and MCP

| Feature | PF | PV | PM | PL | EM | PT | GC | IN | GN | RL | US | FV | FF | OV | ES | CW | CI | MX | Opportunity for us |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| End-of-sitting summary | Y | Y | ? | Y | Y | N | Y | Y | Y | Y | Y | Y | N | N | Y | P | Y | Y | Ahead on structure |
| Structured briefing (each side's case, dodges, failed claims, promises, follow-ups) | P | P | N | N | P | N | P | P | P | P | P | P | N | N | P | P | P | Y | Marx's best asset; give it a share link and PDF |
| Key quotes with timecodes | Y | Y | N | N | P | N | N | N | Y | N | Y | Y | N | N | Y | Y | Y | Y | Add a "copy as citation" format (Hansard style) |
| Clip export (MP4, subtitles burned in, 9:16) | Y | P | N | N | N | N | N | N | P | N | N | N | N | N | N | Y | Y | N | Clip plus verdict card on the end frame: unique |
| Clips suggested automatically | P | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Y | Y | N | Suggest the dodges, contradicted claims and clashes |
| Exports (PDF, DOCX, XLSX, CSV, MD) | Y | Y | Y | N | Y | P | Y | Y | N | Y | Y | Y | N | Y | N | Y | Y | P | PDF and DOCX briefing; CSV of claims |
| Branded client reports | N | Y | Y | N | N | N | Y | Y | Y | Y | Y | N | N | N | N | Y | N | N | White-label for consultancies |
| Deep link to a moment or chapter | Y | Y | ? | N | Y | Y | ? | ? | ? | ? | Y | Y | Y | N | Y | Y | Y | P | A link to each argument and verdict |
| Public or partner API | N | Y | N | N | N | N | N | P | N | Y | Y | Y | N | P | N | N | Y | N | Expose the event stream |
| MCP server | Y | Y | P | N | N | N | Y | N | N | N | Y | N | N | N | N | N | P | N | Mistral-native MCP; tools for "dodges", "verdicts" and "positions" |
| Free public pages or live viewer | Y | P | Y | N | Y | Y | N | N | N | N | Y | N | N | N | Y | N | N | N | Public "verified sitting" pages for distribution and search |
| Embeddable widgets | N | N | Y | N | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Embeddable live verdict ticker for newsrooms |

### H. Collaboration and workflow

| Feature | PF | PV | PM | PL | EM | PT | GC | IN | GN | RL | US | FV | FF | OV | ES | CW | CI | MX | Opportunity for us |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Team recipients and subscriptions per topic | Y | Y | Y | ? | N | N | Y | Y | ? | Y | Y | Y | Y | N | N | Y | Y | N | Needed for consultancies with many clients |
| Comments or annotations on the transcript | N | N | N | N | N | N | N | N | N | N | Y | N | N | N | N | N | Y | N | Timestamped notes on any argument |
| Review queue (confirm or dismiss, used for training) | N | N | P | N | N | N | N | N | N | N | N | N | Y | N | Y | N | N | N | Editors confirm or override verdicts |
| Issue board (owner, position, next step) | N | Y | N | N | N | N | Y | N | N | N | Y | N | N | N | N | Y | N | N | Out of scope; integrate rather than build |
| Stakeholder CRM | N | N | Y | Y | Y | N | Y | Y | N | N | Y | N | N | N | N | P | P | N | Integrate rather than build |

### I. UX and visual patterns

| Feature | PF | PV | PM | PL | EM | PT | GC | IN | GN | RL | US | FV | FF | OV | ES | CW | CI | MX | Opportunity for us |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Live feed of chapters and moments, latest first | Y | N | P | N | P | P | N | N | N | N | N | N | P | N | N | N | N | P | See pattern U1 |
| Speaker filter chips with counts | Y | Y | N | N | N | N | N | N | N | N | N | N | P | N | P | N | N | ? | See pattern U2 |
| Jump-to-live or follow-live control | Y | N | Y | N | N | Y | N | N | N | N | N | N | ? | N | N | N | N | ? | See pattern U4 |
| Timeline strip of speakers and topics | N | N | N | N | N | N | N | N | N | N | N | N | N | N | Y | N | Y | N | See pattern U10 |
| Per-speaker debate scoreboard | N | P | N | N | N | N | N | N | N | N | N | N | N | N | Y | Y | P | N | See pattern U9 |
| Floating overlay or second-screen mode | N | N | N | N | N | N | N | N | N | N | N | N | N | Y | N | N | Y | N | "Marx overlay" over any video |
| Native mobile app | N | N | N | N | N | N | N | N | N | N | Y | N | N | P | N | Y | Y | N | Push alerts are the real need |

### J. Trust and transparency

| Feature | PF | PV | PM | PL | EM | PT | GC | IN | GN | RL | US | FV | FF | OV | ES | CW | CI | MX | Opportunity for us |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Every item linked to its source or timecode | Y | Y | Y | ? | Y | Y | Y | P | Y | P | Y | Y | Y | Y | Y | Y | Y | Y | Keep it absolute |
| "Not the official record" label | ? | ? | ? | ? | Y | ? | ? | ? | ? | ? | Y | N | N | N | Y | N | N | ? | Label provisional text and swap to Hansard |
| Public methodology and limits | Y | Y | N | P | Y | Y | N | Y | N | P | P | P | Y | Y | Y | N | N | P | A public "How Marx decides" page |
| Public status, freshness or coverage page | Y | Y | N | N | Y | N | N | N | N | N | N | N | N | N | N | N | N | N | Latency, WER and uptime, live |
| Same rules for every party | N | Y | N | N | N | N | N | N | N | N | N | N | N | N | Y | N | N | Y | Already a Marx rule; display it |
| AI-use labelling policy | N | N | N | N | N | N | N | Y | N | N | Y | N | Y | N | Y | N | N | N | Short page; cheap trust signal |

---

## 3. Teardowns

### 3.1 Polyfact (polyfact.com): the most direct competitor

**What it is.** A Paris company founded in 2024 ([team](https://www.polyfact.com/equipe)). It does AI public-affairs monitoring that puts video first: "the video of public debate, transcribed and attributed as it happens" ([home](https://www.polyfact.com/)). POLITICO Pro's Live Monitoring for the European Parliament, the French Assemblée and the French Sénat has run on Polyfact since October 2026 ([partnership](https://www.polyfact.com/en/partnerships/politico), [POLITICO release](https://www.politico.eu/politico-pro-expands-live-monitoring-across-the-eu-and-france-with-polyfact/)).
- POLITICO's UK Live Monitoring "already existed" before that ([POLITICO Live Monitoring](https://www.politico.eu/live-monitoring/)). **Who powers the UK feed is not stated [U].**

**Coverage.**
- **[E]** The public metrics endpoint [`/api/public/metrics`](https://www.polyfact.com/api/public/metrics) returned `{"documents":5300867,"amendments":1160935,"videos":52211,"sources":1322,"countries":15}` on 24 Nov 2026. It is cached for 1 h.
- **[E]** The UK home page lists the House of Commons, the House of Lords, select committees, Lords committees and Grand Committee, with the live order-paper questions ([home](https://www.polyfact.com/)).
- **[E]** It covers 15 markets: FR, EU, DE, AU, ES, US, GR, IT, PL, PT, QC, GB and others ([llms.txt](https://www.polyfact.com/llms.txt)).

**Features (all [E] unless marked)**

1. **Live transcript.** Each passage shows the member, party, role line and a time range (e.g. "21:12 – 23:20 · Nicolas Ray · LR · Member of Parliament | Allier · Vice-chair … Show more (33 others)").
   - A "Following live" mode.
   - Any sentence jumps to that second of video ([products/videos](https://www.polyfact.com/en/products/videos)).
   - FAQ: "Transcription runs a few seconds behind the broadcast… Chapters, the summary and speaker attribution arrive a few minutes after the end."
2. **Live chapter feed on the chamber page** ([HoC page](https://www.polyfact.com/en/united-kingdom/house-of-commons-plenary-session)).
   - The page describes itself as "What is said in the sittings, update by update, the latest first. Each update opens the video at the second it was said."
   - Each card shows: time (GMT), a Live badge, title (e.g. "Urgent Question: Civil Service pension scheme and Capita"), the lead speaker "and 5 others", a one-line summary, "+ 6 earlier moments", an "In this chapter" list of sub-moments each with a speaker chip, and "Watch the moment" and "Share" actions.
   - Speaker filter chips with counts sit above: "All 30 · Jim Shannon 16 · …".
   - **So chapters are produced during the sitting for plenary sittings,** despite the FAQ wording.
3. **Week day-strip with session state.** Each day of the sitting week shows "Watch the replay", "Watch live" or "From 11:30 GMT", plus "Add to my calendar", with dates and an agenda per day ([HoC page](https://www.polyfact.com/en/united-kingdom/house-of-commons-plenary-session)). The home page lists the live order-paper questions (Q1–Q23) and "This sitting week".
4. **Summary per video.**
   - A headline and keyPoints, each written as a quote with speaker and timecode, e.g. `« … » (Intervenant 5, 15:35)`.
   - "facts": short quotes classed `context` or `statement`, with `numbers`, `speaker`, `startTime` and `paragraphIds` ([video JSON in page](https://www.polyfact.com/videos/780252d8-513c-46da-b79a-a81514100507-vod)).
   - Generated by `gemini-3-flash-preview` (the field `model`) **[E]**.
5. **Hierarchical chapters.** Each chapter has a label, a start time, a summary, its `speakerIDs` and `children` ([same page](https://www.polyfact.com/videos/780252d8-513c-46da-b79a-a81514100507-vod)).
6. **AI chat on a sitting** ([products/videos](https://www.polyfact.com/en/products/videos)).
   - An "Instructions" chip ("Focused on: 1st sitting, opening…").
   - Quick actions: "Summarise this sitting" and "List the amendments".
   - Answers carry numbered sources with timecodes ("[1] Government answer on the state of talks (37:48)").
   - "Summaries land minutes after a session ends."
   - **[I]** It runs on a separate Cloud Run chat service (`PUBLIC_CHAT_URL` in the page bootstrap).
7. **Alerts** ([alerts](https://www.polyfact.com/en/products/alerts)).
   - "Describe your issue in one sentence… Polyfact derives the keywords, the sources to watch and the right cadence: you confirm, it's live."
   - Instant, daily or weekly. Team members subscribe per issue.
   - The alert email carries the passage, the transcript and "the exact moment to watch". The mock-up shows "Said in the chamber at 39:12. Watch the passage or read the transcript."
8. **Clips** ([products/videos](https://www.polyfact.com/en/products/videos)).
   - "Select the words that matter: the video is cut to exactly that passage, subtitles burnt in", in 16:9 or 9:16.
   - Up to 5 min. A branded end card. "Works during a live sitting too."
   - The UI shows "Copy quote" and "Extract clip (15 s)", then a download toast with a filename.
   - **[E]** The front-end code calls `/api/videos/{id}/extract-clip`, `/publish-clip`, `/chapter-share` and `/report-subscription`, plus `/api/social/connect/{provider}`. That last one implies publishing clips straight to social accounts **[I]** ([JS chunk](https://www.polyfact.com/_app/immutable/nodes/199.CMEOLVCh.js)).
9. **Biographies.** "Every intervention in the chamber and in committee hearings, each one linked to the exact moment" ([policymakers](https://www.polyfact.com/en/products/policymakers)).
10. **MCP server** at `mcp.polyfact.com/mcp` ([mcp](https://www.polyfact.com/en/mcp)).
    - Step-by-step guides for Claude, ChatGPT (developer mode), Mistral Vibe, Copilot Studio (OAuth dynamic discovery), Dust and Claude Code/Cursor.
    - Tool descriptions are written to steer models: "Read only, sources cited."
    - Example prompts include week-by-week counts ("How many hearings… mentioned critical minerals over the last two months, week by week?").
11. **Transcription quality page.** "For each sitting below we set our automatic transcript against the verbatim record published by the institution itself. Speech by speech, word by word." So far only one French sitting is listed as "Reviewed" ([transcription-quality](https://www.polyfact.com/en/transcription-quality)).
12. **Research on talking-point genealogy.** It tracks 25 formulas across 8,957 sittings (114 M words): who coins a phrase, who repeats it, and when it dies. It counts rates per million words and marks unconfirmed attributions with "†" ([research](https://www.polyfact.com/en/research/political-talking-points-genealogy)).
13. **Majority simulator**, including the Commons (`?chamber=uk-commons`) ([simulator](https://www.polyfact.com/en/majority-simulator?chamber=uk-commons)).
14. **Pages for search engines and free viewing.**
    - "Every video is free to watch, live and on replay, no account needed."
    - "How to watch" pages per chamber, per committee and per bill series, with an .ics calendar file ([llms.txt](https://www.polyfact.com/llms.txt)).
    - The full transcript is gated: `transcriptGated:true`, and the public page includes only the first few paragraphs **[E]**.
15. **Routes inside the app** ([app bundle](https://www.polyfact.com/_app/immutable/entry/app.LpnVwtSI.js)) **[I, route names only]**:
    - `/elements-de-langage` (talking points), `/digests`, `/textes/[id]/amendements|analyse|fuites` ("leaks"), `/cartos` (stakeholder maps), `/coalition/[slug]`.
    - `/api-politico` (keys, consumption, notebook: the B2B feed to POLITICO), `/my-videos` and `/videos/new` (user uploads), `/videos/recherche`.
    - `/acteurs/[id]/statistiques`, `/acteurs/formules-protocolaires` (forms of address), `/agenda/templates-export`, `/parametres/trophees` (gamification).

**How it likely works**
- **Stack [E].** SvelteKit, DaisyUI themes and PostHog, with Supabase at `api.polyfact.com`, all behind Cloudflare. Google Cloud is suggested by the `x-cloud-trace-context` header and Cloud Run ([response headers](https://www.polyfact.com/en/mcp), page bootstrap).
- **Transcription [E].** Each paragraph object carries `source:"gemini"`, a diarisation `speaker` index, `actor_id`, `actor_source:"mapping"`, `speaker_confidence`, `corrected_text`, `ai_corrected_text`, `is_validated`, `finalized` and `voice_processed_at` ([video page](https://www.polyfact.com/videos/780252d8-513c-46da-b79a-a81514100507-vod)).
  - **[I]** The pipeline is: Gemini ASR with diarisation, then a mapping of diarised voices to official actors (parliament metadata plus voice embeddings), then optional AI correction, then human validation.
- **Live delivery [E].** A Supabase Realtime broadcast channel `video_transcription_{videoId}`, with a polling "grace timer", a watchdog reset, rejoin logic and permission denial handling ([JS chunk](https://www.polyfact.com/_app/immutable/nodes/199.CMEOLVCh.js)).
- **Robustness telemetry on each video record [E]:**
  - `transcriber_cursor_sec`, `transcriber_heartbeat_at`, `transcriber_lost_window_count` and `_sec`, `n_retry`, `fallback`, `capture_ended_reason`.
  - `backupVersions` with `priority_rank`: several video sources for the same sitting, used for failover **[I]**.
  - Video rehosted as HLS on `videos.polyfact.com`; thumbnails on R2.
  - The source is the parliamentlive.tv / Red Bee HLS stream, plus the parliamentlive event metadata: `stacks` give subject and witnesses, and `logMoments` the speaker log ([video page](https://www.polyfact.com/videos/780252d8-513c-46da-b79a-a81514100507-vod)).

**Genuinely good**
- Live chapters with moments and speaker filters.
- Clip from a text selection, also during a live sitting.
- An abstain policy on names.
- Hard evidence of trust: the metrics endpoint and the quality page.
- MCP onboarding for every assistant.
- Distribution through free pages and the POLITICO partnership.

**Weaknesses we can exploit**
- **No fact-checking, verdicts or evasion analysis anywhere.** Its "facts" are quotes, not checks.
- **Speaker attribution breaks on witnesses and ministers.**
  - In a Lords committee page, keyPoints are attributed to "Intervenant 5" and "Intervenant 1": a French placeholder leaking into the English UI ([video](https://www.polyfact.com/videos/780252d8-513c-46da-b79a-a81514100507-vod)).
  - On the Commons feed a minister is "Cabinet Office Minister", with no name ([HoC page](https://www.polyfact.com/en/united-kingdom/house-of-commons-plenary-session)).
  - Names show in legal form ("Timothy James Farron", "Alec Edward Shelbrooke"), with a data glitch ("İmran Hussein").
  - Its research admits "attribution coverage drops in 2025–2026 as the corpus extends to committee hearings" ([research](https://www.polyfact.com/en/research/political-talking-points-genealogy)).
- **Quality evidence is thin.** One reviewed sitting, French only ([transcription-quality](https://www.polyfact.com/en/transcription-quality)).
- **The product is built around France.** Amendments, Légifrance and HATVP are French; the UK features are mostly video.

### 3.2 Parvel / Parlamento.ai (parvel.com, parlamento.ai)

**What it is.** Legislative monitoring for Chile, Spain, Peru and the EU, with Brazil and the US in beta ([products](https://parvel.com/p/products)). The status page lists 5 Chilean sources, **41 Spanish**, 8 Peruvian, 3 EU and 5 Brazilian ([changelog](https://parvel.com/p/changelog)).
- The Spain page covers the Congreso, Senado, BOE, Spanish MEPs, all 17 regional parliaments plus Ceuta and Melilla, and claims "500+ sesiones transcritas" ([/es](https://parvel.com/es)).

**Features [E]**
1. **Ten tools in three groups** ([products](https://parvel.com/p/products)):
   - alerts on transcripts, committee summonses and the official gazette;
   - AI chat on transcripts ("timestamps e información del orador") and on bills; full-text search;
   - live transcription, bill tracking with votes, multi-country coverage, and OCR plus summaries of documents.
2. **A documented transcription pipeline** ([tech](https://parvel.com/p/tech)):
   1. filter the audio;
   2. cut it into chunks without splitting words;
   3. **run several ASR models and combine the best result** ("Modelo A–D → Resultado combinado óptimo");
   4. correct grammar;
   5. **correct meaning and proper names against a legislative database**;
   6. index about 20-word semantic chunks in a vector database;
   7. **an AI reviews each fragment against each user's alert definition**;
   8. **a second AI writes the personalised alert report**, with quotes and context, and emails it.
3. **Recent changes**, a strong sign of product velocity ([changelog](https://parvel.com/p/changelog)):
   - **Filter by speaker** (19 Nov 2026). An "Oradores" button lists the speakers ordered by talk time with their role ("Ministra de Energía"). "Copiar intervenciones" copies one person's text with times. **The URL keeps the selected person, so the link can be shared. Unidentified voices are left out.**
   - **Alerts name the speaker** (17 Nov, Chile). Speech by an unidentified voice is summarised without a name.
   - **Public page for the Spanish election debates** (16 Nov): upcoming, live and finished debates; topic summaries linked to the minute; "no valoran quién ganó". **Candidate proposals compared across 9 topics**, each linked to its page in the manifesto PDF ([elecciones](https://parvel.com/es/elecciones-generales-2026)).
   - **Video clips per chunk** for Facebook and YouTube live; **audio and text are published even when images are missing**.
   - **Failed audio chunks are retried in place**, "sin confundir una caída de conexión con el final de la emisión" (without mistaking a dropped connection for the end of the broadcast).
   - **The clock is stabilised** on MP4s with irregular timestamps.
   - **One email per session** with numbered topics and timestamps that open the moment (8 Oct).
   - **Several recipients per alert, consolidated with no duplicates.**
   - Reminders 10 min before a committee starts (Peru).
   - **Charts, tables, timelines and editable documents in the chat** (19 Oct).
   - API credentials with scoped permissions (6 Oct).
   - **Home page lists sessions being transcribed now, with the minutes transcribed so far** (16 Sep).
   - Private transcription of any audio or video link, with a .md download (31 Aug).
4. **MCP server** at `https://parlamento.ai/mcp`, with guides for Codex, Claude, Cursor, VS Code, Gemini CLI and Windsurf ([MCP docs](https://parvel.com/docs/integrations/mcp)). It has 17 tools:
   - `list_monitoring_spaces/sources/topics`
   - `list/create/update/archive_organization_topic`
   - `list_alerts`, `read_alert`
   - `request_report`, `list_report_requests`, `list_reports`, `read_report`
   - `find_transcripts`, `read_transcript`
   - `list_session_accounts`, `list_calendar`

   Write actions need confirmation, and missing permissions are granted through one consent link.
5. **Analyst reports** at `/r`: weekly sector agendas for clients, with an executive summary and every point referenced ([reports](https://parvel.com/r)). Partner ("LiOS") reports can be prepared and published from AI assistants ([changelog](https://parvel.com/p/changelog)).

**How it likely works**
- The public Congreso transcript page ([17560](https://parlamento.ai/es/diputados/sesion-plenaria/17560)) contains:
  - `chunks` of **300 s** (`timestamp_seconds: 300, 600…`), each with `final_transcript_chunk`, `link_to_audio` (a WAV on Scaleway Object Storage, Warsaw), `requiresReview` and `link_to_video`;
  - `speakerRecognition:false`, `silenceGaps`, and pagination (43 chunks over 3 pages).
- Guests get a "Vista parcial" (partial view) **[E]**.
- Front end: Svelte with bits-ui / shadcn-svelte classes **[I]**.

**Genuinely good**
- Multi-model ASR consensus with name correction from a database.
- Per-user relevance gating of alerts by an LLM.
- Consolidated alerts.
- Robustness details in the changelog.
- Speaker-filtered views that keep their state in the URL.
- A public status page.
- An MCP server that can **write** configuration.

**Weaknesses**
- **The Spanish Congreso transcript has no speaker attribution** (`speakerRecognition:false`) and is cut into **5-minute blocks**. That is unusable for argument-level analysis ([17560](https://parlamento.ai/es/diputados/sesion-plenaria/17560)).
- No fact-checking; summaries "no valoran" (make no judgement).
- Spain showed "Rendimiento reducido" (degraded performance) on the status page on 24 Nov ([changelog](https://parvel.com/p/changelog)).
- The products page says "más de 27 fuentes" while the status page lists 62 (5 + 41 + 8 + 3 + 5): the source count is inconsistent.

### 3.3 PolicyMogul (policymogul.com)

**Features [E]**
- **Parliament Live**: "We track everything that happens in the Commons, the Lords, Westminster Hall and Committee meetings in real-time… you don't even need to be a PolicyMogul user to see it"; it "rolls over to the official Hansard when it's published" ([blog](https://about.policymogul.com/blog/smarter-ai-dynamic-stakeholders-parliament-live-see-whats-new-in-policymogul/)). It is only on the higher plans ([commswith.ai review](https://www.commswith.ai/tools/policymogul/) [U]).
- A "custom-built AI transcriber", with alerts by email and Slack "with alert timings you control" ([LinkedIn](https://www.linkedin.com/feed/update/urn:li:activity:7321457998625660929)).
- **Tailored summaries**: the user describes their organisation once, and every update is summarised "to what matters to you" ([blog](https://about.policymogul.com/blog/create-tailored-summaries-of-any-political-update-in-seconds-with-policymogul/)). Q&A "about any update… including committee transcripts" ([blog](https://about.policymogul.com/blog/smarter-ai-dynamic-stakeholders-parliament-live-see-whats-new-in-policymogul/)).
- **Dynamic groups**: saved stakeholder queries that keep themselves up to date ("policymakers vocal about an issue in the past 30 days, excluding shadow government, only from Scotland, the North East and Northern Ireland"), with Excel export ([blog](https://about.policymogul.com/blog/smarter-ai-dynamic-stakeholders-parliament-live-see-whats-new-in-policymogul/)).
- Alerts: immediate, daily, twice-daily or weekly; email or Slack; a feedback system against "email blindness"; **embeddable widgets**; PDF reports; a lobbying platform used by policymakers ([political monitoring](https://about.policymogul.com/product/political-monitoring/)).
- **Live UI, from the public JS bundle** ([bundle](https://cdn.policymogul.com/builds/prod/master-eae0baa0a77ae7b3b05c724e93665c42dc1715ea/entries/index-CG6y5LMB.js)) **[E]**:
  - a counter "N of M relevant remarks / contributions" with previous and next buttons;
  - a **typewriter reveal** of incoming live text (character callbacks);
  - a floating rounded **"go to live transcription" pill** that appears once the user scrolls away;
  - an empty state: "When this event starts, the live transcription will appear here… create a keyword alert";
  - a `transcriberRunning` flag per event.
- **Endpoints [E], what they suggest [I]:**
  - `/api/transcriber/create-diarised-transcript`, `update-…`, `download-transcript`, `list-transcripts`: a diarised transcription tool for user uploads.
  - `/api/stakeholder/generate-summary`: an AI profile of a stakeholder.
  - `/api/ai-assistant/content-chat`.
  - `…constituent-response-instructions`: AI help for MPs' offices replying to constituents.

**Good.** A free public live view, tailored summaries, dynamic stakeholder groups, and good live-reading UX (the counter and jump-to-live).

**Weak**
- No verification and no analysis beyond summaries.
- It argues *against* real time ("true 'real-time' coverage… is overwhelming") ([monitoring](https://about.policymogul.com/product/political-monitoring/)).
- Live is only on the higher plans; devolved parliaments only in week-ahead emails ([GovConnex comparison](https://www.govconnex.com/uk/compare/uk-political-monitoring-services) [U]).

### 3.4 PoliMonitor (polimonitor.com)

- **Broadcast Alerts**: "be alerted instantly when any keywords you track are mentioned in Parliamentary debates or committee meetings". Full transcripts can be browsed by date, then source, then **hourly blocks**. Boolean operators are supported ([help](https://www.polimonitor.com/help)) **[E]**.
- An AI transcription service launched in 2021, with the vocabulary tuned on debates since 1990 ("202,000 words") ([launch](https://www.polimonitor.com/blog/polimonitor-launches-bold-as-brass-ai-parliamentary-transcription-service)). "An alert in less than a minute" ([blog](https://www.polimonitor.com/blog/ck6on9sd7nvktjwhfofi4kxpv5mzz8)).
- AI summaries are **edited by human experts** before they go out ([blog](https://www.polimonitor.com/blog/knowledge-is-powerful)).
- **Gap:** transcripts are presented as raw hourly blocks. There is no analysis and no AI assistant ([GovConnex comparison](https://www.govconnex.com/uk/compare/uk-political-monitoring-services) [U]).

### 3.5 Emily Politics (emilypolitics.com, Sinatra AI Ltd, in beta)

- **Emily Live, free** ([live](https://emilypolitics.com/live)) **[E]**:
  - "Near-live (typically under a minute), speakers named where Parliament's annunciator publishes them, replaced by the official Hansard text once it is published."
  - A banner: "Near-live automatic transcript. Not the official record", with a Details/Hide disclosure.
  - Each debate's permanent page switches to Hansard "about three hours after the House rises".
  - Unknown speakers show as **"Speaker names not announced"**.
  - One page per debate, e.g. `/live/2026-11-24/urgent-question-civil-service-pension-scheme`.
  - **Ask Emily**: a public Q&A with sources and an opt-in checkbox, "Publish this question and answer… gets its own public page that search engines can list".
- **Product** ([home](https://emilypolitics.com/)):
  - Live transcription of both Houses and select committees, "flags the moment your issue comes up".
  - "Your briefing is ready before the minister sits down": a board note in which every line links to Hansard, with export to PDF.
  - Meetings and follow-ups CRM; **"Ask Emily on WhatsApp"**; news and X filtered by issue.
- **Data transparency** ([data-sources](https://emilypolitics.com/data-sources)):
  - 32 sources and 11 Parliament APIs, with the sync frequency of each.
  - **Freshness is measured** and published on statistics and status pages.
  - Divisions come with "rebellion detection". Committee oral evidence has witness attribution.
  - It even discloses that "7 contributions… hold a clipped excerpt; not yet repaired".
- **Weakness [E].** The public live text has visible ASR artefacts: merged or duplicated fragments ("announcementmarket", "theirTheir", repeated lines). Many lines read "Speaker names not announced" ([live](https://emilypolitics.com/live)). The front end is Next.js (Turbopack chunks) **[I]**.

### 3.6 Parallel Parliament and TheyWorkForYou

- **Parallel Parliament live transcription** ([live-transcription](https://www.parallelparliament.co.uk/live-transcription)):
  - Commons, Lords, Westminster Hall, Grand Committee and committee rooms.
  - "Attributed speakers"; today's transcripts need a subscription, older ones are free.
  - A sitting page shows: speaker with constituency and party, "Copy Link" per contribution, "Watch Live", "Skip to latest contribution", and "Print Debate (subscribers)" ([example](https://www.parallelparliament.co.uk/live/2026-09-08/commons-chamber)).
  - **Weakness [E/I].** The text shows rolling-caption duplication ("We We start We start the motion…"), which suggests it comes from broadcast subtitles **[I]**.
- **TheyWorkForYou (mySociety)** ([alerts](https://www.theyworkforyou.com/alert/), [votes](https://www.theyworkforyou.com/mp/25353/keir_starmer/holborn_and_st_pancras/votes)):
  - Free alerts on a phrase, or when an MP, MSP, MS or MLA speaks (from Hansard, not live).
  - **Voting summaries** grouped by policy ("Consistently voted for…"), with an "alignment score with their party" and "Comparable Labour MPs generally voted for". This is the pattern for the "says" vs "votes" card on Marx's MP profiles.

### 3.7 GovConnex (govconnex.com)

All [E] from [govconnex.com/uk](https://www.govconnex.com/uk):
- Monitoring of all four UK parliaments.
- **Same-day select committee transcripts "with your name marked"** ("Transcript ready · 3 mentions marked").
- An **07:00 AM Briefing** and a **09:30 Sitting Day Brief**, each with a "Why it matters" line tied to the client's assets ("your Teesside site", "your Schedule 2 amendment").
- **Who is driving the debate**: an issue with "284 mentions · last 12 months", a sentiment split, and the top MPs by share ("Michael Shanks Lab · 11%").
- **Where the debate is heading**: "Supportive · 8 voices / Opposed · 5 voices" with each argument summarised.
- **Constituency mapping** of the organisation's sites, spend and jobs.
- An **issue board** with stage, position, owner and next step (the "Needs attention" / "Following" / "Snoozed" / "Closed" buckets).
- Meeting briefs with a source per point; MCP for Claude, ChatGPT and Copilot; ISO 27001.

GovConnex also publishes a **competitor comparison** ([compare](https://www.govconnex.com/uk/compare/uk-political-monitoring-services)). It was useful for cross-checking incumbents, but it is a competitor's own page **[U]**.

**Gap.** Nothing is live; committees are transcribed the same day. No verification.

### 3.8 UK incumbents: Dods, DeHavilland (Helio), Vuelio, Navigate

- **Dods**
  - **Live Mentions** (June 2026): "real-time alerts when you, your organisation or a competitor are mentioned during parliamentary proceedings, with instant transcript context" ([LinkedIn](https://www.linkedin.com/posts/dods-group-ltd_at-dods-we-believe-political-monitoring-activity-7475141821308952576-oNh_)).
  - **Dods AI** answers from "over 2 million expertly curated documents", every answer "citation-driven" ([Dods AI](https://www.dodspoliticalintelligence.com/what-we-do/dods-ai/)).
  - Its AI policy lists "automated transcription of parliamentary sessions", "automatically generated briefings" and "automatically updated profiles of Members of Parliament". AI is "clearly identified… never applied silently or by default" and it does not "profile, score, or rank people". It runs on AWS ([policy](https://www.dodspoliticalintelligence.com/ai-transparency-responsible-use-policy/)).
  - Consultant-led ([monitoring](https://www.dodspoliticalintelligence.com/what-we-do/political-monitoring/)).
- **DeHavilland / Helio**
  - The Helio platform launched in the UK in March 2026, mixing AI and analysts ([announcement](https://dehavilland.co.uk/2026/03/24/introducing-helio-in-the-uk/)).
  - **Havi** drafts emails to MPs from research ([Havi](https://dehavilland.co.uk/services/havi-your-ai-assistant/)).
  - "Helio Transcript covers every Westminster meeting, reviewed by analysts", plus sentiment tracking ([GovConnex comparison](https://www.govconnex.com/uk/compare/dehavilland-vs-dods) [U]).
- **Navigate Politics**: human-led; an **08:30 Morning Briefing**; "live summaries of question sessions, urgent questions and statements" ([home](https://www.navigatepolitics.co.uk/); [GovConnex comparison](https://www.govconnex.com/uk/compare/uk-political-monitoring-services) [U]).
- **Vuelio**: political modules inside a PR suite; real-time transcripts are not mentioned ([GovConnex comparison](https://www.govconnex.com/uk/compare/uk-political-monitoring-services) [U]).
- **Pattern.** Incumbents sell human judgement plus AI search. **None offers live analysis or verification.** Live Mentions from Dods shows the incumbents are moving to live alerts.

### 3.9 Gnowit, Parliamentary Live (Canada)

- "Monitoring live video feeds of Canadian federal and provincial parliamentary sessions and committee meetings in near real-time" ([product](https://www.gnowit.com/products/parliamentary-live/)).
- **Clipping and sharing**: "Select the sections of your transcripts that you want to share."
- **Witness summaries** ("who testified and on which topic… positions and recommendations") and **motion detection** ("automatically flags when motions occur, highlights vote outcomes") ([blog](https://www.gnowit.com/witness-summaries-and-motion-detection/)).
- The pricing page says transcripts are "available within one hour of meeting conclusion", with speaker identification and "your topics identified in every meeting" ([pricing](https://www.gnowit.com/pricing/)). The claims ("near real-time" vs "within one hour") are inconsistent **[E]**.
- A suggested workflow: **materiality tags** (high, medium, low), and a 5-minute executive brief laid out as "What changed / Why it matters / Next step (owner + deadline)" ([blog](https://www.gnowit.com/committee-intelligence-tracking-witnesses-motions-and-amendments/)).

### 3.10 Radar Legislativo (Chile)

All from [radarlegislativo.cl](https://www.radarlegislativo.cl/) **[E]**:
- Captures the Congress HLS and YouTube streams.
- "Whisper converts the audio to text with timestamps and speaker attribution."
- AI classifies the bill numbers, the macro-topic, the committee and the participants of each intervention.
- **Under 5 min from live stream to inbox.**
- Delivery: **WhatsApp** (instant), email (daily bulletins, weekly agenda, dossiers per bill), Slack, **Microsoft Teams webhook**, API and webhooks.
- **Industry presets**: "Eliges tu industria y la IA arma tus keywords" (pick your industry and the AI builds the keywords), across 15 macro-topics.
- **Lesson:** onboarding by industry template is good for consultancies.

### 3.11 US legislative tools: Quorum, FiscalNote, Plural, Billflo, Hearing Highlights

- **Quorum.** AI State Committee Transcripts: "time-synced video", search by keyword, speaker or bill number, "copy-ready evidence", conversational questions ("What did Senator Smith say about SB 1203?"). "Transcripts are AI-generated and time-synced to the official video; **the video remains the authoritative source of record**" ([news](https://www.quorum.us/company-news/ai-powered-state-committee-transcripts/)). Agents: Bill Tracker, Meeting Prep, Policy Comms ([federal](https://www.quorum.us/products/federal/)).
- **FiscalNote / CQ.** Transcripts in two tiers: **AI within 1 hour, then proofread within 24 hours**. Comments on transcripts shared in project folders ([transcripts](https://fiscalnote.com/products/congressional-hearing-transcripts)). An MCP server and bill forecasts ([PolicyNote](https://fiscalnote.com/products/policynote), [vs Quorum](https://fiscalnote.com/blog/fiscalnote-vs-quorum)).
- **Plural.** Summaries on arrival, version-to-version diffs, a **momentum indicator**, similar bills across jurisdictions ([home](https://pluralpolicy.com/), [federal](https://pluralpolicy.com/solutions/federal-ai-legislation-tracker/)).
- **Billflo.**
  - Live transcripts and "a summary with the key topics minutes after it ends"; video timestamps ([home](https://www.billflo.ai/)).
  - Alerts on bills, committees, **speakers** and keywords by **SMS, push and email**.
  - "**Each alert is set to interrupt or to wait for the daily digest, so urgency stays meaningful**" ([alerts](https://www.billflo.ai/solutions/alerts)).
  - Sourced answers; "arguments for and against"; an Android app ([download](https://www.billflo.ai/download)).
- **Hearing Highlights.** Same-day transcripts, "speakers named on every line", "every line linked to the video", free to read after 7 days, a morning digest, week-ahead pages. **No search and no alerts** by its own admission ([home](https://hearinghighlights.com/), [comparison](https://hearinghighlights.com/best-hearing-monitoring-tools)).

### 3.12 Factiverse: Gather and live fact-checking

- **Gather** ([video-audio](https://www.factiverse.ai/solutions/video-audio)):
  - Monitors YouTube, TikTok and other channels.
  - Transcribes and "pulls every checkable claim… ties the claim to a named speaker in your database".
  - Each claim links to its moment with supporting or disputing sources. "**You decide which sources count.**"
  - Claims "<10s latency from claim spoken on air to verified claim delivered to the newsroom".
  - **Live monitoring is run by Factiverse as a service, not self-serve.**
- **SVT.** A morning briefing that covers 120 h of daily political video; instant reports per new video; a searchable archive "by claim, by speaker, by topic, by date"; Slack, email and dashboard ([case](https://www.factiverse.ai/blog/how-svt-can-now-see-every-story-before-it-breaks)).
- **Tjekdet.** A 12-hour parliament debate with a live dashboard; "the system suggested relevant fact-checks in real time"; an Excel export of timestamped claims ([case](https://www.factiverse.ai/blog/we-handle-the-debate-your-team-does-the-journalism)). Moldova: 368 claims tagged by theme ([case](https://www.factiverse.ai/blog/moldovas-election-debates-368-claims-nothing-missed)).
- **Architecture (LiveFC paper)** ([arXiv](https://arxiv.org/html/2408.07448)) **[E]**:
  1. streaming ASR and diarisation;
  2. claim normalisation with **Mistral-7B** (resolving co-references so each claim stands alone);
  3. an XLM-RoBERTa check-worthiness classifier;
  4. claim decomposition into questions, and topics;
  5. evidence from Google, Bing, Wikipedia, You.com, Semantic Scholar and FactiSearch (about 280k fact-checks);
  6. an NLI verdict (supported or refuted) by majority vote, plus a justification summary.

  "Our funnel processes sound faster than video; up to 30 seconds faster" ([blog](https://www.factiverse.ai/blog/our-takeaways-from-the-worlds-first-real-time-fact-checking-service)). Output JSON includes **speaking time** per candidate.
- **Weaknesses.**
  - Binary verdicts; web-first evidence.
  - Noise: "757 claims" in a 90-minute debate ([report](https://www.factiverse.ai/blog/live-fact-check-of-the-us-presidential-debate)).
  - Not parliament-aware; live is a managed service.

### 3.13 Full Fact AI

From [product](https://fullfact.ai/product/) **[E]**:
- A **Claims view** ranked by "SIFT score and relevance", with filters for custom categories, "not yet reviewed" and date. **Confirm or dismiss.**
- **SIFT analysis**: an AI verdict, a **harm score out of 100**, and factors (misleading, believable, actionable, consequential), with interpretations and source-linked corrections.
- **Alerts** when a tracked claim resurfaces, landing in a **shared review queue**.
- **Slack** messages with star and mute.
- **Live**: transcripts from TV, radio, YouTube, TikTok, Instagram and podcasts, with claims highlighted inline and matches to tracked claims in a **right rail**; "Highlights Only" toggle. **Custom schedules** for recurring programmes.
- Search by claimant with **name-variant merging**, by party group, and by claim type (quantity, correlation, opinion, prediction, voting…). The URL keeps the search state so it can be shared.

Method and limits:
- Check-worthiness is an LLM answering 10 yes/no questions, fed into a linear model (score 1–5). Search, matching and live run on **Gemini** ([HIIG report](https://www.hiig.de/wp-content/uploads/2026/11/Full_Fact_AI_Impact_Assessment_Report_11_2026.pdf)).
- **Matching precision: about 10% exact repeats and 66% "related"** in Full Fact's own evaluation (same report).
- The live workflow is a shared document with one claim per row; AI "instantly flag[s] any potential repeat claims" ([blog](https://fullfact.org/blog/2025/apr/multitasking-ai-tools-and-22785-words-of-preparation-how-we-live-fact-check/)).
- Monitoring includes **Hansard**. Fact-checkers write to MPs who repeat misleading claims ([blog](https://fullfact.ai/blog/how-ai-can-help-fact-checkers/)).
- **Gap.** SIFT gives an AI verdict and a harm score, but the final call rests with human fact-checkers ([HIIG report](https://www.hiig.de/wp-content/uploads/2026/11/Full_Fact_AI_Impact_Assessment_Report_11_2026.pdf)), and it is not a parliamentary product. Still, it has the best UK claim-triage UX.

### 3.14 Consumer overlays: Defacto and InTruth

- **Defacto** ([askdefacto.com](https://askdefacto.com/)):
  - An **always-on-top overlay** on macOS and Windows; captures the microphone and system audio; **on-device Whisper**; only the claim text goes online; "~2s to verdict".
  - **Five verdicts** (True, False, Misleading, Needs context, Unverifiable), "Color and icon, never hue alone".
  - A **confidence meter** ("a 71% reads differently from a 96%"), a plain-English explanation and linked sources.
- **InTruth** ([Chrome store](https://chromewebstore.google.com/detail/intruth/ikmpglbpcdoapfelcbfpoaddmhmaaocg), [site](https://intruth-beta.vercel.app/), [GitHub](https://github.com/rpanigrahi222/intruth-factcheck)):
  - Pipeline: tab audio, then Deepgram with speaker separation, then a rolling context window for claims, then live web search with a Claude verdict.
  - Five levels, including "Substantially true"; **"Speaker conviction"** (hedging, certainty and speech rate per claim); MBFC bias tags on sources.
  - Weaknesses: the **user assigns speakers by hand**, and store reviews say "I don't get any output at all" ([review](https://elpoligrafo.es/en/intruth-the-extension-that-checks-live-if-a-politician-is-telling-the-truth/)).
- **Lesson for Marx:** the verdict-card anatomy (verdict, confidence, why, sources) and an overlay mode are worth copying. These products are not competitors for B2B buyers.

### 3.15 ClaimBuster, Newtral, Maldita, Chequeado, Logically, BBC Verify, Google Fact Check

- **ClaimBuster** scores every sentence 0–1 for check-worthiness (DistilBERT). It ran live on closed captions of all 2016 US debates and **inferred speakers from Twitter**. It matches against the Google Fact Check API ([TIST paper](https://par.nsf.gov/servlets/purl/10644849), [VLDB](https://vldb.org/pvldb/vol10/p1945-li.pdf)).
- **Newtral**:
  - **ClaimHunter**, built on BERT: precision "above 85% in Spanish" ([newtral](https://www.newtral.es/periodismo-inteligencia-artificial-avances-newtral/20220624/)).
  - A video editor that shows "**the full video, the synced transcript, highlighted sentences, a verifiability percentage**", with a Slack ping when ready; 72% less time spent on detection ([LatamChequea PDF](https://latamchequea.com/wp-content/uploads/2026/05/La-IA-en-medios-de-fact-checking.-La-experiencia-de-Newtral.pdf)).
  - **ClaimCheck** for repeats ([methodology](https://www.newtral.es/metodologia-transparencia/)).
  - Journalists delete or add claims to retrain the model.
- **Maldita**:
  - The live-debate method is human: claims logged one per row in a sheet, three levels of review, and **true statements are not published** ([4-N](https://fundacionmaldita.es/es/news/periodismo-e-investigacion/malditaes-verificara-en-directo-el-debate-del-4-n)).
  - It is building open models on its own GPUs (Botalite, used by 23 organisations) ([news](https://www.fundacionmaldita.es/es/news/desarrollo-tecnologico/infraestructura-propia-ia-para-verifica)).
  - Election "Buloteca" with WhatsApp intake ([buloteca](https://maldita.es/buloteca-electoral/)).
- **Chequeado (Chequeabot)**:
  - Identifies checkable sentences, detects already-verified data, raises misinformation alerts, and transcribes in real time; used in 7 countries ([chequeabot](https://chequeado.com/chequeabot/), [live list](https://chequeado.com/transcripcion-en-vivo/)).
  - **Speaker ID trick: they "captured frames from the video at fixed intervals… so we have the name of each senator speaking thanks to the on-screen caption (*zócalo*)"** ([2018 post](https://chequeado.com/hicimos-el-primer-chequeo-en-vivo-del-mundo-con-transcripcion-automatica/)). This applies directly to parliamentlive.tv name captions.
- **Logically Intelligence**: "Situation Rooms" (keyword monitoring), narrative and threat detection, network maps, a **countermeasures** tab with ticketing ([review guide](https://bwi-api-react.businesswireindia.com/Uploads/news-multimedia/documents/LogicallyIntelligenceReviewGuideFinal_71778.pdf), [product](https://logically.ai/products/logically-intelligence)). Relevant to war-room workflows, not to parliament.
- **BBC Verify Live**: a live page of verification work through the day, "pulling back the curtain" ([launch](https://www.bbc.co.uk/mediacentre/articles/2025/bbc-verify-live)). Speech fact-checks are posted as entries ([Farage speech](https://www.bbc.com/news/live/ckgd3x75l2dt)). Politicians now invoke it on air ("I'm sure BBC Verify after this debate will verify this") ([QT fact-check](https://www.bbc.com/news/articles/c844dp1yg1lo)).
- **Google Fact Check Tools**: a `claims:search` API (query, language, publisher filter, `maxAgeDays`) returning ClaimReview objects (claimant, rating, publisher, URL) ([API](https://developers.google.com/fact-check/tools/api/reference/rest/v1alpha1/claims/search)). **Free input for Marx's "already fact-checked" matching.**

### 3.16 Spanish debate analysers for the 29N election: the closest analogue to Marx's analysis layer

- **29N Responde** ([home](https://29nresponde.es/es/), [cara a cara](https://29nresponde.es/es/debate/2026-11-19-academia-tv-cara-a-cara-sanchez-feijoo/)):
  - "Lo que dicen los candidatos, pregunta a pregunta" (what the candidates say, question by question), with the literal quote and the exact second.
  - **Three-way answer rating**: "Responde" (718), "Responde en parte" (129: "Indicamos qué se quedó sin contestar", we show what went unanswered), "No responde" (63: "Enseñamos la pregunta y la respuesta para que lo compruebes", we show question and answer so you can check).
  - The **debate page shows, per candidate:** talk time (38:02, 51%), 83 interventions, questions answered (6/6), **Compromisos: 20**, **Descalificaciones: 4**.
  - "7 fases, 11 choques, 5 datos enfrentados y 6 descalificaciones" (7 phases, 11 clashes, 5 conflicting figures, 6 attacks); a phase-by-phase list with timestamps.
  - "Antes del debate": what each candidate said in earlier interviews, per topic, next to their **manifesto proposals with page numbers**.
  - "Verificado por otros" (checked by others) links to RTVE Verifica.
  - Unknown interviewers are shown as "(nombre por confirmar)" (name to be confirmed).
  - "Pregunta a la IA" answers **only from the site** and cites each source.
  - A corrections page; 9 languages.
- **El Debate, Verificador** ([page](https://www.eldebate.com/espana/20261120/verificador-cara-cara-feijoo-sanchez-2026_483106.html)):
  - Transcript, then segments of a few minutes each, then each sentence classed as checkable, opinion, promise or personal.
  - **Two independent AI verifications, then a judge agent; each card says whether the two agreed.**
  - **A program opens every cited link and checks the figure appears on the page.**
  - A journalist approves; corrections stay visible with their date.
  - Four verdicts; "Falso, nunca mentira" (false, never "lie").
  - Official sources first; never cite an unopened source; the newspaper is never the sole source.
- **papeleta.es** ([verificador](https://papeleta.es/verificador)):
  - Live during the broadcast.
  - **"Datos preparados"** (prepared data): the figures most often cited (employment, housing, prices, pensions) are gathered beforehand with their official source (INE, Eurostat, Banco de España, AIReF, BOE, Congreso, Seguridad Social), so "si una frase coincide con uno, la ficha sale en segundos" (if a sentence matches one, the card is out in seconds).
  - Otherwise an AI searches official sources and another AI checks that each source says what is cited; then human approval.
  - After the debate, a full re-pass against the official video. It counts opinions vs checkable claims per person, and moderators are not scored.
- **electosfera** ([cara a cara](https://electosfera.es/2026/generales/debates/cara-a-cara-19-noviembre-2026/)):
  - Per person: minutes and share, words, words per minute, turns, **longest turn**, **interrupts / is interrupted**, cut off by the moderator.
  - A **"who interrupts whom" matrix**.
  - A **rhythm strip**: one band per turn, ticks for interruptions, a topic band below; clicking filters the transcript.
  - "Momento más tenso" (most tense moment) with a timestamp; a definition of what counts as an interruption.
- **ABC** ran an AI-assisted classification of each turn as **attack, proposal or defence**, with interruptions and "déjeme hablar" (let me speak) counts, reviewed by editors ([ABC](https://www.abc.es/espana/cara-cara-graficos-20261119091538-nt.html)).
- **Open-source verifier of The Wild Project interviews**: Whisper large-v3-turbo, a local speaker model, then Claude per topic block, with "otros_verificadores.json" (what Newtral, Maldita and EFE published on the same claim) ([GitHub](https://github.com/PabloPC05/verificacion-podcast)).
- **Takeaway.** Spain already expects these analytics for debates. Marx's Spanish demo has to at least match them (scoreboard, answer rating, prepared data cards, the dual-verifier pattern), and then bring them **live and to Parliament**.

### 3.17 Campaign war rooms: Civly and WarRoom

- **Civly** ([command center](https://civly.ai/command-center), [what's new](https://civly.ai/whats-new)):
  - **Clip Library**: debates, forums, town halls, podcasts and floor sessions "transcribed with every speaker labeled… Name a speaker once and it applies across the video".
  - Phrase search jumps to the second; mark in and out, then download an MP4.
  - **"Standing asks"**: the AI reviews every new video and flags matching moments ("a contradiction, an attack line, a topic").
  - The AI **assembles a narrated video** from saved moments. Every video is archived "so the clip survives even if the original is taken down".
  - A **06:00 brief** in four parts: "What moved overnight / What it means / Do this first / New on tape" (e.g. "Opponent's channel, 41:18 — contradicts his floor speech from March. Clip is cut and ready").
  - Urgent items go out as iPhone push alerts.
- **WarRoom** ([site](https://www.thewarroom.ai/), [case study](https://rodericandrews.com/war-room-case-study/)):
  - A **SWOT radar** dashboard; "every alert is tied to SWOT classification".
  - "Daily Clips" ranked with a "why this matters" line.
  - A **Publication Bias Atlas** of outlets' lean.
  - An AI Workspace exporting Google Docs, DOCX and PDF.
- **Lesson.** For political teams the unit of value is "a contradiction, already clipped, with the response drafted". That is Marx's verification plus clips plus lines to take.

### 3.18 UX analogues: Gong, Otter, Fireflies, Descript and OpusClip, Bloomberg, live formats

- **Gong**:
  - The call page has a talk-time bar under the player, so the user can listen to one participant.
  - An AI outline with timestamps; **colour-coded topic chips** that jump to the moment; a Trackers panel with clickable timestamps; timestamped comments; Stats (talk ratio, longest monologue) ([call page](https://help.gong.io/docs/about-the-call-page), [topics](https://help.gong.io/docs/about-call-topics)).
  - **AI trackers are written as questions** ("Did the rep discuss pricing?") rather than keywords ([trackers](https://help.gong.io/docs/about-trackers)).
  - Interaction-stat definitions ready to reuse (interactivity counted per 5-minute block, patience as the median pause) ([stats](https://help.gong.io/docs/understand-your-team-s-call-stats)). "ON AIR" calls can be listened to live.
- **Otter and Fireflies**:
  - A live summary during the meeting; AI chat in and across meetings; speakers tagged once and recognised later ([Otter help](https://help.otter.ai/hc/en-us/articles/360047872833-Otter-ai-features), [otter.ai](https://otter.ai/)).
  - Fireflies: **live notes and action items while speaking**, **real-time soundbites**, "Instant Takeaways… 5 mins before your call ends" ([real-time](https://fireflies.ai/product/real-time)); "Expandable Summaries: click into any bullet to see exactly what was said" ([notetaker](https://fireflies.ai/notetaker)).
- **Descript and OpusClip**:
  - "Create clips" returns 1–20 clips of 10 s to 5 min, optionally steered by a topic prompt.
  - OpusClip ranks clips by a "Virality Score", with auto-captions and reframing ([comparison](https://aipickly.net/opusclip-vs-descript/), [Descript clips](https://www.descript.com/clips)).
  - **Lesson:** rank clip candidates by *political* salience (dodge, contradicted claim, clash), not virality.
- **Bloomberg Terminal**:
  - **First Word** bullet headlines; Daybreak morning briefing ([news](https://www.bloomberg.com/professional/products/bloomberg-terminal/news/)).
  - Saved searches become alert codes, delivered to an **alert catcher**, a popup, an **audio alert or spoken headline**, a message or the phone ([guide](https://sites.ohio.edu/korte/wp-content/uploads/2024/03/News%20Searches.pdf)).
- **Live news formats**:
  - The NYT "live briefing" puts **the most important updates first, not reverse-chronological**, because readers arrive mid-stream.
  - The Guardian's **self-updating persistent notifications** for live events ([OpenNews](https://source.opennews.org/articles/live-coverage/)).
  - Broadcasters show speaking-time clocks on screen, and organisers have referees control the times ([20minutos](https://www.20minutos.es/nacional/quien-habla-primero-quien-cierra-como-controlan-tiempos-cara-cara-pedro-sanchez-alberto-nunez-feijoo_7063148_0.html)).
- **Not separately researched:** Chorus (ZoomInfo). Gong is used as the reference for that category.

---

## 4. UX patterns worth copying, specified for a designer

Each pattern gives: the component, where it goes, its states, and its source. Patterns 1–12 are priority.

**U1. Live chapter card feed** (source: [Polyfact HoC](https://www.polyfact.com/en/united-kingdom/house-of-commons-plenary-session); [NYT live briefing](https://source.opennews.org/articles/live-coverage/))
- **Where:** the main column of the Timeline tab.
- **Card:** time in GMT; state badge (`LIVE`, pulsing, or `Ended`); chapter title taken from the order paper ("Urgent Question: …"); lead speaker plus "and N others" (avatars); a 1–2 line summary; a collapsed "+N earlier moments".
- **Body:** "In this chapter", a list of moment rows. Each row: one-line title, speaker chip, and small Marx badges for verdict, "dodged" and "commitment".
- **Footer:** `▶ Watch the moment`, `Share`, `Copy citation`.
- **States:** `live` (the newest card is open and grows), `settled` (collapsed after the next chapter starts), `pinned` (the user pins it to the top).
- **Ordering:** the most important first while live, then chronological.

**U2. Speaker filter chips with counts** (source: [Polyfact](https://www.polyfact.com/en/united-kingdom/house-of-commons-plenary-session), [Parvel changelog](https://parvel.com/p/changelog))
- A horizontal chip row above the feed or transcript: "All 30 · Jim Shannon 16 · …", sorted by talk time.
- Tapping a chip filters every tab and **writes `?speaker=` into the URL** so the view can be shared.
- An "Unconfirmed voices" chip is shown last, in a muted style.
- Each chip has a role subtitle on hover ("Shadow Health Secretary").

**U3. Transcript passage block with selection actions** (source: [Polyfact videos](https://www.polyfact.com/en/products/videos))
- **Header:** `21:12–23:20 · Name · [Party badge] · role line · constituency`.
- Clicking any sentence seeks the video.
- **Selecting text** opens a popover: `Copy quote` (with speaker, date and a Hansard-style citation), `Extract clip (Ns)`, `Check this claim`, `Ask about this`.
- **States of each sentence:** provisional (grey italic), final, official (after the Hansard swap, a small "Hansard ✓" mark), corrected (diff on hover).

**U4. Follow-live pill and relevant-remark navigator** (source: [PolicyMogul bundle](https://cdn.policymogul.com/builds/prod/master-eae0baa0a77ae7b3b05c724e93665c42dc1715ea/entries/index-CG6y5LMB.js), [Parallel Parliament](https://www.parallelparliament.co.uk/live/2026-09-08/commons-chamber))
- When the user scrolls away from the live edge, a floating rounded pill appears at the bottom centre: `↓ Live · 3 new`. Tapping it scrolls back and re-enables follow mode.
- A sticky mini-bar shows "4 of 11 relevant remarks", with ▲ and ▼ buttons to step through hits for the active search or alert.
- **States:** following, paused (the user is reading), and new items queued (with a counter).

**U5. "Not the official record" banner with Hansard swap** (source: [Emily live](https://emilypolitics.com/live), [Quorum](https://www.quorum.us/company-news/ai-powered-state-committee-transcripts/))
- A thin banner at the top of the Transcript tab: "Live automatic transcript, not the official record". A `Details` disclosure explains the latency, how speakers are identified, and when the Hansard swap happens.
- After the swap, the banner turns green: "Official Hansard text · 14 differences from live", with a toggle to show the differences.

**U6. Unconfirmed speaker state** (source: [POLITICO/Polyfact](https://www.polyfact.com/en/partnerships/politico), [Emily](https://emilypolitics.com/live), [29N Responde](https://29nresponde.es/es/debate/2026-11-19-academia-tv-cara-a-cara-sanchez-feijoo/), [Polyfact research "†"](https://www.polyfact.com/en/research/political-talking-points-genealogy))
- Never show a guessed name as fact.
- **The speaker slot has three states:**
  - **Confirmed:** name and party. Sources such as the official log and voice agreeing are shown on hover.
  - **Likely:** name, a dotted underline and "likely (72%)", plus the reason ("voice match; not in the speaker log").
  - **Unconfirmed:** "Unconfirmed speaker", with a `Suggest name` action.
- Arguments and verdicts from unconfirmed speakers still render, but they are never attributed in briefings or alerts.

**U7. Verdict card** (source: [Defacto](https://askdefacto.com/), [InTruth](https://intruth-beta.vercel.app/), [El Debate](https://www.eldebate.com/espana/20261120/verificador-cara-cara-feijoo-sanchez-2026_483106.html), [Full Fact AI](https://fullfact.ai/product/))
- **Contents:**
  - the verdict as a pill with a colour **and** an icon and a word (never colour alone);
  - the claim quote with speaker and timecode;
  - a **confidence meter**;
  - one plain-English sentence on why;
  - sources, official ones first, each with a "quote found ✓" tick;
  - "Reviewed by second model: agreed / disagreed";
  - "Previously checked by Full Fact / BBC Verify" with a link, when matched;
  - actions: `Clip with verdict`, `Copy`, `Flag`.
- **States:** `checking…` (skeleton with a "Searching official sources" line), `verdict`, `unverified` (shows why: "no official source with exact figure"), `revised` (strikethrough of the old verdict, with time and reason, logged).

**U8. Answer-quality tri-state with evidence** (source: [29N Responde](https://29nresponde.es/es/))
- On every question → answer pair, a three-state badge: `Answered` / `Partly answered` (with "Not answered: <the part>") / `Not answered` (opens a side-by-side panel: question left, answer right, with the key words highlighted).
- Aggregated per speaker in the scoreboard: "Answered 5 · Partly 1 · Dodged 0".

**U9. Per-speaker debate scoreboard** (source: [electosfera](https://electosfera.es/2026/generales/debates/cara-a-cara-19-noviembre-2026/), [29N Responde](https://29nresponde.es/es/debate/2026-11-19-academia-tv-cara-a-cara-sanchez-feijoo/), [Gong stats](https://help.gong.io/docs/understand-your-team-s-call-stats))
- One row or card per speaker: talk time `mm:ss` and %, turns, longest turn, words per minute, interrupts / interrupted, questions answered, claims checked (with a ✓ ✗ ~ split), commitments, attacks.
- Live, the numbers tick up; a toggle switches between "this chapter" and "whole sitting".
- An optional **interruption matrix** (row: who interrupts; column: whom), cells shaded by count.

**U10. Rhythm or timeline strip** (source: [electosfera](https://electosfera.es/2026/generales/debates/cara-a-cara-19-noviembre-2026/), [Gong call page](https://help.gong.io/docs/about-the-call-page))
- A thin full-width strip under the video.
  - **Lane 1:** a coloured band per speaker turn.
  - **Lane 2:** topic bands.
  - **Lane 3:** markers (verdict dots coloured by verdict, ◇ for dodges, ⚑ for commitments, ✕ for interruptions).
- Hovering shows a tooltip; clicking seeks the video and filters the transcript.

**U11. Natural-language alert builder** (source: [Polyfact alerts](https://www.polyfact.com/en/products/alerts), [Gong AI trackers](https://help.gong.io/docs/about-trackers), [Billflo urgency](https://www.billflo.ai/solutions/alerts), [Radar presets](https://www.radarlegislativo.cl/))
- **Step 1:** one text field, "Tell Marx what to watch for", with examples such as "Any minister conceding a delay on the Health Bill" or "Claims about NHS waiting lists that turn out false".
- **Step 2:** Marx proposes keywords, entities, sources and the **analysis triggers** (said, dodged, contradicted, voted), each editable.
- **Step 3:** urgency is either `Interrupt me` (push, Slack, SMS) or `Digest` (choose a time).
- **Step 4:** recipients.
- Preview: "This would have fired 3 times last week", with examples.
- **States:** draft, live, paused, and noisy ("fired 40× today, narrow it?").

**U12. Alert message anatomy, consolidated per session** (source: [Parvel](https://parvel.com/p/changelog), [Full Fact AI Slack](https://fullfact.ai/product/), [Polyfact](https://www.polyfact.com/en/products/alerts))
- **Subject:** `[Commons · Health Questions] 3 matches · 1 dodged · 1 false claim`.
- **Body:** numbered items, each with `HH:MM · Speaker (Party)`, the quote, the Marx finding, and links `▶ watch from 39:12` and `Open in Marx`.
- One email per sitting per topic, updated while the sitting runs.
- In Slack: buttons for `Star`, `Mute this topic for today` and `Clip`.

**U13. Sourced chat drawer with a scope chip** (source: [Polyfact videos](https://www.polyfact.com/en/products/videos), [Fireflies](https://fireflies.ai/notetaker))
- A right-hand drawer, with the scope chip "Asking about: this sitting ▾" (other options: this chapter, this speaker, all sittings).
- Quick actions: `Summarise so far`, `What did the opposition argue?`, `Which questions were dodged?`, `List claims that failed`.
- Answers carry `[1] [2]` citations with timecodes that seek the video.
- Each bullet expands to the exact passage, as in "expandable summaries".

**U14. Clip composer** (source: [Polyfact](https://www.polyfact.com/en/products/videos), [Civly](https://civly.ai/command-center), [Descript](https://www.descript.com/clips))
- Opened from a text selection or a suggested clip. Fields: in and out handles snapped to words; format `16:9 | 9:16 | 1:1`; subtitles on or off; **Marx end card** (`none | verdict card | dodge card`); a branding toggle.
- **States:** rendering (progress bar), ready (download, copy link), failed (retry).
- A "Suggested clips" shelf ranks dodges, contradicted claims and clashes.

**U15. Week strip and agenda** (source: [Polyfact HoC](https://www.polyfact.com/en/united-kingdom/house-of-commons-plenary-session))
- A row of days, each in one state: `Replay` / `Live now` / `From 11:30`.
- Under today: the order-paper items (questions Q1–Q23, UQs, statements, bills), each with an "alert me when this starts" bell and `Add to calendar`.

**U16. Morning brief and "rise brief"** (source: [Civly](https://civly.ai/command-center), [GovConnex](https://www.govconnex.com/uk), [Gnowit](https://www.gnowit.com/committee-intelligence-tracking-witnesses-motions-and-amendments/))
- **Fixed sections:** `What moved` · `What it means for you` · `Do this first` · `Claims that didn't stand up` · `Dodged questions` · `Commitments made` · `On tape (clips ready)`.
- Each line has a "Why it matters" tag linked to the client's issues, plus a source link.
- Sent automatically when the House rises, and at 07:00.

**U17. Status and freshness page** (source: [Parvel](https://parvel.com/p/changelog), [Emily](https://emilypolitics.com/data-sources), [Polyfact metrics](https://www.polyfact.com/api/public/metrics))
- Per source: a 90-day uptime bar, median latency today, and yesterday's WER against Hansard.
- Speaker-identification accuracy by house; the incident log; the changelog.

**U18. Claims triage view for newsroom mode** (source: [Full Fact AI](https://fullfact.ai/product/))
- A list ranked by check-worthiness × harm, with filters `Not yet reviewed`, claim type and speaker or party, a date stepper and `Confirm / Dismiss` buttons.
- A right rail for "Matches to earlier fact-checks".
- The URL keeps the filter state.

**U19. Copy formats** (source: [Parvel changelog](https://parvel.com/p/changelog))
- `Copy transcript` puts the speaker name before each intervention.
- `Copy this speaker's interventions` includes the times.
- `Copy as citation` gives "HC Deb 24 Nov 2026, Name (Party), 13:14, provisional".

**U20. Persistent live notification** (source: [OpenNews / Guardian lab](https://source.opennews.org/articles/live-coverage/), [Bloomberg alert delivery](https://sites.ohio.edu/korte/wp-content/uploads/2024/03/News%20Searches.pdf))
- One notification per sitting that updates itself: "PMQs · 14 min · 3 claims checked (1 false) · 2 dodges".
- An optional **spoken-headline** mode for war rooms ("False claim: Leader of the Opposition on NHS funding").

**U21. Public "Ask the record" with publish opt-in** (source: [Emily](https://emilypolitics.com/live), [29N Responde](https://29nresponde.es/es/))
- On public sitting pages, a question box that answers only from Marx's verified data and cites its sources.
- A checkbox: "Publish this Q&A as a public page".

**U22. Methodology and neutrality panel** (source: [El Debate](https://www.eldebate.com/espana/20261120/verificador-cara-cara-feijoo-sanchez-2026_483106.html), [papeleta](https://papeleta.es/verificador), [Parvel elections](https://parvel.com/es/elecciones-generales-2026))
- A `How Marx decides` link in every verdict card and briefing footer.
- It covers: the source hierarchy, the verdict definitions, the "same rules for every party" statement, what is not checked (opinions, promises), and the corrections log.

### 4b. Robustness patterns seen in the market

- **Several video sources per sitting, ranked by priority, with failover.** Polyfact keeps `backupVersions` with `priority_rank` and `fallback` ([video JSON](https://www.polyfact.com/videos/780252d8-513c-46da-b79a-a81514100507-vod)) **[I]**.
- **Transcriber health telemetry** stored on each sitting: cursor seconds, heartbeat, audio available, lost-window count and seconds, retries, capture-end reason. Polyfact again, same source. Surface these in a Marx ops view.
- **Realtime with a polling fallback and a watchdog** (Polyfact's Supabase channel, polling grace timer and reset; [chunk](https://www.polyfact.com/_app/immutable/nodes/199.CMEOLVCh.js)). Marx's event hub should degrade the same way.
- **Retry failed audio chunks in place; never treat a dropped connection as the end of the broadcast; stabilise the clock on files with irregular timestamps; publish audio and text even when video frames are missing** ([Parvel changelog](https://parvel.com/p/changelog)).
- **Several ASR models, then a consensus, then correction of proper names against a legislative database** ([Parvel tech](https://parvel.com/p/tech)). Marx already has the Members API: use it for the same name correction.
- **Two tiers: a fast AI pass, then a reviewed final version.** FiscalNote: 1 h, then 24 h ([CQ](https://fiscalnote.com/products/congressional-hearing-transcripts)). Emily and PolicyMogul swap to Hansard.
- **Speaker identification from on-screen captions** (Chequeado OCR of the *zócalo*; [post](https://chequeado.com/hicimos-el-primer-chequeo-en-vivo-del-mundo-con-transcripcion-automatica/)). **Speaker inferred from a second channel** (ClaimBuster used Twitter mentions; [VLDB](https://vldb.org/pvldb/vol10/p1945-li.pdf)).

---

## 5. Features nobody has: gaps across the whole market

The evidence of absence is the full set of public materials reviewed above. Every item below is open as of 24 Nov 2026.

1. **Live claim verification inside parliamentary monitoring.** The parliamentary products (Polyfact, PolicyMogul, PoliMonitor, Emily, Parvel, Gnowit, Billflo, Dods) transcribe and alert but never assess truth. The fact-checkers (Factiverse, Full Fact AI, Defacto) are not built around Parliament. Marx can own **"Commons claims checked against official statistics, live"**.
2. **Evasion detection for PMQs, oral questions, urgent questions and committees, live.** The only answered/dodged rating found is 29N Responde, and it is post-hoc and election-only. Track a **dodge rate per minister and per department** over time.
3. **Alerts on analysis events rather than on words**: "a minister dodged a question on X", "a claim about Y contradicted by ONS", "an MP contradicted their own vote", "a new commitment by the Secretary of State". Gong's AI trackers and Civly's standing asks are the nearest ideas, but neither works on parliamentary analysis.
4. **Consistency check against the speaker's own record**, live. When an MP speaks, show what they said on the same topic before (Hansard and earlier Marx sittings), how they voted (Commons Votes API), and the EDMs they signed. Flag contradictions with both quotes and both clips. Civly does this for campaign videos; nobody does it in Parliament.
5. **A ministerial commitments tracker.** Extract "I will write to the hon. Member", "we will publish by the spring" and "the Department will review" live, then track them to fulfilment (written statements, GOV.UK publications) with an overdue state. 29N Responde counts commitments but does not track them.
6. **Anticipatory alerts from the call list and order paper.** "Your client's MP is down for Topical Q7, likely in about 12 minutes"; "an urgent question on Capita has just been granted". Polyfact lists the questions, but nobody predicts timing or alerts ahead.
7. **Live division forecasting.** When a division is called, predict the outcome from the whip, earlier votes, rebels' speeches and the majority arithmetic (Polyfact has a static majority simulator; Frontbench mentions vote forecasts [U]). Then compare with the result from the Votes API.
8. **Speaker identification by fused signals, with calibrated confidence.** Combine the parliamentlive.tv speaker log, the Speaker's "I call…" phrase, the published call list, **OCR of the on-screen name caption**, voice embeddings enrolled from the archive, and seat or camera position. Everyone uses one or two of these signals. Polyfact still emits "Intervenant N" for witnesses, and Emily shows "Speaker names not announced".
9. **Matching repeat claims inside Parliament against UK fact-checks** (Full Fact, BBC Verify, ClaimReview through the Google API), with a **"this claim was already corrected on <date>"** badge in the live view. Full Fact matches against its own checks; no parliamentary tool shows it.
10. **Lines-to-take radar.** Detect a coordinated phrase spreading across one party's MPs within a sitting or a week, the "elements de langage" idea, but live. Polyfact has only a retrospective research study.
11. **Heckles, interruptions and "Order!" interventions in the Commons**, as data. Spanish debate tools count interruptions; no UK chamber tool does.
12. **Procedural explainer for non-specialists, inline.** "Ten Minute Rule motion: this is…", "Lords amendments: if the Commons disagree…", attached to the chapter header, so a SpAd's comms colleague or a journalist knows what is at stake. No product explains procedure live.
13. **A clip with its verdict.** An MP4 whose end frame is the sourced verdict card or dodge card, for social rebuttal within minutes. Polyfact clips and Civly clips have no verification layer.
14. **A public accuracy scoreboard against Hansard**, updated after every sitting: WER, speaker accuracy, latency. Polyfact has one reviewed French sitting. A published daily benchmark would be a market first and a strong trust signal for UK buyers.
15. **Feature parity across the UK and Spain from one engine.** Parvel's Congreso transcripts have no speaker names and come in 5-minute blocks. The Spanish debate tools are election-only. Polyfact's Spanish coverage is unclear. A Spanish Congreso feed with named speakers and live analysis is open territory.

---

### Method and caveats

- **Sources.** Public marketing, help and docs pages, changelogs, public JSON embedded in public pages, public JS bundles (route names, component class names, endpoint paths), public PDFs and papers, LinkedIn posts and third-party reviews. No logins, no trials, and no gated content were accessed. Gated areas are stated as gated.
- **Third-party claims.** GovConnex's comparison pages are written by a competitor and are tagged [U] wherever they are the only source.
- **Vendor numbers.** Latency, accuracy and counts are the vendors' own claims unless a public endpoint shows them (for example, Polyfact's metrics endpoint).
- **Matrix cells.** A cell reads N when the feature was not found in the material reviewed. That is not proof the feature does not exist.
