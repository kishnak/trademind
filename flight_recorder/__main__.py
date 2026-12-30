"""Module entrypoint for python -m flight_recorder."""
import sys
from .runner import main

if __name__ == "__main__":
    raise SystemExit(main())
