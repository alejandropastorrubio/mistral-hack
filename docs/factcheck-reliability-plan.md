# Making Marx's fact-checking trustworthy: what to build

A plan to discuss with the team. Every technique has a source; links are at the end. "Today" means what is in `src/despatch/factcheck/` as of 24 Dec 2026.

**The short version.** The pipeline is already careful about *where* evidence comes from: official domains, exact quotes, the sitting date. It is weaker on three things:
- **whether the evidence says what the verdict claims;**
- **numbers;**
- **proof that it works:** we measure speed, but not accuracy against labelled answers.

Fix those three first, and journalists, fact-checkers and platforms have a reason to trust it.

---

## 1. What we already have (don't rebuild)

| Already built | Where | Why it matters |
|---|---|---|
| Only claims marked `checkable` are checked | `analysis/prompt.py`, `worker.process` | Opinions and questions get no verdict |
| Official-source packs and trusted domains for UK, Spain, CN, RU, intl | `factcheck/packs/` | Evidence comes from primary sources |
| **Quote guard**: a cited quote must appear in the fetched page, be long enough, and have no ellipsis; otherwise the verdict drops to `unverified` | `worker.guard_verdict` | No invented quotes |
| Snippet-only or unreachable pages can't back a decisive verdict | `apply_source_policy` | No verdicts from search snippets |
| **As-of cutoff**: evidence must have been public on the sitting date | `asof.py`, `library.py` | No hindsight in replays |
| Corpus first: the customer's own documents (bills, briefings) are searched before the web | `grounding.py` | Cheaper and faster |
| A sceptical second reader for decisive legal negatives; it can only move a verdict towards caution | `second_reader.py` | Fewer wrong "contradicted" verdicts on law |
| Point-in-time statute text (UK, BOE) | `statute/` | Law as it stood that day |
| Speculative search, a source cache, per-session budgets | `worker.py`, `cache.py` | Speed and cost |
| Replay benchmark with latency and second-reader release gates | `benchmark.py` | Speed is measured |

Five statuses: `supported`, `contradicted`, `misleading`, `context`, `unverified`.

---

## 2. Gaps, ranked by risk

1. **A real quote can still back the wrong verdict.** The guard checks that the quote *exists* on the page, not that it *supports or refutes the claim*. The page might be about a different year, region or measure. This is the most likely way to publish a confident mistake.
2. **No labelled accuracy set.** I found no gold-labelled set of claims with correct verdicts, and no precision or recall for decisive verdicts. Without one, we can't tell anyone how often Marx is right.
3. **Numbers are checked by the language model.** "Waiting lists up 40% since 2019" needs the right series, base year, unit, nominal or real, and per-capita or total. Research shows numerical claims are much harder than others.
4. **No memory of past checks.** `prechecked.py` matches only exact claim text. Politicians repeat the same lines, so every repeat is searched again from scratch.
5. **Compound claims get one verdict.** "We cut taxes **and** built 40 hospitals" is two claims with possibly different answers.
6. **No calibrated confidence.** There is no measured threshold that sets when Marx should abstain.
7. **No bias audit.** Nothing tests whether the same claim gets the same verdict whichever party says it.
8. **No output in industry formats** (ClaimReview), and no logged human sign-off.

---

## 3. What to build, stage by stage

### A. Choose and clean the claim
- **Check-worthiness score, not a yes/no.** Replace `checkable: bool` with a score and a type: number, vote, law, quote attribution, or prediction (uncheckable). Check the highest scores first when the budget is tight. CLEF CheckThat! is the reference task.
- **Make the claim stand on its own.** Resolve "he", "this bill", "last year" and "since we came in" into names and dates before searching. CheckThat! 2025 runs this as its own task.
- **Split compound claims.** Break each claim into parts and verify each one, then combine: all parts supported → supported; any part contradicted → misleading or contradicted. Splitting gave the biggest accuracy gains on QuanTemp. SAFE and FActScore use the same split, retrieve, verify loop.

### B. Remember what's already been checked (the biggest speed win)
- **Claim-matching memory.** Embed every claim we check, with its verdict and sources. On a new claim, find its nearest neighbours, then require the same people, places and numbers before reusing a verdict. That second check matters: "2019" vs "2010" is a different claim. Full Fact AI works this way and reports alerts on live TV in real time.
- **Existing professional fact-checks.** Query Google's Fact Check Tools API (`claims:search`) for ClaimReview items from fact-checkers. Show a match as context ("Full Fact checked this on …"). Duke's Squash worked this way.
- **Effect:** a repeated line is answered in milliseconds, with no search or model call. Always re-check the as-of date: a 2024 verdict may be out of date now.

