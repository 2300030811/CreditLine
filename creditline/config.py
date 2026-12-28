"""Core constants and enums for CreditLine."""

from enum import Enum

MAX_CLOCK_SKEW_SECONDS = 60
NONCE_TTL_SECONDS = 120
CHALLENGE_TTL_SECONDS = 30
GATEWAY_ID = "gateway"
HUMAN_ROOT_ID = "human"
ADMIN_TOKEN_ENV = "CREDITLINE_ADMIN_TOKEN"
AUTO_SEED_ENV = "CREDITLINE_AUTO_SEED"
DEMO_SEED_CARD_TTL_SECONDS = 7 * 24 * 3600

INITIAL_PLANNER_VOUCH = 30
MAX_LINK_CAPACITY = 30
MAX_TRUST_HOPS = 3
PROBATION_BUDGET_INITIAL = 10
PROBATION_MAX_JOB_SIZE = 2
DEFAULT_JOB_TIMEOUT_SECONDS = 30


class JobState(str, Enum):
    submitted = "submitted"
    working = "working"
    verifying = "verifying"
    completed = "completed"
    failed = "failed"
    rejected = "rejected"


class AgentStatus(str, Enum):
    active = "active"
    paused = "paused"
    revoked = "revoked"
