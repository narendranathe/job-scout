"""Find the profile's skills in a posting as whole words.

A skill counts when its name, or another spelling listed in ALIASES, stands on
its own: no letter or digit right before it and none right after it. So "aws"
is not found in "laws" and "java" is not found in "javascript", while
"Spark-based", "AWS's", "CI/CD", "C++" and "java.util" all count. A version
number written onto a name is part of it ("python3", "C++17"), and a name of
two or more words may be plural ("data pipelines").

A related product or idea does not count: GitHub is not "git" and a lakehouse is
not a "data lake". The exception is a product that is used through the skill,
such as MySQL for "sql".
"""
import re
from collections.abc import Iterable
from functools import lru_cache

# Other ways a posting writes a skill. Add a line when a skill of yours has one.
ALIASES: dict[str, tuple[str, ...]] = {
    "algorithm": ("algorithms", "algorithmic"),
    "aws": ("amazon web services",),
    "ci/cd": ("cicd", "ci-cd", "ci cd"),
    "data lake": ("datalake", "data lakehouse"),
    "data warehouse": ("data warehousing",),
    "distributed systems": ("distributed system", "distributed-systems"),
    "docker": ("dockerfile", "dockerfiles"),
    "etl": ("etls",),
    "financial modeling": ("financial modelling",),
    "fine-tuning": ("fine tuning", "finetuning"),
    "kubernetes": ("k8s",),
    "llamaindex": ("llama index",),
    "low latency": ("low-latency",),
    "machine learning": ("machine-learning",),
    "mlops": ("ml ops", "ml-ops"),
    "mongodb": ("mongo",),
    "postgresql": ("postgres",),
    "powerbi": ("power bi", "power-bi"),
    "real-time": ("realtime",),
    "rest api": ("restful api",),
    "scikit-learn": ("scikit learn", "sklearn"),
    "spark": ("pyspark", "sparksql"),
    "sql": ("mysql", "postgresql", "postgres", "mssql", "tsql", "plsql",
            "sparksql", "text2sql", "nl2sql"),
    "sql server": ("mssql", "ms sql"),
    "statistical modeling": ("statistical modelling",),
    "time series": ("time-series", "timeseries"),
}

# What a word is made of: letters (accented Latin ones too) and digits. Anything
# else ends it, including "-", "/", "'" and Japanese text.
_WORD = "a-z0-9\u00c0-\u024f"


def find_skills(skills: Iterable[str], text: str) -> list[str]:
    """The `skills` (lower-case names) that `text` mentions, in the order given."""
    text = text.lower()
    return [skill for skill in skills
            if any(name in text and pattern.search(text)
                   for name, pattern in _patterns(skill))]


@lru_cache(maxsize=None)
def _patterns(skill: str) -> tuple[tuple[str, re.Pattern], ...]:
    """Each spelling of `skill` with the pattern that finds it as a whole word."""
    found = []
    for name in (skill, *ALIASES.get(skill, ())):
        literal = re.escape(name)
        # The check on the left comes after the name, so that the search can
        # jump from one occurrence to the next. A name such as ".net" may follow
        # a letter.
        left = rf"(?<![{_WORD}]{literal})" if re.match(f"[{_WORD}]", name) else ""
        plural = "s?" if " " in name else ""
        found.append((name, re.compile(rf"{literal}{left}{plural}\d*(?![{_WORD}])")))
    return tuple(found)
