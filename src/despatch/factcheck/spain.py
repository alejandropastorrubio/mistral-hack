"""Primary sources for the Spanish electoral debate. The sitting date limits the evidence."""
import re
from datetime import date

PUBLISHERS = {
    "boe.es": "Boletín Oficial del Estado", "ine.es": "Instituto Nacional de Estadística",
    "cis.es": "Centro de Investigaciones Sociológicas", "congreso.es": "Congreso de los Diputados",
    "senado.es": "Senado", "airef.es": "AIReF", "bde.es": "Banco de España",
    "poderjudicial.es": "Consejo General del Poder Judicial", "gob.es": "Gobierno de España",
    "lamoncloa.gob.es": "La Moncloa", "gencat.cat": "Generalitat de Catalunya",
    "barcelona.cat": "Ajuntament de Barcelona", "europa.eu": "European Union",
}

# Dated primary documents, never precomputed verdicts. Web search covers other claims.
DOCUMENTS = (
    (("presupuesto", "budget"), "2026-11-09", "Fiscalización de la Cuenta General del Estado",
     "https://www.boe.es/diario_boe/txt.php?id=BOE-A-2026-23477"),
    (("vivienda", "housing", "alquiler"), "2023-05-25", "Ley 12/2023 por el derecho a la vivienda",
     "https://www.boe.es/diario_boe/txt.php?id=BOE-A-2023-12203"),
    (("precio", "price", "compraventa"), "2026-09-07", "Índice de Precios de Vivienda, segundo trimestre de 2026",
     "https://www.ine.es/dyngs/Prensa/IPV2T26.htm"),
)


def documents(claim, cutoff):
    text = f"{claim.get('quote', '')} {claim.get('argument', '')}".casefold()
    return [{"label": label, "url": url, "date": published} for terms, published, label, url in DOCUMENTS
            if published <= cutoff and any(term in text for term in terms)]


def publication_date(url, indexed_date):
    # Prefer a dated publication URL to search-engine metadata.
    match = re.search(r"/(20\d{2})/(\d{2})/(\d{2})/", url)
    value = "-".join(match.groups()) if match else str(indexed_date or "")[:10]
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None
