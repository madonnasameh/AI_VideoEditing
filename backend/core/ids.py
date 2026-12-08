import secrets


def new_project_id() -> str:
    return "p_" + secrets.token_hex(5)


def new_artifact_id() -> str:
    return "a_" + secrets.token_hex(6)