### C. Find better evidence, faster
- **Pre-index before the sitting.** Load the order paper, the library documents and the main statistics into a local index the night before. During the debate, local search takes milliseconds; web search stays the fallback.
- **Hybrid retrieval and reranking.** Keyword search (BM25) plus vector search, then a small cross-encoder reranker. AVeriTeC 2025's winning system was "a fairly direct" two-step retrieval pipeline running on premises. Good retrieval beats a clever prompt.
- **Search for both sides.** Generate questions the claim raises ("What was the waiting list in 2019?") and search for support *and* refutation, as AVeriTeC systems do with question-answer evidence. This reduces confirmation bias.
- **Count independent sources.** Two pages quoting the same press release are one source. Record the publisher and the original document, and prefer primary sources.

### D. A numbers module (code, not the model)
- The model only **extracts the parameters**: measure, place, period, unit, and whether the figure is real or nominal.
- **Code fetches the series** from the official statistics API (ONS: `api.beta.ons.gov.uk/v1`, no key needed; in Spain, INE; in the EU, Eurostat) and **does the maths**: percentage change, inflation adjustment, per capita, rounding tolerance.
- The verdict then cites the series ID, the data points and the calculation, which a journalist can check in seconds.
- Test on **QuanTemp** (≈15k real numerical claims from 45 fact-checkers) and its successor **QuanTemp++**, which fixes leakage of later evidence.

### E. Check that the evidence entails the verdict (closes gap 1)
- After the quote guard, run an **entailment check**: does this quote, on its own, support or contradict this claim (or sub-claim)?
  - **MiniCheck** (Flan-T5, 770M parameters) matches GPT-4 on this task at about 400× lower cost, and is fast enough for the live path.
  - Alternatively, use a second, different LLM as a strict judge.
- If the check disagrees with the verdict, **move towards caution**: `context` or `unverified`. That's the same rule the second reader uses; extend it beyond legal claims.
- **Conflicting evidence** (one source supports, another refutes) should show both, not pick one.

### F. Calibrated confidence and abstention
- Give each verdict a confidence score from several signals: entailment score, number of independent sources, agreement between models, retrieval rank.
- Set the threshold **on our labelled set** for a target error rate. Example: "decisive verdicts must be right ≥ 95% of the time." Below the threshold, the claim stays `unverified`. This is selective prediction; recent fact-checking papers set abstention by risk control, not by gut feel.

### G. Fairness and bias
- **Party-swap tests.** Run the same claim with the speaker or party swapped, plus **wording pairs** (neutral vs loaded words). The verdict should not change. PolBiX (EMNLP 2025) found that loaded wording moved LLM verdicts more than political lean did, and that telling the model to "be objective" didn't fix it.
- **Per-party report** on each release: share of decisive verdicts and abstentions by party, plus a manual review of any skew. The goal is equal treatment, not equal outcomes.

---

## 4. Proving it works: evaluation (closes gap 2)

