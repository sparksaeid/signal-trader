"""Shared test doubles.

A package rather than a module per test file, because the ccxt stub is used by
both the adapter unit tests and the contract suite -- and two copies of a stub
drift, which makes the two suites quietly test different things.
"""
