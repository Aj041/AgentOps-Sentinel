"""Target AI application package for AgentOps Sentinel (Person 2)."""

from target_app.agent import AskResult, TargetAgent
from target_app.app import create_app
from target_app.cache import ExactMatchCache, normalize_question_key
from target_app.corpus import CorpusDocument, SearchHit, SyntheticCorpus
from target_app.defaults import BASELINE_TARGET_CONFIG, CORPUS_VERSION
from target_app.mock_provider import (
    FaultState,
    LLMProvider,
    MockProvider,
    ProviderResponse,
    RateLimitError,
    ToolCall,
    UsageEstimate,
    VirtualClock,
)
from target_app.replay_adapter import (
    ReplayCase,
    ReplayContext,
    ReplayRequest,
    ReplayResult,
    TargetReplayAdapter,
    hash_answer,
    run_case,
)

__all__ = [
    "AskResult",
    "BASELINE_TARGET_CONFIG",
    "CORPUS_VERSION",
    "CorpusDocument",
    "ExactMatchCache",
    "FaultState",
    "LLMProvider",
    "MockProvider",
    "ProviderResponse",
    "RateLimitError",
    "SearchHit",
    "SyntheticCorpus",
    "TargetAgent",
    "ToolCall",
    "UsageEstimate",
    "VirtualClock",
    "create_app",
    "normalize_question_key",
]
