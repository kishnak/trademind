"""The old CSV executor is retired. This compatibility entry only starts paper mode."""
import sys


if __name__ == "__main__":
    if "--once" in sys.argv[1:]:
        sys.exit("The legacy one-shot executor is retired. Use python -m intraday demo.")
    from intraday.__main__ import main
    sys.argv.insert(1, "paper")
    main()
