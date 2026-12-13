"""Fixed fact-check copy shared by the publisher and the translation service."""

_MESSAGES = {
    "checking": {
        "en": "Checking sources.",
        "es": "Comprobando fuentes.",
        "ru": "Проверяем источники.",
        "zh": "正在核查来源。",
    },
    "reading": {
        "en": "Reading sources.",
        "es": "Leyendo las fuentes.",
        "ru": "Изучаем источники.",
        "zh": "正在查阅来源。",
    },
    "quote_unverified": {
        "en": "No source quotation could be verified for the proposed verdict.",
        "es": "No se pudo verificar ninguna cita que respaldara el veredicto propuesto.",
        "ru": "Не удалось подтвердить ни одной цитаты из источников в поддержку предложенного вердикта.",
        "zh": "未能核实任何支持拟议判定的来源引文。",
    },
    "no_verdict_quote": {
        "en": "No verified source quotation backs a verdict yet.",
        "es": "Aún no hay citas verificadas que respalden un veredicto.",
        "ru": "Пока ни одна проверенная цитата из источников не подтверждает вердикт.",
        "zh": "目前没有经核实的来源引文支持作出判定。",
    },
    "no_context": {
        "en": "No verified source passage establishes the context.",
        "es": "Ningún pasaje verificado de las fuentes permite establecer el contexto.",
        "ru": "Ни один проверенный фрагмент источников не устанавливает контекст.",
        "zh": "没有经核实的来源段落可以证实这一背景。",
    },
    "no_evidence_es": {
        "en": "No dated Spanish or EU primary source could be retrieved for this claim.",
        "es": "No se encontró ninguna fuente primaria española o de la UE con fecha para esta afirmación.",
    },
    "no_evidence_ru": {
        "en": "No accessible international or Russian primary source could be retrieved for this claim.",
        "ru": "Не удалось найти доступных международных или российских первоисточников по этому утверждению.",
    },
    "no_evidence_cn": {
        "en": "No accessible international or Chinese primary source could be retrieved for this claim.",
        "zh": "未能找到可访问的国际或中国一手来源来核查这项说法。",
    },
    "no_evidence_intl": {
        "en": "No accessible international, official or independent source could be retrieved for this claim.",
        "es": "No se encontró ninguna fuente internacional, oficial o independiente accesible para esta afirmación.",
        "ru": "Не удалось найти доступных международных, официальных или независимых источников по этому утверждению.",
        "zh": "未能找到可访问的国际、官方或独立来源来核查这项说法。",
    },
    "legal_context": {
        "en": "The legal text found was not settled law on the sitting date (not yet in force, repealed, or affected by "
              "later amendments), so it is shown as context, not as a verdict.",
        "es": "El texto legal encontrado no era derecho vigente y asentado en la fecha de la sesión (aún no en vigor, "
              "derogado o afectado por modificaciones posteriores), por lo que se muestra como contexto y no como veredicto.",
        "ru": "Найденный правовой текст не был действующим правом на дату заседания (ещё не вступил в силу, утратил "
              "силу или затронут более поздними изменениями), поэтому он приводится как контекст, а не как вердикт.",
        "zh": "所找到的法律文本在会议当日并非确定有效的法律（尚未生效、已废止或受到其后修订影响），因此仅作为背景信息展示，而非判定。",
    },
    "legal_context_conclusion": {
        "en": "Legal text shown for context only; no verdict.",
        "es": "Texto legal mostrado solo como contexto; sin veredicto.",
        "ru": "Правовой текст приведён только как контекст; вердикта нет.",
        "zh": "法律文本仅作背景参考；不作判定。",
    },
    "legal_review": {
        "en": "Re-reading the cited provision…",
        "es": "Releyendo la disposición citada…",
        "ru": "Перечитываем процитированную норму…",
        "zh": "正在重新核读所引法律条文……",
    },
    "legal_unconfirmed": {
        "en": "A decisive reading of the cited legal text could not be confirmed, so the provision is shown as "
              "context, not as a verdict.",
        "es": "No se pudo confirmar una lectura concluyente del texto legal citado, por lo que la disposición se "
              "muestra como contexto y no como veredicto.",
        "ru": "Не удалось подтвердить однозначное прочтение процитированного правового текста, поэтому норма "
              "приводится как контекст, а не как вердикт.",
        "zh": "未能确认对所引法律文本的明确解读，因此该条文仅作为背景信息展示，而非判定。",
    },
    "legal_review_context": {
        "en": "A sceptical re-read of the cited legal text did not sustain a firm verdict, so the provision is shown "
              "as context.",
        "es": "Una relectura crítica del texto legal citado no sostuvo un veredicto firme, por lo que la disposición "
              "se muestra como contexto.",
        "ru": "Критическое повторное прочтение процитированного правового текста не подтвердило твёрдый вердикт, "
              "поэтому норма приводится как контекст.",
        "zh": "对所引法律文本的审慎复核未能支持明确判定，因此该条文仅作为背景信息展示。",
    },
    "legal_softened": {
        "en": "A sceptical re-read of the cited legal text supports only a qualified verdict: the provision shows "
              "material context the claim leaves out.",
        "es": "Una relectura crítica del texto legal citado solo respalda un veredicto matizado: la disposición "
              "muestra un contexto relevante que la afirmación omite.",
        "ru": "Критическое повторное прочтение процитированного правового текста подтверждает лишь оговорённый "
              "вердикт: норма содержит существенный контекст, который в утверждении опущен.",
        "zh": "对所引法律文本的审慎复核仅支持有保留的判定：该条文显示了该说法遗漏的重要背景。",
    },
    "legal_review_conclusion": {
        "en": "Cited legal text re-read; no verdict.",
        "es": "Texto legal citado releído; sin veredicto.",
        "ru": "Процитированный правовой текст перечитан; вердикта нет.",
        "zh": "已复核所引法律文本；不作判定。",
    },
    "unavailable": {
        "en": "Fact-check unavailable; no verdict was reached.",
        "es": "Verificación no disponible. No se llegó a un veredicto.",
        "ru": "Проверка недоступна. Вердикт не вынесен.",
        "zh": "事实核查暂不可用，未得出判定。",
    },
    "budget_capped": {
        "en": "Automatic verification budget reached for this sitting; verify on demand.",
        "es": "Se alcanzó el límite de verificación automática para esta sesión; verifícalo bajo demanda.",
        "ru": "Достигнут лимит автоматической проверки для этого заседания; запустите проверку вручную.",
        "zh": "本场会议的自动核查额度已满；请按需手动核查。",
    },
    "on_demand": {
        "en": "Ready to verify on demand against reference documents and official sources.",
        "es": "Listo para verificar bajo demanda frente a documentos de referencia y fuentes oficiales.",
        "ru": "Готово к проверке по запросу по справочным документам и официальным источникам.",
        "zh": "已就绪，可按需对照参考文件与官方来源进行核查。",
    },
}


def check_message(key: str, lang: str = "en") -> str:
    messages = _MESSAGES[key]
    return messages.get(lang, messages["en"])


def is_check_message(text, key: str) -> bool:
    """True when `text` is the fixed `key` message in any language."""
    return isinstance(text, str) and text in _MESSAGES[key].values()


QUICK_UNAVAILABLE = "Quick assessment unavailable."


def transient_failure(check: dict) -> bool:
    """An `unverified` check left by a failed run (network, API), not a verdict: a replay should try again."""
    if check.get("status") != "unverified":
        return False
    summary = check.get("summary")
    return summary == QUICK_UNAVAILABLE or is_check_message(summary, "unavailable")


def fixed_check_translation(text: str, source_lang: str, target_lang: str) -> str | None:
    for messages in _MESSAGES.values():
        if text in (messages.get(source_lang), messages["en"]):
            return messages.get(target_lang)
    return None
