"""Skills are matched as whole words, with a short list of other spellings.

The texts are short pieces of the kind job postings use.
"""
import pytest

from core.relevance import RelevanceEngine
from core.skill_match import find_skills

MUST_MATCH = [
    # The name on its own, next to punctuation or inside a compound
    ("aws", "Experience with AWS."),
    ("aws", "AWS's managed services"),
    ("aws", "an aws-based platform"),
    ("aws", "cloud (AWS/Azure)"),
    ("aws", "awsなどのクラウドでの実務経験"),
    ("spark", "Spark-based pipelines"),
    ("ci/cd", "our CI/CD pipelines"),
    ("ci/cd", "gitops/ci/cd tools"),
    ("c++", "modern C++ and Java"),
    ("c++", "strong C/C++ skills"),
    ("java", "Python, Java."),
    ("java", "uses java.util and node.js"),
    ("sql", "T-SQL or PL/SQL"),
    ("sql", "text-to-SQL systems"),
    ("rest api", "design a REST API"),
    (".net", "ASP.NET services"),
    ("c#", "C# and .NET"),
    # A version number written onto the name
    ("python", "Python3 scripting"),
    ("c++", "C++17 or newer"),
    ("java", "Java17 services"),
    # Another name for the same thing
    ("aws", "Amazon Web Services"),
    ("kubernetes", "operate K8s clusters"),
    ("postgresql", "tuning Postgres"),
    ("mongodb", "Mongo collections"),
    ("sql server", "MSSQL administration"),
    ("powerbi", "dashboards in Power BI"),
    ("scikit-learn", "models in sklearn"),
    ("ci/cd", "set up CICD"),
    ("ci/cd", "CI-CD tooling"),
    ("mlops", "ML Ops practices"),
    ("rest api", "RESTful APIs"),
    ("fine-tuning", "fine tuning of models"),
    ("fine-tuning", "LLM finetuning"),
    ("llamaindex", "Llama Index"),
    # The same words hyphenated or joined
    ("machine learning", "machine-learning systems"),
    ("low latency", "low-latency inference"),
    ("real-time", "batch and realtime pipelines"),
    ("time series", "time-series analysis"),
    ("data lake", "a datalake"),
    # Plurals and other forms of the name
    ("data pipeline", "build data pipelines"),
    ("data lake", "data lakes"),
    ("data lake", "a data lakehouse"),
    ("data warehouse", "cloud data warehouses"),
    ("data warehouse", "data warehousing concepts"),
    ("delta lake", "Delta Lakes"),
    ("rest api", "consume REST APIs"),
    ("rag eval", "RAG evals"),
    ("etl", "create new ETLs, tables"),
    ("etl", "ETL/ELT jobs"),
    ("algorithm", "data structures and algorithms"),
    ("algorithm", "algorithmic trading"),
    ("distributed systems", "a distributed system design"),
    ("docker", "write Dockerfiles"),
    # A product that is used through the skill
    ("sql", "MySQL, Redis"),
    ("sql", "PostgreSQL internals"),
    ("sql", "Postgres operations"),
    ("sql", "SparkSQL jobs"),
    ("spark", "PySpark jobs"),
]

MUST_NOT_MATCH = [
    ("aws", "we follow all applicable laws"),
    ("aws", "find flaws early"),
    ("java", "JavaScript and TypeScript"),
    ("sql", "NoSQL stores"),
    ("git", "a digital native business"),
    ("git", "legitimate recruiters never ask for money"),
    ("git", "GitHub Copilot"),
    ("git", "GitLab is the DevSecOps platform"),
    ("git", "GitOps deployments"),
    ("etl", "a run that has quietly drifted"),
    ("rest api", "our interest APIs"),
    ("spark", "an idea that sparks innovation"),
    ("looker", "an onlooker"),
    ("bash", "a bashful team"),
    ("c++", "C# services"),
    # Ordinary words that are not the skill
    ("systematic", "evaluate systems systematically"),
    ("quantitative", "reason quantitatively"),
    ("real-time", "work together in real time"),
    ("high performance", "a high-performance culture"),
    # A related idea is not the skill
    ("data lake", "a lakehouse architecture"),
]


@pytest.mark.parametrize("skill,text", MUST_MATCH)
def test_a_skill_is_found(skill, text):
    assert find_skills([skill], text) == [skill]


@pytest.mark.parametrize("skill,text", MUST_NOT_MATCH)
def test_a_skill_is_not_found_in_another_word(skill, text):
    assert find_skills([skill], text) == []


def test_skills_come_back_in_the_order_asked():
    assert find_skills(["sql", "aws", "python"], "Python, SQL and AWS") == ["sql", "aws", "python"]


def test_a_whole_word_later_in_the_text_still_counts():
    assert find_skills(["aws"], "All laws apply. You will run AWS.") == ["aws"]


def test_the_scorer_gives_no_points_for_words_that_contain_a_skill(set_profile):
    set_profile(core_skills=["aws", "python"], secondary_skills=["java", "git"])
    engine = RelevanceEngine()
    job = {
        "title": "Data Engineer",
        "description": "Python and JavaScript. We are a digital company and follow all laws.",
    }

    score, matched, detail = engine.score_detailed(job)

    assert matched == ["python"]
    assert detail["core_n"] == 1
    assert detail["p"]["secondary"] == 0


def test_the_rare_skill_list_is_matched_the_same_way():
    from export_data import _find_rare_hits

    job = {"title": "AI Engineer", "description": "Llama Index, LLM finetuning and MCPlayer."}

    assert _find_rare_hits(job) == ["llamaindex", "fine-tuning"]
