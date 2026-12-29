from pathlib import Path

import pytest

from privacy_llm_gateway.policy import Policy, load_company_terms
from privacy_llm_gateway.privacy_filter import PrivacyFilter

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def policy() -> Policy:
    return Policy.load(ROOT / "config" / "policy.yaml")


@pytest.fixture(scope="session")
def privacy_filter(policy) -> PrivacyFilter:
    # Session scope: loading the three spaCy models once is enough.
    return PrivacyFilter(policy, load_company_terms(ROOT / "config" / "company_terms.yaml"))
