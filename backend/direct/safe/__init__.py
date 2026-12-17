"""Safe real-profile mode (PRD #159): publication guard, secret profile, encrypted state.

* :mod:`direct.safe.guard`           which paths are public, and the refusal to write private data there
* :mod:`direct.safe.secret_profile`  the candidate profile from a CI secret (runtime temp file, mode 0600)
* :mod:`direct.safe.statecrypt`      passphrase encryption of the state file via ``openssl``
* :mod:`direct.safe.state_cli`       the workflow entry points that save / restore state safely
* :mod:`direct.safe.import_report`   the ``import-registry --dry-run`` report

Importing this package pulls in no optional dependency and touches nothing.
"""
