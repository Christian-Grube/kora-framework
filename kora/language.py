"""Languages of answers (1.33): a code a model or the operator wrote, and its name for a prompt."""

LANGUAGES = {"de": "German", "en": "English", "fr": "French", "es": "Spanish", "it": "Italian", "nl": "Dutch",
             "pl": "Polish", "pt": "Portuguese", "tr": "Turkish", "cs": "Czech", "da": "Danish", "sv": "Swedish",
             "no": "Norwegian", "fi": "Finnish", "hu": "Hungarian", "ro": "Romanian", "el": "Greek", "ru": "Russian",
             "uk": "Ukrainian", "ja": "Japanese", "zh": "Chinese", "ko": "Korean", "ar": "Arabic"}


def code(raw) -> str:
    """A language code a model wrote, cleaned: two or three letters, or nothing. It goes into a prompt, so nothing else."""
    if not isinstance(raw, str):
        return ""
    s = raw.strip().lower().replace("_", "-").split("-")[0]
    names = {v.lower(): k for k, v in LANGUAGES.items()} | {"deutsch": "de", "englisch": "en"}
    s = names.get(s, s)
    return s if s in LANGUAGES or (s.isascii() and s.isalpha() and len(s) == 2) else ""


def name(raw) -> str:
    c = code(raw)
    return LANGUAGES.get(c, c) if c else ""
