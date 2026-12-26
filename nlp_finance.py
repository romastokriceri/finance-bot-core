"""Фраза → операція. OmniRouters або Gemini, якщо є ключ; інакше локальний розбір UK/RU/DE."""

from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

import config
import omni_router
from models import ACCOUNTS, CATEGORIES, ParsedOp, problems

log = logging.getLogger(__name__)

_ONES: dict[str, int] = {}
_TEENS: dict[str, int] = {}
_TENS: dict[str, int] = {}
_HUNDREDS: dict[str, int] = {}


def _fill(table: dict[str, int], keys: list[str], value: int) -> None:
    for key in keys:
        table[key] = value


_fill(_ONES, ["один", "одна", "одне", "one"], 1)
_fill(_ONES, ["два", "дві", "две", "two", "zwei"], 2)
_fill(_ONES, ["три", "three", "drei"], 3)
_fill(_ONES, ["чотири", "четыре", "four", "vier"], 4)
_fill(_ONES, ["п'ять", "пять", "five", "fünf", "funf"], 5)
_fill(_ONES, ["шість", "шесть", "six", "sechs"], 6)
_fill(_ONES, ["сім", "семь", "seven", "sieben"], 7)
_fill(_ONES, ["вісім", "восемь", "eight", "acht"], 8)
_fill(_ONES, ["дев'ять", "девять", "nine", "neun"], 9)
_fill(_ONES, ["eins"], 1)

_fill(_TEENS, ["десять", "ten", "zehn"], 10)
_fill(_TEENS, ["одинадцять", "одиннадцать", "eleven", "elf"], 11)
_fill(_TEENS, ["дванадцять", "двенадцать", "twelve", "zwölf", "zwoelf"], 12)
_fill(_TEENS, ["тринадцять", "тринадцать", "thirteen", "dreizehn"], 13)
_fill(_TEENS, ["чотирнадцять", "четырнадцать", "fourteen", "vierzehn"], 14)
_fill(_TEENS, ["п'ятнадцять", "пятнадцать", "fifteen", "fünfzehn", "funfzehn"], 15)
_fill(_TEENS, ["шістнадцять", "шестнадцать", "sixteen", "sechzehn"], 16)
_fill(_TEENS, ["сімнадцять", "семнадцать", "seventeen", "siebzehn"], 17)
_fill(_TEENS, ["вісімнадцять", "восемнадцать", "eighteen", "achtzehn"], 18)
_fill(_TEENS, ["дев'ятнадцять", "девятнадцать", "nineteen", "neunzehn"], 19)

_fill(_TENS, ["двадцять", "двадцать", "twenty", "zwanzig"], 20)
_fill(_TENS, ["тридцять", "тридцать", "thirty", "dreißig", "dreissig"], 30)
_fill(_TENS, ["сорок", "forty", "vierzig"], 40)
_fill(_TENS, ["п'ятдесят", "пятьдесят", "fifty", "fünfzig", "fuenfzig"], 50)
_fill(_TENS, ["шістдесят", "шестьдесят", "sixty", "sechzig"], 60)
_fill(_TENS, ["сімдесят", "семьдесят", "seventy", "siebzig"], 70)
_fill(_TENS, ["вісімдесят", "восемьдесят", "eighty", "achtzig"], 80)
_fill(_TENS, ["дев'яносто", "девяносто", "ninety", "neunzig"], 90)

_fill(_HUNDREDS, ["сто", "hundred", "hundert", "einhundert"], 100)
_fill(_HUNDREDS, ["двісті", "двести", "zweihundert"], 200)
_fill(_HUNDREDS, ["триста", "dreihundert"], 300)
_fill(_HUNDREDS, ["чотириста", "четыреста", "vierhundert"], 400)
_fill(_HUNDREDS, ["п'ятсот", "пятьсот", "fünfhundert", "funfhundert"], 500)
_fill(_HUNDREDS, ["шістсот", "шестьсот", "sechshundert"], 600)
_fill(_HUNDREDS, ["сімсот", "семьсот", "siebenhundert"], 700)
_fill(_HUNDREDS, ["вісімсот", "восемьсот", "achthundert"], 800)
_fill(_HUNDREDS, ["дев'ятсот", "девятьсот", "neunhundert"], 900)

