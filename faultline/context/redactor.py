import re


_HOME = re.compile(r"""(?i)(?:[a-z]:[\\/]users[\\/]|/(?:home|Users)/)[^\\/\r\n'":<>]+""")
_CONNECTION = re.compile(
    r"""(?i)\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis(?:s)?|amqps?|mssql|sqlserver)://[^\s'"<>]+"""
)


def redact_paths_and_connections(value: str) -> str:
    return _HOME.sub("[HOME]", _CONNECTION.sub("[REDACTED CONNECTION]", value))
