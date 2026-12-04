from dataclasses import dataclass, field
from typing import Optional


@dataclass
class OAuthAccessTokenContent:
    """OAuth Access Token content."""

    access_token_value: Optional[str] = field(default=None, repr=False)
    token_type: Optional[str] = None  # token_type, usually Bearer
    scope: Optional[str] = None  # authorization scope
