"""Phase 0, Item 3 dataset: 30 Russian and 30 Chinese political debate turns.

Mix of real clip transcripts (State Duma CC BY 3.0, Taiwan Legislative Yuan 2024-09-27,
PRC 14th NPC 4th Session Economic Press Conference 2026-03-06) and targeted edge-case turns
covering: unspaced Chinese (including zero-digit turns), legal terms, negations, corrected
figures, 万/亿/万亿 magnitudes, Russian space-grouped thousands (`1 000 000`) with decimal
commas, and 2 ritual/procedural turns per language.
"""

from __future__ import annotations

RU_BRIEFING = (
    "Государственная Дума Российской Федерации. Пленарное обсуждение законопроекта "
    "«Об общих принципах организации местного самоуправления в единой системе публичной власти», "
    "федерального бюджета на 2025–2027 годы, налоговой реформы (прогрессивная шкала НДФЛ 13–22%), "
    "денежно-кредитной политики Банка России (ключевая ставка 21%) и социальной политики (МРОТ 22 440 руб.). "
    "Участники: Николай Коломейцев (КПРФ), Михаил Матвеев (КПРФ), Георгий Камнев (КПРФ), "
    "Андрей Макаров (Единая Россия), Ярослав Нилов (ЛДПР), Оксана Дмитриева (Партия роста), "
    "Сергей Миронов (Справедливая Россия), Алексей Нечаев (Новые люди)."
)

ZH_BRIEFING = (
    "中文政治与议会辩论测试场景，包含台湾立法院施政总质询（2024年9月27日，立法委员翁晓玲质询行政院长卓荣泰，"
    "涉及中央政府总预算、NCC组织法、原住民禁伐补偿条例与宪法法庭释宪）以及全国两会经济政策讨论"
    "（十四届全国人大四次会议经济主题记者会，国家发改委主任郑栅洁与财政、金融、民生政策辩论，"
    "涉及国内生产总值、赤字率、专项债、延迟退休、养老与新能源汽车产业）。"
)

RU_GLOSSARY = {
    "Государственная Дума": "State Duma",
    "Николай Коломейцев": "Nikolay Kolomeytsev",
    "Михаил Матвеев": "Mikhail Matveev",
    "КПРФ": "CPRF (Communist Party of the Russian Federation)",
    "Единая Россия": "United Russia",
    "Федеральный закон № 131-ФЗ": "Federal Law No. 131-FZ",
    "Самарская губернская дума": "Samara Regional Duma",
    "Банк России": "Bank of Russia",
    "Росстат": "Rosstat",
    "МРОТ": "minimum wage (MROT)",
    "НДФЛ": "personal income tax (NDFL)",
    "единая система публичной власти": "unified system of public authority",
}

ZH_GLOSSARY = {
    "立法院": "Legislative Yuan",
    "行政院": "Executive Yuan",
    "翁晓玲": "Weng Hsiao-ling",
    "卓荣泰": "Cho Jung-tai",
    "郑栅洁": "Zheng Shanjie",
    "国家发改委": "National Development and Reform Commission (NDRC)",
    "NCC组织法": "NCC Organisation Act",
    "原住民禁伐补偿条例": "Indigenous Logging Ban Compensation Act",
    "健保点值": "National Health Insurance (NHI) point value",
    "十五五": "15th Five-Year Plan",
    "专项债": "special-purpose local government bonds",
    "地方政府隐性债务": "hidden local government debt",
}

