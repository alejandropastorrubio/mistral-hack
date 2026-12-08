"""Translation layer: revision/hash-pinned event schema, glossary, and hub subscriber service."""

from .glossary import SessionGlossary, build_glossary
from .schema import (
    CONTENT_TYPES,
    INSIGHT_TEXT_KEYS,
    TRANSLATABLE_TYPES,
    RevisionTracker,
    apply_translation_companion,
    compute_source_hash,
    content_id,
    has_translatable_content,
    normalize_lang,
    numeric_field_pairs,
    stamped_turn,
    translatable_fields,
    translation_matches,
    turn_stamp,
)
from .service import (
    DEFAULT_FALLBACK_MODEL,
    DEFAULT_TRANSLATE_MODEL,
    TranslatorService,
    get_fallback_model,
    get_primary_model,
    verify_translation_numbers,
)

__all__ = [
    "CONTENT_TYPES",
    "DEFAULT_FALLBACK_MODEL",
    "DEFAULT_TRANSLATE_MODEL",
    "INSIGHT_TEXT_KEYS",
    "RevisionTracker",
    "SessionGlossary",
    "TRANSLATABLE_TYPES",
    "TranslatorService",
    "apply_translation_companion",
    "build_glossary",
    "compute_source_hash",
    "content_id",
    "get_fallback_model",
    "get_primary_model",
    "has_translatable_content",
    "normalize_lang",
    "numeric_field_pairs",
    "stamped_turn",
    "translatable_fields",
    "translation_matches",
    "turn_stamp",
    "verify_translation_numbers",
]
