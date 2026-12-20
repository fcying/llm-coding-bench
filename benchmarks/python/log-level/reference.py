import sys

for line in sys.stdin:
    level, separator, _ = line.partition(":")
    if not separator or level not in {"DEBUG", "INFO", "WARN", "WARNING", "ERROR"}:
        print("UNKNOWN")
    elif level == "WARN":
        print("WARNING")
    else:
        print(level)