| What | How |
|---|---|
| **Gold set** | 300–500 claims from our own debates (PMQs, Sánchez v Feijóo), labelled by **two journalists or fact-checkers** working separately. Report agreement (Cohen's κ) and resolve disagreements. |
| **Public benchmarks** | AVeriTeC (real claims, evidence must be adequate), QuanTemp (numbers), LLM-AggreFact (is the evidence grounded) |
| **Key metric** | **Precision of decisive verdicts**: a wrong "contradicted" about a named MP is a defamation risk |
| **Also track** | Coverage (share of checkable claims that get a verdict), evidence adequacy, p50/p95 latency, cost per check, abstention rate by party |
| **Release gate** | Add accuracy gates to `benchmark.py` next to the latency gates. No deploy if decisive precision falls below target. |

For scale: the best AVeriTeC 2025 system scored about 0.33, and the best QuanTemp baseline about 58 macro-F1. Fully automatic verdicts are still hard, which is why our abstain-by-default design is right.

---

## 5. Speed: keeping it real time

Ordered by impact:

1. Answer repeats from the **claim-matching memory**.
2. Search the **pre-built local index** before the web.
3. **Speculative search** while the claim is still being written (already built).
4. **Two-tier verdicts**: publish `checking`, then a fast verdict, then revise after the entailment check or second reader. Revisions already exist.
5. Run **sub-claims and queries in parallel**.
6. Use **small models for entailment and reranking**; keep the big model for writing the verdict.
7. **Prompt caching** for shared context.
8. A **hard time budget per claim**, like AVeriTeC 2025's one-minute limit, then fall back to `unverified`.

---

## 6. What media companies and Meta actually need

- **How Meta works.** Meta ended its US third-party fact-checking program in January 2025 and moved to Community Notes. Outside the US, it still works with **90+ certified fact-checkers in 60+ languages**, certified by the IFCN or the EFCSN. In March 2026, Meta's Oversight Board said Community Notes are not a proper substitute for professional fact-checking. **So our route to Meta is through certified fact-checkers and newsrooms, as their tool, not as a fact-checker ourselves.**
- **What those organisations need from a tool:**
  - **ClaimReview output** (schema.org), so checks flow into Google and the platforms;
  - an **audit trail** for every verdict: sources, quotes, model versions, timestamps, who signed off (`test_export_provenance.py` is a start);
  - a **human sign-off step** that is logged;
  - a public **methodology and corrections policy** that matches IFCN principles (nonpartisanship, transparency of sources and methods, corrections).
- **Lesson from Duke's Squash** (the first live automated fact-checker): live pop-ups confused viewers, and "automated fact-checking will always require human assistance." Build for the journalist's screen first, and let the journalist decide what runs.

---

## 7. Suggested order

| Phase | Build | Why first |
|---|---|---|
| **1 (2–3 weeks)** | Gold set + accuracy gates in `benchmark.py`; entailment check after the quote guard | Without measurement, nothing else can be proven |
| **2** | Claim-matching memory + Google Fact Check API; numbers module with ONS/INE; split compound claims | Biggest gains in accuracy and speed |
| **3** | Calibrated thresholds; party-swap bias suite; hybrid retrieval + pre-indexing | Trust at scale |
| **4** | ClaimReview export, a logged sign-off queue, a methodology page | What partners need to sign |

## 8. Questions for the team

1. Who labels the gold set, and can we get two journalists for a week?
2. What decisive precision target do we commit to: 90%, 95%?
3. Run the entailment check with a small local model (fast, cheap) or a second LLM (no hosting)?
4. Which statistics sources come first for the UK (ONS, NHS England, HMRC) and for Spain (INE, BOE)?
5. Do we want IFCN-certified fact-checkers as design partners before we sell to newspapers?

---

## Sources

- AVeriTeC 2025 shared task and winning system: [CTU AIC, FEVER 8](https://arxiv.org/html/2508.04390v1) · [HerO 2](https://arxiv.org/html/2507.11004v1) · [AVeriTeC task](https://arxiv.org/html/2410.23850v1)
- Numerical claims: [QuanTemp (SIGIR 2024)](https://arxiv.org/pdf/2403.17169) · [QuanTemp++](https://arxiv.org/pdf/2510.22055)
- Check-worthiness and claim normalisation: [CLEF-2025 CheckThat! Lab](https://research.tudelft.nl/en/publications/the-clef-2025-checkthat-lab-subjectivity-fact-checking-claim-norm/)
- Split and verify: [SAFE, Long-form factuality (DeepMind)](https://arxiv.org/abs/2403.18802)
- Entailment checking: [MiniCheck (EMNLP 2024)](https://arxiv.org/abs/2404.10774)
- Claim matching: [Full Fact AI](https://fullfact.org/ai/about/) · [How AI can help fact checkers](https://fullfact.org/blog/2025/feb/how-ai-can-help-fact-checkers/)
- Existing fact-checks: [Google Fact Check Tools API, claims.search](https://developers.google.com/fact-check/tools/api/reference/rest/v1alpha1/claims/search)
- Statistics: [ONS developer API](https://developer.ons.gov.uk/)
- Abstention: [Calibrated selective fact-checking](https://arxiv.org/pdf/2607.18240) · [Probabilistic certainty and consistency](https://arxiv.org/html/2601.02574v1)
- Bias: [PolBiX (EMNLP Findings 2025)](https://aclanthology.org/2025.findings-emnlp.932/) · [How LLMs fail to support fact-checking](https://arxiv.org/abs/2503.01902v2)
- Meta: [How fact-checking works (Meta)](https://transparency.meta.com/features/how-fact-checking-works/) · [Oversight Board on Community Notes (Nieman Lab)](https://niemanlab.org/2026/03/metas-oversight-board-warns-that-community-notes-arent-a-proper-substitute-for-fact-checking-globally) · [IFCN response (Poynter)](https://www.poynter.org/ifcn/2026/ifcn-director-angie-drobnic-holan-comments-on-meta-and-community-notes-following-the-oversight-boards-recent-advisory/)
- Live fact-checking lessons: [The lessons of Squash (Duke Reporters' Lab)](https://reporterslab.org/2021/06/28/the-lessons-of-squash-our-groundbreaking-automated-fact-checking-platform/)

Several of these figures come from abstracts and search summaries; check the papers before quoting numbers externally.