_DE_ONE = {
    "ein": 1,
    "zwei": 2,
    "drei": 3,
    "vier": 4,
    "fünf": 5,
    "funf": 5,
    "sechs": 6,
    "sieben": 7,
    "acht": 8,
    "neun": 9,
}
_DE_TEN = {
    "zwanzig": 20,
    "dreißig": 30,
    "dreissig": 30,
    "vierzig": 40,
    "fünfzig": 50,
    "fuenfzig": 50,
    "sechzig": 60,
    "siebzig": 70,
    "achtzig": 80,
    "neunzig": 90,
}
_DE_UND = re.compile(
    r"\b(" + "|".join(_DE_ONE) + r")und(" + "|".join(_DE_TEN) + r")\b",
    re.IGNORECASE,
)

# Легко дописати свої машини: ліва частина — як чути в голосі.
CAR_ALIASES = {
    "touareg": "Touareg",
    "tuareg": "Touareg",
    "туарег": "Touareg",
    "туарєг": "Touareg",
    "tiguan": "Tiguan",
    "тігуан": "Tiguan",
    "тигуан": "Tiguan",
    "passat": "Passat",
    "пассат": "Passat",
    "caddy": "Caddy",
    "кадді": "Caddy",
    "кадди": "Caddy",
    "transporter": "Transporter",
    "транспортер": "Transporter",
    "sprinter": "Sprinter",
    "спринтер": "Sprinter",
}

_CATEGORY_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("fuel", ("топлив", "палив", "бензин", "дизел", "дизель", "заправ", "getankt", "tanken", "tankstelle", "tank", "sprit", "benzin", "diesel", "fuel")),
    ("salary", ("зарплат", "gehalt", "зп")),
    ("ads", ("реклам", "anzeige", "kleinanzeig", "boost")),
    ("parts", ("запчаст", "шин", "диск", "reifen")),
    ("tools", ("інструмент", "инструмент", "werkzeug")),
    ("rent", ("оренд", "аренд", "miete")),
    ("logistics", ("логіст", "логист", "доставк", "versand")),
    ("groceries", ("продукт", "сільпо", "атб", "lidl", "aldi", "rewe", "grocery")),
    ("food", ("обід", "обед", "кафе", "ресторан", "їжа", "еда", "кава", "кофе", "coffee", "essen")),
    ("transport", ("транспорт", "квиток", "билет", "uber", "таксі", "такси", "bahn")),
    ("home", ("дім", "квартир", "комунал", "strom", "оренда квартир")),
    ("health", ("аптек", "лікар", "врач", "arzt", "здоров")),
    ("shopping", ("покупк", "одяг", "одежд")),
    ("leisure", ("дозвіл", "кіно", "кино", "freizeit")),
    ("telecom", ("зв'язок", "связь", "телефон", "інтернет", "интернет", "vodafone", "telekom")),
]

