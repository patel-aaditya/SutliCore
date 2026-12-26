"""Settings from the environment, or from a git-ignored .env file next to this one. Values are never logged."""
import os
import re

NAMES = {"TAVILY_API_KEY", "SEC_CONTACT", "AGENT_SEARCH_UA", "AGENT_SEARCH_CACHE"}


def load(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")):
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return
    for line in lines:
        m = re.match(r"\s*(?:export\s+)?([A-Z_]+)\s*=\s*(.*?)\s*$", line)
        if m and m[1] in NAMES and not os.environ.get(m[1]):
            os.environ[m[1]] = m[2].strip("\"'")


load()
