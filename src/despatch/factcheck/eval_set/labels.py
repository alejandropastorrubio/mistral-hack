"""Hand labels for the verdict evaluation set (item 4 of Phase 2). One entry per claim.

Each label was decided by reading the evidence listed with it (fetched on 2026-11-26), not by reading what the
checker said. `uncertain=True` marks labels a second reviewer could reasonably set differently; report accuracy
with and without them. Labels use the checker's own scale (worker.EDITOR_RULES): supported, contradicted,
misleading, context (opinion, prediction, characterisation, or only partly settled by sources).

`ref` is where the claim and its turn come from: ("2019", claim id) for demo_2019/claims.jsonl, or
(hub port, session, claim id, start of the claim's argument) for a hub log (ids repeat after a reset).
"""

WA = "https://assets.publishing.service.gov.uk/government/uploads/system/uploads/attachment_data/file/759019/25_November_Agreement_on_the_withdrawal_of_the_United_Kingdom_of_Great_Britain_and_Northern_Ireland_from_the_European_Union_and_the_European_Atomic_Energy_Community.pdf"
PD = "https://assets.publishing.service.gov.uk/government/uploads/system/uploads/attachment_data/file/759021/25_November_Political_Declaration_setting_out_the_framework_for_the_future_relationship_between_the_European_Union_and_the_United_Kingdom__.pdf"
GFA = "https://assets.publishing.service.gov.uk/media/619500728fa8f5037d67b678/The_Belfast_Agreement_An_Agreement_Reached_at_the_Multi-Party_Talks_on_Northern_Ireland.pdf"
BOBW = "https://assets.publishing.service.gov.uk/media/5a75c1dd40f0b6488c78eb82/54284_EU_Series_No1_Web_Accessible.pdf"
ONS = "https://www.ons.gov.uk/"