_TRANSFER_WORD = re.compile(
    r"(переказ|перевод|перекину|перераху|überweis|ueberweis|transfer)",
    re.IGNORECASE,
)
_INCOME_WORD = re.compile(
    r"(дохід|доход|приход|зарплат|заработ|зараб|зароб|gehalt|einnahme|отримав|отриман|получил|пришл|поступ|пополн|поповн|вируч|выруч|income)",
    re.IGNORECASE,
)
_EXPENSE_WORD = re.compile(
    r"(витрат|расход|потрат|покуп|купил|купила|оплатил|оплати|списан|платеж|ausgabe|expense)",
    re.IGNORECASE,
)
_OPENING_WORD = re.compile(
    r"(opening|начальн|стартов|початков|остаток на старт|стартовий залишок)",
    re.IGNORECASE,
)
_PERSONAL = re.compile(r"(особист|личн|personal|privat)", re.IGNORECASE)
# Do not use the broad Russian root "работ": it is also inside "заработал".
_WORK = re.compile(r"(робоч|рабоч|work|arbeit|фірм|фирм|бізнес|бизнес|firma)", re.IGNORECASE)
_CASH = re.compile(
    r"(готів|налич|налом|налкою|\bнал\b|касс|каса|bargeld|\bcash\b|\bbar\b|\bкеш\b)",
    re.IGNORECASE,
)
_BANK = re.compile(
    r"(безгот|безнал|карт|картою|карткою|карту|картці|\bбанк|\bсч[её]т|\bрахунок|\bkonto\b|karte)",
    re.IGNORECASE,
)
_SPLIT = re.compile(
    r"(?:^|[\s,])(?:з|із|с|from|von)\s+(.+?)\s+(?:на|to|auf)\s+(.+)$",
    re.IGNORECASE,
)
_CURRENCY_EUR = re.compile(r"(€|євро|евро|euro|\beur\b)", re.IGNORECASE)
_CURRENCY_USD = re.compile(r"(долар|\$|\busd\b)", re.IGNORECASE)
_CURRENCY_GBP = re.compile(r"(фунт|£|\bgbp\b)", re.IGNORECASE)
_DATE = re.compile(r"\b(\d{1,2})[.](\d{1,2})[.](\d{4})\b")
_YESTERDAY = re.compile(r"(позавчора|позавчера|vorgestern)", re.IGNORECASE)
_YDAY = re.compile(r"(вчора|вчера|gestern|yesterday)", re.IGNORECASE)
_TODAY = re.compile(r"(сьогодні|сегодня|heute|today)", re.IGNORECASE)
_THOUSANDS = re.compile(r"\b\d{1,3}(?:[ \u00a0]\d{3})+(?:,\d{1,2})?\b|\b\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?\b")
_SIMPLE = re.compile(r"\b\d+(?:[.,]\d{1,2})?\b")
_TOKEN = re.compile(r"[0-9a-zA-Zа-яіїєґёА-ЯІЇЄҐЁ']+", re.IGNORECASE)

_ACCOUNT_ALIASES = {
    "personal_cash": "personal_cash",
    "personal_bank": "personal_bank",
    "work_cash": "work_cash",
    "work_bank": "work_bank",
    "особисті_готівка": "personal_cash",
    "особиста_готівка": "personal_cash",
    "особисті_картка": "personal_bank",
    "особиста_картка": "personal_bank",
    "робочі_готівка": "work_cash",
    "робоча_готівка": "work_cash",
    "робочі_картка": "work_bank",
    "робоча_картка": "work_bank",
}

_TYPE_ALIASES = {
    "expense": "expense",
    "income": "income",
    "transfer": "transfer",
    "витрата": "expense",
    "расход": "expense",
    "ausgabe": "expense",
    "дохід": "income",
    "доход": "income",
    "einnahme": "income",
    "переказ": "transfer",
    "перевод": "transfer",
    "überweisung": "transfer",
    "opening": "opening",
    "приход": "income",
    "заработал": "income",
    "заработок": "income",
    "начальный остаток": "opening",
    "начальный_остаток": "opening",
    "початковий залишок": "opening",
    "початковий_залишок": "opening",
}

# Стабільний словник однотипних фраз фінбота. Він використовується і в
# підказці LLM, і як контракт для локального fast-path без мережевого виклику.
FINANCE_LEXICON = {
    "expense": ("витрата", "расход", "потратив", "купив", "оплатив", "списали"),
    "income": ("дохід", "доход", "приход", "заработал", "заробив", "отримав", "получил", "поступило"),
    "transfer": ("переказ", "перевод", "перекинув", "перевел", "перевёл", "перекинь", "transfer"),
    "opening": ("початковий залишок", "начальный остаток", "стартовий залишок", "opening"),
    "personal": ("особисті", "особиста", "особистих", "личные", "личных", "личную", "personal", "privat"),
    "work": ("робочі", "робоча", "робочих", "рабочие", "рабочую", "рабочих", "work", "фірмові", "фирменные"),
    "cash": ("готівка", "готівкою", "наличные", "наличными", "налом", "каса", "касу", "касса", "кассу", "cash"),
    "bank": ("картка", "картку", "карткою", "карта", "карту", "карте", "безнал", "безготівка", "bank"),
}


