import re

CREDENTIAL_OPTION = re.compile(
    r"(?i)(?:^|[-_])(?:password|passwd|pwd|token|secret|api[-_]?key|"
    r"authorization|credentials?|private[-_]?key|connection[-_]?string|dsn)(?:$|[=:])"
)
URL_ARGUMENT = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*://|(?i:(?:mysql|mariadb|tableplus):)"
)


def validate_launch_arguments(args: tuple[str, ...]) -> None:
    for arg in args:
        if URL_ARGUMENT.search(arg) or CREDENTIAL_OPTION.search(arg):
            raise ValueError(
                "Launch arguments must be local and must not contain credentials."
            )
