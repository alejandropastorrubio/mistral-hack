"""Block 3: live graph of the debate (Topic -> Subtopic -> MP -> neutral bullets)."""
from .engine import LiveGraph
from .reducer import apply_patch
from .summarizers import FallbackSummarizer, MistralSummarizer

__all__ = ["LiveGraph", "apply_patch", "FallbackSummarizer", "MistralSummarizer"]
