ASPECT_MAP = {
    "landscape": "1920x1080",
    "portrait": "1080x1920",
    "square": "1080x1080",
    "landscape-4k": "3840x2160",
    "portrait-4k": "2160x3840",
    "square-4k": "2160x2160",
}

LANGUAGE_MAP = {
    "english": "en",
    "en": "en",
    "china": "zh",
    "chinese": "zh",
    "zh": "zh",
    "china_yueyu": "yue",
    "cantonese": "yue",
    "yue": "yue",
    "japan": "ja",
    "japanese": "ja",
    "ja": "ja",
    "korea": "ko",
    "korean": "ko",
    "ko": "ko",
    "spanish": "es",
    "spain": "es",
    "es": "es",
    "arab": "ar",
    "arabic": "ar",
    "ar": "ar",
    "france": "fr",
    "french": "fr",
    "fr": "fr",
    "portugal": "pt",
    "portuguese": "pt",
    "pt": "pt",
    "italy": "it",
    "italian": "it",
    "it": "it",
    "poland": "pl",
    "polish": "pl",
    "pl": "pl",
    "russia": "ru",
    "russian": "ru",
    "ru": "ru",
    "germany": "de",
    "german": "de",
    "de": "de",
    "holland": "nl",
    "dutch": "nl",
    "nl": "nl",
}


def resolve_video_language(modelcat: str | None, model_entry: dict | None = None, default: str = "en") -> tuple[str, bool]:
    """根据 modelcat 或 model_entry['modellang'] 解析视频语种缩写，返回 (lang_code, matched)。"""
    candidates = []
    if isinstance(modelcat, str) and modelcat.strip():
        candidates.append(modelcat.strip().lower())
    if isinstance(model_entry, dict):
        modellang = model_entry.get("modellang")
        if isinstance(modellang, str) and modellang.strip():
            candidates.append(modellang.strip().lower())
    for key in candidates:
        if key in LANGUAGE_MAP:
            return LANGUAGE_MAP[key], True
    return default, False