RU_TURNS: list[dict] = [
    # --- 10 real turns from Wikimedia Commons State Duma clip (CC BY 3.0) ---
    {
        "id": "ru_01", "source": "real_clip", "substantive": True, "tags": ["real", "procedure_substance"],
        "speaker": "Николай Коломейцев", "party": "КПРФ", "t_start": 0.0, "t_end": 19.7,
        "text": "Главнейшим вопросом сегодня, который будет рассматриваться, является вопрос 20, и наша фракция будет настаивать на снятии его с рассмотрения. По нашему мнению, если общую оценку делать, этот закон о местном самоуправлении — всё равно что срубить у дерева корни.",
    },
    {
        "id": "ru_02", "source": "real_clip", "substantive": True, "tags": ["real", "legal"],
        "speaker": "Николай Коломейцев", "party": "КПРФ", "t_start": 21.1, "t_end": 47.5,
        "text": "В 2003 году, принимая 131-й закон, его тоже продавливали ночью и фактически уничтожили четверть сельсоветов. Сейчас, если законопроект оставить так, как он есть, фактически упраздняются низовые звенья местного самоуправления.",
    },
    {
        "id": "ru_03", "source": "real_clip", "substantive": True, "tags": ["real", "ru_numbers"],
        "speaker": "Николай Коломейцев", "party": "КПРФ", "t_start": 49.0, "t_end": 71.1,
        "text": "Для справки скажу: во Франции, которая по территории равна одной четверти Красноярского края, действует 36 750 органов местного самоуправления внизу. В Германии их более 30 000, и в Швейцарии также развито низовое самоуправление.",
    },
    {
        "id": "ru_04", "source": "real_clip", "substantive": True, "tags": ["real", "negation"],
        "speaker": "Николай Коломейцев", "party": "КПРФ", "t_start": 71.1, "t_end": 92.2,
        "text": "У нас же фактически предлагается лишить людей возможности обращаться по злободневным вопросам на месте и заставить их ехать за тридевять земель за любой справкой. Мы считаем, что это недопустимо и относится к законам, дестабилизирующим нашу страну в тяжёлое время обострения международной ситуации.",
    },
    {
        "id": "ru_05", "source": "real_clip", "substantive": True, "tags": ["real"],
        "speaker": "Михаил Матвеев", "party": "КПРФ", "t_start": 93.1, "t_end": 114.8,
        "text": "До работы в Государственной Думе я возглавлял Комитет по местному самоуправлению Самарской губернской думы и был депутатом Самарской городской думы. То, что мы сейчас видим, — это процесс превращения местного самоуправления в местное государственное управление.",
    },
    {
        "id": "ru_06", "source": "real_clip", "substantive": True, "tags": ["real"],
        "speaker": "Михаил Матвеев", "party": "КПРФ", "t_start": 115.6, "t_end": 126.6,
        "text": "Конечно, можно и таким образом управлять территориями, но здесь возникают достаточно серьёзные риски, и один из них — прежде всего увеличение отчуждения между властью и народом.",
    },
    {
        "id": "ru_07", "source": "real_clip", "substantive": True, "tags": ["real", "legal", "negation"],
        "speaker": "Михаил Матвеев", "party": "КПРФ", "t_start": 127.2, "t_end": 154.1,
        "text": "Если мы посмотрим на концепцию законопроекта, который сегодня вносится в первом чтении, мы увидим очевиднейшие противоречия со статьёй 12 Конституции, где говорится, что местное самоуправление не входит в систему государственной власти и в пределах своих полномочий самостоятельно. Чтобы обойти эту конституционную норму, введено новое понятие единой системы публичной власти.",
    },
    {
        "id": "ru_08", "source": "real_clip", "substantive": True, "tags": ["real", "legal"],
        "speaker": "Николай Коломейцев", "party": "КПРФ", "t_start": 155.0, "t_end": 175.0,
        "text": "В повестке сегодняшнего заседания 87 запланированных вопросов, из которых 47 законопроектов, 6 вопросов по статье 118 Регламента и 6 проектов постановлений, но ключевой спор разворачивается именно вокруг реформы местного самоуправления.",
    },
    {
        "id": "ru_09", "source": "real_clip", "substantive": True, "tags": ["real", "negation"],
        "speaker": "Михаил Матвеев", "party": "КПРФ", "t_start": 176.0, "t_end": 198.0,
        "text": "Жёсткая вертикаль, когда решения принимаются далеко от сельских жителей, работает эффективно только в одном случае — в условиях военного времени. Во всех остальных случаях она не способна оперативно решать бытовые вопросы, с которыми люди сталкиваются каждый день.",
    },
    {
        "id": "ru_10", "source": "real_clip", "substantive": True, "tags": ["real", "legal"],
        "speaker": "Георгий Камнев", "party": "КПРФ", "t_start": 200.0, "t_end": 225.0,
        "text": "Переход на одноуровневую систему муниципалитетов означает ликвидацию тысяч сельских и городских поселений по всей стране и передачу их имущества и бюджетных полномочий на уровень муниципальных округов.",
    },
    # --- 18 hand-written Russian debate turns covering required edge cases ---
    {
        "id": "ru_11", "source": "crafted", "substantive": True, "tags": ["ru_numbers", "decimal_comma"],
        "speaker": "Андрей Макаров", "party": "Единая Россия", "t_start": 230.0, "t_end": 255.0,
        "text": "По официальным данным Росстата, инфляция по итогам 2024 года составила 9,52%, тогда как рост ВВП превысил 4,1%. Федеральный бюджет на 2025 год предусматривает доходы в размере 40 296 000 000 000 рублей — свыше 40,29 трлн рублей.",
    },
    {
        "id": "ru_12", "source": "crafted", "substantive": True, "tags": ["corrected_figure", "ru_numbers", "decimal_comma"],
        "speaker": "Оксана Дмитриева", "party": "Партия роста", "t_start": 256.0, "t_end": 280.0,
        "text": "На модернизацию коммунальной инфраструктуры в регионах сначала заложили 120 миллиардов, прошу прощения, 145,5 миллиарда рублей, но реальная потребность превышает 1 200 000 000 000 рублей.",
    },
    {
        "id": "ru_13", "source": "crafted", "substantive": True, "tags": ["corrected_figure", "decimal_comma"],
        "speaker": "Ярослав Нилов", "party": "ЛДПР", "t_start": 281.0, "t_end": 304.0,
        "text": "Ключевая ставка Банка России в октябре поднялась до 20 процентов — точнее, до 21,0% годовых, что сделало коммерческие кредиты для малого бизнеса практически недоступными.",
    },
    {
        "id": "ru_14", "source": "crafted", "substantive": True, "tags": ["corrected_figure", "ru_numbers"],
        "speaker": "Сергей Миронов", "party": "Справедливая Россия", "t_start": 305.0, "t_end": 329.0,
        "text": "Минимальный размер оплаты труда с 1 января 2025 года установлен на уровне 21 500, нет, поправлюсь, 22 440 рублей, но наша фракция настаивает на повышении МРОТ минимум до 35 000 рублей.",
    },
    {
        "id": "ru_15", "source": "crafted", "substantive": True, "tags": ["legal", "ru_numbers"],
        "speaker": "Андрей Макаров", "party": "Единая Россия", "t_start": 330.0, "t_end": 356.0,
        "text": "Поправки в главу 23 Налогового кодекса РФ вводят пятиступенчатую прогрессивную шкалу НДФЛ: ставка 13% сохраняется для доходов до 2 400 000 рублей в год, а максимальная ставка 22% применяется только к доходам свыше 50 000 000 рублей.",
    },
    {
        "id": "ru_16", "source": "crafted", "substantive": True, "tags": ["negation", "legal"],
        "speaker": "Алексей Нечаев", "party": "Новые люди", "t_start": 357.0, "t_end": 382.0,
        "text": "Мы не выступаем против прогрессивного налогообложения как принципа, но мы не можем поддержать одновременное повышение налога на прибыль с 20% до 25% по статье 284 НК РФ без налогового вычета на инвестиции.",
    },
    {
        "id": "ru_17", "source": "crafted", "substantive": True, "tags": ["negation", "ru_numbers"],
        "speaker": "Николай Коломейцев", "party": "КПРФ", "t_start": 383.0, "t_end": 408.0,
        "text": "Ни один дотационный регион не получил полной компенсации выпадающих доходов после отмены льгот, хотя правительство обещало выделить дополнительно 1 000 000 000 рублей на каждый субъект.",
    },
    {
        "id": "ru_18", "source": "crafted", "substantive": True, "tags": ["negation", "decimal_comma"],
        "speaker": "Оксана Дмитриева", "party": "Партия роста", "t_start": 409.0, "t_end": 433.0,
        "text": "Нельзя утверждать, что рост номинальных зарплат на 17,8% автоматически означает рост благосостояния, если цены на базовые продукты питания не снизились, а выросли более чем на 11,4%.",
    },
    {
        "id": "ru_19", "source": "crafted", "substantive": True, "tags": ["ru_numbers", "decimal_comma"],
        "speaker": "Андрей Макаров", "party": "Единая Россия", "t_start": 434.0, "t_end": 458.0,
        "text": "Дефицит федерального бюджета в 2025 году запланирован на уровне 0,5% ВВП, или около 1 173 000 000 000 рублей, при этом расходы на социальную политику превысят 6 490 000 000 000 рублей.",
    },
    {
        "id": "ru_20", "source": "crafted", "substantive": True, "tags": ["legal", "negation"],
        "speaker": "Ярослав Нилов", "party": "ЛДПР", "t_start": 459.0, "t_end": 483.0,
        "text": "Возобновление индексации пенсий работающим пенсионерам по Федеральному закону № 173-ФЗ не отменяет накопленной за восемь лет недоиндексации, и этот пробел необходимо закрыть отдельным законом.",
    },
    {
        "id": "ru_21", "source": "crafted", "substantive": True, "tags": ["ru_numbers", "decimal_comma"],
        "speaker": "Сергей Миронов", "party": "Справедливая Россия", "t_start": 484.0, "t_end": 508.0,
        "text": "После сворачивания массовой льготной ипотеки под 8% рыночные ставки по жилищным кредитам достигли 24,5% и даже 28,2%, из-за чего ежемесячный платёж за стандартную квартиру вырос в 2,3 раза.",
    },
    {
        "id": "ru_22", "source": "crafted", "substantive": True, "tags": ["corrected_figure", "ru_numbers"],
        "speaker": "Алексей Нечаев", "party": "Новые люди", "t_start": 509.0, "t_end": 534.0,
        "text": "По оценке Минтруда, дефицит кадров в экономике к 2030 году составит 1 800 000 человек — извините, по обновлённому прогнозу уже 2 400 000 человек, прежде всего в обрабатывающей промышленности и IT.",
    },
    {
        "id": "ru_23", "source": "crafted", "substantive": True, "tags": ["legal", "ru_numbers"],
        "speaker": "Георгий Камнев", "party": "КПРФ", "t_start": 535.0, "t_end": 560.0,
        "text": "Статья 85 Бюджетного кодекса РФ запрещает перекладывать полномочия на регионы без финансового обеспечения, однако на практике субвенции покрывают менее 62,5% фактических расходов муниципалитетов.",
    },
    {
        "id": "ru_24", "source": "crafted", "substantive": True, "tags": ["ru_numbers", "decimal_comma"],
        "speaker": "Андрей Макаров", "party": "Единая Россия", "t_start": 561.0, "t_end": 584.0,
        "text": "По программе социальной газификации уже подключено более 1 050 000 домовладений, а в ближайшие три года планируется проложить ещё 42,8 тысячи километров распределительных газопроводов.",
    },
    {
        "id": "ru_25", "source": "crafted", "substantive": True, "tags": ["negation", "legal"],
        "speaker": "Михаил Матвеев", "party": "КПРФ", "t_start": 585.0, "t_end": 609.0,
        "text": "Изменения в Кодекс об административных правонарушениях не должны приводить к автоматическим штрафам без судебного разбирательства, иначе нарушается презумпция невиновности по статье 1.5 КоАП РФ.",
    },
    {
        "id": "ru_26", "source": "crafted", "substantive": True, "tags": ["ru_numbers", "decimal_comma"],
        "speaker": "Ярослав Нилов", "party": "ЛДПР", "t_start": 610.0, "t_end": 635.0,
        "text": "В сельских районах не хватает около 26 500 врачей и более 50 000 средних медицинских работников, несмотря на то что на программу «Земский доктор» направили 7,8 миллиарда рублей.",
    },
    {
        "id": "ru_27", "source": "crafted", "substantive": True, "tags": ["corrected_figure", "decimal_comma"],
        "speaker": "Оксана Дмитриева", "party": "Партия роста", "t_start": 636.0, "t_end": 660.0,
        "text": "Средний размер страховой пенсии по старости в этом году составляет 22 900, прошу прощения, 24 059 рублей, что едва покрывает рост тарифов ЖКХ на 9,8%.",
    },
    {
        "id": "ru_28", "source": "crafted", "substantive": True, "tags": ["negation", "ru_numbers"],
        "speaker": "Сергей Миронов", "party": "Справедливая Россия", "t_start": 661.0, "t_end": 685.0,
        "text": "Законопроект не решает проблему закредитованности граждан, поскольку совокупный долг населения перед банками уже превысил 37 000 000 000 000 рублей и продолжает расти.",
    },
    # --- 2 ritual/procedural turns (non-substantive) ---
    {
        "id": "ru_29", "source": "crafted", "substantive": False, "tags": ["ritual"],
        "speaker": "Николай Коломейцев", "party": "КПРФ", "t_start": 686.0, "t_end": 692.0,
        "text": "Спасибо, уважаемый Вячеслав Викторович, добрый день, уважаемые коллеги.",
    },
    {
        "id": "ru_30", "source": "crafted", "substantive": False, "tags": ["ritual"],
        "speaker": "Андрей Макаров", "party": "Единая Россия", "t_start": 693.0, "t_end": 699.0,
        "text": "Уважаемый председательствующий, благодарю за предоставленное слово и поздравляю коллег с началом осенней сессии.",
    },
]