def parse_transcript(text: str, today: date) -> ParsedOp:
    raw = " ".join(text.split())
    local = finalize(parse_heuristic(raw, today))
    if not problems(local):
        log.debug("локальний fast-path без LLM: %s", raw)
        return local
    if omni_router.configured() and config.OMNIROUTERS_TEXT_MODEL:
        try:
            op = parse_with_omnirouters(raw, today)
            op.raw_transcript = raw
            return finalize(_guard_llm_result(op, raw, today))
        except Exception:
            log.exception("OmniRouters не розібрав фразу, переходжу на локальний розбір")
    elif config.GEMINI_API_KEY:
        try:
            op = parse_with_gemini(raw, today)
            op.raw_transcript = raw
            return finalize(_guard_llm_result(op, raw, today))
        except Exception:
            log.exception("Gemini не розібрав фразу, переходжу на локальний розбір")
    return finalize(parse_heuristic(raw, today))


def parse_with_omnirouters(text: str, today: date) -> ParsedOp:
    payload = omni_router.chat_completion(
        config.OMNIROUTERS_TEXT_MODEL,
        [{"role": "user", "content": _gemini_prompt(text, today)}],
    )
    content = payload["choices"][0]["message"]["content"]
    if isinstance(content, list):
        content = " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return parsed_from_llm_json(extract_json(content or ""), text, today)


def parse_with_gemini(text: str, today: date) -> ParsedOp:
    import google.generativeai as genai

    genai.configure(api_key=config.GEMINI_API_KEY)
    model = genai.GenerativeModel(config.GEMINI_MODEL)
    prompt = _gemini_prompt(text, today)
    generation_config = {"temperature": 0.1, "response_mime_type": "application/json"}
    try:
        response = model.generate_content(prompt, generation_config=generation_config)
    except TypeError:
        response = model.generate_content(prompt)
    payload = extract_json(response.text or "")
    return parsed_from_llm_json(payload, text, today)


def _gemini_prompt(text: str, today: date) -> str:
    accounts = ", ".join(ACCOUNTS)
    categories = ", ".join(CATEGORIES)
    lexicon = "; ".join(f"{key}: {', '.join(words)}" for key, words in FINANCE_LEXICON.items())
    return (
        "Розбери фразу особистого фін обліку. Мови: українська, російська, німецька.\n"
        f"Сьогодні: {today.isoformat()}. «вчора» і «сьогодні» рахуй від цієї дати.\n"
        f"Рахунки (id): {accounts}.\n"
        f"Постійний словник термінів: {lexicon}. Якщо слово є в цьому словнику, не вигадуй інше значення.\n"
        f"Категорії (id): {categories}. Якщо неясно — other. Для переказу category = null.\n"
        "type: expense | income | transfer | opening. Приход, заработал, получил = income; начальный остаток = opening.\n"
        "Для expense/income заповни account, from_account і to_account = null.\n"
        "Для transfer заповни from_account і to_account, account = null.\n"
        "currency лише EUR. Якщо валюта інша — все одно поверни її код і amount як число у тій валюті.\n"
        "amount — число в одиницях валюти, без лапок. date — YYYY-MM-DD або null (тоді сьогодні).\n"
        "confidence від 0 до 1. note — коротко або null.\n"
        "Поверни лише один JSON-об'єкт без markdown.\n"
        "{\n"
        '  "type": "expense",\n'
        '  "amount": 0,\n'
        '  "currency": "EUR",\n'
        '  "category": null,\n'
        '  "car": null,\n'
        '  "account": null,\n'
        '  "from_account": null,\n'
        '  "to_account": null,\n'
        '  "note": null,\n'
        '  "date": null,\n'
        '  "confidence": 0.5\n'
        "}\n"
        f"Фраза:\n{text}"
    )


def extract_json(raw: str) -> dict:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("LLM JSON is not an object")
    return data


def parsed_from_llm_json(data: dict, transcript: str, today: date) -> ParsedOp:
    kind = _TYPE_ALIASES.get(str(data.get("type") or "").strip().lower(), str(data.get("type") or "").strip().lower())
    currency = str(data.get("currency") or "EUR").strip().upper()
    category = _blank(data.get("category"))
    if category:
        category = category.lower().replace(" ", "_")
        if category not in CATEGORIES:
            category = "other"
    return ParsedOp(
        type=kind,
        amount_cents=euros_to_cents(decimal_from_llm(data.get("amount"))),
        occurred_on=_parse_iso_date(data.get("date"), today),
        category=category,
        car=_canon_car(_blank(data.get("car")) or "") or _blank(data.get("car")),
        account=canonical_account(data.get("account")),
        from_account=canonical_account(data.get("from_account")),
        to_account=canonical_account(data.get("to_account")),
        note=_blank(data.get("note")),
        confidence=_confidence(data.get("confidence")),
        raw_transcript=transcript,
        currency=currency,
        amount_count=_amount_count(fold(transcript)),
    )


