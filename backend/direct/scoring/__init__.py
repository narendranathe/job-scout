"""Scoring helpers for stream 03: text utilities, phrase matching, embedders,
vector stores and the Ollama wrapper.

Importing this package never imports an optional dependency (R6): fastembed,
sentence-transformers, sqlite-vec and psycopg are imported lazily inside the
functions that need them.  Nothing here holds candidate-specific facts (R5);
every candidate value arrives through ``direct.config.Candidate``.
"""
