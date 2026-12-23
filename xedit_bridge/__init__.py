"""xEdit bridge: drive SSEEdit/xEdit head-less from an agent."""

__version__ = "1.6.0"

from .config import Config, Profile, load  # noqa: F401
from .ops import Ops  # noqa: F401

__all__ = ["Config", "Profile", "load", "Ops"]
