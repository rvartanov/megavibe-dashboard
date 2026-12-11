"""The shared core of MVD: sign-in, permissions, storage, audit, events, i18n
and the domain contract.

Every domain may import ``mvd.core``; ``mvd.core`` imports nothing from the
domains (``tests/test_boundaries.py``).
"""
