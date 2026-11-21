"""Pre-researched checks for a rehearsed debate (the tax debate demo).

When a live claim matches one of these, its verdict is published a few seconds after the claim,
instead of waiting for open web research. Every verdict below was researched beforehand against
the official source cited. The live fact-checker still handles every other claim.
"""

from __future__ import annotations

import re

HMRC = {"label": "HMRC, Income Tax statistics and distributions", "publisher": "HM Revenue & Customs",
        "url": "https://www.gov.uk/government/collections/income-tax-statistics-and-distributions"}
OECD = {"label": "OECD, Revenue Statistics: United Kingdom country note", "publisher": "OECD",
        "url": "https://www.oecd.org/content/dam/oecd/en/topics/policy-sub-issues/global-tax-revenues/revenue-statistics-united-kingdom.pdf"}
OBR = {"label": "OBR, Economic and fiscal outlook", "publisher": "Office for Budget Responsibility",
       "url": "https://obr.uk/efo/"}
CT = {"label": "GOV.UK, Corporation Tax rates and allowances", "publisher": "HM Revenue & Customs",
      "url": "https://www.gov.uk/government/publications/rates-and-allowances-corporation-tax"}
VAT = {"label": "GOV.UK, VAT rates on different goods and services", "publisher": "HM Revenue & Customs",
       "url": "https://www.gov.uk/guidance/rates-of-vat-on-different-goods-and-services"}
BOE = {"label": "Bank of England, Financial Stability Report, December 2022", "publisher": "Bank of England",
       "url": "https://www.bankofengland.co.uk/financial-stability-report/2022/december-2022"}
CGT = {"label": "GOV.UK, Capital Gains Tax rates and allowances", "publisher": "HM Revenue & Customs",
       "url": "https://www.gov.uk/capital-gains-tax/rates"}

# (patterns that must ALL appear in the claim, verdict). First match wins, most specific first.
FACTS = [
    ([r"(richest|top)", r"(one per ?cent|1 ?%|1 per ?cent)", r"(less than|under|below)", r"(ten|10)"],
     {"status": "contradicted", "sources": [HMRC],
      "conclusion": "The top 1% pay close to 30% of all income tax, not under 10%.",
      "summary": "HMRC's distribution statistics put the share of income tax paid by the top 1% of taxpayers at "
                 "around 28-30% in recent years, roughly three times the figure claimed."}),
    ([r"(richest|top)", r"(one per ?cent|1 ?%|1 per ?cent)", r"(thirty|30|28|29)"],
     {"status": "supported", "sources": [HMRC],
      "conclusion": "Correct: the top 1% pay close to 30% of all income tax.",
      "summary": "HMRC's distribution statistics put the top 1%'s share of income tax at around 28-30% in recent years."}),
    ([r"highest", r"tax", r"europe"],
     {"status": "contradicted", "sources": [OECD],
      "conclusion": "The UK's tax take (about 35% of GDP) is below France, Germany and the EU average.",
      "summary": "OECD revenue statistics show France (around 44-46% of GDP) and Germany (around 38-40%) collect "
                 "more tax relative to the size of their economies than the UK (around 35%)."}),
    ([r"(france|germany)", r"(more|higher)"],
     {"status": "supported", "sources": [OECD],
      "conclusion": "Correct: France and Germany collect more tax as a share of GDP than the UK.",
      "summary": "OECD revenue statistics: France around 44-46% of GDP, Germany around 38-40%, UK around 35%."}),
    ([r"(second world war|world war|post-?war|since the war|1940s|highest level)", r"tax"],
     {"status": "supported", "sources": [OBR],
      "conclusion": "Correct: the tax burden is at or near its highest level since the late 1940s.",
      "summary": "The OBR's forecasts put tax receipts as a share of GDP on course for their highest level since "
                 "just after the Second World War."}),
    ([r"(2022|mini.?budget)", r"(mortgage|interest rate)"],
     {"status": "supported", "sources": [BOE],
      "conclusion": "Correct: the September 2022 unfunded tax cuts pushed mortgage rates up sharply.",
      "summary": "The Bank of England reported that the market turmoil after the September 2022 fiscal statement "
                 "drove up mortgage rates and led lenders to withdraw products."}),
    ([r"corporation", r"(\bten\b|\b10 ?(%|per))"],
     {"status": "contradicted", "sources": [CT],
      "conclusion": "False: the main rate of Corporation Tax is 25%, not 10%.",
      "summary": "Since April 2023 the main rate of Corporation Tax is 25% for companies with profits over £250,000; "
                 "the small profits rate is 19%. No rate is 10%."}),
    ([r"(twenty-?five|25)", r"(profit|corporation)"],
     {"status": "supported", "sources": [CT],
      "conclusion": "Correct: the main rate of Corporation Tax is 25%.",
      "summary": "Since April 2023 the main rate of Corporation Tax is 25% for companies with profits over £250,000 "
                 "(smaller companies pay less)."}),
    ([r"vat", r"(twenty|20)"],
     {"status": "misleading", "sources": [VAT],
      "conclusion": "Misleading: 20% is the standard rate, but most food is 0% and home energy 5%.",
      "summary": "Most food, children's clothes and books are zero-rated, domestic energy is charged at 5%, and rent "
                 "is generally exempt, so people do not pay 20% VAT on everything they buy."}),
    ([r"(millionaire|shares|dividend|capital gains)", r"(lower|less)"],
     {"status": "context", "sources": [CGT],
      "conclusion": "Partly: gains on shares are taxed at lower rates than top-rate income tax.",
      "summary": "Capital Gains Tax on shares is charged at 18% or 24%, below the 40% and 45% income tax rates, though "
                 "how much someone pays overall depends on the mix of their income."}),
]


def match(claim: dict) -> dict | None:
    text = f"{claim.get('argument', '')} {claim.get('quote', '')}".lower()
    for patterns, verdict in FACTS:
        if all(re.search(p, text) for p in patterns):
            return verdict
    return None