def parse_heuristic(text: str, today: date, *, forced_type: str | None = None) -> ParsedOp:
    raw = " ".join(text.split())
    folded = fold(raw)
    amount = pick_amount(folded)
    occurred = infer_date(folded, today)
    car = find_car(folded)
    category = find_category(folded)
    kind, account, src, dst = find_flow(folded)
    if forced_type:
        kind = forced_type
        account = resolve_account(folded)
        src = dst = None
    if kind in {"expense", "income"} and category is None:
        category = "other"
    if kind == "income" and category == "other" and _INCOME_WORD.search(folded) and re.search(r"зарплат|gehalt", folded):
        category = "salary"
    explicit_ccy = bool(_CURRENCY_EUR.search(folded) or _CURRENCY_USD.search(folded) or _CURRENCY_GBP.search(folded))
    currency = detect_currency(folded)
    score = 0.2
    if amount is not None and amount > 0:
        score += 0.2
    if explicit_ccy and currency == "EUR":
        score += 0.15
    if kind != "unknown":
        score += 0.1
    if category and category != "other":
        score += 0.2
    if kind == "transfer" and src and dst:
        score += 0.25
    elif account:
        score += 0.25
    if car:
        score += 0.05
    return ParsedOp(
        type=kind,
        amount_cents=euros_to_cents(amount or Decimal(0)),
        occurred_on=occurred,
        category=None if kind == "transfer" else category,
        car=car,
        account=None if kind == "transfer" else account,
        from_account=src if kind == "transfer" else None,
        to_account=dst if kind == "transfer" else None,
        note=None,
        confidence=min(score, 0.95),
        raw_transcript=raw,
        currency=currency,
        amount_count=_amount_count(folded),
    )


def parse_opening(text: str, today: date) -> ParsedOp:
    """Parse one explicit starting balance; it is never inferred from a normal phrase."""
    return finalize(parse_heuristic(text, today, forced_type="opening"))


def _guard_llm_result(op: ParsedOp, transcript: str, today: date) -> ParsedOp:
    """Keep an LLM from inventing a default type or overriding clear account words."""
    local = parse_heuristic(transcript, today)
    if local.type in {"expense", "income", "transfer", "opening"}:
        op.type = local.type
    else:
        op.type = "unknown"
    if local.type in {"expense", "income"}:
        op.account = local.account
    if local.type == "transfer":
        op.from_account = local.from_account
        op.to_account = local.to_account
    op.amount_count = local.amount_count
    return op


def finalize(op: ParsedOp) -> ParsedOp:
    if op.category and op.category not in CATEGORIES:
        op.category = "other"
    if op.type == "transfer":
        op.account = None
        op.category = None
    elif op.type == "opening":
        op.from_account = None
        op.to_account = None
        op.category = None
    elif op.type in {"expense", "income"}:
        op.from_account = None
        op.to_account = None
        if not op.category:
            op.category = "other"
    if op.car:
        op.car = op.car.strip()[:80] or None
    if op.note:
        op.note = op.note.strip()[:300] or None
    op.raw_transcript = (op.raw_transcript or "")[:2000]
    op.currency = (op.currency or "EUR").upper()
    if op.confidence < 0:
        op.confidence = 0.0
    if op.confidence > 1:
        op.confidence = 1.0
    return op


def fold(text: str) -> str:
    lowered = text.lower().replace("€", " євро ")
    lowered = lowered.replace("’", "'").replace("`", "'").replace("ʼ", "'")
    return _DE_UND.sub(_expand_de, lowered)


def _expand_de(match: re.Match[str]) -> str:
    one = _DE_ONE[match.group(1).lower()]
    ten = _DE_TEN[match.group(2).lower()]
    return str(one + ten)


