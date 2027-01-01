# 🧠 Tools: Time & Date
# Simple tools for getting current time and date

import datetime
from backend.tools.basic_tools import get_time, get_date


def get_time_tool() -> str:
    """Get current local time."""
    return f"The current time is {get_time()}"


def get_date_tool() -> str:
    """Get today's date."""
    return f"Today's date is {get_date()}"