ZH_TURNS: list[dict] = [
    # --- 10 real turns from Taiwan LegYuan (2024-09-27) + PRC NPC Economic Press Conf (2026-03-06) ---
    {
        "id": "zh_01", "source": "real_clip", "substantive": True, "tags": ["real", "unspaced_no_digits", "legal"],
        "speaker": "翁晓玲", "party": "国民党", "t_start": 0.0, "t_end": 32.1,
        "text": "我看您这四个月来的表现，却让我观察到您好像是在走二十年前陈水扁担任总统朝小野大的时代，行政机关带头行使抵抗权、反国会、搞杯葛、进行权力对抗。行政机关依法行政难道不是法治国的基本原则吗？",
    },
    {
        "id": "zh_02", "source": "real_clip", "substantive": True, "tags": ["real", "unspaced_no_digits", "negation"],
        "speaker": "卓荣泰", "party": "民进党", "t_start": 32.6, "t_end": 47.6,
        "text": "朝小野大是现在我们的政治生态，但是我们不会用过去的思维跟做法来跟现在的国会做任何对抗，我们希望得到更好的互相互动，这样才是国家之幸。",
    },
    {
        "id": "zh_03", "source": "real_clip", "substantive": True, "tags": ["real", "unspaced_no_digits"],
        "speaker": "翁晓玲", "party": "国民党", "t_start": 51.5, "t_end": 86.7,
        "text": "如果连全国最高的中央行政机关行政院都能够带头搞对抗，把法律踩在脚底下、视法律于无物的话，台湾还是法治国吗？接下来请教院长，您知道为什么这次立法院要退回中央政府总预算吗？",
    },
    {
        "id": "zh_04", "source": "real_clip", "substantive": True, "tags": ["real", "unspaced_no_digits", "negation"],
        "speaker": "翁晓玲", "party": "国民党", "t_start": 91.0, "t_end": 126.5,
        "text": "本席认为最主要的原因就是行政院上任之后把立法院当空气，把国会所做的决议当成耳边风。立法院所做的修法和决议您完全不理会也不愿意遵守，眼中只有党意没有民意。",
    },
    {
        "id": "zh_05", "source": "real_clip", "substantive": True, "tags": ["real", "legal", "negation"],
        "speaker": "翁晓玲", "party": "国民党", "t_start": 127.3, "t_end": 151.2,
        "text": "卓内阁首先杯葛国会改革法案，让我们失去对行政机关监督的能力；其次又不遵守我们通过的NCC组织法，明定现任委员不可以再留任，却仍然执意让翁柏宗副主委继续代理主委。",
    },
    {
        "id": "zh_06", "source": "real_clip", "substantive": True, "tags": ["real", "unspaced_no_digits", "legal", "negation"],
        "speaker": "翁晓玲", "party": "国民党", "t_start": 152.3, "t_end": 164.9,
        "text": "同时您也不依据新修正过的原住民禁伐补偿条例去编足足够的补偿经费，也不理会立法院调高公粮收购价格和调高健保点值的各项决议。",
    },
    {
        "id": "zh_07", "source": "real_clip", "substantive": True, "tags": ["real", "unspaced_no_digits"],
        "speaker": "郑栅洁", "party": "国家发改委", "t_start": 170.0, "t_end": 215.0,
        "text": "从创新能力来看，我们的创新成果和重大突破全球瞩目，说明我们发展的动能更足，这些创新成果同时也惠及了人民群众的生活。超大市场规模与制度优势让我们有底气应对各方面风险和市场波动。",
    },
    {
        "id": "zh_08", "source": "real_clip", "substantive": True, "tags": ["real", "unspaced_no_digits"],
        "speaker": "郑栅洁", "party": "国家发改委", "t_start": 216.0, "t_end": 255.0,
        "text": "今年是十五五开局之年，开局事关全局。我们要扎实落实中央经济工作会议决策部署和政府工作报告安排，重点在四个方面加力实现预期目标，首先就是加力提升宏观经济调控效能。",
    },
    {
        "id": "zh_09", "source": "real_clip", "substantive": True, "tags": ["real", "unspaced_no_digits"],
        "speaker": "郑栅洁", "party": "国家发改委", "t_start": 256.0, "t_end": 295.0,
        "text": "我们将坚持稳中求进、提质增效，既重力度也重协同。重力度就是继续实施更加积极有为的宏观政策，加大逆周期和跨周期调节力度；重协同就是发挥存量政策和增量政策的集成效应，打好政策组合拳。",
    },
    {
        "id": "zh_10", "source": "real_clip", "substantive": True, "tags": ["real", "wan_yi"],
        "speaker": "郑栅洁", "party": "国家发改委", "t_start": 296.0, "t_end": 315.0,
        "text": "预计今年如果按照正常情况顺利推进，我们经济总量的增量可以超过6万亿元，相当于一个发达经济体全年的国内生产总值总量。",
    },
    # --- 18 hand-written Mandarin debate turns covering all required edge cases ---
    {
        "id": "zh_11", "source": "crafted", "substantive": True, "tags": ["wan_yi"],
        "speaker": "财政部代表", "party": "政府部门", "t_start": 320.0, "t_end": 345.0,
        "text": "2024年中国国内生产总值首次突破134.9万亿元，同比增长5.0%，全国一般公共预算支出达到28.46万亿元，财政对民生和科技创新的保障力度持续增强。",
    },
    {
        "id": "zh_12", "source": "crafted", "substantive": True, "tags": ["wan_yi", "corrected_figure"],
        "speaker": "预算委员会委员", "party": "人大代表", "t_start": 346.0, "t_end": 370.0,
        "text": "今年地方政府新增专项债券额度拟安排3.9万亿元，不对，更正一下，是4.4万亿元，比上年增加5000亿元，重点用于重大基础设施建设和消化拖欠企业账款。",
    },
    {
        "id": "zh_13", "source": "crafted", "substantive": True, "tags": ["wan_yi", "corrected_figure"],
        "speaker": "人社部代表", "party": "政府部门", "t_start": 371.0, "t_end": 395.0,
        "text": "去年全国城镇新增就业达到1180万人，抱歉，准确数字是1256万人，全国居民人均可支配收入达到41314元，扣除价格因素实际增长5.1%。",
    },
    {
        "id": "zh_14", "source": "crafted", "substantive": True, "tags": ["wan_yi", "corrected_figure"],
        "speaker": "质询委员", "party": "在野党", "t_start": 396.0, "t_end": 420.0,
        "text": "政府提出的原住民禁伐补偿预算只编列了每公顷三万元，不对，按照修正案应该是每公顷六万元，总经费缺口大约二十一亿元新台币，行政院却拒绝依法编列。",
    },
    {
        "id": "zh_15", "source": "crafted", "substantive": True, "tags": ["legal", "wan_yi"],
        "speaker": "法制委员会委员", "party": "人大代表", "t_start": 421.0, "t_end": 446.0,
        "text": "依据《中华人民共和国预算法》第三十五条规定，经国务院批准的省自治区直辖市预算中必需的建设投资部分可以通过发行地方政府债券举借债务，但不得突破全国人大批准的10万亿元化债限额。",
    },
    {
        "id": "zh_16", "source": "crafted", "substantive": True, "tags": ["legal", "negation"],
        "speaker": "翁晓玲", "party": "国民党", "t_start": 447.0, "t_end": 472.0,
        "text": "依据《立法院职权行使法》与宪法增修条文，大法官解释并未剥夺立法院审查预算的权力，行政机关绝不能以释宪为由拒绝执行已经三读通过的法律。",
    },
    {
        "id": "zh_17", "source": "crafted", "substantive": True, "tags": ["negation", "unspaced_no_digits"],
        "speaker": "经济学者代表", "party": "无党派", "t_start": 473.0, "t_end": 498.0,
        "text": "我们并不是反对通过积极财政政策扩大内需，而是反对在缺乏透明绩效评估和独立审计监督的情况下继续向低效重复项目盲目举债。",
    },
    {
        "id": "zh_18", "source": "crafted", "substantive": True, "tags": ["negation", "wan_yi"],
        "speaker": "民营企业代表", "party": "政协委员", "t_start": 499.0, "t_end": 524.0,
        "text": "尽管央行去年累计降准释放了超过2万亿元长期流动性，但这项措施既没有明显降低小微企业的实际融资成本，也没有彻底解决部分地区银行抽贷断贷的问题。",
    },
    {
        "id": "zh_19", "source": "crafted", "substantive": True, "tags": ["legal", "wan_yi"],
        "speaker": "人社部代表", "party": "政府部门", "t_start": 525.0, "t_end": 550.0,
        "text": "根据全国人大常委会关于实施渐进式延迟法定退休年龄的决定，从2025年1月1日起用15年时间逐步将男职工法定退休年龄延迟至63周岁，涉及超过3亿城镇在职职工。",
    },
    {
        "id": "zh_20", "source": "crafted", "substantive": True, "tags": ["wan_yi"],
        "speaker": "工信部代表", "party": "政府部门", "t_start": 551.0, "t_end": 575.0,
        "text": "2024年中国新能源汽车年产量首次突破1000万辆，全年达到1288.8万辆，出口超过128万辆，带动上下游产业链产值突破3.5万亿元。",
    },
    {
        "id": "zh_21", "source": "crafted", "substantive": True, "tags": ["negation", "legal", "unspaced_no_digits"],
        "speaker": "卓荣泰", "party": "民进党", "t_start": 576.0, "t_end": 602.0,
        "text": "行政院从来没有把立法院当成空气，也没有拒绝沟通，但根据宪法第七十条规定立法院对于行政院所提预算案不得为增加支出之提议，双方必须在宪政框架下寻找共识。",
    },
    {
        "id": "zh_22", "source": "crafted", "substantive": True, "tags": ["wan_yi", "negation"],
        "speaker": "农业界代表", "party": "人大代表", "t_start": 603.0, "t_end": 628.0,
        "text": "去年全国粮食总产量首次迈上1.4万亿斤新台阶，但主产区农民种粮净利润并没有同步增长，化肥和农机成本上涨抵消了近三成补贴红利。",
    },
    {
        "id": "zh_23", "source": "crafted", "substantive": True, "tags": ["corrected_figure", "wan_yi"],
        "speaker": "财政部代表", "party": "政府部门", "t_start": 629.0, "t_end": 654.0,
        "text": "今年赤字率拟按3.5%安排，口误，请更正为4%左右，赤字规模达到5.66万亿元，比上年增加1.6万亿元，同时发行超长期特别国债1.3万亿元。",
    },
    {
        "id": "zh_24", "source": "crafted", "substantive": True, "tags": ["legal", "unspaced_no_digits"],
        "speaker": "司法委员", "party": "在野党", "t_start": 655.0, "t_end": 680.0,
        "text": "现行宪法诉讼法没有规定大法官评议的最低人数门槛，导致少数大法官就可以推翻国会多数通过的法案，因此我们主张修订宪法诉讼法明确法定出席与同意人数。",
    },
    {
        "id": "zh_25", "source": "crafted", "substantive": True, "tags": ["wan_yi"],
        "speaker": "卫健委代表", "party": "政府部门", "t_start": 681.0, "t_end": 705.0,
        "text": "国家基本医疗保险参保人数稳定在13.3亿人以上，财政补助标准今年再提高30元达到每人每年700元，门诊跨省直接结算惠及超过1.8亿人次。",
    },
    {
        "id": "zh_26", "source": "crafted", "substantive": True, "tags": ["negation", "wan_yi"],
        "speaker": "房地产委员", "party": "政协委员", "t_start": 706.0, "t_end": 730.0,
        "text": "目前没有任何一项公开统计能够证明单纯取消限购就能消化超过7.4亿平方米的商品房待售面积，必须配套收购存量房用作保障性住房的专项资金。",
    },
    {
        "id": "zh_27", "source": "crafted", "substantive": True, "tags": ["legal", "wan_yi"],
        "speaker": "教育委员", "party": "人大代表", "t_start": 731.0, "t_end": 755.0,
        "text": "依据《中华人民共和国义务教育法》，国家财政性教育经费支出占国内生产总值比例必须不低于4%，去年这一支出已超过5.2万亿元，但中西部县域师资缺口依然突出。",
    },
    {
        "id": "zh_28", "source": "crafted", "substantive": True, "tags": ["unspaced_no_digits", "negation"],
        "speaker": "环保委员", "party": "政协委员", "t_start": 756.0, "t_end": 780.0,
        "text": "推动能源绿色转型并不是要立刻淘汰全部煤电机组，而是在保障电网高峰负荷安全的前提下稳步提升风光水核清洁能源的并网消纳能力。",
    },
    # --- 2 ritual/procedural turns (non-substantive) ---
    {
        "id": "zh_29", "source": "crafted", "substantive": False, "tags": ["ritual", "unspaced_no_digits"],
        "speaker": "翁晓玲", "party": "国民党", "t_start": 781.0, "t_end": 787.0,
        "text": "主席、各位委员、各位列席官员，大家早安，非常感谢主席给我这个发言的机会。",
    },
    {
        "id": "zh_30", "source": "crafted", "substantive": False, "tags": ["ritual", "unspaced_no_digits"],
        "speaker": "郑栅洁", "party": "国家发改委", "t_start": 788.0, "t_end": 794.0,
        "text": "谢谢主持人的介绍，也感谢各位记者朋友的关注，下面请下一位代表继续发言。",
    },
]
