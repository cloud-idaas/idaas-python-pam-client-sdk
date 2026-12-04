from dataclasses import dataclass, field
from typing import Optional


@dataclass
class JwtContent:
    jwt_value: str = field(repr=False)
    derived_short_token: Optional[str] = field(default=None, repr=False)
