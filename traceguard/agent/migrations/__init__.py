"""Versioned SQL migrations for the agent database (one directory per dialect).

sqlite/ and postgres/ hold files named NNNN_name.sql with the same version numbers. The runner
is traceguard.agent.migrate.
"""