def infer_date(text: str, today: date) -> date:
    if _YESTERDAY.search(text):
        return today - timedelta(days=2)
    if _YDAY.search(text):
        return today - timedelta(days=1)
    match = _DATE.search(text)
    if match:
        day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
        try:
            return date(year, month, day)
        except ValueError:
            pass
    return today


def detect_currency(text: str) -> str:
    if _CURRENCY_EUR.search(text):
        return "EUR"
    if _CURRENCY_USD.search(text):
        return "USD"
    if _CURRENCY_GBP.search(text):
        return "GBP"
    return "EUR"


def find_car(text: str) -> str | None:
    for alias, canon in CAR_ALIASES.items():
        if alias in text:
            return canon
    return None


def find_category(text: str) -> str | None:
    for category, words in _CATEGORY_KEYWORDS:
        if any(_has_keyword(text, word) for word in words):
            return category
    return None


def _has_keyword(text: str, word: str) -> bool:
    return re.search(rf"(?<![\w]){re.escape(word)}", text, flags=re.IGNORECASE) is not None


def find_flow(text: str) -> tuple[str, str | None, str | None, str | None]:
    split = _SPLIT.search(text)
    left = resolve_account(split.group(1)) if split else None
    right = resolve_account(split.group(2)) if split else None
    transfer = bool(_TRANSFER_WORD.search(text)) or (left is not None and right is not None)
    if transfer:
        return "transfer", None, left, right
    if _OPENING_WORD.search(text):
        return "opening", resolve_account(text), None, None
    if _INCOME_WORD.search(text) and not _EXPENSE_WORD.search(text):
        return "income", resolve_account(text), None, None
    if _EXPENSE_WORD.search(text):
        return "expense", resolve_account(text), None, None
    return "unknown", resolve_account(text), None, None


def resolve_account(text: str | None) -> str | None:
    if not text:
        return None
    scope = "personal" if _PERSONAL.search(text) else None
    if _WORK.search(text):
        scope = "work"
    kind = "cash" if _CASH.search(text) else None
    if _BANK.search(text):
        kind = "bank"
    if scope and kind:
        return f"{scope}_{kind}"
    return None


def canonical_account(value: object) -> str | None:
    if value is None:
        return None
    key = str(value).strip().lower().replace(" ", "_").replace("-", "_")
    if not key or key == "null":
        return None
    if key in ACCOUNTS:
        return key
    alias = _ACCOUNT_ALIASES.get(key)
    if alias:
        return alias
    return resolve_account(key.replace("_", " "))


def _amount_count(text: str) -> int:
    masked = _DATE.sub(" ", text)
    digit_count = len(_digit_hits(masked))
    if digit_count:
        return digit_count
    return len(_word_amounts(masked))


def pick_amount(text: str) -> Decimal | None:
    masked = _DATE.sub(" ", text)
    hits = _digit_hits(masked)
    if hits:
        chosen = _nearest_currency(masked, hits)
        if chosen is not None:
            return chosen
    if not _CURRENCY_EUR.search(text) and not _CURRENCY_USD.search(text) and not _CURRENCY_GBP.search(text):
        return None
    words = _word_amounts(masked)
    if not words:
        return None
    return words[0][2]


def _digit_hits(text: str) -> list[tuple[int, int, Decimal]]:
    consumed = [False] * len(text)
    hits: list[tuple[int, int, Decimal]] = []
    for match in _THOUSANDS.finditer(text):
        hits.append((match.start(), match.end(), _parse_grouped(match.group())))
        for index in range(match.start(), match.end()):
            consumed[index] = True
    for match in _SIMPLE.finditer(text):
        if any(consumed[index] for index in range(match.start(), match.end())):
            continue
        hits.append((match.start(), match.end(), Decimal(match.group().replace(",", "."))))
    return hits


def _is_year(value: Decimal) -> bool:
    return value == value.to_integral_value() and 2000 <= int(value) <= 2100