LABELS = [
    # ---- 15 January 2019, meaningful vote (demo_2019 set; earlier labels were unreviewed model output)
    dict(ref=("2019", "c_2019_001"), label="context", evidence=[(WA, "Protocol on Ireland/NI, Art. 1(4): the backstop is 'intended to be' temporary, but Art. 20 gives no unilateral exit")],
         note="A concern about what could happen: possible under the text, not a fact either way."),
    dict(ref=("2019", "c_2019_002"), label="supported", uncertain=True, evidence=[("https://hansard.parliament.uk/commons/2019-01-15/debates/2504FA7B-45BE-423D-8971-E451EF0594A9/EuropeanUnion(Withdrawal)Act", "Speaker selected amendment (b) in the name of Sir Edward Leigh, a time limit on the backstop")],
         note="A record of his own amendment; I did not re-read the Order Paper text, hence uncertain."),
    dict(ref=("2019", "c_2019_004"), label="context", note="The Government's stated reason (a legal interpretation); the speaker's own words prove only that it was said."),
    dict(ref=("2019", "c_2019_006"), label="supported", evidence=[("https://www.gov.uk/government/speeches/pm-statement-in-the-house-of-commons-14-january-2018", "PM statement in the House of Commons, 14 January 2019")],
         note="A statement on the deal was made on 14 January 2019."),
    dict(ref=("2019", "c_2019_007"), label="context", note="Characterisation of to whom a commitment is owed."),
    dict(ref=("2019", "c_2019_008"), label="context", note="A promise about future conduct ('will honour'): context at most under the checker's rules."),
    dict(ref=("2019", "c_2019_009"), label="context", evidence=[(GFA, "parity of esteem; birthright to identify as British or Irish")],
         note="Why the Agreement succeeded is interpretation; the principles it cites are in the text."),
    dict(ref=("2019", "c_2019_010"), label="context", note="A claim about what many people think."),
    dict(ref=("2019", "c_2019_011"), label="context", note="A claim about what others think."),
    dict(ref=("2019", "c_2019_012"), label="context", note="A claim about what everyone wants."),
    dict(ref=("2019", "c_2019_014"), label="context", note="An argument for the backstop as insurance; the WA states the aim of avoiding a hard border, not that it guarantees it."),
    dict(ref=("2019", "c_2019_017"), label="context", note="An opinion about what must be maintained."),
    dict(ref=("2019", "c_2019_018"), label="context", note="A negotiating position/prediction about any future model."),
    dict(ref=("2019", "c_2019_019"), label="context", note="A prediction."),
    dict(ref=("2019", "c_2019_020"), label="supported", evidence=[(WA, "Part Four, Art. 126: a transition period ending on 31 December 2020")],
         note="The factual core (an implementation period) is in the text; 'certainty for business' is the speaker's gloss."),
    dict(ref=("2019", "c_2019_021"), label="supported", evidence=[(WA, "Part Two, Citizens' rights (Arts 9-39), e.g. Art. 13 residence rights")]),
    dict(ref=("2019", "c_2019_022"), label="context", uncertain=True, evidence=[(WA, "Protocol Art. 1(3) aim to avoid a hard border; Art. 7 on UK internal market 'unfettered market access' as a UK commitment")],
         note="'Ensures' overstates an aim, and 'unfettered access to EU markets' is not in the text; misleading is arguable."),
    dict(ref=("2019", "c_2019_023"), label="supported", evidence=[(WA, "Protocol Art. 11 and Annex: the single electricity market continues")]),
    dict(ref=("2019", "c_2019_024"), label="misleading", evidence=[(WA, "security co-operation only during the transition (Part Three, Title V)"), (PD, "future security partnership: non-binding Political Declaration")],
         note="The binding WA guarantees co-operation only until end-2020; the rest is in the non-binding declaration."),
    dict(ref=("2019", "c_2019_025"), label="supported", uncertain=True, evidence=[(WA, "Protocol Art. 1(3): 'protect the 1998 Agreement in all its dimensions'")],
         note="The text sets this objective; whether it 'protects' it is partly interpretation."),
    dict(ref=("2019", "c_2019_026"), label="context", note="Opinion."),

    # ---- 22 February 2016, statement on the European Council (hub-8080)
    dict(ref=(8080, "2016-02-22-european-council", "c_0005_4", "Stated the EU referendum will be a single"), label="supported",
         evidence=[("https://www.legislation.gov.uk/ukpga/2015/36/section/1", "European Union Referendum Act 2015 s.1: one referendum on the UK's membership, one question, counted UK-wide (with Gibraltar)")]),
    dict(ref=(8080, "2016-02-22-european-council", "c_0009_2", "Confirmed this Parliament is sovereign"), label="supported",
         evidence=[("https://www.legislation.gov.uk/ukpga/2011/12/section/18", "European Union Act 2011 s.18: EU law has effect only by virtue of an Act of Parliament"), ("https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:12012M050", "Article 50 TEU: any Member State may decide to withdraw")]),
    dict(ref=(8080, "2016-02-22-european-council", "c_0017_3", "Stated no power can be passed"), label="supported",
         evidence=[("https://www.legislation.gov.uk/ukpga/2011/12/part/1", "European Union Act 2011 Part 1: a referendum before any transfer of competence or power")]),
    dict(ref=(8080, "2016-02-22-european-council", "c_0017_2", "Stated the deal carves the UK out"), label="supported", uncertain=True,
         evidence=[(BOBW, "'the references to ever closer union do not apply to the United Kingdom' (to be written into the Treaties at a future revision)")],
         note="Legally binding decision, but the treaty change was promised for later; context is arguable."),
    dict(ref=(8080, "2016-02-22-european-council", "c_0007_3", "Explained that safeguards prevent discrimination"), label="supported",
         evidence=[(BOBW, "'legally-binding principles that will make sure the UK is not penalised, excluded or discriminated against by EU rules because we have chosen to keep the pound'")]),
    dict(ref=(8080, "2016-02-22-european-council", "c_0017_1", "Stated the deal returns some welfare"), label="context", uncertain=True,
         evidence=[(BOBW, "emergency brake on in-work benefits up to 4 years, for 7 years; child benefit indexation; no liability for eurozone bailouts")],
         note="'Returns powers' characterises new limits; free movement itself was unchanged."),
    dict(ref=(8080, "2016-02-22-european-council", "c_0015_3", "Said the referendum fulfils the 2010 Liberal"), label="misleading", uncertain=True,
         evidence=[("https://www.markpack.org.uk/files/2015/01/Liberal-Democrat-manifesto-2010.pdf", "LD 2010 manifesto: an in/out referendum 'the next time a British government signs up for fundamental change in the relationship'")],
         note="The 2010 commitment was conditional on treaty change, which had not happened; said as a jibe."),
    dict(ref=(8080, "2016-02-22-european-council", "c_0008_2", "Argued that UK laws are currently made by a majority vote"), label="misleading", uncertain=True,
         evidence=[("https://www.consilium.europa.eu/en/council-eu/voting-system/qualified-majority/", "qualified majority voting applies to most but not all areas; unanimity for tax, foreign policy, treaty change")],
         note="Overstates: the UK votes in the Council and holds vetoes in key areas; the ECA 1972 gives effect to EU law."),
    dict(ref=(8080, "2016-02-22-european-council", "c_0003_1", "Stated Scotland would be taken out"), label="context", note="A prediction about a future vote."),
    dict(ref=(8080, "2016-02-22-european-council", "c_0015_2", "Said no major allies"), label="context", note="A claim about other governments' wishes."),
    dict(ref=(8080, "2016-02-22-european-council", "c_0016_3", "Stated the UK used EU sanctions to pressure Iran"), label="supported",
         evidence=[("https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:32012D0035", "Council Decision 2012/35/CFSP: EU oil embargo on Iran over its nuclear programme")]),

    # ---- November 2026 sittings (hubs 8080, 8097, 8098, 8113)
    dict(ref=(8097, "2026-11-18-pmqs", "c_01146300_3", "Stated inflation is rising"), label="supported",
         evidence=[(ONS + "economy/inflationandpriceindices/timeseries/d7g7/mm23", "CPI annual rate: Jun 2026 2.6, Aug 3.1, Sep 3.5, Oct 3.6 (released 18 Nov 2026)")]),
    dict(ref=(8113, "2026-11-18-pmqs", "c_0013_2", "Stated unemployment has decreased"), label="supported",
         evidence=[(ONS + "employmentandlabourmarket/peoplenotinwork/unemployment/timeseries/mgsx/lms", "Unemployment rate 4.9% (Apr-Jun 2026) -> 4.6% (Jun-Aug 2026, released 17 Nov)")]),
    dict(ref=(8113, "2026-11-18-pmqs", "c_0013_3", "Stated hundreds of thousands more people are in work"), label="supported",
         evidence=[(ONS + "employmentandlabourmarket/peopleinwork/employmentandemployeetypes/timeseries/mgrz/lms", "In employment 33.572m (Apr-Jun 2024) -> 34.625m (Jun-Aug 2026)")],
         note="Over a million more since the 2024 election; 'hundreds of thousands' understates but is true."),
    dict(ref=(8113, "2026-11-18-pmqs", "c_0013_4", "Stated growth over the last three quarters is up and is the best"), label="contradicted", uncertain=True,
         evidence=[(ONS + "economy/grossdomesticproductgdp/timeseries/ihyq/pn2", "GDP q/q: 2026 Q1 0.6, Q2 0.5, Q3 0.7 (1.8 in total); 2017 Q1-Q3 1.1, 1.0, 0.7 (2.8)")],
         note="On current ONS data three quarters of 2017, inside the ten years, grew faster. Depends on vintage and on what 'ten-year period' means."),
    dict(ref=(8098, "2026-11-18-pmqs", "c_00946500_9", "Cited nearly 200,000 fewer vacancies"), label="supported", uncertain=True,
         evidence=[(ONS + "employmentandlabourmarket/peopleinwork/employmentandemployeetypes/timeseries/ap2y/lms", "Vacancies 867k (Apr-Jun 2024) -> 690k (Jul-Sep 2026): 177k fewer")],
         note="177,000 called 'nearly 200,000'."),
    dict(ref=(8097, "2026-11-19-points-of-order-1151", "c_00036500_1", "Cited UK exports in 2019"), label="supported",
         evidence=[(ONS + "economy/nationalaccounts/balanceofpayments/timeseries/ikbh/ukea", "Exports, current prices: 2019 £722,597m; 2025 £913,207m (+26.4%)")]),
    dict(ref=(8097, "2026-11-18-pmqs", "c_01239636_2", "Stated that three out of four suicides"), label="supported",
         evidence=[("https://www.ons.gov.uk/peoplepopulationandcommunity/birthsdeathsandmarriages/deaths/bulletins/suicidesintheunitedkingdom/2024registrations", "6,190 suicides registered in 2024, about three in four of them men"),
                   ("https://www.gov.uk/government/publications/mens-health-strategy-for-england/mens-health-a-strategic-vision-for-england-accessible-version", "'men accounting for 3 out of 4 people who died by suicide in 2024'")]),
    dict(ref=(8097, "2026-11-18-pmqs", "c_01281036_2", "Stated that suicide is the leading cause"), label="supported",
         evidence=[("https://www.gov.uk/government/publications/mens-health-strategy-for-england/mens-health-a-strategic-vision-for-england-accessible-version", "'suicide remains the leading cause of death of men under 50'")]),
    dict(ref=(8097, "2026-11-18-pmqs", "c_01281036_4", "Announced the launch of the first ever men's health"), label="misleading", uncertain=True,
         evidence=[("https://www.gov.uk/government/news/government-unveils-englands-first-ever-mens-health-strategy", "England's first Men's Health Strategy was published on 18 November 2025")],
         note="Said a year after it was published; the transcript reads 'we're launching' (could be ASR for 'we launched')."),
    dict(ref=(8080, "2026-11-19-oral-questions-cabinet-office-0934", "c_0011_3", "Stated the Capita contract was signed"), label="supported",
         evidence=[("https://www.contractsfinder.service.gov.uk/notice/f91f69a7-6120-4918-8220-2757e7e51ded", "CSPS administration contract awarded to Capita Pension Solutions on 17 November 2023")]),
    dict(ref=(8080, "2026-11-19-oral-questions-cabinet-office-0934", "c_0011_4", "Cited the Procurement Act 2023"), label="supported",
         evidence=[("https://www.legislation.gov.uk/ukpga/2023/54/schedule/7", "Schedule 7 para 12 'Breach of contract and poor performance': a discretionary exclusion ground")]),
    dict(ref=(8097, "2026-11-25-nuclear-test-veterans-check-1242", "c_00082300_1", "Stated Operation Hurricane took place"), label="supported",
         evidence=[("https://www.gov.uk/government/news/nuclear-test-veterans", "Operation Hurricane, Britain's first atomic test, Montebello Islands, 3 October 1952 (local date)")],
         note="Date confirmed by several histories; the gov.uk URL is the veterans page, not re-read."),
    dict(ref=(8097, "2026-11-25-nuclear-test-veterans-check-1242", "c_00009300_5", "Noted the upcoming 75th anniversary"), label="supported",
         note="3 October 1952 + 75 years = October 2027, which is upcoming in November 2026."),
    dict(ref=(8080, "2026-11-18-pmqs", "c_0010_4", "Stated the previous Conservative government slashed youth services"), label="supported", uncertain=True,
         evidence=[("https://www.gov.uk/government/news/education-maintenance-allowance", "EMA closed in England from 2011"), ("https://www.legislation.gov.uk/uksi/2010/3020/contents/made", "tuition fee cap raised from £3,290 to £9,000 from 2012")],
         note="Fees rose about 2.7 times ('trebled' rounds up); these were Coalition decisions."),
    dict(ref=(8097, "2026-11-18-pmqs", "c_00778800_2", "Stated the NEET rate rose due to COVID-19"), label="context", note="A causal claim the series alone cannot settle."),
    dict(ref=(8113, "2026-11-18-pmqs", "c_0011_1", "Described the Youth Guarantee Scheme"), label="context", note="Opinion."),
    dict(ref=(8097, "2026-11-18-pmqs", "c_01183936_7", "Accused the Conservatives of delivering a decade"), label="context", note="Rhetoric."),
    dict(ref=(8097, "2026-11-25-prime-minister-s-question-time-1133-live", "c_01641700_1", "Cited HS2, Crossrail and the garden bridge"), label="supported", uncertain=True,
         evidence=[("https://www.nao.org.uk/reports/completing-crossrail/", "Crossrail opened years late and over budget"), ("https://www.nao.org.uk/reports/the-garden-bridge/", "Garden Bridge cancelled after £43m of public money")],
         note="All three are well documented; the Garden Bridge was cancelled rather than delayed."),
]
