"""prforge - daily pull-request automation.

Opens real, tested fixes against a dynamic pool of repositories that actually
merge outside contributions. Never pads the daily count: a candidate that
cannot be turned into a passing fix is dropped and recorded as a drop.
"""

__version__ = "0.1.0"