def _nearest_currency(text: str, hits: list[tuple[int, int, Decimal]]) -> Decimal | None:
    marks = [match.start() for match in _CURRENCY_EUR.finditer(text)]
    marks += [match.start() for match in _CURRENCY_USD.finditer(text)]
    marks += [match.start() for match in _CURRENCY_GBP.finditer(text)]
    if marks:
        def distance(hit: tuple[int, int, Decimal]) -> int:
            return min(abs(hit[0] - mark) for mark in marks)

        return sorted(hits, key=distance)[0][2]
    non_years = [hit for hit in hits if not _is_year(hit[2])]
    if non_years:
        return non_years[0][2]
    return hits[0][2]


def _word_amounts(text: str) -> list[tuple[int, int, Decimal]]:
    hits: list[tuple[int, int, Decimal]] = []
    tokens = list(_TOKEN.finditer(text.lower()))
    index = 0
    while index < len(tokens):
        consumed = _consume_words(tokens, index)
        if consumed is None:
            index += 1
            continue
        new_index, value = consumed
        start = tokens[index].start()
        end = tokens[new_index - 1].end()
        hits.append((start, end, Decimal(value)))
        index = new_index
    return hits


def _consume_words(tokens: list[re.Match[str]], index: int) -> tuple[int, int] | None:
    token = tokens[index].group().lower()
    if token in _HUNDREDS:
        total = _HUNDREDS[token]
        cursor = index + 1
        if cursor < len(tokens) and tokens[cursor].group().lower() in _TENS:
            total += _TENS[tokens[cursor].group().lower()]
            cursor += 1
            if cursor < len(tokens) and tokens[cursor].group().lower() in _ONES:
                total += _ONES[tokens[cursor].group().lower()]
                cursor += 1
        elif cursor < len(tokens) and tokens[cursor].group().lower() in _TEENS:
            total += _TEENS[tokens[cursor].group().lower()]
            cursor += 1
        elif cursor < len(tokens) and tokens[cursor].group().lower() in _ONES:
            total += _ONES[tokens[cursor].group().lower()]
            cursor += 1
        return cursor, total
    if token in _TENS:
        total = _TENS[token]
        cursor = index + 1
        if cursor < len(tokens) and tokens[cursor].group().lower() in _ONES:
            total += _ONES[tokens[cursor].group().lower()]
            cursor += 1
        return cursor, total
    if token in _TEENS:
        return index + 1, _TEENS[token]
    if token in _ONES:
        if index + 1 < len(tokens) and tokens[index + 1].group().lower() in {"hundred", "hundert"}:
            total = _ONES[token] * 100
            cursor = index + 2
            if cursor < len(tokens) and tokens[cursor].group().lower() in _TENS:
                total += _TENS[tokens[cursor].group().lower()]
                cursor += 1
                if cursor < len(tokens) and tokens[cursor].group().lower() in _ONES:
                    total += _ONES[tokens[cursor].group().lower()]
                    cursor += 1
            elif cursor < len(tokens) and tokens[cursor].group().lower() in _TEENS:
                total += _TEENS[tokens[cursor].group().lower()]
                cursor += 1
            elif cursor < len(tokens) and tokens[cursor].group().lower() in _ONES:
                total += _ONES[tokens[cursor].group().lower()]
                cursor += 1
            return cursor, total
        return index + 1, _ONES[token]
    return None


def _parse_grouped(token: str) -> Decimal:
    token = token.replace(" ", "").replace("\u00a0", "")
    if "," in token:
        whole, frac = token.split(",", 1)
        whole = whole.replace(".", "")
        return Decimal(f"{whole}.{frac}")
    return Decimal(token.replace(".", ""))


def decimal_from_llm(value: object) -> Decimal:
    if value is None or value == "":
        return Decimal(0)
    if isinstance(value, bool):
        return Decimal(0)
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    text = str(value).strip().replace("\u00a0", "").replace(" ", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d{1,2})?", text):
        return _parse_grouped(text)
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return Decimal(text)
    except Exception:
        return Decimal(0)


def euros_to_cents(value: Decimal) -> int:
    if value <= 0:
        return 0
    return int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _parse_iso_date(value: object, today: date) -> date:
    if not value:
        return today
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return today


def _confidence(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.5
    return max(0.0, min(1.0, number))


def _blank(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() == "null":
        return None
    return text


def _canon_car(value: str) -> str | None:
    return find_car(value.lower()) if value else None
