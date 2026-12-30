"""The SDK version, read from the installed distribution metadata."""

from importlib import metadata

try:
    __version__ = metadata.version("armadakv")
except metadata.PackageNotFoundError:  # running from a source tree without installation
    __version__ = "unknown"
