import unicodedata


_TRANSLATION = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩يك\u200c\u200d", "01234567890123456789یک  ")


def normalize_search_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).translate(_TRANSLATION).casefold()
    return "".join(c for c in normalized if not ("\u064b" <= c <= "\u065f" or c == "\u0640"))
