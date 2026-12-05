"""Translation layer: revision/hash-pinned event schema, glossary, and hub subscriber service."""

from .glossary import SessionGlossary, build_glossary
from .schema import (
    CONTENT_TYPES,
    INSIGHT_TEXT_KEYS,
    RevisionTracker,
    apply_translation_companion,
    compute_source_hash,
    content_id,
    has_translatable_content,
    normalize_lang,
    numeric_field_pairs,
    translatable_fields,
    translation_matches,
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
    "translatable_fields",
    "translation_matches",
    "verify_translation_numbers",
]
