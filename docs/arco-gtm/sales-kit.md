# Arco: sales and pilot kit

Internal. Status as of 9 December 2026. Everything a prospect sees carries the Arco name only.

This kit covers who to contact, how to open with a live brief, what to say, and the pilot terms. The one-page customer sheet on data, ZDR and the EU AI Act is [`arco-trust-security-eu-ai-act.html`](arco-trust-security-eu-ai-act.html). Open it in a browser and print or save it as PDF. It's laid out for one A4 page.

> Generate a local pack from a saved sitting using the command in section 3. Review the excerpts and recipient permissions before sharing.

---

## 0. Pilot and outreach decisions

| # | Topic | Action | Where |
|---|---|---|---|
| 1 | **Quotation review.** The export footer identifies the brief as AI-assisted. | Check briefing quotations against the transcript and cited figures against the source before sharing. | `src/despatch/live/briefing_export.py` |
| 2 | **AI provenance in exported analysis.** Newly generated briefing and dossier files identify Arco as the exporter and disclose AI assistance. | Share the original file when the recipient needs to inspect provenance. Copying, editing or converting it may remove the declaration. Assess effectiveness, interoperability and robustness before making a compliance claim. | Section 6 and the trust sheet |
| 3 | **Data rules for outreach.** Spain's LSSI art. 21 bans promotional email the recipient hasn't asked for or expressly agreed to. This applies to business addresses too. The UK and Belgium have their own rules (PECR, national ePrivacy laws), and the GDPR applies to every named contact. | Template B can't go to Madrid agencies as a cold email. Section 3 sets out the permission-first route. Get a quick legal check on the UK and Brussels lists. | Section 3 |
| 4 | **Pilots must use the pilot blueprint, not the demo one.** The root `render.yaml` is the free demo: no region set (Render defaults to Oregon, US), the disk is cleared on every restart, and the service sleeps when idle. `deploy/pilot/render.pilot.yaml` sets up a standard plan in Frankfurt, a 20 GB persistent disk, a per-client Mistral key and one service per client. Backups (`backup.sh snapshot`) run by hand and stay on the same disk until copied off. | The trust sheet describes the pilot blueprint. Deploying a pilot from the root `render.yaml` would make the sheet wrong. Don't promise daily or off-site backups until they're scheduled. | `deploy/pilot/render.pilot.yaml`, `deploy/pilot/backup.sh` |
| 5 | **Mistral account terms aren't confirmed.** Nothing in the repo shows the training opt-out or ZDR status of the Mistral organisation we use. | Record the account settings for the client before the pilot starts. Check the Admin panel's Privacy setting, then write the answer down. | Mistral Admin › Privacy |

---

## 1. What we can and can't say

Use the pilot configuration and the client’s order form when answering procurement questions.

