"""Operational tooling that runs outside the application server.

Modules in this package are deliberately restricted to the Python standard library so the
state dump/restore CLIs in ``scripts/`` execute under a plain ``python3`` interpreter,
without the project virtual environment, Docker SDK, or any third-party package.
"""
