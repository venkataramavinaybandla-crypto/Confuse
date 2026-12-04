# Role: Marks the confuse_in import package and exposes its version.
# Inputs: None.
# Output: __version__ string used by CLI and status output.
# Threats: Version drift between pyproject.toml and this constant confuses status/version output.
# Stack: None.
__version__ = "0.1.0"