| Topic | Say this | Never say | Evidence |
|---|---|---|---|
| Citations | "Every quoted source passage in a fact-check must appear word for word in that source's text, or it's dropped. Without a matching citation, a supported, contradicted or misleading verdict becomes unverified." | "Mathematically verified", "zero hallucinations" | `factcheck/worker.py:692` `guard_verdict`, `:266` `_quote_matches` (ignores case and spacing; Chinese script-normalised) |
| Speaker quotes | "Claim quotes are matched back to the transcript and shown in its exact words." "Briefing quotes are checked by a person before they go out." | "Verified character by character against the audio", "no paraphrasing" | `analysis/postprocess.py:84` (fuzzy match ≥0.7, then the transcript's own words); the transcript is machine speech-to-text |
| Reference documents | "Upload the bill or consultation. Arco checks claims against it before searching the web." Limits: PDF with a text layer, TXT, MD or HTML; 15 MB; 25 per sitting. | "Any document", scanned PDFs | `factcheck/grounding.py:39-43`; `DESPATCH_VERIFY_CORPUS_FIRST=1` in `render.yaml` |
| RU/ZH figures | "If a translation's numbers (万/亿/万亿, млн/млрд) don't match the original, Arco retries it with a stronger model. If they still don't match, it shows the original only." | "Blocks every magnitude error" | `translate/service.py:553`, `:745-858`; `translate/schema.py:235` |
| State sources | "In Russian and Chinese contexts, a verdict backed only by state sources is capped at 'Needs context'." | "Uncorroborated state figures are flagged everywhere" | `factcheck/worker.py:668-689`; `cap_uncorroborated_state=True` only in the `ru` and `cn` packs |
| Check volume | "Pilots cap automatic checks at 15 per sitting and 2 searches per claim, and analysts can request more one at a time." | "Unlimited verification" | `render.yaml`; `POST /live/claims/{id}/verify` |
| Isolation and hosting | "Each pilot gets its own instance on Render in Frankfurt (EU), with its own disk, password and Mistral API key. The app has no shared multi-customer mode." | "Single-tenant private cloud", "enterprise-grade isolation", "all processing in the EU" (Mistral calls run under Mistral's terms) | `deploy/pilot/render.pilot.yaml`; one app, one deployment, one shared password (`live/access.py`) |
| Access | "One shared password per instance, over HTTPS." | "SSO", "role-based access", "audit trail" | `live/access.py` (30-day HttpOnly cookie) |
| Training | "Mistral lets API customers opt out of training. We'll confirm our status in writing." | "Never used to train any model" | Mistral Help Center, training opt-out article |
| ZDR | "Not on by default. Mistral grants it case by case for stateless endpoints only. It doesn't cover the Agents and Conversations APIs, which our web-check and review steps use." | "Enterprise ZDR terms" | Mistral docs, "Zero data retention"; `factcheck/worker.py:376, :860, :988` |
| Deletion | "Deleting an imported sitting removes its recording, analysis, speaker photos and archive entry. You delete reference documents separately. The event log and any snapshot keep a copy until the instance is wiped or the snapshot rotates out. At pilot end we wipe the instance, its disk and its backups if you ask." | "Delete everything on demand", "configurable retention" | `live/server.py:2338` (imported sittings only; the hub's event log and `_local/docs` aren't touched); `backup.sh wipe` |
| Video frames | "For recorded video, a few frames go to a Mistral vision model to find the speaker and read name captions. You can switch this off." | Leave it out | `live/server.py:2048`, `live/batch.py:451` (`DESPATCH_VIDEO_VISION` defaults to on) |
| EU AI Act | See section 6. | "Exempt under Art. 50(4)", "Art. 50 compliant" | Reg. 2024/1689 Art. 50; Commission Guidelines C/2026/6005 |
| Certifications | "The pilot terms make no certification claim." | Anything that implies we do | — |

---

## 2. Target accounts (40)

These are prospecting notes, not checked facts. Before contacting anyone, confirm that the firm, its focus and the person's role are current. Some firms have merged or rebranded. Treat the descriptions as hints, not quotes.

### Batch A: public affairs and strategic comms agencies (20 · fast-close wedge, €1.5k–€2.5k/month)
*Buyer titles:* Managing Partner, Head of Public Affairs, Director of Political Intelligence, Head of Monitoring / Insights.

**Madrid** (Congreso, Senado, Comisiones, BOE, ministries)
1. **Harmon**: corporate and public affairs consultancy; tech, energy and finance clients.
2. **Vinces**: public affairs and regulatory advisory for regulated sectors.
3. **Acento Public Affairs**: Spanish/EU public affairs (Madrid and Brussels).
4. **Kreab España**: corporate and public affairs, large-cap clients.
5. **Political Intelligence Spain**: tech and digital public affairs (Madrid, Brussels, London).
6. **Atrevia**: communications and public affairs with LatAm/EU desks.
7. **NITID Corporate Affairs**: public affairs and regulatory advisory.
8. **Roman**: communications and public affairs (Madrid, Barcelona).
9. **Cariotipo MH5**: healthcare and corporate public affairs.
10. **Estudio de Comunicación**: corporate communications and institutional affairs.

**London** (select committees, Commons and Lords, devolved parliaments)

11. **Flint Global**: policy, regulation and competition advisory (London, Brussels).
12. **Hanbury Strategy**: UK/EU public affairs and policy insight.
13. **Blakeney**: public affairs and corporate reputation.
14. **SEC Newgate UK**: public affairs and research, Westminster and devolved.
15. **Cavendish**: public affairs, planning and political monitoring.
16. **Hawthorn Advisors**: corporate communications and public affairs.
17. **H/Advisors Cicero**: financial services and corporate public affairs (London, Brussels).

**Brussels** (EP committees, verbatim reports in the original languages, Commission press briefings)

18. **Rud Pedersen Public Affairs**: pan-European public affairs group.
19. **Must & Partners** / **Alber & Geiger**: Brussels EU lobbying firms (two separate firms).
20. **Penta Group (Brussels)**: stakeholder and policy intelligence.

### Batch B: geopolitical risk, China/Russia and sovereign intelligence (20 · higher value, €3k–€6k/month)
*Buyer titles:* Research Director, Head of Geopolitical Intelligence, China / Russia / Eurasia Practice Lead, Head of OSINT / Monitoring.

**Commercial risk consultancies**
1. **Control Risks** (global)
2. **Dragonfly** (London): geopolitical and security intelligence; could be a buyer or a partner.
3. **S-RM** (global): corporate intelligence and risk.
4. **Eurasia Group** (New York, London)
5. **Oxford Analytica** (Oxford): daily briefs for subscribers.
6. **Sibylline** (London)
7. **Verisk Maplecroft** (UK)
8. **RANE / Stratfor** (US)
9. **Forward Global** (Paris, Brussels, London)
10. **Hakluyt** (London)

**China/Russia and macro research** (best fit for the RU/ZH number check and state-source tagging)

11. **Trivium China**
12. **Rhodium Group**
13. **Sinolytics** (Berlin, Zurich)
14. **Gavekal Research**
15. **MacroPolo / GreenPoint**: check both are still operating before adding.

**Think tanks and B2B policy desks**

16. **MERICS** (Berlin)
17. **Chatham House** (London)
18. **Real Instituto Elcano** (Madrid)
19. **ECFR** (Berlin, Madrid, London, Brussels)
20. **Contexte** (Paris, Brussels)

---

## 3. Live-brief outreach

### Weekly routine (about 25 minutes, plus a 5-minute quote check)

1. **Pick one live event per cluster.**
   - *Madrid:* a Congreso *Comisión* (Economía, Energía/Transición Ecológica, Hacienda) or the Consejo de Ministros press conference.
   - *London:* a Commons select committee (Treasury, Business and Trade, Science/Tech, Energy) or a ministerial statement.
   - *Brussels:* an EP committee debate (ENVI, IMCO, ECON, ITRE) with speakers in several languages.
   - *Geopolitical:* a Chinese or Russian ministry, central bank or MFA press conference.
2. **Use official streams on their own terms.** Import from a public page (`POST /live/catalog/import-url`) or play it live in a tab.
3. **Choose public evidence for the sample.** Use a sitting recorded for outreach and check that prospects can open its source links. The pack generator declines sittings with uploaded reference documents or checks that cite them. To demonstrate corpus-first verification during a pilot, use a separate sitting and attach the agreed bill or consultation through `POST /live/sessions/{id}/docs`.
4. **Run the sitting and generate the briefing** in Arco, live or as a batch after the event.
5. **Check before sending (required):**
   - every briefing quote against the transcript;
   - speaker names (the transcript is machine speech-to-text);
   - each flagged figure against its cited passage.
6. **Generate the local pack.** From the repo root, run `uv run --no-sync python scripts/trojan_brief.py 2026-11-19-sanchez-feijoo --cluster madrid`. For London, use `2019-01-15-meaningful-vote --cluster london`. Use `--prepared-for "Firm name"` for one recipient. Collect the Word and print-ready HTML brief, flash note and email draft under `_local/outreach/`. For an individual export from the running desk:
   - Word: `GET /live/briefing/export?session=<id>&format=docx&prepared_for=<Firm>`
   - Print-ready HTML (save as PDF from the browser): `format=html`
   - Plain text for email or Slack: `format=email`
   - Transcript: `GET /live/transcript/export?session=<id>&format=txt|md|srt` (original, translated or bilingual)
7. **Send within 15–20 minutes of the gavel**, before the official record is out. Only send where the channel rules below allow it.

### Channel rules (check with counsel before the first send)
- **Spain:** LSSI-CE art. 21.1 bans promotional email the recipient hasn't asked for or expressly agreed to. No exception for business addresses. Ask for permission first (a call, an event or a LinkedIn note: "Can I send you a 1-page brief from today's comisión?"). Send Template B only after a yes.
- **UK:** under PECR, cold email to corporate addresses is generally allowed if you identify yourself and offer a clear opt-out. The GDPR still covers named people, so record a legitimate-interest assessment.
- **Brussels and elsewhere:** national ePrivacy rules differ, so check per country.
- **Every email:** say who's sending, give a postal address, and include a one-line opt-out. Keep a suppression list.

### Template A: English (UK and Brussels public affairs)

> **Subject:** `[Committee]`: attributed brief with quotes (ended 15 min ago)
>
> Hi `[First name]`,
>
> `[Committee / Minister]` just finished on `[topic]`. The official record isn't out yet, so I ran it through **Arco** and attached a short client-ready Word brief (`[file].docx`).
>
> Inside:
> - each speaker's position and commitments, with timestamps
> - quotes taken from the transcript and checked by a person before sending
> - key figures checked against `[bill / ONS / EU source]`, with the exact passage cited
>
> No deck, I just thought it might save your team time on today's client note.
>
> If you're following `[next week's committee]`, I can set up a private Arco instance so your team gets this shortly after it ends. Worth 15 minutes on Thursday?
>
> `[Name]` · Arco · `[address]` · Reply "no thanks" and I won't email again.

### Template B: Spanish (Madrid, **only after the person has agreed**)

> **Asunto:** `[Comisión / Comparecencia]`: la nota que te comenté
>
> Hola `[Nombre]`,
>
> Como quedamos, te paso la nota de la comparecencia de `[Ministro / Comisión]` sobre `[tema]`, que acaba de terminar. El *Diario de Sesiones* aún no está publicado; la hemos preparado con **Arco** (`[archivo].docx`).
>
> Incluye:
> - la posición de cada grupo y los compromisos, con minuto
> - citas tomadas de la transcripción y revisadas por una persona antes de enviarla
> - las cifras clave contrastadas con `[Proyecto de Ley / INE / BOE]`, con el pasaje exacto citado
>
> Si la semana que viene seguís `[próxima comisión]`, podemos montaros una instancia privada de Arco para que tengáis la nota poco después de que termine. ¿Hablamos 15 minutos el jueves?
>
> `[Nombre]` · Arco · `[dirección]` · Si prefieres no recibir más correos, respóndeme "baja".

### Template C: geopolitical, China and Russia

> **Subject:** English brief from `[NDRC / MOFCOM / CBR / MFA briefing]`: original quotes and checked figures
>
> Hi `[First name]`,
>
> `[Official / ministry]` just finished their `[Mandarin / Russian]` briefing on `[topic]`. Attached is a short English brief made with **Arco** (`[file].docx`).
>
> Two things built for `[China / Russia]` desks:
> 1. **Number check across scripts:** if a translated figure doesn't match the original's magnitude (万 / 亿 / 万亿, млн / млрд), Arco retries the translation. If it still doesn't match, Arco shows the original only.
> 2. **Source provenance:** quotes stay in the original script, with an English version alongside. A verdict that rests only on state sources is capped at "Needs context".
>
> Would it help to run `[next briefing]` through a private instance for your `[China / Eurasia]` desk?
>
> `[Name]` · Arco · `[address]` · Reply "no thanks" to opt out.

### Follow-up after 3 days (where the channel allows)

> **Subject:** Re: `[original subject]`
>
> Hi `[First name]`, a quick follow-up in case Tuesday's brief got buried. I'm happy to run one hearing or briefing of your choice for free this week. Just reply with a link (YouTube, parliamentlive.tv or an audio file) and, if you like, the bill or PDF you want claims checked against.
>
> `[Name]` · Arco · Reply "no thanks" to opt out.

---

## 4. Objection handling

| Objection | Answer |
|---|---|
| *"We already pay for PolicyMogul / FiscalNote / DeHavilland / LLYC Legislab."* | "Those cover written records and monitoring. Arco covers what's spoken before the written record exists: live committees, press conferences and non-English briefings. It turns them into a Word memo you can edit." |
| *"Can't our analysts paste a YouTube transcript into ChatGPT?"* | "Auto-captions don't say who's speaking. And in a BBC study (Feb 2025), 13% of quotes that AI assistants attributed to BBC articles were changed or weren't in the article at all. Arco drops any source citation that isn't word for word in the source, and matches claim quotes back to the transcript. Your analyst still checks the briefing quotes, and we say so." |
| *"What about hallucinations and the EU AI Act?"* | "Arco drafts and your team publishes. Under Art. 50(4), labelling only applies to text *published* to inform the public. Commission guidance says client advice and internal notes don't count. If you do publish, the label isn't needed when a qualified person reviewed the substance, including fact-checking, and your organisation holds editorial responsibility. Arco embeds its own AI-assistance declaration in briefing and dossier files. The trust sheet explains what recipients can inspect." |
| *"Does our audio or our documents train Mistral or your models?"* | "Arco doesn't train models. Mistral lets API customers opt out of training, and we'll confirm the account setting in writing. ZDR is separate: it's not on by default, and Mistral's ZDR doesn't cover the APIs our web-check step uses. The trust sheet has the details." |
| *"Is our data kept in the EU?"* | "Your instance and its disk are in Render's Frankfurt region. Model calls go to Mistral's API under Mistral's terms, so we don't claim that all processing happens in the EU." |
| *"Do you have SOC 2 or ISO 27001?"* | "Our pilot terms make no certification claim. We can provide the deployment and access details for your security review." |

---

## 5. Customer trust sheet

File: [`arco-trust-security-eu-ai-act.html`](arco-trust-security-eu-ai-act.html). It fits one A4 page and uses the Arco wordmark from `web/brand/arco-logo.svg`.

It covers:
- where each kind of data goes (Render in Frankfurt; Mistral speech-to-text, LLM, vision and web search; reference files stay on the instance and relevant excerpts can go to Mistral);
- retention, the training opt-out, and what ZDR does and doesn't cover;
- which safeguards the code enforces and which need a person;
- EU AI Act Art. 50 timing, Arco's duty as provider (50(2)) and the customer's duty as deployer (50(4)), and how to interpret the export declaration;
- what isn't part of the pilot.

Send it as is for pilots deployed from `deploy/pilot/render.pilot.yaml`. If a pilot differs (another host, ZDR granted, Exa on, vision off), write that in the order form. Edit the sheet only if the standard setup changes.

---

## 6. EU AI Act Article 50: the short version

**Inspect an original file offline.** The unsigned `arco.provenance.v1` record identifies the Arco AI-assisted export workflow. Its scope is the exported file. Statements in the transcript keep their own authorship. Re-export an older brief to obtain the mark.

| File | Where to read the record |
|---|---|
| Word brief | The `arco-provenance` custom document property, stored in `docProps/custom.xml` inside the DOCX |
| HTML brief or dossier | In the document head, the `content` of `meta[name="arco-provenance"]` |
| TXT flash note | JSON after `Arco-Provenance: ` on the final line |
| Markdown dossier | The final HTML comment, starting with `<!-- Arco-Provenance: ` |
| JSON dossier | The top-level `provenance` object |

Source transcript exports and the separate outreach cover email are outside the analytical export workflow. Copies and browser-generated PDFs may lose the mark.

- **Applies from 2 Aug 2026** (Reg. (EU) 2024/1689, Art. 113; Commission Guidelines C/2026/6005 §8.4).
- **50(2), Arco as provider:** outputs of systems that generate synthetic text must be machine-readable and detectable as AI-generated. Exceptions cover standard editing and outputs that don't substantially change the input. The guidelines name **transcriptions and AI translations** as exempt, and **AI-generated summaries** as needing a mark (§4.3). For systems already on the market before 2 Aug 2026, the deadline was **2 Dec 2026** (Reg. (EU) 2026/1744, new Art. 111(4)). It has passed.
- **50(4), the customer as deployer:** AI-generated text **published** to inform the public on matters of public interest must be labelled. It isn't "published" if it's client advice or an internal communication. The guidelines' own example: "AI-manipulated text by a consultant for a client advice" falls outside (§6.2.1). The exception needs both (i) a substantive human review or editorial control, with fact-checking as the minimum, and (ii) an organisation that holds editorial responsibility. Rubber stamps and automated review don't qualify, and AI edits after sign-off cancel the exception (§6.2.3).
- **Never say** "Arco is Art. 50 compliant" or "you're exempt". The exception depends on the customer's process, not on our product.

---

## 7. Pilot terms: 60-day paid design pilot

| Term | Standard design pilot |
|---|---|
| **Length** | 60 days (2 billing months); cancel with 7 days' notice before the end of month 2 |
| **Fee** | **€1,800/month** (Batch A: public affairs, EN+ES) or **€3,000/month** (Batch B: geopolitical, EN+ES+RU+ZH) |
| **Seats** | Unlimited internal readers. Access is one shared password, with no named accounts. |
| **Included volume** | Fair use, tracked by hand (the product doesn't meter monthly): about **50 analysed hours/month**, plus about **250 on-demand source checks/month** on top of the automatic cap (15 per sitting), plus reference-document checks |
| **Deployment** | A dedicated Arco instance on Render (Frankfurt), with a 20 GB persistent disk, its own password and its own Mistral API key (`deploy/pilot/render.pilot.yaml`). Deploys are deliberate, with no auto-deploy on push. Backup snapshots are taken by hand on the same disk (last 7 kept). No scheduled or off-site backups unless agreed. |
| **Deliverables** | Word (.docx), print-ready HTML (save as PDF) and email/Slack text briefings, with "prepared for / prepared by" fields. Transcripts as .txt, .md or .srt (original, translated or bilingual). Reference-document checks. Founder support by email or Slack. |
| **Onboarding** | One 45-minute onboarding call, plus one jurisdiction or glossary pack set up in week 1 |
| **Success criteria (reviewed at day 45)** | Team use at least twice a week, **and** at least 70% less time from the end of a hearing to the first client-ready memo, against the team's own baseline |
| **After the pilot** | Option to move to a 12-month **Agency (€1,800/month)** or **Intelligence (€3,500–€6,000/month)** plan, with pilot fees credited |
| **Data at the end** | The instance, its disk and its backups are wiped on request (`backup.sh wipe`), with written confirmation |

---

## Sources (checked 9 December 2026)

- Regulation (EU) 2024/1689 (AI Act), Art. 50 and Art. 113: <https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=OJ:L_202401689>
- Regulation (EU) 2026/1744 (Digital Omnibus on AI), OJ L 24.7.2026, new Art. 111(4) and amended Art. 50(7): <https://eur-lex.europa.eu/eli/reg/2026/1744/oj/eng>
- Commission Guidelines on Article 50, C/2026/6005 (12.11.2026): <https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=OJ:C_202606005>
- Mistral, "Zero data retention": <https://docs.mistral.ai/admin/monitor-comply/zero-data-retention>
- Mistral Help Center, training opt-out: <https://help.mistral.ai/en/articles/455207-can-i-opt-out-of-my-input-or-output-data-being-used-for-training>
- Mistral Help Center, output marking (off by default on the API): <https://help.mistral.ai/en/articles/935456-can-i-turn-off-output-marking>
- Render Blueprint spec (default `region: oregon`, which applies to the demo `render.yaml`) and free-plan limits: <https://render.com/docs/blueprint-spec>, <https://render.com/docs/free>
- Spain, Ley 34/2002 (LSSI-CE), art. 21: <https://www.boe.es/buscar/act.php?id=BOE-A-2002-13758>
- BBC, "Representation of BBC News content in AI Assistants" (Feb 2025), 8 of 62 quotes altered or missing: <https://www.bbc.co.uk/aboutthebbc/documents/bbc-research-into-ai-assistants.pdf>
